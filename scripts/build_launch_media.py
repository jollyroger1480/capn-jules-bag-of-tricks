#!/usr/bin/env python3
"""Build crisp editorial infographics + ~60s 1080p@30fps launch film for Cap'n Jules' Bag of Tricks v2.1.

Zero paid APIs, CPU-only:
  - Editorial cards (1600x900) rendered natively with Pillow (zero AI text gibberish)
  - Voiceover rendered locally with Kokoro neural TTS (CPU, HIP/CUDA hidden)
  - Subtle cinematic SFX & room tone mixed to -14.0 LUFS / -2.0 dBTP via FFmpeg
  - Video encoded to 1920x1080@30fps CFR H.264 High@L4.1 BT.709 +faststart + embedded English SRT
"""
from __future__ import annotations

import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter, ImageFont

REPO = Path(__file__).resolve().parent.parent
MEDIA = REPO / "media"
MEDIA.mkdir(parents=True, exist_ok=True)
SFX_DIR = Path(os.environ["BAG_SFX_DIR"]) if os.environ.get("BAG_SFX_DIR") else None

FONT_BOLD = os.environ.get("BAG_FONT_BOLD") or "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_REG = os.environ.get("BAG_FONT_REG") or "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_MONO = os.environ.get("BAG_FONT_MONO") or "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
FONT_MONO_REG = os.environ.get("BAG_FONT_MONO_REG") or "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"

# Palette: Deep Obsidian + Pirate Brass Gold + Electric Cyan + Alert Crimson
BG_TOP = (9, 12, 18)
BG_BOT = (15, 20, 30)
CARD_BG = (19, 25, 36)
CARD_BORDER = (46, 58, 78)
GOLD = (245, 194, 78)
GOLD_SOFT = (186, 144, 58)
CYAN = (74, 210, 255)
RED = (242, 78, 86)
GREEN = (74, 222, 142)
WHITE = (244, 247, 252)
MUTED = (152, 165, 186)


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    if os.path.exists(path):
        return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def make_bg(w: int, h: int) -> Image.Image:
    im = Image.new("RGB", (w, h), BG_TOP)
    draw = ImageDraw.Draw(im)
    for y in range(h):
        t = y / max(1, h - 1)
        c = tuple(int(BG_TOP[i] + (BG_BOT[i] - BG_TOP[i]) * t) for i in range(3))
        draw.line([(0, y), (w, y)], fill=c)
    grid_c = (24, 31, 45)
    for x in range(0, w, 64):
        draw.line([(x, 0), (x, h)], fill=grid_c, width=1)
    for y in range(0, h, 64):
        draw.line([(0, y), (w, y)], fill=grid_c, width=1)
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([w - 520, -220, w + 180, 420], fill=(245, 194, 78, 28))
    gd.ellipse([-220, h - 420, 460, h + 180], fill=(74, 210, 255, 20))
    glow = glow.filter(ImageFilter.GaussianBlur(70))
    return Image.alpha_composite(im.convert("RGBA"), glow).convert("RGB")


def rrect(draw: ImageDraw.ImageDraw, xy, radius: int, fill, outline=None, width=2):
    draw.rounded_rectangle(xy, radius=radius, fill=fill, outline=outline, width=width)


def draw_centered_in(d: ImageDraw.ImageDraw, text: str, x0: int, x1: int, y: int, fnt, fill) -> None:
    bb = d.textbbox((0, 0), text, font=fnt)
    tw = bb[2] - bb[0]
    d.text((x0 + (x1 - x0 - tw) // 2, y), text, font=fnt, fill=fill)


def build_benchmark_card() -> Path:
    W, H = 1600, 900
    im = make_bg(W, H)
    d = ImageDraw.Draw(im)

    # Header
    d.text((80, 40), "CAP'N JULES' BAG OF TRICKS  //  v2.1 LOCAL BENCHMARK", font=font(FONT_MONO, 21), fill=GOLD)
    d.text((80, 74), "99.5% Fewer Tokens Before Line 1 of Code", font=font(FONT_BOLD, 50), fill=WHITE)
    d.text(
        (80, 138),
        "Reproducible: ./bin/bag bench --projects 100 --tools 150   |   Python 3.9+ stdlib   |   Zero pip deps",
        font=font(FONT_MONO_REG, 20),
        fill=MUTED,
    )

    # Left card: BEFORE
    rrect(d, [80, 190, 770, 548], 20, CARD_BG, outline=(110, 42, 48), width=2)
    d.text((112, 214), "BEFORE: BLIND AGENT SEARCH", font=font(FONT_MONO, 21), fill=RED)
    d.text((112, 250), "32,106", font=font(FONT_BOLD, 74), fill=RED)
    d.text((412, 288), "tokens / turn", font=font(FONT_REG, 24), fill=MUTED)

    rrect(d, [112, 348, 738, 392], 10, (36, 42, 56))
    rrect(d, [112, 348, 376, 392], 10, (220, 72, 82))
    rrect(d, [380, 348, 738, 392], 10, (176, 52, 68))
    d.text((126, 360), "Manifests: 13,663", font=font(FONT_MONO, 16), fill=WHITE)
    d.text((394, 360), "MCP + CLI Schemas: 18,443", font=font(FONT_MONO, 16), fill=WHITE)

    bullets_before = [
        "Runs find / ls / ssh sweeps every new session",
        "Dumps 150 tool schemas into prompt context",
        "Probing script.py -h triggers live mutations",
        "Raw diffs, JSON blobs, and ANSI logs fill context",
    ]
    for idx, b in enumerate(bullets_before):
        y = 412 + idx * 31
        d.text((112, y), "x", font=font(FONT_MONO, 19), fill=RED)
        d.text((140, y), b, font=font(FONT_REG, 19), fill=MUTED)

    # Right card: AFTER
    rrect(d, [830, 190, 1520, 548], 20, CARD_BG, outline=(62, 152, 112), width=2)
    d.text((862, 214), "AFTER: bag find + bag tool", font=font(FONT_MONO, 21), fill=GREEN)
    d.text((862, 250), "151", font=font(FONT_BOLD, 74), fill=GREEN)
    d.text((1026, 288), "tokens  (99.5% saved)", font=font(FONT_BOLD, 24), fill=GOLD)

    rrect(d, [862, 348, 1488, 392], 10, (32, 40, 52))
    rrect(d, [862, 348, 878, 392], 6, GREEN)
    d.text((892, 360), "151 tok (0.47% of original)  |  1.07 ms FTS5", font=font(FONT_MONO, 16), fill=WHITE)

    bullets_after = [
        "bag find: FTS5 + mtime cache (1.07 ms lookup)",
        "bag tool: static AST danger flags (never runs -h)",
        "bag ctx: ~400-tok cold-start pack for any repo",
        "bag refresh: 0.19s over SSH, 4:15 AM timer",
    ]
    for idx, b in enumerate(bullets_after):
        y = 412 + idx * 31
        d.text((862, y), "+", font=font(FONT_MONO, 20), fill=GREEN)
        d.text((892, y), b, font=font(FONT_REG, 19), fill=WHITE)

    # v2.1 Measured Savings Row (4 cards)
    suite = [
        ("find + tool", "99.5% saved", "32,106 -> 151 tok", "1.07 ms SQLite FTS5", GREEN),
        ("diff (AST)", "98.9% saved", "23,779 -> ~266 tok", "symbol-mapped budget", GOLD),
        ("log (compact)", "99.4% saved", "7,845 -> 48 tok", "ANSI / \\r / err windows", CYAN),
        ("slice (AST)", "89.4% saved", "1,359 -> 144 tok", "1 symbol + imports", GREEN),
    ]
    sx = 80
    cw = 342
    for title, metric, detail1, detail2, col in suite:
        rrect(d, [sx, 574, sx + cw, 718], 16, CARD_BG, outline=col, width=2)
        d.text((sx + 20, 590), title, font=font(FONT_MONO, 19), fill=col)
        d.text((sx + 20, 620), metric, font=font(FONT_BOLD, 30), fill=WHITE)
        d.text((sx + 20, 662), detail1, font=font(FONT_MONO, 15), fill=WHITE)
        d.text((sx + 20, 686), detail2, font=font(FONT_MONO_REG, 14), fill=MUTED)
        sx += cw + 24

    # Footer strip (two clean lines)
    rrect(d, [80, 742, 1520, 846], 14, (14, 19, 28), outline=CARD_BORDER, width=1)
    d.text(
        (110, 760),
        "OPTIONAL CLIs:  ast-grep (AST) · difft (diffs) · scc (stats)   |   bag json -89.1%   |   bag guard PEP-446 flock",
        font=font(FONT_MONO, 16),
        fill=CYAN,
    )
    d.text(
        (110, 796),
        "17 cmds: find tool ctx map slice diff json log ports media guard fleet scrub hooks doctor refresh bench  |  MIT",
        font=font(FONT_MONO, 16),
        fill=GOLD,
    )

    out = MEDIA / "benchmark_token_savings.png"
    im.save(out, quality=95)
    print("WROTE:", out)
    return out


def build_architecture_card() -> Path:
    W, H = 1600, 900
    im = make_bg(W, H)
    d = ImageDraw.Draw(im)

    d.text((80, 38), "CAP'N JULES' BAG OF TRICKS  //  v2.1 ARCHITECTURE & AGENT SKILLS", font=font(FONT_MONO, 21), fill=CYAN)
    d.text((80, 72), "Build the Map Once. Wire Every Agent in One File.", font=font(FONT_BOLD, 44), fill=WHITE)

    # Box 1: Location Index
    rrect(d, [80, 144, 770, 440], 18, CARD_BG, outline=CYAN, width=2)
    d.text((110, 166), "1. FLEET LOCATION CACHE", font=font(FONT_MONO, 22), fill=CYAN)
    d.text((110, 198), "locations.json  +  search.db (loc_fts)", font=font(FONT_MONO_REG, 18), fill=GOLD)
    loc_lines = [
        "• Local project roots, model dirs & static paths",
        "• Optional SSH hosts via ionice -c 3 nice -n 19",
        "• Incremental (dir_mtime, manifest_mtime) skip",
        "• SQLite FTS5 BM25 + prefix lookup (1.07 ms)",
        "• ./install.sh --systemd -> 4:15 AM (CPUQuota=15%)",
    ]
    for i, ln in enumerate(loc_lines):
        d.text((110, 240 + i * 36), ln, font=font(FONT_REG, 20), fill=WHITE)

    # Box 2: Tool Index
    rrect(d, [830, 144, 1520, 440], 18, CARD_BG, outline=GOLD, width=2)
    d.text((860, 166), "2. STATIC CLI + MCP TOOL CACHE", font=font(FONT_MONO, 22), fill=GOLD)
    d.text((860, 198), "tools.json  +  search.db (tool_fts)", font=font(FONT_MONO_REG, 18), fill=CYAN)
    tool_lines = [
        "• Indexes ~/bin, ~/scripts, ~/.local/bin, MCP dirs",
        "• Python AST + regex ONLY (never executes -h)",
        "• Exact danger-token filters + SQLite FTS5",
        "• Automatic static danger tags on every hit:",
    ]
    for i, ln in enumerate(tool_lines):
        d.text((860, 240 + i * 36), ln, font=font(FONT_REG, 20), fill=WHITE)

    pills = [("[runs-on-h]", RED), ("[paid-api]", GOLD), ("[live-write]", RED), ("[desktop-control]", CYAN)]
    px = 860
    pf = font(FONT_MONO, 14)
    for label, col in pills:
        bb = d.textbbox((0, 0), label, font=pf)
        bw = (bb[2] - bb[0]) + 20
        rrect(d, [px, 386, px + bw, 420], 8, (28, 34, 48), outline=col, width=2)
        d.text((px + 10, 395), label, font=pf, fill=col)
        px += bw + 10

    # Arrows down to v2.1 suite
    d.line([(425, 440), (425, 470)], fill=CYAN, width=4)
    d.polygon([(413, 462), (437, 462), (425, 478)], fill=CYAN)
    d.line([(1175, 440), (1175, 470)], fill=GOLD, width=4)
    d.polygon([(1163, 462), (1187, 462), (1175, 478)], fill=GOLD)

    # Unified v2.1 3-Pillar CLI Box
    rrect(d, [80, 482, 1520, 738], 18, (16, 23, 35), outline=GREEN, width=2)
    d.text(
        (110, 498),
        "ONE CLI FOR EVERY AI AGENT  —  v2.1 TOOLKIT (3 PILLARS, 17 COMMANDS)  +  OPTIONAL: ast-grep · difft · scc",
        font=font(FONT_MONO, 18),
        fill=GREEN,
    )

    rows = [
        (
            "P1 DISCOVERY",
            CYAN,
            [
                ("find", "1.07 ms FTS5", CYAN),
                ("tool", "AST danger flags", GOLD),
                ("ctx", "~400-tok start", CYAN),
                ("refresh", "mtime + SSH", GREEN),
                ("bench", "verify your rig", GREEN),
            ],
        ),
        (
            "P2 CODE/LOGS",
            GREEN,
            [
                ("map", "AST codemap", CYAN),
                ("slice", "89.4% AST cut", GREEN),
                ("diff", "98.9% budget cut", GOLD),
                ("log", "99.4% err window", CYAN),
                ("json", "schema peek", GREEN),
            ],
        ),
        (
            "P3 FLEET/OPS",
            GOLD,
            [
                ("guard", "flock mutex", GOLD),
                ("fleet", "load picker", CYAN),
                ("scrub", "secret scan", RED),
                ("hooks", "git gates", GOLD),
                ("doctor", "index check", GREEN),
                ("ports", "TCP + GPU", CYAN),
                ("media", "H.264 card", GOLD),
            ],
        ),
    ]

    for r_idx, (r_label, r_col, items) in enumerate(rows):
        cy = 536 + r_idx * 64
        d.text((110, cy + 16), r_label, font=font(FONT_MONO, 15), fill=r_col)
        x_start = 264
        avail = 1492 - x_start
        gap = 12
        n = len(items)
        bw = (avail - gap * (n - 1)) // n
        f_cmd = font(FONT_MONO, 17 if n <= 5 else 16)
        f_desc = font(FONT_MONO_REG, 13 if n <= 5 else 12)
        for j, (cname, cdesc, col) in enumerate(items):
            bx = x_start + j * (bw + gap)
            rrect(d, [bx, cy, bx + bw, cy + 52], 10, (24, 32, 46), outline=col, width=2)
            d.text((bx + 12, cy + 7), cname, font=f_cmd, fill=col)
            d.text((bx + 12, cy + 30), cdesc, font=f_desc, fill=MUTED)

    # Agent skills & snippet bar
    d.text(
        (80, 756),
        "DROP-IN: AGENTS_SNIPPET.md + SKILL  |  OPTIONAL CLIs: ast-grep · difft · scc  |  PY 3.9+ STDLIB  |  MIT",
        font=font(FONT_MONO, 16),
        fill=GOLD,
    )
    agents = ["Claude Code", "Antigravity", "Cursor", "Codex", "Grok", "Hermes"]
    ax = 80
    aw = 224
    agap = 19
    f_ag = font(FONT_BOLD, 23)
    for ag in agents:
        rrect(d, [ax, 788, ax + aw, 846], 12, CARD_BG, outline=CARD_BORDER, width=2)
        draw_centered_in(d, ag, ax, ax + aw, 804, f_ag, WHITE)
        ax += aw + agap

    out = MEDIA / "architecture_two_index.png"
    im.save(out, quality=95)
    print("WROTE:", out)
    return out


def ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


def synth_voiceover(vo_wav: Path, srt_path: Path) -> tuple[float, list[tuple[float, float, Path, str]]]:
    """Synthesize ~58-65s narration using local Kokoro neural TTS (strictly CPU-only)."""
    # Pairs of (tts_text, subtitle_text) so pronunciation stays crisp and SRT stays exact.
    lines = [
        (
            "Your AI agent burns thirty-two thousand tokens finding folders, loading tool schemas, reading whole scripts, and parsing messy logs.",
            "Your AI agent burns 32,106 tokens finding folders, loading tool schemas, reading whole scripts, and parsing messy logs.",
        ),
        (
            "Find, tool, and context run SQLite F T S 5 in one point zero seven milliseconds, stamp danger flags, and leave one fifty-one tokens.",
            "bag find, tool, and ctx run SQLite FTS5 in 1.07 ms, stamp danger flags, and leave 151 tokens.",
        ),
        (
            "Map, slice, diff, log, and JSON trim bloat fast. Eighty-nine percent off slices, ninety-eight point nine off diffs, ninety-nine point four off logs.",
            "bag map, slice, diff, log, and json trim bloat fast: 89.4% off slices, 98.9% off diffs, 99.4% off logs.",
        ),
        (
            "Guard locks GPU and CPU jobs with flock. Fleet picks quiet boxes. Scrub, hooks, doctor, ports, and media catch leaks and bad video encodes.",
            "bag guard locks GPU and CPU jobs with flock. fleet picks quiet boxes. scrub, hooks, doctor, ports, and media catch leaks and bad video encodes.",
        ),
        (
            "Drop the snippet and skill into Claude Code, Antigravity, Cursor, Codex, Grok, or Hermes. One rule keeps sessions lean.",
            "Drop AGENTS_SNIPPET.md and the agent skill into Claude Code, Antigravity, Cursor, Codex, Grok, or Hermes. One rule keeps sessions lean.",
        ),
        (
            "Zero pip installs, Python three-nine stdlib, M I T licensed. Run install dash dash systemd for the four-fifteen timer, then bag bench.",
            "Zero pip installs, Python 3.9+ stdlib, MIT licensed. Run ./install.sh --systemd for the 4:15 AM timer, then bag bench.",
        ),
    ]

    speed = 1.22
    tmp_dir = Path(tempfile.mkdtemp(prefix="bag_vo_"))
    cpu_env = dict(os.environ)
    cpu_env["CUDA_VISIBLE_DEVICES"] = ""
    cpu_env["HIP_VISIBLE_DEVICES"] = ""
    cpu_env["ROCR_VISIBLE_DEVICES"] = ""

    # Try single-process Kokoro KPipeline on CPU first (loads model once).
    wav_paths = [tmp_dir / f"line_{i:02d}.wav" for i in range(len(lines))]
    tts_texts = [t for t, _ in lines]
    batch_script = f"""
import soundfile as sf, numpy as np
from kokoro import KPipeline
pipe = KPipeline(lang_code='a', device='cpu')
texts = {tts_texts!r}
paths = {[str(p) for p in wav_paths]!r}
for text, out_path in zip(texts, paths):
    segs = [audio for _, _, audio in pipe(text, voice='am_michael', speed={speed!r})]
    sf.write(out_path, np.concatenate(segs), 24000)
"""
    rendered_ok = False
    py_candidates = []
    if os.environ.get("BAG_TTS_PYTHON"):
        py_candidates.append(os.environ["BAG_TTS_PYTHON"])
    py_candidates.extend([sys.executable, "python3"])
    for py_bin in py_candidates:
        if py_bin != "python3" and not Path(py_bin).exists():
            continue
        r = subprocess.run([py_bin, "-c", batch_script], env=cpu_env, capture_output=True, text=True)
        if r.returncode == 0 and all(p.exists() and p.stat().st_size > 1000 for p in wav_paths):
            rendered_ok = True
            break

    if not rendered_ok:
        kokoro_bin = shutil.which("kokoro") or str(Path.home() / ".local/bin/kokoro")
        for (tts_text, _), raw_wav in zip(lines, wav_paths):
            cmd = [kokoro_bin, "-m", "am_michael", "-s", str(speed), "-t", tts_text, "-o", str(raw_wav)]
            subprocess.run(cmd, env=cpu_env, check=True)

    chunks: list[tuple[float, float, Path, str]] = []
    cur_t = 0.40
    gap = 0.30
    for raw_wav, (_tts_text, sub_text) in zip(wav_paths, lines):
        dur = float(
            subprocess.check_output(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nk=1:nw=1", str(raw_wav)],
                text=True,
            ).strip()
        )
        chunks.append((cur_t, cur_t + dur, raw_wav, sub_text))
        cur_t += dur + gap

    total_dur = max(55.0, cur_t + 1.6)

    # Write SRT subtitles
    def fmt_ts(s: float) -> str:
        ms = int(round((s - int(s)) * 1000))
        if ms == 1000:
            s += 1.0
            ms = 0
        h, rem = divmod(int(s), 3600)
        m, sec = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{sec:02d},{ms:03d}"

    srt_lines = []
    for i, (st, en, _, text) in enumerate(chunks, 1):
        srt_lines.append(f"{i}\n{fmt_ts(st)} --> {fmt_ts(en)}\n{text}\n")
    srt_path.write_text("\n".join(srt_lines), encoding="utf-8")

    # Mix voiceover + subtle dark cinematic hum + impacts + pink room tone
    # Audio loudness: loudnorm=I=-14.0:TP=-2.0:LRA=7,alimiter=limit=-2.0dB:level=disabled
    argv = ["ffmpeg", "-y", "-v", "error"]
    graph = []
    vo_labels = []
    for i, (st, _, wav, _) in enumerate(chunks):
        argv += ["-i", str(wav)]
        ms = int(round(st * 1000))
        graph.append(
            f"[{i}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"highpass=f=80,adelay={ms}:all=1[v{i}]"
        )
        vo_labels.append(f"[v{i}]")

    idx = len(chunks)
    extra_labels = []
    if SFX_DIR is not None:
        bed_path = SFX_DIR / "mixkit/cinematic/mixkit-1177-deep-cinematic-wind-hum.wav"
        hit_path = SFX_DIR / "mixkit/cinematic/mixkit-1286-cinematic-impact-thunder.wav"
        glitch_path = SFX_DIR / "mixkit/cinematic/mixkit-1022-cinematic-sci-fi-glitch.wav"

        if bed_path.exists():
            argv += ["-stream_loop", "-1", "-i", str(bed_path)]
            graph.append(
                f"[{idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"atrim=0:{total_dur:.2f},afade=t=in:st=0:d=1.2,afade=t=out:st={total_dur - 2.0:.2f}:d=2.0,volume=-18dB[bed]"
            )
            extra_labels.append("[bed]")
            idx += 1
        if hit_path.exists():
            for h_t in (chunks[1][0], chunks[5][0]):
                argv += ["-i", str(hit_path)]
                ms = int(round(max(0.0, h_t - 0.15) * 1000))
                graph.append(
                    f"[{idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"atrim=0:2.5,afade=t=out:st=1.6:d=0.9,volume=-15dB,adelay={ms}:all=1[h{idx}]"
                )
                extra_labels.append(f"[h{idx}]")
                idx += 1
        if glitch_path.exists():
            argv += ["-i", str(glitch_path)]
            ms = int(round(chunks[2][0] * 1000))
            graph.append(
                f"[{idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"atrim=0:1.6,afade=t=out:st=0.9:d=0.7,volume=-17dB,adelay={ms}:all=1[g{idx}]"
            )
            extra_labels.append(f"[g{idx}]")
            idx += 1

    graph.append(
        f"anoisesrc=color=pink:sample_rate=48000:duration={total_dur:.2f},"
        f"highpass=f=40,lowpass=f=420,volume=-46dB,aformat=sample_fmts=fltp:channel_layouts=stereo[rtone]"
    )
    extra_labels.append("[rtone]")

    graph.append(f"{''.join(vo_labels)}amix=inputs={len(vo_labels)}:normalize=0:dropout_transition=0,volume=2.0dB[vo]")
    all_mix = ["[vo]"] + extra_labels
    graph.append(
        f"{''.join(all_mix)}amix=inputs={len(all_mix)}:normalize=0:dropout_transition=0,"
        f"atrim=0:{total_dur:.2f},"
        f"loudnorm=I=-14.0:TP=-2.0:LRA=7,"
        f"alimiter=limit=-2.0dB:level=disabled[out]"
    )
    argv += ["-filter_complex", ";".join(graph), "-map", "[out]", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(vo_wav)]
    subprocess.run(argv, check=True)
    shutil.rmtree(tmp_dir, ignore_errors=True)
    return total_dur, chunks


def build_launch_video() -> Path:
    W, H, FPS = 1920, 1080, 30
    vo_wav = MEDIA / "_launch_master_audio.wav"
    srt_path = MEDIA / "capn_jules_bag_of_tricks_launch.srt"
    out_mp4 = MEDIA / "capn_jules_bag_of_tricks_launch_1080p.mp4"

    print("[VIDEO] Synthesizing Kokoro voiceover (CPU) + SFX mix (-14.0 LUFS / -2.0 dBTP)...")
    total_dur, chunks = synth_voiceover(vo_wav, srt_path)
    n_frames = int(round(total_dur * FPS))
    print(f"[VIDEO] Master audio ready: {total_dur:.2f}s ({n_frames} frames)")
    for i, (st, en, _, txt) in enumerate(chunks, 1):
        print(f"  VO {i}: {st:5.2f}s -> {en:5.2f}s ({en - st:4.2f}s) | {txt[:64]}...")

    # Scene cuts anchored directly to spoken VO chunks
    s1_end = chunks[1][0]
    s2_end = chunks[2][0]
    s3_end = chunks[3][0]
    s4_end = chunks[4][0]
    s5_end = chunks[5][0]

    base_bg = make_bg(W, H)
    f_tag = font(FONT_MONO, 24)
    f_h1 = font(FONT_BOLD, 80)
    f_h2 = font(FONT_BOLD, 54)
    f_h3 = font(FONT_BOLD, 34)
    f_num = font(FONT_BOLD, 128)
    f_term = font(FONT_MONO, 25)
    f_term_sm = font(FONT_MONO_REG, 21)
    f_sub = font(FONT_REG, 30)
    f_pill = font(FONT_MONO, 22)
    f_card_cmd = font(FONT_MONO, 26)
    f_card_desc = font(FONT_REG, 20)

    # Anti-Stutter spec: H.264 High@L4.1, CRF 19, maxrate 16M, bufsize 32M, GOP 60 / min 30, BT.709, yuv420p
    ff_cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-vcodec", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
        "-i", str(vo_wav),
        "-i", str(srt_path),
        "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0",
        "-c:v", "libx264", "-preset", "medium", "-crf", "19",
        "-maxrate", "16M", "-bufsize", "32M",
        "-profile:v", "high", "-level:v", "4.1",
        "-g", "60", "-keyint_min", "30",
        "-pix_fmt", "yuv420p",
        "-colorspace", "bt709", "-color_primaries", "bt709",
        "-color_trc", "bt709", "-color_range", "tv",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-c:s", "mov_text", "-metadata:s:s:0", "language=eng",
        "-movflags", "+faststart",
        str(out_mp4),
    ]
    proc = subprocess.Popen(ff_cmd, stdin=subprocess.PIPE)

    def draw_centered(d: ImageDraw.ImageDraw, text: str, y: int, fnt, fill):
        bb = d.textbbox((0, 0), text, font=fnt)
        tw = bb[2] - bb[0]
        d.text(((W - tw) // 2, y), text, font=fnt, fill=fill)

    def draw_terminal(
        d: ImageDraw.ImageDraw,
        title: str,
        lines: list[tuple[str, tuple[int, int, int]]],
        box: tuple[int, int, int, int] = (140, 224, W - 140, H - 156),
        accent=CYAN,
        progress: float = 1.0,
        fnt_line=None,
        line_step: int = 46,
    ):
        x0, y0, x1, y1 = box
        fnt_l = fnt_line or f_term
        rrect(d, [x0, y0, x1, y1], 18, (12, 16, 24), outline=accent, width=3)
        rrect(d, [x0, y0, x1, y0 + 52], 18, (22, 29, 42))
        for ci, col in enumerate([(235, 87, 87), (242, 201, 76), (86, 204, 142)]):
            d.ellipse([x0 + 26 + ci * 26, y0 + 18, x0 + 42 + ci * 26, y0 + 34], fill=col)
        d.text((x0 + 122, y0 + 14), title, font=f_term_sm, fill=MUTED)
        max_chars = int(sum(len(ln[0]) for ln in lines) * progress)
        used = 0
        y = y0 + 78
        for txt, col in lines:
            if used >= max_chars:
                break
            rem = max_chars - used
            d.text((x0 + 34, y), txt[:rem], font=fnt_l, fill=col)
            used += len(txt)
            y += line_step

    for fi in range(n_frames):
        t = fi / FPS
        frame = base_bg.copy()
        d = ImageDraw.Draw(frame)

        # Bottom progress bar
        d.rectangle([0, H - 8, int(W * (t / total_dur)), H], fill=GOLD)

        if t < s1_end:
            # SCENE 1: HOOK — Rotating gold compass + 32,106 tokens burned
            p = ease_out_cubic(t / 1.2)
            cx, cy = W // 2, 276
            ang = t * 0.7
            for r in (122, 90, 58):
                d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=GOLD_SOFT if r != 90 else CYAN, width=2)
            for k in range(8):
                a = ang + k * math.pi / 4
                r1 = 38 if k % 2 else 20
                r2 = 140 if k % 2 == 0 else 102
                d.line(
                    [(cx + r1 * math.cos(a), cy + r1 * math.sin(a)), (cx + r2 * math.cos(a), cy + r2 * math.sin(a))],
                    fill=GOLD if k % 2 == 0 else CYAN,
                    width=3,
                )
            y_off = int((1.0 - p) * 40)
            draw_centered(d, "32,106 TOKENS BURNED", 458 + y_off, f_h1, RED)
            draw_centered(d, "JUST TO FIND YOUR FILES AND TOOLS.", 562 + y_off, f_h2, WHITE)

            # 4 waste pills
            waste = ["find / ls sweeps", "150 tool schemas", "whole scripts", "messy logs"]
            pw = 300
            pgap = 24
            wx0 = (W - (pw * 4 + pgap * 3)) // 2
            for wi, lbl in enumerate(waste):
                wx = wx0 + wi * (pw + pgap)
                rrect(d, [wx, 676 + y_off, wx + pw, 736 + y_off], 12, (28, 20, 26), outline=RED, width=2)
                draw_centered_in(d, lbl, wx, wx + pw, 692 + y_off, f_pill, WHITE)

            draw_centered(d, "Cap'n Jules' Bag of Tricks  //  v2.1 Zero-Dependency Agent Toolkit", 796, f_tag, GOLD)

        elif t < s2_end:
            # SCENE 2: PILLAR 1 — DISCOVERY (bag find, bag tool, bag ctx)
            lt = (t - s1_end) / max(0.1, s2_end - s1_end)
            d.text((140, 74), "PILLAR 1  //  DISCOVERY: bag find  •  bag tool  •  bag ctx", font=f_tag, fill=CYAN)
            d.text((140, 114), "32,106 -> 151 Tokens (99.5% Saved, 1.07 ms FTS5)", font=f_h2, fill=WHITE)

            p1_lines = [
                ("$ bag find project alpha", GOLD),
                ("[build-box:project] demo-app -> /srv/projects/demo-app  (1.07 ms)", GREEN),
                ("  SQLite FTS5 BM25 + mtime cache (0 rescans, 0.19s over SSH)", MUTED),
                ("", WHITE),
                ("$ bag tool --danger runs-on-h", GOLD),
                ("[cli] deploy_live.py [runs-on-h] [paid-api] [live-write]", RED),
                ("  Static AST + regex ONLY — NEVER executes -h on live scripts", CYAN),
                ("", WHITE),
                ("$ bag ctx .", GOLD),
                ("branch=main | dirty=2 | tests: pytest -q | ~400-tok start pack", GREEN),
            ]
            draw_terminal(
                d,
                "Pillar 1 — locations.json + tools.json + search.db (FTS5)",
                p1_lines,
                box=(140, 204, W - 140, 822),
                accent=CYAN,
                progress=min(1.0, lt * 1.45),
                fnt_line=font(FONT_MONO, 24),
                line_step=49,
            )

            # Danger flag badges
            if lt > 0.35:
                badges = [("[runs-on-h]", RED), ("[paid-api]", GOLD), ("[live-write]", RED), ("[desktop-control]", CYAN)]
                total_bw = sum(len(lbl) * 15 + 38 for lbl, _ in badges) + 24 * (len(badges) - 1)
                bx = (W - total_bw) // 2
                for lbl, col in badges:
                    bw = len(lbl) * 15 + 38
                    rrect(d, [bx, 858, bx + bw, 916], 12, (24, 30, 44), outline=col, width=3)
                    draw_centered_in(d, lbl, bx, bx + bw, 874, f_pill, col)
                    bx += bw + 24

        elif t < s3_end:
            # SCENE 3: PILLAR 2 — CODE, DIFFS & LOGS (map, slice, diff, log, json)
            lt = (t - s2_end) / max(0.1, s3_end - s2_end)
            d.text((140, 74), "PILLAR 2  //  CODE, DIFFS & LOGS: map  •  slice  •  diff  •  log  •  json", font=f_tag, fill=GREEN)
            d.text((140, 114), "Cut Bloat Before Anything Hits Prompt Context", font=f_h2, fill=WHITE)

            # Top 4 metric tiles
            metrics = [
                ("bag slice", "89.4% cut", "1,359 -> 144 tok", CYAN),
                ("bag diff", "98.9% cut", "23,779 -> ~266 tok", GOLD),
                ("bag log", "99.4% cut", "7,845 -> 48 tok", GREEN),
                ("bag json", "89.1% cut", "985 -> 107 tok", CYAN),
            ]
            mx = 140
            mw = 392
            mgap = 24
            for title, big, sub, col in metrics:
                rrect(d, [mx, 206, mx + mw, 360], 16, CARD_BG, outline=col, width=3)
                d.text((mx + 24, 224), title, font=f_pill, fill=col)
                d.text((mx + 24, 260), big, font=font(FONT_BOLD, 42), fill=WHITE)
                d.text((mx + 24, 318), sub, font=f_term_sm, fill=MUTED)
                mx += mw + mgap

            p2_lines = [
                ("$ bag map . --print", GOLD),
                ("  Incremental (mtime_ns, size) AST + shell codemap & flags", MUTED),
                ("$ bag slice app/worker.py run_job", GOLD),
                ("  Extracts 1 symbol + imports + line numbers  (89.4% smaller)", GREEN),
                ("$ bag diff --max-tokens 300", GOLD),
                ("  Skips lockfiles/binaries, AST symbol summaries  (98.9% smaller)", CYAN),
                ("$ bag log render.log", GOLD),
                ("  Strips ANSI / \\r bars, dedupes, error windows  (99.4% smaller)", GREEN),
                ("$ bag json response.json", GOLD),
                ("  Instant structural schema + pipe table peek  (89.1% smaller)", CYAN),
                ("+ Optional CLIs: ast-grep (AST) · difft (diffs) · scc (stats)", GOLD),
            ]
            draw_terminal(
                d,
                "Pillar 2 — read one symbol, cap diffs, compact noisy logs",
                p2_lines,
                box=(140, 396, W - 140, 960),
                accent=GREEN,
                progress=min(1.0, lt * 1.45),
                fnt_line=font(FONT_MONO, 23),
                line_step=41,
            )

        elif t < s4_end:
            # SCENE 4: PILLAR 3 — FLEET, GUARD & HYGIENE (7 tools)
            lt = (t - s3_end) / max(0.1, s4_end - s3_end)
            p = ease_out_cubic(min(1.0, lt * 1.6))
            d.text((140, 74), "PILLAR 3  //  FLEET, GUARD & HYGIENE", font=f_tag, fill=GOLD)
            d.text((140, 114), "7 Operational Guardrails Built Into One CLI", font=f_h2, fill=WHITE)

            cards_top = [
                ("bag guard", "PEP-446-safe flock", "Serializes GPU/CPU jobs,\nnice/ionice + RAM floor.", GOLD),
                ("bag fleet", "Multi-PC load picker", "status | pick | sync\nDry-run rsync, no WoL.", CYAN),
                ("bag scrub", "Pre-commit scrubber", "Catches secrets & blocklist\nterms + safe junk cleaner.", RED),
                ("bag hooks", "Idempotent git gates", "pre-commit scrub --staged\npost-commit bag map.", GOLD),
            ]
            cards_bot = [
                ("bag doctor", "Health & FTS5 check", "Index age, broken symlinks,\n>85% disk & fleet probe.", GREEN),
                ("bag ports", "Port & GPU monitor", "Listening TCP ports, top\nprocs & AMD/NVIDIA busy %.", CYAN),
                ("bag media", "H.264 spec card", "4-line ffprobe, Annex A\ncheck, contact sheet/crop.", GOLD),
            ]

            y_slide = int((1.0 - p) * 28)
            cw1, ch1, gap = 392, 272, 24
            cx0 = 140
            for idx, (cmd, sub, desc, col) in enumerate(cards_top):
                cx = cx0 + idx * (cw1 + gap)
                cy = 236 + y_slide
                rrect(d, [cx, cy, cx + cw1, cy + ch1], 18, CARD_BG, outline=col, width=3)
                d.text((cx + 28, cy + 28), cmd, font=f_card_cmd, fill=col)
                d.text((cx + 28, cy + 78), sub, font=font(FONT_BOLD, 24), fill=WHITE)
                for li, ln in enumerate(desc.splitlines()):
                    d.text((cx + 28, cy + 138 + li * 34), ln, font=f_card_desc, fill=MUTED)

            cw2 = 526
            cx2_0 = (W - (cw2 * 3 + gap * 2)) // 2
            for idx, (cmd, sub, desc, col) in enumerate(cards_bot):
                cx = cx2_0 + idx * (cw2 + gap)
                cy = 552 + y_slide
                rrect(d, [cx, cy, cx + cw2, cy + ch1], 18, CARD_BG, outline=col, width=3)
                d.text((cx + 30, cy + 28), cmd, font=f_card_cmd, fill=col)
                d.text((cx + 30, cy + 78), sub, font=font(FONT_BOLD, 25), fill=WHITE)
                for li, ln in enumerate(desc.splitlines()):
                    d.text((cx + 30, cy + 138 + li * 34), ln, font=f_card_desc, fill=MUTED)

            # Bottom proof bar
            rrect(d, [140, 876, W - 140, 954], 14, (14, 19, 28), outline=CARD_BORDER, width=2)
            draw_centered_in(
                d,
                "Example: bag guard --lock gpu --min-free-mb 4096 -- <cmd>    |    bag media clip.mp4 --sheet grid.jpg",
                140,
                W - 140,
                902,
                f_term_sm,
                WHITE,
            )

        elif t < s5_end:
            # SCENE 5: SKILLS & AGENTS (AGENTS_SNIPPET.md + drop-in agent skill)
            lt = (t - s4_end) / max(0.1, s5_end - s4_end)
            p = ease_out_cubic(min(1.0, lt * 1.6))
            y_off = int((1.0 - p) * 30)
            draw_centered(d, "DROP-IN AGENT INTEGRATION", 82, f_tag, CYAN)
            draw_centered(d, "One Snippet. One Skill. Six Harnesses.", 126 + y_off, f_h1, WHITE)
            draw_centered(d, "AGENTS_SNIPPET.md + agent skill  •  17 bag commands  •  optional: ast-grep, difft, scc", 232, f_sub, GOLD)

            # 6 agent badges (2 rows of 3)
            agents = [
                ("Claude Code", CYAN),
                ("Antigravity", GOLD),
                ("Cursor", GREEN),
                ("Codex", CYAN),
                ("Grok", GOLD),
                ("Hermes", GREEN),
            ]
            bw, bh, gx, gy = 480, 120, 40, 32
            bx0 = (W - (bw * 3 + gx * 2)) // 2
            for i, (name, col) in enumerate(agents):
                r = i // 3
                c = i % 3
                bx = bx0 + c * (bw + gx)
                by = 326 + r * (bh + gy) + y_off
                rrect(d, [bx, by, bx + bw, by + bh], 18, CARD_BG, outline=col, width=3)
                draw_centered_in(d, name, bx, bx + bw, by + 34, font(FONT_BOLD, 38), WHITE)

            # Snippet summary card
            rrect(d, [180, 646, W - 180, 938], 18, (12, 16, 24), outline=GREEN, width=3)
            d.text((222, 676), "AGENTS_SNIPPET.md  —  discovery & efficiency rule:", font=f_pill, fill=GREEN)
            rules = [
                "1. Cold-start with bag ctx <repo>   |   Locate with bag find & bag tool",
                "2. Scan with bag map   |   Read one function with bag slice",
                "3. Cap diffs (bag diff), compact logs (bag log), peek JSON (bag json)",
                "4. Lock jobs (bag guard), scan leaks (bag scrub), respect danger flags",
                "5. Optional companion CLIs: ast-grep (AST) · difft (diffs) · scc (stats)",
            ]
            for ri, ln in enumerate(rules):
                d.text((222, 728 + ri * 38), ln, font=f_term_sm, fill=WHITE)

        else:
            # SCENE 6: CLOSER & INSTALL
            lt = (t - s5_end) / max(0.1, total_dur - s5_end)
            p = ease_out_cubic(min(1.0, lt * 1.5))
            draw_centered(d, "ZERO PIP DEPS   •   PYTHON 3.9+ STDLIB   •   MIT LICENSED", 78, f_tag, CYAN)
            draw_centered(d, "99.5% TOKENS SAVED", 124, f_num, GOLD)

            bar_x0, bar_w = 220, 1480
            d.text((bar_x0, 304), "BLIND SEARCH + SCHEMA DUMP:  32,106 tokens", font=f_term, fill=RED)
            rrect(d, [bar_x0, 344, bar_x0 + int(bar_w * min(1.0, p * 1.2)), 398], 12, RED)

            d.text((bar_x0, 426), "BAG OF TRICKS v2.1:   151 tokens", font=f_term, fill=GREEN)
            rrect(d, [bar_x0, 466, bar_x0 + bar_w, 520], 12, (26, 33, 46))
            rrect(d, [bar_x0, 466, bar_x0 + max(18, int(bar_w * 0.005)), 520], 8, GREEN)
            d.text((bar_x0 + 36, 480), "0.47% of original context  |  1.07 ms SQLite FTS5", font=f_term_sm, fill=WHITE)

            rrect(d, [180, 580, W - 180, 932], 22, CARD_BG, outline=GOLD, width=3)
            draw_centered(d, "CAP'N JULES' BAG OF TRICKS v2.1", 618, f_h2, WHITE)
            draw_centered(
                d,
                "git clone github.com/jollyroger1480/capn-jules-bag-of-tricks",
                706,
                f_term,
                CYAN,
            )
            draw_centered(
                d,
                "./install.sh --systemd   # daily 4:15 AM off-peak timer",
                760,
                f_term,
                GREEN,
            )
            draw_centered(
                d,
                "Verify on your own rig:  bag bench --projects 100 --tools 150",
                820,
                f_term_sm,
                WHITE,
            )
            draw_centered(
                d,
                "Python 3.9+ stdlib  •  Zero pip dependencies  •  MIT License  •  @jollyroger1480",
                874,
                f_term_sm,
                GOLD,
            )

        proc.stdin.write(frame.tobytes())

    proc.stdin.close()
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f"FFmpeg encode failed with rc={rc}")
    vo_wav.unlink(missing_ok=True)
    print(f"[VIDEO DONE] {out_mp4} ({out_mp4.stat().st_size / (1024 * 1024):.2f} MB, {total_dur:.2f}s)")
    return out_mp4


if __name__ == "__main__":
    build_benchmark_card()
    build_architecture_card()
    if "--cards-only" not in sys.argv[1:]:
        build_launch_video()
