"""Tests for `bag refs` symbol reference grouping."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from bag_of_tricks import refs


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "core.py").write_text(
        "import os\n"
        "\n"
        "def target_fn(a, b=2):\n"
        "    return a + b\n"
        "\n"
        "def caller_one():\n"
        "    target_fn(1)\n"
        "    target_fn(2)\n"
        "\n"
        "class Engine:\n"
        "    def run(self):\n"
        "        return target_fn(3)\n"
        "\n"
        "def caller_two():\n"
        "    return target_fn(4)\n",
        encoding="utf-8",
    )
    (root / "consumer.py").write_text(
        "from core import target_fn\n"
        "\n"
        "def use_it():\n"
        "    return target_fn(9)\n",
        encoding="utf-8",
    )
    return root


def _parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    refs.cli_args(parser)
    return parser.parse_args(argv)


def test_find_refs_classifies_defs_calls_and_imports(tmp_path: Path) -> None:
    root = _project(tmp_path)
    res = refs.find_refs("target_fn", root)

    assert res["found"] is True
    assert res["definitions"] == 1
    assert res["references"] == 5
    assert res["files"] == 2
    assert res["defs"][0]["file"] == "core.py"
    assert res["defs"][0]["line"] == 3
    assert res["imports"] == ["consumer.py"]

    text = res["text"]
    assert text.startswith("# target_fn: 1 definition, 5 references in 2 files\n")
    assert "defs:\ncore.py:3  def target_fn(a, b=2):" in text
    assert "  [caller_one] L7, L8" in text
    assert "  [Engine.run] L12" in text
    assert "  [caller_two] L15" in text
    assert "  [use_it] L4" in text
    assert "imports: 1 file: consumer.py" in text
    assert text.endswith("\n")


def test_find_refs_uses_last_dotted_component(tmp_path: Path) -> None:
    root = _project(tmp_path)
    res = refs.find_refs("core.target_fn", root)
    assert res["found"] is True
    assert res["definitions"] == 1
    assert "# core.target_fn:" in res["text"]


def test_find_refs_caps_with_more_marker_and_limit(tmp_path: Path) -> None:
    root = tmp_path / "capped"
    root.mkdir()
    (root / "many.py").write_text(
        "def target_fn():\n    return 1\n\ndef caller():\n"
        + "".join(f"    target_fn({i})\n" for i in range(6)),
        encoding="utf-8",
    )
    res = refs.find_refs("target_fn", root, limit=2, per_file=2)
    assert res["references"] == 6
    assert res["text"].count("L") >= 2
    assert "+4 more references" in res["text"]


def test_find_refs_not_found_exit_code(tmp_path: Path, capsys) -> None:
    root = _project(tmp_path)
    args = _parse(["no_such_symbol_anywhere", str(root)])
    assert refs.cli_run(args) == 1
    captured = capsys.readouterr()
    assert "no matches" in captured.out


def test_refs_cli_json_omits_text(tmp_path: Path, capsys) -> None:
    root = _project(tmp_path)
    args = _parse(["target_fn", str(root), "--json"])
    assert refs.cli_run(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "text" not in payload
    assert payload["definitions"] == 1
    assert payload["references"] == 5


def test_same_line_in_many_files_is_counted_everywhere(tmp_path: Path) -> None:
    for i in range(6):
        (tmp_path / f"m{i}.py").write_text(f"def user{i}():\n    return shared(1)\n", encoding="utf-8")
    res = refs.find_refs("shared", tmp_path)
    assert res["references"] == 6 and res["files"] == 6
    assert all(f"[user{i}] L2" in res["text"] for i in range(6))


def test_one_line_per_caller_and_per_file_note(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(
        "go()\ndef f():\n    go()\ngo()\ndef g():\n    go()\n    go()\n", encoding="utf-8")
    text = refs.find_refs("go", tmp_path, per_file=4)["text"]
    assert "  [module] L1, L4" in text
    assert text.count("[module]") == 1
    assert "a.py (+1 more)" in text
    assert "+1 more references (raise" in text


def test_import_forms_are_not_references(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("from core import (\n    other,\n    thing,\n)\nthing(\n    thing,\n)\n", encoding="utf-8")
    (tmp_path / "b.js").write_text("const thing = require('./thing');\n", encoding="utf-8")
    (tmp_path / "c.ts").write_text("import {\n  thing,\n} from './thing';\n", encoding="utf-8")
    res = refs.find_refs("thing", tmp_path)
    assert res["definitions"] == 0
    assert sorted(res["imports"]) == ["a.py", "b.js", "c.ts"]
    assert res["references"] == 2


def test_definition_forms(tmp_path: Path) -> None:
    cases = {
        "a.ts": "export default class Item<T> {\n}\n",
        "b.ts": "export interface Item {\n}\n",
        "c.py": "Item: dict = {}\nx = Item == 1\n",
        "d.go": "func (s *S) Item(a int) error {\n}\n",
        "e.rs": "pub async fn Item() {\n}\n",
        "f.js": "class K {\n  Item(a, b) {\n  }\n}\n",
        "g.md": "class Item is documented\n",
    }
    for name, body in cases.items():
        (tmp_path / name).write_text(body, encoding="utf-8")
    res = refs.find_refs("Item", tmp_path)
    assert sorted(d["file"] for d in res["defs"]) == ["a.ts", "b.ts", "c.py", "d.go", "e.rs", "f.js"]
    assert res["references"] == 2


def test_dollar_names_and_bad_symbols(tmp_path: Path, capsys) -> None:
    (tmp_path / "a.js").write_text("const $el = 1;\nuse($el);\n", encoding="utf-8")
    res = refs.find_refs("$el", tmp_path)
    assert (res["definitions"], res["references"]) == (1, 1)
    for argv in (["foo.", str(tmp_path)], ["a b", str(tmp_path)], ["x", str(tmp_path / "gone")]):
        assert refs.cli_run(_parse(argv)) == 2
        assert "bag refs:" in capsys.readouterr().err


def test_refs_secret_files_values_and_ignored_dirs(tmp_path: Path) -> None:
    fake = "sk-" + "a" * 40
    (tmp_path / ".env.bak").write_text(f"KEYNAME={fake}\n", encoding="utf-8")
    (tmp_path / "a.py").write_text(f'KEYNAME = "{fake}"\n', encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.js").write_text("KEYNAME\n", encoding="utf-8")
    res = refs.find_refs("KEYNAME", tmp_path)
    assert res["files"] == 1 and res["definitions"] == 1
    assert fake not in json.dumps(res)
