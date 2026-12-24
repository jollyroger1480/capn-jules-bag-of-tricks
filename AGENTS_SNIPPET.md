## Discovery and efficiency rule (Cap'n Jules' Bag of Tricks v2.5)

Before running `find`, `ls -R`, SSH directory sweeps, raw `git diff`, whole-file reads, or dumping JSON blobs and build logs:

1. Cold-start any repo in one call: `bag ctx <repo>`
2. Look up projects, models, or remote host paths: `bag find <keywords>`
3. Look up CLI scripts or MCP wrappers: `bag tool <keywords>`
4. Scan signatures, flags, and hazards in a repo or one script: `bag map <repo|file> --print`
5. Read functions, classes, or a line range instead of a whole file: `bag slice <file> <symbol...>` or `bag slice <file> 120-180` (`--callers` adds who uses them); works for Python, Rust, C, C++, assembly, shell, JS, and TS
6. Review changes without lockfiles or binaries: `bag diff [base] [--staged]`
7. Inspect large JSON files or API payloads: `bag json <file|->`
8. Strip progress bars and pull just the error window from logs: `bag log <logfile>`
9. Check listening ports, busy processes, and GPU load: `bag ports`
10. Check video/audio specs, H.264 levels, contact sheets, and crops: `bag media <file>`
11. Serialize heavy GPU or compile jobs safely: `bag guard --lock gpu --min-free-mb 4096 -- <cmd>`
12. Pick the quietest host on the LAN before a heavy build: `bag fleet pick`
13. Scan for leaks before committing or pushing: `bag scrub .` (or `bag hooks install .`); `--strict` also fails on files it could not scan
14. Search file contents: `bag grep <pattern> [path]` (`-F` literal, `-g '*.py'`)
15. Find where a symbol is defined and used: `bag refs <symbol> [path]`
16. See a folder's layout: `bag tree [dir]`
17. See the structure of one file: `bag outline <file>`
18. Profile a CSV or TSV: `bag csv <file|->`
19. See what changed lately: `bag recent [dir]`
20. Run a build or test and get only the result, errors, and tail: `bag run -- <cmd>`, or `bag run --test` for the repo's own tests
21. Go from a traceback or compiler error to the failing lines: `bag err <file|->`
22. Check a systemd unit and its log: `bag svc <unit>` (no unit lists the failed ones)
23. Check cores, RAM, swap, GPU, and disks of this machine: `bag sys`
24. Wait for a process, unit, or log line instead of a `sleep` or `pgrep -f` loop: `bag wait pid <N>`, `bag wait cmd <regex>`, `bag wait unit <name>`, `bag wait log <file> <regex>` (`-t` seconds, exit 124 when time is up)
25. Check every machine at once: `bag fleet status`; compare a file or folder across them: `bag fleet diff <path>`
26. Get the state of a benchmark contest folder: `bag floor [project]`
27. Respect danger flags (`[runs-on-h]`, `[paid-api]`, `[live-write]`, `[desktop-control]`). Never pass `-h` to a `[runs-on-h]` script.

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
