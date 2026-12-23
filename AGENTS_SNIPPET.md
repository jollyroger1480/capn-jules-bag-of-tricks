## Discovery & efficiency rule (Cap'n Jules' Bag of Tricks v2.1)

Before running `find`, `ls -R`, SSH directory sweeps, raw `git diff`, whole-file reads, or dumping JSON blobs and long build logs:

1. Start a session in a repo with one call: `bag ctx <repo>`
2. Locate projects, models, or remote host paths first: `bag find <keywords>`
3. Locate CLI scripts or MCP wrappers first: `bag tool <keywords>`
4. Scan a repo's scripts, flags, and signatures in one shot: `bag map <repo> --print`
5. Read one function or class instead of a whole file: `bag slice <file> <symbol>`
6. Review changes without lockfiles/binaries and with Python AST symbol summaries: `bag diff [base] [--staged]`
7. Peek at large JSON payloads or API responses: `bag json <file|->`
8. Compact noisy build or render logs before inspecting errors: `bag log <logfile>`
9. Check listening TCP ports, active processes, and GPU load: `bag ports`
10. Inspect video/audio specs (plus H.264 level check, contact sheet, center crop): `bag media <file>`
11. Serialize heavy GPU/compile jobs safely: `bag guard --lock gpu --min-free-mb 4096 -- <cmd>`
12. Pick the least-loaded host before heavy builds: `bag fleet pick`
13. Before committing or publishing, scan for leaks: `bag scrub .` (or `bag hooks install .`)
14. Respect every danger flag (`[runs-on-h]`, `[paid-api]`, `[live-write]`, `[desktop-control]`). Never pass `-h` to a `[runs-on-h]` tool.

Optional companion CLIs (use when installed on `PATH`):
- `ast-grep` for AST-aware code search/rewrite
- `difft` for structural diffs
- `scc` for fast code stats
- `fd` for fast gitignore-aware file search
- `yq` for YAML/JSON/XML/TOML queries and edits
- `sd` for fast literal/regex find-and-replace
- `biome` for JS/TS/JSON/CSS linting and formatting
- `repomix` for packing a repo into one context bundle
- `serena` for LSP-backed semantic symbol search/edits (MCP)
