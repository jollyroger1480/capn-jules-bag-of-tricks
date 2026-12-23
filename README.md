# Cap'n Jules' Bag of Tricks (v2.1)

![Cap'n Jules' Bag of Tricks](media/hero_pirate_bag_banner.png)

I got tired of watching coding agents burn 32,000 tokens before writing a single line of code. Open a fresh chat on a multi-PC Linux setup and the same routine starts up every time: `find`, `ls -la`, SSH hops, 150 tool schemas dumped into context, a 600-line Python file opened top-to-bottom for one function, a lockfile-bloated `git diff`, and 200 lines of ANSI progress bars when a build breaks.

This repo is the single CLI (`bag`) I built to stop that. It runs on Python 3.9+ standard library and SQLite FTS5, with two tiny JSON caches on disk (`locations.json` and `tools.json`) and zero pip installs.

> **Tip jar**
> This toolkit is MIT licensed and free. If it saves your agents tokens or keeps your API bill down, you can drop a coin in the jar:
>
> - Cash App: [`$jollyroger1480`](https://cash.app/$jollyroger1480)
> - Bitcoin (BTC): `bc1qydycnf5pjhez5d0mrgmmumyv2g5nc63mwet89j`
> - X: [@jollyroger1480](https://x.com/jollyroger1480)

## 60-second demo (1080p)

<video src="https://raw.githubusercontent.com/jollyroger1480/capn-jules-bag-of-tricks/main/media/capn_jules_bag_of_tricks_launch_1080p.mp4" controls width="100%"></video>

- Direct video: [capn_jules_bag_of_tricks_launch_1080p.mp4](https://github.com/jollyroger1480/capn-jules-bag-of-tricks/raw/main/media/capn_jules_bag_of_tricks_launch_1080p.mp4) ([English .srt](media/capn_jules_bag_of_tricks_launch.srt))

## Why I built it

If you run more than one Linux machine, a folder full of homemade scripts, and a handful of MCP servers, four things go sideways in almost every agent session:

1. The agent forgets where last month's project lives and crawls two drives over SSH to find it.
2. Loading 40+ MCP tool schemas eats 18,000+ tokens right at startup. Even worse, plenty of homemade scripts sitting in `~/scripts` do not parse `-h`. An agent probes `script.py -h` to check the flags, and the script runs live.
3. Routine reads blow the context window. Reading a whole file for one helper, dumping raw JSON responses, or pasting an uncleaned compiler log costs thousands of tokens for ten lines of signal.
4. Heavy jobs step on each other. Two GPU renders start at once and freeze the desktop, or a bad H.264 encode slips out without anyone checking bitrate against profile level.

## Commands in the bag

Everything runs through `bag`, backed by `~/.cache/bag-of-tricks/` (`locations.json`, `tools.json`, and SQLite FTS5 `search.db`):

| Command | What it does |
|---|---|
| `bag find <words>` | Sub-millisecond SQLite FTS5 search over local projects, AI model folders, static paths, and parallel SSH hosts. |
| `bag tool <words>` | Stemmed BM25 search across local CLIs (`~/bin`, `~/scripts`, `~/.local/bin`) and MCP wrapper folders, stamped with static danger flags. |
| `bag ctx [repo]` | Single ~400-token cold-start pack: branch, dirty/untracked counts, top 12 changed paths, last 5 commits, detected test command, README lead, and trimmed codemap. |
| `bag map [dir]` | Incremental `(mtime_ns, size)` AST and shell codemap listing docstrings, CLI flags, subcommands, public signatures, and hazard tags. |
| `bag slice <file> <symbol>` | Pulls one Python function, class, or `Class.method` with imports and line numbers instead of reading the whole file. Includes `--list` and shell/JS fallback. |
| `bag diff [base] [--staged]` | Strips binaries, lockfiles (`package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `Cargo.lock`, `poetry.lock`, `uv.lock`), minified bundles, and `.map` files, maps Python hunks to enclosing AST symbols, and caps tokens with `--max-tokens`. |
| `bag json [file \| -]` | Infers a compact schema, reports raw vs peek token savings, and prints arrays of dicts (or top-level lists like `entries`, `tools`, `items`) as a pipe table capped at 48 chars per cell. |
| `bag log [file \| -]` | Strips ANSI escapes and `\r` progress bars, collapses repeated lines with `(xN)`, and keeps `±context` lines around actual errors and tracebacks. |
| `bag ports [--top N]` | Prints listening TCP ports (`ss -tulpn` with `/proc/net/tcp` and `tcp6` fallback), top active CPU/RAM processes without kernel/idle noise, and AMD/NVIDIA GPU busy percentage. |
| `bag media <file>` | Prints a 4-line `ffprobe` spec card (resolution, CFR/VFR FPS, codec, profile@level, H.264 Annex A bitrate check, color/pix_fmt, duration, size, audio, subtitle languages), plus optional `--sheet OUT.jpg` (4x4 grid) and `--crop OUT.png [--at SEC]`. |
| `bag guard [opts] -- <cmd>` | Holds a `flock` mutex in the parent across `subprocess.run()` (avoiding Python 3 PEP 446 `O_CLOEXEC` lock drops), applies `nice -n 15` and `ionice -c 3`, and waits for `--min-free-mb` RAM. |
| `bag fleet status \| pick \| sync` | Probes awake SSH hosts in parallel, picks the quietest box with `pick`, and runs dry-run-first `rsync` (`--apply` to transfer) that excludes secrets and caches. |
| `bag scrub [dir]` | Pre-commit secret and custom blocklist scanner (redacted output, non-zero exit) plus `--clean-junk` for `__pycache__`, `*.bak`, and `*.swp`. |
| `bag hooks install [repo]` | Installs idempotent `pre-commit` (`bag scrub --staged .`) and `post-commit`/`post-merge` (background `bag map`) git hooks. |
| `bag doctor` | Checks index freshness, FTS5 support, broken symlinks in tool dirs, >85% disk warnings, and fleet reachability. |
| `bag refresh` | Incrementally refreshes locations (parallel SSH), tools, and `search.db`. |
| `bag bench` | Runs the local token and latency benchmark on your own hardware. |

### Static danger flags (never runs `-h`)

The tool indexer parses Python with `ast` and shell scripts with regex. It never executes a file and never probes `--help`. Risky scripts get stamped right in the search output so an agent sees the warning first:

- `[runs-on-h]` executes at top level or `__main__` with no `argparse`, `getopts`, or `--help` handling
- `[paid-api]` calls paid API endpoints (OpenAI, Anthropic, xAI, Exa, fal.ai, ElevenLabs, Firecrawl, etc.)
- `[live-write]` performs live remote writes, deletes, publishes, or force-pushes
- `[desktop-control]` synthesizes mouse, keyboard, or window actions on a live desktop

### Light on disks and sleeping boxes

`bag refresh` skips unchanged folders using `(dir_mtime, manifest_mtime)` checks. Remote SSH scans run in parallel under `ionice -c 3 nice -n 19` with a 2-second timeout, so sleeping boxes keep their last cached paths without hanging or waking up via Wake-on-LAN. If you install the optional systemd timer (`./install.sh --systemd`), it refreshes once a day at 04:15 AM under `Nice=19`, `IOSchedulingClass=idle`, `CPUQuota=15%`, and `MemoryMax=128M`.

### H.264 level checks (`bag media`)

`bag media` checks stream bitrate against ITU-T H.264 Annex A Table A-1 caps relative to High profile: Main/Baseline/Extended at 0.8x, High at 1.0x, High 10 at 2.4x, and High 4:2:2 / 4:4:4 at 3.2x. It skips cleanly when `level <= 0` (such as ffprobe's `-99`) or `bit_rate` is non-numeric, and reports `WARN` rather than `FAIL` on container-level bitrate fallbacks.

## Pairing `bag` with 9 optional open-source CLIs

`bag` stays pure Python stdlib on its own. When you want structural refactors, fast formatting, or LSP symbol lookups, drop these 9 open-source tools onto `PATH` alongside it. Full credit goes to their authors:

- `ast-grep` ([ast-grep/ast-grep](https://github.com/ast-grep/ast-grep)) for AST-aware code search and rewrites
- `difft` / Difftastic ([Wilfred/difftastic](https://github.com/Wilfred/difftastic)) for syntax-aware structural diffs
- `scc` ([boyter/scc](https://github.com/boyter/scc)) for fast lines-of-code and complexity counts
- `fd` ([sharkdp/fd](https://github.com/sharkdp/fd)) for fast `.gitignore`-aware file lookups
- `yq` ([mikefarah/yq](https://github.com/mikefarah/yq)) for querying and editing YAML, JSON, XML, and TOML in place
- `sd` ([chmln/sd](https://github.com/chmln/sd)) for clean literal and regex find-and-replace
- `biome` ([biomejs/biome](https://github.com/biomejs/biome)) for fast JS, TS, JSON, and CSS linting and formatting
- `repomix` ([yamadashy/repomix](https://github.com/yamadashy/repomix)) for packing a repo into one AI-friendly snapshot when you actually need the whole tree
- `serena` ([oraios/serena](https://github.com/oraios/serena)) for LSP-backed semantic symbol search and cross-file renames over MCP

## Real benchmark (`bag bench --projects 100 --tools 150`)

Run it yourself right after cloning:

```bash
./bin/bag bench --projects 100 --tools 150
```

Measured on a Linux workstation (Python 3.12, SQLite FTS5):

| Operation | Naive approach | Bag of Tricks | Savings |
|---|---:|---:|---:|
| Project + tool discovery (100 projects, 150 tools) | 32,085 tokens | 68 tokens (1.37 ms FTS5 query) | 99.8% saved |
| Read one function (`bag slice`) | 1,359 tokens | 144 tokens | 89.4% saved |
| Inspect noisy build/render error (`bag log`) | 7,845 tokens | 48 tokens | 99.4% saved |

Warm incremental `bag refresh` over 100 local projects skipped 100/100 unchanged folders in ~9 ms including FTS5 rebuild. Over LAN SSH across a multi-box Linux fleet (100+ indexed locations), a cold refresh took 0.71 seconds and a warm refresh took 0.19 seconds.

During v2.1 testing on this repo, `bag diff --max-tokens 300` cut a 23,779-token raw diff (skipping two binary PNGs and annotating Python hunks with enclosing function names) down to ~266 tokens (98.9% saved). Piping `bag ctx . --json` into `bag json -` dropped 985 tokens to 107 (89.1% saved). Running `bag media` on my own launch video caught an H.264 High@L4.0 bitrate overshoot (`25.50 > 25.00 Mbps`) before upload.

## Quick install (30 seconds)

```bash
git clone https://github.com/jollyroger1480/capn-jules-bag-of-tricks.git
cd capn-jules-bag-of-tricks
./install.sh
```

Want the daily 4:15 AM low-I/O background refresh? Run `./install.sh --systemd` instead.

Edit `~/.config/bag-of-tricks/config.json` with your project roots, script folders, and optional SSH hosts, then run:

```bash
bag refresh
bag doctor
bag ctx .
bag ports
```

## Wire it into your AI agents

Copy [AGENTS_SNIPPET.md](AGENTS_SNIPPET.md) into your `AGENTS.md` or `CLAUDE.md` so Claude Code, Antigravity, Cursor, Codex, Grok, or Hermes reaches for `bag` before crawling disks or dumping raw logs.

## Tests

```bash
python3 -m pytest -q
```

## License

MIT. Built by Cap'n Jules ([@jollyroger1480](https://x.com/jollyroger1480)).
