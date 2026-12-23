"""Tests for `bag outline` structure-only summaries."""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from bag_of_tricks import outline as outline_mod
from bag_of_tricks.outline import outline


def _parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    outline_mod.cli_args(parser)
    return parser.parse_args(argv)


def test_outline_markdown_ignores_fences_and_counts_sections(tmp_path: Path) -> None:
    path = tmp_path / "README.md"
    path.write_text(
        "# Title\n\nintro\n\n```sh\n# not a heading\n```\n\n"
        "## Install\n\nsteps\n\n### Deep\n\nmore\n\n## Usage\n\nrun it\n",
        encoding="utf-8",
    )
    res = outline(path)
    assert res["kind"] == "markdown"
    assert res["count"] == 4
    text = res["text"]
    assert "L1  # Title  (19 lines)" in text
    assert "L9  ## Install  (8 lines)" in text
    assert "L13  ### Deep  (4 lines)" in text
    assert "L6" not in text.splitlines()[1:]  # fenced heading skipped

    shallow = outline(path, depth=2)
    assert "Deep" not in shallow["text"]
    assert "L9  ## Install  (8 lines)" in shallow["text"]


def test_outline_markdown_cap(tmp_path: Path) -> None:
    path = tmp_path / "doc.md"
    path.write_text("# A\n## B\n## C\n## D\n", encoding="utf-8")
    res = outline(path, max_lines=2)
    assert res["truncated"] is True
    assert "+2 more headings" in res["text"]


def test_outline_yaml_and_toml(tmp_path: Path) -> None:
    yaml_path = tmp_path / "conf.yaml"
    yaml_path.write_text(
        "# comment\napp:\n  name: demo\n  debug: true\n  ports:\n    - 80\nserver:\n  host: localhost\ntitle: hi\n",
        encoding="utf-8",
    )
    res = outline(yaml_path)
    assert res["kind"] == "yaml"
    text = res["text"]
    assert "L2  app" in text
    assert "L3    name: demo" in text
    assert "L7  server" in text
    assert "L8    host: localhost" in text
    assert "L9  title: hi" in text

    toml_path = tmp_path / "conf.toml"
    toml_path.write_text(
        'title = "x"\n[server]\nhost = "h"\nport = 8\n[[routes]]\npath = "/"\n',
        encoding="utf-8",
    )
    toml_res = outline(toml_path)
    assert toml_res["kind"] == "toml"
    assert 'L1  title: "x"' in toml_res["text"]
    assert "L2  [server]" in toml_res["text"]
    assert 'L3    host: "h"' in toml_res["text"]
    assert "L5  [[routes]]" in toml_res["text"]

    bad = tmp_path / "bad.toml"
    bad.write_text("x = [unclosed\n", encoding="utf-8")
    assert "tomllib could not parse" in outline(bad)["text"]


def test_outline_json_code_and_text(tmp_path: Path) -> None:
    json_path = tmp_path / "data.json"
    json_path.write_text('{"a": 1, "b": [{"x": 1}], "c": null}', encoding="utf-8")
    jres = outline(json_path)
    assert jres["kind"] == "json"
    assert "a: int" in jres["text"]
    assert "b: array[1]<object{x: int}>" in jres["text"]
    assert "c: null" in jres["text"]

    py_path = tmp_path / "mod.py"
    py_path.write_text("def alpha():\n    pass\n\nclass Engine:\n    def run(self):\n        pass\n", encoding="utf-8")
    pres = outline(py_path)
    assert pres["kind"] == "code"
    assert "L1-2  def alpha" in pres["text"]
    assert "L5-6  method Engine.run" in pres["text"]

    txt_path = tmp_path / "notes.txt"
    txt_path.write_text("\nhello world\n", encoding="utf-8")
    tres = outline(txt_path)
    assert tres["kind"] == "text"
    assert "# first: hello world" in tres["text"]
    assert "bag grep" in tres["text"]


def test_outline_cli_json_and_invalid_json(tmp_path: Path, capsys) -> None:
    path = tmp_path / "doc.md"
    path.write_text("# A\n", encoding="utf-8")
    args = _parse([str(path), "--json"])
    assert outline_mod.cli_run(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "text" not in payload
    assert payload["kind"] == "markdown"

    bad = tmp_path / "broken.json"
    bad.write_text("{not json", encoding="utf-8")
    assert outline_mod.cli_run(_parse([str(bad)])) == 2
    assert "invalid JSON" in capsys.readouterr().err


def _names(path: Path, body: str, **kw) -> list[str]:
    path.write_text(body, encoding="utf-8")
    return [i["name"] for i in outline(path, **kw)["items"]]


def test_markdown_fences_front_matter_and_titles(tmp_path: Path) -> None:
    md = tmp_path / "a.md"
    assert _names(md, "````md\n```\n# no\n```\n# no\n````\n# yes\n") == ["# yes"]
    assert _names(md, "```sh\n# no\n``` still open\n# no\n```\n# yes\n") == ["# yes"]
    assert _names(md, "---\ntitle: x\n---\nBig\n===\n\nSmall\n---\n\n- item\n---\n") == ["# Big", "## Small"]
    assert _names(md, "# Learn C#\n## Usage ##\n") == ["# Learn C#", "## Usage"]


def test_markdown_says_when_deeper_headings_are_hidden(tmp_path: Path) -> None:
    md = tmp_path / "a.md"
    md.write_text("# A\n#### deep\n#### deep\n", encoding="utf-8")
    assert "2 deeper headings not shown" in outline(md)["text"]


def test_line_numbers_survive_form_feeds_and_bom(tmp_path: Path) -> None:
    md = tmp_path / "a.md"
    md.write_bytes("\ufeff# A\nx\x0cy\u2028z\n# B\n".encode())
    res = outline(md)
    assert [(i["line"], i["name"]) for i in res["items"]] == [(1, "# A"), (3, "# B")]
    assert res["lines"] == 3


def test_long_space_runs_are_linear(tmp_path: Path) -> None:
    body = "# a" + " " * 60_000 + "x\n"
    started = time.monotonic()
    _names(tmp_path / "a.md", body)
    _names(tmp_path / "a.yaml", "a" + " " * 60_000 + "b\n")
    _names(tmp_path / "a.toml", "a" + " " * 60_000 + "b\n[" + " " * 60_000 + "x\n")
    assert time.monotonic() - started < 2


def test_yaml_keys_comments_lists_and_blocks(tmp_path: Path) -> None:
    y = tmp_path / "a.yaml"
    y.write_text(
        "jobs:  # all of them\n  build: 1\nurl: http://x:80/a\nitems:\n- one\n- two\n"
        "ref: &anchor\n  k: v\nrun: |\n  not: a key\n'odd: key': 3\n",
        encoding="utf-8",
    )
    text = outline(y)["text"]
    assert "L1  jobs\n" in text and "L2    build: 1" in text
    assert "url: http://x:80/a" in text and "items: [2 items]" in text
    assert "L8    k: v" in text and "not" not in text and "odd: key: 3" in text
    y.write_text("- name: first\n  hosts: all\n- name: second\n", encoding="utf-8")
    assert "L3  - name: second" in outline(y)["text"]


def test_toml_strings_arrays_and_comments(tmp_path: Path) -> None:
    t = tmp_path / "a.toml"
    t.write_text(
        'text = """\nfake = 1\n[nope]\n"""\nlist = [\n  ["a"],\n  "x = 1",\n]\n[real]  # note\n"a b".c = 2\n',
        encoding="utf-8",
    )
    res = outline(t)
    assert [i["name"] for i in res["items"]] == ["text", "list", "[real]", '"a b".c']
    assert "could not parse" not in res["text"]


def test_cap_drops_nested_keys_first(tmp_path: Path) -> None:
    y = tmp_path / "a.yaml"
    y.write_text("first:\n" + "".join(f"  k{i}: 1\n" for i in range(50)) + "last: 1\n", encoding="utf-8")
    text = outline(y, max_lines=5)["text"]
    assert "last: 1" in text and "+47 more keys" in text


def test_secret_values_masked_and_secret_file_refused(tmp_path: Path, capsys) -> None:
    word = "hunter2" + "hunter2"
    y = tmp_path / "a.yaml"
    y.write_text(f"db:\n  password: {word}\n  api_key: {word}{word}\n", encoding="utf-8")
    t = tmp_path / "a.toml"
    t.write_text(f'password = "{word}"\n', encoding="utf-8")
    for path in (y, t):
        assert word not in json.dumps(outline(path))
    env = tmp_path / ".env"
    env.write_text(f"A={word}\n", encoding="utf-8")
    assert outline_mod.cli_run(_parse([str(env)])) == 2
    assert "refusing" in capsys.readouterr().err


def test_deep_json_and_shebang_script(tmp_path: Path, capsys) -> None:
    deep = tmp_path / "d.json"
    deep.write_text("[" * 200_000, encoding="utf-8")
    assert outline_mod.cli_run(_parse([str(deep)])) == 2
    assert "invalid JSON" in capsys.readouterr().err
    tool = tmp_path / "tool"
    tool.write_text("#!/usr/bin/env python3\ndef main():\n    pass\n", encoding="utf-8")
    assert "L2-3  def main" in outline(tool)["text"]
