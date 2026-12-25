# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `bag do`: a private cheat sheet of shell commands (`commands.json` next to `config.json`), with a picker, search, quoted `{arg}` placeholders, and a confirmation for entries marked danger.
- `bag fleet pick --all` (alias `--table`): ranks all candidate hosts best-to-worst with load, free RAM, disk usage, and picked/skipped/timing-locked/offline reasons (and `ranked` in `--json`), while leaving the default single-line output unchanged.
- `bag fleet err [--host NAME] [--since 24h] [--lines 40] [--json]`: gathers failed systemd units and compacted, redacted `journalctl --priority=err` lines across the fleet, skipping `journalctl` on hosts in an active timing session and handling WSL/no-systemd hosts cleanly.

### Changed

- `bag fleet` (`ask_host` / `status` / `err`): detects Windows/non-POSIX SSH hosts where `nice` is unrecognized (labeling them cleanly as `non-POSIX host` instead of leaking raw `cmd.exe` stderr) and retries once without `nice` on minimal POSIX hosts missing `nice`.
- `bag scrub [paths...]`: accepts one or more directories/files (defaulting to `.`) and aggregates file counts, secret hits, junk items, and unscanned files cleanly while keeping single-path output identical.

## [2.5.0] - 2026-12-24

### Added

- Rust, C, C++, assembly, JavaScript, TypeScript, and TSX in `slice`, `outline`, `grep`, `refs`, `diff`, `err`, `map`, and `ctx`, from one shared symbol list. It uses tree-sitter when installed (optional extra `languages`, pinned) and a standard-library scanner otherwise. `BAG_NO_TREE_SITTER=1` forces the scanner.
- `bag ctx` shows a large Rust, C, C++, or JS repo as crates or folders by size with their public items.
- `bag ctx` and `bag run --test` find the test command of `x`/`x.py`, meson, CMake, and autoconf repos from their files.

### Changed

- `bag slice` on a file in an unknown language says so and exits 2. It used to read it as JavaScript.
- `bag map` covers every supported language, so the first run on a large repo takes longer. Codemap caches of older versions are rebuilt once.
- `bag err` finds files named relative to the checkout when run from a subfolder.

### Fixed

- `bag err` keeps `undefined reference to` lines of a failed link, Rust panic messages with left/right, and rustc's `expected ..., found ...`.
- `bag refs` finds definitions such as `pub const unsafe fn`, `macro_rules!`, `type`, `const`, C functions, `#define`, `cglobal`, and labels.
- TypeScript class methods, interfaces, types, and enums are found, and so are bash functions with a `( ... )` body.
- C and C++ functions inside regions a parser gives up on because of macros are found.
- `bag run --test` builds a CMake repo before `ctest` (and configures it first when it has no build folder yet), and stops with the exit code of the step that fails. `ctest` alone passed on old binaries.
- `bag err` drops a `test x ... FAILED` line only when it shows the panic of `x`, so tests that return `Err` or fail to panic stay visible.
- Shell functions with `coproc`, or with `{ ...; } 2>/dev/null` in a loop, are no longer cut short.
- Rust raw strings such as `r"\\", r"\"` no longer hide the items below them from the scanner.
- C and C++: a macro before the return type no longer gives invented names (`std.stringto_string`, `VG_REGPARM`, `STACK_OF`), and a function no longer starts inside the one above it.
- The codemap records the installed tree-sitter packages and reads affected files again when they change.
- Unclosed C structs and namespaces no longer keep the scanner busy forever, and unbalanced brackets in Rust, C, C++, JS, or assembly are read much faster.
- No symbol ends before it starts.
- `pip install .` works: setuptools refused the checkout because it has several top-level folders.

## [2.4.0] - 2026-12-24

### Added

- `bag wait`: waits for a process, a command line, a systemd unit, or a new log line, with a time limit (exit 124).
- `bag fleet diff <path>`: checksum comparison of a file or folder across the hosts.
- `bag floor`: read-only summary of a benchmark contest folder (`floor` in the config).
- `bag fleet status` shows swap, every disk, wired link speed, CPU temperature, and failed units, and marks what needs a look. `fleet.status_hosts` adds hosts that `pick` never chooses.

### Changed

- `bag scrub` is about 9 times faster: a rule's regex runs only on lines that hold one of its fixed strings. Redaction uses the same shortcut.
- Every command starts faster: only the parser of the chosen command is built, and Python skips `site`.
- `bag` without a command prints the command list and exits 0.
- `bag fleet status` gives up on a host after a hard time limit.

### Fixed

- An empty `.git` folder in a parent directory (such as `/tmp/.git`) no longer counts as a checkout.
- `bag fleet pick` saw 0 MB of RAM on kernels without `MemAvailable` (WSL1).

## [2.3.0] - 2026-12-23

### Added

- `fleet/fleet-drift` and `fleet/fleet-drift.example.toml`: standalone multi-host file drift detector, MD5 read-back pusher, git clone fast-forwarder, toolchain version checker, scratch sweeper, and incremental ledger runner (`--auto`, `--verify`, `--status`). Zero hardcoded host names or paths; the reference host and trees come strictly from config.
- `fleet/fleet-pick/` (`fleet_pick.py`, `box_probe.py`, `runner.py`, `fleet-pick.example.toml`, `manifest.example.toml`): standalone multi-host job scheduler and remote scratch runner (`fleet-pick run --sync DIR -- CMD`) with per-host CPU/RAM/build caps, child-subreaper cleanup, and shared benchmark lock coordination.
- `fleet` config block in `config.json` (`timing_locks`, `timing_units`, `timing_loops`, `timing_tools`) so `bag fleet status` and `bag fleet pick` share the same benchmark timing-session rule as `fleet-pick`.

### Changed

- `bag fleet pick` never selects a host that is in an active timing session (holding an exclusive `WRITE` lock on a configured timing lock file, running a configured drain unit, or running a referee/triage timing process), while still allowing hosts where a canary service is merely idle/waiting. When every awake host is timing, `bag fleet pick` explains why on `stderr` and exits `75` (`EX_TEMPFAIL`).
- `bag fleet status` annotates hosts in an active timing session with `| TIMING: <reason>`.

## [2.2.0] - 2026-12-23

### Added

- `bag grep`: content search grouped per file and tagged with the enclosing function or class.
- `bag refs`: where a symbol is defined and who uses it.
- `bag tree`: compact directory tree with file counts and sizes.
- `bag outline`: headings, keys, or symbols of one file.
- `bag csv`: column profile and sample rows of a CSV or TSV.
- `bag recent`: uncommitted paths, last commits, and recently modified files.
- `bag run`: runs a command and prints only its result, errors, and last lines. `--test` finds and runs the repo's own test command.
- `bag err`: takes a traceback or compiler error and prints the source around the failing lines.
- `bag svc`: state of a systemd unit and its last relevant log lines, or the list of failed units.
- `bag sys`: cores, load, RAM, swap, GPU, and disks of this machine.
- `bag stats`: a local usage counter with estimated token savings. It records no arguments, and `BAG_NO_STATS=1` turns it off.
- `hooks/agent-hint.sh`: advises an AI agent when a `bag` command is cheaper than the shell command it is about to run. `bag hooks agent` prints the setup.
- `bag slice` takes several symbols, line ranges like `120-180`, and `--callers`.
- `bag map` works on a single script and lists every public def in it.
- `bag scrub` works on a single file, takes `--strict`, and honours a `bag-scrub: allow` comment on a line.
- `python3 -m bag_of_tricks` runs the CLI.

### Changed

- `bag find` and `bag tool` say how many hits were cut, and suggest `bag grep` when there are none.
- `bag` starts faster: each command loads only the modules it uses.
- `bag refresh` reuses the rows of unchanged scripts, and the tool index is rebuilt once it is a day old (`max_age_sec`).
- `bag scrub` always lists files it could not scan. They fail the scan only with `--staged` or `--strict`.
- `bag scrub` scans files up to 20 MB, and also scans backup copies such as `*.bak`.
- A `--config` file that is missing or not valid JSON is an error. Before, the defaults were used without a word.
- `bag hooks install` leaves symlinked and non-shell hooks alone, reports them, and exits 1. The first edit of an existing hook keeps a backup.
- `bag fleet pick` warns when no awake host meets the limits.

### Fixed

- `bag diff` counts a deleted line under the function it was in, using line numbers of the new file.
- `bag diff --staged` names functions from the staged version, not from the working tree.
- `bag diff` handles merge conflicts, quoted file names, non-UTF-8 files, and runs from a subfolder.
- `bag ctx` says when `git status` failed or timed out instead of reporting a clean repo.
- `bag log` finds more error shapes, keeps a traceback through its last line, and respects `--max-lines` exactly.
- `bag json` accepts a UTF-8 BOM and samples the start, middle, and end of long lists.
- `bag tool` keeps danger flags found late in long scripts, and no longer takes `df -h` in a script for help handling.
- `bag scrub` no longer takes product names such as `sk-6000-ergonomic-keyboard` for API keys.
- `bag fleet pick` no longer treats an idle host with load 0.0 as unknown.
- `bag fleet sync` reports a timeout on one host and carries on with the rest.
- `bag media` reports a failure when ffmpeg wrote no image.
- Folders with the same name no longer share one codemap file.
- Codemaps follow `BAG_OF_TRICKS_CACHE_DIR` when it is set after import.

### Security

- One shared module, `safety.py`, holds the secret file names, secret patterns, redaction, git options, and private file writes.
- Every command that prints file content, command output, or commit messages masks secrets in it, including the whole body of a private key.
- `bag slice` refuses secret files such as `.env` and exits 2. The new `csv` and `outline` commands do the same.
- `ctx`, `diff`, and `scrub --staged` no longer run programs named in a repo's own git config: fsmonitor, hooks, diff drivers, filters, gpg, and fetch transports.
- Terminal escape codes in file names, commit messages, and README text are removed before printing.
- Symlinks that lead out of a project are not read by `ctx`, `map`, or `find`.
- Hosts from the config cannot be read as `ssh` or `rsync` options.
- `bag fleet sync` excludes more kinds of secret files.
- Indexes, codemaps, and run logs are readable only by their owner.
- `bag guard` passes the lock to the job, so killing the wrapper does not free the lock early. It also forwards SIGHUP.

## [2.1.0] - 2026-12-22

- First public release.
