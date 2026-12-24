"""AST & regex symbol slicer (`bag slice`) — read one function/class instead of the whole file.

Saves 80-95% context tokens when inspecting a specific symbol in a large script:
  - Python: exact AST node boundaries + decorators + line numbers + top-level imports
  - Supports dotted lookups (`ClassName.method_name`) and `--list` symbol inventory
  - Rust, C, C++, shell, JS, TS: tree-sitter when it is installed, else a scan with the
    standard library; assembly always by scan
  - Scripts without an extension are recognised by their `#!` line
"""
from __future__ import annotations

import ast
import re
import warnings
from bisect import bisect_left
from pathlib import Path
from typing import Any

from .languages import language_of
from .safety import is_secret_name, redact, strip_control

MAX_ALSO = 5
SECONDARY_KINDS = ("decl", "impl")


# --- loading -------------------------------------------------------------------

class _Source:
    """One file, read and parsed once."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.secret = secret_error(path) is not None
        self.src = "" if self.secret else path.read_text(encoding="utf-8-sig", errors="ignore")
        # Only "\n" ends a line: str.splitlines() also cuts at form feeds and shifts every number.
        self.lines = self.src.split("\n")
        if not self.lines[-1]:
            self.lines.pop()
        self.lang = language_of(path, self.src)
        self.tree = _parse_python(self.src) if self.lang == "python" else None

    def symbols(self) -> list[dict[str, Any]]:
        if self.lang == "python":
            return _list_python_symbols(self.tree) if self.tree else []
        return source_symbols(self.src, self.lang) if self.lang else []

    def unsupported(self) -> str | None:
        """Why no symbol can be found here, or None."""
        if self.lang or self.secret:
            return None
        what = f"'{self.path.suffix}' files" if self.path.suffix else "a file without a suffix or a known #! line"
        return f"unsupported language: no symbols for {strip_control(what)}; use a line range like 120-180, or `bag grep`"

    def import_spans(self) -> list[tuple[int, int]]:
        body = self.tree.body if self.tree else []
        return [(n.lineno, n.end_lineno or n.lineno) for n in body if isinstance(n, (ast.Import, ast.ImportFrom))]

    def text(self, start: int, end: int) -> list[str]:
        """Lines start..end (1-based, inclusive), safe to print."""
        # Redact before numbering: some patterns are anchored to the start of a line.
        return strip_control(redact("\n".join(self.lines[start - 1:end]))).split("\n") if end >= start > 0 else []


def _parse_python(src: str) -> ast.Module | None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # "\d" in the file being read is not our problem
            return ast.parse(src)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


# --- python --------------------------------------------------------------------

def _list_python_symbols(tree: ast.Module) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def visit(body: list[ast.stmt], owner: str) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                is_class = isinstance(node, ast.ClassDef)
                out.append({
                    "name": owner + node.name,
                    "kind": "class" if is_class else "method" if owner else "def",
                    "start": min([node.lineno] + [d.lineno for d in node.decorator_list]),
                    "end": node.end_lineno or node.lineno,
                })
                if is_class:
                    visit(node.body, f"{owner}{node.name}.")
            elif isinstance(node, (ast.If, ast.Try, ast.With)):  # try: import x / except: def x()
                visit(node.body, owner)
                for handler in getattr(node, "handlers", []):
                    visit(handler.body, owner)
                visit(getattr(node, "orelse", []), owner)
                visit(getattr(node, "finalbody", []), owner)

    visit(tree.body, "")
    return out


# --- every other language ------------------------------------------------------

def source_symbols(src: str, lang: str) -> list[dict[str, Any]]:
    """Symbols from tree-sitter where it is installed, else from the standard library scan."""
    from .syms_scan import scan_symbols
    from .syms_tree import tree_symbols

    parsed = tree_symbols(src, lang)
    if parsed is None:
        out = scan_symbols(src, lang)
    else:
        out, complete = parsed
        if not complete:
            out = _merge(out, scan_symbols(src, lang), src.split("\n"), lang)
    for sym in out:
        sym.pop("broken", None)
    return sorted(out, key=lambda s: (s["start"], -s["end"]))


def _merge(
    parsed: list[dict[str, Any]], scanned: list[dict[str, Any]], lines: list[str], lang: str
) -> list[dict[str, Any]]:
    """The parser's symbols plus those it missed around the code it could not parse.

    Either one can lose its place. Where their ends differ, the one on a `}` indented like the
    definition is right; when that does not decide, the brackets win if the parser had an error inside.
    """
    functions = ("func", "method", "fn")
    nested = lang in ("shell", "js", "ts", "tsx")  # functions inside functions are listed

    def closes(sym: dict[str, Any]) -> bool:
        if sym["kind"] in ("type", "const", "static", "var"):  # these end with a `;`, wherever it stands
            return False
        first, last = lines[sym["start"] - 1], lines[sym["end"] - 1]
        if sym["start"] == sym["end"]:
            return last.rstrip().endswith(("}", ";"))
        return last.startswith(first[:len(first) - len(first.lstrip())] + "}")

    def key(sym: dict[str, Any]) -> tuple[str, int]:
        return sym["name"].rsplit(".", 1)[-1], sym["start" if sym["kind"] == "impl" else "line"]

    found = {key(s): s for s in scanned}
    out: list[dict[str, Any]] = []
    # A definition reported inside a function body is a misread statement.
    bodies = [] if nested else sorted((s["start"], s["end"]) for s in scanned if s["kind"] in functions)
    starts = [start for start, _ in bodies]
    taken = {s[at] for s in scanned if s["kind"] in functions for at in ("line", "end")}
    for sym in parsed:
        other = found.pop(key(sym), None)
        if other:
            by_scan = closes(other) if closes(other) != closes(sym) else sym["broken"]
            named = max(*((other, sym) if sym["broken"] else (sym, other)), key=lambda s: len(s["name"]))
            sym = {**sym, "name": named["name"], "kind": named["kind"], "end": (other if by_scan else sym)["end"]}
            if sym["broken"] and not nested:  # the parser can start at the function above, or miss Rust attributes
                sym["start"] = other["start"] if lang == "rust" else max(sym["start"], other["start"])
            if sym["end"] < sym["start"]:
                sym.update(start=other["start"], end=other["end"])
        elif not nested and sym["broken"] and sym["kind"] in (*functions, "decl") and taken & {sym["line"], sym["end"]}:
            continue  # a macro or a type taken for the name of the function that is there
        elif not nested and sym["broken"] and sym["kind"] == "var" and bisect_left(starts, sym["end"]) > bisect_left(starts, sym["start"]):
            continue  # a variable that holds whole functions
        elif sym["kind"] != "macro":
            at = bisect_left(starts, sym["start"]) - 1
            if at >= 0 and sym["start"] <= bodies[at][1]:
                continue
        out.append(sym)
    return out + list(found.values())


# --- public API ----------------------------------------------------------------

def list_symbols(path: Path) -> list[dict[str, Any]]:
    return _Source(Path(path)).symbols()


def unsupported_error(path: Path) -> str | None:
    """Why `path` cannot have symbols, or None when its language is known."""
    return _Source(Path(path)).unsupported()


def _match_symbol(syms: list[dict[str, Any]], symbol: str) -> list[dict[str, Any]]:
    """Exact name, else method suffix, else case-insensitive substring; every match of that tier."""
    if not symbol:
        return []
    # `ada::parser::parse` -> `ada.parser.parse`, `parser.parse`, `parse`: C++ namespaces are not part of a name here.
    parts = symbol.split("::") if "::" in symbol else [symbol]
    for i in range(len(parts)):
        name = ".".join(parts[i:])
        found = [s for s in syms if s["name"] == name] or [s for s in syms if s["name"].endswith("." + name)]
        if found:
            break
    else:
        low = ".".join(parts).lower()
        found = [s for s in syms if low in s["name"].lower()]
    # The code itself before a prototype, and the type before its `impl` blocks.
    return sorted(found, key=lambda s: s["kind"] in SECONDARY_KINDS)


def _also(matches: list[dict[str, Any]]) -> str:
    """Header note naming the definitions that also matched but are not shown."""
    if len(matches) < 2:
        return ""
    rest = matches[1:]
    parts = [("" if s["name"] == matches[0]["name"] else f"{s['name']} ") + f"L{s['start']}-{s['end']}" for s in rest[:MAX_ALSO]]
    more = f", +{len(rest) - MAX_ALSO} more" if len(rest) > MAX_ALSO else ""
    return f"; also {', '.join(parts)}{more}"


def _numbered(body: list[str], start: int, numbered: bool) -> list[str]:
    return [f"{num:4d} | {ln}" for num, ln in enumerate(body, start)] if numbered else body


def _imports(source: _Source) -> list[str]:
    return [ln for st, en in source.import_spans() for ln in source.text(st, en)]


def _savings(src: str, snippet: str) -> dict[str, Any]:
    full_tokens = max(1, (len(src) + 3) // 4)
    slice_tokens = max(1, (len(snippet) + 3) // 4)
    return {
        "full_tokens": full_tokens,
        "slice_tokens": slice_tokens,
        "saved_pct": round(max(0.0, (1.0 - slice_tokens / full_tokens) * 100.0), 1),
        "text": snippet,
    }


def secret_error(path: Path) -> str | None:
    """Why this file is not opened, or None when it may be read."""
    if is_secret_name(path.name) or is_secret_name(path.resolve().name):
        return f"refusing to read secret file: {strip_control(str(path))}"
    return None


def _refusal(path: Path) -> dict[str, Any]:
    return {"found": False, "file": str(path), "available": [], "error": secret_error(path)}


def slice_symbol(path: Path, symbol: str, *, include_imports: bool = True, numbered: bool = True) -> dict[str, Any]:
    source = _Source(path)
    if source.secret:
        return {**_refusal(path), "symbol": symbol}
    syms = source.symbols()
    matches = _match_symbol(syms, symbol)
    if not matches:
        missing = {"found": False, "file": str(path), "symbol": symbol, "available": [s["name"] for s in syms[:25]]}
        return {**missing, "error": source.unsupported()} if source.unsupported() else missing

    target = matches[0]
    st, en = target["start"], target["end"]
    out_parts: list[str] = [f"# {strip_control(str(path))}:{st}-{en} ({target['kind']} {target['name']}{_also(matches)})"]
    imports = _imports(source) if include_imports else []
    if imports:
        out_parts.append("# --- imports ---")
        out_parts.extend(imports)
        out_parts.append("# --- symbol ---")
    out_parts.extend(_numbered(source.text(st, en), st, numbered))
    return {
        "found": True,
        "file": str(path),
        "symbol": target["name"],
        "kind": target["kind"],
        "start_line": st,
        "end_line": en,
        "also": [{"name": s["name"], "start_line": s["start"], "end_line": s["end"]} for s in matches[1:]],
        **_savings(source.src, "\n".join(out_parts) + "\n"),
    }


def _enclosing_names(syms: list[dict[str, Any]], start: int, end: int, cap: int = 3) -> list[str]:
    hits = [s for s in syms if s["start"] <= end and s["end"] >= start]
    hits.sort(key=lambda s: (s["end"] - s["start"], s["start"]))
    names = list(dict.fromkeys(s["name"] for s in hits))
    return names[:cap] + ([f"+{len(names) - cap} more"] if len(names) > cap else [])


def _clamp(start: int, end: int, total: int) -> tuple[int, int, str]:
    """Range clamped to the file, plus a note when it started past the last line."""
    lo, hi = sorted((int(start), int(end)))
    if not total:
        return 0, 0, "; file is empty"
    note = f"; asked for {lo}-{hi}, file has {total} lines" if lo > total else ""
    lo = min(max(1, lo), total)
    return lo, max(lo, min(hi, total)), note


def slice_lines(path: Path, start: int, end: int, *, numbered: bool = True) -> dict[str, Any]:
    """Slice an inclusive 1-based line range, clamped to the file, in slice_symbol's shape."""
    source = _Source(path)
    if source.secret:
        return {**_refusal(path), "symbol": f"L{start}-{end}"}
    lo, hi, past = _clamp(start, end, len(source.lines))
    name = f"L{lo}-{hi}"
    enclosing = _enclosing_names(source.symbols(), lo, hi) if hi else []
    note = f" in {', '.join(enclosing)}" if enclosing else ""
    out_parts = [f"# {strip_control(str(path))}:{lo}-{hi} ({name}{note}{past})"]
    out_parts.extend(_numbered(source.text(lo, hi), lo, numbered))
    return {
        "found": True,
        "file": str(path),
        "symbol": name,
        "kind": "lines",
        "start_line": lo,
        "end_line": hi,
        "enclosing": enclosing,
        **_savings(source.src, "\n".join(out_parts) + "\n"),
    }


def slice_many(
    path: Path,
    symbols: list[str],
    *,
    include_imports: bool = True,
    numbered: bool = True,
) -> dict[str, Any]:
    """Slice several symbols/line-ranges (`120-180`) from one file, imports header once."""
    source = _Source(path)
    if source.secret:
        return {**_refusal(path), "symbols": [], "missing": list(symbols)}
    total = len(source.lines)
    syms = source.symbols()

    blocks: list[dict[str, Any]] = []
    missing: list[str] = []
    for spec in symbols:
        item = spec.strip()
        if not item:
            continue
        rng = re.fullmatch(r"(\d+)\s*-\s*(\d+)", item)
        if rng:
            lo, hi, past = _clamp(int(rng[1]), int(rng[2]), total)
            blocks.append({"name": f"L{lo}-{hi}", "kind": "lines", "start": lo, "end": hi, "note": past})
            continue
        matches = _match_symbol(syms, item)
        if matches:
            blocks.append({**matches[0], "note": _also(matches)})
        elif item not in missing:
            missing.append(item)

    # File order, outer blocks first; drop repeats, join ranges that overlap.
    blocks.sort(key=lambda b: (b["start"], -b["end"]))
    kept: list[dict[str, Any]] = []
    for block in blocks:
        if any(k["start"] <= block["start"] and block["end"] <= k["end"] for k in kept):
            continue
        last = kept[-1] if kept else None
        if last and last["kind"] == block["kind"] == "lines" and block["start"] <= last["end"]:
            last.update(end=block["end"], name=f"L{last['start']}-{block['end']}")
            continue
        kept.append(block)

    imports = _imports(source) if include_imports else []
    # An asked-for block that already covers an import line would print it twice.
    header = [
        ln for st, en in source.import_spans()
        if not any(k["start"] <= st and en <= k["end"] for k in kept) for ln in source.text(st, en)
    ] if include_imports else []

    out_parts: list[str] = [
        f"# {strip_control(str(path))}: {len(kept)} block{'s' if len(kept) != 1 else ''}, {total} lines"
    ]
    if header:
        out_parts.append("# --- imports ---")
        out_parts.extend(header)
    for block in kept:
        label = "lines" if block["kind"] == "lines" else f"{block['kind']} {block['name']}"
        out_parts.append(f"# --- {label} (L{block['start']}-{block['end']}{block['note']}) ---")
        out_parts.extend(_numbered(source.text(block["start"], block["end"]), block["start"], numbered))
    if missing:
        out_parts.append(f"# missing: {', '.join(missing)}" + (f" ({source.unsupported()})" if source.unsupported() else ""))

    unsupported = source.unsupported() if missing else None
    return {
        **({"error": unsupported} if unsupported and not kept else {}),
        "found": bool(kept),
        "file": str(path),
        "imports": imports,
        "symbols": [
            {"name": b["name"], "kind": b["kind"], "start_line": b["start"], "end_line": b["end"]} for b in kept
        ],
        "missing": missing,
        **_savings(source.src, "\n".join(out_parts) + "\n"),
    }
