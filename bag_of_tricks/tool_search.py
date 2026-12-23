"""Ranked fuzzy keyword search with stemming across CLI & MCP tool index."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .fts_store import fts_is_fresh, query_tools_fts


def stem(word: str) -> str:
    w = word.lower()
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def tokenize(text: str) -> set[str]:
    return {stem(w) for w in re.split(r"[^a-z0-9]+", text.lower()) if w}


def search_tools(
    doc: dict[str, Any],
    terms: list[str],
    *,
    server: str | None = None,
    danger_only: str | None = None,
    limit: int = 10,
    use_fts: bool = False,
    cache_dir: Path | None = None,
) -> list[dict[str, Any]]:
    q_tokens = [stem(t) for t in terms if t.strip()]
    if use_fts and q_tokens and fts_is_fresh(doc, cache_dir):
        # The FTS index holds unstemmed words and matches by prefix, so "movies" must be
        # asked as "movies" or "movie", never as the stem "movy".
        fts_terms: list[str] = []
        for t in terms:
            w = t.strip().lower()
            if not w:
                continue
            fts_terms.append(w)
            if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
                fts_terms.append(w[:-1])
        fts_hits = query_tools_fts(
            fts_terms, server=server, danger_only=danger_only, limit=limit, cache_dir=cache_dir
        )
        if fts_hits:
            return fts_hits
    ranked: list[tuple[int, dict[str, Any]]] = []

    for tool in doc.get("tools", []):
        if server and tool.get("src") != server:
            continue
        if danger_only and danger_only not in (tool.get("danger") or []):
            continue
        if not q_tokens:
            ranked.append((1, tool))
            continue

        name_toks = tokenize(str(tool.get("name", "")))
        desc_toks = tokenize(str(tool.get("description", "")))
        kw_toks = tokenize(str(tool.get("keywords", "")) + " " + str(tool.get("src", "")))
        name_raw = str(tool.get("name", "")).lower()

        score = 0
        matched = 0
        for q in q_tokens:
            s = 0
            if q in name_toks:
                s += 12
            elif q in name_raw:
                s += 8
            if q in desc_toks:
                s += 6
            if q in kw_toks:
                s += 4
            if s:
                matched += 1
                score += s
        if matched == len(q_tokens):
            score += 15
        if score > 0:
            ranked.append((score, tool))

    ranked.sort(key=lambda pair: (-pair[0], pair[1].get("name", "")))
    return [t for _, t in ranked[:limit]]
