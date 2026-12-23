# Cap'n Jules' Bag of Tricks (v2.1)

![Cap'n Jules' Bag of Tricks](media/hero_pirate_bag_banner.png)

A zero-dependency Python 3.9+ toolkit that stops AI coding agents from burning tens of thousands of tokens on blind `find`/`ls` sweeps, giant tool-schema dumps, whole-file reads, bloated git diffs, raw JSON blobs, noisy build logs, and unsafe `-h` probes, while keeping heavy jobs off each other on Linux.

No pip packages. No background daemon chewing your drives. Pure Python stdlib + SQLite FTS5 + two tiny JSON caches.

> **Saved you tokens or API bills?**
> This toolkit is free, MIT-licensed, and built from real multi-machine agent workflows — no SaaS, no paywalls, no dependencies. If it saves your agents time or money and you want to toss a coin in the tip jar:
>
> - **Cash App:** [`$jollyroger1480`](https://cash.app/$jollyroger1480)
> - **Bitcoin (BTC):** `bc1qydycnf5pjhez5d0mrgmmumyv2g5nc63mwet89j`
> - **Follow along:** [@jollyroger1480 on X](https://x.com/jollyroger1480)

## 60-Second Launch Demo (1080p)

<video src="https://raw.githubusercontent.com/jollyroger1480/capn-jules-bag-of-tricks/main/media/capn_jules_bag_of_tricks_launch_1080p.mp4" controls width="100%"></video>

- Direct video: [capn_jules_bag_of_tricks_launch_1080p.mp4](https://github.com/jollyroger1480/capn-jules-bag-of-tricks/raw/main/media/capn_jules_bag_of_tricks_launch_1080p.mp4) · [English `.srt`](media/capn_jules_bag_of_tricks_launch.srt)

## The problem

Open a fresh session with Claude Code, Antigravity, Cursor, Grok, or Codex on a multi-project rig and the same things eat your context window before real work starts:

1. **Where is that project?** The agent runs `find`, `ls -la`, `ssh`, and reads five manifests across two boxes just to locate one folder.
2. **Which script do I run, and will `-h` break something?** Loading 40+ MCP tool schemas burns 18,000+ tokens. Worse, plenty of homemade ops scripts ignore `-h` and run live mutations when probed.
3. **Cold-start orientation, giant diffs, raw JSON, and whole-file dumps.** Opening a 600-line Python script to check one function, dumping a lockfile-heavy `git diff`, pasting a 50 KB API response, or reading 200 lines of ANSI progress bars blows through prompt budgets fast.
4. **Heavy jobs colliding and blind media checks.** Two jobs launch on the same GPU, nobody checks which port or process is busy, and bad H.264 encodes slip out without a bitrate-vs-level check.

## What is in the bag

One CLI (`bag`) backed by `~/.cache/bag-of-tricks/` (`locations.json`, `tools.json`, and SQLite FTS5 `search.db`):

| Command | What it does |
|---|---|
| `bag find <words>` | Sub-millisecond SQLite FTS5 + `mtime`-cached search across local projects, AI model weights, static paths, and parallel SSH hosts. |
| `bag tool <words>` | Ranked search with stemming across local CLIs (`~/bin`, `~/scripts`, `~/.local/bin`) and MCP wrapper folders, with static danger flags. |
| `bag ctx [repo]` | One-shot ~400-token session cold-start pack: branch, dirty/untracked counts, top 12 changed paths, last 5 commits, detected test/build command, README excerpt, and trimmed codemap. |
| `bag map [dir]` | Incremental `(mtime_ns, size)` AST & shell codemap: module docstrings, CLI flags, subcommands, public signatures, and hazard tags. |
| `bag slice <file> <symbol>` | Extracts one Python function, class, or `Class.method` (+ imports and line numbers) instead of reading the whole file. Supports `--list` and shell/JS fallback. |
| `bag diff [base] [--staged]` | Smart `git diff` that skips binaries, lockfiles (`package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `Cargo.lock`, `poetry.lock`, `uv.lock`), minified bundles, and `.map` files, maps Python hunks to enclosing AST symbols, and caps output at `--max-tokens`. |
| `bag json [file \| -]` | Infers a compact structural schema, prints raw vs peek token savings, and renders arrays of dicts (or top-level lists like `entries`/`tools`/`items`) as a pipe table with 48-char cell caps. |
| `bag log [file \| -]` | Strips ANSI escapes and `\r` progress bars, deduplicates repeated lines (`(xN)`), and extracts `±context` windows around real errors/tracebacks. |
| `bag ports [--top N]` | Listening TCP ports (`ss -tulpn` with `/proc/net/tcp` + `tcp6` fallback), top N active CPU/RAM processes (excluding kernel/idle noise), and local AMD/NVIDIA GPU busy percentage. |
| `bag media <file>` | 4-line `ffprobe` spec card (resolution, CFR/VFR FPS, codec, profile@level, H.264 Annex A level bitrate check, color/pix_fmt, duration, size, audio, subtitle langs), plus optional `--sheet OUT.jpg` (4x4 grid) and `--crop OUT.png [--at SEC]` (640x360 center crop). |
| `bag guard [opts] -- <cmd>` | Universal `flock` mutex + `nice -n 15` + `ionice -c 3` + `--min-free-mb` RAM check. Holds the lock in the parent across `subprocess.run()` (immune to Python 3 PEP 446 `O_CLOEXEC` lock drops). |
| `bag fleet status \| pick \| sync` | Parallel multi-machine health probe, least-loaded host picker, and dry-run-first `rsync` (auto-excludes secrets and caches). |
| `bag scrub [dir]` | Pre-commit secret & custom blocklist scanner (redacted output, non-zero exit) plus safe `--clean-junk` for `__pycache__`/`*.bak`/`*.swp`. |
| `bag hooks install [repo]` | Installs idempotent `pre-commit` (`bag scrub --staged .`) and `post-commit`/`post-merge` (background `bag map`) git hooks. |
| `bag doctor` | Checks index freshness, FTS5 status, broken symlinks in tool dirs, >85% disk usage warnings, and fleet reachability. |
| `bag refresh` | Incrementally refreshes locations (parallel SSH), tools, and SQLite FTS5 `search.db`. |
| `bag bench` | Runs a reproducible local token & latency benchmark across `find`, `tool`, `slice`, and `log`. |

### Optional companion CLIs

The toolkit runs with zero external dependencies, and pairs cleanly with these optional companion CLIs when installed on `PATH`:

- `ast-grep` — fast AST-aware structural code search and rewrites.
- `difft` (Difftastic) — structural, syntax-aware diffs (great alongside `bag diff`).
- `scc` — fast lines-of-code and language/complexity stats.
- `fd` — fast gitignore-aware file finder.
- `yq` — command-line YAML, JSON, XML, and TOML processor.
- `sd` — clean literal and regex find-and-replace CLI.
- `biome` — fast JS, TS, JSON, and CSS linter and formatter.
- `repomix` — packs a repository into a single AI-friendly context file.
- `serena` — LSP-backed semantic symbol search and editing MCP server.

**Credits / Upstream companion repos:**
- `ast-grep`: https://github.com/ast-grep/ast-grep
- `difft` / Difftastic: https://github.com/Wilfred/difftastic
- `scc`: https://github.com/boyter/scc
- `fd`: https://github.com/sharkdp/fd
- `yq`: https://github.com/mikefarah/yq
- `sd`: https://github.com/chmln/sd
- `biome`: https://github.com/biomejs/biome
- `repomix`: https://github.com/yamadashy/repomix
- `serena`: https://github.com/oraios/serena

### Static danger flags (never runs `-h`)

The tool indexer reads source text with Python's `ast` module and regex. It never executes a binary and never passes `--help`. It stamps warnings onto the index so an agent sees the hazard before running anything:

- `[runs-on-h]` Script runs at top-level or `__main__` with no `argparse` / `getopts` / `--help` handling.
- `[paid-api]` References paid API endpoints (OpenAI, Anthropic, xAI, Exa, fal.ai, ElevenLabs, Firecrawl, etc.).
- `[live-write]` Contains live remote write, delete, publish, or force-push calls.
- `[desktop-control]` Synthesizes mouse, keyboard, or window actions on a live desktop.

### Gentle on drives and sleeping machines

- **Incremental `mtime` cache:** Unchanged project folders are skipped via `(dir_mtime, manifest_mtime)`.
- **Parallel SSH with 2-second timeout:** Remote scans run in parallel under `ionice -c 3 nice -n 19`. Sleeping boxes are skipped in 2 seconds with their cached paths preserved. Never triggers Wake-on-LAN.
- **Once-daily off-peak timer:** Optional systemd user timer refreshes once a day at 04:15 AM (`Nice=19`, `IOSchedulingClass=idle`, `CPUQuota=15%`, `MemoryMax=128M`).

### H.264 level check details (`bag media`)

`bag media` checks video stream bitrate against ITU-T H.264 Annex A Table A-1 caps relative to High profile: Main/Baseline/Extended at 0.8x, High at 1.0x, High 10 at 2.4x, and High 4:2:2 / 4:4:4 at 3.2x. It skips checks cleanly when `level <= 0` (such as ffprobe's `-99`) or `bit_rate` is non-numeric, and reports `WARN` instead of `FAIL` when falling back to container-level bitrate.

## Real benchmark (`bag bench --projects 100 --tools 150`)

Run it yourself right after cloning:

```bash
./bin/bag bench --projects 100 --tools 150
```

Measured output on a Linux workstation (Python 3.12, SQLite FTS5):

| Operation | Naive approach | Bag of Tricks | Savings |
|---|---:|---:|---:|
| Project + tool discovery (100 projects, 150 tools) | 32,106 tokens | **151 tokens** (1.07 ms FTS5 query) | **99.5% saved** |
| Read one function (`bag slice`) | 1,359 tokens | **144 tokens** | **89.4% saved** |
| Inspect noisy build/render error (`bag log`) | 7,845 tokens | **48 tokens** | **99.4% saved** |

Warm incremental `bag refresh` across 100 local projects skipped 100/100 unchanged folders in **~9 ms** (including FTS5 rebuild). Across a multi-box Linux fleet over LAN SSH (100+ indexed locations), an incremental refresh finishes in **0.19 seconds**.

On this repo during v2.1 testing, `bag diff --max-tokens 300` trimmed a 23,779-token raw diff (with two binary PNGs skipped and Python hunks annotated with enclosing function names) down to ~266 tokens (98.9% saved). Piping `bag ctx . --json` into `bag json -` cut 985 tokens down to 107 tokens (89.1% saved). Running `bag media` on the repo's 1080p launch video caught an H.264 High@L4.0 bitrate overshoot (`25.50 > 25.00 Mbps`).

## Quick install (30 seconds)

```bash
git clone https://github.com/jollyroger1480/capn-jules-bag-of-tricks.git
cd capn-jules-bag-of-tricks
./install.sh
```

Add the daily 4:15 AM low-I/O background updater:

```bash
./install.sh --systemd
```

Edit `~/.config/bag-of-tricks/config.json` with your project roots, script dirs, and optional SSH hosts, then run:

```bash
bag refresh
bag doctor
bag ctx .
bag ports
```

## Wire it into your AI agents

Drop [AGENTS_SNIPPET.md](AGENTS_SNIPPET.md) into your `AGENTS.md` or `CLAUDE.md` so every session uses `bag` first instead of crawling your hard drives or dumping giant diffs and logs.

## Run the tests

```bash
python3 -m pytest -q
```

## License

MIT. Built by Cap'n Jules ([@jollyroger1480](https://x.com/jollyroger1480)).
