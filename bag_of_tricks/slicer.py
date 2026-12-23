"""AST & regex symbol slicer (`bag slice`) — read one function/class instead of the whole file.

Saves 80-95% context tokens when inspecting a specific symbol in a large script:
  - Python: exact AST node boundaries + decorators + line numbers + top-level imports
  - Supports dotted lookups (`ClassName.method_name`) and `--list` symbol inventory
  - Shell / JS / TS: clean regex block fallback
"""
from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

SH_FUNC_RE = re.compile(r"^\s*(?:function\s+)?([A-Za-z_][A-Za-z0-9_-]*)\s*\(\s*\)\s*\{")
JS_FUNC_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?(?:"
    r"function\s+([A-Za-z_$][\w$]*)|"
    r"class\s+([A-Za-z_$][\w$]*)|"
    r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?(?:function\s*\*?(?:\s+[A-Za-z_$][\w$]*)?\s*\(|\(|[A-Za-z_$][\w$]*\s*=>)"
    r")"
)


def _list_python_symbols(src: str) -> list[dict[str, Any]]:
    tree = ast.parse(src)
    out: list[dict[str, Any]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start = min([node.lineno] + [d.lineno for d in node.decorator_list])
            out.append({"name": node.name, "kind": "def", "start": start, "end": node.end_lineno or node.lineno})
        elif isinstance(node, ast.ClassDef):
            start = min([node.lineno] + [d.lineno for d in node.decorator_list])
            out.append({"name": node.name, "kind": "class", "start": start, "end": node.end_lineno or node.lineno})
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    s_st = min([sub.lineno] + [d.lineno for d in sub.decorator_list])
                    out.append({
                        "name": f"{node.name}.{sub.name}",
                        "kind": "method",
                        "start": s_st,
                        "end": sub.end_lineno or sub.lineno,
                    })
    return out


def _python_imports(src: str, lines: list[str]) -> list[str]:
    tree = ast.parse(src)
    imp: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            st = node.lineno - 1
            en = (node.end_lineno or node.lineno)
            imp.extend(lines[st:en])
    return imp


def _find_brace_block(lines: list[str], start_idx: int, suffix: str = "") -> int:
    depth = 0
    opened = False
    is_shell = suffix in {".sh", ".bash"}
    quote_chars = ("'", '"') if is_shell else ("'", '"', "`")
    in_quote: str | None = None
    in_block_comment = False
    saw_arrow = False
    for idx in range(start_idx, len(lines)):
        ln = lines[idx]
        if not is_shell and in_quote != "`":
            in_quote = None
        i = 0
        n = len(ln)
        while i < n:
            ch = ln[i]
            if in_block_comment:
                if ch == "*" and i + 1 < n and ln[i + 1] == "/":
                    in_block_comment = False
                    i += 2
                else:
                    i += 1
                continue
            if in_quote is not None:
                if ch == "\\" and not (is_shell and in_quote == "'"):
                    i += 2
                    continue
                if ch == in_quote:
                    in_quote = None
                i += 1
                continue
            if not is_shell and ch == "/" and i + 1 < n:
                nxt = ln[i + 1]
                if nxt == "/":
                    break
                if nxt == "*":
                    in_block_comment = True
                    i += 2
                    continue
            if ch == "#" and (is_shell or (suffix == "" and (i == 0 or ln[i - 1].isspace()))):
                break
            if ch in quote_chars:
                in_quote = ch
            elif ch == "{":
                depth += 1
                opened = True
            elif ch == "}":
                depth -= 1
                if opened and depth <= 0:
                    return idx + 1
            elif idx == start_idx and not opened and ch == "=" and i + 1 < n and ln[i + 1] == ">":
                saw_arrow = True
                i += 2
                continue
            i += 1
        if idx == start_idx and not opened and saw_arrow:
            return start_idx + 1
    return min(len(lines), start_idx + 40)


def _list_regex_symbols(lines: list[str], suffix: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    rx = SH_FUNC_RE if suffix in {".sh", ".bash"} else JS_FUNC_RE
    for idx, ln in enumerate(lines):
        m = rx.match(ln)
        if m:
            name = next((g for g in m.groups() if g), None)
            if name:
                end = _find_brace_block(lines, idx, suffix=suffix)
                out.append({"name": name, "kind": "func", "start": idx + 1, "end": end})
    return out


def list_symbols(path: Path) -> list[dict[str, Any]]:
    src = path.read_text(encoding="utf-8", errors="ignore")
    lines = src.splitlines()
    if path.suffix.lower() == ".py":
        try:
            return _list_python_symbols(src)
        except SyntaxError:
            return []
    return _list_regex_symbols(lines, path.suffix.lower())


def slice_symbol(path: Path, symbol: str, *, include_imports: bool = True, numbered: bool = True) -> dict[str, Any]:
    src = path.read_text(encoding="utf-8", errors="ignore")
    lines = src.splitlines()
    syms = list_symbols(path)

    # Exact match first, then method suffix match, then case-insensitive substring
    target = next((s for s in syms if s["name"] == symbol), None)
    if target is None:
        target = next((s for s in syms if s["name"].endswith("." + symbol)), None)
    if target is None:
        low = symbol.lower()
        target = next((s for s in syms if low in s["name"].lower()), None)
    if target is None:
        return {"found": False, "file": str(path), "symbol": symbol, "available": [s["name"] for s in syms[:25]]}

    st, en = target["start"], target["end"]
    body_lines = lines[st - 1 : en]
    imports: list[str] = []
    if include_imports and path.suffix.lower() == ".py":
        try:
            imports = _python_imports(src, lines)
        except SyntaxError:
            imports = []

    out_parts: list[str] = [f"# {path}:{st}-{en} ({target['kind']} {target['name']})"]
    if imports:
        out_parts.append("# --- imports ---")
        out_parts.extend(imports)
        out_parts.append("# --- symbol ---")
    if numbered:
        for offset, ln in enumerate(body_lines, st):
            out_parts.append(f"{offset:4d} | {ln}")
    else:
        out_parts.extend(body_lines)

    snippet = "\n".join(out_parts) + "\n"
    full_tokens = max(1, (len(src) + 3) // 4)
    slice_tokens = max(1, (len(snippet) + 3) // 4)
    return {
        "found": True,
        "file": str(path),
        "symbol": target["name"],
        "kind": target["kind"],
        "start_line": st,
        "end_line": en,
        "full_tokens": full_tokens,
        "slice_tokens": slice_tokens,
        "saved_pct": round(max(0.0, (1.0 - slice_tokens / full_tokens) * 100.0), 1),
        "text": snippet,
    }
