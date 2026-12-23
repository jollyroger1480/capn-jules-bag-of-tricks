"""Tests for line-range and multi-symbol slicing in `bag slice` internals."""
from __future__ import annotations

import ast
import time
from pathlib import Path

from bag_of_tricks import slicer
from bag_of_tricks.slicer import list_symbols, slice_lines, slice_many, slice_symbol


def _module(tmp_path: Path) -> Path:
    path = tmp_path / "engine.py"
    path.write_text(
        "import os\n"
        "from pathlib import Path\n"
        "\n"
        "def alpha(x: int) -> int:\n"
        "    return x + 1\n"
        "\n"
        "def beta(x: int) -> int:\n"
        "    return alpha(x) * 2\n"
        "\n"
        "class Engine:\n"
        "    def step(self) -> int:\n"
        "        return beta(3)\n",
        encoding="utf-8",
    )
    return path


def test_slice_lines_shape_clamp_and_enclosing_note(tmp_path: Path) -> None:
    path = _module(tmp_path)
    res = slice_lines(path, 4, 5)
    assert res["found"] is True
    assert res["kind"] == "lines"
    assert res["symbol"] == "L4-5"
    assert res["start_line"] == 4
    assert res["end_line"] == 5
    assert res["enclosing"] == ["alpha"]
    assert "in alpha" in res["text"]
    assert "   4 | def alpha" in res["text"]
    assert "def beta" not in res["text"]

    clamped = slice_lines(path, -5, 9999)
    assert clamped["start_line"] == 1
    assert clamped["end_line"] == 12
    assert clamped["symbol"] == "L1-12"
    assert "   1 | import os" in clamped["text"]


def test_slice_lines_raw_mode_and_empty_file(tmp_path: Path) -> None:
    path = _module(tmp_path)
    raw = slice_lines(path, 4, 4, numbered=False)
    assert raw["text"].splitlines()[-1] == "def alpha(x: int) -> int:"
    assert "   4 |" not in raw["text"]

    empty = tmp_path / "empty.py"
    empty.write_text("", encoding="utf-8")
    res = slice_lines(empty, 1, 10)
    assert res["found"] is True
    assert res["start_line"] == 0 and res["end_line"] == 0
    assert res["text"].endswith("\n")


def test_slice_many_imports_once_file_order_and_missing(tmp_path: Path) -> None:
    path = _module(tmp_path)
    res = slice_many(path, ["Engine.step", "beta", "alpha", "beta", "nope", "2-3"])

    assert res["found"] is True
    assert res["missing"] == ["nope"]
    assert res["imports"] == ["import os", "from pathlib import Path"]
    assert [s["name"] for s in res["symbols"]] == ["L2-3", "alpha", "beta", "Engine.step"]
    text = res["text"]
    assert text.count("# --- imports ---") == 1
    assert text.count("import os") == 1
    assert text.count("# --- def beta") == 1
    assert "# missing: nope" in text
    assert "   7 | def beta" in text


def test_slice_many_dedupes_nested_symbols(tmp_path: Path) -> None:
    path = _module(tmp_path)
    res = slice_many(path, ["Engine", "Engine.step"])
    assert [s["name"] for s in res["symbols"]] == ["Engine"]
    assert res["text"].count("# --- class Engine") == 1


def test_slice_many_all_missing_returns_not_found(tmp_path: Path) -> None:
    path = _module(tmp_path)
    res = slice_many(path, ["ghost"])
    assert res["found"] is False
    assert res["missing"] == ["ghost"]
    assert res["text"].endswith("\n")


def _spans(path: Path, body: str) -> dict[str, tuple[int, int]]:
    path.write_text(body, encoding="utf-8")
    return {s["name"]: (s["start"], s["end"]) for s in list_symbols(path)}


def test_js_bodies_after_braces_in_the_signature(tmp_path: Path) -> None:
    got = _spans(tmp_path / "a.tsx", (
        "export function Card({a, b}) {\n  return a;\n}\n"
        "function typed(x: {y: number}): {z: string} {\n  return 1;\n}\n"
        "const Arrow: React.FC<Props> = ({a}) => {\n  return a;\n};\n"
        "const App = () => (\n  <div>\n    don't {x}\n  </div>\n);\n"
        "function* gen() {\n  yield 1;\n}\n"
        "function *gen2({n} = {}) {\n  yield n;\n}\n"
        "const total = (1 + 2) * 3;\n"
        "export abstract class Base<T = {}> {\n  x = 1;\n}\n"
    ))
    assert got == {
        "Card": (1, 3), "typed": (4, 6), "Arrow": (7, 9), "App": (10, 14),
        "gen": (15, 17), "gen2": (18, 20), "Base": (22, 24),
    }


def test_js_regex_literals_nested_templates_and_overloads(tmp_path: Path) -> None:
    got = _spans(tmp_path / "a.ts", (
        "function esc(s) {\n  return s.replace(/[{\"]/g, '').replace(/\\}/, '');\n}\n"
        "function tpl(xs) {\n  return `a ${xs.map(x => { return `{${x}`; })} }`;\n}\n"
        "function over(a: string): void;\nfunction over(a) {\n  return a / 2 / 3;\n}\n"
    ))
    assert got["esc"] == (1, 3) and got["tpl"] == (4, 6) and got["over"] == (8, 10)


def test_shell_hash_heredoc_and_brace_on_next_line(tmp_path: Path) -> None:
    got = _spans(tmp_path / "a.sh", (
        "count() {\n  n=${#arr[@]}\n  echo $# # }\n}\n"
        "usage()\n{\n  cat <<'EOF'\ndon't } stop\nEOF\n}\n"
        "function plain {\n  echo it\\'s\n}\n"
        "last() { echo hi; }\n"
    ))
    assert got == {"count": (1, 4), "usage": (5, 10), "plain": (11, 13), "last": (14, 14)}


def test_shebang_decides_the_language(tmp_path: Path) -> None:
    assert _spans(tmp_path / "t1", "#!/usr/bin/env python3\ndef f():\n    pass\n") == {"f": (2, 3)}
    assert _spans(tmp_path / "t2", "#!/bin/bash -e\nf() {\n  echo\n}\n") == {"f": (2, 4)}
    assert _spans(tmp_path / "t3", "#!/usr/bin/env node\nfunction f() {\n}\n") == {"f": (2, 3)}
    assert "import os" in slice_symbol(_put(tmp_path / "t4", "#!/usr/bin/python3.12\nimport os\ndef f():\n    pass\n"), "f")["text"]


def _put(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    return path


def test_form_feed_and_bom_keep_line_numbers(tmp_path: Path) -> None:
    path = tmp_path / "a.py"
    path.write_bytes('\ufeffx = "a\x0cb\u2028c"\n\x0c\ndef f():\n    return 1\n'.encode())
    res = slice_symbol(path, "f")
    assert (res["start_line"], res["end_line"]) == (3, 4)
    assert "   3 | def f():" in res["text"]
    assert slice_lines(path, 1, 99)["end_line"] == 4


def test_ambiguous_name_lists_the_others(tmp_path: Path) -> None:
    path = _put(tmp_path / "a.py", "class A:\n    def run(self): pass\nclass B:\n    def run(self): pass\n"
                "try:\n    def f(): pass\nexcept E:\n    def f(): pass\n")
    assert slice_symbol(path, "run")["text"].splitlines()[0].endswith("(method A.run; also B.run L4-4)")
    assert "(def f; also L8-8)" in slice_symbol(path, "f")["text"]
    assert "also B.run L4-4" in slice_many(path, ["run"])["text"]
    assert "also" not in slice_symbol(path, "A")["text"]


def test_python_is_parsed_once(tmp_path: Path, monkeypatch) -> None:
    path = _module(tmp_path)
    calls: list[int] = []
    real = ast.parse
    monkeypatch.setattr(slicer.ast, "parse", lambda *a, **k: calls.append(1) or real(*a, **k))
    slice_symbol(path, "alpha")
    assert len(calls) == 1
    slice_many(path, ["alpha", "1-2", "beta"])
    assert len(calls) == 2


def test_ranges_past_the_end_and_overlaps(tmp_path: Path) -> None:
    path = _module(tmp_path)
    assert "asked for 100-200, file has 12 lines" in slice_lines(path, 100, 200)["text"]
    res = slice_many(path, ["1-5", "4-8"])
    assert [s["name"] for s in res["symbols"]] == ["L1-8"]
    assert res["text"].count("import os") == 1


def test_slices_mask_secrets_and_refuse_secret_files(tmp_path: Path) -> None:
    fake = "sk-" + "a" * 40
    path = _put(tmp_path / "a.py", f'KEY = "{fake}"\n\ndef f():\n    return "{fake}"\n')
    env = _put(tmp_path / ".env", f"A={fake}\n")
    for res in (slice_symbol(path, "f"), slice_lines(path, 1, 1), slice_many(path, ["f", "1-1"]),
                slice_lines(env, 1, 1), slice_symbol(env, "A"), slice_many(env, ["1-1"])):
        assert fake not in str(res)
    assert slice_lines(env, 1, 1)["found"] is False


def test_unbalanced_files_stay_fast(tmp_path: Path) -> None:
    started = time.monotonic()
    _spans(tmp_path / "a.js", "function f() { (\n" * 4000)
    _spans(tmp_path / "a.sh", "f() { '\n" * 4001)
    _spans(tmp_path / "b.js", "function f() {\n" + "'" * 50_000 + "a\n}\n" + "function g() { " + "/x[" * 20_000)
    assert time.monotonic() - started < 4
