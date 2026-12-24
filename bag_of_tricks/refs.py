"""Symbol reference finder (`bag refs`).

One call answers "where is this symbol defined, and where is it used": a hit is
classified as a DEFINITION, an IMPORT, or a CALL/USE, definitions render with
their signature line, and uses are grouped per file by the function that
contains them so the next step is `bag slice <file> <caller>`. Outside Python a
definition shows its line range. A prototype counts as the definition only when
nothing else does.

Searching reuses the engines of :mod:`bag_of_tricks.grep_compact` with a
word-boundary regex on the symbol's last dotted component, so `Pkg.Thing.method`
finds `method` everywhere while staying secret-safe. (`compact_grep` itself drops
files whose lines repeat ones already shown; here every caller counts.)
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from .grep_compact import _enclosing, _py_hits, _refuse_secret, _rg_hits, _show_name, _show_text, _symbols
from .languages import CODE_EXTS, EXT_LANG
from .repo_map import IGNORE_DIRS
from .safety import strip_control

MAX_DEFS = 20
MAX_IMPORT_FILES = 5
MAX_CHECKED_FILES = 400  # files parsed to tell a definition from a call
PROSE_EXTS = {".md", ".markdown", ".rst", ".txt"}
IMPORT_RE = re.compile(r"^\s*(?:(?:import|from|require)\b|\}\s*from\s*['\"]|export\s*(?:\*|\{).*\bfrom\b|(?:const|let|var)\b[^=]*=\s*require\s*\()")


def _def_patterns(name: str) -> list[re.Pattern[str]]:
    esc = re.escape(name) + r"(?![\w$])"
    export = r"^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?"
    return [re.compile(p) for p in (
        rf"^\s*(?:async\s+)?def\s+{esc}",
        rf"{export}(?:abstract\s+)?class\s+{esc}",
        rf"{export}(?:async\s+)?function(?:\s*\*\s*|\s+){esc}",
        rf"^\s*{esc}\s*\(\s*\)\s*\{{",
        rf"^\s*(?:(?:public|private|protected|static|async|get|set)\s+)*{esc}\s*\([^()]*\)\s*(?::[^{{}}]*)?\{{\s*$",
        rf"{export}(?:const|let|var)\s+{esc}\s*(?::[^=]*)?=",
        rf"{export}(?:const\s+)?(?:interface|type|enum)\s+{esc}",
        rf"^\s*func\s+(?:\([^)]*\)\s*)?{esc}",
        rf"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn|struct|enum|trait)\s+{esc}",
        rf"^{esc}\s*(?::[^=]*)?=(?![=>])",  # module-level constant
    )]


def _native_patterns(name: str, lang: str) -> list[re.Pattern[str]]:
    """Definitions one line gives away, for the languages where _def_patterns() does not fit."""
    esc = re.escape(name) + r"(?![\w$])"
    if lang == "rust":
        return [re.compile(
            r'^\s*(?:pub(?:\([^)]*\))?\s+)?(?:(?:default|const|async|unsafe|safe|extern(?:\s+"[^"]*")?)\s+)*'
            rf"(?:(?:fn|struct|enum|union|trait|type|const|static(?:\s+mut)?|macro_rules!)\s+{esc}|mod\s+{esc}\s*\{{)"
        )]
    if lang == "asm":
        return [re.compile(rf"^\s*(?:(?:cglobal|function|const|%i?macro|\.macro)\s+{esc}|{esc}\s*:(?![:=]))")]
    return [re.compile(rf"^\s*#\s*define\s+{esc}")]


def _maybe_definition(name: str, lang: str) -> re.Pattern[str]:
    """Lines worth checking against the parsed file: nothing but a type or modifiers before the name."""
    esc = re.escape(name) + r"(?![\w$])"
    if lang in ("c", "cpp"):  # also VG_(name)( and } name;
        return re.compile(rf"^(?!\s*(?:return|else|goto|case)\b)[\w\s:*&<>,~}}]*(?:\b[A-Z]\w*\(\s*)?{esc}")
    return re.compile(rf"^\s*(?:(?:public|private|protected|static|async|get|set|readonly|override|abstract)\s+)*[*#]?{esc}\s*[(<=]")


def _continues_import(path: Path, nums: list[int]) -> set[int]:
    """Those of `nums` that sit inside a multi-line `from x import (` / `import {` list."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
    except OSError:
        return set()
    out: set[int] = set()
    for num in nums:
        for back in range(num - 2, max(-1, num - 102), -1):
            text = lines[back] if back < len(lines) else ""
            if re.match(r"\s*(?:from|import|export)\b[^(){}]*[({][^(){}]*$", text):
                out.add(num)
            if re.search(r"[(){};=]", text):
                break
    return out


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _search(name: str, root: Path) -> dict[str, list[tuple[int, str]]]:
    # \b only next to a word character: `$el` has none before the `$`.
    left = r"\b" if re.match(r"\w", name) else ""
    right = r"\b" if re.search(r"\w$", name) else ""
    pattern = left + re.escape(name) + right
    hits = _rg_hits(pattern, root, ignore_case=False, fixed=False, globs=[f"!{d}" for d in sorted(IGNORE_DIRS)])
    if hits is None:
        hits = _py_hits(re.compile(pattern), root, [])
    by_file: dict[str, list[tuple[int, str]]] = {}
    for path, num, text in hits:
        by_file.setdefault(path, []).append((num, text))
    return by_file


def find_refs(symbol: str, root: Path = Path("."), *, limit: int = 40, per_file: int = 8) -> dict[str, Any]:
    """Find the definition and uses of `symbol` under `root`, grouped by caller."""
    root = Path(root)
    name = re.split(r"\.|::", symbol.strip().removesuffix("()"))[-1]
    if not name or re.search(r"\s", name):
        raise ValueError("symbol must be one name, like foo or Class.method")
    if not root.exists():
        raise FileNotFoundError(f"no such path: {strip_control(str(root))}")
    _refuse_secret(root)
    limit = max(1, int(limit))
    per_file = max(1, int(per_file))

    by_file = _search(name, root)
    rx = re.compile(re.escape(name))
    def_patterns = _def_patterns(name)
    listed_name = re.compile(rf"^\s*(?:[\w$]+\s+as\s+)?{re.escape(name)}(?:\s+as\s+[\w$]+)?\s*(?:,.*)?(?:#.*)?$")
    base = root if root.is_dir() else root.parent

    parsed: dict[str, list[dict[str, Any]]] = {}

    def symbol_at(path: str, num: int) -> dict[str, Any] | None:
        """The symbol called `name` that is defined on that line."""
        if path not in parsed:
            parsed[path] = _symbols(Path(path))
        return next((s for s in parsed[path] if s.get("line") == num
                     and (re.split(r"\.|::", s["name"])[-1] == name or s["name"].endswith(f"({name})"))), None)

    patterns: dict[str, list[re.Pattern[str]]] = {}
    unclear: list[tuple[str, str, int, str]] = []  # path, printable name, line, text: a definition or a call
    definitions: list[dict[str, Any]] = []
    import_files: list[str] = []
    uses: list[tuple[str, str, list[int]]] = []  # path, printable name, line numbers
    # Source files before docs and data, then most-hit first.
    for path in sorted(by_file, key=lambda p: (Path(p).suffix.lower() not in CODE_EXTS, -len(by_file[p]), p)):
        rel = _show_name(os.path.relpath(path, base))
        prose = Path(path).suffix.lower() in PROSE_EXTS
        maybe = [] if prose else [n for n, t in by_file[path] if listed_name.match(t[:300])]
        in_import = _continues_import(Path(path), maybe) if maybe else set()
        lang = EXT_LANG.get(Path(path).suffix.lower(), "")
        if lang not in patterns:
            patterns[lang] = _native_patterns(name, lang) if lang in ("rust", "c", "cpp", "asm") else def_patterns
        maybe_def = _maybe_definition(name, lang) if lang in ("c", "cpp", "js", "ts", "tsx") else None
        nums: list[int] = []
        saw_import = False
        for num, raw in by_file[path]:
            text = raw[:2000]
            if not prose and (num in in_import or IMPORT_RE.match(text)):
                saw_import = True
            elif not prose and any(p.match(text) for p in patterns[lang]):
                definitions.append({"file": rel, "line": num, "text": _show_text(text, rx), "path": path})
            else:
                nums.append(num)
                if maybe_def and maybe_def.match(text):
                    unclear.append((path, rel, num, _show_text(text, rx)))
        if saw_import:
            import_files.append(rel)
        if nums:
            uses.append((path, rel, nums))

    # C has no word that marks a definition, so ask the parser. JS mostly has one: ask only when none was found.
    if definitions:
        unclear = [u for u in unclear if EXT_LANG[Path(u[0]).suffix.lower()] in ("c", "cpp")]
    checked = set(list(dict.fromkeys(u[0] for u in unclear))[:MAX_CHECKED_FILES])
    found = [(u, sym) for u in unclear if u[0] in checked and (sym := symbol_at(u[0], u[2]))]
    use_lines = {path: nums for path, _, nums in uses}
    real = [f for f in found if f[1]["kind"] != "decl"]
    for (path, rel, num, text), _ in real if real or definitions else found:
        definitions.append({"file": rel, "line": num, "text": text, "path": path})
        use_lines[path].remove(num)
    uses = [u for u in uses if u[2]]
    for d in definitions[:MAX_DEFS]:
        path = d.pop("path")
        sym = symbol_at(path, d["line"]) if EXT_LANG.get(Path(path).suffix.lower(), "python") != "python" else None
        if sym and sym["end"] > d["line"]:
            d["end"] = sym["end"]
    total_refs = sum(len(nums) for _, _, nums in uses)
    label = strip_control(symbol.strip())
    result: dict[str, Any] = {
        "symbol": symbol,
        "name": name,
        "definitions": len(definitions),
        "references": total_refs,
        "files": len(by_file),
        "defs": definitions[:MAX_DEFS],
        "refs": [],
        "imports": import_files[:limit],
        "import_files": len(import_files),
        "found": bool(by_file),
    }
    if not by_file:
        return {**result, "text": f"# {label}: no matches\n"}

    lines: list[str] = [
        f"# {label}: {_plural(len(definitions), 'definition')}, "
        f"{_plural(total_refs, 'reference')} in {_plural(len(by_file), 'file')}"
    ]
    lines.append("defs:" if definitions else "defs: (none)")
    lines.extend(f"{d['file']}:{d['line']}{'-' + str(d['end']) if 'end' in d else ''}  {d['text']}" for d in definitions[:MAX_DEFS])
    if len(definitions) > MAX_DEFS:
        lines.append(f"+{len(definitions) - MAX_DEFS} more definitions")

    shown = 0
    lines.append("refs:" if uses else "refs: (none)")
    for path, rel, nums in uses:
        if shown >= limit:
            break
        take = nums[: min(per_file, limit - shown)]
        shown += len(take)
        callers = _enclosing(parsed[path] if path in parsed else _symbols(Path(path)), take)
        groups: dict[str, list[int]] = {}
        for num in take:
            groups.setdefault(callers.get(num, "module"), []).append(num)
        cut = len(nums) - len(take)
        lines.append(rel + (f" (+{cut} more)" if cut else ""))
        lines.extend(f"  [{caller}] " + ", ".join(f"L{n}" for n in found) for caller, found in groups.items())
        result["refs"].append({
            "file": rel, "hidden": cut,
            "groups": [{"caller": caller, "lines": found} for caller, found in groups.items()],
        })
    if total_refs > shown:
        unseen = len(uses) - len(result["refs"])
        lines.append(
            f"+{total_refs - shown} more references"
            + (f", {_plural(unseen, 'file')} not listed" if unseen else "")
            + " (raise -n or --per-file)"
        )

    if import_files:
        extra = len(import_files) - MAX_IMPORT_FILES
        lines.append(
            f"imports: {_plural(len(import_files), 'file')}: {', '.join(import_files[:MAX_IMPORT_FILES])}"
            + (f" (+{extra} more)" if extra > 0 else "")
        )
    return {**result, "text": "\n".join(lines) + "\n"}


def cli_args(p: Any) -> None:
    p.add_argument("symbol", help="Symbol name (last dotted component is what is searched)")
    p.add_argument("path", nargs="?", type=Path, default=Path("."), help="File or directory root (default: .)")
    p.add_argument("-n", "--limit", type=int, default=40, help="Max reference line numbers shown (default: 40)")
    p.add_argument("--per-file", type=int, default=8, help="Max reference line numbers per file (default: 8)")
    p.add_argument("--json", action="store_true")


def cli_run(args: Any) -> int:
    try:
        res = find_refs(args.symbol, args.path, limit=args.limit, per_file=args.per_file)
    except (OSError, ValueError) as exc:
        print(f"bag refs: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({k: v for k, v in res.items() if k != "text"}, indent=2))
    else:
        print(res["text"], end="")
    return 0 if res["found"] else 1
