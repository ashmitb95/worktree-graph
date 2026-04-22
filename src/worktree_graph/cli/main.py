"""
worktree-graph CLI

Commands:
    init        Initialize worktree-graph in the current git repo
    build       Build/rebuild the knowledge graph for the current worktree
    diff        Compare graphs between two worktrees
    list        List worktrees with graph snapshots
    status      Show current worktree's graph stats
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def _is_git_repo() -> bool:
    result = subprocess.run(
        ["git", "rev-parse", "--git-dir"],
        capture_output=True, text=True,
    )
    return result.returncode == 0


def _get_worktree_root() -> Path:
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, check=True,
    )
    return Path(result.stdout.strip())


def cmd_init(args: argparse.Namespace) -> None:
    """Initialize worktree-graph storage in the current git repo."""
    if not _is_git_repo():
        print("Error: not inside a git repository.", file=sys.stderr)
        sys.exit(1)

    from ..storage.db import GraphStore

    with GraphStore() as store:
        print(f"Initialized worktree-graph at {store.db_path}")
        print("Run `wt-graph build` to create your first graph snapshot.")


def cmd_build(args: argparse.Namespace) -> None:
    """Build the knowledge graph for the current worktree."""
    if not _is_git_repo():
        print("Error: not inside a git repository.", file=sys.stderr)
        sys.exit(1)

    from ..storage.db import GraphStore, _current_worktree_name
    from ..vendor.graphify import (
        extract_python, extract_js, extract_java, extract_c, extract_cpp,
        extract_ruby, extract_csharp, extract_kotlin, extract_scala,
        extract_php, extract_lua, extract_swift, extract_dart,
    )
    from ..vendor.graphify.detect import CODE_EXTENSIONS

    worktree_root = _get_worktree_root()
    worktree_name = _current_worktree_name()

    # Map extensions to extractors
    EXTRACTORS = {
        ".py": extract_python,
        ".js": extract_js, ".jsx": extract_js, ".mjs": extract_js,
        ".ts": extract_js, ".tsx": extract_js,
        ".java": extract_java,
        ".c": extract_c, ".h": extract_c,
        ".cpp": extract_cpp, ".cc": extract_cpp, ".cxx": extract_cpp, ".hpp": extract_cpp,
        ".rb": extract_ruby,
        ".cs": extract_csharp,
        ".kt": extract_kotlin, ".kts": extract_kotlin,
        ".scala": extract_scala,
        ".php": extract_php,
        ".lua": extract_lua,
        ".swift": extract_swift,
        ".dart": extract_dart,
    }

    # Discover code files
    target_dir = Path(args.path) if args.path else worktree_root
    code_files = []
    for root, dirs, files in os.walk(target_dir):
        # Skip hidden dirs, node_modules, vendor, etc.
        dirs[:] = [
            d for d in dirs
            if not d.startswith(".") and d not in (
                "node_modules", "__pycache__", "vendor", "dist", "build",
                ".git", "graphify-out", "worktree-graph-out",
            )
        ]
        for f in files:
            fp = Path(root) / f
            if fp.suffix in EXTRACTORS:
                code_files.append(fp)

    if not code_files:
        print(f"No supported code files found in {target_dir}")
        sys.exit(1)

    print(f"Building graph for worktree '{worktree_name}' ({len(code_files)} files)...")

    # Extract from all files
    all_nodes = []
    all_edges = []
    errors = 0

    for i, fp in enumerate(code_files, 1):
        extractor = EXTRACTORS[fp.suffix]
        try:
            result = extractor(fp)
            if "error" in result:
                errors += 1
                if args.verbose:
                    print(f"  [{i}/{len(code_files)}] {fp.name} — error: {result['error']}")
                continue

            all_nodes.extend(result.get("nodes", []))
            all_edges.extend(result.get("edges", result.get("links", [])))

            if args.verbose:
                n, e = len(result.get("nodes", [])), len(result.get("edges", []))
                print(f"  [{i}/{len(code_files)}] {fp.name} — {n} nodes, {e} edges")
        except Exception as exc:
            errors += 1
            if args.verbose:
                print(f"  [{i}/{len(code_files)}] {fp.name} — exception: {exc}")

    # Store in SQLite
    with GraphStore() as store:
        snapshot_id = store.create_snapshot(worktree=worktree_name)
        store.store_graph(snapshot_id, {"nodes": all_nodes, "edges": all_edges})
        stats = store.get_snapshot_stats(snapshot_id)

    print(f"Done. Snapshot #{snapshot_id}: {stats['nodes']} nodes, {stats['edges']} edges")
    if errors:
        print(f"  ({errors} files had extraction errors — run with --verbose for details)")


def cmd_diff(args: argparse.Namespace) -> None:
    """Compare graphs between two worktrees."""
    from ..storage.db import GraphStore
    from ..diff.engine import WorktreeDiff

    with GraphStore() as store:
        differ = WorktreeDiff(store)

        try:
            result = differ.diff(args.old, args.new)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)

        if args.json:
            print(json.dumps(result.to_dict(), indent=2))
            return

        # Human-readable output
        print(f"\n  {args.old} → {args.new}")
        print(f"  {result.summary}\n")

        if result.added_nodes:
            print(f"  + Nodes ({len(result.added_nodes)}):")
            for n in result.added_nodes[:15]:
                print(f"    + {n['label']:<40} {n.get('source_file', '')}")
            if len(result.added_nodes) > 15:
                print(f"    ... and {len(result.added_nodes) - 15} more")

        if result.removed_nodes:
            print(f"\n  - Nodes ({len(result.removed_nodes)}):")
            for n in result.removed_nodes[:15]:
                print(f"    - {n['label']:<40} {n.get('source_file', '')}")
            if len(result.removed_nodes) > 15:
                print(f"    ... and {len(result.removed_nodes) - 15} more")

        if result.added_edges:
            print(f"\n  + Edges ({len(result.added_edges)}):")
            for e in result.added_edges[:10]:
                print(f"    + {e['source']} —[{e['relation']}]→ {e['target']}  ({e.get('confidence', '')})")

        if result.removed_edges:
            print(f"\n  - Edges ({len(result.removed_edges)}):")
            for e in result.removed_edges[:10]:
                print(f"    - {e['source']} —[{e['relation']}]→ {e['target']}")

        if result.changed_edges:
            print(f"\n  ~ Confidence Changes ({len(result.changed_edges)}):")
            for e in result.changed_edges[:10]:
                print(f"    ~ {e['source']} → {e['target']}: {e['old_confidence']} → {e['new_confidence']}")

        if result.coupling_deltas:
            print(f"\n  Coupling Deltas:")
            for d in result.coupling_deltas[:10]:
                sign = "+" if d["delta"] > 0 else ""
                print(f"    {sign}{d['delta']:>3}  {d['file']}  ({d['direction']})")

        if result.concept_drift:
            print(f"\n  Concept Drift:")
            for d in result.concept_drift[:10]:
                print(f"    {d['label']:<40} +{d['added_relations']} -{d['removed_relations']} relations")

        if result.new_bridges:
            print(f"\n  New Bridges (previously unrelated):")
            for b in result.new_bridges[:10]:
                print(f"    {b['source']} —[{b['relation']}]→ {b['target']}")

        print()


def cmd_list(args: argparse.Namespace) -> None:
    """List worktrees with graph snapshots."""
    from ..storage.db import GraphStore
    import time as _time

    with GraphStore() as store:
        worktrees = store.list_worktrees()

        if not worktrees:
            print("No graph snapshots found. Run `wt-graph build` first.")
            return

        for wt in worktrees:
            snapshots = store.list_snapshots(wt)
            latest = snapshots[0] if snapshots else None
            if latest:
                stats = store.get_snapshot_stats(latest["id"])
                ts = _time.strftime("%Y-%m-%d %H:%M", _time.localtime(latest["created_at"]))
                sha = latest["commit_sha"][:8]
                print(
                    f"  {wt:<30} {stats['nodes']:>5} nodes  {stats['edges']:>5} edges  "
                    f"{sha}  {ts}  ({len(snapshots)} snapshot{'s' if len(snapshots) != 1 else ''})"
                )


def cmd_status(args: argparse.Namespace) -> None:
    """Show current worktree's graph stats."""
    from ..storage.db import GraphStore, _current_worktree_name
    import time as _time

    worktree = _current_worktree_name()

    with GraphStore() as store:
        snap_id = store.latest_snapshot(worktree)
        if snap_id is None:
            print(f"No graph snapshot for worktree '{worktree}'. Run `wt-graph build`.")
            return

        stats = store.get_snapshot_stats(snap_id)
        snapshots = store.list_snapshots(worktree)
        latest = snapshots[0]
        ts = _time.strftime("%Y-%m-%d %H:%M:%S", _time.localtime(latest["created_at"]))

        print(f"  Worktree:  {worktree}")
        print(f"  Snapshot:  #{snap_id}")
        print(f"  Commit:    {latest['commit_sha'][:12]}")
        print(f"  Built:     {ts}")
        print(f"  Nodes:     {stats['nodes']}")
        print(f"  Edges:     {stats['edges']}")
        print(f"  Total snapshots: {len(snapshots)}")


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="wt-graph",
        description="Worktree-native knowledge graphs with semantic diffing.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # init
    subparsers.add_parser("init", help="Initialize worktree-graph in the current repo")

    # build
    build_parser = subparsers.add_parser("build", help="Build graph for current worktree")
    build_parser.add_argument("path", nargs="?", default=None, help="Path to scan (default: repo root)")
    build_parser.add_argument("-v", "--verbose", action="store_true", help="Show per-file extraction details")

    # diff
    diff_parser = subparsers.add_parser("diff", help="Compare graphs between worktrees")
    diff_parser.add_argument("old", help="Base worktree/branch name")
    diff_parser.add_argument("new", help="Feature worktree/branch name")
    diff_parser.add_argument("--json", action="store_true", help="Output as JSON")

    # list
    subparsers.add_parser("list", help="List worktrees with graph snapshots")

    # status
    subparsers.add_parser("status", help="Show current worktree's graph stats")

    args = parser.parse_args()

    commands = {
        "init": cmd_init,
        "build": cmd_build,
        "diff": cmd_diff,
        "list": cmd_list,
        "status": cmd_status,
    }

    commands[args.command](args)


if __name__ == "__main__":
    main()
