"""Unified CLI entrypoint for Cap'n Jules' Bag of Tricks (`bag`).

COMMANDS below is the one list of subcommands: it feeds `bag --help` and each
`bag <command> --help`. Library modules are imported inside the handler that needs
them, so a command only pays for what it uses.
"""
from __future__ import annotations

import argparse
import sys
from importlib import import_module
from pathlib import Path
from typing import Any

from . import __version__

COMMANDS: dict[str, dict[str, str]] = {
    "Find": {
        "find": "Search project, model, and fleet locations",
        "tool": "Search CLI & MCP tools with static danger flags",
        "grep": "Compact content search: hits grouped per file, tagged with enclosing symbol",
        "refs": "Where a symbol is defined and who uses it",
        "tree": "Compact directory tree with file counts and sizes",
    },
    "Read": {
        "ctx": "One-shot ~400-token session cold-start context pack",
        "map": "Codemap of a repo or one script: flags, defs, hazards",
        "outline": "Structure of one file: headings, keys, or symbols",
        "slice": "Extract functions, classes, or line ranges instead of the whole file",
        "json": "JSON schema and sample table",
        "csv": "CSV/TSV column profile and sample rows",
        "log": "Strip log noise, dedupe lines & extract error windows",
        "err": "Traceback or compiler error in, failing source lines out",
        "media": "4-line ffprobe spec card + optional contact sheet & center crop",
    },
    "Change": {
        "diff": "Smart git diff mapped to symbols, skipping lockfiles/binaries",
        "recent": "What changed lately: uncommitted paths, commits, modified files",
    },
    "Run": {
        "run": "Run a command and print only its result, errors, and tail",
        "do": "Run a saved command from your private cheat sheet",
        "wait": "Wait for a process, a systemd unit, or a line in a log, with a time limit",
        "guard": "Run a heavy command under a lock + nice/ionice/RAM guard",
        "ports": "Listening TCP ports, top processes & GPU snapshot",
        "svc": "State of a systemd unit and its last relevant log lines",
        "sys": "This machine at a glance: cores, RAM, swap, load, GPU, disks",
        "bench": "Reproducible local token & latency benchmark",
    },
    "Fleet and setup": {
        "fleet": "Multi-machine health, load picker, file compare, safe rsync & error logs (status, pick, diff, sync, err)",
        "refresh": "Refresh location, tool & FTS5 indexes",
        "doctor": "Check indexes, broken symlinks, disk & fleet",
        "init": "Write starter config.json if not present",
        "floor": "Benchmark floor on one page: accepted code, queue, verdicts, cards, copies, gate logs (read-only)",
        "stats": "How often bag ran, for whom, and the tokens it saved (local only)",
    },
    "Safety": {
        "scrub": "Scan for leaked secrets/blocklist terms & clean junk",
        "hooks": "Install git hooks (scrub, codemap); show the agent hint hook setup",
    },
}

# Commands whose module supplies its own cli_args(parser) and cli_run(args), or
# cli_run(args, cfg) for one that is also in NEEDS_CONFIG.
PLUGINS = {
    "run": "run_compact",
    "recent": "recent",
    "tree": "tree_view",
    "refs": "refs",
    "csv": "csv_peek",
    "outline": "outline",
    "err": "err_slice",
    "svc": "svc_status",
    "sys": "box_facts",
    "stats": "usage",
    "wait": "wait_for",
    "floor": "floor_view",
    "do": "cheat_sheet",
}

NEEDS_CONFIG = {"find", "tool", "refresh", "fleet", "doctor", "floor"}
ALL_HITS = 1_000_000


def _plugin(name: str) -> Any:
    return import_module(f".{PLUGINS[name]}", __package__)


def _help_epilog() -> str:
    lines: list[str] = []
    for group, commands in COMMANDS.items():
        lines.append(f"{group}:")
        lines.extend(f"  {name:<9s}{text}" for name, text in commands.items())
        lines.append("")
    lines.append("Options of one command: bag <command> --help")
    return "\n".join(lines)


def _print_json(obj: Any) -> None:
    import json

    print(json.dumps(obj, indent=2))


def _read_input(source: str, label: str) -> str | None:
    """Text of a file or of stdin ('-'); None (after one stderr line) when it cannot be read."""
    if source == "-":
        stream = getattr(sys.stdin, "buffer", None)
        if stream is None:  # a text-only stand-in for stdin
            return sys.stdin.read()
        return stream.read().decode("utf-8-sig", errors="replace")
    p = Path(source)
    if not p.is_file():
        print(f"{label} file not found: {p}", file=sys.stderr)
        return None
    try:
        return p.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        print(f"{label} file not readable: {exc}", file=sys.stderr)
        return None


def _print_hits(hits: list[dict], limit: int, terms: list[str], as_json: bool, show: Any) -> None:
    """Print search hits, then say how many were cut, or where to look next when there were none."""
    total = len(hits)
    hits = hits[: max(1, limit)]
    more = total - len(hits)
    if as_json:
        _print_json(hits)
    else:
        for hit in hits:
            show(hit)
    if not total:
        import shlex

        text = shlex.quote(" ".join(terms)) if terms else "<text>"
        print(f"no hits; try: bag grep {text}", file=sys.stderr)
    elif more and not as_json:
        print(f"+{more} more")


def _listing_tokens(rows: Any, text_key: str) -> int:
    """Tokens to read the whole index as a plain list: names, paths, and descriptions."""
    chars = sum(len(str(r.get(key) or "")) for r in rows or [] for key in ("name", "path", text_key))
    return chars // 4


def _show_location(e: dict) -> None:
    print(f"[{e.get('host', 'local')}:{e.get('kind', 'loc')}] {e.get('name')} -> {e.get('path')}")
    if e.get("desc"):
        print(f"    {e['desc']}")


def _show_tool(t: dict) -> None:
    flags = " ".join(f"[{f}]" for f in (t.get("danger") or []))
    flag_str = f" {flags}" if flags else ""
    print(f"[{t.get('src', 'cli')}] {t.get('name')}{flag_str} -> {t.get('path')}")
    if t.get("description"):
        print(f"    {t['description']}")


def _args_find(p: argparse.ArgumentParser) -> None:
    p.add_argument("terms", nargs="*", help="Search keywords")
    p.add_argument("--kind", choices=["project", "model", "tool", "asset", "site", "backup", "location"])
    p.add_argument("--host", help="Filter by host name")
    p.add_argument("-n", "--limit", type=int, default=12)
    p.add_argument("--rebuild", action="store_true")
    p.add_argument("--json", action="store_true")


def _args_tool(p: argparse.ArgumentParser) -> None:
    p.add_argument("terms", nargs="*", help="Search keywords")
    p.add_argument("--server", help="Filter by source/server (e.g. cli or mcp server name)")
    p.add_argument("--danger", help="Filter by danger flag (runs-on-h, paid-api, live-write, desktop-control)")
    p.add_argument("-n", "--limit", type=int, default=10)
    p.add_argument("--rebuild", action="store_true")
    p.add_argument("--json", action="store_true")


def _args_ctx(p: argparse.ArgumentParser) -> None:
    p.add_argument("repo", nargs="?", type=Path, default=Path("."), help="Repo or directory path (default: .)")
    p.add_argument("--max-chars", type=int, default=None, help="Max output chars (default: 2400)")
    p.add_argument("--json", action="store_true")


def _args_map(p: argparse.ArgumentParser) -> None:
    p.add_argument("path", nargs="?", type=Path, default=Path("."), help="Repo, script directory, or one .py/.sh file (default: .)")
    p.add_argument("--name", help="Custom map name (default: directory name)")
    p.add_argument("--print", dest="print_map", action="store_true", help="Print the compact codemap to stdout")
    p.add_argument("--max-chars", type=int, default=8000, help="Truncate printed map at N chars")
    p.add_argument("--install-hooks", action="store_true", help="Install git post-commit/post-merge auto-refresh hooks")
    p.add_argument("--json", action="store_true")


def _args_grep(p: argparse.ArgumentParser) -> None:
    p.add_argument("pattern", help="Regex (or literal text with -F)")
    p.add_argument("path", nargs="?", type=Path, default=Path("."), help="Directory or file (default: .)")
    p.add_argument("-i", "--ignore-case", action="store_true")
    p.add_argument("-F", "--fixed", action="store_true", help="Treat the pattern as literal text")
    p.add_argument("-g", "--glob", action="append", default=[], help="Only files matching this glob (repeatable), e.g. -g '*.py'")
    p.add_argument("-n", "--limit", type=int, default=40, help="Max lines shown in total (default: 40)")
    p.add_argument("--per-file", type=int, default=6, help="Max lines shown per file (default: 6)")
    p.add_argument("--no-symbols", action="store_true", help="Skip the enclosing function/class tag")
    p.add_argument("--json", action="store_true")


def _args_slice(p: argparse.ArgumentParser) -> None:
    p.add_argument("file", type=Path, help="Source file (.py, .sh, .js, .ts)")
    p.add_argument("symbols", nargs="*", metavar="symbol", help="Function, class, Class.method, or line range like 120-180 (several allowed)")
    p.add_argument("--callers", action="store_true", help="After the slice, list who uses each symbol in the repo")
    p.add_argument("--list", dest="list_only", action="store_true", help="List all symbols in the file")
    p.add_argument("--no-imports", action="store_true", help="Omit top-level imports header")
    p.add_argument("--raw", action="store_true", help="Omit line numbers")
    p.add_argument("--json", action="store_true")


def _args_diff(p: argparse.ArgumentParser) -> None:
    p.add_argument("base", nargs="?", help="Optional base revision/range (e.g. HEAD~1 or main)")
    p.add_argument("--staged", action="store_true", help="Diff staged changes (--cached)")
    p.add_argument("--max-tokens", type=int, default=None, help="Max output tokens (default: 1200)")
    p.add_argument("--repo", type=Path, default=Path("."), help="Repository path (default: .)")
    p.add_argument("--json", action="store_true")


def _args_json(p: argparse.ArgumentParser) -> None:
    p.add_argument("file", nargs="?", default="-", help="JSON file path or '-' for stdin (default: stdin)")
    p.add_argument("--rows", type=int, default=None, help="Sample rows to render (default: 3)")
    p.add_argument("--max-cols", type=int, default=None, help="Max table columns (default: 8)")
    p.add_argument("--json", action="store_true")


def _args_log(p: argparse.ArgumentParser) -> None:
    p.add_argument("file", nargs="?", default="-", help="Log file path or '-' for stdin (default: stdin)")
    p.add_argument("-c", "--context", type=int, default=12, help="Lines of context around each error hit")
    p.add_argument("-m", "--max-lines", type=int, default=80, help="Max output lines")
    p.add_argument("--json", action="store_true")


def _args_ports(p: argparse.ArgumentParser) -> None:
    p.add_argument("--top", type=int, default=None, help="Top N processes to show (default: 6)")
    p.add_argument("--json", action="store_true")


def _args_media(p: argparse.ArgumentParser) -> None:
    p.add_argument("file", type=Path, help="Media file path")
    p.add_argument("--sheet", type=Path, default=None, help="Output path for 4x4 contact sheet (.jpg)")
    p.add_argument("--crop", type=Path, default=None, help="Output path for 1:1 640x360 center crop (.png)")
    p.add_argument("--at", type=float, default=None, help="Timestamp in seconds for --crop (default: 35%% duration)")
    p.add_argument("--json", action="store_true")


def _args_guard(p: argparse.ArgumentParser) -> None:
    p.add_argument("--lock", default="gpu_compute", help="Lock name (default: gpu_compute)")
    p.add_argument("--lock-dir", type=Path, default=None, help="Directory for lock file (default: $XDG_RUNTIME_DIR/bag-locks or cache/locks)")
    p.add_argument("--nice", type=int, default=15, help="CPU nice priority (default: 15)")
    p.add_argument("--no-nice", action="store_true", help="Do not wrap with nice")
    p.add_argument("--no-ionice", action="store_true", help="Do not wrap with ionice -c 3")
    p.add_argument("--min-free-mb", type=int, default=0, help="Wait until at least N MB RAM is free")
    p.add_argument("--min-vram-mb", type=int, default=0, help="Require and wait for at least N MB free discrete GPU VRAM")
    p.add_argument("--timeout", type=float, default=None, help="Max seconds to wait for lock/RAM/VRAM")
    p.add_argument("--stall-timeout", type=float, default=None, help="Kill job if CPU/IO/output stops making progress for N seconds")
    p.add_argument("--max-runtime", type=float, default=None, help="Hard wall-clock runtime limit in seconds")
    p.add_argument("--watch-path", type=Path, default=None, help="Output file or directory to watch for progress")
    p.add_argument("--require-probe", type=Path, default=None, help="Require passing GPU probe JSON file before starting")
    p.add_argument("command", nargs=argparse.REMAINDER, help="Command to execute (prefix with --)")


def _args_fleet(p: argparse.ArgumentParser) -> None:
    fsub = p.add_subparsers(dest="fleet_cmd", required=True)
    pf_st = fsub.add_parser("status", help="Load, RAM, swap, disks, link speed, heat, and failed units of every host")
    pf_st.add_argument("--timeout", type=float, default=8, help="Seconds until a silent host is given up (default: 8)")
    pf_st.add_argument("--json", action="store_true")
    pf_pk = fsub.add_parser("pick", help="Pick the least-loaded awake host for heavy work")
    pf_pk.add_argument("--min-free-mb", type=int, default=1024)
    pf_pk.add_argument("--all", "--table", action="store_true", dest="all",
                       help="Show all candidate hosts ranked best-to-worst with load, RAM, and skip/lock reasons")
    pf_pk.add_argument("--json", action="store_true")
    pf_df = fsub.add_parser("diff", help="Compare one file or folder on every host with the copy here")
    pf_df.add_argument("path", help="File or folder; a path in your home folder is looked up in the home folder there")
    pf_df.add_argument("--host", action="append", help="Limit to specific host(s)")
    pf_df.add_argument("--timeout", type=float, default=30, help="Seconds until a host is given up (default: 30)")
    pf_df.add_argument("--json", action="store_true")
    pf_sy = fsub.add_parser("sync", help="Safe rsync to awake fleet hosts (dry-run by default)")
    pf_sy.add_argument("src", type=Path, help="Local file or directory to sync")
    pf_sy.add_argument("dest", help="Remote destination path on each host")
    pf_sy.add_argument("--host", action="append", help="Limit to specific host(s)")
    pf_sy.add_argument("--apply", action="store_true", help="Actually transfer files (default is dry-run)")
    pf_sy.add_argument("--json", action="store_true")
    pf_er = fsub.add_parser("err", help="Failed units and recent error journal lines across the fleet")
    pf_er.add_argument("--host", action="append", help="Limit to specific host(s)")
    pf_er.add_argument("--since", default="24h", help="Journal time window: 15m, 6h, 24h, 2d, today, yesterday, or ISO (default: 24h)")
    pf_er.add_argument("--lines", type=int, default=40, help="Max journal lines per host, 1..200 (default: 40)")
    pf_er.add_argument("--timeout", type=float, default=10, help="Seconds until a silent host is given up (default: 10)")
    pf_er.add_argument("--json", action="store_true")


def _args_scrub(p: argparse.ArgumentParser) -> None:
    p.add_argument("paths", nargs="*", type=Path, default=[Path(".")], help="Directories or files to scan (default: .)")
    p.add_argument("--blocklist", type=Path, default=None, help="Optional file of private terms to forbid")
    p.add_argument("--staged", action="store_true", help="Scan only git-staged files (for pre-commit hooks)")
    p.add_argument("--strict", action="store_true", help="Also fail when a file could not be scanned (--staged always does)")
    p.add_argument("--clean-junk", action="store_true", help="List (or with --apply, remove) __pycache__/*.bak/*.swp")
    p.add_argument("--apply", action="store_true", help="Apply reversible junk cleanup (never deletes secrets)")
    p.add_argument("--json", action="store_true")


def _args_hooks(p: argparse.ArgumentParser) -> None:
    hsub = p.add_subparsers(dest="hooks_cmd", required=True)
    ph_in = hsub.add_parser("install", help="Install pre-commit scrub + post-commit/post-merge map hooks")
    ph_in.add_argument("repo", nargs="?", type=Path, default=Path("."), help="Git repository path (default: .)")
    ph_in.add_argument("--json", action="store_true")

    hsub.add_parser("agent", help="Print how to wire the hint hook into an AI agent (changes nothing)")


def _args_doctor(p: argparse.ArgumentParser) -> None:
    p.add_argument("--no-fleet", action="store_true", help="Skip SSH fleet probe")
    p.add_argument("--json", action="store_true")


def _args_refresh(p: argparse.ArgumentParser) -> None:
    p.add_argument("--json", action="store_true")


def _args_bench(p: argparse.ArgumentParser) -> None:
    p.add_argument("--projects", type=int, default=80)
    p.add_argument("--tools", type=int, default=120)
    p.add_argument("--json", action="store_true")


def _args_init(p: argparse.ArgumentParser) -> None:
    p.add_argument("--force", action="store_true")


def _build_parser(argv: list[str]) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="bag",
        description="Cap'n Jules' Bag of Tricks — find and read things fast with few tokens.",
        epilog=_help_epilog(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--version", action="version", version=f"bag-of-tricks {__version__}")
    ap.add_argument("--config", type=Path, default=None, help="Path to config.json")
    # dest is not "cmd": `bag run` has its own argument of that name.
    sub = ap.add_subparsers(dest="bag_command", metavar="<command>", required=True)
    commands = {name: text for group in COMMANDS.values() for name, text in group.items()}
    if argv and argv[0] in commands:  # building the other parsers would double the start-up time
        commands = {argv[0]: commands[argv[0]]}
    for name, text in commands.items():
        # No help= here: the grouped epilog already lists every command once.
        p = sub.add_parser(name, description=text)
        if name not in argv:  # then it cannot be the chosen command
            continue
        add_args = _plugin(name).cli_args if name in PLUGINS else globals()[f"_args_{name}"]
        add_args(p)
    return ap


def _cmd_init(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    import json

    from .config import CONFIG_PATH, DEFAULT_CONFIG

    target = args.config or CONFIG_PATH
    if target.exists() and not args.force:
        print(f"Config already exists: {target} (pass --force to overwrite)")
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(DEFAULT_CONFIG, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote starter config: {target}")
    return 0


def _cmd_refresh(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from .fleet_map import build_location_index
    from .tool_index import build_tools_index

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
        _print_json(summary)
    else:
        fts_tag = " + SQLite FTS5" if summary["fts5"] else ""
        print(
            f"Refreshed: {summary['locations_indexed']} locations "
            f"({summary['locations_cached_skipped']} cached, {summary['locations_rescanned']} rescanned) "
            f"+ {summary['tools_indexed']} tools{fts_tag}."
        )
    return 0


def _cmd_find(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from .fleet_map import load_location_index, search_locations

    doc = load_location_index(cfg, rebuild=args.rebuild)
    args.plain_tokens = _listing_tokens(doc.get("entries"), "desc")
    hits = search_locations(doc, args.terms, kind=args.kind, host=args.host, limit=ALL_HITS, use_fts=True)
    _print_hits(hits, args.limit, args.terms, args.json, _show_location)
    return 0


def _cmd_tool(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from .tool_index import load_tools_index
    from .tool_search import search_tools

    doc = load_tools_index(cfg, rebuild=args.rebuild)
    args.plain_tokens = _listing_tokens(doc.get("tools"), "description")
    hits = search_tools(
        doc, args.terms, server=args.server, danger_only=args.danger, limit=ALL_HITS, use_fts=True
    )
    _print_hits(hits, args.limit, args.terms, args.json, _show_tool)
    return 0


def _cmd_ctx(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from .ctx_pack import DEFAULT_MAX_CHARS, build_context_pack

    if not args.repo.exists():
        print(f"bag ctx: path not found: {args.repo}", file=sys.stderr)
        return 2
    max_chars = DEFAULT_MAX_CHARS if args.max_chars is None else args.max_chars
    try:
        res = build_context_pack(args.repo, max_chars=max_chars)
    except (OSError, ValueError) as exc:
        print(f"bag ctx: {exc}", file=sys.stderr)
        return 2
    if args.json:
        _print_json(res)
    else:
        print(res["text"], end="")
    return 0


def _cmd_grep(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from .grep_compact import compact_grep

    try:
        res = compact_grep(
            args.pattern, args.path, ignore_case=args.ignore_case, fixed=args.fixed, globs=args.glob,
            limit=max(1, args.limit), per_file=max(1, args.per_file), symbols=not args.no_symbols,
        )
    except FileNotFoundError as exc:
        print(f"Path not found: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    args.plain_tokens = res["raw_tokens"]
    if args.json:
        _print_json({k: v for k, v in res.items() if k != "text"})
    else:
        print(res["text"], end="")
    return 0 if res["total_hits"] else 1


def _cmd_map(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from .repo_map import build_repo_map, install_git_hooks
    from .safety import file_tokens

    if not args.path.exists():
        print(f"bag map: path not found: {args.path}", file=sys.stderr)
        return 2
    try:
        res = build_repo_map(args.path, name=args.name)
    except (OSError, ValueError) as exc:
        print(f"bag map: {exc}", file=sys.stderr)
        return 2
    if args.path.is_file():
        args.plain_tokens = file_tokens(args.path)
    problems: list[str] = []
    hooks = install_git_hooks(args.path, problems=problems) if args.install_hooks else []
    for problem in problems:
        print(f"bag map: {problem}", file=sys.stderr)
    if args.json:
        out = {k: v for k, v in res.items() if k != "text"}
        out["hooks_installed"] = hooks
        out["hook_problems"] = problems
        _print_json(out)
    elif args.print_map or not res["map_file"]:
        text = res["text"]
        if len(text) > args.max_chars:
            text = text[: args.max_chars].rsplit("\n", 1)[0] + f"\n# truncated at {args.max_chars} of {len(text)} chars (raise --max-chars)\n"
        print(text, end="")
    else:
        print(
            f"Codemap {res['name']}: {res['files_total']} files "
            f"({res['parsed']} parsed, {res['cached']} mtime-cached, {res['chars']} chars) -> {res['map_file']}"
        )
        if hooks:
            print("Installed git hooks:", ", ".join(hooks))
    return 1 if problems else 0


def _cmd_slice(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    import re

    from .slicer import list_symbols, secret_error, slice_lines, slice_many, slice_symbol, unsupported_error

    if not args.file.is_file():
        print(f"File not found: {args.file}", file=sys.stderr)
        return 1
    if args.list_only or not args.symbols:
        syms = list_symbols(args.file)
        refused = secret_error(args.file) or (None if syms else unsupported_error(args.file))
        if args.json:
            _print_json(syms)
        if refused:
            print(refused, file=sys.stderr)
            return 2
        if args.json:
            return 0
        for s in syms:
            print(f"{s['start']:4d}-{s['end']:<4d} [{s['kind']:6s}] {s['name']}")
        if not syms:
            print(f"No symbols detected in {args.file}")
        return 0

    line_range = re.compile(r"(\d+)-(\d+)")
    numbered = not args.raw
    first_range = line_range.fullmatch(args.symbols[0])
    if len(args.symbols) > 1:
        res = slice_many(args.file, args.symbols, include_imports=not args.no_imports, numbered=numbered)
        names = [s["name"] for s in res["symbols"] if s["kind"] != "lines"]
    elif first_range:
        res = slice_lines(args.file, int(first_range[1]), int(first_range[2]), numbered=numbered)
        names = []
    else:
        res = slice_symbol(args.file, args.symbols[0], include_imports=not args.no_imports, numbered=numbered)
        names = [res["symbol"]] if res["found"] else []
    if res.get("error"):
        if args.json:
            _print_json(res)
        print(res["error"], file=sys.stderr)
        return 2
    args.plain_tokens = res.get("full_tokens")
    missing = res.get("missing") or []
    code = 0 if res["found"] and not missing else 1

    callers: list[dict] = []
    if args.callers and names:
        from .refs import find_refs
        from .safety import git_root

        folder = args.file.resolve().parent
        root = git_root(folder) or folder
        callers = [find_refs(name, root) for name in names]

    if args.json:
        if args.callers:
            res["callers"] = [{k: v for k, v in c.items() if k != "text"} for c in callers]
        _print_json(res)
        return code
    if res["found"]:
        print(res["text"], end="")
    if code:
        wanted = ", ".join(missing or args.symbols)
        avail = ", ".join(res.get("available") or [s["name"] for s in list_symbols(args.file)[:25]])
        print(f"Symbol '{wanted}' not found in {args.file}. Available: {avail}", file=sys.stderr)
    for c in callers:
        print(f"\n# --- callers of {c['symbol']} ---\n{c['text']}", end="")
    return code


def _cmd_diff(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from .diff_smart import DEFAULT_MAX_TOKENS, smart_diff

    max_tokens = DEFAULT_MAX_TOKENS if args.max_tokens is None else args.max_tokens
    res = smart_diff(args.repo, base=args.base, staged=args.staged, max_tokens=max_tokens)
    args.plain_tokens = res.get("raw_tokens")
    if args.json:
        _print_json(res)
        return 1 if res.get("error") else 0
    if res.get("error"):
        print(f"bag diff error: {res['error']}", file=sys.stderr)
        return 1
    print(res["text"], end="")
    return 0


def _cmd_json(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from .json_peek import DEFAULT_MAX_COLS, DEFAULT_ROWS, peek_json

    raw = _read_input(args.file, "JSON")
    if raw is None:
        return 1
    rows = DEFAULT_ROWS if args.rows is None else args.rows
    max_cols = DEFAULT_MAX_COLS if args.max_cols is None else args.max_cols
    try:
        res = peek_json(raw, rows=rows, max_cols=max_cols)
    except ValueError as exc:
        print(f"Invalid JSON: {exc}", file=sys.stderr)
        return 1
    args.plain_tokens = res["raw_tokens"]
    if args.json:
        _print_json(res)
    else:
        print(res["text"], end="")
    return 0


def _cmd_log(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from .log_compact import compact_log

    raw = _read_input(args.file, "Log")
    if raw is None:
        return 1
    res = compact_log(raw, context=args.context, max_lines=args.max_lines)
    args.plain_tokens = res["raw_tokens"]
    if args.json:
        _print_json(res)
    else:
        print(
            f"# bag log [{res['mode']}] {res['raw_lines']} -> {res['kept_lines']} lines "
            f"({res['raw_tokens']:,} -> {res['compact_tokens']:,} tokens, {res['saved_pct']}% saved)"
        )
        if res["text"]:
            print(res["text"], end="")
    return 0


def _cmd_ports(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from .ports_map import DEFAULT_TOP_PROCS, build_ports_map

    res = build_ports_map(top=DEFAULT_TOP_PROCS if args.top is None else args.top)
    if args.json:
        _print_json(res)
    else:
        print(res["text"], end="")
    return 0


def _cmd_media(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from .media_card import inspect_media

    res = inspect_media(args.file, sheet_out=args.sheet, crop_out=args.crop, at_sec=args.at)
    if args.json:
        _print_json(res)
        return 1 if res.get("error") else 0
    if res.get("text"):
        print(res["text"], end="")
    if res.get("error"):
        print(f"bag media error: {res['error']}", file=sys.stderr)
        return 1
    return 0


def _cmd_guard(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from .guard import run_guarded

    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print(
            "Usage: bag guard [--lock NAME] [--min-free-mb N] [--min-vram-mb N] "
            "[--stall-timeout SEC] [--require-probe FILE] -- <command...>",
            file=sys.stderr,
        )
        return 2
    return run_guarded(
        cmd,
        lock_name=args.lock,
        lock_dir=args.lock_dir,
        timeout_sec=args.timeout,
        nice_level=None if args.no_nice else args.nice,
        idle_io=not args.no_ionice,
        min_free_mb=args.min_free_mb,
        min_vram_mb=args.min_vram_mb,
        stall_timeout_sec=args.stall_timeout,
        max_runtime_sec=args.max_runtime,
        watch_path=args.watch_path,
        require_probe=args.require_probe,
    )


def _cmd_fleet(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from .fleet_ops import EX_TEMPFAIL, pick_best_host, probe_fleet, sync_to_fleet, timing_blocked

    if args.fleet_cmd == "status":
        from .fleet_view import render_status

        rows = probe_fleet(cfg, health=True, limit_sec=args.timeout)
        if args.json:
            _print_json(rows)
        else:
            print(render_status(rows), end="")
        return 0
    if args.fleet_cmd == "diff":
        from .fleet_view import diff_fleet, render_diff

        try:
            res = diff_fleet(args.path, cfg, hosts=args.host, limit_sec=args.timeout)
        except ValueError as exc:
            print(f"bag fleet diff: {exc}", file=sys.stderr)
            return 2
        if args.json:
            _print_json(res)
        else:
            print(render_diff(res), end="")
        return 0 if res["same"] else 1
    if args.fleet_cmd == "pick":
        rows = probe_fleet(cfg)
        best = pick_best_host(rows, min_free_mb=args.min_free_mb)
        blocked = timing_blocked(rows) if best is None else []
        if best and not best.get("meets_min", True):
            print(
                f"warning: no awake host has {args.min_free_mb} MB free RAM and room on /; "
                f"{best['host']} is only the best of the rest",
                file=sys.stderr,
            )
        if args.all:
            from .fleet_ops import rank_hosts
            from .fleet_view import render_pick_table

            ranked = rank_hosts(rows, min_free_mb=args.min_free_mb)
            if blocked:
                why = "; ".join(f"{r['host']}: timing session ({r['timing']})" for r in blocked)
                print(f"no host has room: {why}", file=sys.stderr)
            if args.json:
                payload: dict[str, Any] = {"best": best, "ranked": ranked, "fleet": rows}
                if blocked:
                    payload["timing_blocked"] = True
                _print_json(payload)
            else:
                print(render_pick_table(ranked), end="")
            if blocked:
                return EX_TEMPFAIL
            return 0 if best else 1
        if blocked:
            why = "; ".join(f"{r['host']}: timing session ({r['timing']})" for r in blocked)
            print(f"no host has room: {why}", file=sys.stderr)
            if args.json:
                _print_json({"best": None, "timing_blocked": True, "fleet": rows})
            return EX_TEMPFAIL
        if args.json:
            _print_json({"best": best, "fleet": rows})
        elif best:
            print(f"{best['host']} (load {best['load1']}/{best['cpus']}c, free RAM {best['mem_avail_mb']} MB)")
        else:
            print("No online host found.")
            return 1
        return 0
    if args.fleet_cmd == "sync":
        try:
            res = sync_to_fleet(args.src, args.dest, cfg, apply=args.apply, hosts=args.host)
        except (OSError, RuntimeError) as exc:
            print(f"bag fleet sync: {exc}", file=sys.stderr)
            return 1
        if args.json:
            _print_json(res)
        else:
            mode = "APPLIED" if args.apply else "DRY-RUN"
            for row in res:
                st = "OK" if row["ok"] else f"FAIL({row['returncode']})"
                print(f"[{mode}] {row['host']}: {st}" + (f" — {row['stderr']}" if row["stderr"] else ""))
            if not res:
                print("No ssh_hosts configured in config.json.")
        return 1 if any(not row["ok"] for row in res) else 0
    if args.fleet_cmd == "err":
        from .fleet_view import err_fleet, render_err

        try:
            res = err_fleet(cfg, hosts=args.host, since=args.since, lines=args.lines, limit_sec=args.timeout)
        except ValueError as exc:
            print(f"bag fleet err: {exc}", file=sys.stderr)
            return 2
        if args.json:
            _print_json(res)
        else:
            print(render_err(res), end="")
        return 0
    return 1


def _cmd_scrub(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from .secret_scrub import load_blocklist, scrub_paths

    try:
        terms = load_blocklist(args.blocklist)
    except OSError as exc:
        print(f"bag scrub: {exc}", file=sys.stderr)
        return 2
    if args.clean_junk and args.staged:
        print("Notice: --clean-junk is skipped in --staged mode.", file=sys.stderr)
    rep = scrub_paths(
        args.paths,
        blocklist=terms,
        staged=args.staged,
        strict=args.strict,
        clean=args.clean_junk and not args.staged,
        apply=args.apply,
    )
    if rep.get("error"):
        print(f"Scrub failed in {rep['root']}: {rep['error']}", file=sys.stderr)
        if args.json:
            _print_json(rep)
        return 2
    clean_rep = rep.pop("junk_cleanup", None)
    if args.json:
        out = dict(rep)
        if clean_rep is not None:
            out["junk_cleanup"] = clean_rep
        _print_json(out)
    else:
        scope = "staged files" if args.staged else "files"
        where = (
            f"across {len(rep['roots'])} paths ({', '.join(rep['roots'])})"
            if "roots" in rep
            else f"in {rep['root']}"
        )
        print(
            f"Scrubbed {rep['files_scanned']} {scope} {where}: "
            f"{len(rep['secret_hits'])} secret hits, {len(rep['junk_paths'])} junk items, "
            f"{len(rep['large_files'])} large files, {len(rep['unscanned'])} unscanned."
        )
        for h in rep["secret_hits"]:
            loc = f"{h['file']}:{h['line']}" if h["line"] else h["file"]
            print(f"  [SECRET:{h['rule']}] {loc} ({h['snippet']})")
        for u in rep["unscanned"]:
            print(f"  [UNSCANNED] {u['file']} ({u['reason']})")
        if clean_rep is not None:
            tag = "REMOVED" if clean_rep["applied"] else "WOULD REMOVE (pass --apply)"
            print(f"  [JUNK {tag}] {clean_rep['count']} item(s)")
    return 0 if rep["clean"] else 2


def _cmd_hooks(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    if args.hooks_cmd == "agent":
        from .agent_hint import hook_command, install_text

        print(install_text(hook_command()), end="")
        return 0
    from .hooks_doctor import install_all_hooks

    problems: list[str] = []
    installed = install_all_hooks(args.repo, problems=problems)
    repo = args.repo.resolve()
    if args.json:
        _print_json({"repo": str(repo), "installed": installed, "problems": problems})
    elif installed:
        print(f"Installed git hooks in {repo}: {', '.join(installed)}")
    elif not problems:
        print(f"No new hooks installed in {repo} (not a git repo or already installed).")
    for problem in problems:
        print(f"bag hooks: {problem}", file=sys.stderr)
    return 1 if problems else 0


def _cmd_doctor(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from .hooks_doctor import run_doctor

    rep = run_doctor(cfg, check_fleet=not args.no_fleet)
    if args.json:
        _print_json(rep)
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


def _cmd_bench(args: argparse.Namespace, cfg: dict[str, Any]) -> int:
    from .bench import run_benchmark

    res = run_benchmark(num_projects=args.projects, num_tools=args.tools)
    if args.json:
        _print_json(res)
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


def main(argv: list[str] | None = None) -> int:
    import time

    start = time.perf_counter()
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = _build_parser(argv)
    if not argv:
        ap.print_help()
        return 0
    args, extra = ap.parse_known_args(argv)
    command = args.bag_command
    if command == "slice" and not any(e.startswith("-") for e in extra):
        args.symbols += extra  # older argparse drops symbols typed after an option
    elif command == "do" and not any(e.startswith("-") for e in extra):
        args.words += extra
    elif extra:
        ap.error(f"unrecognized arguments: {' '.join(extra)}")

    from . import usage

    # Count what is printed; `bag stats` reads the totals. Arguments are never recorded.
    out = sys.stdout
    counted = sys.stdout = usage.CountingOut(out)
    try:
        code = _dispatch(command, args)
    finally:
        sys.stdout = out
    usage.record(command, time.perf_counter() - start, counted.chars, getattr(args, "plain_tokens", None), code)
    return code


def _dispatch(command: str, args: argparse.Namespace) -> int:
    cfg: dict[str, Any] = {}
    # `init` creates the file; a --config given to any other command must be usable.
    if command in NEEDS_CONFIG or (args.config is not None and command != "init"):
        from .config import load_config

        try:
            cfg = load_config(args.config)
        except (OSError, ValueError) as exc:
            print(f"bag: {exc}", file=sys.stderr)
            return 2

    if command in PLUGINS:
        run = _plugin(command).cli_run
        return run(args, cfg) if command in NEEDS_CONFIG else run(args)
    return globals()[f"_cmd_{command}"](args, cfg)


if __name__ == "__main__":
    raise SystemExit(main())
