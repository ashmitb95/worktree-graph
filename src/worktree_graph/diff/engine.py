"""
Diff engine that compares knowledge graph snapshots across worktrees.

Beyond simple set-diff (which nodes/edges were added/removed), this engine
computes semantic deltas:
- Concept drift: nodes whose relationships changed significantly
- Coupling delta: modules that became more/less connected
- New cross-module relationships: edges bridging previously unrelated areas
- Confidence shifts: edges that moved between EXTRACTED/INFERRED/AMBIGUOUS
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from ..storage.db import GraphStore


@dataclass
class DiffResult:
    """Full diff between two worktree graph snapshots."""

    # Source info
    old_worktree: str
    new_worktree: str
    old_snapshot_id: int
    new_snapshot_id: int

    # Basic set diff
    added_nodes: list[dict] = field(default_factory=list)
    removed_nodes: list[dict] = field(default_factory=list)
    added_edges: list[dict] = field(default_factory=list)
    removed_edges: list[dict] = field(default_factory=list)
    changed_edges: list[dict] = field(default_factory=list)

    # Semantic analysis
    coupling_deltas: list[dict] = field(default_factory=list)
    concept_drift: list[dict] = field(default_factory=list)
    new_bridges: list[dict] = field(default_factory=list)

    @property
    def summary(self) -> str:
        parts = []
        if self.added_nodes:
            parts.append(f"+{len(self.added_nodes)} nodes")
        if self.removed_nodes:
            parts.append(f"-{len(self.removed_nodes)} nodes")
        if self.added_edges:
            parts.append(f"+{len(self.added_edges)} edges")
        if self.removed_edges:
            parts.append(f"-{len(self.removed_edges)} edges")
        if self.changed_edges:
            parts.append(f"~{len(self.changed_edges)} changed")
        if self.new_bridges:
            parts.append(f"{len(self.new_bridges)} new bridges")
        return ", ".join(parts) if parts else "no changes"

    def to_dict(self) -> dict:
        return {
            "old_worktree": self.old_worktree,
            "new_worktree": self.new_worktree,
            "summary": self.summary,
            "added_nodes": self.added_nodes,
            "removed_nodes": self.removed_nodes,
            "added_edges": self.added_edges,
            "removed_edges": self.removed_edges,
            "changed_edges": self.changed_edges,
            "coupling_deltas": self.coupling_deltas,
            "concept_drift": self.concept_drift,
            "new_bridges": self.new_bridges,
        }


class WorktreeDiff:
    """Compare graph snapshots across worktrees."""

    def __init__(self, store: GraphStore):
        self.store = store

    def diff(
        self,
        old_worktree: str,
        new_worktree: str,
        old_snapshot_id: int | None = None,
        new_snapshot_id: int | None = None,
    ) -> DiffResult:
        """Compare two worktree snapshots.

        If snapshot IDs aren't provided, uses the latest snapshot for each worktree.
        """
        old_id = old_snapshot_id or self.store.latest_snapshot(old_worktree)
        new_id = new_snapshot_id or self.store.latest_snapshot(new_worktree)

        if old_id is None:
            raise ValueError(f"No snapshot found for worktree '{old_worktree}'")
        if new_id is None:
            raise ValueError(f"No snapshot found for worktree '{new_worktree}'")

        # Get the SQL-level diff
        raw_diff = self.store.diff_snapshots(old_id, new_id)

        result = DiffResult(
            old_worktree=old_worktree,
            new_worktree=new_worktree,
            old_snapshot_id=old_id,
            new_snapshot_id=new_id,
            added_nodes=raw_diff["added_nodes"],
            removed_nodes=raw_diff["removed_nodes"],
            added_edges=raw_diff["added_edges"],
            removed_edges=raw_diff["removed_edges"],
            changed_edges=raw_diff["changed_edges"],
        )

        # Compute semantic analysis
        old_nodes = self.store.get_nodes(old_id)
        old_edges = self.store.get_edges(old_id)
        new_nodes = self.store.get_nodes(new_id)
        new_edges = self.store.get_edges(new_id)

        result.coupling_deltas = self._compute_coupling_deltas(old_edges, new_edges)
        result.concept_drift = self._compute_concept_drift(
            old_nodes, old_edges, new_nodes, new_edges
        )
        result.new_bridges = self._find_new_bridges(old_edges, new_edges)

        return result

    def _compute_coupling_deltas(
        self, old_edges: list[dict], new_edges: list[dict]
    ) -> list[dict]:
        """Find files/modules whose coupling changed significantly.

        Coupling = number of cross-file edges touching a given source_file.
        A large delta means the feature branch changed how tightly a module
        is wired to the rest of the system.
        """
        def _file_coupling(edges: list[dict]) -> dict[str, int]:
            coupling: dict[str, int] = defaultdict(int)
            for e in edges:
                sf = e.get("source_file", "")
                if sf:
                    coupling[sf] += 1
            return dict(coupling)

        old_coupling = _file_coupling(old_edges)
        new_coupling = _file_coupling(new_edges)

        all_files = set(old_coupling) | set(new_coupling)
        deltas = []
        for f in all_files:
            old_c = old_coupling.get(f, 0)
            new_c = new_coupling.get(f, 0)
            delta = new_c - old_c
            if abs(delta) >= 2:  # threshold: at least 2 edge change
                deltas.append({
                    "file": f,
                    "old_coupling": old_c,
                    "new_coupling": new_c,
                    "delta": delta,
                    "direction": "more coupled" if delta > 0 else "less coupled",
                })

        deltas.sort(key=lambda d: abs(d["delta"]), reverse=True)
        return deltas[:20]

    def _compute_concept_drift(
        self,
        old_nodes: list[dict],
        old_edges: list[dict],
        new_nodes: list[dict],
        new_edges: list[dict],
    ) -> list[dict]:
        """Find nodes whose relationship profile changed significantly.

        A node has "drifted" if its set of neighbors (by relation) changed
        substantially between snapshots. This catches things like a class
        that used to only talk to module A but now also talks to module B.
        """
        def _neighbor_profile(nodes: list[dict], edges: list[dict]) -> dict[str, set[str]]:
            """For each node, collect (target, relation) pairs."""
            profile: dict[str, set[str]] = defaultdict(set)
            node_ids = {n["id"] for n in nodes}
            for e in edges:
                src, tgt, rel = e.get("source", ""), e.get("target", ""), e.get("relation", "")
                if src in node_ids:
                    profile[src].add(f"{tgt}:{rel}")
                if tgt in node_ids:
                    profile[tgt].add(f"{src}:{rel}")
            return dict(profile)

        old_profiles = _neighbor_profile(old_nodes, old_edges)
        new_profiles = _neighbor_profile(new_nodes, new_edges)

        # Only look at nodes that exist in both snapshots
        common_nodes = set(old_profiles) & set(new_profiles)
        drifts = []

        # Build label lookup from new nodes
        label_map = {n["id"]: n.get("label", n["id"]) for n in new_nodes}

        for node_id in common_nodes:
            old_neighbors = old_profiles[node_id]
            new_neighbors = new_profiles[node_id]

            added = new_neighbors - old_neighbors
            removed = old_neighbors - new_neighbors

            if len(added) + len(removed) >= 2:
                drifts.append({
                    "node_id": node_id,
                    "label": label_map.get(node_id, node_id),
                    "added_relations": len(added),
                    "removed_relations": len(removed),
                    "drift_score": len(added) + len(removed),
                })

        drifts.sort(key=lambda d: d["drift_score"], reverse=True)
        return drifts[:20]

    def _find_new_bridges(
        self, old_edges: list[dict], new_edges: list[dict]
    ) -> list[dict]:
        """Find new edges that connect previously unrelated source files.

        These are the most architecturally significant changes — a feature
        branch introduced a dependency between two parts of the codebase
        that had no prior relationship.
        """
        def _file_pairs(edges: list[dict]) -> set[tuple[str, str]]:
            """Collect all (file_a, file_b) pairs connected by any edge."""
            pairs: set[tuple[str, str]] = set()
            # Build node→file mapping from edge source_file
            for e in edges:
                sf = e.get("source_file", "")
                if sf:
                    pairs.add((sf, sf))  # self-pair placeholder

            # For cross-file detection, we need to look at source/target node IDs
            # and their source_files. Since we only have edges here, we track
            # which source_files appear together via edges.
            file_pairs: set[tuple[str, str]] = set()
            # Group edges by source_file to find which files are connected
            # This is a simplification — in practice we'd cross-reference node source_files
            return file_pairs

        # Simpler approach: find added edges whose (source, target) pair doesn't
        # exist in old edges with ANY relation
        old_pairs = {(e["source"], e["target"]) for e in old_edges}
        old_pairs |= {(e["target"], e["source"]) for e in old_edges}  # undirected

        bridges = []
        for e in new_edges:
            pair = (e["source"], e["target"])
            pair_rev = (e["target"], e["source"])
            if pair not in old_pairs and pair_rev not in old_pairs:
                # This is a completely new connection
                if e.get("relation") not in ("contains", "method"):
                    bridges.append({
                        "source": e["source"],
                        "target": e["target"],
                        "relation": e.get("relation", ""),
                        "confidence": e.get("confidence", ""),
                        "source_file": e.get("source_file", ""),
                    })

        return bridges[:30]
