"""Tests for `bag csv` schema/sample peeking."""
from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path

from bag_of_tricks import csv_peek


def _parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    csv_peek.cli_args(parser)
    return parser.parse_args(argv)


def test_peek_csv_schema_sample_and_bom(tmp_path: Path) -> None:
    path = tmp_path / "people.csv"
    path.write_text(
        "\ufeffid,name,score,when,ok\n"
        '1,Alice,9.5,2024-01-02,true\n'
        '2,"Bob, Jr.",8,2024-02-03,false\n'
        "3,,7.25,2024-03-04,true\n",
        encoding="utf-8",
    )
    res = csv_peek.peek_csv(str(path), rows=3)

    assert res["rows"] == 3
    assert res["cols"] == 5
    assert res["truncated"] is False
    assert res["columns"][0] == {"name": "id", "type": "int", "filled_pct": 100, "distinct": "3", "example": "1"}
    assert res["columns"][1]["type"] == "str"
    assert res["columns"][1]["filled_pct"] == 67
    assert res["columns"][2]["type"] == "float"
    assert res["columns"][3]["type"] == "date"
    assert res["columns"][4]["type"] == "bool"

    text = res["text"]
    assert text.startswith("# people.csv: 3 rows x 5 cols, ")
    assert "id | name | score | when | ok" in text
    assert "2 | Bob, Jr. | 8 | 2024-02-03 | false" in text


def test_peek_csv_tsv_ragged_and_non_utf8(tmp_path: Path) -> None:
    tsv = tmp_path / "data.tsv"
    tsv.write_text("a\tb\tc\n1\t2\n3\t4\t5\textra\n", encoding="utf-8")
    res = csv_peek.peek_csv(str(tsv))
    assert res["delimiter"] == "\t"
    assert res["rows"] == 2
    assert res["cols"] == 4
    assert res["columns"][0]["name"] == "a"
    assert res["columns"][3]["name"] == "col4"

    bad = tmp_path / "bad.csv"
    bad.write_bytes(b"a,b\n1,\xff\n")
    res_bad = csv_peek.peek_csv(str(bad))
    assert res_bad["rows"] == 1
    assert "\ufffd" in res_bad["text"]


def test_peek_csv_truncates_scan_and_counts_remaining(tmp_path: Path) -> None:
    path = tmp_path / "many.csv"
    path.write_text("n\n" + "".join(f"{i}\n" for i in range(30)), encoding="utf-8")
    res = csv_peek.peek_csv(str(path), scan_rows=10, rows=2)
    assert res["scanned_rows"] == 10
    assert res["truncated"] is True
    assert res["rows"] == 30
    assert "scan capped at 10 rows of ~30 (+20 not scanned)" in res["text"]


def test_peek_csv_extra_columns_distinct_cap_and_cell_trim(tmp_path: Path) -> None:
    path = tmp_path / "wide.csv"
    path.write_text(
        "a,b,c,d,e\n" + "".join(f"{i},{i},{i},{i},abcdefgh\n" for i in range(1005)),
        encoding="utf-8",
    )
    res = csv_peek.peek_csv(str(path), max_cols=2, max_cell=5, rows=1)
    assert res["cols"] == 5
    assert res["extra_columns"] == 3
    assert "+3 more columns: c, d, e" in res["text"]
    assert res["columns"][0]["distinct"] == "1000+"
    assert "a | b" in res["text"] and "c | d | e" not in res["text"]

    trim = tmp_path / "trim.csv"
    trim.write_text("x\nabcdefgh\n", encoding="utf-8")
    trim_res = csv_peek.peek_csv(str(trim), max_cell=5, rows=1)
    assert "ab..." in trim_res["text"]


def test_peek_csv_empty_file_and_stdin(tmp_path: Path, monkeypatch) -> None:
    empty = tmp_path / "empty.csv"
    empty.write_text("", encoding="utf-8")
    res = csv_peek.peek_csv(str(empty))
    assert res["rows"] == 0 and res["cols"] == 0
    assert "(empty file)" in res["text"]

    monkeypatch.setattr(sys, "stdin", io.StringIO("a,b\n1,2\n3,4\n"))
    res_in = csv_peek.peek_csv("-", rows=2)
    assert res_in["file"] == "<stdin>"
    assert res_in["rows"] == 2
    assert "1 | 2" in res_in["text"]


def test_csv_cli_json_and_errors(tmp_path: Path, capsys) -> None:
    path = tmp_path / "tiny.csv"
    path.write_text("a,b\n1,2\n", encoding="utf-8")
    args = _parse([str(path), "--json"])
    assert csv_peek.cli_run(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "text" not in payload
    assert payload["rows"] == 1

    missing = _parse([str(tmp_path / "nope.csv")])
    assert csv_peek.cli_run(missing) == 2
    assert "bag csv" in capsys.readouterr().err


def _write(tmp_path: Path, data: bytes, name: str = "t.csv") -> str:
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


def test_blank_lines_are_not_rows(tmp_path: Path) -> None:
    res = csv_peek.peek_csv(_write(tmp_path, b"\n\na,b\n1,2\n\n3,4\n\n"))
    assert res["rows"] == 2 and res["cols"] == 2 and res["columns"][0]["name"] == "a"
    capped = csv_peek.peek_csv(_write(tmp_path, b"a\n1\n2\n\n3\n\n"), scan_rows=1)
    assert capped["rows"] == 3 and "~3 rows" in capped["text"]


def test_unclosed_quote_does_not_swallow_rows(tmp_path: Path) -> None:
    res = csv_peek.peek_csv(_write(tmp_path, b'a,b\n1,"oops\n' + b"2,x\n" * 50))
    assert res["rows"] == 51 and "unbalanced quote" in res["text"]


def test_huge_field_and_nul_bytes(tmp_path: Path) -> None:
    res = csv_peek.peek_csv(_write(tmp_path, b'a,b\n1,"' + b"x" * 200_000 + b'"\n2,\x00y\n'))
    assert res["rows"] == 2 and "unbalanced" not in res["text"]
    assert len(res["text"]) < 400


def test_delimiters_and_utf16(tmp_path: Path) -> None:
    semi = csv_peek.peek_csv(_write(tmp_path, b"name;price\nbolt;1,5\nnut;2,25\n"))
    assert semi["delimiter"] == ";" and semi["cols"] == 2
    wide = csv_peek.peek_csv(_write(tmp_path, "a\tb\n1\té\n".encode("utf-16"), "x.csv"))
    assert wide["cols"] == 2 and "é" in wide["text"]


def test_types_keep_codes_and_know_us_dates(tmp_path: Path) -> None:
    res = csv_peek.peek_csv(_write(tmp_path, b"zip,day,at,n\n00501,12/25/2024,2024-01-02 10:00:00,0\n18407,1/2/2024,2024-01-02T10:00:00Z,-7\n"))
    assert [c["type"] for c in res["columns"]] == ["str", "date", "date", "int"]


def test_fill_percent_is_honest(tmp_path: Path) -> None:
    res = csv_peek.peek_csv(_write(tmp_path, b"a,b\n" + b"1,\n" * 999 + b",x\n"))
    assert [c["filled_pct"] for c in res["columns"]] == [99, 1]


def test_secrets_masked_and_secret_file_refused(tmp_path: Path, capsys) -> None:
    fake = "ghp_" + "a1B2" * 9
    word = "hunter2" + "hunter2"
    res = csv_peek.peek_csv(_write(tmp_path, f"password,note\n{word},x {fake}\n".encode()))
    assert fake not in json.dumps(res) and word not in json.dumps(res)
    assert csv_peek.cli_run(_parse([_write(tmp_path, b"a,b\n", ".env")])) == 2
    assert csv_peek.cli_run(_parse([str(tmp_path)])) == 2
    assert "refusing" in capsys.readouterr().err


def test_json_columns_are_capped(tmp_path: Path) -> None:
    res = csv_peek.peek_csv(_write(tmp_path, ",".join(f"c{i}" for i in range(500)).encode() + b"\n"), max_cols=3)
    assert len(res["columns"]) == 3 and res["extra_columns"] == 497
    assert "+497 more columns: c3, c4, c5, c6, c7, c8…" in res["text"]
