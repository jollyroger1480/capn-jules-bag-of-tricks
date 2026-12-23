"""Static-only CLI & MCP tool indexer with automatic danger flags.

NEVER executes a binary and NEVER passes -h/--help. Many custom ops scripts
ignore -h and run live mutations when probed. Instead, this indexer reads
source text via ast.parse + regex and attaches safety tags:
  [runs-on-h]       Script appears to run at top-level without help handling
  [paid-api]        References paid external API endpoints
  [live-write]      Performs remote write/delete/publish mutations
  [desktop-control] Synthesizes mouse/keyboard/window GUI actions
"""
from __future__ import annotations

import ast
import json
import os
import re
import time
import warnings
from pathlib import Path
from typing import Any

from .config import config_sig, expand_path, get_cache_dir, load_config
from .safety import write_private
from .fts_store import rebuild_fts

SCRIPT_EXT = {".py", ".sh", ".bash", ".js", ".mjs"}
SECRET_EXT = {
    ".key", ".env", ".pem", ".token", ".json", ".txt", ".log",
    ".md", ".csv", ".yaml", ".yml", ".toml", ".service", ".timer",
}
TEST_RE = re.compile(r"(^test_|_test\.py$|^conftest\.py$|^tests?$)", re.I)
BAK_RE = re.compile(r"(\.bak|\.orig$|~$|\.old$|\.rej$|\.swp$|\.pyc$)", re.I)

HELP_PY_RE = re.compile(
    r"\b(argparse|optparse|click|typer|docopt|fire\.Fire|getopt)\b|[\"']--help[\"']|[\"']-h[\"']"
)
HELP_SH_RE = re.compile(r"(-h\|--help|--help\||[\"' (]--help[\"' )]|getopts|\b-h\))")
MAIN_RE = re.compile(r"""if\s+__name__\s*==\s*['"]__main__['"]""")

PAID_API_RE = re.compile(
    r"api\.openai\.com|api\.anthropic\.com|api\.x\.ai|api\.exa\.ai|api\.firecrawl\.dev|"
    r"queue\.fal\.run|fal\.run/|\bfal_client\b|api\.replicate\.com|api\.elevenlabs\.io|"
    r"api\.twilio\.com|serpapi\.com"
)
LIVE_WRITE_RE = re.compile(
    r"\b(deploy_prod|delete_resource|update_production|publish_release|"
    r"drop_table|force_push|destroy_stack|rm\s+-rf)\b|"
    r"requests\.(post|put|patch|delete)\s*\([^)\n]*(?:publish|delete|deployments|releases|billing)",
    re.I,
)
DESKTOP_ACTIONS = {
    "click", "drag", "type_text", "press_key", "scroll", "set_value",
    "perform_action", "activate_window", "move_window", "resize_window", "run_batch",
}


def tools_index_path(cache_dir: Path | None = None) -> Path:
    return (cache_dir or get_cache_dir()) / "tools.json"


def _code_lines(src: str) -> str:
    keep = []
    for ln in src.splitlines():
        s = ln.lstrip()
        if s.startswith(("#", "//", "def ", "async def ", "function ", "*", "/*")):
            continue
        keep.append(ln)
    return "\n".join(keep)


CLI_LIBS = {"argparse", "optparse", "click", "typer", "docopt", "fire", "getopt", "cyclopts", "plac"}
# Top-level `NAME = call(...)` that only builds a value; anything else at top level counts as running.
BENIGN_CALLS = {
    "compile", "Path", "getLogger", "get", "getenv", "namedtuple", "TypeVar", "field", "set", "dict",
    "list", "tuple", "frozenset", "int", "str", "float", "bool", "bytes", "join", "dirname", "abspath",
    "expanduser", "resolve", "home", "cwd", "Lock", "RLock", "Event", "defaultdict", "OrderedDict",
    "Counter", "deque", "object", "sorted", "len", "range", "enumerate", "NewType", "partial",
}


def python_handles_help(src: str, tree: ast.AST | None = None) -> bool:
    """True when a Python script really answers -h/--help.

    Decided from the syntax tree: it imports a command-line library, or it reads
    sys.argv and mentions "-h"/"--help". A `df -h` argument or a `.click()` method
    call does not count. Source that does not parse falls back to the text pattern.
    """
    if tree is None:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                tree = ast.parse(src)
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return bool(HELP_PY_RE.search(src))
    reads_argv = False
    help_literal = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name.split(".")[0] in CLI_LIBS for a in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] in CLI_LIBS:
                return True
            if node.module == "sys" and any(a.name == "argv" for a in node.names):
                reads_argv = True
        elif isinstance(node, ast.Attribute) and node.attr == "argv":
            reads_argv = True
        elif isinstance(node, ast.Constant) and node.value in ("-h", "--help"):
            help_literal = True
    return reads_argv and help_literal


def _call_name(call: ast.Call) -> str:
    fn = call.func
    return fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")


def _runs_at_top_level(src: str, tree: ast.Module) -> bool:
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.If) and "__name__" in (ast.get_source_segment(src, node.test) or ""):
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            value = node.value
            if value is None:
                continue
            if any(isinstance(n, ast.Call) and _call_name(n) not in BENIGN_CALLS for n in ast.walk(value)):
                return True
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        if any(isinstance(n, ast.Call) for n in ast.walk(node)):
            return True
    return False


def _extract_python_doc_and_flags(src: str) -> tuple[str, list[str], bool]:
    desc = ""
    flags: list[str] = []
    has_main = bool(MAIN_RE.search(src))
    runs_top = False
    tree: ast.Module | None = None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(src)
        doc = ast.get_docstring(tree) or ""
        if doc:
            desc = doc.strip().splitlines()[0].strip()[:140]
        runs_top = _runs_at_top_level(src, tree)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        tree = None

    code = _code_lines(src)
    handles_help = python_handles_help(src, tree) if tree is not None else bool(HELP_PY_RE.search(src))
    if (has_main or runs_top) and not handles_help:
        flags.append("runs-on-h")
    if PAID_API_RE.search(code):
        flags.append("paid-api")
    if LIVE_WRITE_RE.search(code):
        flags.append("live-write")
    return desc, sorted(set(flags)), (has_main or runs_top)


def _extract_shell_doc_and_flags(src: str) -> tuple[str, list[str]]:
    desc = ""
    for ln in src.splitlines()[1:10]:
        s = ln.strip()
        if s.startswith("#") and len(s) > 2:
            desc = s.lstrip("#").strip()[:140]
            break
    flags: list[str] = []
    code = _code_lines(src)
    if not HELP_SH_RE.search(src) and len(code.strip().splitlines()) > 1:
        flags.append("runs-on-h")
    if PAID_API_RE.search(code):
        flags.append("paid-api")
    if LIVE_WRITE_RE.search(code):
        flags.append("live-write")
    return desc, sorted(set(flags))


SNIFF_BYTES = 32768
SCAN_VERSION = 2  # bump when flag detection changes, so cached rows are re-read
MAX_SCRIPT_BYTES = 2_000_000


def _read_script(p: Path, size: int) -> str | None:
    """Text of a script, or None for a binary. Only the first 32 KB of a binary is ever read;
    a script is read whole (up to 2 MB) so flags near the end of a long file are not lost."""
    with p.open("rb") as fh:
        raw = fh.read(SNIFF_BYTES)
        if b"\x00" in raw:
            return None
        if size > len(raw):
            raw += fh.read(MAX_SCRIPT_BYTES - len(raw))
    return raw.decode("utf-8", errors="ignore")


def _scan_source_dir(root: Path, mode: str, prev: dict[str, dict[str, Any]] | None = None,
                     stats: dict[str, int] | None = None) -> list[dict[str, Any]]:
    """Index one tool directory. `prev` maps path -> earlier row; a row whose file has the
    same (mtime_ns, size) is reused without opening the file."""
    out: list[dict[str, Any]] = []
    prev = prev or {}
    if not root.is_dir():
        return out
    try:
        entries = sorted(os.scandir(root), key=lambda e: e.name)
    except OSError:
        return out

    for entry in entries:
        name = entry.name
        if name.startswith(".") or TEST_RE.search(name) or BAK_RE.search(name):
            continue
        p = Path(entry.path)
        if not entry.is_file() or p.suffix.lower() in SECRET_EXT:
            continue
        try:
            st = p.stat()
            if st.st_size == 0:
                continue
        except OSError:
            continue

        is_exec = os.access(p, os.X_OK)
        ext = p.suffix.lower()
        if mode == "bin" and not is_exec:
            continue
        if mode == "localbin" and not is_exec:
            continue
        if mode == "scripts" and ext not in SCRIPT_EXT and not is_exec:
            continue

        sig = [st.st_mtime_ns, st.st_size]
        old = prev.get(str(p))
        if old and old.get("sig") == sig and old.get("root") == root.name:
            out.append(old)
            if stats is not None:
                stats["cached"] = stats.get("cached", 0) + 1
            continue
        if stats is not None:
            stats["scanned"] = stats.get("scanned", 0) + 1

        desc = ""
        danger: list[str] = []
        kind = "binary"
        try:
            txt = _read_script(p, st.st_size)
            if txt is not None:
                first = txt.splitlines()[0] if txt else ""
                if ext == ".py" or "python" in first:
                    kind = "python"
                    desc, danger, _ = _extract_python_doc_and_flags(txt)
                elif ext in {".sh", ".bash"} or "sh" in first:
                    kind = "shell"
                    desc, danger = _extract_shell_doc_and_flags(txt)
                elif ext in {".js", ".mjs"} or "node" in first:
                    kind = "node"
                    code = _code_lines(txt)
                    if PAID_API_RE.search(code):
                        danger.append("paid-api")
                    if LIVE_WRITE_RE.search(code):
                        danger.append("live-write")
        except OSError:
            pass

        out.append({
            "src": "cli",
            "name": name,
            "kind": kind,
            "path": str(p),
            "description": desc or f"Local {kind} tool in {root.name}",
            "danger": sorted(set(danger)),
            "keywords": " ".join(re.split(r"[-_.\s]+", name.lower())),
            "sig": sig,
            "root": root.name,
        })
    return out


def _scan_mcp_wrappers(servers_dir: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not servers_dir.is_dir():
        return out
    for srv_entry in sorted(os.scandir(servers_dir), key=lambda e: e.name):
        if not srv_entry.is_dir() or srv_entry.name.startswith("."):
            continue
        srv = srv_entry.name
        for fn_entry in sorted(os.scandir(srv_entry.path), key=lambda e: e.name):
            if not fn_entry.is_file() or not fn_entry.name.endswith(".py") or fn_entry.name.startswith("_"):
                continue
            name = fn_entry.name[:-3]
            desc = ""
            danger: list[str] = []
            try:
                head = Path(fn_entry.path).read_text(encoding="utf-8", errors="ignore")[:2000]
                m = re.search(r'"""\s*(.*?)\s*(?:\n|""")', head, re.S)
                if m:
                    desc = m.group(1).strip()[:140]
                if PAID_API_RE.search(head):
                    danger.append("paid-api")
            except OSError:
                pass
            if name in DESKTOP_ACTIONS:
                danger.append("desktop-control")
            out.append({
                "src": srv,
                "name": name,
                "kind": "mcp",
                "path": fn_entry.path,
                "description": desc or f"MCP wrapper for {srv}/{name}",
                "danger": sorted(set(danger)),
                "keywords": f"{srv} " + " ".join(re.split(r"[-_.\s]+", name.lower())),
            })
    return out


def _apply_overrides(tools: list[dict[str, Any]], overrides_path: Path) -> list[dict[str, Any]]:
    if not overrides_path.is_file():
        return tools
    try:
        ov = json.loads(overrides_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return tools

    excludes = set(ov.get("exclude") or [])
    by_name = ov.get("tools") or {}
    out: list[dict[str, Any]] = []
    for t in tools:
        if t["name"] in excludes:
            continue
        patch = by_name.get(t["name"])
        if isinstance(patch, dict):
            if patch.get("description"):
                t["description"] = str(patch["description"])
            if patch.get("keywords"):
                t["keywords"] = (t.get("keywords", "") + " " + str(patch["keywords"])).strip()
            danger = set(t.get("danger") or [])
            danger.update(patch.get("add_danger") or [])
            danger.difference_update(patch.get("remove_danger") or [])
            t["danger"] = sorted(danger)
        out.append(t)
    return out


def scan_cache_path(cache_dir: Path | None = None) -> Path:
    return (cache_dir or get_cache_dir()) / "tools.scan.json"


def _apply_overrides_copy(tools: list[dict[str, Any]], overrides_path: Path) -> list[dict[str, Any]]:
    # Overrides edit rows in place; the scan cache must keep the rows as scanned.
    return _apply_overrides([dict(t) for t in tools], overrides_path)


def build_tools_index(
    cfg: dict[str, Any] | None = None,
    *,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    cfg = cfg or load_config()
    tcfg = cfg["tools"]
    tools: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    stats = {"scanned": 0, "cached": 0}

    scan_file = scan_cache_path(cache_dir)
    prev: dict[str, dict[str, Any]] = {}
    try:
        old_scan = json.loads(scan_file.read_text(encoding="utf-8"))
        if isinstance(old_scan, dict) and old_scan.get("version") == SCAN_VERSION:
            prev = {str(r.get("path")): r for r in old_scan.get("rows") or [] if isinstance(r, dict)}
    except (OSError, ValueError):
        prev = {}

    for src_item in tcfg.get("sources") or []:
        p = expand_path(str(src_item.get("path", "")))
        mode = str(src_item.get("mode", "scripts"))
        for row in _scan_source_dir(p, mode, prev, stats):
            if row["path"] not in seen_paths:
                seen_paths.add(row["path"])
                tools.append(row)
    cli_rows = list(tools)

    mcp_raw = str(tcfg.get("mcp_servers_dir") or "").strip()
    if mcp_raw:
        for row in _scan_mcp_wrappers(expand_path(mcp_raw)):
            if row["path"] not in seen_paths:
                seen_paths.add(row["path"])
                tools.append(row)

    ov_raw = str(tcfg.get("overrides_file") or "").strip()
    tools = _apply_overrides_copy(tools, expand_path(ov_raw)) if ov_raw else [dict(t) for t in tools]
    for t in tools:
        t.pop("sig", None)
        t.pop("root", None)

    fts_indexed = rebuild_fts(tools=tools, cache_dir=cache_dir)

    doc = {
        "updated_at": int(time.time()),
        "config_sig": config_sig(tcfg),
        "fts5": fts_indexed,
        "scanned": stats["scanned"],
        "cached": stats["cached"],
        "count": len(tools),
        "tools": tools,
    }
    write_private(scan_file, json.dumps({"version": SCAN_VERSION, "rows": cli_rows}, separators=(",", ":")) + "\n")
    write_private(tools_index_path(cache_dir), json.dumps(doc, separators=(",", ":")) + "\n")
    return doc


def load_tools_index(
    cfg: dict[str, Any] | None = None,
    *,
    rebuild: bool = False,
    cache_dir: Path | None = None,
) -> dict[str, Any]:
    cfg = cfg or load_config()
    out_file = tools_index_path(cache_dir)
    max_age = int(cfg["tools"].get("max_age_sec") or 86400)
    if not rebuild and out_file.is_file():
        try:
            doc = json.loads(out_file.read_text(encoding="utf-8"))
            fresh = (time.time() - float(doc.get("updated_at", 0))) < max_age
            # Stale, or built from another --config: rescan (cheap, unchanged files are reused).
            if fresh and doc.get("config_sig") == config_sig(cfg["tools"]):
                return doc
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    return build_tools_index(cfg, cache_dir=cache_dir)
