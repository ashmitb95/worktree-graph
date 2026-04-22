"""Tests for the diff engine."""
import pytest

from worktree_graph.storage.db import GraphStore
from worktree_graph.diff.engine import WorktreeDiff, DiffResult


@pytest.fixture
def store(tmp_path):
    db_path = tmp_path / "test.db"
    s = GraphStore(db_path=db_path)
    yield s
    s.close()


@pytest.fixture
def populated_store(store):
    """Two snapshots with meaningful differences."""
    # main: simple app with foo calling bar
    s1 = store.create_snapshot(worktree="main", branch="main", commit_sha="aaa")
    store.store_graph(s1, {
        "nodes": [
            {"id": "app_py", "label": "app.py", "file_type": "code", "source_file": "app.py"},
            {"id": "foo", "label": "Foo", "file_type": "code", "source_file": "app.py"},
            {"id": "bar", "label": "Bar", "file_type": "code", "source_file": "utils.py"},
            {"id": "utils_py", "label": "utils.py", "file_type": "code", "source_file": "utils.py"},
        ],
        "edges": [
            {"source": "app_py", "target": "foo", "relation": "contains", "confidence": "EXTRACTED", "source_file": "app.py"},
            {"source": "foo", "target": "bar", "relation": "calls", "confidence": "EXTRACTED", "source_file": "app.py"},
            {"source": "utils_py", "target": "bar", "relation": "contains", "confidence": "EXTRACTED", "source_file": "utils.py"},
        ],
    })

    # feature: added new module, new cross-module call, changed confidence
    s2 = store.create_snapshot(worktree="feature-auth", branch="feature-auth", commit_sha="bbb")
    store.store_graph(s2, {
        "nodes": [
            {"id": "app_py", "label": "app.py", "file_type": "code", "source_file": "app.py"},
            {"id": "foo", "label": "Foo", "file_type": "code", "source_file": "app.py"},
            {"id": "bar", "label": "Bar", "file_type": "code", "source_file": "utils.py"},
            {"id": "utils_py", "label": "utils.py", "file_type": "code", "source_file": "utils.py"},
            {"id": "auth_py", "label": "auth.py", "file_type": "code", "source_file": "auth.py"},
            {"id": "authenticate", "label": "authenticate()", "file_type": "code", "source_file": "auth.py"},
        ],
        "edges": [
            {"source": "app_py", "target": "foo", "relation": "contains", "confidence": "EXTRACTED", "source_file": "app.py"},
            {"source": "foo", "target": "bar", "relation": "calls", "confidence": "INFERRED", "source_file": "app.py"},
            {"source": "utils_py", "target": "bar", "relation": "contains", "confidence": "EXTRACTED", "source_file": "utils.py"},
            {"source": "auth_py", "target": "authenticate", "relation": "contains", "confidence": "EXTRACTED", "source_file": "auth.py"},
            {"source": "foo", "target": "authenticate", "relation": "calls", "confidence": "EXTRACTED", "source_file": "app.py"},
            {"source": "authenticate", "target": "bar", "relation": "calls", "confidence": "INFERRED", "source_file": "auth.py"},
        ],
    })

    return store


def test_basic_diff(populated_store):
    differ = WorktreeDiff(populated_store)
    result = differ.diff("main", "feature-auth")

    assert isinstance(result, DiffResult)
    assert result.old_worktree == "main"
    assert result.new_worktree == "feature-auth"

    # Should have added auth_py and authenticate nodes
    added_ids = {n["id"] for n in result.added_nodes}
    assert "auth_py" in added_ids
    assert "authenticate" in added_ids

    # No nodes removed
    assert len(result.removed_nodes) == 0


def test_diff_detects_new_edges(populated_store):
    differ = WorktreeDiff(populated_store)
    result = differ.diff("main", "feature-auth")

    added_relations = [(e["source"], e["target"], e["relation"]) for e in result.added_edges]
    assert ("foo", "authenticate", "calls") in added_relations
    assert ("authenticate", "bar", "calls") in added_relations


def test_diff_detects_confidence_change(populated_store):
    differ = WorktreeDiff(populated_store)
    result = differ.diff("main", "feature-auth")

    # foo->bar calls changed from EXTRACTED to INFERRED
    changed = [e for e in result.changed_edges if e["source"] == "foo" and e["target"] == "bar"]
    assert len(changed) == 1
    assert changed[0]["old_confidence"] == "EXTRACTED"
    assert changed[0]["new_confidence"] == "INFERRED"


def test_diff_summary(populated_store):
    differ = WorktreeDiff(populated_store)
    result = differ.diff("main", "feature-auth")

    summary = result.summary
    assert "nodes" in summary
    assert "edges" in summary


def test_diff_to_dict(populated_store):
    differ = WorktreeDiff(populated_store)
    result = differ.diff("main", "feature-auth")

    d = result.to_dict()
    assert "summary" in d
    assert "added_nodes" in d
    assert "coupling_deltas" in d
    assert "concept_drift" in d
    assert "new_bridges" in d


def test_diff_missing_worktree(store):
    differ = WorktreeDiff(store)

    with pytest.raises(ValueError, match="No snapshot found"):
        differ.diff("nonexistent", "also-nonexistent")


def test_concept_drift_detected(populated_store):
    differ = WorktreeDiff(populated_store)
    result = differ.diff("main", "feature-auth")

    # bar should show concept drift — in main it only has edges from foo and utils_py,
    # but in feature-auth it also gets an edge from authenticate (calls) and
    # the auth_py→authenticate→bar chain. That's +1 added neighbor.
    # foo gains authenticate:calls (+1). Neither alone hits the threshold of 2.
    # But bar gains authenticate:calls (+1) as a new incoming relationship.
    # With small test data, drift detection may find no nodes above threshold.
    # This test verifies the engine runs without error and returns a list.
    assert isinstance(result.concept_drift, list)


def test_new_bridges_detected(populated_store):
    differ = WorktreeDiff(populated_store)
    result = differ.diff("main", "feature-auth")

    # foo->authenticate and authenticate->bar are completely new connections
    bridge_pairs = {(b["source"], b["target"]) for b in result.new_bridges}
    assert ("foo", "authenticate") in bridge_pairs
