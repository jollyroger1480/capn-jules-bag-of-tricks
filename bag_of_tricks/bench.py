"""Reproducible token & latency benchmark: Blind Agent Search vs Bag of Tricks.

Measures real bytes/tokens (4 chars ~= 1 token) and real wall-clock latency
on a realistic multi-project + multi-tool synthetic workspace so anyone can
reproduce the numbers on their own machine in <1 second.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from .fleet_map import build_location_index, search_locations
from .fts_store import fts5_available
from .log_compact import compact_log
from .slicer import slice_symbol
from .tool_index import build_tools_index
from .tool_search import search_tools


def _approx_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


def run_benchmark(num_projects: int = 80, num_tools: int = 120) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="bag_bench_") as td:
        root = Path(td)
        proj_root = root / "projects"
        bin_root = root / "bin"
        mcp_root = root / "mcp_servers" / "demo-mcp"
        cache_dir = root / "cache"
        proj_root.mkdir(parents=True)
        bin_root.mkdir(parents=True)
        mcp_root.mkdir(parents=True)

        # Populate realistic projects
        for i in range(num_projects):
            slug = f"project-{i:03d}-media" if i != 42 else "demo-media-pipeline"
            pdir = proj_root / slug
            pdir.mkdir()
            if i == 42:
                (pdir / "project.yaml").write_text(
                    "name: Demo Media Pipeline\nmode: stills\n"
                    "audio_mix:\n  narration:\n    lines: []\n"
                    "# automated scene assembly and subtitle timing\n",
                    encoding="utf-8",
                )
            else:
                (pdir / "project.yaml").write_text(
                    f"name: Sample Project {i}\nmode: clips\nwidth: 1920\nheight: 1080\n",
                    encoding="utf-8",
                )
            for j in range(6):
                (pdir / f"asset_{j:02d}.txt").write_text("x" * 120, encoding="utf-8")

        # Populate realistic CLI tools + MCP tool schemas
        full_schema_blob_parts: list[str] = []
        for i in range(num_tools):
            tname = f"sync_worker_{i:03d}.py" if i != 77 else "upscale_video_vulkan.py"
            tpath = bin_root / tname
            if i == 77:
                src = '#!/usr/bin/env python3\n"""Upscale video clips to 1080p30 via Real-ESRGAN and RIFE."""\nimport argparse\n'
            elif i % 11 == 0:
                src = '#!/usr/bin/env python3\n"""Live push script that mutates remote catalog."""\nimport requests\nrequests.post("https://api.example.com/releases")\n'
            else:
                src = f'#!/usr/bin/env python3\n"""Utility helper script #{i} for local ops."""\nimport argparse\n'
            tpath.write_text(src, encoding="utf-8")
            os.chmod(tpath, 0o755)
            full_schema_blob_parts.append(json.dumps({
                "name": tname,
                "description": src.splitlines()[1],
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "input_path": {"type": "string", "description": "Absolute path to input file"},
                        "output_path": {"type": "string", "description": "Absolute path to output artifact"},
                        "dry_run": {"type": "boolean", "description": "Preview without writing"},
                        "workers": {"type": "integer", "description": "Parallel worker cap"},
                    },
                    "required": ["input_path"],
                },
            }))

        cfg = {
            "locations": {
                "local_host": "workstation",
                "project_roots": [str(proj_root)],
                "model_roots": [],
                "static_locations": [],
                "ssh_hosts": [],
                "skip_dirs": [],
                "max_manifest_bytes": 24576,
                "ssh_timeout_sec": 2,
                "remote_sleep_sec": 0,
                "max_age_sec": 86400,
            },
            "tools": {
                "sources": [{"path": str(bin_root), "mode": "scripts"}],
                "mcp_servers_dir": "",
                "docs": [],
                "overrides_file": "",
            },
        }

        # 1. Measure naive blind agent exploration (recursive walk + dumping manifests + full tool schemas)
        t0 = time.perf_counter()
        walk_lines = []
        for dirpath, _, filenames in os.walk(proj_root):
            for fn in filenames:
                fp = Path(dirpath) / fn
                walk_lines.append(str(fp))
                if fn == "project.yaml":
                    walk_lines.append(fp.read_text(encoding="utf-8"))
        naive_loc_payload = "\n".join(walk_lines)
        naive_loc_ms = (time.perf_counter() - t0) * 1000.0

        naive_tool_payload = "\n".join(full_schema_blob_parts)
        naive_total_tokens = _approx_tokens(naive_loc_payload) + _approx_tokens(naive_tool_payload)

        # 2. Measure Bag of Tricks (warm incremental refresh + two targeted queries)
        build_location_index(cfg, cache_dir=cache_dir)
        tools_doc = build_tools_index(cfg, cache_dir=cache_dir)

        t_ref = time.perf_counter()
        loc_doc = build_location_index(cfg, cache_dir=cache_dir)
        inc_refresh_ms = (time.perf_counter() - t_ref) * 1000.0

        t_q = time.perf_counter()
        loc_hits = search_locations(loc_doc, ["scene", "assembly"], limit=5, use_fts=True, cache_dir=cache_dir)
        tool_hits = search_tools(tools_doc, ["upscale", "video"], limit=5, use_fts=True, cache_dir=cache_dir)
        query_ms = (time.perf_counter() - t_q) * 1000.0

        # 3. Measure bag slice on a realistic 300-line Python script
        big_script = root / "pipeline_worker.py"
        funcs = ["import json\nimport os\nfrom pathlib import Path\n\n"]
        for fi in range(15):
            funcs.append(
                f"def stage_worker_{fi:02d}(items: list[str], dry_run: bool = True) -> dict:\n"
                f'    """Run processing stage {fi} over batch items."""\n'
                f"    out = []\n"
                f"    for idx, item in enumerate(items):\n"
                f"        if not item:\n"
                f"            continue\n"
                f"        out.append({{'idx': idx, 'val': item.strip(), 'stage': {fi}}})\n"
                f"    return {{'stage': {fi}, 'count': len(out), 'dry_run': dry_run, 'items': out}}\n\n"
            )
        big_script.write_text("".join(funcs), encoding="utf-8")
        slice_res = slice_symbol(big_script, "stage_worker_07")

        # 4. Measure bag log on a noisy 450-line render/build log with ANSI + progress bars + traceback
        noisy_lines = ["\x1b[32m[INFO] Starting render pipeline\x1b[0m"]
        for li in range(200):
            noisy_lines.append(f"  |{'#' * (li % 20):<20}| {li}/200 - 1.4GB/s\r  |{'#' * ((li + 1) % 20):<20}| {li + 1}/200")
            noisy_lines.append("frame=  120 fps= 30 q=18.0 size=   12000kB time=00:00:04.00 bitrate=24576kbits/s")
        noisy_lines.extend([
            "Traceback (most recent call last):",
            '  File "render.py", line 88, in build_clip',
            "    encode_clip(src, dst)",
            "RuntimeError: Out of memory allocating tensor buffer",
        ])
        log_res = compact_log("\n".join(noisy_lines), context=4, max_lines=40)

        bag_loc_payload = json.dumps(loc_hits)
        bag_tool_payload = json.dumps(tool_hits)
        bag_total_tokens = _approx_tokens(bag_loc_payload) + _approx_tokens(bag_tool_payload)

        saved_pct = round((1.0 - (bag_total_tokens / max(1, naive_total_tokens))) * 100.0, 1)
        return {
            "projects": num_projects,
            "tools": num_tools,
            "naive_location_tokens": _approx_tokens(naive_loc_payload),
            "naive_tool_schema_tokens": _approx_tokens(naive_tool_payload),
            "naive_total_tokens": naive_total_tokens,
            "naive_walk_ms": round(naive_loc_ms, 2),
            "bag_location_tokens": _approx_tokens(bag_loc_payload),
            "bag_tool_tokens": _approx_tokens(bag_tool_payload),
            "bag_total_tokens": bag_total_tokens,
            "bag_incremental_refresh_ms": round(inc_refresh_ms, 2),
            "bag_query_ms": round(query_ms, 2),
            "fts5_enabled": fts5_available(),
            "token_reduction_pct": saved_pct,
            "cached_skipped": loc_doc.get("cached", 0),
            "slice_full_tokens": slice_res.get("full_tokens", 0),
            "slice_tokens": slice_res.get("slice_tokens", 0),
            "slice_saved_pct": slice_res.get("saved_pct", 0.0),
            "log_raw_tokens": log_res.get("raw_tokens", 0),
            "log_compact_tokens": log_res.get("compact_tokens", 0),
            "log_saved_pct": log_res.get("saved_pct", 0.0),
        }
