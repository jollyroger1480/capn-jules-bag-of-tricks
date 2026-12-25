# Cap'n Jules' Bag of Tricks (v2.4)

![Cap'n Jules' Bag of Tricks](media/hero_pirate_bag_banner.png)

I got tired of watching coding agents burn 32,000 tokens before writing a single line of code. Open a fresh chat on a multi-PC Linux setup and the same routine starts up every time: `find`, `ls -la`, SSH hops, 150 tool schemas dumped into context, a 600-line Python file opened top-to-bottom for one function, a lockfile-bloated `git diff`, and 200 lines of ANSI progress bars when a build breaks.

This repo is the single CLI (`bag`) I built to stop that. It runs on Python 3.9+ standard library and SQLite FTS5, with two tiny JSON caches on disk (`locations.json` and `tools.json`) and zero required pip installs. Optional parsers make Rust, C, C++, shell, JavaScript, and TypeScript exact (see [Languages](#languages)).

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
| `bag grep <pattern> [path]` | Content search with hits grouped per file, tagged with the enclosing function or class, and capped (`-n` total, `--per-file`). `-F` for literal text, `-i` to ignore case, `-g '*.py'` to filter files. |
| `bag refs <symbol> [path]` | Where a symbol is defined and who uses it, by file and enclosing function. |
| `bag tree [dir]` | Directory tree with file counts and sizes. `-d` sets the depth, `-n` caps the lines, `--dirs-only` hides files. |
| `bag outline <file>` | Structure of one file: Markdown headings, YAML/TOML/JSON keys, or code symbols, with line numbers. |
| `bag csv <file \| ->` | Column profile and sample rows of a CSV or TSV (`-r` rows, `--max-cols`, `--max-cell`). |
| `bag recent [dir]` | What changed lately: uncommitted paths and last commits. `--mtime` adds files modified in the last `--days` (default 3). |
| `bag run -- <cmd>` | Runs a command, prints the exit code, errors, and last lines (`--tail`), and keeps the full output in a log file. Passes the exit code through; `--timeout` kills the whole process group. `--test` finds and runs the repo's own test command. |
| `bag do [name] [args]` | A private cheat sheet of your own shell commands. Without a name it shows a picker (`fzf` if installed). A name shows the command, runs it, and passes the exit code through; other words only list matches. `--list`, `--show`, `--add NAME CMD --what "..."`, `--remove`, `--json`. Entries live in `commands.json` next to `config.json` (0600, never in the repo). `{arg}` or `{arg=default}` values are shell-quoted. Entries marked `--danger` ask first, and need `--yes` without a terminal. |
| `bag err [file \| -]` | Takes a traceback or compiler output and prints the error lines plus the source around the lines it names. Python, pytest, Node, Go, Rust (panics with left/right, `expected ... found ...`), TypeScript, linker errors, and `path:line` output such as gcc or mypy. Opens only files inside the project. |
| `bag svc [unit]` | State of a systemd unit and its last relevant log lines, user or system. Without a unit it lists the failed ones. Read-only. |
| `bag sys` | This machine in a few lines: cores, load, RAM, swap, GPU, and free disk space. |
| `bag stats` | How often each command ran, for whom, and an estimate of the tokens saved. `--days N`, `--by caller`. |
| `bag find <words>` | Sub-millisecond SQLite FTS5 search over local projects, AI model folders, static paths, and parallel SSH hosts. |
| `bag tool <words>` | Stemmed BM25 search across local CLIs (`~/bin`, `~/scripts`, `~/.local/bin`) and MCP wrapper folders, stamped with static danger flags. |
| `bag ctx [repo]` | Single ~400-token cold-start pack: branch, dirty/untracked counts, top 12 changed paths, last 5 commits, detected test command (from `x.py`, `Cargo.toml`, `meson.build`, `CMakeLists.txt`, `configure.ac`, and others), README lead, and trimmed codemap. A big Rust, C, C++, or JS repo gets its crates or folders by size with their public items instead. |
| `bag map [dir \| file]` | Incremental `(mtime_ns, size)` codemap of every [supported language](#languages), listing docstrings, CLI flags, subcommands, public signatures, and hazard tags. Point it at one file to list every public def in it; nothing is written to the cache. |
| `bag slice <file> <symbol...>` | Pulls functions, classes, types, macros, `Class.method`, or a line range like `120-180`, with imports and line numbers, instead of reading the whole file. Name several at once. `--callers` adds who uses each symbol in the repo. `--list` shows every symbol. An unknown language gives an error and exit 2. |
| `bag diff [base] [--staged]` | Strips binaries, lockfiles (`package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `Cargo.lock`, `poetry.lock`, `uv.lock`), minified bundles, and `.map` files, maps hunks to their enclosing symbols, and caps tokens with `--max-tokens`. |
| `bag json [file \| -]` | Infers a compact schema, reports raw vs peek token savings, and prints arrays of dicts (or top-level lists like `entries`, `tools`, `items`) as a pipe table capped at 48 chars per cell. |
| `bag log [file \| -]` | Strips ANSI escapes and `\r` progress bars, collapses repeated lines with `(xN)`, and keeps `±context` lines around actual errors and tracebacks. |
| `bag ports [--top N]` | Prints listening TCP ports (`ss -tulpn` with `/proc/net/tcp` and `tcp6` fallback), top active CPU/RAM processes without kernel/idle noise, and AMD/NVIDIA GPU busy percentage. |
| `bag media <file>` | Prints a 4-line `ffprobe` spec card (resolution, CFR/VFR FPS, codec, profile@level, H.264 Annex A bitrate check, color/pix_fmt, duration, size, audio, subtitle languages), plus optional `--sheet OUT.jpg` (4x4 grid) and `--crop OUT.png [--at SEC]`. |
| `bag guard [opts] -- <cmd>` | Holds a `flock` mutex in the parent across `subprocess.run()` (avoiding Python 3 PEP 446 `O_CLOEXEC` lock drops), applies `nice -n 15` and `ionice -c 3`, and waits for `--min-free-mb` RAM. |
| `bag wait pid \| cmd \| unit \| log` | Waits until a process ends, a systemd unit stops (or starts, `--active`), or a new log line matches a regex. `cmd` never matches the shell that asks, unlike a `pgrep -f` loop. Exits 124 when `-t` seconds (default 600) are over. |
| `bag fleet status` | One parallel SSH sweep with a hard limit per host (`--timeout`, default 8 s): load, RAM, swap, disks, wired link speed, CPU temperature, failed units. Lines with `!` need a look. |
| `bag fleet diff <path>` | Compares one file or folder with its copy on every host by checksum and names the files that differ. Exits 1 when any host differs or could not be checked. |
| `bag fleet pick \| sync` | `pick` names the quietest box, `sync` runs dry-run-first `rsync` (`--apply` to transfer) that excludes secrets and caches. |
| `bag floor [project...]` | Read-only page over a benchmark contest folder: accepted commit, queue, last verdicts with reasons, open cards, referee order, copy problems, gate logs. Needs `floor.root` in the config. |
| `bag scrub [path]` | Pre-commit secret and custom blocklist scanner (redacted output, non-zero exit) plus `--clean-junk` for `__pycache__`, `*.bak`, and `*.swp`. Files it could not scan (too big, unreadable) are always listed; they fail the scan with `--staged` or `--strict`. End a line with `bag-scrub: allow` to accept a deliberate fake. |
| `bag hooks install [repo]` | Installs idempotent `pre-commit` (`bag scrub --staged .`) and `post-commit`/`post-merge` (background `bag map`) git hooks. A hook that is a symlink or not a shell script is left alone, named in the output, and makes the command exit 1. |
| `bag hooks agent` | Prints how to wire the hint hook into an AI agent. Changes nothing. |
| `bag doctor` | Checks index freshness, FTS5 support, broken symlinks in tool dirs, >85% disk warnings, and fleet reachability. |
| `bag refresh` | Incrementally refreshes locations (parallel SSH), tools, and `search.db`. |
| `bag bench` | Runs the local token and latency benchmark on your own hardware. |

`python3 -m bag_of_tricks <command>` works too. Most commands take `--json`. `bag find` and `bag tool` return a plain list there, up to `--limit` hits.

### Which command when

| You want to | Use |
|---|---|
| Start work in a repo | `bag ctx .` |
| See what changed lately | `bag recent` |
| Find a project, a model folder, or a script | `bag find`, `bag tool` |
| Find text in files | `bag grep` |
| Find who uses a function | `bag refs`, or `bag slice --callers` |
| See the layout of a folder | `bag tree` |
| See what is inside one file | `bag outline`, or `bag map` for a script |
| Read part of a file | `bag slice file.py name` or `bag slice file.py 120-180` |
| Look at data | `bag json`, `bag csv` |
| Run a command you keep retyping | `bag do` |
| Run a build or test without the noise | `bag run -- <cmd>` |
| Run this repo's tests | `bag run --test` |
| Get from an error to the code | `bag err` |
| Read a log you already have | `bag log` |
| Find out why a service is down | `bag svc <unit>` |
| Check this machine before a heavy job | `bag sys` |
| Check every machine at once | `bag fleet status` |
| See whether a script is the same everywhere | `bag fleet diff <path>` |
| Wait for a job without a sleep loop | `bag wait` |
| Review changes, then check for leaks | `bag diff`, `bag scrub .` |

### Languages

`slice`, `outline`, `grep`, `refs`, `diff`, `err`, `map`, and `ctx` share one symbol list per file:

| Language | Files | Read with |
|---|---|---|
| Python | `.py`, `.pyw`, `.pyi` | `ast` |
| Rust, C, C++, shell, JavaScript, TypeScript, TSX | `.rs`, `.c`, `.h`, `.cc`, `.cpp`, `.cxx`, `.hh`, `.hpp`, `.hxx`, `.ipp`, `.cu`, `.cuh`, `.sh`, `.bash`, `.zsh`, `.ksh`, `.js`, `.jsx`, `.mjs`, `.cjs`, `.ts`, `.mts`, `.cts`, `.tsx` | tree-sitter when installed, otherwise a standard-library scanner |
| Assembly | `.asm`, `.s`, `.S` | standard-library scanner: `cglobal`, `%macro`, `.macro`, `function`, `const`, labels |

The scanner would rather miss a symbol than invent one. It also fills in the parts of macro-heavy C and C++ files that tree-sitter cannot parse. tree-sitter is imported only when such a file is read, so Python-only commands start as fast as before. `BAG_NO_TREE_SITTER=1` turns it off. The first `bag map` of a very large repo takes a while (about 40 seconds for 40,000 files); later runs read only changed files.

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

## Security notes

An agent runs `bag` on repos it did not write and prints the result into a chat. `bag_of_tricks/safety.py` holds the guards for that:

- **Secret files stay closed.** `.env`, private keys, credential files, and their backup copies (`.env.bak`, `id_rsa~`) are skipped by `bag grep` and left out of `bag tree` and `bag recent`. `slice`, `csv`, and `outline` refuse to open one and exit 2. `bag diff` shows that such a file changed, but not its content. `bag fleet sync` never copies them.
- **Output is redacted.** Every command that prints file content, command output, or commit messages masks known key and token shapes, and private keys from BEGIN to END. `bag run` also redacts the log it keeps.
- **A hostile repo's git config is defused.** `ctx`, `diff`, `recent`, `tree`, and `scrub --staged` switch off the programs a repo can name in its own `.git/config`: fsmonitor, hooks, diff and textconv drivers, clean/smudge filters, gpg, and fetch transports.
- **An error message cannot open any file.** `bag err` follows only paths inside the project, skips secret files and library folders, and lists the rest by name.
- **Cache files are private.** Indexes, codemaps, run logs, and the usage counter are readable only by you (0700 folders, 0600 files).

Known limits:

- Redaction goes by shape. A password with no known prefix or key name gets through, and `bag scrub` is a safety net, not proof.
- `bag log`, `bag json`, and `bag run` do not check file names. `bag log .env` or `bag run -- cat .env` prints any value that has no known shape.
- A `bag run` log over 8 MB is kept as the command wrote it, not redacted (mode 0600). The header line says so.
- `bag run --timeout` kills the process group. A child that moved to its own session with `setsid` keeps running.
- Git filters in your own `~/.gitconfig` still run, because git-lfs needs that. A filter set in the repo's config is off, so files under `git lfs install --local` can show as changed.
- Uncommitted edits inside a submodule are not reported. The comment above `GIT_SAFE_OPTS` lists the rest.

## Pairing `bag` with 9 optional open-source CLIs

`bag` runs on the Python stdlib on its own. When you want structural refactors, fast formatting, or LSP symbol lookups, drop these 9 open-source tools onto `PATH` alongside it. Full credit goes to their authors:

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

Optional, on Python 3.11 or newer, the exact parsers for the [languages](#languages) other than Python (add `--break-system-packages` if pip says the environment is externally managed):

```bash
python3 -m pip install --user tree-sitter==0.27.0 tree-sitter-rust==0.24.2 tree-sitter-c==0.24.2 tree-sitter-cpp==0.23.4 tree-sitter-bash==0.25.1 tree-sitter-javascript==0.25.0 tree-sitter-typescript==0.23.2
```

`pip install '.[languages]'` in the checkout installs the same versions.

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

### Hint hook

`hooks/agent-hint.sh` looks at a shell command before the agent runs it. When a `bag` command does the same job with fewer tokens, it adds one line of advice:

```
$ hooks/agent-hint.sh 'cat build.log'
bag hint: `bag log build.log` prints only the errors and their context from this 480 KB file.
```

It covers broad `find`, `ls -R`, `grep -r`, `cat` of a big file, JSON, CSV, or log, raw `git diff`, `journalctl`, `docker logs`, `systemctl status`, and test or build commands. It never blocks or changes a command, and it stays silent when the output is piped or redirected. A command with nothing to match costs about 2 ms, a full check about 22 ms.

To set it up in Claude Code:

1. Run `bag hooks agent`. It prints a JSON block with the right path and edits nothing.
2. Merge the block into `~/.claude/settings.json` for all projects, or `.claude/settings.json` for one. If `PreToolUse` already has entries, add this one to the list.
3. Start a new session.

To remove it, delete that entry. For other agents, call the script with the command as its argument, or send the same JSON (`{"tool_input": {"command": "..."}, "cwd": "..."}`) on stdin.

### Usage counter

Each `bag` command appends one line to `usage.jsonl` in the cache folder: time, command name, caller, milliseconds, tokens printed, tokens the plain way would have printed, and exit code. Arguments, paths, and output are never recorded, and nothing leaves the machine. The file is private (0600) and holds at most 1 MB, plus one older file of the same size.

`bag stats` sums it up. "Saved" is an estimate: it compares the output with reading the whole file or log, counts at most 25,000 tokens per run, and shows `-` where there is no fair comparison.

The caller comes from environment variables that agents set, such as `CLAUDECODE`. Set `BAG_CALLER=name` to choose it yourself, or `BAG_NO_STATS=1` to turn the counter off.

## Multi-Host Fleet Tools (`bag fleet`, `fleet-drift`, `fleet-pick`)

- **Spare hosts:** list machines that `status` and `diff` should cover but `pick` must never choose under `fleet.status_hosts`. On a host that is timing a benchmark, `diff` hashes at most 50 MB.
- **`bag fleet status` / `bag fleet pick` / `bag fleet sync`:** Parallel SSH probe, timing-aware host picker, and `--dry-run`-first `rsync` distributor. Configure `fleet.timing_locks`, `fleet.timing_units`, `fleet.timing_loops`, and `fleet.timing_tools` in `~/.config/bag-of-tricks/config.json` so `bag fleet pick` never disturbs a machine holding an exclusive benchmark lock (exiting `75` / `EX_TEMPFAIL` when every awake host is timing, while keeping idle canary hosts eligible).
- **`fleet/fleet-drift` (`fleet/fleet-drift.example.toml`):** Full manifest-driven fleet file sync with MD5 read-back verification, newer-file conflict protection, git dirty/recent-edit settle guards, nightly incremental ledger (`--auto` / `--verify` / `--status`), toolchain version comparison (`--toolchain`), and aged scratch cleanup (`--sweep`).
- **`fleet/fleet-pick/fleet_pick.py` (`fleet/fleet-pick/fleet-pick.example.toml`):** Policy-based host ranker and isolated remote job runner (`fleet_pick.py run --kind test --sync . -- pytest -q`) that reserves slots locally, takes a shared `LOCK_SH` on benchmark lock files so timing never starts mid-job, streams output, and reaps orphan subprocesses + scratch trees on exit or disconnect.

## Tests

```bash
python3 -m pytest -q
```

## Changelog

See [CHANGELOG.md](CHANGELOG.md).

## License

MIT. Built by Cap'n Jules ([@jollyroger1480](https://x.com/jollyroger1480)).
