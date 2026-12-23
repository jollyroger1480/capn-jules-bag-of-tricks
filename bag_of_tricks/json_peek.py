"""Compact JSON schema & table peeker (`bag json`).

Reads JSON from a file path or stdin (`-`), infers a concise structural schema,
reports raw vs peek token savings, and renders arrays of dicts (or top-level
dicts containing a main list of dicts) as a compact pipe-separated table.
"""
from __future__ import annotations

import json
from typing import Any

DEFAULT_ROWS = 3
DEFAULT_MAX_COLS = 8
MAX_CELL_CHARS = 48
COMMON_TABLE_KEYS = ("entries", "tools", "items", "results", "records", "rows", "data")


def _scalar_type(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "bool"
    if isinstance(val, int):
        return "int"
    if isinstance(val, float):
        return "float"
    if isinstance(val, str):
        return "str"
    return type(val).__name__


def infer_schema(val: Any, *, max_keys: int = 12, depth: int = 0, max_depth: int = 4) -> str:
    if depth >= max_depth:
        if isinstance(val, dict):
            return f"object{{{len(val)} keys}}"
        if isinstance(val, list):
            return f"array[{len(val)}]"
        return _scalar_type(val)

    if isinstance(val, dict):
        if not val:
            return "object{}"
        keys = list(val.keys())
        shown = keys[:max_keys]
        parts = [f"{k}: {infer_schema(val[k], max_keys=max_keys, depth=depth + 1, max_depth=max_depth)}" for k in shown]
        if len(keys) > max_keys:
            parts.append(f"+{len(keys) - max_keys} more")
        return "object{" + ", ".join(parts) + "}"

    if isinstance(val, list):
        n = len(val)
        if n == 0:
            return "array[0]"
        sample = val[:10]
        if all(isinstance(x, dict) for x in sample):
            merged: dict[str, list[str]] = {}
            for item in sample:
                for k, v in item.items():
                    t = infer_schema(v, max_keys=max_keys, depth=depth + 1, max_depth=max_depth)
                    opts = merged.setdefault(k, [])
                    if t not in opts and len(opts) < 3:
                        opts.append(t)
            keys = list(merged.keys())
            parts = [f"{k}: {'|'.join(merged[k])}" for k in keys[:max_keys]]
            if len(keys) > max_keys:
                parts.append(f"+{len(keys) - max_keys} more")
            return f"array[{n}]<object{{{', '.join(parts)}}}>"
        types: list[str] = []
        for item in sample:
            t = infer_schema(item, max_keys=max_keys, depth=depth + 1, max_depth=max_depth)
            if t not in types:
                types.append(t)
            if len(types) >= 3:
                break
        return f"array[{n}]<{'|'.join(types)}>"

    return _scalar_type(val)


def _find_table(data: Any) -> tuple[str | None, list[dict[str, Any]] | None]:
    if isinstance(data, list) and data and all(isinstance(x, dict) for x in data):
        return None, data
    if isinstance(data, dict):
        for key in COMMON_TABLE_KEYS:
            val = data.get(key)
            if isinstance(val, list) and val and all(isinstance(x, dict) for x in val):
                return key, val
        best_key: str | None = None
        best_list: list[dict[str, Any]] | None = None
        for key, val in data.items():
            if isinstance(val, list) and val and all(isinstance(x, dict) for x in val):
                if best_list is None or len(val) > len(best_list):
                    best_key = key
                    best_list = val
        return best_key, best_list
    return None, None


def _fmt_cell(val: Any, max_len: int = MAX_CELL_CHARS) -> str:
    if val is None:
        s = ""
    elif isinstance(val, (dict, list)):
        s = json.dumps(val, separators=(",", ":"), ensure_ascii=False)
    else:
        s = str(val)
    s = " ".join(s.replace("|", "/").split())
    if max_len <= 0:
        return ""
    if len(s) > max_len:
        if max_len <= 3:
            return s[:max_len]
        s = s[: max_len - 3].rstrip() + "..."
    return s


def _render_table(rows_data: list[dict[str, Any]], *, rows: int, max_cols: int) -> tuple[list[str], list[str], int]:
    all_cols: list[str] = []
    for item in rows_data[: max(rows, 10)]:
        for k in item.keys():
            if k not in all_cols:
                all_cols.append(k)
    if not all_cols:
        return [], [], 0
    extra_cols = max(0, len(all_cols) - max_cols)
    cols = all_cols[:max_cols]
    out: list[str] = []
    header_cols = [" ".join(str(c).replace("|", "/").split()) for c in cols]
    header = " | ".join(header_cols)
    if extra_cols:
        header += f" | (+{extra_cols} cols)"
    out.append(header)
    sep = " | ".join("---" for _ in cols)
    if extra_cols:
        sep += " | ---"
    out.append(sep)
    for item in rows_data[:rows]:
        cells = [_fmt_cell(item.get(c)) for c in cols]
        if extra_cols:
            cells.append("...")
        out.append(" | ".join(cells))
    return out, cols, extra_cols


def peek_json(raw_text: str, *, rows: int = DEFAULT_ROWS, max_cols: int = DEFAULT_MAX_COLS) -> dict[str, Any]:
    data = json.loads(raw_text)
    schema = infer_schema(data, max_keys=max(4, max_cols))
    table_key, table_rows = _find_table(data)
    raw_tokens = max(1, (len(raw_text) + 3) // 4) if raw_text else 0

    lines: list[str] = [f"Schema: {schema}"]
    cols: list[str] = []
    extra_cols = 0
    shown_rows = 0

    if table_rows is not None:
        total_rows = len(table_rows)
        shown_rows = min(max(0, rows), total_rows)
        label = f"{table_key} ({shown_rows}/{total_rows} rows)" if table_key else f"rows ({shown_rows}/{total_rows})"
        lines.append(f"Table: {label}")
        if shown_rows > 0:
            t_lines, cols, extra_cols = _render_table(table_rows, rows=shown_rows, max_cols=max(1, max_cols))
            lines.extend(t_lines)
    else:
        preview = _fmt_cell(data, max_len=240)
        lines.append(f"Preview: {preview}")

    body = "\n".join(lines) + "\n"
    peek_tokens = max(1, (len(body) + 3) // 4)
    saved_pct = round(max(0.0, (1.0 - peek_tokens / max(1, raw_tokens)) * 100.0), 1)
    header = f"# bag json: {raw_tokens:,} -> {peek_tokens:,} tokens ({saved_pct}% saved)\n"
    full_text = header + body

    return {
        "schema": schema,
        "table_key": table_key,
        "rows_total": len(table_rows) if table_rows is not None else 0,
        "rows_shown": shown_rows,
        "columns": cols,
        "extra_columns": extra_cols,
        "raw_tokens": raw_tokens,
        "peek_tokens": peek_tokens,
        "saved_pct": saved_pct,
        "text": full_text,
    }
