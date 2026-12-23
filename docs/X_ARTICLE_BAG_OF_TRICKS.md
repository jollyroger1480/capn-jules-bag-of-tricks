# Cap'n Jules' Bag of Tricks v2.1: Cut AI Agent Context Waste by 99.8%

[HERO BANNER: media/hero_pirate_bag_banner.png]

I got tired of watching AI coding agents burn 32,000 tokens and half a minute just trying to remember where a project folder lives, what flags my own scripts take, or what error buried itself at the bottom of a 50 KB build log.

If you run more than one Linux machine, a pile of homemade scripts, and a few MCP servers, you already know the routine. You open a fresh chat and ask for an update on a project from last month. The agent runs `find`, runs `ls`, hops over SSH, reads five random YAML files, dumps 150 tool schemas into context, pulls a raw `git diff` full of lockfiles, opens a 400-line Python script top-to-bottom to read one function, and pastes 200 lines of ANSI progress bars when a build fails.

Worse, plenty of quick ops scripts sitting in `~/scripts` do not parse `-h`. An agent runs `script.py -h` to inspect the flags, and the script executes for real.

I fixed it with zero-dependency Python 3.9+ stdlib tools and bundled all 17 commands into one open-source MIT repo: **Cap'n Jules' Bag of Tricks v2.1** (`capn-jules-bag-of-tricks`).

## Architecture and real benchmark numbers

There are zero pip packages and no background daemon chewing your drives. `bag` runs on Python 3.9+ stdlib and SQLite FTS5, backed by two lightweight JSON caches (`locations.json` and `tools.json`) plus `search.db` in `~/.cache/bag-of-tricks/`.

You can verify the numbers on your own hardware in under a second with `bag bench --projects 100 --tools 150`:

- **Project + tool discovery:** Blind filesystem walk + manifest reads + full tool schema dump takes **32,085 tokens** (10.52 ms walk). `bag find` + `bag tool` backed by SQLite FTS5 returns the top 5 ranked matches each in **68 tokens** (8.97 ms incremental `mtime` refresh with 100/100 folders skipped, 1.37 ms query). That is a **99.8% reduction**.
- **Single-symbol code reads (`bag slice`):** Extracting one function plus top-level imports via Python's `ast` module drops a 1,359-token script to **144 tokens** (**89.4% saved**).
- **Build and render logs (`bag log`):** Stripping ANSI escapes, collapsing `\r` progress bars, deduplicating repeated lines, and keeping only the error traceback window cuts a 7,845-token noisy log down to **48 tokens** (**99.4% saved**).

On a multi-box Linux fleet (100+ indexed locations, local AI model weights, and tools over LAN SSH), a cold `bag refresh` takes 0.71 seconds. A warm incremental `bag refresh` takes **0.19 seconds**.

[IMAGE: media/benchmark_token_savings.png]

## Quick install and first run (30 seconds)

Clone the repo and run the installer. It symlinks `bag` into `~/.local/bin/bag` and drops a starter config at `~/.config/bag-of-tricks/config.json`:

```bash
git clone https://github.com/jollyroger1480/capn-jules-bag-of-tricks.git
cd capn-jules-bag-of-tricks
./install.sh
```

Want an optional off-peak background updater instead of remembering to refresh manually? Pass `--systemd` to install the user service and timer:

```bash
./install.sh --systemd
```

That wires `bag-of-tricks-refresh.timer` to run `bag refresh` once a day at 04:15 AM under `Nice=19`, `IOSchedulingClass=idle`, `CPUQuota=15%`, and `MemoryMax=128M`.

Next, set up your config and verify everything works:

1. Edit `~/.config/bag-of-tricks/config.json` with your local `project_roots`, `model_roots`, script `sources`, `mcp_servers_dir`, and optional `ssh_hosts`.
2. Run `bag refresh` to build the JSON caches and SQLite FTS5 `search.db`.
3. Run `bag doctor` to verify FTS5 support, index freshness, broken symlinks in tool directories, disk usage warnings (>85%), and SSH fleet reachability.
4. Run `bag bench --projects 100 --tools 150` to check the token and latency numbers on your box.

## Wire `bag` into your AI agents (`AGENTS_SNIPPET.md`)

Installing the CLI is half the win. The other half is telling your agents to use it before reaching for `find` or `cat`. Copy `AGENTS_SNIPPET.md` straight into your `AGENTS.md` or `CLAUDE.md` so Claude Code, Antigravity, Cursor, Codex, or Grok follows the same daily loop:

1. Start a session in any repo with `bag ctx .` instead of reading half the tree.
2. Locate projects, models, or remote paths with `bag find <words>`, and look up scripts or MCP wrappers with `bag tool <words>`.
3. Scan a repo's signatures and flags with `bag map . --print`, then pull only the target symbol with `bag slice <file> <symbol>`.
4. Inspect changes with `bag diff`, API payloads with `bag json -`, and failures with `bag log`.
5. Check box load with `bag ports` or `bag fleet pick`, serialize GPU work with `bag guard`, and catch leaks before commit with `bag scrub` and `bag hooks install .`.

## All 17 `bag` commands with practical examples

### 1. `bag find` and `bag refresh`: incremental fleet map in SQLite FTS5

Instead of letting an agent crawl your drives, `bag find` queries `search.db` (stdlib SQLite FTS5 with BM25 ranking) built from `locations.json`.

```bash
bag refresh
bag find scene assembly
bag find --kind project --host archive-box media
```

`bag refresh` stays light on your disks for three reasons:

- **Incremental `mtime` cache:** It checks each folder's modification time and manifest modification time (`project.yaml`, `pyproject.toml`, `package.json`, `Cargo.toml`, or `README.md`). Unchanged folders are skipped.
- **Parallel SSH scans with a 2-second timeout:** Remote hosts scan in parallel under `ionice -c 3 nice -n 19`. Sleeping machines time out cleanly in two seconds and keep their last cached paths. It never sends Wake-on-LAN packets and never wakes idle USB backup drives.
- **Once-daily off-peak timer:** Paired with `./install.sh --systemd`, your index stays current without periodic background storms.

### 2. `bag tool`: static CLI + MCP index with danger flags

Loading 40+ MCP tool schemas into every prompt wastes 18,000+ tokens and degrades tool selection. `bag tool` indexes your script folders (`~/bin`, `~/scripts`, `~/.local/bin`) and MCP wrapper directories once, then runs a stemmed BM25 lookup so the agent loads only the matching wrapper.

Before indexing a script, `bag tool` scans Python with `ast` and shell scripts with regex. It never executes the file and never probes `-h`. Any risky script gets stamped with static danger flags right in the output:

- `[runs-on-h]` No `argparse`, `getopts`, or `--help` handling detected. Never test it with `-h`.
- `[paid-api]` Calls a paid external API endpoint.
- `[live-write]` Runs live remote writes, deletes, publishes, or force-pushes.
- `[desktop-control]` Synthesizes mouse, keyboard, or window actions on a live desktop.

```bash
bag tool upscale video
bag tool --danger runs-on-h
```

[IMAGE: media/architecture_two_index.png]

### 3. `bag ctx`, `bag map`, and `bag slice`: cold-start once, read one function

When a session starts in a repo, `bag ctx .` emits a single compact pack (default 2,400 chars, ~400 tokens): current branch, dirty and untracked counts, top 12 changed paths, last 5 commits, detected test/build commands (`pytest`, `npm test`, `cargo test`, `go test`, `Makefile`), the first README paragraph, and a trimmed codemap excerpt.

`bag map` parses Python with `ast` and shell scripts with regex into `<repo>.map`, cached by `(mtime_ns, size)`. Each entry lists the file's first docstring line, CLI flags, subcommands, public signatures, and hazard tags.

Once the agent sees the symbol it needs in the map, `bag slice` pulls only that function, class, or `Class.method` along with top-level imports and line numbers (plus `--list` to inspect symbols or shell/JS fallback):

```bash
bag ctx . --max-chars 2400
bag map . --print --max-chars 4000
bag slice bag_of_tricks/slicer.py --list
bag slice bag_of_tricks/slicer.py slice_symbol
```

### 4. `bag diff` and `bag json`: strip lockfiles and raw API blobs

`bag diff` runs `git diff` (or `--cached` with `--staged`), drops binary diffs, lockfiles (`package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `Cargo.lock`, `poetry.lock`, `uv.lock`), minified `.min.js`/`.min.css` bundles, and `.map` source maps, then maps Python hunks to enclosing AST symbols. On this repo during v2.1 testing, `bag diff --max-tokens 300` dropped a 23,779-token raw diff down to ~266 tokens (98.9% saved) while summarizing hunks like `bag_of_tricks/guard.py: run_guarded (+60/-11)`.

`bag json` reads a file or stdin (`-`), infers a structural schema (`object{...}`, `array[N]<...>`), reports raw vs peek token savings, and prints arrays of dicts (or top-level lists like `entries`, `tools`, or `items`) as a pipe table with cells capped at 48 chars. Piping `bag ctx . --json` into `bag json -` cut 985 tokens to 107 (89.1% saved).

```bash
bag diff --staged --max-tokens 1200
cat response.json | bag json - --rows 3
```

### 5. `bag log`: stop feeding progress bars to LLMs

Pipe any messy render, compile, or test log into `bag log` (or pass a log file path). It strips ANSI escapes, collapses `\r` redraws, removes tqdm/ffmpeg/progress-bar spam, deduplicates repeated lines with `(xN)` counters, and returns only the `±12` line context around real errors and tracebacks.

```bash
python3 build.py 2>&1 | bag log
bag log /tmp/build.log -c 12 -m 80
```

### 6. `bag ports` and `bag media`: live box checks and video QA

`bag ports` prints listening TCP ports (`ss -tulpn` with `/proc/net/tcp` and `/proc/net/tcp6` fallback), the top active CPU/RAM processes with kernel threads and idle noise filtered out, and AMD or NVIDIA GPU busy percentages when available.

`bag media <file>` prints a 4-line `ffprobe` spec card: resolution, CFR vs VFR FPS, codec, profile@level, bitrate with an ITU-T H.264 Annex A Table A-1 check, color space, pixel format, duration, file size, audio streams, and subtitle languages. Profile multipliers match the spec relative to High (Main/Baseline 0.8x, High 1.0x, High 10 2.4x, High 4:2:2 and 4:4:4 3.2x). Unknown levels like `-99` and non-numeric bitrates skip cleanly, and container-level fallbacks emit `WARN` instead of `FAIL`. Running it on my own 1080p launch video caught `h264 High@L4.0 | 25.50 Mbps [FAIL 25.50 > 25.00 Mbps]` before publish. Add `--sheet out.jpg` for a 4x4 contact sheet or `--crop out.png --at 15` for a 640x360 center crop.

```bash
bag ports --top 6
bag media media/launch_1080p.mp4 --sheet /tmp/sheet.jpg --crop /tmp/crop.png --at 15
```

### 7. `bag guard`: serialize heavy GPU and compile jobs

If an agent launches two local model runs or heavy builds at once, your GPU runs out of VRAM or your desktop locks up.

In Python 3, calling `os.execvpe()` after `os.open()` triggers PEP 446 (`O_CLOEXEC`) and closes the lock file descriptor before the child starts, silently dropping `flock`. `bag guard` avoids that trap by holding `fcntl.flock` in the parent across `subprocess.run()`, wrapping the child in `nice -n 15` and `ionice -c 3`, and waiting until `--min-free-mb` RAM is free before launching.

```bash
bag guard --lock gpu_compute --min-free-mb 4096 -- python3 render.py
```

### 8. `bag fleet`, `bag scrub`, `bag hooks`, `bag doctor`, and `bag bench`

The remaining ops commands handle multi-box routing, leak checks, git automation, health checks, and local benchmarking:

- `bag fleet status | pick | sync`: Probes awake SSH hosts in parallel (load, RAM, disk, AMD/NVIDIA GPU), picks the least-loaded box via `bag fleet pick`, and runs dry-run-first `rsync` (`--apply` to transfer) that auto-excludes `.env`, `*.key`, `*.pem`, `.git`, and caches.
- `bag scrub .`: Scans for leaked API keys, private PEM files, `.env` files, and custom `--blocklist` terms (redacted output, non-zero exit). Use `--staged` in pre-commit checks, or `--clean-junk --apply` to remove `__pycache__`, `*.bak`, and `*.swp`.
- `bag hooks install .`: Installs idempotent `pre-commit` (`bag scrub --staged .`) and `post-commit`/`post-merge` (background `bag map`) git hooks in one shot.
- `bag doctor`: Checks index freshness, FTS5 status, broken symlinks in tool directories, >85% full disks, and fleet reachability (`--no-fleet` to skip SSH).
- `bag bench --projects 100 --tools 150`: Re-runs the synthetic token and latency suite on your machine anytime you change configs or upgrade Python.

```bash
bag fleet pick --min-free-mb 4096
bag fleet sync ./dist /srv/app/dist --apply
bag scrub . --clean-junk --apply
bag hooks install .
bag doctor
bag bench --projects 100 --tools 150
```

## Pairing `bag` with 9 optional prebuilt coding CLIs

`bag` stays 100% Python stdlib with zero external dependencies. When you want deeper structural edits, faster formatting, or compiler-grade symbol navigation, pair `bag` with these 9 optional CLIs on `PATH`:

1. **`ast-grep`**: AST-aware structural code search and multi-file rewrites across languages. Pair with `bag map` to find candidate files, then rewrite patterns safely without fragile regex.
2. **`difft` (Difftastic)**: Syntax-aware structural diffs. Use `bag diff` to filter lockfiles and cap tokens, and `difft` when you want AST-level diff inspection on tricky refactors.
3. **`scc`**: Fast lines-of-code, complexity, and language counts. Run `scc` right alongside `bag ctx .` to size up an unfamiliar repository in milliseconds.
4. **`fd`**: Fast `.gitignore`-aware file search that automatically skips `.git` and `node_modules`. Great when an agent needs a filename match outside the indexed project roots.
5. **`yq`**: Command-line YAML, JSON, XML, and TOML processor. Lets agents inspect or patch a single key in a large YAML config cleanly instead of dumping the whole file or writing throwaway Python scripts.
6. **`sd`**: Clean literal and regex find-and-replace CLI. Once `bag slice` confirms the symbol and lines, `sd` applies predictable in-place string replacements cleanly.
7. **`biome`**: Fast JS, TS, JSON, and CSS linter and formatter that finishes in milliseconds without booting heavy Node toolchains.
8. **`repomix`**: Packs an entire repository (respecting `.gitignore` and Tree-sitter compression options) into one AI-friendly context bundle when you intentionally need a full codebase snapshot.
9. **`serena`**: LSP-backed semantic symbol search and editing MCP server. When `bag slice` and `ast-grep` are not enough and you need compiler-grade type/reference lookups or cross-file symbol renames, hand that step to `serena`.

### Credits: Upstream companion repos

Full credit to the open-source authors behind those 9 companion tools:

- `ast-grep`: https://github.com/ast-grep/ast-grep
- `difft` / Difftastic: https://github.com/Wilfred/difftastic
- `scc`: https://github.com/boyter/scc
- `fd`: https://github.com/sharkdp/fd
- `yq`: https://github.com/mikefarah/yq
- `sd`: https://github.com/chmln/sd
- `biome`: https://github.com/biomejs/biome
- `repomix`: https://github.com/yamadashy/repomix
- `serena`: https://github.com/oraios/serena

## Repo and tip jar

Everything is MIT licensed and runs on Python 3.9+ stdlib. Clone it, run `bag bench`, and stop paying models to rediscover your own hard drives.

- **Repo:** https://github.com/jollyroger1480/capn-jules-bag-of-tricks
- **Cash App:** https://cash.app/$jollyroger1480 (`$jollyroger1480`)
- **Bitcoin (BTC):** `bc1qydycnf5pjhez5d0mrgmmumyv2g5nc63mwet89j`
- **X:** `@jollyroger1480`
