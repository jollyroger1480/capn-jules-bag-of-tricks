"""Unified CLI entrypoint for Cap'n Jules' Bag of Tricks (`bag`).

Usage:
  bag find <words...>           Search fleet/project locations (SQLite FTS5 + mtime cache)
  bag tool <words...>           Search local CLIs & MCP wrappers with static danger flags
  bag ctx [repo]                One-shot ~400-token session cold-start context pack
  bag map [dir]                 Build/print incremental AST + shell codemap (flags, defs, hazards)
  bag slice <file> [symbol]     Extract a single function/class + imports instead of the whole file
  bag diff [base]               Smart filtered git diff mapped to Python AST symbols
  bag json [file|-]             Compact JSON structural schema + sample pipe table
  bag log [file|-]              Strip ANSI/progress noise, dedupe lines & extract error windows
  bag ports                     Listening TCP ports, top active processes & GPU busy snapshot
  bag media <file>              4-line ffprobe spec card (+ H.264 level check, sheet, crop)
  bag guard [opts] -- <cmd...>  Serialize heavy GPU/CPU jobs via PEP-446-safe flock + nice/ionice/RAM
  bag fleet status|pick|sync    Multi-machine health, least-loaded picker & safe rsync
  bag scrub [dir]               Pre-commit secret/blocklist scanner & reversible junk cleaner
  bag hooks install [repo]      Install pre-commit scrub + post-commit/post-merge map git hooks
  bag doctor                    Check index freshness, FTS5 status, broken symlinks, disk & fleet
  bag refresh                   Incrementally refresh location, tool & FTS5 indexes (parallel SSH)
  bag bench                     Run reproducible token & latency benchmark
  bag init                      Create ~/.config/bag-of-tricks/config.json if missing
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .bench import run_benchmark
from .config import CONFIG_PATH, DEFAULT_CONFIG, load_config
from .ctx_pack import DEFAULT_MAX_CHARS as CTX_DEFAULT_MAX_CHARS, build_context_pack
from .diff_smart import DEFAULT_MAX_TOKENS as DIFF_DEFAULT_MAX_TOKENS, smart_diff
from .fleet_map import build_location_index, load_location_index, search_locations
from .fleet_ops import pick_best_host, probe_fleet, sync_to_fleet
from .guard import run_guarded
from .hooks_doctor import install_all_hooks, run_doctor
from .json_peek import DEFAULT_MAX_COLS as JSON_DEFAULT_MAX_COLS, DEFAULT_ROWS as JSON_DEFAULT_ROWS, peek_json
from .log_compact import compact_log
from .media_card import inspect_media
from .ports_map import DEFAULT_TOP_PROCS as PORTS_DEFAULT_TOP_PROCS, build_ports_map
from .repo_map import build_repo_map, install_git_hooks
from .secret_scrub import clean_junk, load_blocklist, scrub_directory
from .slicer import list_symbols, slice_symbol
from .tool_index import build_tools_index, load_tools_index
from .tool_search import search_tools


def _print_locations(hits: list[dict], as_json: bool) -> None:
    if as_json:
        print(json.dumps(hits, indent=2))
        return
    if not hits:
        print("No matching locations. Run: bag refresh")
        return
    for e in hits:
        print(f"[{e.get('host', 'local')}:{e.get('kind', 'loc')}] {e.get('name')} -> {e.get('path')}")
        if e.get("desc"):
            print(f"    {e['desc']}")


def _print_tools(hits: list[dict], as_json: bool) -> None:
    if as_json:
        print(json.dumps(hits, indent=2))
        return
    if not hits:
        print("No matching tools. Run: bag refresh")
        return
    for t in hits:
        flags = " ".join(f"[{f}]" for f in (t.get("danger") or []))
        flag_str = f" {flags}" if flags else ""
        print(f"[{t.get('src', 'cli')}] {t.get('name')}{flag_str} -> {t.get('path')}")
        if t.get("description"):
            print(f"    {t['description']}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="bag",
        description="Cap'n Jules' Bag of Tricks — Zero-dependency location, tool, codemap, slice, log, guard & fleet toolkit.",
    )
    ap.add_argument("--version", action="version", version=f"bag-of-tricks {__version__}")
    ap.add_argument("--config", type=Path, default=None, help="Path to config.json")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_find = sub.add_parser("find", help="Search project, model, and fleet locations")
    p_find.add_argument("terms", nargs="*", help="Search keywords")
    p_find.add_argument("--kind", choices=["project", "model", "tool", "asset", "site", "backup", "location"])
    p_find.add_argument("--host", help="Filter by host name")
    p_find.add_argument("-n", "--limit", type=int, default=12)
    p_find.add_argument("--rebuild", action="store_true")
    p_find.add_argument("--json", action="store_true")

    p_tool = sub.add_parser("tool", help="Search CLI & MCP tools with static danger flags")
    p_tool.add_argument("terms", nargs="*", help="Search keywords")
    p_tool.add_argument("--server", help="Filter by source/server (e.g. cli or mcp server name)")
    p_tool.add_argument("--danger", help="Filter by danger flag (runs-on-h, paid-api, live-write, desktop-control)")
    p_tool.add_argument("-n", "--limit", type=int, default=10)
    p_tool.add_argument("--rebuild", action="store_true")
    p_tool.add_argument("--json", action="store_true")

    p_ctx = sub.add_parser("ctx", help="One-shot ~400-token session cold-start context pack")
    p_ctx.add_argument("repo", nargs="?", type=Path, default=Path("."), help="Repo or directory path (default: .)")
    p_ctx.add_argument("--max-chars", type=int, default=CTX_DEFAULT_MAX_CHARS, help="Max output chars (default: 2400)")
    p_ctx.add_argument("--json", action="store_true")

    p_map = sub.add_parser("map", help="Build/print incremental AST + shell codemap for fast script scanning")
    p_map.add_argument("path", nargs="?", type=Path, default=Path("."), help="Repo or script directory (default: .)")
    p_map.add_argument("--name", help="Custom map name (default: directory name)")
    p_map.add_argument("--print", dest="print_map", action="store_true", help="Print the compact codemap to stdout")
    p_map.add_argument("--max-chars", type=int, default=8000, help="Truncate printed map at N chars")
    p_map.add_argument("--install-hooks", action="store_true", help="Install git post-commit/post-merge auto-refresh hooks")
    p_map.add_argument("--json", action="store_true")

    p_slice = sub.add_parser("slice", help="Extract a single function or class (+ imports) from a source file")
    p_slice.add_argument("file", type=Path, help="Source file (.py, .sh, .js, .ts)")
    p_slice.add_argument("symbol", nargs="?", help="Function, class, or Class.method name")
    p_slice.add_argument("--list", dest="list_only", action="store_true", help="List all symbols in the file")
    p_slice.add_argument("--no-imports", action="store_true", help="Omit top-level imports header")
    p_slice.add_argument("--raw", action="store_true", help="Omit line numbers")
    p_slice.add_argument("--json", action="store_true")

    p_diff = sub.add_parser("diff", help="Smart git diff skipping lockfiles/binaries and annotating Python AST symbols")
    p_diff.add_argument("base", nargs="?", help="Optional base revision/range (e.g. HEAD~1 or main)")
    p_diff.add_argument("--staged", action="store_true", help="Diff staged changes (--cached)")
    p_diff.add_argument("--max-tokens", type=int, default=DIFF_DEFAULT_MAX_TOKENS, help="Max output tokens (default: 1200)")
    p_diff.add_argument("--repo", type=Path, default=Path("."), help="Repository path (default: .)")
    p_diff.add_argument("--json", action="store_true")

    p_json = sub.add_parser("json", help="Compact JSON schema inference and sample pipe table")
    p_json.add_argument("file", nargs="?", default="-", help="JSON file path or '-' for stdin (default: stdin)")
    p_json.add_argument("--rows", type=int, default=JSON_DEFAULT_ROWS, help="Sample rows to render (default: 3)")
    p_json.add_argument("--max-cols", type=int, default=JSON_DEFAULT_MAX_COLS, help="Max table columns (default: 8)")
    p_json.add_argument("--json", action="store_true")

    p_log = sub.add_parser("log", help="Strip ANSI/progress spam, dedupe lines & extract error windows")
    p_log.add_argument("file", nargs="?", default="-", help="Log file path or '-' for stdin (default: stdin)")
    p_log.add_argument("-c", "--context", type=int, default=12, help="Lines of context around each error hit")
    p_log.add_argument("-m", "--max-lines", type=int, default=80, help="Max output lines")
    p_log.add_argument("--json", action="store_true")

    p_ports = sub.add_parser("ports", help="List listening TCP ports, top active processes & GPU busy snapshot")
    p_ports.add_argument("--top", type=int, default=PORTS_DEFAULT_TOP_PROCS, help="Top N processes to show (default: 6)")
    p_ports.add_argument("--json", action="store_true")

    p_media = sub.add_parser("media", help="Print 4-line ffprobe spec card + optional contact sheet & center crop")
    p_media.add_argument("file", type=Path, help="Media file path")
    p_media.add_argument("--sheet", type=Path, default=None, help="Output path for 4x4 contact sheet (.jpg)")
    p_media.add_argument("--crop", type=Path, default=None, help="Output path for 1:1 640x360 center crop (.png)")
    p_media.add_argument("--at", type=float, default=None, help="Timestamp in seconds for --crop (default: 35%% duration)")
    p_media.add_argument("--json", action="store_true")

    p_guard = sub.add_parser("guard", help="Run a heavy command under a PEP-446-safe flock + nice/ionice/RAM guard")
    p_guard.add_argument("--lock", default="gpu_compute", help="Lock name (default: gpu_compute)")
    p_guard.add_argument("--lock-dir", type=Path, default=None, help="Directory for lock file (default: $XDG_RUNTIME_DIR/bag-locks or cache/locks)")
    p_guard.add_argument("--nice", type=int, default=15, help="CPU nice priority (default: 15)")
    p_guard.add_argument("--no-nice", action="store_true", help="Do not wrap with nice")
    p_guard.add_argument("--no-ionice", action="store_true", help="Do not wrap with ionice -c 3")
    p_guard.add_argument("--min-free-mb", type=int, default=0, help="Wait until at least N MB RAM is free")
    p_guard.add_argument("--timeout", type=float, default=None, help="Max seconds to wait for lock/RAM")
    p_guard.add_argument("command", nargs=argparse.REMAINDER, help="Command to execute (prefix with --)")

    p_fleet = sub.add_parser("fleet", help="Multi-machine fleet health, load picker & safe rsync")
    fsub = p_fleet.add_subparsers(dest="fleet_cmd", required=True)
    pf_st = fsub.add_parser("status", help="Show load, RAM, disk, and GPU across awake hosts")
    pf_st.add_argument("--json", action="store_true")
    pf_pk = fsub.add_parser("pick", help="Pick the least-loaded awake host for heavy work")
    pf_pk.add_argument("--min-free-mb", type=int, default=1024)
    pf_pk.add_argument("--json", action="store_true")
    pf_sy = fsub.add_parser("sync", help="Safe rsync to awake fleet hosts (dry-run by default)")
    pf_sy.add_argument("src", type=Path, help="Local file or directory to sync")
    pf_sy.add_argument("dest", help="Remote destination path on each host")
    pf_sy.add_argument("--host", action="append", help="Limit to specific host(s)")
    pf_sy.add_argument("--apply", action="store_true", help="Actually transfer files (default is dry-run)")
    pf_sy.add_argument("--json", action="store_true")

    p_scrub = sub.add_parser("scrub", help="Scan for leaked secrets/blocklist terms & clean reversible junk")
    p_scrub.add_argument("path", nargs="?", type=Path, default=Path("."), help="Directory to scan (default: .)")
    p_scrub.add_argument("--blocklist", type=Path, default=None, help="Optional file of private terms to forbid")
    p_scrub.add_argument("--staged", action="store_true", help="Scan only git-staged files (for pre-commit hooks)")
    p_scrub.add_argument("--clean-junk", action="store_true", help="List (or with --apply, remove) __pycache__/*.bak/*.swp")
    p_scrub.add_argument("--apply", action="store_true", help="Apply reversible junk cleanup (never deletes secrets)")
    p_scrub.add_argument("--json", action="store_true")

    p_hooks = sub.add_parser("hooks", help="Manage automated git hooks (pre-commit scrub + post-commit map)")
    hsub = p_hooks.add_subparsers(dest="hooks_cmd", required=True)
    ph_in = hsub.add_parser("install", help="Install pre-commit scrub + post-commit/post-merge map hooks")
    ph_in.add_argument("repo", nargs="?", type=Path, default=Path("."), help="Git repository path (default: .)")
    ph_in.add_argument("--json", action="store_true")

    p_doc = sub.add_parser("doctor", help="Check index freshness, FTS5 status, broken symlinks, disk & fleet")
    p_doc.add_argument("--no-fleet", action="store_true", help="Skip SSH fleet probe")
    p_doc.add_argument("--json", action="store_true")

    p_ref = sub.add_parser("refresh", help="Incrementally refresh location, tool & FTS5 indexes")
    p_ref.add_argument("--json", action="store_true")

    p_bench = sub.add_parser("bench", help="Run reproducible local token & latency benchmark")
    p_bench.add_argument("--projects", type=int, default=80)
    p_bench.add_argument("--tools", type=int, default=120)
    p_bench.add_argument("--json", action="store_true")

    p_init = sub.add_parser("init", help="Write starter config.json if not present")
    p_init.add_argument("--force", action="store_true")

    args = ap.parse_args(argv)
    cfg = load_config(args.config)

    if args.cmd == "init":
        target = args.config or CONFIG_PATH
        if target.exists() and not args.force:
            print(f"Config already exists: {target} (pass --force to overwrite)")
            return 0
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(DEFAULT_CONFIG, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote starter config: {target}")
        return 0

    if args.cmd == "refresh":
        loc_doc = build_location_index(cfg)
        tool_doc = build_tools_index(cfg)
        summary = {
            "locations_indexed": loc_doc["count"],
            "locations_cached_skipped": loc_doc.get("cached", 0),
            "locations_rescanned": loc_doc.get("scanned", 0),
            "ssh_hosts_scanned": loc_doc.get("ssh_hosts_scanned", []),
            "tools_indexed": tool_doc["count"],
            "fts5": bool(loc_doc.get("fts5") and tool_doc.get("fts5")),
        }
        if args.json:
            print(json.dumps(summary, indent=2))
        else:
            fts_tag = " + SQLite FTS5" if summary["fts5"] else ""
            print(
                f"Refreshed: {summary['locations_indexed']} locations "
                f"({summary['locations_cached_skipped']} cached, {summary['locations_rescanned']} rescanned) "
                f"+ {summary['tools_indexed']} tools{fts_tag}."
            )
        return 0

    if args.cmd == "find":
        doc = load_location_index(cfg, rebuild=args.rebuild)
        hits = search_locations(doc, args.terms, kind=args.kind, host=args.host, limit=args.limit, use_fts=True)
        _print_locations(hits, args.json)
        return 0

    if args.cmd == "tool":
        doc = load_tools_index(cfg, rebuild=args.rebuild)
        hits = search_tools(
            doc, args.terms, server=args.server, danger_only=args.danger, limit=args.limit, use_fts=True
        )
        _print_tools(hits, args.json)
        return 0

    if args.cmd == "ctx":
        res = build_context_pack(args.repo, max_chars=args.max_chars)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(res["text"], end="")
        return 0

    if args.cmd == "map":
        res = build_repo_map(args.path, name=args.name)
        hooks = install_git_hooks(args.path) if args.install_hooks else []
        if args.json:
            out = {k: v for k, v in res.items() if k != "text"}
            out["hooks_installed"] = hooks
            print(json.dumps(out, indent=2))
        elif args.print_map:
            print(res["text"][: args.max_chars])
        else:
            print(
                f"Codemap {res['name']}: {res['files_total']} files "
                f"({res['parsed']} parsed, {res['cached']} mtime-cached, {res['chars']} chars) -> {res['map_file']}"
            )
            if hooks:
                print("Installed git hooks:", ", ".join(hooks))
        return 0

    if args.cmd == "slice":
        if not args.file.is_file():
            print(f"File not found: {args.file}", file=sys.stderr)
            return 1
        if args.list_only or not args.symbol:
            syms = list_symbols(args.file)
            if args.json:
                print(json.dumps(syms, indent=2))
            else:
                for s in syms:
                    print(f"{s['start']:4d}-{s['end']:<4d} [{s['kind']:6s}] {s['name']}")
                if not syms:
                    print(f"No symbols detected in {args.file}")
            return 0
        res = slice_symbol(
            args.file,
            args.symbol,
            include_imports=not args.no_imports,
            numbered=not args.raw,
        )
        if args.json:
            print(json.dumps(res, indent=2))
            return 0 if res["found"] else 1
        if not res["found"]:
            avail = ", ".join(res.get("available") or [])
            print(f"Symbol '{args.symbol}' not found in {args.file}. Available: {avail}", file=sys.stderr)
            return 1
        print(res["text"], end="")
        return 0

    if args.cmd == "diff":
        res = smart_diff(args.repo, base=args.base, staged=args.staged, max_tokens=args.max_tokens)
        if args.json:
            print(json.dumps(res, indent=2))
            return 1 if res.get("error") else 0
        if res.get("error"):
            print(f"bag diff error: {res['error']}", file=sys.stderr)
            return 1
        print(res["text"], end="")
        return 0

    if args.cmd == "json":
        if args.file == "-":
            raw = sys.stdin.read()
        else:
            p = Path(args.file)
            if not p.is_file():
                print(f"JSON file not found: {p}", file=sys.stderr)
                return 1
            raw = p.read_text(encoding="utf-8", errors="ignore")
        try:
            res = peek_json(raw, rows=args.rows, max_cols=args.max_cols)
        except ValueError as exc:
            print(f"Invalid JSON: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(res["text"], end="")
        return 0

    if args.cmd == "log":
        if args.file == "-":
            raw = sys.stdin.read()
        else:
            p = Path(args.file)
            if not p.is_file():
                print(f"Log file not found: {p}", file=sys.stderr)
                return 1
            raw = p.read_text(encoding="utf-8", errors="ignore")
        res = compact_log(raw, context=args.context, max_lines=args.max_lines)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(
                f"# bag log [{res['mode']}] {res['raw_lines']} -> {res['kept_lines']} lines "
                f"({res['raw_tokens']:,} -> {res['compact_tokens']:,} tokens, {res['saved_pct']}% saved)"
            )
            if res["text"]:
                print(res["text"], end="")
        return 0

    if args.cmd == "ports":
        res = build_ports_map(top=args.top)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(res["text"], end="")
        return 0

    if args.cmd == "media":
        res = inspect_media(args.file, sheet_out=args.sheet, crop_out=args.crop, at_sec=args.at)
        if args.json:
            print(json.dumps(res, indent=2))
            return 1 if res.get("error") else 0
        if res.get("text"):
            print(res["text"], end="")
        if res.get("error"):
            print(f"bag media error: {res['error']}", file=sys.stderr)
            return 1
        return 0

    if args.cmd == "guard":
        cmd = list(args.command)
        if cmd and cmd[0] == "--":
            cmd = cmd[1:]
        if not cmd:
            print("Usage: bag guard [--lock NAME] [--min-free-mb N] -- <command...>", file=sys.stderr)
            return 2
        return run_guarded(
            cmd,
            lock_name=args.lock,
            lock_dir=args.lock_dir,
            timeout_sec=args.timeout,
            nice_level=None if args.no_nice else args.nice,
            idle_io=not args.no_ionice,
            min_free_mb=args.min_free_mb,
        )

    if args.cmd == "fleet":
        if args.fleet_cmd == "status":
            rows = probe_fleet(cfg)
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                for r in rows:
                    if not r.get("online"):
                        print(f"[OFFLINE] {r['host']} (skipped)")
                        continue
                    gpu = f" | GPU: {r['gpu']}" if r.get("gpu") else ""
                    data = f" | /data {r['data_disk_pct']}%" if r.get("data_disk_pct") is not None else ""
                    print(
                        f"[ONLINE ] {r['host']}: load {r['load1']}/{r['cpus']}c "
                        f"| free RAM {r['mem_avail_mb']} MB | / {r['root_disk_pct']}%{data}{gpu}"
                    )
            return 0
        if args.fleet_cmd == "pick":
            rows = probe_fleet(cfg)
            best = pick_best_host(rows, min_free_mb=args.min_free_mb)
            if args.json:
                print(json.dumps({"best": best, "fleet": rows}, indent=2))
            elif best:
                print(f"{best['host']} (load {best['load1']}/{best['cpus']}c, free RAM {best['mem_avail_mb']} MB)")
            else:
                print("No online host found.")
                return 1
            return 0
        if args.fleet_cmd == "sync":
            res = sync_to_fleet(args.src, args.dest, cfg, apply=args.apply, hosts=args.host)
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                mode = "APPLIED" if args.apply else "DRY-RUN"
                for row in res:
                    st = "OK" if row["ok"] else f"FAIL({row['returncode']})"
                    print(f"[{mode}] {row['host']}: {st}" + (f" — {row['stderr']}" if row["stderr"] else ""))
                if not res:
                    print("No ssh_hosts configured in config.json.")
            return 0

    if args.cmd == "scrub":
        terms = load_blocklist(args.blocklist)
        rep = scrub_directory(args.path, blocklist=terms, staged=args.staged)
        clean_rep = None
        if args.clean_junk and args.staged:
            print("Notice: --clean-junk is skipped in --staged mode.", file=sys.stderr)
        elif args.clean_junk and rep["junk_paths"]:
            clean_rep = clean_junk(args.path, rep["junk_paths"], apply=args.apply)
        if args.json:
            out = dict(rep)
            if clean_rep is not None:
                out["junk_cleanup"] = clean_rep
            print(json.dumps(out, indent=2))
        else:
            if rep.get("error"):
                print(f"Scrub failed in {rep['root']}: {rep['error']}", file=sys.stderr)
                return 2
            scope = "staged files" if args.staged else "files"
            print(
                f"Scrubbed {rep['files_scanned']} {scope} in {rep['root']}: "
                f"{len(rep['secret_hits'])} secret hits, {len(rep['junk_paths'])} junk items, "
                f"{len(rep['large_files'])} large files."
            )
            for h in rep["secret_hits"]:
                loc = f"{h['file']}:{h['line']}" if h["line"] else h["file"]
                print(f"  [SECRET:{h['rule']}] {loc} ({h['snippet']})")
            if clean_rep is not None:
                tag = "REMOVED" if clean_rep["applied"] else "WOULD REMOVE (pass --apply)"
                print(f"  [JUNK {tag}] {clean_rep['count']} item(s)")
        return 0 if rep["clean"] else 2

    if args.cmd == "hooks":
        if args.hooks_cmd == "install":
            installed = install_all_hooks(args.repo)
            if args.json:
                print(json.dumps({"repo": str(args.repo.resolve()), "installed": installed}, indent=2))
            elif installed:
                print(f"Installed git hooks in {args.repo.resolve()}: {', '.join(installed)}")
            else:
                print(f"No new hooks installed in {args.repo.resolve()} (not a git repo or already installed).")
            return 0

    if args.cmd == "doctor":
        rep = run_doctor(cfg, check_fleet=not args.no_fleet)
        if args.json:
            print(json.dumps(rep, indent=2))
        else:
            def _fmt_idx(info: dict) -> str:
                if not info["exists"]:
                    return "MISSING"
                if info.get("corrupt"):
                    return "CORRUPT"
                if info.get("stale"):
                    return f"STALE ({info['count']} items, age={info['age_hours']}h)"
                return f"OK ({info['count']} items, age={info['age_hours']}h)"

            status = "HEALTHY" if rep["healthy"] else f"{len(rep['warnings'])} WARNING(S)"
            loc = rep["locations_index"]
            tl = rep["tools_index"]
            fts = rep["fts5"]
            if not fts["exists"]:
                fts_detail = "not built"
            elif fts.get("corrupt"):
                fts_detail = "CORRUPT"
            else:
                missing = [t for t in ("loc_fts", "tool_fts") if t not in (fts.get("tables") or [])]
                tags = []
                if missing:
                    tags.append(f"missing {','.join(missing)}")
                if fts.get("stale"):
                    tags.append("STALE")
                extra = f" [{'; '.join(tags)}]" if tags else ""
                fts_detail = f"search.db {fts['size_kb']} KB{extra}"
            print(f"Bag of Tricks Doctor: {status}")
            print(f"  Locations index : {_fmt_idx(loc)}")
            print(f"  Tools index     : {_fmt_idx(tl)}")
            print(f"  SQLite FTS5     : {'supported' if fts['supported'] else 'unavailable'} ({fts_detail})")
            for d in rep["disks"]:
                flag = " [WARN]" if d["warn"] else ""
                print(f"  Disk {d['mount']:<10s} : {d['used_pct']}% used ({d['free_gb']} GB free){flag}")
            if rep["broken_symlinks"]:
                print(f"  Broken symlinks : {len(rep['broken_symlinks'])}")
            for w in rep["warnings"]:
                print(f"  [!] {w}")
        return 0 if rep["healthy"] else 1

    if args.cmd == "bench":
        res = run_benchmark(num_projects=args.projects, num_tools=args.tools)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            fts_tag = "SQLite FTS5" if res.get("fts5_enabled") else "JSON"
            print(f"Benchmark ({res['projects']} projects, {res['tools']} tools, engine={fts_tag}):")
            print(
                f"  Blind search + full schema dump : {res['naive_total_tokens']:,} tokens "
                f"({res['naive_walk_ms']} ms walk)"
            )
            print(
                f"  Bag of Tricks (find + tool)     : {res['bag_total_tokens']:,} tokens "
                f"({res['bag_incremental_refresh_ms']} ms mtime refresh, {res['bag_query_ms']} ms query)"
            )
            print(
                f"  Discovery token reduction       : {res['token_reduction_pct']}% saved "
                f"({res['cached_skipped']}/{res['projects']} folders skipped via mtime cache)"
            )
            print(
                f"  AST symbol slice (bag slice)    : {res['slice_full_tokens']:,} -> {res['slice_tokens']:,} tokens "
                f"({res['slice_saved_pct']}% saved)"
            )
            print(
                f"  Log compactor (bag log)         : {res['log_raw_tokens']:,} -> {res['log_compact_tokens']:,} tokens "
                f"({res['log_saved_pct']}% saved)"
            )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
