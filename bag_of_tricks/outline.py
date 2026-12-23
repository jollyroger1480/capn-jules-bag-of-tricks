"""Structure-only file outline (`bag outline`).

Returns the shape of a file without its content: Markdown headings with section
sizes, YAML/TOML keys with line numbers, JSON top-level types (via
:mod:`bag_of_tricks.json_peek`), and code symbols (via
:mod:`bag_of_tricks.slicer`). Unknown files get a line count, first line, and a
`bag grep` hint. Everything is capped with an explicit "+N more"; the cap drops
the most deeply nested entries first.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from .json_peek import infer_schema
from .safety import file_tokens, is_secret_name, mask, read_capped, redact, strip_control
from .slicer import list_symbols, script_language

MARKDOWN_EXTS = {".md", ".markdown", ".mdx", ".mdown"}
YAML_EXTS = {".yml", ".yaml"}
TOML_EXTS = {".toml"}
JSON_EXTS = {".json"}
CODE_EXTS = {".py", ".pyi", ".sh", ".bash", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
MAX_BYTES = 20_000_000
VALUE_CHARS = 60
FENCE_RE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
HEADING_RE = re.compile(r" {0,3}(#{1,6})[ \t]+(\S.*)")
SETEXT_RE = re.compile(r" {0,3}(=+|-{2,})[ \t]*")
NOT_PARAGRAPH = ("#", ">", "|", "- ", "* ", "+ ", "<", "```", "~~~", "    ", "\t", "---", "===")
YAML_QUOTED_KEY_RE = re.compile(r"""("[^"]*"|'[^']*')[ \t]*:(?:[ \t]+(.*))?""")
TOML_SECTION_RE = re.compile(r"""(\[\[?)((?:[^\]"'#]|"[^"]*"|'[^']*')+)(\]\]?)[ \t]*(?:#.*)?""")
TOML_KEY_RE = re.compile(r"""((?:[\w-]+|"[^"]*"|'[^']*')(?:[ \t]*\.[ \t]*(?:[\w-]+|"[^"]*"|'[^']*'))*)[ \t]*=[ \t]*(.*)""")
TOML_STRING_RE = re.compile(r'''"[^"\\]*(?:\\.[^"\\]*)*"|'[^']*'|#.*''')
CAP_WORDS = {"markdown": "headings", "yaml": "keys", "toml": "keys", "json": "keys", "code": "symbols"}


def _clip(text: str, limit: int = 100) -> str:
    text = redact(strip_control(" ".join(text[: limit + 8000].split())))
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _value(key: str, raw: str) -> str:
    """A config value for display; masked when it is a secret or its key says so."""
    bare = raw.strip().strip("'\"")
    for probe in (f'"{key}": "{bare}"', f"{re.sub(r'[^A-Za-z0-9]', '_', key).upper()}={bare}"):
        if redact(probe) != probe:
            return mask(bare)
    return _clip(raw, VALUE_CHARS)


def _kind(path: Path) -> str:
    suffix = path.suffix.lower()
    for kind, exts in (("markdown", MARKDOWN_EXTS), ("yaml", YAML_EXTS), ("toml", TOML_EXTS), ("json", JSON_EXTS)):
        if suffix in exts:
            return kind
    return "code" if suffix in CODE_EXTS or script_language(path) else "text"


def _closing_hashes(title: str) -> str:
    """`Usage ##` -> `Usage`, but `Learn C#` keeps its sign."""
    title = title.rstrip()
    bare = title.rstrip("#")
    return bare.rstrip() if bare != title and bare[-1:].isspace() else title


def _markdown_items(lines: list[str], depth: int) -> tuple[list[dict[str, Any]], int]:
    """(headings down to `depth`, number of deeper ones left out)."""
    headings: list[tuple[int, int, str]] = []
    deeper = 0
    fence = ""
    start = 0
    if lines and lines[0].rstrip() == "---":  # front matter
        start = next((i + 1 for i, ln in enumerate(lines[1:200], 1) if ln.rstrip() in ("---", "...")), 0)
    prev = ""
    for number, raw in enumerate(lines[start:], start + 1):
        mark = FENCE_RE.match(raw)
        if fence:
            if mark and mark[1].startswith(fence) and not mark[2].strip():
                fence = ""
            prev = ""
            continue
        if mark and not (mark[1][0] == "`" and "`" in mark[2]):
            fence, prev = mark[1], ""
            continue
        found: tuple[int, int, str] | None = None
        match = HEADING_RE.match(raw)
        under = SETEXT_RE.fullmatch(raw) if prev.strip() and not prev.startswith(NOT_PARAGRAPH) else None
        if match:
            found = (number, len(match[1]), _closing_hashes(match[2]))
        elif under:
            found = (number - 1, 1 if under[1][0] == "=" else 2, prev.strip())
        if found and found[1] <= depth:
            headings.append(found)
        elif found:
            deeper += 1
        prev = "" if found else raw

    ends = [len(lines)] * len(headings)
    still_open: list[int] = []
    for idx, (number, level, _) in enumerate(headings):
        while still_open and headings[still_open[-1]][1] >= level:
            ends[still_open.pop()] = number - 1
        still_open.append(idx)
    items = [
        {"line": number, "level": level, "depth": level, "name": "#" * level + " " + _clip(title),
         "value": f"{end - number + 1} lines"}
        for (number, level, title), end in zip(headings, ends)
    ]
    return items, deeper


def _yaml_key(text: str) -> tuple[str, str] | None:
    """`key: value` -> (key, value without its comment), else None."""
    if text[0] in "\"'":
        m = YAML_QUOTED_KEY_RE.fullmatch(text)
        if not m:
            return None
        key, value = m[1][1:-1], m[2] or ""
    elif text[0] in "[{#&*!|>%@`":
        return None
    else:
        key, sep, value = text.partition(": ")
        if not sep:
            key, sep = text.removesuffix(":"), text.endswith(":")
        if not sep or " #" in key:
            return None
        key = key.strip()
    value = value.strip()
    if value.startswith("#"):
        value = ""
    elif value[:1] not in ("'", '"'):
        value = value.split(" #", 1)[0].rstrip()
    return key, value


def _yaml_items(lines: list[str]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    parent: dict[str, Any] | None = None  # top-level key whose nested level is being read
    child_indent: int | None = None
    entries = 0  # list items under `parent`

    def add(number: int, level: int, key: str, value: str) -> dict[str, Any]:
        items.append({"line": number, "depth": level, "name": _clip(key), "value": _value(key, value)})
        return items[-1]

    for number, raw in enumerate(lines, 1):
        text = raw.rstrip().split(" #", 1)[0].rstrip() if raw.lstrip().startswith("- ") else raw.strip()
        text = text.strip()
        if not text or text.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        listed = text == "-" or text.startswith("- ")
        if indent == 0 and text in ("---", "..."):
            parent = None
            continue
        if indent == 0 and not (listed and parent):
            parent, child_indent, entries = None, None, 0
            if listed:  # the document itself is a list, like an Ansible playbook
                pair = _yaml_key(text[1:].strip()) if text != "-" else None
                add(number, 0, f"- {pair[0]}" if pair else "-", pair[1] if pair else text[1:].strip())
                continue
            pair = _yaml_key(text)
            if pair:
                item = add(number, 0, *pair)
                if not pair[1] or re.fullmatch(r"[&!]\S*(?: [&!]\S*)?", pair[1]):
                    parent = item
            continue
        if parent is None:
            continue
        if child_indent is None:
            child_indent = indent
        if indent != child_indent:
            continue
        if listed:
            entries += 1
            parent["value"] = f"[{entries} item{'' if entries == 1 else 's'}]"
            continue
        pair = _yaml_key(text)
        if pair and not entries:
            add(number, 1, *pair)
    return items


def _toml_open(value: str) -> str:
    """What a value leaves open at the end of its line: a triple quote, or the number of `[`."""
    for quote in ('"""', "'''"):
        if value.startswith(quote):
            return "" if quote in value[3:] else quote
    bare = TOML_STRING_RE.sub("", value)
    depth = bare.count("[") + bare.count("{") - bare.count("]") - bare.count("}")
    return "[" * max(0, depth)


def _toml_items(lines: list[str]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    in_section = False
    pending = ""  # an unfinished multi-line string or array
    for number, raw in enumerate(lines, 1):
        text = raw.strip()
        if pending[:1] in ('"', "'"):
            if pending in text:
                pending = ""
            continue
        if not text or text.startswith("#"):
            continue
        if pending:
            bare = TOML_STRING_RE.sub("", text)
            change = bare.count("[") + bare.count("{") - bare.count("]") - bare.count("}")
            pending = "[" * max(0, len(pending) + change)
            continue
        head = TOML_SECTION_RE.fullmatch(text)
        if head:
            in_section = True
            items.append({"line": number, "depth": 0, "name": _clip(f"{head[1]}{head[2].strip()}{head[3]}"), "value": ""})
            continue
        match = TOML_KEY_RE.fullmatch(text)
        if match:
            pending = _toml_open(match[2])
            value = match[2] + ("…" if pending else "")
            items.append({"line": number, "depth": int(in_section), "name": _clip(match[1]), "value": _value(match[1], value)})
    return items


def _toml_valid(text: str) -> bool | None:
    try:
        import tomllib
    except ImportError:
        return None
    try:
        tomllib.loads(text)
        return True
    except (ValueError, RecursionError):
        return False


def _json_items(text: str) -> list[dict[str, Any]]:
    try:
        data = json.loads(text)
    except RecursionError:
        raise ValueError("invalid JSON: nested too deeply") from None
    except ValueError as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc
    if isinstance(data, dict):
        return [
            {"line": 0, "depth": 0, "name": _clip(key), "value": _clip(infer_schema(value, max_keys=3, max_depth=2), 200)}
            for key, value in data.items()
        ]
    if isinstance(data, list):
        return [{"line": 0, "depth": 0, "name": f"[{len(data)} items]", "value": _clip(infer_schema(data, max_keys=12, max_depth=2), 400)}]
    return [{"line": 0, "depth": 0, "name": _clip(repr(data), VALUE_CHARS), "value": type(data).__name__}]


def _render_item(kind: str, item: dict[str, Any]) -> str:
    if kind == "markdown":
        return f"L{item['line']}  {item['name']}  ({item['value']})"
    if kind == "code":
        return f"L{item['start']}-{item['end']}  {item['kind']} {item['name']}"
    if kind == "json":
        return f"{item['name']}: {item['value']}"
    indent = "  " * item["depth"]
    value = f": {item['value']}" if item.get("value") else ""
    return f"L{item['line']}  {indent}{item['name']}{value}"


def _count_lines(path: Path) -> int:
    count, last = 0, b"\n"
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            count += chunk.count(b"\n")
            last = chunk[-1:]
    return count + (last != b"\n")


def outline(path: Path, *, depth: int = 3, max_lines: int = 80) -> dict[str, Any]:
    """Return the structure of `path` (headings/keys/symbols) as compact text."""
    path = Path(path)
    label = strip_control(str(path))
    if not path.exists():
        raise FileNotFoundError(f"no such file: {label}")
    if not path.is_file():
        raise ValueError(f"not a regular file: {label}")
    if is_secret_name(path.name) or is_secret_name(path.resolve().name):
        raise ValueError(f"refusing to read secret file: {label}")
    depth = max(1, int(depth))
    max_lines = max(1, int(max_lines))

    size = path.stat().st_size
    kind = _kind(path)
    whole = size <= MAX_BYTES
    text = read_capped(path, max_bytes=MAX_BYTES if kind != "text" else 64_000)
    lines = text.split("\n")  # not splitlines(): line numbers must match an editor's
    if not lines[-1]:
        lines.pop()
    total_lines = _count_lines(path)

    items: list[dict[str, Any]] = []
    notes: list[str] = []
    if not whole and kind != "text":
        notes.append(f"# note: only the first {MAX_BYTES // 1_000_000} MB outlined")
    if "\0" in text[:4096]:
        kind = "binary"
    elif kind == "markdown":
        items, deeper = _markdown_items(lines, depth)
        if deeper:
            notes.append(f"# {deeper} deeper heading{'' if deeper == 1 else 's'} not shown (raise -d)")
    elif kind == "yaml":
        items = _yaml_items(lines)
    elif kind == "toml":
        items = _toml_items(lines)
        if whole and _toml_valid(text) is False:
            notes.append("# note: tomllib could not parse this file; outline from scan")
    elif kind == "json":
        if not whole:
            raise ValueError(f"JSON file too large to outline ({size // 1_000_000} MB): {label}")
        items = _json_items(text)
    elif kind == "code":
        items = [
            {"start": s["start"], "end": s["end"], "kind": s["kind"], "name": s["name"], "depth": s["name"].count(".")}
            for s in (list_symbols(path) if whole else [])
        ]

    out: list[str] = [f"# {label} ({kind}, {total_lines} line{'s' if total_lines != 1 else ''})", *notes]
    order = sorted(range(len(items)), key=lambda i: (items[i]["depth"], i))[:max_lines]
    shown = [items[i] for i in sorted(order)]
    if kind == "text":
        first = next((line for line in lines if line.strip()), "")
        out.append(f"# first: {_clip(first)}" if first else "# (empty file)")
    elif kind != "binary" and not items:
        out.append("# (no structure detected)")
    if not items and total_lines and kind != "binary":
        out.append("# hint: search it with `bag grep <pattern> <file>`")
    out.extend(_render_item(kind, item) for item in shown)
    if len(items) > len(shown):
        out.append(f"+{len(items) - len(shown)} more {CAP_WORDS.get(kind, 'items')} (raise -n)")

    return {
        "file": str(path),
        "kind": kind,
        "lines": total_lines,
        "items": shown,
        "count": len(items),
        "shown": len(shown),
        "truncated": len(items) > len(shown),
        "text": "\n".join(out) + "\n",
    }


def cli_args(p: Any) -> None:
    p.add_argument("file", type=Path, help="File to outline (.md/.yaml/.toml/.json/.py/.sh/.js/.ts/other)")
    p.add_argument("-d", "--depth", type=int, default=3, help="Max Markdown heading depth (default: 3)")
    p.add_argument("-n", "--max-lines", type=int, default=80, help="Max outline lines (default: 80)")
    p.add_argument("--json", action="store_true")


def cli_run(args: Any) -> int:
    try:
        res = outline(args.file, depth=args.depth, max_lines=args.max_lines)
    except (OSError, ValueError) as exc:
        print(f"bag outline: {exc}", file=sys.stderr)
        return 2
    args.plain_tokens = file_tokens(args.file)
    if args.json:
        print(json.dumps({k: v for k, v in res.items() if k != "text"}, indent=2))
    else:
        print(res["text"], end="")
    return 0
