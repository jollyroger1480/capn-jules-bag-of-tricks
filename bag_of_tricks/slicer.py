"""AST & regex symbol slicer (`bag slice`) — read one function/class instead of the whole file.

Saves 80-95% context tokens when inspecting a specific symbol in a large script:
  - Python: exact AST node boundaries + decorators + line numbers + top-level imports
  - Supports dotted lookups (`ClassName.method_name`) and `--list` symbol inventory
  - Shell / JS / TS: a small scanner that knows quotes, comments, heredocs and templates
  - Scripts without an extension are recognised by their `#!` line
"""
from __future__ import annotations

import ast
import re
import warnings
from pathlib import Path
from typing import Any

from .safety import is_secret_name, redact, strip_control

SHELL_EXTS = {".sh", ".bash", ".zsh", ".ksh"}
PY_EXTS = {".py", ".pyw", ".pyi"}
SHEBANG_RE = re.compile(r"^#!.*?\b(python|bash|dash|zsh|ksh|sh|node|nodejs|deno|bun)[\d.]*(?:\s|$)")
# The body brace may sit on this line or (nothing but a comment left here) on the next one.
SH_FUNC_RE = re.compile(
    r"^\s*(?:function\s+([A-Za-z_][\w.:-]*)\s*(?:\(\s*\)\s*)?|([A-Za-z_][\w.:-]*)\s*\(\s*\)\s*)(?:\{|#|$)"
)
JS_FUNC_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:(?:declare|abstract|async)\s+){0,3}(?:"
    r"function(?:\s*\*\s*|\s+)([A-Za-z_$][\w$]*)|"
    r"class\s+([A-Za-z_$][\w$]*)|"
    r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]{0,200}(?:=>[^=]{0,200}){0,4})?=\s*"
    r"(?:async\s+)?(?:function\s*\*?(?:\s+[A-Za-z_$][\w$]*)?\s*\(|\(|<[^=()]{1,80}>\s*\(|[A-Za-z_$][\w$]*\s*=>)"
    r")"
)
HEREDOC_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_]\w*)\1")
JS_STRING_RE = {
    "'": re.compile(r"'[^'\\]*(?:\\.[^'\\]*)*'"),
    '"': re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"'),
    "/": re.compile(r"/(?![*/])(?:[^\\/\[]|\\.|\[(?:[^\]\\]|\\.)*\])+/"),
}
JS_REGEX_AFTER = re.compile(r"(?:^|[(,=:\[!&|?{;+*%~^-]|=>|\b(?:return|typeof|case|in|of))\s*$")
FALLBACK_LINES = 40  # shown when no closing brace is found
MAX_ALSO = 5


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
        self.lang = _language(path.suffix.lower(), self.lines[0] if self.lines else "")
        self.tree = _parse_python(self.src) if self.lang == "python" else None

    def symbols(self) -> list[dict[str, Any]]:
        if self.lang == "python":
            return _list_python_symbols(self.tree) if self.tree else []
        return _list_regex_symbols(self.lines, self.lang, hash_comments=not self.path.suffix)

    def import_spans(self) -> list[tuple[int, int]]:
        body = self.tree.body if self.tree else []
        return [(n.lineno, n.end_lineno or n.lineno) for n in body if isinstance(n, (ast.Import, ast.ImportFrom))]

    def text(self, start: int, end: int) -> list[str]:
        """Lines start..end (1-based, inclusive), safe to print."""
        # Redact before numbering: some patterns are anchored to the start of a line.
        return strip_control(redact("\n".join(self.lines[start - 1:end]))).split("\n") if end >= start > 0 else []


def _language(suffix: str, first_line: str) -> str:
    if suffix in PY_EXTS:
        return "python"
    if suffix in SHELL_EXTS:
        return "shell"
    if not suffix:
        m = SHEBANG_RE.match(first_line[:200])
        if m:
            return {"python": "python", "node": "js", "nodejs": "js", "deno": "js", "bun": "js"}.get(m[1], "shell")
    return "js"


def script_language(path: Path) -> str | None:
    """Language of an extensionless script from its `#!` line, else None."""
    if path.suffix:
        return None
    try:
        with path.open("rb") as fh:
            first = fh.read(200).decode("utf-8", errors="replace").split("\n")[0]
    except OSError:
        return None
    return _language("", first) if SHEBANG_RE.match(first) else None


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


# --- shell and JS --------------------------------------------------------------

def _sh_block_end(lines: list[str], start: int, stop: int, words: set[str]) -> int | None:
    """Line count up to the `}` closing the function at index `start`, or None."""
    depth = 0
    quote = ""
    idx = start
    while idx < stop:
        ln = lines[idx]
        heredocs: list[str] = []
        i, n = 0, len(ln)
        while i < n:
            ch = ln[i]
            if quote:
                if ch == "\\" and quote != "'":
                    i += 1
                elif ch == quote[-1]:
                    quote = ""
            elif ch == "\\":
                i += 1
            elif ch == "#" and (i == 0 or ln[i - 1] in " \t;&|()"):  # not ${#arr[@]} or $#
                break
            elif ch in "'\"":
                quote = "$'" if ch == "'" and i and ln[i - 1] == "$" else ch
            elif ch == "<" and ln.startswith("<<", i):
                if ln.startswith("<<<", i):
                    i += 2
                else:
                    m = HEREDOC_RE.match(ln, i)
                    if m and m[2] in words:
                        heredocs.append(m[2])
                        i = m.end() - 1
            elif ch == "{":
                depth += 1
            elif ch == "}" and depth:
                depth -= 1
                if depth == 0:
                    return idx + 1
            i += 1
        idx += 1
        for word in heredocs:
            while idx < stop and lines[idx].strip() != word:
                idx += 1
            idx += 1
    return None


def _js_block_end(lines: list[str], start: int, stop: int, *, is_const: bool, hash_comments: bool) -> tuple[int | None, bool]:
    """(line count up to the end of the function/class at index `start` or None, is it a function)."""
    stack: list[str] = []  # ( [ { ` plus $ = `${`, T = type literal, B = the body itself
    comment = arrow = False
    prev = ""  # last two significant characters
    for idx in range(start, stop):
        ln = lines[idx]
        dead: set[str] = set()  # quote characters with no partner left on this line
        i, n = 0, len(ln)
        while i < n:
            ch = ln[i]
            if comment:
                j = ln.find("*/", i)
                if j < 0:
                    break
                comment = False
                i = j + 2
                continue
            if stack and stack[-1] == "`":
                if ch == "\\":
                    i += 1
                elif ch == "`":
                    stack.pop()
                    prev = "`"
                elif ch == "$" and ln.startswith("${", i):
                    stack.append("$")
                    prev = "{"
                    i += 1
                i += 1
                continue
            if ch.isspace():
                i += 1
                continue
            if ch == "/" and ln.startswith("//", i):
                break
            if ch == "/" and ln.startswith("/*", i):
                comment = True
                i += 2
                continue
            if ch == "#" and hash_comments and (i == 0 or ln[i - 1].isspace()):
                break
            if ch in JS_STRING_RE and ch not in dead and (ch != "/" or JS_REGEX_AFTER.search(ln[max(0, i - 40):i])):
                m = JS_STRING_RE[ch].match(ln, i)
                if m:
                    i = m.end()
                    prev = '"'
                    continue
                dead.add(ch)  # an apostrophe in JSX text, not a string
            if ch in "([`":
                stack.append(ch)
            elif ch == "{":
                if stack:
                    stack.append("{")
                else:  # `): {a: number} {` and `<T = {}>`: a brace after these belongs to a type
                    stack.append("T" if prev[-1:] in tuple(":|&<,=") else "B")
            elif ch in ")]":
                if stack and stack[-1] == ("(" if ch == ")" else "["):
                    stack.pop()
            elif ch == "}":
                while stack and stack[-1] not in "{$TB":
                    stack.pop()
                if stack and stack.pop() == "B":
                    return idx + 1, True
            elif not stack:
                if ch == ";":
                    return idx + 1, arrow or not is_const
                if ch == ">" and prev[-1:] == "=":
                    arrow = True
            prev = prev[-1:] + ch
            i += 1
        if stack or comment:
            continue
        follow = next((x for x in (ln2.strip() for ln2 in lines[idx + 1:min(stop, idx + 4)]) if x), "")
        if is_const:  # an expression body ends where the statement does
            done = prev != "=>" and prev[-1:] not in tuple("=,+-*&|?:<(.")
            if done and not follow.startswith((".", "?", ":", "&&", "||", "+", "-", "*", "=", ",", "{")):
                return idx + 1, arrow
        elif JS_FUNC_RE.match(follow):  # overload or `declare` line without a body
            return idx + 1, True
    return None, True


def _list_regex_symbols(lines: list[str], lang: str, *, hash_comments: bool) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    shell = lang == "shell"
    rx = SH_FUNC_RE if shell else JS_FUNC_RE
    words = {ln.strip() for ln in lines if len(ln) < 80} if shell else set()
    misses = 0
    for idx, ln in enumerate(lines):
        m = rx.match(ln)
        if not m:
            continue
        name = next((g for g in m.groups() if g), None)
        if not name:
            continue
        # Unbalanced files: stop rescanning to the end of the file for every function.
        stop = len(lines) if misses < 10 else min(len(lines), idx + 100)
        if shell:
            if not m[0].endswith("{"):
                after = next((x for x in (s.strip() for s in lines[idx + 1:idx + 6]) if x and x[0] != "#"), "")
                if not after.startswith("{"):
                    continue
            end = _sh_block_end(lines, idx, stop, words)
        else:
            end, is_func = _js_block_end(lines, idx, stop, is_const=bool(m[3]), hash_comments=hash_comments)
            if not is_func:  # const total = (a + b) * 2
                continue
        if end is None:
            misses += 1
            end = min(len(lines), idx + FALLBACK_LINES)
        out.append({"name": name, "kind": "func", "start": idx + 1, "end": end})
    return out


# --- public API ----------------------------------------------------------------

def list_symbols(path: Path) -> list[dict[str, Any]]:
    return _Source(Path(path)).symbols()


def _match_symbol(syms: list[dict[str, Any]], symbol: str) -> list[dict[str, Any]]:
    """Exact name, else method suffix, else case-insensitive substring; every match of that tier."""
    if not symbol:
        return []
    low = symbol.lower()
    return (
        [s for s in syms if s["name"] == symbol]
        or [s for s in syms if s["name"].endswith("." + symbol)]
        or [s for s in syms if low in s["name"].lower()]
    )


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
        return {"found": False, "file": str(path), "symbol": symbol, "available": [s["name"] for s in syms[:25]]}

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
        out_parts.append(f"# missing: {', '.join(missing)}")

    return {
        "found": bool(kept),
        "file": str(path),
        "imports": imports,
        "symbols": [
            {"name": b["name"], "kind": b["kind"], "start_line": b["start"], "end_line": b["end"]} for b in kept
        ],
        "missing": missing,
        **_savings(source.src, "\n".join(out_parts) + "\n"),
    }
