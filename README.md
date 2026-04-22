# worktree-graph

Worktree-native knowledge graphs with semantic diffing.

Build, store, and compare code knowledge graphs across git worktrees. Instead of rebuilding a monolithic graph every time you switch branches, `worktree-graph` maintains per-worktree snapshots in a shared SQLite store and lets you diff them — not just "what files changed" but "what concepts, relationships, and coupling shifted."

## Install

```bash
pip install worktree-graph
```

For all 25 supported languages:

```bash
pip install worktree-graph[all-languages]
```

## Quick start

```bash
# Inside any git repo
wt-graph init

# Build a graph for the current worktree
wt-graph build

# Switch to (or create) another worktree and build there too
git worktree add ../feature-branch feature-branch
cd ../feature-branch
wt-graph build

# Compare the two
wt-graph diff main feature-branch
```

## Commands

| Command | Description |
|---------|-------------|
| `wt-graph init` | Initialize storage in the current git repo |
| `wt-graph build [path]` | Build/rebuild the graph for the current worktree |
| `wt-graph diff <old> <new>` | Compare graphs between two worktrees |
| `wt-graph list` | List worktrees with graph snapshots |
| `wt-graph status` | Show current worktree's graph stats |

## What the diff shows you

Beyond added/removed nodes and edges, `wt-graph diff` computes:

- **Coupling deltas** — which files became more/less connected to the rest of the codebase
- **Concept drift** — nodes whose relationship profile changed significantly (e.g., a class that now talks to a new module)
- **New bridges** — entirely new connections between previously unrelated parts of the code
- **Confidence shifts** — edges that moved between EXTRACTED/INFERRED/AMBIGUOUS

## How it works

The AST extraction layer is vendored from [Graphify](https://github.com/safishamsi/graphify) (MIT license) — tree-sitter-based, deterministic, supports 25+ languages. What's new is the storage and diffing layer:

- **SQLite in `.git/worktree-graph/`** — shared across all worktrees via `git rev-parse --git-common-dir`
- **Per-worktree snapshots** — each `wt-graph build` creates a timestamped snapshot tagged with the worktree name, branch, and commit SHA
- **SQL-powered diffing** — comparing snapshots is set operations on the nodes/edges tables, not tree-matching algorithms

## Supported languages

Python, JavaScript, TypeScript, Java, C, C++, Ruby, C#, Kotlin, Scala, PHP, Lua, Swift, Dart, Julia, Verilog/SystemVerilog, Vue, Svelte, and Blade templates.

## License

MIT — see [LICENSE](LICENSE).

AST extraction modules vendored from Graphify under MIT license — see [LICENSE-GRAPHIFY](LICENSE-GRAPHIFY).
