"""Symbols from the standard library alone: the fallback for syms_tree.py, and the only source for assembly.

Comments and strings are blanked first and brackets are paired once, so a definition is
recognised by what surrounds it. It is built to miss a symbol rather than invent one.

It also fills in where tree-sitter loses its place: C macros and #if branches that open
a brace twice parse into error nodes there, while pairing brackets still works.
"""
from __future__ import annotations

import re
from bisect import bisect_right
from typing import Any, Iterator

from .syms_tree import NOT_NAMES

HEREDOC_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_]\w*)\1")
# The body bracket may sit on this line or (nothing but a comment left here) on the next one.
SH_FUNC_RE = re.compile(
    r"^\s*(?:function\s+([A-Za-z_][\w.:-]*)\s*(?:\(\s*\)\s*)?|([A-Za-z_][\w.:-]*)\s*\(\s*\)\s*)(?:([{(])|#|$)"
)
JS_FUNC_RE = re.compile(
    r"^[ \t]*(?:export\s+(?:default\s+)?)?(?:(?:declare|abstract|async)\s+){0,3}(?:"
    r"function(?:\s*\*\s*|\s+)([A-Za-z_$][\w$]*)|"
    r"class\s+([A-Za-z_$][\w$]*)|"
    r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]{0,200}(?:=>[^=]{0,200}){0,4})?=\s*"
    r"(?:async\s+)?(?:function\s*\*?(?:\s+[A-Za-z_$][\w$]*)?\s*\(|\(|<[^=()]{1,80}>\s*\(|[A-Za-z_$][\w$]*\s*=>)|"
    r"(?:const\s+)?(interface|type|enum|namespace)\s+([A-Za-z_$][\w$.]*)\s*(?=[<{=]|extends\b)"
    r")", re.M
)
JS_MEMBER_RE = re.compile(
    r"(?:(?:public|private|protected|static|async|get|set|readonly|override|abstract|accessor|declare)\s+(?=[\w$#\[*]))*"
    r"\*?\s*(#?[A-Za-z_$][\w$]*)\s*(?:(?=[(<])|=\s*(?:async\s+)?(?=(function\b|\(|<|[A-Za-z_$][\w$]*\s*=>)))"
)
JS_WORDS = {"if", "for", "while", "switch", "catch", "return", "function", "new", "typeof", "await", "super"}
JS_REGEX_AFTER = re.compile(r"(?:^|[(,=:\[!&|?{;+*%~^-]|=>|\b(?:return|typeof|case|in|of))\s*$")
JS_CONTINUES = re.compile(r"\s*(?:[.?:&|+\-*=,{>]|extends\b)")
STRINGS = {
    "'": re.compile(r"'[^'\\\n]*(?:\\.[^'\\\n]*)*'", re.S),
    '"': re.compile(r'"[^"\\\n]*(?:\\.[^"\\\n]*)*"', re.S),
    "/": re.compile(r"/(?![*/])(?:[^\\/\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/"),
}
RUST_STRING_RE = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"', re.S)
RUST_RAW_RE = re.compile(r'r(#*)"\Z')  # the one that ends where the search does
RUST_CHAR_RE = re.compile(r"'(?:[^'\\\n]|\\(?:x[0-9a-fA-F]{2}|u\{[0-9a-fA-F_]+\}|.))'")
RUST_LIFETIME_RE = re.compile(r"'\w+")
CPP_RAW_RE = re.compile(r'R"([^()\\\s]{0,16})\(')
RUST_ITEM_RE = re.compile(
    r"(?:\bpub\b(?:\s*\([^)]{0,200}\))?\s*)?\b(?:(?:default|const|async|unsafe|safe|auto|extern(?:\s*\"\s*\")?|impl\s*\([^)]{0,200}\)(?=\s*(?:unsafe\b|const\b|auto\b|trait\b)))\s+){0,8}"
    r"(?:(?P<kind>fn|struct|enum|union|trait|mod|type|const|static)\s+(?:mut\s+)?(?P<name>(?:r#)?[^\W\d]\w*)"
    r"|(?P<macro>macro_rules)\s*!\s*(?P<mname>[^\W\d]\w*)|(?P<impl>impl)\b|(?P<foreign>extern\s*\"\s*\"\s*(?=\{)))"
)
C_WORD = r"(?:[A-Za-z_]\w*\s*(?:<[^()<>]*>\s*)?::\s*)*(?:operator\s*(?:[^\s\w(]+|\(\s*\)|\w+)|(?:~\s*)?[A-Za-z_]\w*)"
C_ARGS = r"<[^()<>]*(?:<[^()<>]*(?:<[^()<>]*>[^()<>]*)*>[^()<>]*)*>"
C_NAME_RE = re.compile(rf"({C_WORD})\s*(?:(?<!operator){C_ARGS}\s*)?$")
C_BASE_TYPES = {"void", "bool", "char", "int", "long", "short", "float", "double", "unsigned", "signed", "auto"}  # function<void()>
C_TAIL_RE = re.compile(r"[\w\s:&*<>,.+()\[\]{{}}-]*")
C_TYPE_RE = re.compile(r"\b(struct|class|union|enum)\b(?:\s+(?:class|struct)\b)?")
C_DEFINE_RE = re.compile(r"\s*#\s*define\s+([A-Za-z_]\w*)(\(|\s+\S|)")
DIRECTIVE_RE = re.compile(r"^[ \t]*#[ \t]*(\w*)(?:.*\\\n)*.*", re.M)
ASM_COMMENT_RE = re.compile(r"/\*.*?(?:\*/|\Z)", re.S)
ASM_NAME = r"([A-Za-z_\\%$?@][\w\\()$?@%.{}]*)"
ASM_DEF_RE = re.compile(
    rf"^[ \t]*(?:(cglobal|function|endfunc|const|endconst)\b[ \t]*{ASM_NAME}?|%(i?macro|endmacro)\b[ \t]*{ASM_NAME}?"
    rf"|\.(macro|endm)\b[ \t]*{ASM_NAME}?|((?:[A-Za-z_$?@\\]|%(?!%))[\w\\()$?@%.{{}}]*):(?![:=]))", re.M
)
MAX_HEAD = 5000  # characters read back from a `{` or `;` to find out what it belongs to
FALLBACK_LINES = 40  # shown when no closing bracket is found


def scan_symbols(src: str, lang: str) -> list[dict[str, Any]]:
    lines = src.split("\n")
    if lang == "shell":
        return _scan_shell(lines)
    if lang == "asm":
        return _scan_asm(src)
    scan = _Scan(src, lang)
    return {"rust": _scan_rust, "c": _scan_c, "cpp": _scan_c}.get(lang, _scan_js)(scan)


# --- comments, strings, brackets -------------------------------------------------

def _blank(text: str) -> str:
    return re.sub(r"[^\n]", " ", text)


class _Scan:
    """The text with comments and string contents blanked (same offsets), and its bracket pairs."""

    def __init__(self, src: str, lang: str) -> None:
        self.src = src
        self.lang = lang
        self.breaks = [m.start() for m in re.finditer("\n", src)]
        self.defines: list[dict[str, Any]] = []
        self.branches: list[tuple[int, str]] = []
        self.mask = self._mask()
        if lang in ("c", "cpp"):
            self.mask = DIRECTIVE_RE.sub(self._directive, self.mask)
        self.pairs = self._pair()
        self.ends: dict[tuple[int, ...], Any] = {}  # answers of _rust_end and _js_end, by the bracket they were at
        self.closers: dict[int, list[int]] = {}  # indentation -> offsets of lines that start with `}`
        for m in re.finditer(r"^([ \t]*)\}", self.mask, re.M):
            self.closers.setdefault(len(m[1]), []).append(m.end() - 1)

    def line(self, pos: int) -> int:
        return bisect_right(self.breaks, pos - 1) + 1

    def _mask(self) -> str:
        """One pass over everything that can hide a bracket."""
        src, lang = self.src, self.lang
        js, rust = lang in ("js", "ts", "tsx"), lang == "rust"
        opens = re.compile(r"//|/\*|['\"]" + ("|[/`]" if js else ""))
        out: list[str] = []
        done = pos = 0
        dead_until = dict.fromkeys("'\"/", -1)  # no closing partner before this offset
        while m := opens.search(src, pos):
            at, token = m.start(), m[0]
            keep = 0  # characters kept at each end, so `"` still marks a value
            end = None
            if token == "//":
                end = src.find("\n", at)
                while lang in ("c", "cpp") and end > 0 and src[end - 1] == "\\":
                    end = src.find("\n", end + 1)
                end = len(src) if end < 0 else end
            elif token == "/*":
                end = _comment_end(src, at, nested=rust)
            elif token == "`":
                end, keep = _template_end(src, at), 1
            elif rust and token == "'":
                found = RUST_CHAR_RE.match(src, at) or RUST_LIFETIME_RE.match(src, at)
                end = found.end() if found else None
            elif rust:
                raw = RUST_RAW_RE.search(src, max(0, at - 20), at + 1)
                if raw:
                    stop = src.find('"' + raw[1], at + 1)
                    end = len(src) if stop < 0 else stop + 1 + len(raw[1])
                else:
                    found = RUST_STRING_RE.match(src, at)
                    end = found.end() if found else len(src)
                keep = 1
            elif lang == "cpp" and token == '"' and src[at - 1:at] == "R" and (raw := CPP_RAW_RE.match(src, at - 1)):
                stop = src.find(f"){raw[1]}\"", at)
                end, keep = (len(src) if stop < 0 else stop + 2 + len(raw[1])), 1
            elif token == "'" and not js and src[at - 1:at].isalnum() and src[at + 1:at + 2].isalnum() and src[at - 1] not in "LuU8":
                pass  # 1'000'000
            elif at >= dead_until[token] and (token != "/" or JS_REGEX_AFTER.search(src[max(0, at - 40):at].rsplit("\n", 1)[-1])):
                found = STRINGS[token].match(src, at)
                if found:
                    end, keep = found.end(), 1
                else:  # an apostrophe in JSX text or an #error line, not a string
                    stop = src.find("\n", at)
                    dead_until[token] = len(src) if stop < 0 else stop
            if end is None:
                pos = at + 1
                continue
            out += [src[done:at + keep], _blank(src[at + keep:end - keep]), src[end - keep:end] if keep else ""]
            done = pos = end
        out.append(src[done:])
        return "".join(out)

    def _directive(self, m: re.Match[str]) -> str:
        """Blank a preprocessor line, but keep its #define and its place among the #if branches."""
        define = C_DEFINE_RE.match(m[0])
        if define and define[2]:
            first = self.line(m.start())
            self.defines.append({"name": define[1], "kind": "macro", "start": first, "end": first + m[0].count("\n"), "line": first})
        elif m[1] in ("if", "ifdef", "ifndef", "else", "elif", "elifdef", "elifndef", "endif"):
            self.branches.append((m.start(), "if" if m[1].startswith("if") else "endif" if m[1] == "endif" else "else"))
        return _blank(m[0])

    def _pair(self) -> dict[int, int]:
        """Offset of each bracket's partner. Every #if branch starts from the brackets open at its #if."""
        pairs: dict[int, int] = {}
        stack: list[int] = []
        saved: list[tuple[list[int], list[int] | None]] = []  # (open at #if, open after the first branch)
        branches = iter([*self.branches, (len(self.mask) + 1, "")])
        next_at, branch = next(branches)
        for m in re.finditer(r"[(){}\[\]]", self.mask):
            at, ch = m.start(), m[0]
            while next_at < at:
                if branch == "if":
                    saved.append((stack[-200:], None))
                elif saved:
                    before, first = saved.pop()
                    first = stack if first is None else first
                    if branch == "else":
                        saved.append((before, first))
                        stack = list(before)
                    else:
                        stack = first
                next_at, branch = next(branches)
            if ch in "({[":
                stack.append(at)
                continue
            opener = {")": "(", "]": "[", "}": "{"}[ch]
            if ch == "}":  # a brace outranks a stray parenthesis
                while stack and self.mask[stack[-1]] != "{":
                    stack.pop()
            if stack and self.mask[stack[-1]] == opener:
                pairs[stack.pop()] = at
        return pairs

    def close(self, brace: int) -> int | None:
        """Partner of a `{`, else the next `}` that is indented like the line of that `{`."""
        if brace in self.pairs:
            return self.pairs[brace]
        start = self.mask.rfind("\n", 0, brace) + 1
        indent = re.compile(r"[ \t]*").match(self.mask, start).end() - start
        same = self.closers.get(indent, [])
        after = bisect_right(same, brace)
        return same[after] if after < len(same) else None

    def symbol(self, name: str, kind: str, start: int, end: int | None, name_at: int) -> dict[str, Any]:
        first = self.line(start)
        last = min(len(self.breaks) + 1, first + FALLBACK_LINES) if end is None else self.line(end)
        return {"name": name, "kind": kind, "start": first, "end": last, "line": self.line(name_at)}


def _comment_end(src: str, at: int, *, nested: bool) -> int:
    if not nested:
        end = src.find("*/", at + 2)
        return len(src) if end < 0 else end + 2
    depth = 0
    for m in re.compile(r"/\*|\*/").finditer(src, at):
        depth += 1 if m[0] == "/*" else -1
        if depth == 0:
            return m.end()
    return len(src)


def _template_end(src: str, at: int) -> int:
    """Offset past the backtick that closes the template at `at`, over any `${ }` in it."""
    stack = ["`"]
    for m in re.compile(r"\\.|`|\$\{|[{}]", re.S).finditer(src, at + 1):
        token = m[0]
        if token == "`":
            if stack[-1] == "`":
                stack.pop()
                if not stack:
                    return m.end()
            else:
                stack.append("`")
        elif token == "${" and stack[-1] == "`" or token in ("${", "{") and stack[-1] != "`":
            stack.append("{")
        elif token == "}" and stack[-1] == "{":
            stack.pop()
    return len(src)


# --- rust ------------------------------------------------------------------------

def _scan_rust(scan: _Scan) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    mask, pairs = scan.mask, scan.pairs
    token = re.compile(r"[({\[;]|" + RUST_ITEM_RE.pattern)
    todo = [(0, len(mask), "")]
    while todo:
        pos, stop, owner = todo.pop()
        attr = None  # start of the attributes above the next item
        while m := token.search(mask, pos, stop):
            at = m.start()
            if m[0] == ";":
                pos, attr = at + 1, None
                continue
            if m[0] in "({[":
                if attr is None and mask[at - 1:at] == "#":
                    attr = at - 1
                elif mask[at - 1:at] != "#":
                    attr = None
                pos = pairs.get(at, at) + 1
                continue
            start, attr = attr if attr is not None else at, None
            end, body = _rust_end(scan, m.end(), stop, braces=m["kind"] not in ("const", "static", "type"))
            pos = max(m.end(), (stop if end is None else end + 1))
            if m["foreign"]:
                if body is not None:
                    todo.append((body + 1, end or stop, owner))
                continue
            if m["impl"]:
                target = _rust_impl_target(mask[m.end():body]) if body is not None else ""
                if target:
                    named = mask.rfind(target, m.end(), body)
                    out.append(scan.symbol(owner + target, "impl", start, end, named if named > 0 else at))
                    todo.append((body + 1, end or stop, f"{owner}{target}."))
                continue
            kind, name = ("macro", m["mname"]) if m["macro"] else (m["kind"], m["name"])
            if (kind == "mod" and body is None) or (end is None and body is None):
                pos = m.end()
                continue
            if kind == "fn" and body is None:
                kind = "decl"
            out.append(scan.symbol(owner + name, kind, start, end, m.start("mname" if m["macro"] else "name")))
            if kind in ("trait", "mod") and body is not None:
                todo.append((body + 1, end or stop, f"{owner}{name}."))
    return out


def _rust_end(scan: _Scan, pos: int, stop: int, *, braces: bool) -> tuple[int | None, int | None]:
    """(last offset of the item, offset of its `{` body or None)."""
    rx = re.compile(r"[({\[;]")
    seen: list[tuple[int, ...]] = []  # in unbalanced code every item reads on to the same place: walk there once
    found: tuple[int, str] | None = None
    while m := rx.search(scan.mask, pos):
        at = m.start()
        if (at, braces) in scan.ends:
            found = scan.ends[at, braces]
            break
        seen.append((at, braces))
        if m[0] == ";" or (m[0] == "{" and braces):
            found = at, m[0]
            break
        pos = scan.pairs.get(at, at) + 1
    scan.ends.update(dict.fromkeys(seen, found))
    if found is None or found[0] >= stop:
        return None, None
    return (found[0], None) if found[1] == ";" else (scan.close(found[0]), found[0])


def _rust_impl_target(head: str) -> str:
    """`<T> Trait for path::Type<T> where ..` -> `Type`."""
    flat, depth = [], 0
    for i, ch in enumerate(head):
        if ch == ">" and head[i - 1:i] != "-":
            depth -= 1
        elif ch == "<":
            depth += 1
        elif depth == 0:
            flat.append(ch)
    text = re.split(r"\bfor\b", re.split(r"\bwhere\b", "".join(flat))[0])[-1]
    text = re.sub(r"^(?:\s|&|\*\s*(?:const|mut)\b|mut\b|dyn\b)*", "", text)
    path = re.fullmatch(r"(?:\w*\s*::\s*)*(\w+)\s*", text)
    return path[1] if path else re.sub(r"\s+", "", text)


# --- C and C++ -------------------------------------------------------------------

def _scan_c(scan: _Scan) -> list[dict[str, Any]]:
    """Walk the statements at file, namespace and class level; function bodies are skipped."""
    out: list[dict[str, Any]] = []
    mask = scan.mask
    token = re.compile(r"[({\[;}]|\b(?:public|private|protected)\s*:(?!:)")
    todo = [(0, len(mask), "")]
    while todo:
        pos, stop, owner = todo.pop()
        head = pos  # start of the statement being read
        while m := token.search(mask, pos, stop):
            at, ch = m.start(), m[0]
            pos = m.end()
            if ch in "([":
                pos = max(pos, scan.pairs.get(at, at) + 1)
            elif ch == ";":
                out.extend(_c_statement(scan, head, at, owner))
                head = pos
            elif ch != "{":  # `}` or an access label
                head = pos
            else:
                head = max(head, at - MAX_HEAD)
                text = _no_template(mask[head:at])
                close = scan.close(at)
                after = pos if close is None else close + 1
                if re.search(r"\bnamespace\b[\w\s:]*$|\bextern\s*\"\s*\"\s*$", text):
                    todo.append((pos, stop if close is None else close, owner))
                    head = pos = stop if close is None else after  # without its `}` it holds all the rest
                    continue
                found = _c_type(text, head) if "(" not in _no_attributes(text) else None
                if found:
                    kind, name, name_at, start = found
                    semi = -1 if close is None else mask.find(";", after, stop)
                    tail = mask[after:semi] if semi >= 0 else ""
                    typedef = re.search(r"\btypedef\b", text)
                    alias = re.match(r"[\s\w*]*?([A-Za-z_]\w*)\s*(?:,[\s\w*,]*)?$", _no_attributes(tail)) if typedef else None
                    end = semi if semi >= 0 and re.fullmatch(r"[\s\w*,()]*", tail) and "\n\n" not in tail else close
                    if alias:
                        out.append(scan.symbol(owner + alias[1], "type", head + len(text) - len(text.lstrip()), end, after + alias.start(1)))
                    if name and not (alias and alias[1] == name):
                        out.append(scan.symbol(owner + name, kind, start, close, name_at))
                    if kind != "enum":
                        inner = name or (alias[1] if alias else "")
                        todo.append((pos, stop if close is None else close, f"{owner}{inner}." if inner else owner))
                        after = stop if close is None else after
                    head = pos = after if end is None or end == close else end + 1
                    continue
                if re.search(r"=\s*$|\breturn\s*$", text) or "=" in re.sub(r"\([^()]*\)|operator\s*\S+|[<>=!]=", "", text):
                    pos = after  # an initialiser: the statement goes on to its `;`
                    head = pos if close is None else head
                    continue
                function = _c_function(text, owner)
                if function and re.match(r"\s*[,{]", mask[after:after + 200]) and re.search(r"\)\s*:[^:]", text):
                    pos = after  # Name(): member{1}, other{2} {
                    continue
                if function:
                    name, name_at, start = function
                    out.append(scan.symbol(owner + name, "method" if owner else "func", head + start, close, head + name_at))
                head = pos = after
    bodies = sorted((s["start"], s["end"]) for s in out if s["kind"] in ("func", "method"))
    starts = [start for start, _ in bodies]
    # The parser does not look into functions either: a macro there serves that function.
    return out + [d for d in scan.defines if not (at := bisect_right(starts, d["line"])) or bodies[at - 1][1] < d["line"]]


def _no_attributes(text: str) -> str:
    """The text without `__attribute__((x))`, `alignas(8)`, `[[x]]` (same offsets)."""
    text = re.sub(r"\b(?:__attribute__|__declspec|alignas)\s*\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)", lambda m: " " * len(m[0]), text)
    return re.sub(r"\[\[[^\]]*\]\]", lambda m: " " * len(m[0]), text)


def _no_template(text: str) -> str:
    """The text with the parameters of its leading `template <...>` blanked (same offsets)."""
    m = re.match(r">?\s*template\s*<", text)
    depth = 1 if m else 0
    pos = at = m.end() if m else 0
    while depth and (m := re.compile(r"->|[<>;{]").search(text, pos)):
        pos = m.end()
        depth += {"<": 1, ">": -1}.get(m[0], 0)
        if m[0] in ";{":
            return text
        if not depth:
            return text[:at] + _blank(text[at:pos - 1]) + _no_template(text[pos - 1:])
    return text


def _c_type(text: str, base: int) -> tuple[str, str, int, int] | None:
    """(kind, name or "", name offset, start offset) of `struct MACRO Name final : Base` before its `{`."""
    raw, text = text, _no_attributes(text)
    plain = re.sub(r"<[^<>]*>", lambda m: " " * len(m[0]), re.sub(r"<[^<>]*>", lambda m: " " * len(m[0]), text))
    m = None
    for m in C_TYPE_RE.finditer(plain):
        break
    if not m or "=" in plain:
        return None
    head = re.split(r"(?<!:):(?!:)", plain[m.end():])[0]
    if not re.fullmatch(r"[\w\s:]*", head):
        return None
    names = [w for w in re.finditer(r"(?:[A-Za-z_]\w*::)*[A-Za-z_]\w*", head) if w[0] != "final"]
    start = base + (m.start() if re.search(r"\btypedef\b", text) else len(raw) - len(raw.lstrip()))
    if not names:
        return m[1], "", base + m.start(), start
    return m[1], names[-1][0].replace("::", "."), base + m.end() + names[-1].start(), start


def _groups(text: str) -> Iterator[tuple[int, int]]:
    """(open, close) of each top-level parenthesis pair."""
    depth, start = 0, 0
    for m in re.finditer(r"[()]", text):
        if m[0] == "(":
            if depth == 0:
                start = m.start()
            depth += 1
        elif depth:
            depth -= 1
            if depth == 0:
                yield start, m.start()


def _c_function(text: str, owner: str) -> tuple[str, int, int] | None:
    """(name, name offset, start offset) when the text before a `{` or `;` declares a function."""
    start = len(text) - len(text.lstrip())
    text = _no_attributes(text)
    groups = list(_groups(text))
    for i, (left, right) in enumerate(groups):
        m = C_NAME_RE.search(text, start, left)
        if not m:
            return None
        name, name_at = re.sub(r"<[^<>]*>(?=::)|\s+", "", m[1]), m.start(1)
        following = groups[i + 1] if i + 1 < len(groups) else None
        if name.endswith("operator") and following:  # operator()(int)
            name, right = name + "()", following[1]
            following = groups[i + 2] if i + 2 < len(groups) else None
        tail = text[right + 1:]
        if following and re.match(r"[\s*&]*(?!const\b|noexcept\b|override\b|final\b|throw\b|requires\b|volatile\b|try\b)[A-Za-z_]", tail):
            # MACRO(x) type name(args): a macro on its own line is not part of the function; `static MACRO(x)` is
            head = re.sub(r"^\s*template\s*<\s*>\s*", "", text[start:name_at])
            attribute = re.fullmatch(r"[^\n()]*\w[^\n()]*", head) and (
                re.fullmatch(r"\s*(?!void\b)\w*\s*", text[left + 1:right]) or re.search(r"\w[\s*&]+\w", text[right + 1:following[0]]))
            breaks = tail[:len(tail) - len(tail.lstrip())].count("\n")  # two or more: a blanked `#else` is between two headers
            if breaks and (breaks > 1 or not attribute) and name != "decltype":
                start = right + 1 + len(tail) - len(tail.lstrip())
            continue
        if following and re.fullmatch(r"\s*", text[right + 1:following[0]]) and not name.startswith("operator"):
            inner = text[left + 1:right].strip()
            if not re.fullmatch(r"\w+", inner):
                return None
            name, right = f"{name}({inner})", following[1]  # VG_(name)(int x)
            tail = text[right + 1:]
        before = text[start:name_at]
        bare = name.split("::")[-1].split("(")[0]
        if bare in NOT_NAMES or bare in C_BASE_TYPES or not C_TAIL_RE.fullmatch(tail) or not re.fullmatch(r"[\w\s:&*<>,\"()\[\].-]*", before):
            return None
        if not before.strip() and "::" not in name and not owner and not name.startswith("operator"):
            if not (name.isupper() and re.fullmatch(r"[\w\s,]+", text[left + 1:right]) and not tail.strip()):
                return None
            name = f"{name}({', '.join(a.strip() for a in text[left + 1:right].split(','))})"  # TEST(Suite, Case) {
        if re.search(r"\b(?:return|else|goto|case|new|delete|throw)\b", before):
            return None
        return name.replace("::", "."), name_at, start
    return None


def _c_statement(scan: _Scan, head: int, end: int, owner: str) -> list[dict[str, Any]]:
    """Typedefs, aliases, prototypes and initialised globals that end at the `;` at `end`."""
    text = _no_template(scan.mask[head:min(end, head + MAX_HEAD)])
    start = len(text) - len(text.lstrip())
    m = re.search(r"\btypedef\b[^;]*?(?:\(\s*\*\s*(\w+)\s*\)\s*(?:\(|$)|\b([A-Za-z_]\w*)\s*(?:\[[^\]]*\]\s*)*$)", text, re.S)
    if re.match(r"\s*typedef\b", text):
        if not m or "{" in text:
            return []
        group = 1 if m[1] else 2
        return [scan.symbol(owner + m[group], "type", head + start, end, head + m.start(group))]
    m = re.search(r"\b(?:using|concept)\s+([A-Za-z_]\w*)\s*=", text)
    if m:
        kind = "concept" if m[0].startswith("concept") else "type"
        return [scan.symbol(owner + m[1], kind, head + start, end, head + m.start(1))]
    plain = re.sub(r"operator\s*[^\s\w(]+", lambda o: "o" * len(o[0]), text)
    for left, right in _groups(plain):  # f(int x = 1)
        plain = plain[:left + 1] + " " * (right - left - 1) + plain[right:]
    value = re.search(r"(?<![=!<>])=(?!=)", plain)
    if value:
        left = text[:value.start()]
        m = re.fullmatch(r"\s*[A-Za-z_][\w\s:&*<>,]*[\s&*>]([A-Za-z_]\w*)\s*(?:\[[^\]]*\]\s*)*", left)
        if m and not owner:
            return [scan.symbol(m[1], "var", head + start, end, head + m.start(1))]
        if "(" not in left or not re.fullmatch(r"\s*(?:0|default|delete)\s*" if owner else r"\s*(?:default|delete)\s*", text[value.end():]):
            return []
        text = left  # virtual int f() = 0;
    if "(" not in text or "{" in text or re.match(r"\s*(?:extern\s+)?template\s*[^<\s]", text) or end - head > MAX_HEAD or (owner and scan.lang == "c"):
        return []
    found = _c_function(text, owner)
    if not found or re.search(r"\b\w*_\(\s*\w+\s*\)\s*$", text):  # extern Int VG_(count);
        return []
    if not _no_attributes(text)[start:found[1]].strip():  # CALL(x); looks like a constructor
        if found[0].lstrip("~") != owner.rstrip(".").rsplit(".", 1)[-1] and not found[0].startswith("operator"):
            return []
    return [scan.symbol(owner + found[0], "decl", head + found[2], end, head + found[1])]


# --- JS and TS -------------------------------------------------------------------

def _js_end(scan: _Scan, pos: int, *, is_const: bool) -> tuple[int | None, bool, int | None]:
    """(last offset of the function/class/value whose text starts at `pos`, is it a function, its `{`)."""
    seen: list[tuple[int, ...]] = []  # as in _rust_end
    found = _js_walk(scan, pos, is_const, seen)
    scan.ends.update(dict.fromkeys(seen, found))
    return found


def _js_walk(scan: _Scan, pos: int, is_const: bool, seen: list[tuple[int, ...]]) -> tuple[int | None, bool, int | None]:
    mask = scan.mask
    arrow = False
    for m in iter(lambda: re.compile(r"[({\[;})\]\n]|=>").search(mask, pos), None):
        at, ch = m.start(), m[0]
        state = (at, is_const, arrow)
        if state in scan.ends:
            return scan.ends[state]
        seen.append(state)
        pos = m.end()
        before = mask[max(0, at - 200):at].rstrip()
        if ch == "=>":
            arrow = True
        elif ch in "([":
            if at not in scan.pairs:
                return None, True, None
            pos = scan.pairs[at] + 1
        elif ch == "{":  # `): {a: number} {` and `<T = {}>`: a brace after these belongs to a type
            if before[-1:] in tuple(":|&<,="):
                pos = scan.pairs.get(at, at) + 1
            else:
                return scan.close(at), True, at
        elif ch == ";":
            return at, arrow or not is_const, None
        elif ch != "\n":
            return at - 1, arrow or not is_const, None  # the bracket around this one closes
        elif is_const:  # an expression body ends where the statement does
            if not before.endswith("=>") and before[-1:] not in tuple("=,+-*&|?:<(.") and not JS_CONTINUES.match(mask, pos):
                return at - 1, arrow, None
        elif before[-1:] not in tuple(",:|&<(=") and JS_FUNC_RE.match(mask, pos):  # overload or `declare` line without a body
            return at - 1, True, None
    return (len(mask) - 1, arrow, None) if is_const else (None, True, None)


def _scan_js(scan: _Scan) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in JS_FUNC_RE.finditer(scan.mask):
        start = m.start() + len(m[0]) - len(m[0].lstrip())
        group = m.lastindex
        end, is_function, body = _js_end(scan, m.end(5) if m[5] else m.end(group), is_const=bool(m[3]) or m[4] == "type")
        if m[4]:
            out.append(scan.symbol(m[5], m[4], start, end, m.start(5)))
        elif m[2]:
            if body is not None:
                out.append(scan.symbol(m[2], "class", start, end, m.start(2)))
                if end is not None:
                    out.extend(_js_members(scan, body + 1, end, m[2] + "."))
        elif is_function:  # not `const total = (a + b) * 2`
            kind = "decl" if m[1] and body is None else "func"
            out.append(scan.symbol(m[group], kind, start, end, m.start(group)))
    return out


def _js_members(scan: _Scan, pos: int, stop: int, owner: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    mask = scan.mask
    space = re.compile(r"[\s;]*")
    decorator = re.compile(r"@[\w$.]+")
    first = None  # decorators of the member below them
    while (pos := space.match(mask, pos).end()) < stop:
        found = decorator.match(mask, pos)
        if found:
            first = pos if first is None else first
            pos = found.end()
            if mask[pos:pos + 1] == "(":
                pos = scan.pairs.get(pos, pos) + 1
            continue
        m = JS_MEMBER_RE.match(mask, pos, stop)
        if m and m[1] not in JS_WORDS:
            end, is_function, body = _js_end(scan, m.end(), is_const=m[2] is not None)
            if end is None or end > stop:
                return out
            if is_function:
                kind = "decl" if m[2] is None and body is None else "method"
                out.append(scan.symbol(owner + m[1], kind, pos if first is None else first, end, m.start(1)))
        else:
            end = _js_end(scan, pos, is_const=True)[0]
            if end is None:
                return out
        first = None
        pos = max(pos, end) + 1
    return out


# --- assembly --------------------------------------------------------------------

def _scan_asm(src: str) -> list[dict[str, Any]]:
    """cglobal, function, const, %macro, .macro and global labels; `.local`, `%%local` and `1:` labels are left out."""
    lines = src.split("\n")
    text = ASM_COMMENT_RE.sub(lambda m: _blank(m[0]), src)
    out: list[dict[str, Any]] = []
    open_run: dict[str, Any] | None = None  # cglobal or label: runs up to the next definition
    blocks: list[dict[str, Any]] = []  # macros and functions with an end marker
    number, last = 1, 0
    has_endconst = re.search(r"^[ \t]*endconst\b", text, re.M) is not None

    def finish(end: int) -> None:
        nonlocal open_run
        if open_run:
            while end > open_run["start"] and re.match(r"\s*(?:$|;|//|#|@|\*|/\*|\.(?:p2)?align\b|\.glob[a]?l\b|\.type\b|\.section\b|\.text\b|\.size\b)|(?i:\s*section\b)", lines[end - 1]):
                end -= 1
            open_run["end"] = end
            open_run = None

    for m in ASM_DEF_RE.finditer(text):
        number += text.count("\n", last, m.start())
        last = m.start()
        word, name = next(((m[i], m[i + 1]) for i in (1, 3, 5) if m[i]), ("label", m[7]))
        if word.startswith("end"):
            finish(number - 1)
            family = {"endm": "macro", "endmacro": "macro", "endfunc": "func", "endconst": "const"}[word]
            while blocks:
                block = blocks.pop()
                block["end"] = number
                if block["kind"] == family:
                    break
            continue
        if not name or (word == "label" and (name.startswith(".") or blocks and blocks[-1]["kind"] == "func")):
            continue
        kind = {"cglobal": "func", "function": "func", "label": "label", "const": "const"}.get(word, "macro")
        finish(number - 1)
        sym = {"name": name.rstrip(","), "kind": kind, "start": number, "end": number, "line": number}
        out.append(sym)
        if word in ("cglobal", "label"):
            open_run = sym
        else:
            if kind == "const" and not has_endconst:
                continue
            blocks.append(sym)
    finish(len(lines))
    return out


# --- shell -----------------------------------------------------------------------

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


def _sh_subshell_end(lines: list[str], start: int, stop: int) -> int | None:
    """Line count up to the `)` closing `name() (`. Its own line decides: `case x in a)` unbalances any count."""
    first = lines[start]
    indent = first[:len(first) - len(first.lstrip())]
    if re.search(r"\S.*\)\s*(?:[<>|&;#].*)?$", first.split("(", 2)[-1]):
        return start + 1
    closing = re.compile(re.escape(indent) + r"\)\s*(?:$|[\d<>|&;#])")
    return next((i + 1 for i in range(start + 1, stop) if closing.match(lines[i])), None)


def _scan_shell(lines: list[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    words = {ln.strip() for ln in lines if len(ln) < 80}
    misses = 0
    for idx, ln in enumerate(lines):
        m = SH_FUNC_RE.match(ln)
        if not m:
            continue
        # Unbalanced files: stop rescanning to the end of the file for every function.
        stop = len(lines) if misses < 10 else min(len(lines), idx + 100)
        bracket, at = m[3], idx
        if not bracket:
            at = next((i for i in range(idx + 1, min(len(lines), idx + 6)) if lines[i].strip() and lines[i].strip()[0] != "#"), idx)
            bracket = lines[at].strip()[:1] if at > idx else ""
            if bracket not in ("{", "("):
                continue
        end = _sh_block_end(lines, idx, stop, words) if bracket == "{" else _sh_subshell_end(lines, at, stop)
        if end is None:
            misses += 1
            end = min(len(lines), idx + FALLBACK_LINES)
        out.append({"name": m[1] or m[2], "kind": "func", "start": idx + 1, "end": end, "line": idx + 1})
    return out
