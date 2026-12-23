I got sick of watching AI coding agents burn 32,000 tokens and half a minute before writing line one.

If you run more than one Linux box, a pile of homemade scripts, and a few MCP servers, you have seen this movie. You open a fresh chat to tweak a project from last month. The agent runs `find`, runs `ls`, hops over SSH, opens five YAML files, dumps 150 tool schemas into the prompt, pulls a raw `git diff` packed with lockfiles, reads a 400-line Python script top-to-bottom to check one function, and pastes 200 lines of ANSI progress bars when a build fails.

Worse, plenty of quick ops scripts sitting in `~/scripts` never bothered with `argparse`. An agent tries `script.py -h` just to read the flags, and the script runs live.

I bundled the fixes into one zero-dependency Python 3.9+ CLI called `bag` (Cap'n Jules' Bag of Tricks v2.2, MIT licensed). No pip installs, no background daemon grinding your drives. Just Python stdlib, SQLite FTS5, and two small JSON caches in `~/.cache/bag-of-tricks/`.

## Real numbers on local hardware

You do not have to take my word for it. Clone the repo and run `bag bench --projects 100 --tools 150` on your own box. On my Linux workstation (Python 3.12, SQLite FTS5), here is what came back:

- Blind project walk plus manifest reads plus full tool-schema dump took 32,085 tokens (10.52 ms walk). `bag find` plus `bag tool` over SQLite FTS5 returned the top 5 ranked matches each in 68 tokens (8.97 ms incremental `mtime` refresh skipping 100/100 unchanged folders, 1.37 ms query). That cuts discovery by 99.8%.
- Pulling one function plus top-level imports with `bag slice` dropped a 1,359-token script to 144 tokens (89.4% saved).
- Stripping ANSI codes, collapsing `\r` progress bars, deduplicating repeated lines, and keeping only the error window with `bag log` cut a 7,845-token noisy build log down to 48 tokens (99.4% saved).
- During v2.1 testing on this repo, `bag diff --max-tokens 300` trimmed a 23,779-token raw diff to ~266 tokens (98.9% saved), and piping `bag ctx . --json` into `bag json -` dropped 985 tokens to 107 (89.1% saved).

Across a multi-box Linux fleet over LAN SSH (100+ indexed locations and local model weights), a cold `bag refresh` finishes in 0.71 seconds. A warm incremental refresh finishes in 0.19 seconds.

## 30-second setup

Clone the repo and run the installer. It symlinks `bag` into `~/.local/bin/bag` and writes a starter config at `~/.config/bag-of-tricks/config.json`:

```bash
git clone https://github.com/jollyroger1480/capn-jules-bag-of-tricks.git
cd capn-jules-bag-of-tricks
./install.sh
```

If you want a quiet once-a-day refresh instead of running it by hand, pass `--systemd`:

```bash
./install.sh --systemd
```

That installs `bag-of-tricks-refresh.timer` for 04:15 AM under `Nice=19`, `IOSchedulingClass=idle`, `CPUQuota=15%`, and `MemoryMax=128M`.

Next, edit `~/.config/bag-of-tricks/config.json` with your local project roots, model folders, script directories, MCP folder, and optional SSH hosts. Then run:

```bash
bag refresh
bag doctor
bag bench --projects 100 --tools 150
```

## Getting your agents to actually use it

Installing a CLI does nothing if your agent keeps reaching for `find` and `cat`. Copy `AGENTS_SNIPPET.md` straight into your `AGENTS.md` or `CLAUDE.md` so Claude Code, Antigravity, Cursor, Codex, Grok, or Hermes follows the same loop:

1. Start a session in any repo with `bag ctx .` instead of reading half the tree.
2. Look up projects, models, or remote paths with `bag find <words>`, and scripts or MCP wrappers with `bag tool <words>`.
3. Scan signatures and flags with `bag map . --print`, then read just one symbol with `bag slice <file> <symbol>`.
4. Trim noise with `bag diff`, `bag json -`, and `bag log`.
5. Check load with `bag ports` or `bag fleet pick`, lock heavy GPU runs with `bag guard`, and catch leaks before commit with `bag scrub` and `bag hooks install .`.

## How the 29 commands work in practice

### `bag find` and `bag refresh`

Instead of letting an agent walk your drives, `bag find` queries `search.db` (stdlib SQLite FTS5 with BM25 ranking) built from `locations.json`:

```bash
bag refresh
bag find scene assembly
bag find --kind project --host archive-box media
```

It stays gentle on drives because `bag refresh` checks `(dir_mtime, manifest_mtime)` and skips unchanged folders. Remote SSH hosts scan in parallel under `ionice -c 3 nice -n 19` with a 2-second timeout. Sleeping machines time out cleanly and keep their last cached paths. It never sends Wake-on-LAN packets and never spins up idle USB backup drives.

### `bag tool`

Loading 40+ MCP tool schemas into every prompt burns 18,000+ tokens and hurts tool choice. `bag tool` indexes `~/bin`, `~/scripts`, `~/.local/bin`, and MCP wrapper directories once, then runs a stemmed BM25 query so the agent loads only the matching wrapper.

Before indexing a script, `bag tool` reads Python with `ast` and shell scripts with regex. It never runs the file and never probes `-h`. Risky scripts get stamped right in the output:

- `[runs-on-h]` means no `argparse`, `getopts`, or `--help` handling was found, so never test it with `-h`
- `[paid-api]` flags paid external API calls
- `[live-write]` flags remote writes, deletes, publishes, or force-pushes
- `[desktop-control]` flags live mouse, keyboard, or window automation

```bash
bag tool upscale video
bag tool --danger runs-on-h
```

### `bag ctx`, `bag map`, and `bag slice`

When a session starts in a repo, `bag ctx .` prints one ~400-token pack (default 2,400 chars): current branch, dirty and untracked counts, top 12 changed paths, last 5 commits, detected test command, README lead paragraph, and a trimmed codemap.

`bag map` parses Python with `ast` and shell scripts with regex into `<repo>.map`, cached by `(mtime_ns, size)`. Each entry lists the first docstring line, CLI flags, subcommands, public signatures, and hazard tags.

Once you see the symbol name in the map, `bag slice` pulls only that function, class, or `Class.method` with top-level imports and line numbers (plus `--list` and shell/JS fallback):

```bash
bag ctx . --max-chars 2400
bag map . --print --max-chars 4000
bag slice bag_of_tricks/slicer.py --list
bag slice bag_of_tricks/slicer.py slice_symbol
```

### `bag grep`, `bag refs`, `bag tree`, `bag outline`, `bag csv`, `bag recent`, and `bag run`

New in v2.2, for the lookups an agent makes all day:

- `bag grep <pattern>` searches file contents, groups the hits per file, and names the function each hit sits in.
- `bag refs <symbol>` shows where a symbol is defined and who uses it.
- `bag tree` prints a folder's layout with file counts and sizes.
- `bag outline <file>` lists the headings, keys, or symbols of one file.
- `bag csv <file>` profiles the columns of a CSV or TSV and prints a few rows.
- `bag recent` shows uncommitted paths and the last commits.
- `bag run -- <cmd>` runs a command, prints the exit code, errors, and last lines, and keeps the full output in a log.

```bash
bag grep "def main" -g '*.py'
bag refs slice_symbol
bag run -- python3 -m pytest -q
```

### `bag err`, `bag svc`, `bag sys`, and `bag stats`

Also new in v2.2:

- `bag err` takes a traceback or compiler error and prints the source around the failing lines. It opens only files inside the project.
- `bag svc <unit>` shows the state of a systemd unit and its last relevant log lines. Without a unit it lists the failed ones.
- `bag sys` shows cores, load, RAM, swap, GPU, and disks in one call.
- `bag stats` shows how often each command ran and an estimate of the tokens saved. The counter stays on your machine and records no arguments.

There is also an optional hint hook for AI agents. When an agent is about to `cat` a huge log or run a raw `git diff`, it adds one line that names the cheaper `bag` command. It never blocks anything. `bag hooks agent` prints the setup.

### `bag diff`, `bag json`, and `bag log`

`bag diff` runs `git diff` (or `--cached` with `--staged`), drops binaries, lockfiles (`package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `Cargo.lock`, `poetry.lock`, `uv.lock`), minified bundles, and `.map` files, and tags Python hunks with their enclosing function or class name.

`bag json` reads a file or stdin (`-`), infers the schema, prints raw vs peek token savings, and renders arrays of dicts (or top-level lists like `entries`, `tools`, `items`) as a compact pipe table with 48-char cell caps.

`bag log` strips ANSI escapes, collapses `\r` redraws, removes tqdm and ffmpeg progress spam, deduplicates repeated lines with `(xN)`, and prints only the `±12` lines around real errors and tracebacks.

```bash
bag diff --staged --max-tokens 1200
cat response.json | bag json - --rows 3
python3 build.py 2>&1 | bag log
```

### `bag ports` and `bag media`

`bag ports` lists open TCP ports (`ss -tulpn` with `/proc/net/tcp` and `/proc/net/tcp6` fallback), the top active CPU and RAM processes without kernel noise, and AMD or NVIDIA GPU busy percentage.

`bag media <file>` prints a 4-line `ffprobe` spec card: resolution, CFR vs VFR FPS, codec, profile@level, bitrate checked against ITU-T H.264 Annex A Table A-1 caps (Main/Baseline 0.8x, High 1.0x, High 10 2.4x, High 4:2:2 and 4:4:4 3.2x relative to High), color space, pixel format, duration, size, audio streams, and subtitle languages. Unknown levels like `-99` skip cleanly, and container fallbacks emit `WARN` instead of `FAIL`. Running it on my own launch video caught an H.264 High@L4.0 overshoot (`25.50 > 25.00 Mbps`) before I uploaded it. Add `--sheet out.jpg` for a 4x4 grid or `--crop out.png --at 15` for a 640x360 center crop.

```bash
bag ports --top 6
bag media media/capn_jules_bag_of_tricks_launch_1080p.mp4 --sheet /tmp/sheet.jpg --crop /tmp/crop.png --at 15
```

### `bag guard`

Launch two local AI renders or heavy compiles on the same GPU and you either OOM VRAM or lock up the desktop.

One Python 3 gotcha bit me while writing this: calling `os.execvpe()` after `os.open()` trips PEP 446 (`O_CLOEXEC`), which silently closes the lock file descriptor before the child starts and drops your `flock`. `bag guard` avoids that by holding `fcntl.flock` in the parent across `subprocess.run()`, wrapping the child in `nice -n 15` and `ionice -c 3`, and waiting until `--min-free-mb` RAM is free.

```bash
bag guard --lock gpu_compute --min-free-mb 4096 -- python3 render.py
```

### `bag fleet`, `bag scrub`, `bag hooks`, `bag doctor`, and `bag bench`

The last five commands cover multi-box routing, leak checks, and repo upkeep:

- `bag fleet status | pick | sync` probes awake SSH hosts in parallel (load, RAM, disk, GPU), picks the least-loaded box, and runs dry-run-first `rsync` (`--apply` to transfer) that excludes `.env`, `*.key`, `*.pem`, `.git`, and caches.
- `bag scrub .` scans for leaked API keys, private PEM files, `.env` files, and custom `--blocklist` terms (redacted output, non-zero exit). Pass `--staged` in git hooks or `--clean-junk --apply` to clear `__pycache__`, `*.bak`, and `*.swp`.
- `bag hooks install .` writes idempotent `pre-commit` (`bag scrub --staged .`) and `post-commit`/`post-merge` (background `bag map`) git hooks.
- `bag doctor` checks index freshness, FTS5 support, broken symlinks, >85% disk warnings, and fleet reachability (`--no-fleet` to skip SSH).
- `bag bench --projects 100 --tools 150` re-runs the token and latency benchmark anytime.

```bash
bag fleet pick --min-free-mb 4096
bag fleet sync ./dist /srv/app/dist --apply
bag scrub . --clean-junk --apply
bag hooks install .
bag doctor
```

## Pairing `bag` with 9 optional open-source coding CLIs

`bag` has zero external dependencies. When you want AST rewrites, fast formatting, or compiler-grade symbol lookups, put these 9 prebuilt open-source CLIs on `PATH`. Full credit to the authors behind each repo:

1. `ast-grep` (https://github.com/ast-grep/ast-grep) for AST-aware code search and multi-file rewrites without fragile regex.
2. `difft` / Difftastic (https://github.com/Wilfred/difftastic) for syntax-aware structural diffs on tricky refactors.
3. `scc` (https://github.com/boyter/scc) for millisecond lines-of-code and complexity counts alongside `bag ctx .`.
4. `fd` (https://github.com/sharkdp/fd) for `.gitignore`-aware filename searches outside your indexed roots.
5. `yq` (https://github.com/mikefarah/yq) for querying or patching a single YAML, JSON, XML, or TOML key without dumping the whole file.
6. `sd` (https://github.com/chmln/sd) for predictable literal and regex find-and-replace once `bag slice` shows you the target lines.
7. `biome` (https://github.com/biomejs/biome) for millisecond JS, TS, JSON, and CSS linting and formatting.
8. `repomix` (https://github.com/yamadashy/repomix) for packing a repo into one snapshot when you genuinely need the full codebase.
9. `serena` (https://github.com/oraios/serena) for LSP-backed semantic symbol lookup and cross-file renames over MCP.

## Repo and tip jar

Everything is MIT licensed and runs on Python 3.9+ stdlib. Clone it, run `bag bench`, and stop paying models to rediscover your own hard drives.

- Repo: https://github.com/jollyroger1480/capn-jules-bag-of-tricks
- Cash App: https://cash.app/$jollyroger1480 (`$jollyroger1480`)
- Bitcoin (BTC): `bc1qydycnf5pjhez5d0mrgmmumyv2g5nc63mwet89j`
- X: `@jollyroger1480`
