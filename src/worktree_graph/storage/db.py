"""
SQLite storage for worktree-scoped knowledge graphs.

Storage location: .git/worktree-graph/graph.db (shared across all worktrees)
Each graph snapshot is tagged with a worktree name + timestamp, so multiple
worktrees can store and compare their graphs independently.
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any


def _find_git_common_dir() -> Path:
    """Find the shared .git directory (works for both main repo and worktrees).

    `git rev-parse --git-common-dir` returns the path that all worktrees share,
    which is the main repo's .git/ directory. This is where we store our DB so
    all worktrees can access each other's graph snapshots.
    """
    result = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"],
        capture_output=True, text=True, check=True,
    )
    return Path(result.stdout.strip()).resolve()


def _current_worktree_name() -> str:
    """Return the current worktree's branch or path-based identifier."""
    # Try branch name first
    result = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True, text=True,
    )
    if result.returncode == 0 and result.stdout.strip() != "HEAD":
        return result.stdout.strip()

    # Detached HEAD — use worktree path basename
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True, text=True,
    )
    if result.returncode == 0:
        return Path(result.stdout.strip()).name

    return "unknown"


def _current_commit_sha() -> str:
    """Return the current HEAD commit SHA."""
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        capture_output=True, text=True,
    )
    return result.stdout.strip() if result.returncode == 0 else "unknown"


_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    worktree    TEXT NOT NULL,
    branch      TEXT NOT NULL,
    commit_sha  TEXT NOT NULL,
    created_at  REAL NOT NULL,
    metadata    TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS nodes (
    snapshot_id INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
    node_id     TEXT NOT NULL,
    label       TEXT NOT NULL,
    file_type   TEXT DEFAULT 'code',
    source_file TEXT DEFAULT '',
    source_location TEXT DEFAULT '',
    extra       TEXT DEFAULT '{}',
    PRIMARY KEY (snapshot_id, node_id)
);

CREATE TABLE IF NOT EXISTS edges (
    snapshot_id INTEGER NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
    source      TEXT NOT NULL,
    target      TEXT NOT NULL,
    relation    TEXT NOT NULL,
    confidence  TEXT DEFAULT 'EXTRACTED',
    source_file TEXT DEFAULT '',
    weight      REAL DEFAULT 1.0,
    extra       TEXT DEFAULT '{}',
    PRIMARY KEY (snapshot_id, source, target, relation)
);

CREATE INDEX IF NOT EXISTS idx_snapshots_worktree ON snapshots(worktree);
CREATE INDEX IF NOT EXISTS idx_nodes_snapshot ON nodes(snapshot_id);
CREATE INDEX IF NOT EXISTS idx_edges_snapshot ON edges(snapshot_id);
"""


class GraphStore:
    """SQLite store for worktree-scoped graph snapshots."""

    def __init__(self, db_path: Path | None = None):
        if db_path is None:
            git_common = _find_git_common_dir()
            store_dir = git_common / "worktree-graph"
            store_dir.mkdir(parents=True, exist_ok=True)
            db_path = store_dir / "graph.db"

        self.db_path = db_path
        self._conn = sqlite3.connect(str(db_path))
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    # ── Snapshots ────────────────────────────────────────────────────────────

    def create_snapshot(
        self,
        worktree: str | None = None,
        branch: str | None = None,
        commit_sha: str | None = None,
        metadata: dict | None = None,
    ) -> int:
        """Create a new empty snapshot and return its ID."""
        worktree = worktree or _current_worktree_name()
        branch = branch or worktree
        commit_sha = commit_sha or _current_commit_sha()

        cursor = self._conn.execute(
            "INSERT INTO snapshots (worktree, branch, commit_sha, created_at, metadata) VALUES (?, ?, ?, ?, ?)",
            (worktree, branch, commit_sha, time.time(), json.dumps(metadata or {})),
        )
        self._conn.commit()
        return cursor.lastrowid

    def latest_snapshot(self, worktree: str | None = None) -> int | None:
        """Get the most recent snapshot ID for a worktree."""
        worktree = worktree or _current_worktree_name()
        row = self._conn.execute(
            "SELECT id FROM snapshots WHERE worktree = ? ORDER BY created_at DESC LIMIT 1",
            (worktree,),
        ).fetchone()
        return row[0] if row else None

    def list_snapshots(self, worktree: str | None = None) -> list[dict]:
        """List all snapshots, optionally filtered by worktree."""
        if worktree:
            rows = self._conn.execute(
                "SELECT id, worktree, branch, commit_sha, created_at FROM snapshots WHERE worktree = ? ORDER BY created_at DESC",
                (worktree,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT id, worktree, branch, commit_sha, created_at FROM snapshots ORDER BY created_at DESC",
            ).fetchall()

        return [
            {"id": r[0], "worktree": r[1], "branch": r[2], "commit_sha": r[3], "created_at": r[4]}
            for r in rows
        ]

    def list_worktrees(self) -> list[str]:
        """Return distinct worktree names that have snapshots."""
        rows = self._conn.execute(
            "SELECT DISTINCT worktree FROM snapshots ORDER BY worktree"
        ).fetchall()
        return [r[0] for r in rows]

    # ── Store extraction results ─────────────────────────────────────────────

    def store_graph(self, snapshot_id: int, extraction: dict) -> None:
        """Store nodes and edges from a graphify extraction dict into a snapshot."""
        nodes = extraction.get("nodes", [])
        edges = extraction.get("edges", extraction.get("links", []))

        for node in nodes:
            known_keys = {"id", "label", "file_type", "source_file", "source_location"}
            extra = {k: v for k, v in node.items() if k not in known_keys}
            self._conn.execute(
                "INSERT OR REPLACE INTO nodes (snapshot_id, node_id, label, file_type, source_file, source_location, extra) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    snapshot_id,
                    node.get("id", ""),
                    node.get("label", ""),
                    node.get("file_type", "code"),
                    node.get("source_file", ""),
                    node.get("source_location", ""),
                    json.dumps(extra),
                ),
            )

        for edge in edges:
            known_keys = {"source", "target", "relation", "confidence", "source_file", "weight"}
            extra = {k: v for k, v in edge.items() if k not in known_keys}
            self._conn.execute(
                "INSERT OR REPLACE INTO edges (snapshot_id, source, target, relation, confidence, source_file, weight, extra) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    snapshot_id,
                    edge.get("source", ""),
                    edge.get("target", ""),
                    edge.get("relation", ""),
                    edge.get("confidence", "EXTRACTED"),
                    edge.get("source_file", ""),
                    edge.get("weight", 1.0),
                    json.dumps(extra),
                ),
            )

        self._conn.commit()

    # ── Query ────────────────────────────────────────────────────────────────

    def get_nodes(self, snapshot_id: int) -> list[dict]:
        """Return all nodes for a snapshot."""
        rows = self._conn.execute(
            "SELECT node_id, label, file_type, source_file, source_location, extra FROM nodes WHERE snapshot_id = ?",
            (snapshot_id,),
        ).fetchall()
        return [
            {
                "id": r[0], "label": r[1], "file_type": r[2],
                "source_file": r[3], "source_location": r[4],
                **json.loads(r[5]),
            }
            for r in rows
        ]

    def get_edges(self, snapshot_id: int) -> list[dict]:
        """Return all edges for a snapshot."""
        rows = self._conn.execute(
            "SELECT source, target, relation, confidence, source_file, weight, extra FROM edges WHERE snapshot_id = ?",
            (snapshot_id,),
        ).fetchall()
        return [
            {
                "source": r[0], "target": r[1], "relation": r[2],
                "confidence": r[3], "source_file": r[4], "weight": r[5],
                **json.loads(r[6]),
            }
            for r in rows
        ]

    def get_snapshot_stats(self, snapshot_id: int) -> dict:
        """Return node and edge counts for a snapshot."""
        node_count = self._conn.execute(
            "SELECT COUNT(*) FROM nodes WHERE snapshot_id = ?", (snapshot_id,)
        ).fetchone()[0]
        edge_count = self._conn.execute(
            "SELECT COUNT(*) FROM edges WHERE snapshot_id = ?", (snapshot_id,)
        ).fetchone()[0]
        return {"nodes": node_count, "edges": edge_count}

    # ── Diff (SQL-level) ─────────────────────────────────────────────────────

    def diff_snapshots(self, old_id: int, new_id: int) -> dict:
        """Compare two snapshots using SQL set operations.

        Returns:
            {
                "added_nodes": [...],
                "removed_nodes": [...],
                "added_edges": [...],
                "removed_edges": [...],
                "changed_edges": [...],  # same src/tgt/relation but different confidence
            }
        """
        # Added nodes: in new but not old
        added_nodes = self._conn.execute("""
            SELECT n.node_id, n.label, n.file_type, n.source_file
            FROM nodes n
            WHERE n.snapshot_id = ? AND n.node_id NOT IN (
                SELECT node_id FROM nodes WHERE snapshot_id = ?
            )
        """, (new_id, old_id)).fetchall()

        # Removed nodes: in old but not new
        removed_nodes = self._conn.execute("""
            SELECT n.node_id, n.label, n.file_type, n.source_file
            FROM nodes n
            WHERE n.snapshot_id = ? AND n.node_id NOT IN (
                SELECT node_id FROM nodes WHERE snapshot_id = ?
            )
        """, (old_id, new_id)).fetchall()

        # Added edges
        added_edges = self._conn.execute("""
            SELECT e.source, e.target, e.relation, e.confidence, e.source_file
            FROM edges e
            WHERE e.snapshot_id = ? AND NOT EXISTS (
                SELECT 1 FROM edges o
                WHERE o.snapshot_id = ? AND o.source = e.source AND o.target = e.target AND o.relation = e.relation
            )
        """, (new_id, old_id)).fetchall()

        # Removed edges
        removed_edges = self._conn.execute("""
            SELECT e.source, e.target, e.relation, e.confidence, e.source_file
            FROM edges e
            WHERE e.snapshot_id = ? AND NOT EXISTS (
                SELECT 1 FROM edges n
                WHERE n.snapshot_id = ? AND n.source = e.source AND n.target = e.target AND n.relation = e.relation
            )
        """, (old_id, new_id)).fetchall()

        # Changed edges: same (source, target, relation) but different confidence
        changed_edges = self._conn.execute("""
            SELECT o.source, o.target, o.relation, o.confidence AS old_confidence, n.confidence AS new_confidence
            FROM edges o
            JOIN edges n ON o.source = n.source AND o.target = n.target AND o.relation = n.relation
            WHERE o.snapshot_id = ? AND n.snapshot_id = ? AND o.confidence != n.confidence
        """, (old_id, new_id)).fetchall()

        return {
            "added_nodes": [
                {"id": r[0], "label": r[1], "file_type": r[2], "source_file": r[3]}
                for r in added_nodes
            ],
            "removed_nodes": [
                {"id": r[0], "label": r[1], "file_type": r[2], "source_file": r[3]}
                for r in removed_nodes
            ],
            "added_edges": [
                {"source": r[0], "target": r[1], "relation": r[2], "confidence": r[3], "source_file": r[4]}
                for r in added_edges
            ],
            "removed_edges": [
                {"source": r[0], "target": r[1], "relation": r[2], "confidence": r[3], "source_file": r[4]}
                for r in removed_edges
            ],
            "changed_edges": [
                {"source": r[0], "target": r[1], "relation": r[2], "old_confidence": r[3], "new_confidence": r[4]}
                for r in changed_edges
            ],
        }

    def delete_snapshot(self, snapshot_id: int) -> None:
        """Delete a snapshot and its associated nodes and edges."""
        self._conn.execute("DELETE FROM snapshots WHERE id = ?", (snapshot_id,))
        self._conn.commit()
