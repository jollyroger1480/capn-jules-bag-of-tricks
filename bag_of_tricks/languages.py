"""Which language a file is in: the one table behind `slice`, `outline`, `grep`, `refs`, `diff` and `map`."""
from __future__ import annotations

import re
from pathlib import Path

EXT_LANG = {
    **dict.fromkeys((".py", ".pyw", ".pyi"), "python"),
    **dict.fromkeys((".sh", ".bash", ".zsh", ".ksh"), "shell"),
    **dict.fromkeys((".js", ".jsx", ".mjs", ".cjs"), "js"),
    **dict.fromkeys((".ts", ".mts", ".cts"), "ts"),
    ".tsx": "tsx",
    ".rs": "rust",
    **dict.fromkeys((".c", ".h"), "c"),  # a .h file can turn out to be C++, see language_of()
    **dict.fromkeys((".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx", ".ipp", ".cu", ".cuh"), "cpp"),
    **dict.fromkeys((".asm", ".s"), "asm"),  # suffixes are compared in lower case, so .S too
}
CODE_EXTS = frozenset(EXT_LANG)
SHEBANG_RE = re.compile(r"^#!.*?\b(python|bash|dash|zsh|ksh|sh|node|nodejs|deno|bun)[\d.]*(?:\s|$)")
SHEBANG_LANG = {"python": "python", "node": "js", "nodejs": "js", "deno": "js", "bun": "js"}
CPP_HEADER_RE = re.compile(
    r"^[ \t]*(?:namespace\b|template[ \t]*<|class[ \t]+\w|using[ \t]+\w|(?:public|private|protected)[ \t]*:|constexpr\b)|\bstd::",
    re.M,
)


def language_of(path: Path, src: str) -> str | None:
    """Language of a file from its suffix, its `#!` line, or (.h) its content; None when unsupported."""
    suffix = path.suffix.lower()
    if not suffix:
        m = SHEBANG_RE.match(src[:200].split("\n", 1)[0])
        return SHEBANG_LANG.get(m[1], "shell") if m else None
    if suffix == ".h" and CPP_HEADER_RE.search(src):
        return "cpp"
    return EXT_LANG.get(suffix)


def script_language(path: Path) -> str | None:
    """Language of an extensionless script from its `#!` line, else None."""
    if path.suffix:
        return None
    try:
        with path.open("rb") as fh:
            return language_of(path, fh.read(200).decode("utf-8", errors="replace"))
    except OSError:
        return None
