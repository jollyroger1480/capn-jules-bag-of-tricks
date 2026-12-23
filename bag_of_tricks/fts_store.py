"""Optional stdlib SQLite FTS5 search accelerator (`search.db`).

Provides sub-millisecond BM25 + prefix lookup across large fleets (500+ projects,
1,000+ tools) without parsing multi-megabyte JSON files on every query.
Falls back seamlessly to pure-Python JSON search if SQLite was built without FTS5.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from .config import get_cache_dir
from .safety import private_dir


def db_path(cache_dir: Path | None = None) -> Path:
    return (cache_dir or get_cache_dir()) / "search.db"


def fts5_available() -> bool:
    try:
        con = sqlite3.connect(":memory:")
        con.execute("CREATE VIRTUAL TABLE _t USING fts5(x)")
        con.close()
        return True
    except sqlite3.Error:
        return False


def _escape_like(val: str) -> str:
    return val.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def fts_is_fresh(doc: dict[str, Any], cache_dir: Path | None = None) -> bool:
    if doc.get("fts5") is not True:
        return False
    p = db_path(cache_dir)
    try:
        return p.is_file() and p.stat().st_mtime >= float(doc.get("updated_at", 0)) - 1.0
    except (OSError, TypeError, ValueError):
        return False


def inspect_fts_db(cache_dir: Path | None = None) -> dict[str, Any]:
    p = db_path(cache_dir)
    if not p.is_file():
        return {"exists": False, "tables": [], "size_kb": 0.0, "mtime": None, "corrupt": False}
    con: sqlite3.Connection | None = None
    try:
        st = p.stat()
        con = sqlite3.connect(str(p))
        tables = sorted(
            r[0]
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('loc_fts', 'tool_fts')"
            ).fetchall()
        )
        return {
            "exists": True,
            "tables": tables,
            "size_kb": round(st.st_size / 1024.0, 1),
            "mtime": st.st_mtime,
            "corrupt": False,
        }
    except (OSError, sqlite3.Error):
        return {"exists": True, "tables": [], "size_kb": 0.0, "mtime": None, "corrupt": True}
    finally:
        if con is not None:
            con.close()


def _fts_query(terms: list[str]) -> str:
    seen: set[str] = set()
    tokens: list[str] = []
    for t in terms:
        for part in re.split(r"[^a-z0-9]+", t.lower()):
            if part and part not in seen:
                seen.add(part)
                tokens.append(part)
    if not tokens:
        return ""
    # Prefix-OR query; BM25 naturally ranks entries matching ALL tokens highest
    return " OR ".join(f'"{t}"*' for t in tokens)


def rebuild_fts(
    locations: list[dict[str, Any]] | None = None,
    tools: list[dict[str, Any]] | None = None,
    *,
    cache_dir: Path | None = None,
) -> bool:
    if not fts5_available():
        return False
    p = db_path(cache_dir)
    private_dir(p.parent)
    con: sqlite3.Connection | None = None
    try:
        con = sqlite3.connect(str(p))
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
        con.execute("PRAGMA journal_mode=WAL")
        if locations is not None:
            con.execute("DROP TABLE IF EXISTS loc_fts")
            con.execute(
                "CREATE VIRTUAL TABLE loc_fts USING fts5("
                "name, tags, desc, path, host UNINDEXED, kind UNINDEXED, raw_json UNINDEXED)"
            )
            con.executemany(
                "INSERT INTO loc_fts VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        str(e.get("name", "")),
                        " ".join(e.get("tags") or []),
                        str(e.get("desc", "")),
                        str(e.get("path", "")),
                        str(e.get("host", "")),
                        str(e.get("kind", "")),
                        json.dumps(e),
                    )
                    for e in locations
                ],
            )
        if tools is not None:
            con.execute("DROP TABLE IF EXISTS tool_fts")
            con.execute(
                "CREATE VIRTUAL TABLE tool_fts USING fts5("
                "name, description, keywords, src UNINDEXED, danger UNINDEXED, raw_json UNINDEXED)"
            )
            con.executemany(
                "INSERT INTO tool_fts VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        str(t.get("name", "")),
                        str(t.get("description", "")),
                        str(t.get("keywords", "")) + " " + str(t.get("src", "")),
                        str(t.get("src", "")),
                        " ".join(t.get("danger") or []),
                        json.dumps(t),
                    )
                    for t in tools
                ],
            )
        con.commit()
        return True
    except (sqlite3.Error, TypeError, ValueError):
        if con is not None:
            try:
                con.rollback()
                if locations is not None:
                    con.execute("DROP TABLE IF EXISTS loc_fts")
                if tools is not None:
                    con.execute("DROP TABLE IF EXISTS tool_fts")
                con.commit()
            except sqlite3.Error:
                pass
        return False
    finally:
        if con is not None:
            con.close()


def query_locations_fts(
    terms: list[str],
    *,
    kind: str | None = None,
    host: str | None = None,
    limit: int = 12,
    cache_dir: Path | None = None,
) -> list[dict[str, Any]] | None:
    p = db_path(cache_dir)
    q = _fts_query(terms)
    if not q or not p.is_file():
        return None
    con: sqlite3.Connection | None = None
    try:
        con = sqlite3.connect(str(p))
        where = ["loc_fts MATCH ?"]
        params: list[Any] = [q]
        if kind:
            where.append("kind = ?")
            params.append(kind)
        if host:
            where.append("host = ?")
            params.append(host)
        params.append(limit)
        sql = (
            f"SELECT raw_json FROM loc_fts WHERE {' AND '.join(where)} "
            "ORDER BY bm25(loc_fts, 10.0, 6.0, 4.0, 2.0) LIMIT ?"
        )
        rows = [json.loads(r[0]) for r in con.execute(sql, params).fetchall()]
        return rows
    except (sqlite3.Error, ValueError):
        return None
    finally:
        if con is not None:
            con.close()


def query_tools_fts(
    terms: list[str],
    *,
    server: str | None = None,
    danger_only: str | None = None,
    limit: int = 10,
    cache_dir: Path | None = None,
) -> list[dict[str, Any]] | None:
    p = db_path(cache_dir)
    q = _fts_query(terms)
    if not q or not p.is_file():
        return None
    con: sqlite3.Connection | None = None
    try:
        con = sqlite3.connect(str(p))
        where = ["tool_fts MATCH ?"]
        params: list[Any] = [q]
        if server:
            where.append("src = ?")
            params.append(server)
        if danger_only:
            where.append("(' ' || danger || ' ') LIKE ? ESCAPE '\\'")
            params.append(f"% {_escape_like(danger_only)} %")
        sql_limit = max(limit * 4, 40) if danger_only else limit
        params.append(sql_limit)
        sql = (
            f"SELECT raw_json FROM tool_fts WHERE {' AND '.join(where)} "
            "ORDER BY bm25(tool_fts, 12.0, 6.0, 4.0) LIMIT ?"
        )
        rows = [json.loads(r[0]) for r in con.execute(sql, params).fetchall()]
        if danger_only:
            rows = [r for r in rows if danger_only in (r.get("danger") or [])][:limit]
        return rows
    except (sqlite3.Error, ValueError):
        return None
    finally:
        if con is not None:
            con.close()
