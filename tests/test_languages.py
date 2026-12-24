"""Rust, C, C++, assembly, JS, TS and shell: every case with tree-sitter and with the standard library alone."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from bag_of_tricks import syms_tree
from bag_of_tricks.cli import main
from bag_of_tricks.ctx_pack import build_context_pack, detect_test_commands
from bag_of_tricks.err_slice import slice_errors
from bag_of_tricks.languages import language_of
from bag_of_tricks.repo_map import build_repo_map
from bag_of_tricks.slicer import list_symbols, slice_symbol

REPO = Path(__file__).resolve().parent.parent

RUST = '''//! Parses widgets.
use std::fmt;

/// A widget.
#[derive(Debug)]
pub struct Widget<'a> {
    name: &'a str,
}

pub enum Kind { Big, Small }
type Pair = (u8, u8);
pub const LIMIT: usize = 8;
static NAMES: [&str; 1] = ["fn fake() {"];

#[macro_export]
macro_rules! square {
    ($x:expr) => { $x * $x };
}

pub trait Draw {
    fn draw(&self) -> String;
    fn twice(&self) -> String { self.draw() }
}

impl<'a> Draw for Widget<'a> {
    #[inline]
    fn draw(&self) -> String {
        format!("}} {}", self.name)
    }
}

impl<'a> Widget<'a> {
    pub const fn new(name: &'a str) -> Self { Widget { name } }
}

pub unsafe fn raw(p: *const u8) -> u8 { *p }
pub unsafe extern "C" fn callback(x: i32) -> i32 { x }

mod inner {
    pub(crate) async fn work() {}
}
'''

C = '''#include <stdio.h>
#define LIMIT 10
#define SQUARE(x) ((x) * \\
                   (x))
/* int commented(void) { } */
typedef struct Point { int x, y; } Point;
struct Node {
    struct Node *next;
    int (*visit)(int);
};
enum Color { RED, BLUE };
typedef int (*handler)(int);
static const char *text = "int fake(void) {";
int add(int a, int b);

int
add(int a, int b)
{
    if (a and_b(a)) { return 1; }
    return a + b;
}

static struct Node *first(struct Node *n) { return n; }
int VG_(count)(int by) { return by; }
'''

# An #if that opens the same brace twice, and macros where a parser expects types.
C_MACROS = '''#define STDCALL
#define PRIV(name) priv_##name
extern int counter;

static STDCALL int before(int a) { return a; }

static
int* PRIV(update) ( void*  closure,
                    UNUSED_ARG(int n) int m )
{
#if defined(FAST)
    if (m > 1) {
#else
    if (m > 2) {
#endif
        FOREACH(x, closure) { m += 1; }
    }
    return 0;
}

#ifdef WIDE
int wide_update ( int a WITH_EXTRA(b) ) {
#else
int wide_update ( int a ) {
#endif
    return a;
}

int after(void) { return 1; }
'''

CPP = '''#include <vector>
namespace shop {
template <typename T, bool Fast = false>
class Cart : public Base<T> {
 public:
  explicit Cart(int size) : size_{size} {}
  ~Cart() = default;
  int total() const { return size_; }
  virtual void add(const T& item, int count = 1);
  Cart& operator=(const Cart&) = delete;
 private:
  int size_;
};

template <typename T, bool Fast>
void Cart<T, Fast>::add(const T& item, int count) {
  size_ += count;
}

using Ints = Cart<int>;
enum class Mode { on, off };
result_type parse_cart(std::string_view text, int depth = 0) {
  return {};
}
}  // namespace shop
'''

ASM = '''%include "config.asm"
SECTION .text
%macro LOAD 2 ; dst, src
    mov %1, %2
%endmacro
INIT_YMM avx2
cglobal blend_8bpc, 4, 6, 8, dst, src
    LOAD r0, r1
.loop:
    dec r0
    jg .loop
    RET

cglobal avg_8bpc, 2, 2, 0
    RET
'''

GAS = '''/* function fake */
.macro push_all reg
    str \\reg, [sp]
.endm
function copy_8bpc_neon, export=1
1:
    subs w0, w0, #1
    b.gt 1b
    ret
endfunc
    .globl start_here
start_here:
    ret
'''

TS = '''import { x } from "./x";
export interface Shape { area(): number }
type Id = string | number;
export enum Color { Red, Blue }
export class Store<T> {
  private items: T[] = [];
  constructor(readonly name: string) {}
  add(x: number): void {
    const text = `} ${x}`;
    if (x) { this.items.push(x as any); }
  }
  static make = () => new Store("a");
}
export const total = (a: number, b: number): number => a + b;
export default async function load(): Promise<void> {
  const inner = () => 1;
}
'''

TSX = '''export function Card({ title }: { title: string }) {
  return <div className="it's">{title}</div>;
}
export const List = () => (
  <ul><Card title="a" /></ul>
);
'''

SHELL = '''#!/usr/bin/env bash
one() ( cd /tmp && ls )
two() (
  echo "hi"
)
function three {
  echo "}"
}
four() { echo; }
'''


@pytest.fixture(params=["tree-sitter", "stdlib"])
def backend(request, monkeypatch):
    if request.param == "stdlib":
        monkeypatch.setenv("BAG_NO_TREE_SITTER", "1")
    else:
        monkeypatch.delenv("BAG_NO_TREE_SITTER", raising=False)
        if any(syms_tree._parser(lang) is None for lang in syms_tree.GRAMMARS):
            pytest.skip("tree-sitter is not installed")
    return request.param


def put(folder: Path, name: str, text: str) -> Path:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def table(path: Path) -> dict[tuple[str, str], tuple[int, int]]:
    return {(s["kind"], s["name"]): (s["start"], s["end"]) for s in list_symbols(path)}


def test_rust_symbols(tmp_path: Path, backend) -> None:
    got = table(put(tmp_path, "a.rs", RUST))
    assert got == {
        ("struct", "Widget"): (5, 8), ("enum", "Kind"): (10, 10), ("type", "Pair"): (11, 11),
        ("const", "LIMIT"): (12, 12), ("static", "NAMES"): (13, 13), ("macro", "square"): (15, 18),
        ("trait", "Draw"): (20, 23), ("decl", "Draw.draw"): (21, 21), ("fn", "Draw.twice"): (22, 22),
        ("impl", "Widget"): (32, 34), ("fn", "Widget.draw"): (26, 29), ("fn", "Widget.new"): (33, 33),
        ("fn", "raw"): (36, 36), ("fn", "callback"): (37, 37),
        ("mod", "inner"): (39, 41), ("fn", "inner.work"): (40, 40),
    }


def test_c_symbols(tmp_path: Path, backend) -> None:
    got = table(put(tmp_path, "a.c", C))
    assert got == {
        ("macro", "LIMIT"): (2, 2), ("macro", "SQUARE"): (3, 4), ("type", "Point"): (6, 6),
        ("struct", "Node"): (7, 10), ("enum", "Color"): (11, 11), ("type", "handler"): (12, 12),
        ("var", "text"): (13, 13), ("decl", "add"): (14, 14), ("func", "add"): (16, 21),
        ("func", "first"): (23, 23), ("func", "VG_(count)"): (24, 24),
    }


def test_c_macros_and_split_braces_do_not_hide_functions(tmp_path: Path, backend) -> None:
    got = table(put(tmp_path, "a.c", C_MACROS))
    functions = {name: lines for (kind, name), lines in got.items() if kind == "func"}
    assert functions["before"] == (5, 5)
    assert functions["PRIV(update)"] == (7, 19)
    assert functions["wide_update"][1] == 27
    assert functions["after"] == (29, 29)
    assert len(functions) == 4


def test_cpp_symbols(tmp_path: Path, backend) -> None:
    path = put(tmp_path, "a.cpp", CPP)
    got = table(path)
    assert got == {
        ("class", "Cart"): (3, 13), ("method", "Cart.Cart"): (6, 6), ("decl", "Cart.~Cart"): (7, 7),
        ("method", "Cart.total"): (8, 8), ("decl", "Cart.add"): (9, 9), ("decl", "Cart.operator="): (10, 10),
        ("func", "Cart.add"): (15, 18), ("type", "Ints"): (20, 20), ("enum", "Mode"): (21, 21),
        ("func", "parse_cart"): (22, 24),
    }
    assert "size_ += count" in slice_symbol(path, "shop::Cart::add")["text"]  # the code, not the prototype


def test_header_language_follows_its_content() -> None:
    assert language_of(Path("a.h"), "int f(void);\n") == "c"
    assert language_of(Path("a.h"), "namespace a { int f(); }\n") == "cpp"


def test_asm_symbols(tmp_path: Path) -> None:
    assert table(put(tmp_path, "a.asm", ASM)) == {
        ("macro", "LOAD"): (3, 5), ("func", "blend_8bpc"): (7, 12), ("func", "avg_8bpc"): (14, 15),
    }
    assert table(put(tmp_path, "b.S", GAS)) == {
        ("macro", "push_all"): (2, 4), ("func", "copy_8bpc_neon"): (5, 10), ("label", "start_here"): (12, 13),
    }


def test_ts_symbols(tmp_path: Path, backend) -> None:
    path = put(tmp_path, "a.ts", TS)
    got = table(path)
    got.pop(("func", "inner"), None)
    assert got == {
        ("interface", "Shape"): (2, 2), ("type", "Id"): (3, 3), ("enum", "Color"): (4, 4),
        ("class", "Store"): (5, 13), ("method", "Store.constructor"): (7, 7), ("method", "Store.add"): (8, 11),
        ("method", "Store.make"): (12, 12), ("func", "total"): (14, 14), ("func", "load"): (15, 17),
    }
    assert slice_symbol(path, "add")["start_line"] == 8


def test_tsx_symbols(tmp_path: Path, backend) -> None:
    assert table(put(tmp_path, "a.tsx", TSX)) == {("func", "Card"): (1, 3), ("func", "List"): (4, 6)}


def test_shell_subshell_functions(tmp_path: Path, backend) -> None:
    got = table(put(tmp_path, "a.sh", SHELL))
    assert {name: lines for (_, name), lines in got.items()} == {"one": (2, 2), "two": (3, 5), "three": (6, 8), "four": (9, 9)}


def test_unknown_language_says_so(tmp_path: Path, capsys) -> None:
    path = put(tmp_path, "a.zig", "function add() { }\n")
    assert list_symbols(path) == []
    assert main(["slice", str(path), "--list"]) == 2
    assert "unsupported language" in capsys.readouterr().err
    assert "unsupported language" in slice_symbol(path, "add")["error"]


def test_refs_finds_definitions(tmp_path: Path, backend, capsys) -> None:
    put(tmp_path, "a.rs", RUST + "\nfn user() { square!(2); unsafe { raw(core::ptr::null()); } }\n")
    put(tmp_path, "b.c", C + "int user(void) { return add(1, SQUARE(2)); }\n")
    put(tmp_path, "c.asm", ASM)
    put(tmp_path, "d.cpp", CPP)
    for name, want in {
        "raw": "a.rs:36", "callback": "a.rs:37", "square": "a.rs:16", "Pair": "a.rs:11", "LIMIT": "a.rs:12",
        "add": "b.c:17-21", "SQUARE": "b.c:3", "blend_8bpc": "c.asm:7", "LOAD": "c.asm:3", "parse_cart": "d.cpp:22-24",
    }.items():
        main(["refs", name, str(tmp_path)])
        text = capsys.readouterr().out
        assert want in text.split("refs:")[0], (name, text)
    main(["refs", "add", str(tmp_path)])
    assert "[user]" in capsys.readouterr().out


def test_outline_and_grep_know_the_languages(tmp_path: Path, backend, capsys) -> None:
    path = put(tmp_path, "a.rs", RUST)
    assert main(["outline", str(path)]) == 0
    assert "Widget.draw" in capsys.readouterr().out
    assert main(["grep", "self.name", str(tmp_path)]) == 0
    assert "Widget.draw" in capsys.readouterr().out


def test_diff_names_the_changed_function(tmp_path: Path, backend, capsys) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=a", "-c", "user.email=a@b.c", *args], check=True, capture_output=True)

    path = put(tmp_path, "a.c", C)
    git("init", "-q")
    git("add", "a.c")
    git("commit", "-qm", "one")
    path.write_text(C.replace("return a + b;", "return b + a;"), encoding="utf-8")
    for staged in ([], ["--staged"]):
        assert main(["diff", "--repo", str(tmp_path), *staged]) == 0
        text = capsys.readouterr().out
        assert "add" in text.split("@@")[0], text
        git("add", "a.c")


GCC_LINK = """/usr/bin/ld: /tmp/ccIeFSE3.o: in function `main':
a.c:(.text+0xe): undefined reference to `foo'
collect2: error: ld returned 1 exit status
"""
CARGO_TEST = """running 2 tests
test tests::adds ... FAILED
test tests::plain ... FAILED

---- tests::adds stdout ----

thread 'tests::adds' (165) panicked at src/lib.rs:7:17:
assertion `left == right` failed: sum is off
  left: 4
 right: 5
note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace

---- tests::plain stdout ----

thread 'tests::plain' (166) panicked at src/lib.rs:10:18:
boom

test result: FAILED. 0 passed; 2 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s

error: test failed, to rerun pass `--lib`
"""
RUSTC = """error[E0308]: mismatched types
 --> bad.rs:3:5
  |
1 | fn size() -> usize {
  |              ----- expected `usize` because of return type
3 |     n
  |     ^ expected `usize`, found `i32`

error[E0308]: mismatched types
  --> bad.rs:9:7
   |
9  |     f(b)
   |     - ^ expected `Option<A>`, found `B`
   |
   = note: expected enum `Option<A>`
            found struct `B`

error: aborting due to 2 previous errors

For more information about this error, try `rustc --explain E0308`.
"""


def test_err_keeps_the_undefined_reference(tmp_path: Path) -> None:
    assert slice_errors(GCC_LINK, cwd=tmp_path)["messages"] == [
        "a.c:(.text+0xe): undefined reference to `foo'", "collect2: error: ld returned 1 exit status",
    ]


def test_err_shows_the_line_a_linker_names(tmp_path: Path, backend) -> None:
    put(tmp_path, "a.c", "int foo(int);\nint main(void) {\n    return foo(1);\n}\n")
    frames = slice_errors("/usr/bin/ld: a.c:3: undefined reference to `foo'\n", cwd=tmp_path)["frames"]
    assert [(f["file"], f["line"], f["in"]) for f in frames] == [("a.c", 3, ["main"])]


def test_err_reads_a_rust_panic(tmp_path: Path, backend) -> None:
    put(tmp_path, "src/lib.rs", "mod tests {\n" + "\n" * 4 + "    fn adds() {\n        assert_eq!(4, 5);\n    }\n}\n")
    res = slice_errors(CARGO_TEST, cwd=tmp_path)
    assert res["messages"][:6] == [
        "thread 'tests::adds' (165) panicked at src/lib.rs:7:17:",
        "  assertion `left == right` failed: sum is off", "  left: 4", "  right: 5",
        "thread 'tests::plain' (166) panicked at src/lib.rs:10:18:", "  boom",
    ]
    assert not any("... FAILED" in m for m in res["messages"])
    assert (res["frames"][0]["line"], res["frames"][0]["in"]) == (7, ["tests.adds"])


def test_err_keeps_the_types_rustc_names(tmp_path: Path) -> None:
    messages = slice_errors(RUSTC, cwd=tmp_path)["messages"]
    assert messages == [
        "error[E0308]: mismatched types", "  expected `usize`, found `i32`",
        "error[E0308]: mismatched types", "  expected `Option<A>`, found `B`",
        "  expected enum `Option<A>`", "  found struct `B`",
        "error: aborting due to 2 previous errors",
    ]


def test_err_finds_workspace_paths_from_a_member(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    put(tmp_path, "crates/a/src/lib.rs", "fn f() {\n    panic!();\n}\n")
    res = slice_errors("thread 'x' panicked at crates/a/src/lib.rs:2:5:\nboom\n", cwd=tmp_path / "crates" / "a")
    assert [f["line"] for f in res["frames"]] == [2]


def test_test_commands_come_from_the_build_files(tmp_path: Path) -> None:
    rustc = tmp_path / "rustc"
    for name in ("x", "x.py", "src/bootstrap/lib.rs", "Cargo.toml"):
        put(rustc, name, "")
    assert detect_test_commands(rustc) == ["./x test"]

    meson = tmp_path / "meson"
    put(meson, "meson.build", "project('a', 'c')\n")
    assert detect_test_commands(meson) == ["meson setup build", "meson test -C build"]
    put(meson, "build/build.ninja", "")
    assert detect_test_commands(meson) == ["meson test -C build"]

    cmake = tmp_path / "cmake"
    put(cmake, "CMakeLists.txt", 'option(DEMO_TESTING "Build tests" OFF)\ninclude(CTest)\n')
    put(cmake, "pyproject.toml", '[tool.cibuildwheel]\ntest-requires = "pytest"\n')
    put(cmake, "tests/test_binding.py", "")
    assert detect_test_commands(cmake) == ["cmake -B build -DDEMO_TESTING=ON", "cmake --build build", "ctest --test-dir build"]

    autotools = tmp_path / "autotools"
    put(autotools, "configure.ac", "")
    put(autotools, "autogen.sh", "")
    assert detect_test_commands(autotools) == ["./autogen.sh", "./configure", "make check"]
    put(autotools, "Makefile.am", "regtest: check\n")
    put(autotools, "Makefile", "")
    assert detect_test_commands(autotools)[-1] == "make regtest"


def test_run_test_skips_the_build_steps(tmp_path: Path, monkeypatch) -> None:
    from bag_of_tricks.run_compact import _test_command

    put(tmp_path, "CMakeLists.txt", "enable_testing()\n")
    monkeypatch.chdir(tmp_path)
    assert _test_command([])[0] == ["ctest", "--test-dir", "build"]


def test_map_lists_public_items(tmp_path: Path, backend) -> None:
    repo = tmp_path / "repo"
    put(repo, "a.rs", RUST)
    put(repo, "b.c", C)
    put(repo, "c.ts", TS)
    put(repo, "d.asm", ASM)
    put(repo, "e.sh", SHELL)
    put(repo, "lib.min.js", "function x(){}")
    res = build_repo_map(repo, cache_dir=tmp_path / "cache")
    assert res["files_total"] == 5
    text = res["text"]
    assert "doc: Parses widgets." in text
    assert "defs: struct Widget, enum Kind, const LIMIT, macro square, trait Draw, raw(), callback()" in text
    assert "type Point, struct Node, enum Color, type handler, add(), VG_(count)" in text
    assert "defs: interface Shape, enum Color, class Store, total(), load()" in text
    assert "blend_8bpc()" in text and "one(), two(), three(), four()" in text
    assert "NAMES" not in text and "first()" not in text


def test_ctx_of_a_large_repo_lists_crates_by_size(tmp_path: Path, backend) -> None:
    repo = tmp_path / "repo"
    put(repo, "Cargo.toml", "[workspace]\n")
    put(repo, "tool.py", "def helper(): pass\n")
    for crate, count in (("big", 120), ("small", 40)):
        put(repo, f"crates/{crate}/Cargo.toml", "[package]\n")
        put(repo, f"crates/{crate}/src/lib.rs", f"pub struct {crate.title()};\npub fn open_{crate}() {{}}\nfn hidden() {{}}\n")
        for i in range(count):
            put(repo, f"crates/{crate}/src/m{i}.rs", "fn private() {}\n" * 20)
    for i in range(30):
        put(repo, f"crates/small/tests/t{i}.rs", "fn case() {}\n" * 400)
    res = build_context_pack(repo, cache_dir=tmp_path / "cache")
    text = res["text"]
    assert len(text) <= 2400 and res["test_commands"] == ["cargo test"]
    assert text.index("crates/big  ") < text.index("crates/small  ")
    assert "struct Big, open_big()" in text and "hidden" not in text and "case()" not in text
    assert not (tmp_path / "cache" / "maps").exists()  # the 40,000 files of a compiler are not parsed for this


def test_python_commands_do_not_load_the_language_code(tmp_path: Path) -> None:
    path = put(tmp_path, "a.py", "def f():\n    return 1\n")
    code = (
        "import sys; from bag_of_tricks.cli import main; "
        f"main(['outline', {str(path)!r}]); main(['slice', {str(path)!r}, 'f']); main(['refs', 'f', {str(tmp_path)!r}]); "
        "print([m for m in sys.modules if 'tree_sitter' in m or 'syms_' in m])"
    )
    env = {**os.environ, "PYTHONPATH": str(REPO), "BAG_CACHE_DIR": str(tmp_path / "cache")}
    done = subprocess.run([sys.executable, "-S", "-c", code], capture_output=True, text=True, env=env, check=True)
    assert done.stdout.splitlines()[-1] == "[]"


def test_importing_tree_sitter_leaves_sys_path_alone(backend) -> None:
    before = list(sys.path)
    syms_tree._parsers.clear()
    syms_tree.tree_symbols("int f(void) { return 1; }\n", "c")
    assert sys.path == before


@pytest.mark.parametrize("name", ["a.rs", "a.c", "a.cpp", "a.ts", "a.js", "a.asm", "a.sh"])
def test_broken_files_neither_crash_nor_hang(tmp_path: Path, backend, name) -> None:
    for text in ("", "\n", "{" * 3000, "x(a) " * 5000, "impl {\nfn (\ntrait X", "}}})))", "/* open", "#define", "\x00\x01"):
        list_symbols(put(tmp_path, name, text))


def test_map_ignores_summaries_of_an_older_version(tmp_path: Path) -> None:
    import json

    repo, cache = tmp_path / "repo", tmp_path / "cache"
    repo.mkdir()
    (repo / "run.sh").write_text("work() (\n  true\n)\n", encoding="utf-8")
    build_repo_map(repo, cache_dir=cache)
    assert build_repo_map(repo, cache_dir=cache)["cached"] == 1
    cache_file = next((cache / "maps").glob("*.cache.json"))
    data = json.loads(cache_file.read_text(encoding="utf-8"))
    del data["format"]
    cache_file.write_text(json.dumps(data), encoding="utf-8")
    assert build_repo_map(repo, cache_dir=cache)["parsed"] == 1
