"""Compact CSV/TSV peeker (`bag csv`).

Answers "what is in this table" without loading it into context: the delimiter is
guessed from the first 64 KB, at most ``scan_rows`` rows are streamed, and the
output is a per-column profile (name, inferred type, filled %, distinct count,
example) plus a small pipe-table sample. Every cell is redacted, then trimmed.
"""
from __future__ import annotations

import csv
import datetime as _dt
import io
import json
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from itertools import islice
from pathlib import Path
from typing import Any

from .safety import is_secret_name, mask, redact, strip_control

DISTINCT_CAP = 1000
SNIFF_BYTES = 65536
SNIFF_ROWS = 30
MAX_FIELD = 8_000_000  # the csv module's own limit (128 KB) is smaller than some real cells
MAX_REDACT_CHARS = 8000
NAME_CHARS = 24
INT_RE = re.compile(r"[+-]?(?:0|[1-9][0-9]*)")  # 00501 is a code, not a number
FLOAT_RE = re.compile(r"[+-]?(?:(?:0|[1-9][0-9]*)(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
DATE_FORMATS = ("%Y/%m/%d", "%m/%d/%Y", "%d/%m/%Y")


def _human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def _sniff(sample: str, suffix: str, partial: bool) -> str:
    """The delimiter that splits the first rows into the same number (>1) of fields."""
    if suffix == ".tsv":
        return "\t"
    if partial and "\n" in sample:
        sample = sample[: sample.rindex("\n")]
    best, delimiter = (0.0, 0), ","
    for cand in ",\t;|":
        try:
            reader = csv.reader(io.StringIO(sample.replace("\0", ""), newline=""), delimiter=cand)
            widths = [len(row) for row in islice(reader, SNIFF_ROWS) if row]
        except csv.Error:
            continue
        if not widths or widths[0] < 2:
            continue
        width, hits = Counter(widths).most_common(1)[0]
        if width > 1 and (hits / len(widths), width) > best:
            best, delimiter = (hits / len(widths), width), cand
    return delimiter


def _is_date(value: str) -> bool:
    try:
        _dt.datetime.fromisoformat(value.removesuffix("Z"))
        return True
    except ValueError:
        pass
    for fmt in DATE_FORMATS:
        try:
            _dt.datetime.strptime(value, fmt)
            return True
        except ValueError:
            continue
    return False


def _col_type(values: list[str]) -> str:
    if not values:
        return "str"
    if all(INT_RE.fullmatch(v) for v in values):
        return "int"
    if all(FLOAT_RE.fullmatch(v) for v in values):
        return "float"
    if all(v.lower() in {"true", "false", "yes", "no"} for v in values):
        return "bool"
    if all(_is_date(v) for v in values):
        return "date"
    return "str"


def _cell(value: str, limit: int, column: str = "") -> str:
    text = " ".join(value[: limit + MAX_REDACT_CHARS].replace("|", "/").split())
    # Redact before cutting (half a token matches nothing), and test the value together
    # with its column name: `password` and its value sit on different lines here.
    clean = redact(strip_control(text))
    if column and clean == text:
        pair = f'"{column}": "{text}"'
        if redact(pair) != pair:
            clean = mask(text)
    return clean if len(clean) <= limit else clean[: limit - 3].rstrip() + "..."


def _scan(lines: Iterator[str], delimiter: str, scan_rows: int, **fmt: Any) -> tuple[list[str], list[list[str]], int]:
    """(header, rows, further non-blank lines). Blank lines are not rows."""
    old_limit = csv.field_size_limit(MAX_FIELD)
    try:
        reader = csv.reader(lines, delimiter=delimiter, **fmt)
        header = next((row for row in reader if row), [])
        rows = list(islice((row for row in reader if row), scan_rows))
    finally:
        csv.field_size_limit(old_limit)
    remaining = sum(1 for ln in lines if not ln.isspace()) if len(rows) >= scan_rows else 0
    return header, rows, remaining


def _read_table(
    open_text: Callable[[], Any], delimiter: str, scan_rows: int
) -> tuple[list[str], list[list[str]], int, str]:
    """Parse strictly first: a quote that never closes would otherwise swallow every later row."""
    fmt: dict[str, Any] = {"strict": True}
    note = ""
    while True:
        with open_text() as fh:
            try:
                return (*_scan((ln.replace("\0", "") for ln in fh), delimiter, scan_rows, **fmt), note)
            except csv.Error as exc:
                error = str(exc)
        if "quoting" in fmt:
            raise ValueError(f"not readable as a table: {error}")
        if fmt and "unexpected end" not in error and "field larger" not in error:
            fmt = {}  # only sloppy quoting, like "a"b
        else:
            fmt = {"quoting": csv.QUOTE_NONE}
            note = "# unbalanced quote: quotes taken literally, columns may shift"


def _percent(part: int, whole: int) -> int:
    """Rounded, but 100 only when all and 0 only when none."""
    if not whole or not part:
        return 0
    return 100 if part == whole else min(99, max(1, round(100 * part / whole)))


def peek_csv(
    path_or_dash: str,
    *,
    rows: int = 5,
    max_cols: int = 30,
    max_cell: int = 40,
    scan_rows: int = 20000,
) -> dict[str, Any]:
    """Profile a CSV/TSV file (or stdin with ``-``) and render a compact text card."""
    rows = max(0, int(rows))
    max_cols = max(1, int(max_cols))
    max_cell = max(4, int(max_cell))
    scan_rows = max(1, int(scan_rows))

    open_text: Callable[[], Any]
    if path_or_dash == "-":
        buf = getattr(sys.stdin, "buffer", None)
        raw = buf.read() if buf is not None else sys.stdin.read().encode("utf-8", "replace")
        name, size, suffix = "<stdin>", len(raw), ""
        encoding = _encoding(raw[:2])
        text = raw.decode(encoding, errors="replace")

        def open_text() -> Any:
            return io.StringIO(text, newline="")
    else:
        path = Path(path_or_dash)
        name = strip_control(path.name)
        if not path.exists():
            raise FileNotFoundError(f"no such file: {strip_control(path_or_dash)}")
        if is_secret_name(path.name) or is_secret_name(path.resolve().name):
            raise ValueError(f"refusing to read secret file: {name}")
        if not path.is_file():
            raise ValueError(f"not a regular file (pipe it instead: bag csv -): {strip_control(path_or_dash)}")
        size, suffix = path.stat().st_size, path.suffix.lower()
        with path.open("rb") as fh:
            encoding = _encoding(fh.read(2))

        def open_text() -> Any:
            return path.open(encoding=encoding, errors="replace", newline="")

    with open_text() as fh:
        sample = fh.read(SNIFF_BYTES)
        partial = bool(fh.read(1))
    delimiter = _sniff(sample, suffix, partial)
    header, scan, remaining, note = _read_table(open_text, delimiter, scan_rows)

    total_rows = len(scan) + remaining
    width = max([len(header), *map(len, scan)])
    names = [
        _cell(header[i], max(NAME_CHARS, max_cell)) if i < len(header) and header[i].strip() else f"col{i + 1}"
        for i in range(width)
    ]

    columns: list[dict[str, Any]] = []
    for i in range(min(width, max_cols)):
        filled = [v for v in (row[i].strip() for row in scan if i < len(row)) if v]
        distinct = dict.fromkeys(filled)
        columns.append({
            "name": names[i],
            "type": _col_type(list(distinct)),
            "filled_pct": _percent(len(filled), len(scan)),
            "distinct": f"{DISTINCT_CAP}+" if len(distinct) > DISTINCT_CAP else str(len(distinct)),
            "example": _cell(filled[0], max_cell, names[i]) if filled else "",
        })
    extra = names[max_cols:]

    about = "~" if remaining else ""  # past the scan, lines are counted, not parsed rows
    lines: list[str] = [f"# {name}: {about}{total_rows} rows x {width} cols, {_human_size(size)}"]
    if remaining:
        lines.append(f"# scan capped at {scan_rows} rows of ~{total_rows} (+{remaining} not scanned)")
    if note:
        lines.append(note)
    if not columns:
        lines.append("# (empty file)")
    name_w = min(max((len(c["name"]) for c in columns), default=0), NAME_CHARS)
    for col in columns:
        label = col["name"] if len(col["name"]) <= name_w else col["name"][: name_w - 1] + "…"
        lines.append(
            f"{label:<{name_w}}  {col['type']:<5}  {col['filled_pct']:>3}%  {col['distinct']:>5}  {col['example']}".rstrip()
        )
    if extra:
        lines.append(f"+{len(extra)} more columns: {', '.join(extra[:6])}{'…' if len(extra) > 6 else ''}")

    sample_rows = scan[:rows]
    if sample_rows:
        shown = names[:max_cols]
        lines.append(" | ".join(shown))
        for row in sample_rows:
            lines.append(" | ".join(_cell(row[i], max_cell, c) if i < len(row) else "" for i, c in enumerate(shown)))

    return {
        "file": name,
        "path": path_or_dash,
        "rows": total_rows,
        "cols": width,
        "size": _human_size(size),
        "delimiter": delimiter,
        "columns": columns,
        "extra_columns": len(extra),
        "sample_rows": len(sample_rows),
        "scanned_rows": len(scan),
        "truncated": bool(remaining),
        "text": "\n".join(lines) + "\n",
    }


def _encoding(first: bytes) -> str:
    return "utf-16" if first in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"


def cli_args(p: Any) -> None:
    p.add_argument("file", help="CSV/TSV file path or '-' for stdin")
    p.add_argument("-r", "--rows", type=int, default=5, help="Sample rows to render (default: 5)")
    p.add_argument("--max-cols", type=int, default=30, help="Max columns profiled/rendered (default: 30)")
    p.add_argument("--max-cell", type=int, default=40, help="Trim cells to N chars (default: 40)")
    p.add_argument("--json", action="store_true")


def cli_run(args: Any) -> int:
    try:
        res = peek_csv(
            args.file,
            rows=args.rows,
            max_cols=args.max_cols,
            max_cell=args.max_cell,
        )
    except (OSError, ValueError) as exc:
        print(f"bag csv: {exc}", file=sys.stderr)
        return 2
    if str(args.file) != "-":
        args.plain_tokens = Path(args.file).stat().st_size // 4
    if args.json:
        print(json.dumps({k: v for k, v in res.items() if k != "text"}, indent=2))
    else:
        print(res["text"], end="")
    return 0
