## Discovery and efficiency rule (Cap'n Jules' Bag of Tricks v2.1)

Before running `find`, `ls -R`, SSH directory sweeps, raw `git diff`, whole-file reads, or dumping JSON blobs and build logs:

1. Cold-start any repo in one call: `bag ctx <repo>`
2. Look up projects, models, or remote host paths: `bag find <keywords>`
3. Look up CLI scripts or MCP wrappers: `bag tool <keywords>`
4. Scan signatures, flags, and hazards in a repo: `bag map <repo> --print`
5. Read one function or class instead of a whole file: `bag slice <file> <symbol>`
6. Review changes without lockfiles or binaries: `bag diff [base] [--staged]`
7. Inspect large JSON files or API payloads: `bag json <file|->`
8. Strip progress bars and pull just the error window from logs: `bag log <logfile>`
9. Check listening ports, busy processes, and GPU load: `bag ports`
10. Check video/audio specs, H.264 levels, contact sheets, and crops: `bag media <file>`
11. Serialize heavy GPU or compile jobs safely: `bag guard --lock gpu --min-free-mb 4096 -- <cmd>`
12. Pick the quietest host on the LAN before a heavy build: `bag fleet pick`
13. Scan for leaks before committing or pushing: `bag scrub .` (or `bag hooks install .`)
14. Respect danger flags (`[runs-on-h]`, `[paid-api]`, `[live-write]`, `[desktop-control]`). Never pass `-h` to a `[runs-on-h]` script.

Optional companion CLIs (use when installed on `PATH`):
- `ast-grep` for AST-aware code search and rewrites
- `difft` for syntax-aware structural diffs
- `scc` for fast line and complexity counts
- `fd` for fast `.gitignore`-aware file lookups
- `yq` for YAML, JSON, XML, and TOML edits
- `sd` for clean literal and regex find-and-replace
- `biome` for fast JS, TS, JSON, and CSS linting and formatting
- `repomix` for packing a repo into one snapshot
- `serena` for LSP-backed semantic symbol search and edits (MCP)
