"""Tests for the SQLite storage layer."""
import tempfile
from pathlib import Path

import pytest

from worktree_graph.storage.db import GraphStore


@pytest.fixture
def store(tmp_path):
    """Create a GraphStore with a temp DB."""
    db_path = tmp_path / "test.db"
    s = GraphStore(db_path=db_path)
    yield s
    s.close()


def test_create_and_list_snapshot(store):
    sid = store.create_snapshot(worktree="main", branch="main", commit_sha="abc123")
    assert sid is not None
    assert sid > 0

    snapshots = store.list_snapshots("main")
    assert len(snapshots) == 1
    assert snapshots[0]["worktree"] == "main"
    assert snapshots[0]["commit_sha"] == "abc123"


def test_store_and_retrieve_graph(store):
    sid = store.create_snapshot(worktree="main", branch="main", commit_sha="abc123")

    extraction = {
        "nodes": [
            {"id": "foo", "label": "Foo", "file_type": "code", "source_file": "foo.py"},
            {"id": "bar", "label": "Bar", "file_type": "code", "source_file": "bar.py"},
        ],
        "edges": [
            {"source": "foo", "target": "bar", "relation": "calls", "confidence": "EXTRACTED", "source_file": "foo.py"},
        ],
    }

    store.store_graph(sid, extraction)

    nodes = store.get_nodes(sid)
    edges = store.get_edges(sid)

    assert len(nodes) == 2
    assert len(edges) == 1
    assert nodes[0]["id"] == "foo"
    assert edges[0]["relation"] == "calls"


def test_snapshot_stats(store):
    sid = store.create_snapshot(worktree="main", branch="main", commit_sha="abc123")
    store.store_graph(sid, {
        "nodes": [{"id": "a", "label": "A", "file_type": "code", "source_file": "a.py"}],
        "edges": [],
    })

    stats = store.get_snapshot_stats(sid)
    assert stats["nodes"] == 1
    assert stats["edges"] == 0


def test_diff_snapshots(store):
    # Snapshot 1: main
    s1 = store.create_snapshot(worktree="main", branch="main", commit_sha="aaa")
    store.store_graph(s1, {
        "nodes": [
            {"id": "foo", "label": "Foo", "file_type": "code", "source_file": "foo.py"},
            {"id": "bar", "label": "Bar", "file_type": "code", "source_file": "bar.py"},
        ],
        "edges": [
            {"source": "foo", "target": "bar", "relation": "calls", "confidence": "EXTRACTED", "source_file": "foo.py"},
        ],
    })

    # Snapshot 2: feature branch — added baz, removed bar, changed edge confidence
    s2 = store.create_snapshot(worktree="feature", branch="feature", commit_sha="bbb")
    store.store_graph(s2, {
        "nodes": [
            {"id": "foo", "label": "Foo", "file_type": "code", "source_file": "foo.py"},
            {"id": "baz", "label": "Baz", "file_type": "code", "source_file": "baz.py"},
        ],
        "edges": [
            {"source": "foo", "target": "baz", "relation": "imports", "confidence": "EXTRACTED", "source_file": "foo.py"},
        ],
    })

    diff = store.diff_snapshots(s1, s2)

    assert len(diff["added_nodes"]) == 1
    assert diff["added_nodes"][0]["id"] == "baz"

    assert len(diff["removed_nodes"]) == 1
    assert diff["removed_nodes"][0]["id"] == "bar"

    assert len(diff["added_edges"]) == 1
    assert diff["added_edges"][0]["relation"] == "imports"

    assert len(diff["removed_edges"]) == 1
    assert diff["removed_edges"][0]["relation"] == "calls"


def test_list_worktrees(store):
    store.create_snapshot(worktree="main", branch="main", commit_sha="aaa")
    store.create_snapshot(worktree="feature-x", branch="feature-x", commit_sha="bbb")
    store.create_snapshot(worktree="main", branch="main", commit_sha="ccc")

    worktrees = store.list_worktrees()
    assert worktrees == ["feature-x", "main"]


def test_latest_snapshot(store):
    s1 = store.create_snapshot(worktree="main", branch="main", commit_sha="aaa")
    s2 = store.create_snapshot(worktree="main", branch="main", commit_sha="bbb")

    latest = store.latest_snapshot("main")
    assert latest == s2


def test_delete_snapshot(store):
    sid = store.create_snapshot(worktree="main", branch="main", commit_sha="aaa")
    store.store_graph(sid, {
        "nodes": [{"id": "a", "label": "A", "file_type": "code", "source_file": "a.py"}],
        "edges": [],
    })

    store.delete_snapshot(sid)

    assert store.latest_snapshot("main") is None
    assert store.get_nodes(sid) == []
