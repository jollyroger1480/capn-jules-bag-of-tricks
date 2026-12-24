"""Symbols from tree-sitter, for Rust, C, C++, shell, JS and TS.

Loaded only when such a file is read. The packages are optional: tree_symbols()
returns None without them, and syms_scan.py answers instead.
"""
from __future__ import annotations

import importlib
import os
import re
import sys
from typing import Any

GRAMMARS = {  # language -> (module, function that returns the grammar)
    "rust": ("tree_sitter_rust", "language"),
    "c": ("tree_sitter_c", "language"),
    "cpp": ("tree_sitter_cpp", "language"),
    "shell": ("tree_sitter_bash", "language"),
    "js": ("tree_sitter_javascript", "language"),
    "ts": ("tree_sitter_typescript", "language_typescript"),
    "tsx": ("tree_sitter_typescript", "language_tsx"),
}
LONG_LINE_RE = re.compile(r"[^\n]{20000}")  # minified or data: slow to parse, and its symbols are of no use
_parsers: dict[str, Any] = {}


def _site_folders() -> list[str]:
    import site

    return [*([] if os.environ.get("PYTHONNOUSERSITE") else [site.getusersitepackages()]), *site.getsitepackages()]


def _import(name: str) -> Any:
    """Import a package that may live where `python3 -S` does not look.

    The extra folders are on sys.path only for this import, and last, so they can
    neither shadow the standard library nor serve any other import.
    """
    try:
        return importlib.import_module(name)
    except ImportError:
        extra = [p for p in _site_folders() if p not in sys.path]
    sys.path.extend(extra)
    try:
        return importlib.import_module(name)
    finally:
        for folder in extra:
            sys.path.remove(folder)


def _parser(lang: str) -> Any:
    """The parser for a language, or None when tree-sitter or its grammar cannot be used."""
    if os.environ.get("BAG_NO_TREE_SITTER"):
        return None
    if lang not in _parsers:
        module, function = GRAMMARS[lang]
        try:
            core = _import("tree_sitter")
            _parsers[lang] = core.Parser(core.Language(getattr(_import(module), function)()))
        except (ImportError, AttributeError, TypeError, ValueError, OSError):  # absent, or versions that do not match
            _parsers[lang] = None
    return _parsers[lang]


def parser_version() -> str:
    """The installed tree-sitter packages, or "" when the standard library scan answers. Read from their metadata: nothing is loaded."""
    if os.environ.get("BAG_NO_TREE_SITTER"):
        return ""
    from importlib.metadata import distributions

    folders = list(dict.fromkeys([*sys.path, *_site_folders()]))
    found: dict[str, str] = {}
    for name in ("tree_sitter", *sorted({module for module, _ in GRAMMARS.values()})):
        for dist in distributions(name=name, path=folders):
            found[name] = dist.version
            break
    return " ".join(f"{name}={version}" for name, version in found.items()) if "tree_sitter" in found else ""


def tree_symbols(src: str, lang: str) -> tuple[list[dict[str, Any]], bool] | None:
    """(symbols, did every line parse), or None when there is no parser for the language."""
    parser = _parser(lang) if lang in GRAMMARS and not LONG_LINE_RE.search(src) else None
    if parser is None:
        return None
    root = parser.parse(src.encode("utf-8", "replace")).root_node
    walk = {"rust": _Rust, "c": _C, "cpp": _C, "shell": _Shell}.get(lang, _JS)()
    walk.run(root)
    return walk.out, not (root.has_error or walk.doubtful)


def _text(node: Any) -> str:
    return re.sub(r"\s+", "", node.text.decode("utf-8", "replace"))


class _Walk:
    """Collects symbols. A stack instead of recursion: generated code nests deeper than Python can."""

    def __init__(self) -> None:
        self.out: list[dict[str, Any]] = []
        self.doubtful = False  # parsed without an error node, but into something the code is not
        self.todo: list[tuple[Any, str]] = []

    def run(self, root: Any) -> None:
        self.todo.append((root, ""))
        while self.todo:
            node, owner = self.todo.pop()
            self.visit(node, owner)

    def visit(self, node: Any, owner: str) -> None:
        raise NotImplementedError

    def into(self, node: Any, owner: str) -> None:
        if node is not None:
            self.todo.extend((child, owner) for child in node.named_children)

    def add(self, name: str, kind: str, node: Any, name_node: Any, first: Any = None) -> None:
        end = node.end_point[0] + 1
        if node.end_point[1] == 0 and end > node.start_point[0] + 1:  # the node includes its line break
            end -= 1
        self.out.append({
            "name": name, "kind": kind, "start": (first or node).start_point[0] + 1, "end": end,
            "line": name_node.start_point[0] + 1, "broken": node.has_error,
        })


class _Rust(_Walk):
    KINDS = {
        "function_item": "fn", "function_signature_item": "decl", "struct_item": "struct", "enum_item": "enum",
        "union_item": "union", "trait_item": "trait", "mod_item": "mod", "type_item": "type", "associated_type": "type", "const_item": "const",
        "static_item": "static", "macro_definition": "macro", "impl_item": "impl",
    }
    INSIDE = {"source_file", "declaration_list", "foreign_mod_item", "ERROR"}

    def visit(self, node: Any, owner: str) -> None:
        if node.type not in self.INSIDE:
            return
        first = None  # the attributes belong to the item below them
        for child in node.named_children:
            kind = self.KINDS.get(child.type)
            if child.type == "attribute_item":
                first = first or child
            elif kind:
                self.item(child, kind, owner, first)
            elif child.type in self.INSIDE:
                self.todo.append((child, owner))
            if child.type not in ("attribute_item", "line_comment", "block_comment"):
                first = None

    def item(self, node: Any, kind: str, owner: str, first: Any) -> None:
        name_node = node.child_by_field_name("type" if kind == "impl" else "name")
        body = node.child_by_field_name("body")
        if name_node is None or (kind == "mod" and body is None):  # `mod x;` only names another file
            return
        if kind == "impl":  # impl<T> Trait for path::Type<T>
            while name_node.type in ("reference_type", "pointer_type", "generic_type", "scoped_type_identifier"):
                name_node = name_node.child_by_field_name("name" if name_node.type.startswith("scoped") else "type")
        name = owner + _text(name_node)
        self.add(name, kind, node, name_node, first)
        if kind in ("impl", "trait", "mod") and body is not None:
            self.todo.append((body, name + "."))


# `else if (x) {` and friends can look like a definition once the parser has lost its place.
NOT_NAMES = {
    "if", "for", "while", "switch", "return", "sizeof", "catch", "else", "do", "and", "or", "not", "defined",
    "alignas", "decltype", "noexcept", "requires", "throw", "typeof", "__attribute__", "__declspec", "__asm__", "asm",
}


PREFIXED_RE = re.compile(rb"[\s*]*\w*_\(\s*\w+\s*\)\s*$")  # `extern Int VG_(count);` is a variable


def _c_name(node: Any) -> str:
    """`ns::Type<A, B>::name<T>` -> `ns.Type.name`."""
    if node.has_error:  # `EXPORT std::string to_string(` reads as one name: only its last part is sure
        while (last := node.child_by_field_name("name")) is not None:
            node = last
    name = _text(node)
    if "operator" not in name:
        while (short := re.sub(r"<[^<>]*>", "", name)) != name:
            name = short
    return name.replace("::", ".")


class _C(_Walk):
    INSIDE = {
        "translation_unit", "namespace_definition", "declaration_list", "linkage_specification", "template_declaration",
        "preproc_if", "preproc_ifdef", "preproc_elif", "preproc_elifdef", "preproc_else", "ERROR",
    }
    TYPES = {"struct_specifier": "struct", "class_specifier": "class", "union_specifier": "union", "enum_specifier": "enum"}
    DECLARATORS = {
        "function_declarator", "pointer_declarator", "reference_declarator", "array_declarator", "init_declarator",
        "parenthesized_declarator", "attributed_declarator",
    }

    def visit(self, node: Any, owner: str, first: Any = None) -> None:
        kind = node.type
        if kind == "template_declaration":
            for child in node.named_children:
                self.visit(child, owner, first or node)
        elif kind in self.INSIDE:
            self.into(node, owner)
        elif kind == "function_definition":
            self.function(node, owner, first)
        elif kind in ("declaration", "field_declaration"):
            self.declaration(node, owner, first)
        elif kind in self.TYPES:
            self.type(node, owner, first)
        elif kind == "type_definition":
            self.typedef(node, owner)
        elif kind in ("alias_declaration", "concept_definition"):
            name = node.child_by_field_name("name")
            if name is not None:
                self.add(owner + _text(name), "type" if kind == "alias_declaration" else "concept", node, name, first)
        elif kind in ("preproc_def", "preproc_function_def"):
            name = node.child_by_field_name("name")
            if name is not None and node.child_by_field_name("value" if kind == "preproc_def" else "parameters") is not None:
                self.add(_text(name), "macro", node, name)
                self.out[-1]["end"] = node.start_point[0] + 1 + node.text.rstrip().count(b"\n")  # not the indentation below it

    def declared(self, node: Any) -> tuple[Any, bool]:
        """(node that names what a declarator declares, is it a function)."""
        is_function = False
        while node is not None and node.type in self.DECLARATORS:
            inner = node.child_by_field_name("declarator")
            if inner is None:
                inner = next((c for c in node.named_children if c.type in self.DECLARATORS or c.type.endswith("identifier")), None)
            if node.type == "function_declarator":
                if inner is not None and inner.type == "function_declarator" and re.fullmatch(rb"[^(]*\(\s*\w+\s*\)", inner.text):  # VG_(name)(int x)
                    return inner, True
                is_function = True
            elif node.type in ("parenthesized_declarator", "pointer_declarator") and is_function:
                is_function = False  # int (*callback)(int)
            node = inner
        return node, is_function

    def function(self, node: Any, owner: str, first: Any) -> None:
        returns = node.child_by_field_name("type")
        name_node, is_function = self.declared(node.child_by_field_name("declarator"))
        if name_node is None:
            return
        name = _c_name(name_node)
        if not is_function:  # `class EXPORT_MACRO Name : Base {` is read as a function called Name
            self.doubtful = True
            return
        if name in NOT_NAMES:
            return
        if returns is None and not owner and name.isupper() and "." not in name:  # TEST(Suite, Case) {
            name = _text(node.child_by_field_name("declarator")).replace(",", ", ")
        body = any(c.type in ("compound_statement", "try_statement") for c in node.named_children)
        kind = "decl" if not body else "method" if owner else "func"  # f() = default;
        self.add(owner + name, kind, node, name_node, first)

    def declaration(self, node: Any, owner: str, first: Any) -> None:
        for child in node.named_children:
            if child.type in self.TYPES:
                self.type(child, owner, first)
        for child in node.children_by_field_name("declarator"):
            name_node, is_function = self.declared(child)
            if name_node is None or not name_node.type.endswith(("identifier", "function_declarator", "_name", "_cast")):
                continue
            name = _c_name(name_node)
            if name in NOT_NAMES:
                continue
            if is_function:
                if child.type != "init_declarator" and not PREFIXED_RE.match(child.text):
                    self.add(owner + name, "decl", node, name_node, first)
            elif child.type == "init_declarator" and not owner:
                self.add(name, "var", node, name_node, first)

    def type(self, node: Any, owner: str, first: Any, aliases: list[str] | None = None) -> None:
        name_node, body = node.child_by_field_name("name"), node.child_by_field_name("body")
        if body is None:
            return
        inner = f"{owner}{aliases[0]}." if aliases else owner
        if name_node is not None:
            name = owner + _c_name(name_node)
            if name[len(owner):] not in (aliases or []):  # typedef struct Point { } Point; is one symbol
                self.add(name, self.TYPES[node.type], node, name_node, first)
            inner = name + "."
        if node.type != "enum_specifier":
            self.into(body, inner)

    def typedef(self, node: Any, owner: str) -> None:
        names = []
        for child in node.children_by_field_name("declarator"):
            name_node, _ = self.declared(child)
            if name_node is not None and name_node.type == "type_identifier":
                names.append(_text(name_node))
                self.add(owner + names[-1], "type", node, name_node)
        body = node.child_by_field_name("type")
        if body is not None and body.type in self.TYPES:
            self.type(body, owner, None, names)


class _Shell(_Walk):
    def visit(self, node: Any, owner: str) -> None:
        if node.type == "command_name" and node.text in (b"}", b"do", b"done", b"then", b"fi", b"esac"):
            self.doubtful = True  # the end of a block it had closed too early, read as a command
        if node.type == "function_definition":
            name = node.child_by_field_name("name")
            if name is not None:
                self.add(_text(name), "func", node, name)
        self.into(node, owner)


class _JS(_Walk):
    KINDS = {
        "function_declaration": "func", "generator_function_declaration": "func", "function_signature": "decl",
        "class_declaration": "class", "abstract_class_declaration": "class", "interface_declaration": "interface",
        "type_alias_declaration": "type", "enum_declaration": "enum", "internal_module": "namespace", "module": "namespace",
    }
    MEMBERS = {
        "method_definition": "method", "method_signature": "decl", "abstract_method_signature": "decl",
        "public_field_definition": "method", "field_definition": "method",
    }
    VALUES = {
        "arrow_function": "func", "function_expression": "func", "generator_function": "func", "class": "class",
    }
    LEAVES = {"string", "template_string", "comment", "regex", "interface_body", "object_type", "jsx_text", "import_statement"}

    def visit(self, node: Any, owner: str, first: Any = None) -> None:
        kind = node.type
        if kind in self.LEAVES:
            return
        if kind == "export_statement":
            for child in node.named_children:
                self.visit(child, owner, node)
        elif kind in self.KINDS:
            name = node.child_by_field_name("name")
            if name is not None and name.type != "string":  # declare module "x"
                self.add(_text(name), self.KINDS[kind], node, name, first)
            self.body(node, self.KINDS[kind], name)
        elif kind == "class_body":
            self.members(node, owner)
        elif kind == "variable_declarator":
            name, value = node.child_by_field_name("name"), node.child_by_field_name("value")
            value_kind = self.VALUES.get(value.type) if value is not None else None
            if value_kind and name is not None and name.type == "identifier":
                whole = node.parent if node.parent.named_child_count == 1 else node
                exported = whole.parent if whole.parent is not None and whole.parent.type == "export_statement" else None
                self.add(_text(name), value_kind, whole, name, exported)
                self.body(value, value_kind, name)
            else:
                self.into(value, "")
        else:
            self.into(node, "")

    def body(self, node: Any, kind: str, name: Any) -> None:
        body = node.child_by_field_name("body")
        if kind == "class" and body is not None:
            self.todo.append((body, _text(name) + "." if name is not None else ""))
        elif kind != "interface":
            self.into(node, "")

    def members(self, body: Any, owner: str) -> None:
        first = None  # decorators of the member below them
        for child in body.named_children:
            kind = self.MEMBERS.get(child.type)
            if child.type == "decorator":
                first = first or child
                continue
            if kind:
                name = child.child_by_field_name("name") or child.child_by_field_name("property")
                value = child.child_by_field_name("value")
                is_field = child.type.endswith("field_definition")
                if name is not None and (not is_field or (value is not None and self.VALUES.get(value.type) == "func")):
                    self.add(owner + _text(name), kind, child, name, first)
            self.into(child, "")
            if child.type != "comment":
                first = None
