#!/usr/bin/env python3
"""Build editorial infographics + ~60s 1980s retro hacker launch film for Cap'n Jules' Bag of Tricks v2.2.

Zero paid APIs, CPU-only:
  - Editorial cards (1600x900) rendered natively with Pillow (zero AI text gibberish)
  - 1980s WarGames / TRON / Hackers CRT film (1920x1080@30fps) with TRON horizon grid,
    scanlines, phosphor glow, pirate skull BIOS boot, token odometer, NORAD radar, and cartridges
  - Procedural 112 BPM D-minor analog synthwave + retro terminal SFX (numpy + soundfile)
  - Voiceover rendered locally with Kokoro neural TTS (CPU, HIP/CUDA hidden, speed=1.06)
  - Two-pass loudnorm mastering to -14.0 LUFS / -2.0 dBTP via FFmpeg
  - Video encoded to H.264 High@L4.1 CFR BT.709 +faststart + embedded English SRT
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf
from PIL import Image, ImageDraw, ImageFilter, ImageFont

REPO = Path(__file__).resolve().parent.parent
MEDIA = REPO / "media"
MEDIA.mkdir(parents=True, exist_ok=True)

FONT_BOLD = os.environ.get("BAG_FONT_BOLD") or "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_REG = os.environ.get("BAG_FONT_REG") or "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_MONO = os.environ.get("BAG_FONT_MONO") or "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
FONT_MONO_REG = os.environ.get("BAG_FONT_MONO_REG") or "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"

# Static card palette: Deep Obsidian + Pirate Brass Gold + Electric Cyan + Alert Crimson
BG_TOP = (9, 12, 18)
BG_BOT = (15, 20, 30)
CARD_BG = (19, 25, 36)
CARD_BORDER = (46, 58, 78)
GOLD = (245, 194, 78)
CYAN = (74, 210, 255)
RED = (242, 78, 86)
GREEN = (74, 222, 142)
WHITE = (244, 247, 252)
MUTED = (152, 165, 186)

# Retro 1980s CRT palette (#040a07 obsidian + phosphor green/cyan/amber/crimson)
CRT_BG = (4, 10, 7)
CRT_PANEL = (6, 17, 12)
CRT_PANEL_ALT = (8, 22, 17)
CRT_BAR = (10, 29, 20)
CRT_GREEN = (57, 255, 138)
CRT_GREEN_MID = (32, 196, 104)
CRT_GREEN_DIM = (18, 92, 54)
CRT_CYAN = (64, 238, 255)
CRT_CYAN_DIM = (16, 94, 112)
CRT_AMBER = (255, 196, 68)
CRT_RED = (255, 68, 82)
CRT_RED_DARK = (46, 10, 14)
CRT_WHITE = (228, 255, 240)
CRT_MUTED = (118, 172, 146)

SKULL_ASCII = [
    "  __         ______         __  ",
    r"  \ \     .-'      '-.     / /  ",
    r"   \ \   /   _    _   \   / /   ",
    r"    \ \ |   (o)  (o)   | / /    ",
    r"     \ \|      /\      |/ /     ",
    r"      \ |   \______/   | /      ",
    r"      / \    ||||||    / \      ",
    r"     / / '-..______..-' \ \     ",
    r"    /_/                  \_\    ",
]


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

    d.text((80, 40), "CAP'N JULES' BAG OF TRICKS  //  v2.2 LOCAL BENCHMARK", font=font(FONT_MONO, 21), fill=GOLD)
    d.text((80, 74), "99.8% Fewer Tokens Before Line 1 of Code", font=font(FONT_BOLD, 50), fill=WHITE)
    d.text(
        (80, 138),
        "Reproducible: ./bin/bag bench --projects 100 --tools 150   |   Python 3.9+ stdlib   |   Zero pip deps",
        font=font(FONT_MONO_REG, 20),
        fill=MUTED,
    )

    # Left card: BEFORE
    rrect(d, [80, 190, 770, 548], 20, CARD_BG, outline=(110, 42, 48), width=2)
    d.text((112, 214), "BEFORE: BLIND AGENT SEARCH", font=font(FONT_MONO, 21), fill=RED)
    d.text((112, 250), "32,085", font=font(FONT_BOLD, 74), fill=RED)
    d.text((412, 288), "tokens / turn", font=font(FONT_REG, 24), fill=MUTED)

    rrect(d, [112, 348, 738, 392], 10, (36, 42, 56))
    rrect(d, [112, 348, 376, 392], 10, (220, 72, 82))
    rrect(d, [380, 348, 738, 392], 10, (176, 52, 68))
    d.text((126, 360), "Manifests: 13,642", font=font(FONT_MONO, 16), fill=WHITE)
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
    f_after_num = font(FONT_BOLD, 74)
    d.text((862, 250), "68", font=f_after_num, fill=GREEN)
    num_w = d.textbbox((0, 0), "68", font=f_after_num)[2]
    d.text((862 + num_w + 22, 288), "tokens  (99.8% saved)", font=font(FONT_BOLD, 24), fill=GOLD)

    rrect(d, [862, 348, 1488, 392], 10, (32, 40, 52))
    rrect(d, [862, 348, 874, 392], 6, GREEN)
    d.text((892, 360), "68 tok (0.21% of original)  |  1.37 ms FTS5", font=font(FONT_MONO, 16), fill=WHITE)

    bullets_after = [
        "bag find: FTS5 + mtime cache (1.37 ms lookup)",
        "bag tool: static AST danger flags (never runs -h)",
        "bag ctx: ~400-tok cold-start pack for any repo",
        "bag refresh: 0.19s over SSH, 4:15 AM timer",
    ]
    for idx, b in enumerate(bullets_after):
        y = 412 + idx * 31
        d.text((862, y), "+", font=font(FONT_MONO, 20), fill=GREEN)
        d.text((892, y), b, font=font(FONT_REG, 19), fill=WHITE)

    # Measured Savings Row (4 cards)
    suite = [
        ("find + tool", "99.8% saved", "32,085 -> 68 tok", "1.37 ms SQLite FTS5", GREEN),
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

    rrect(d, [80, 742, 1520, 846], 14, (14, 19, 28), outline=CARD_BORDER, width=1)
    d.text(
        (110, 760),
        "9 COMPANIONS:  ast-grep · difft · scc · fd · yq · sd · biome · repomix · serena   |   bag json -89.1%",
        font=font(FONT_MONO, 16),
        fill=CYAN,
    )
    d.text(
        (110, 796),
        "29 cmds: ctx find tool grep refs tree outline csv recent run map slice diff json log ports media + 12 more  |  MIT",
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

    d.text((80, 38), "CAP'N JULES' BAG OF TRICKS  //  v2.2 ARCHITECTURE & AGENT SKILLS", font=font(FONT_MONO, 21), fill=CYAN)
    d.text((80, 72), "Build the Map Once. Wire Every Agent in One File.", font=font(FONT_BOLD, 44), fill=WHITE)

    rrect(d, [80, 144, 770, 440], 18, CARD_BG, outline=CYAN, width=2)
    d.text((110, 166), "1. FLEET LOCATION CACHE", font=font(FONT_MONO, 22), fill=CYAN)
    d.text((110, 198), "locations.json  +  search.db (loc_fts)", font=font(FONT_MONO_REG, 18), fill=GOLD)
    loc_lines = [
        "• Local project roots, model dirs & static paths",
        "• Optional SSH hosts via ionice -c 3 nice -n 19",
        "• Incremental (dir_mtime, manifest_mtime) skip",
        "• SQLite FTS5 BM25 + prefix lookup (1.37 ms)",
        "• ./install.sh --systemd -> 4:15 AM (CPUQuota=15%)",
    ]
    for i, ln in enumerate(loc_lines):
        d.text((110, 240 + i * 36), ln, font=font(FONT_REG, 20), fill=WHITE)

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

    d.line([(425, 440), (425, 470)], fill=CYAN, width=4)
    d.polygon([(413, 462), (437, 462), (425, 478)], fill=CYAN)
    d.line([(1175, 440), (1175, 470)], fill=GOLD, width=4)
    d.polygon([(1163, 462), (1187, 462), (1175, 478)], fill=GOLD)

    rrect(d, [80, 482, 1520, 738], 18, (16, 23, 35), outline=GREEN, width=2)
    d.text(
        (110, 498),
        "ONE CLI FOR EVERY AI AGENT  |  v2.2 TOOLKIT (3 PILLARS, 29 COMMANDS)  |  0.19s WARM SSH REFRESH",
        font=font(FONT_MONO, 18),
        fill=GREEN,
    )

    rows = [
        (
            "P1 DISCOVERY",
            CYAN,
            [
                ("find", "1.37 ms FTS5", CYAN),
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

    d.text(
        (80, 756),
        "DROP-IN: AGENTS_SNIPPET.md + SKILL  |  9 CLIs: ast-grep · difft · scc · fd · yq · sd · biome · repomix · serena  |  MIT",
        font=font(FONT_MONO, 15),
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


def ease_out_expo(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 if t >= 1.0 else 1.0 - 2.0 ** (-10.0 * t)


def add_sfx(buf: np.ndarray, start_s: float, sig: np.ndarray, gain: float = 1.0, pan: float = 0.0) -> None:
    """Mix a mono or stereo SFX signal into stereo float32 buf at start_s."""
    sr = 48000
    idx = int(round(start_s * sr))
    if idx >= len(buf) or idx + len(sig) <= 0:
        return
    src_s = max(0, -idx)
    dst_s = max(0, idx)
    n = min(len(sig) - src_s, len(buf) - dst_s)
    if n <= 0:
        return
    if sig.ndim == 1:
        lg = gain * math.cos((pan + 1.0) * math.pi / 4.0)
        rg = gain * math.sin((pan + 1.0) * math.pi / 4.0)
        seg = sig[src_s : src_s + n]
        buf[dst_s : dst_s + n, 0] += seg * lg
        buf[dst_s : dst_s + n, 1] += seg * rg
    else:
        buf[dst_s : dst_s + n] += sig[src_s : src_s + n] * gain


def _bandlimited_saw(phase: np.ndarray, cutoff_env: np.ndarray, n_harm: int = 9) -> np.ndarray:
    """Warm alias-free additive sawtooth with dynamic low-pass envelope."""
    out = np.zeros_like(phase, dtype=np.float32)
    for k in range(1, n_harm + 1):
        amp = np.exp(-k * (1.0 - cutoff_env) * 0.58) / k
        out += (amp * np.sin(k * phase)).astype(np.float32)
    return out * 0.52


def synth_80s_synthwave_and_sfx(total_dur: float, scene_starts: list[float]) -> tuple[np.ndarray, np.ndarray]:
    """Generate procedural 112 BPM D-minor 1980s synthwave music + separate retro terminal SFX (48 kHz stereo)."""
    sr = 48000
    n_samples = int(round(total_dur * sr))
    music = np.zeros((n_samples, 2), dtype=np.float32)
    sfx = np.zeros((n_samples, 2), dtype=np.float32)

    bpm = 112.0
    beat_s = 60.0 / bpm
    step_s = beat_s / 4.0  # 16th note
    bar_s = beat_s * 4.0

    # Classic D-minor WarGames / TRON progression: Dm -> Bb -> C -> Am
    progression = [
        (73.42, [293.66, 349.23, 440.00]),  # Dm
        (58.27, [233.08, 293.66, 349.23]),  # Bb
        (65.41, [261.63, 329.63, 392.00]),  # C
        (55.00, [220.00, 261.63, 329.63]),  # Am
    ]
    arp_mults = [1.0, 1.0, 2.0, 1.0, 1.5, 1.0, 2.0, 1.0] * 2

    rng = np.random.default_rng(1983)

    # 1. Driving 16th-note rolling analog bassline + warm detuned Juno pad chords
    n_bars = int(math.ceil(total_dur / bar_s))
    for bar in range(n_bars):
        root_hz, chord = progression[bar % 4]
        bar_t0 = bar * bar_s

        # Warm stereo pad chord per bar (low-harmonics dual detuned saw)
        pad_len = int(round(bar_s * sr))
        t_pad = np.arange(pad_len, dtype=np.float32) / sr
        env_pad = np.minimum(1.0, t_pad / 0.25) * np.minimum(1.0, (bar_s - t_pad) / 0.28)
        env_pad = np.clip(env_pad, 0.0, 1.0)
        pad_l = np.zeros(pad_len, dtype=np.float32)
        pad_r = np.zeros(pad_len, dtype=np.float32)
        for ch_hz in chord:
            fl = ch_hz * (2.0 ** (-5.5 / 1200.0))
            fr = ch_hz * (2.0 ** (5.5 / 1200.0))
            ph_l = 2.0 * np.pi * fl * (t_pad + bar_t0)
            ph_r = 2.0 * np.pi * fr * (t_pad + bar_t0)
            for k, a in ((1, 0.45), (2, 0.20), (3, 0.08), (4, 0.035)):
                pad_l += a * np.sin(k * ph_l)
                pad_r += a * np.sin(k * ph_r)
        pad_st = np.stack([pad_l * env_pad, pad_r * env_pad], axis=1) * 0.065
        add_sfx(music, bar_t0, pad_st, gain=1.0)

        # 16th-note analog bassline
        note_len = int(round(step_s * 0.92 * sr))
        t_n = np.arange(note_len, dtype=np.float32) / sr
        amp_env = np.minimum(1.0, t_n / 0.004) * np.exp(-t_n * 11.5)
        flt_env = np.exp(-t_n * 16.0)
        for st in range(16):
            st_t = bar_t0 + st * step_s
            if st_t >= total_dur:
                break
            freq = root_hz * arp_mults[st]
            ph = 2.0 * np.pi * freq * t_n
            saw = _bandlimited_saw(ph, flt_env, n_harm=8)
            sub = 0.50 * np.sin(ph)
            accent = 1.0 if st % 4 == 0 else (0.78 if st % 2 == 0 else 0.62)
            note = np.tanh((saw + sub) * 1.15) * amp_env * accent * 0.24
            pan = -0.18 if (st % 2 == 0) else 0.18
            add_sfx(music, st_t, note, gain=1.0, pan=pan)

        # Kick (four-on-the-floor, punchy 80s analog)
        kick_len = int(round(0.20 * sr))
        t_k = np.arange(kick_len, dtype=np.float32) / sr
        k_freq = 44.0 + 108.0 * np.exp(-t_k * 34.0)
        k_phase = 2.0 * np.pi * np.cumsum(k_freq) / sr
        kick = np.sin(k_phase) * np.exp(-t_k * 16.0) * 0.34
        for beat in range(4):
            add_sfx(music, bar_t0 + beat * beat_s, kick, gain=1.0, pan=0.0)

        # Retro gated snare on beats 2 and 4
        sn_len = int(round(0.17 * sr))
        t_s = np.arange(sn_len, dtype=np.float32) / sr
        noise = rng.standard_normal(sn_len).astype(np.float32)
        # Rough band-pass via smoothing difference
        k_lo = np.ones(5, dtype=np.float32) / 5.0
        k_hi = np.ones(22, dtype=np.float32) / 22.0
        bp = np.convolve(noise, k_lo, mode="same") - np.convolve(noise, k_hi, mode="same")
        gate = np.where(t_s < 0.115, 1.0, np.exp(-(t_s - 0.115) * 65.0))
        body = np.sin(2.0 * np.pi * 188.0 * t_s) * np.exp(-t_s * 28.0)
        snare = (bp * 1.15 * gate + body * 0.42) * 0.18
        for beat in (1, 3):
            add_sfx(music, bar_t0 + beat * beat_s, snare, gain=1.0, pan=0.0)

        # Subtle offbeat hi-hat ticks
        hh_len = int(round(0.032 * sr))
        t_h = np.arange(hh_len, dtype=np.float32) / sr
        hn = rng.standard_normal(hh_len).astype(np.float32)
        hp = hn - np.convolve(hn, np.ones(4, dtype=np.float32) / 4.0, mode="same")
        hh = hp * np.exp(-t_h * 110.0) * 0.055
        for st in (2, 6, 10, 14):
            add_sfx(music, bar_t0 + st * step_s, hh, gain=1.0, pan=0.28)

    # Gentle fade in (0.6s) and fade out (2.2s) on music bed
    fade_in = min(n_samples, int(0.6 * sr))
    music[:fade_in] *= np.linspace(0.0, 1.0, fade_in, dtype=np.float32)[:, None]
    fade_out = min(n_samples, int(2.2 * sr))
    music[-fade_out:] *= np.linspace(1.0, 0.0, fade_out, dtype=np.float32)[:, None]

    # RMS-normalize raw synthwave bed to -29.0 dBFS (EQ-carved & sidechain-ducked further under VO)
    rms = float(np.sqrt(np.mean(music * music) + 1e-12))
    target_rms = 10.0 ** (-29.0 / 20.0)
    music *= target_rms / rms

    # 2. Subtle retro terminal SFX tied to scene boundaries
    def beep(hz: float, dur_s: float, decay: float = 10.0, sq: float = 0.0) -> np.ndarray:
        t = np.arange(int(round(dur_s * sr)), dtype=np.float32) / sr
        w = np.sin(2.0 * np.pi * hz * t)
        if sq > 0.0:
            w = (1.0 - sq) * w + sq * np.tanh(3.0 * w)
        return w * np.minimum(1.0, t / 0.004) * np.exp(-t * decay)

    def key_click() -> np.ndarray:
        n = int(round(0.011 * sr))
        t = np.arange(n, dtype=np.float32) / sr
        x = rng.standard_normal(n).astype(np.float32) * np.exp(-t * 420.0)
        return x * 0.55 + 0.35 * np.sin(2.0 * np.pi * 1650.0 * t) * np.exp(-t * 500.0)

    def add_typing(t0: float, t1: float, step: float = 0.095, gain: float = 0.085) -> None:
        t = t0
        while t < t1:
            add_sfx(sfx, t, key_click(), gain=gain, pan=float(rng.uniform(-0.25, 0.25)))
            t += step + float(rng.uniform(-0.018, 0.028))

    s1, s2, s3, s4, s5, s6 = scene_starts
    # Scene 1: BIOS power-on chime + brisk dial-up typing
    add_sfx(sfx, 0.06, beep(880.0, 0.14, 14.0, sq=0.25), gain=0.14)
    add_sfx(sfx, 0.20, beep(1320.0, 0.22, 10.0, sq=0.20), gain=0.12)
    add_typing(0.55, min(s2 - 0.6, 3.2), step=0.095, gain=0.065)

    # Scene 2: Hyper-search typing + red -h alarm + green shield chime
    s2_dur = s3 - s2
    add_sfx(sfx, s2, beep(660.0, 0.12, 16.0, sq=0.2), gain=0.11)
    add_typing(s2 + 0.3, s2 + min(2.4, s2_dur * 0.30), step=0.10, gain=0.055)
    alarm_t = s2 + s2_dur * 0.36
    add_sfx(sfx, alarm_t, beep(590.0, 0.11, 8.0, sq=0.45), gain=0.11)
    add_sfx(sfx, alarm_t + 0.15, beep(470.0, 0.13, 8.0, sq=0.45), gain=0.11)
    shield_t = s2 + s2_dur * 0.56
    for i, hz in enumerate((523.25, 783.99, 1046.50)):
        add_sfx(sfx, shield_t + i * 0.065, beep(hz, 0.24, 9.0, sq=0.12), gain=0.10, pan=-0.15 + i * 0.15)

    # Scene 3: Laser zap when bag log clears noise
    zap_t = s3 + (s4 - s3) * 0.44
    z_len = int(round(0.28 * sr))
    tz = np.arange(z_len, dtype=np.float32) / sr
    zf = 1800.0 * np.exp(-tz * 9.5) + 120.0
    zap = np.sin(2.0 * np.pi * np.cumsum(zf) / sr) * np.exp(-tz * 8.5)
    add_sfx(sfx, zap_t, zap, gain=0.13)

    # Scene 4: NORAD radar sonar pings + metallic padlock clunk
    rt = s4 + 0.15
    while rt < s5 - 0.5:
        add_sfx(sfx, rt, beep(1318.5, 0.42, 7.5), gain=0.095, pan=-0.35)
        rt += 2.6
    lock_t = s4 + (s5 - s4) * 0.35
    add_sfx(sfx, lock_t, beep(240.0, 0.07, 30.0, sq=0.4), gain=0.14, pan=0.35)
    add_sfx(sfx, lock_t + 0.04, beep(118.0, 0.12, 22.0), gain=0.18, pan=0.35)

    # Scene 5: Ascending arcade blips as companion cartridges power up
    s5_dur = s6 - s5
    pent = [293.66, 349.23, 392.00, 440.00, 523.25, 587.33, 698.46, 783.99, 880.00]
    for ci, hz in enumerate(pent):
        ct = s5 + (ci / 10.5) * s5_dur
        add_sfx(sfx, ct, beep(hz, 0.11, 18.0, sq=0.18), gain=0.085, pan=-0.4 + ci * 0.1)

    # Scene 6: Outro typing + warm D-minor signoff chord
    add_typing(s6 + 0.25, min(total_dur - 1.8, s6 + 3.4), step=0.09, gain=0.06)
    chord_t = max(s6 + 1.0, total_dur - 2.6)
    for ci, hz in enumerate((146.83, 220.00, 293.66, 440.00)):
        add_sfx(sfx, chord_t, beep(hz, 2.2, 1.5, sq=0.08), gain=0.065, pan=-0.3 + ci * 0.2)

    return np.clip(music, -0.95, 0.95), np.clip(sfx * 0.48, -0.45, 0.45)


def _envelope_follower(mono_sq: np.ndarray, sr: int = 48000, attack_ms: float = 35.0, release_ms: float = 360.0) -> np.ndarray:
    """Smooth lookahead-style envelope follower for broadcast sidechain ducking."""
    # Downsample RMS envelope to 100 Hz control rate for fast, smooth attack/release
    hop = max(1, sr // 100)
    n_frames = int(math.ceil(len(mono_sq) / hop))
    pad = n_frames * hop - len(mono_sq)
    padded = np.pad(mono_sq, (0, pad)) if pad > 0 else mono_sq
    rms_ctrl = np.sqrt(padded.reshape(n_frames, hop).mean(axis=1) + 1e-12)
    # 50 ms lookahead so music ducks just before each syllable starts
    look = min(5, max(1, n_frames - 1))
    rms_ctrl = np.concatenate([rms_ctrl[look:], np.zeros(look, dtype=np.float32)])
    a_att = math.exp(-1000.0 / (max(1.0, attack_ms) * 100.0))
    a_rel = math.exp(-1000.0 / (max(1.0, release_ms) * 100.0))
    env_ctrl = np.zeros(n_frames, dtype=np.float32)
    cur = 0.0
    for i, val in enumerate(rms_ctrl):
        v = float(val)
        cur = (a_att * cur + (1.0 - a_att) * v) if v > cur else (a_rel * cur + (1.0 - a_rel) * v)
        env_ctrl[i] = cur
    # Upsample smoothly back to sample rate
    x_ctrl = np.linspace(0.0, len(mono_sq), n_frames, endpoint=False)
    x_full = np.arange(len(mono_sq), dtype=np.float32)
    return np.interp(x_full, x_ctrl, env_ctrl).astype(np.float32)


def two_pass_loudnorm(in_wav: Path, out_wav: Path, target_i: float = -14.0, target_tp: float = -2.0, target_lra: float = 7.0) -> None:
    """Measure true loudness (pass 1) then apply exact linear loudnorm + TP limiter (pass 2)."""
    p1 = subprocess.run(
        [
            "ffmpeg", "-y", "-v", "info", "-i", str(in_wav),
            "-af", f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}:print_format=json",
            "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    m = re.search(r"\{\s*\"input_i\".*?\}", p1.stderr, re.S)
    if not m:
        raise RuntimeError(f"Could not parse loudnorm pass-1 JSON:\n{p1.stderr[-600:]}")
    stats = json.loads(m.group(0))
    af = (
        f"loudnorm=I={target_i}:TP={target_tp}:LRA={target_lra}"
        f":measured_I={stats['input_i']}"
        f":measured_TP={stats['input_tp']}"
        f":measured_LRA={stats['input_lra']}"
        f":measured_thresh={stats['input_thresh']}"
        f":offset={stats['target_offset']}"
        f":linear=true,"
        f"alimiter=limit={target_tp:.1f}dB:level=disabled"
    )
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(in_wav),
            "-af", af, "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(out_wav),
        ],
        check=True,
    )


def synth_voiceover(vo_wav: Path, srt_path: Path) -> tuple[float, list[tuple[float, float, str]]]:
    """Synthesize ~55-65s humanized narration (OmniVoice if available, else Kokoro CPU) + ducked 80s synthwave."""
    # Custom conversational narration written for the ear (complements CRT visuals instead of reading prompts aloud).
    lines = [
        (
            "Ever watch your coding agent burn thirty-two thousand tokens just hunting folders before it even writes line one? Yeah, I got sick of that too. So I packed all my shop hacks into Cap'n Jules' Bag of Tricks.",
            "Ever watch your coding agent burn 32,000 tokens just hunting folders before line 1? Yeah, I got sick of that too. So I packed my shop hacks into Cap'n Jules' Bag of Tricks.",
        ),
        (
            "Instead of crawling your whole drive every session, two tiny caches hand back the exact path in about a millisecond. And it inspects your scripts safely, so an agent never blows up a live box just checking a help flag.",
            "Instead of crawling your whole drive every session, two tiny caches hand back the exact path in ~1.4 ms, and static checks stop agents from firing risky -h scripts.",
        ),
        (
            "Need one function? Grab just that block, not the whole file. Your diffs skip the lockfile junk, and a ten-thousand-line build blowup boils down to the three lines that actually broke.",
            "Need one function? Grab just that block, not the whole file. Diffs skip lockfiles, and noisy build logs boil down to the real error.",
        ),
        (
            "Got extra machines humming on your network? It checks every box and sends heavy jobs to the quietest one. Locks down your graphics card so jobs don't collide, and catches stray keys before you ever hit push.",
            "Got extra machines on your network? It picks the quietest box, locks GPU jobs so they don't collide, and catches stray keys before you push.",
        ),
        (
            "Drop one short snippet into Claude, Cursor, Codex, Grok, Antigravity, or Hermes, and they all play by the same rules. Plus nine killer open-source code tools are wired straight in out of the box.",
            "Drop one short snippet into Claude, Cursor, Codex, Grok, Antigravity, or Hermes, plus 9 open-source companion CLIs wired right in.",
        ),
        (
            "Pure Python, zero pip installs, totally free and open source. Clone it, kick off the benchmark, and see how many tokens you save on your own rig in thirty seconds. Links are right below.",
            "Pure Python, zero pip installs, MIT open source. Clone it, run bag bench on your own rig in 30 seconds. Links below.",
        ),
    ]

    tmp_dir = Path(tempfile.mkdtemp(prefix="bag_vo_"))
    wav_paths = [tmp_dir / f"line_{i:02d}.wav" for i in range(len(lines))]
    tts_texts = [t for t, _ in lines]
    rendered_ok = False

    # Engine 1: OmniVoice expressive neural TTS (if configured via BAG_OMNIVOICE_PYTHON or installed)
    omni_py = os.environ.get("BAG_OMNIVOICE_PYTHON", "")
    omni_instruct = os.environ.get("BAG_VO_INSTRUCT", "male, middle-aged, low pitch, american accent")
    omni_ref_audio = os.environ.get("BAG_VO_REF_AUDIO", "")
    omni_ref_text = os.environ.get("BAG_VO_REF_TEXT", "")
    if omni_py and Path(omni_py).exists():
        print(f"[VO] Synthesizing humanized narration with OmniVoice ({omni_instruct})...")
        omni_script = f"""
import os, torch, soundfile as sf
from omnivoice.models.omnivoice import OmniVoice
from omnivoice.utils.common import get_best_device

device = get_best_device()
model = OmniVoice.from_pretrained("k2-fsa/OmniVoice", device_map=device, dtype=torch.float16)
texts = {tts_texts!r}
paths = {[str(p) for p in wav_paths]!r}
instruct = {omni_instruct!r}
ref_audio = {omni_ref_audio!r} or None
ref_text = {omni_ref_text!r} or None

for i, (text, out_path) in enumerate(zip(texts, paths)):
    kw = dict(text=text, language="en", num_step=32, guidance_scale=2.0, speed=1.03, denoise=True, postprocess_output=True)
    if ref_audio and ref_text:
        kw["ref_audio"] = ref_audio
        kw["ref_text"] = ref_text
    else:
        kw["instruct"] = instruct
    audios = model.generate(**kw)
    sf.write(out_path, audios[0], model.sampling_rate)
    if i == 0 and not ref_audio:
        ref_audio = out_path
        ref_text = text
"""
        omni_env = dict(os.environ)
        if os.environ.get("BAG_OMNIVOICE_HF_HOME"):
            omni_env["HF_HOME"] = os.environ["BAG_OMNIVOICE_HF_HOME"]
        omni_env.setdefault("ROCM_PATH", "/opt/rocm")
        omni_env.setdefault("HSA_OVERRIDE_GFX_VERSION", "10.3.0")
        lock_script = os.environ.get("BAG_GPU_LOCK", "")
        cmd = [omni_py, "-c", omni_script]
        if lock_script and Path(lock_script).exists():
            cmd = ["python3", lock_script, *cmd]
        r = subprocess.run(cmd, env=omni_env, capture_output=True, text=True)
        if r.returncode == 0 and all(p.exists() and p.stat().st_size > 1000 for p in wav_paths):
            rendered_ok = True
        else:
            print(f"[VO] OmniVoice fallback to Kokoro (rc={r.returncode}): {r.stderr[-400:]}")

    # Engine 2: Kokoro CPU fallback (zero GPU required for public repo users)
    if not rendered_ok:
        speed = 1.04
        cpu_env = dict(os.environ)
        cpu_env["CUDA_VISIBLE_DEVICES"] = ""
        cpu_env["HIP_VISIBLE_DEVICES"] = ""
        cpu_env["ROCR_VISIBLE_DEVICES"] = ""
        batch_script = f"""
import soundfile as sf, numpy as np
from kokoro import KPipeline
pipe = KPipeline(lang_code='a', device='cpu')
texts = {tts_texts!r}
paths = {[str(p) for p in wav_paths]!r}
for text, out_path in zip(texts, paths):
    segs = [audio for _, _, audio in pipe(text, voice='am_fenrir', speed={speed!r})]
    sf.write(out_path, np.concatenate(segs), 24000)
"""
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
                subprocess.run([kokoro_bin, "-m", "am_fenrir", "-s", str(speed), "-t", tts_text, "-o", str(raw_wav)], env=cpu_env, check=True)

    # Trim dead silence from each generated line, resample cleanly to 48k, and level-match per line
    chunks_meta: list[tuple[float, float, str]] = []
    cur_t = 0.55
    gap = 0.44
    raw_segs: list[tuple[float, np.ndarray]] = []
    for idx, (raw_wav, (_tts_text, sub_text)) in enumerate(zip(wav_paths, lines)):
        trimmed = tmp_dir / f"line_{idx:02d}_clean.wav"
        subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error", "-i", str(raw_wav),
                "-af",
                "silenceremove=start_periods=1:start_silence=0.04:start_threshold=-42dB,"
                "areverse,silenceremove=start_periods=1:start_silence=0.06:start_threshold=-42dB,areverse,"
                "highpass=f=80",
                "-ar", "48000", "-ac", "1", "-c:a", "pcm_f32le", str(trimmed),
            ],
            check=True,
        )
        data, _ = sf.read(str(trimmed), dtype="float32")
        if data.ndim > 1:
            data = data.mean(axis=1)
        # Gentle 12ms micro-fades to prevent clicks
        f_n = min(len(data) // 4, int(0.012 * 48000))
        if f_n > 0:
            data[:f_n] *= np.linspace(0.0, 1.0, f_n, dtype=np.float32)
            data[-f_n:] *= np.linspace(1.0, 0.0, f_n, dtype=np.float32)
        # Level-match each line's active speech RMS so every scene has identical vocal presence
        active = data[np.abs(data) > 0.008]
        if len(active) > 1000:
            l_rms = float(np.sqrt(np.mean(active * active) + 1e-12))
            data = data * (10.0 ** (-17.5 / 20.0) / l_rms)
        dur = len(data) / 48000.0
        chunks_meta.append((cur_t, cur_t + dur, sub_text))
        raw_segs.append((cur_t, data))
        cur_t += dur + gap

    total_dur = max(55.0, cur_t + 1.6)
    n_total = int(round(total_dur * 48000))
    vo_mono = np.zeros(n_total, dtype=np.float32)
    for st_t, seg in raw_segs:
        i0 = int(round(st_t * 48000))
        n = min(len(seg), n_total - i0)
        if n > 0:
            vo_mono[i0 : i0 + n] += seg[:n]

    # Broadcast vocal EQ + compression chain (warm chest, crisp 3 kHz clarity, tight dynamics)
    vo_track_path = tmp_dir / "vo_raw.wav"
    sf.write(str(vo_track_path), vo_mono, 48000, subtype="FLOAT")
    vo_proc_path = tmp_dir / "vo_proc.wav"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(vo_track_path),
            "-af",
            "highpass=f=80,"
            "equalizer=f=230:t=q:w=1.2:g=-2.2,"
            "equalizer=f=3000:t=q:w=1.0:g=2.8,"
            "equalizer=f=8500:t=q:w=0.9:g=1.4,"
            "acompressor=threshold=-20dB:ratio=2.8:attack=8:release=120:makeup=3.0,"
            "alimiter=limit=-2.0dB:level=disabled",
            "-ar", "48000", "-ac", "1", "-c:a", "pcm_f32le", str(vo_proc_path),
        ],
        check=True,
    )
    vo_m, _ = sf.read(str(vo_proc_path), dtype="float32")
    if vo_m.ndim > 1:
        vo_m = vo_m.mean(axis=1)
    if len(vo_m) < n_total:
        vo_m = np.pad(vo_m, (0, n_total - len(vo_m)))
    else:
        vo_m = vo_m[:n_total]

    # Normalize active speech RMS strictly to -16.0 dBFS (dual-mono stereo, zero -3 dB pan loss)
    speech_mask = np.zeros(n_total, dtype=bool)
    for st_t, en_t, _ in chunks_meta:
        speech_mask[int(st_t * 48000) : min(n_total, int(en_t * 48000))] = True
    vo_active = vo_m[speech_mask & (np.abs(vo_m) > 0.008)]
    vo_rms = float(np.sqrt(np.mean(vo_active * vo_active) + 1e-12))
    vo_m *= 10.0 ** (-16.0 / 20.0) / vo_rms
    vo_clean = np.stack([vo_m, vo_m], axis=1)

    # Write SRT subtitles
    def fmt_ts(s: float) -> str:
        ms = int(round((s - int(s)) * 1000))
        if ms == 1000:
            s += 1.0
            ms = 0
        h, rem = divmod(int(s), 3600)
        m, sec = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{sec:02d},{ms:03d}"

    srt_lines = [f"{i}\n{fmt_ts(st)} --> {fmt_ts(en)}\n{text}\n" for i, (st, en, text) in enumerate(chunks_meta, 1)]
    srt_path.write_text("\n".join(srt_lines), encoding="utf-8")

    # Synthesize 1980s analog synthwave + separate retro terminal SFX
    print("[AUDIO] Synthesizing 112 BPM D-minor analog synthwave + separate SFX...")
    scene_starts = [c[0] for c in chunks_meta]
    music_raw, sfx_raw = synth_80s_synthwave_and_sfx(total_dur, scene_starts)

    # Carve vocal speech pocket (1.0 - 4.0 kHz) out of synthwave bed via FFmpeg EQ
    music_in = tmp_dir / "music_raw.wav"
    music_eq_path = tmp_dir / "music_eq.wav"
    sf.write(str(music_in), music_raw, 48000, subtype="FLOAT")
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(music_in),
            "-af",
            "highpass=f=45,"
            "equalizer=f=1800:t=q:w=0.85:g=-6.0,"
            "equalizer=f=3200:t=q:w=1.0:g=-5.0,"
            "lowpass=f=8500",
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_f32le", str(music_eq_path),
        ],
        check=True,
    )
    music_eq, _ = sf.read(str(music_eq_path), dtype="float32")
    if len(music_eq) < n_total:
        music_eq = np.pad(music_eq, ((0, n_total - len(music_eq)), (0, 0)))
    else:
        music_eq = music_eq[:n_total]
    # Re-anchor unducked music RMS to -28.5 dBFS after EQ carve
    m_rms = float(np.sqrt(np.mean(music_eq * music_eq) + 1e-12))
    music_eq *= 10.0 ** (-28.5 / 20.0) / m_rms

    # Smooth lookahead sidechain ducking driven by voice envelope:
    # - Music drops -9.5 dB (to ~-38 dBFS) during speech, swells gently in intro/outro gaps
    # - SFX drops -11 dB during speech so clicks/beeps never step on a syllable
    vo_env = _envelope_follower(vo_m * vo_m, sr=48000, attack_ms=35.0, release_ms=360.0)
    speech_activity = np.clip((vo_env - 0.008) / 0.055, 0.0, 1.0)
    music_duck = (1.0 - speech_activity * (1.0 - 10.0 ** (-9.5 / 20.0)))[:, None]
    sfx_duck = (1.0 - speech_activity * (1.0 - 10.0 ** (-11.0 / 20.0)))[:, None]
    bed_ducked = music_eq * music_duck + sfx_raw[:n_total] * sfx_duck

    # Hard measured mix gate: verify narrator dominates bed by >= +15 dB during speech
    vo_speech_db = 20.0 * math.log10(float(np.sqrt(np.mean(vo_clean[speech_mask] ** 2) + 1e-12)))
    bed_speech_db = 20.0 * math.log10(float(np.sqrt(np.mean(bed_ducked[speech_mask] ** 2) + 1e-12)))
    margin_db = vo_speech_db - bed_speech_db
    print(
        f"[AUDIO GATE] VO_speech={vo_speech_db:.1f} dBFS | Bed_speech={bed_speech_db:.1f} dBFS | "
        f"Margin=+{margin_db:.1f} dB (target >= +15.0 dB)"
    )
    if margin_db < 15.0:
        scale = 10.0 ** (-(16.5 - margin_db) / 20.0)
        bed_ducked *= scale
        bed_speech_db = 20.0 * math.log10(float(np.sqrt(np.mean(bed_ducked[speech_mask] ** 2) + 1e-12)))
        margin_db = vo_speech_db - bed_speech_db
        print(f"[AUDIO GATE] Auto-trimmed bed -> Bed_speech={bed_speech_db:.1f} dBFS | Margin=+{margin_db:.1f} dB")

    mixed = np.clip(vo_clean + bed_ducked, -0.98, 0.98)

    pre_master = tmp_dir / "pre_master.wav"
    sf.write(str(pre_master), mixed, 48000, subtype="FLOAT")

    print("[AUDIO] Running two-pass loudnorm (-14.0 LUFS / -1.8 dBTP)...")
    two_pass_loudnorm(pre_master, vo_wav, target_i=-14.0, target_tp=-1.8, target_lra=7.0)
    shutil.rmtree(tmp_dir, ignore_errors=True)
    return total_dur, chunks_meta


def make_crt_base(w: int, h: int) -> np.ndarray:
    """Precompute deep obsidian #040a07 CRT canvas with subtle radial vignette."""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    nx = (xx - w * 0.5) / (w * 0.5)
    ny = (yy - h * 0.5) / (h * 0.5)
    r2 = nx * nx + ny * ny
    vig = np.clip(1.0 - 0.34 * (r2 ** 1.45), 0.42, 1.0)
    # Subtle phosphor horizon band glow
    hor = np.exp(-((yy - 620.0) / 170.0) ** 2) * 0.9
    arr = np.zeros((h, w, 3), dtype=np.float32)
    arr[:, :, 0] = CRT_BG[0] + hor * 4.0
    arr[:, :, 1] = CRT_BG[1] + hor * 18.0
    arr[:, :, 2] = CRT_BG[2] + hor * 15.0
    arr *= vig[:, :, None]
    return np.clip(arr, 0, 255).astype(np.uint8)


def draw_tron_grid(d: ImageDraw.ImageDraw, w: int, h: int, t: float) -> None:
    """Animated perspective neon-green/cyan TRON horizon grid along the lower floor plane."""
    hy = 620
    cx = w // 2
    # Horizon line
    d.line([(0, hy), (w, hy)], fill=(20, 128, 102, 160), width=2)
    # Radial perspective rays
    for k in range(-12, 13):
        bx = cx + int(k * 165)
        col = (18, 118, 138, 108) if k % 2 == 0 else (18, 116, 72, 92)
        d.line([(cx + int(k * 12), hy), (bx, h)], fill=col, width=1)
    # Scrolling horizontal depth lines (perspective spacing z -> 1/z)
    phase = (t * 0.65) % 1.0
    for i in range(12):
        z = (i + (1.0 - phase)) / 12.0
        y = hy + int((h - hy) * (z ** 2.35))
        alpha = int(42 + 95 * z)
        d.line([(0, y), (w, y)], fill=(22, 152, 104, alpha), width=1 if z < 0.7 else 2)


def draw_crt_window(
    d: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    title: str,
    accent=CRT_GREEN,
    fill=(6, 17, 12, 224),
    f_title=None,
) -> None:
    x0, y0, x1, y1 = box
    rrect(d, [x0, y0, x1, y1], 14, fill, outline=accent, width=3)
    d.rounded_rectangle([x0, y0, x1, y0 + 48], radius=14, fill=(10, 29, 20, 240))
    d.rectangle([x0 + 2, y0 + 32, x1 - 2, y0 + 48], fill=(10, 29, 20, 240))
    d.line([(x0 + 2, y0 + 48), (x1 - 2, y0 + 48)], fill=accent, width=2)
    for ci, col in enumerate((CRT_RED, CRT_AMBER, CRT_GREEN)):
        d.ellipse([x0 + 22 + ci * 24, y0 + 16, x0 + 36 + ci * 24, y0 + 30], fill=col)
    if f_title is not None:
        d.text((x0 + 108, y0 + 13), title, font=f_title, fill=accent)


def draw_block_cursor(d: ImageDraw.ImageDraw, x: int, y: int, h: int, color, t: float) -> None:
    if int(t * 2.8) % 2 == 0:
        d.rectangle([x, y, x + max(12, h // 2), y + h], fill=color)


def composite_crt(base_arr: np.ndarray, overlay_rgba: Image.Image, fade: float = 1.0) -> bytes:
    """Apply subtle phosphor bloom + gentle scanlines + optional fade-to-black."""
    # Downscaled blur bloom for authentic glowing phosphor CRT look (fast on CPU)
    small = overlay_rgba.resize((480, 270), Image.Resampling.BILINEAR)
    bloom_small = small.filter(ImageFilter.GaussianBlur(radius=3.0))
    bloom = np.asarray(bloom_small.resize((1920, 1080), Image.Resampling.BILINEAR), dtype=np.float32)
    ov = np.asarray(overlay_rgba, dtype=np.float32)

    out = base_arr.astype(np.float32)
    oa = ov[:, :, 3:4] * (1.0 / 255.0)
    out = out * (1.0 - oa) + ov[:, :, :3] * oa
    # Additive phosphor halo scaled subtly so text stays razor-sharp
    ba = bloom[:, :, 3:4] * (0.28 / 255.0)
    out += bloom[:, :, :3] * ba
    # Gentle horizontal CRT scanlines (keeps x264 bitrate lean & clean!)
    out[1::2] *= 0.905
    if fade < 1.0:
        out *= fade
    return np.clip(out, 0, 255).astype(np.uint8).tobytes()


def build_launch_video() -> Path:
    W, H, FPS = 1920, 1080, 30
    vo_wav = MEDIA / "_launch_master_audio.wav"
    srt_path = MEDIA / "capn_jules_bag_of_tricks_launch.srt"
    out_mp4 = MEDIA / "capn_jules_bag_of_tricks_launch_1080p.mp4"

    print("[VIDEO] Synthesizing Kokoro voiceover (speed=1.06, CPU) + 80s synthwave...")
    total_dur, chunks = synth_voiceover(vo_wav, srt_path)
    n_frames = int(round(total_dur * FPS))
    print(f"[VIDEO] Master audio ready: {total_dur:.2f}s ({n_frames} frames)")
    for i, (st, en, txt) in enumerate(chunks, 1):
        print(f"  VO {i}: {st:5.2f}s -> {en:5.2f}s ({en - st:4.2f}s) | {txt[:66]}")

    s1_end = chunks[1][0]
    s2_end = chunks[2][0]
    s3_end = chunks[3][0]
    s4_end = chunks[4][0]
    s5_end = chunks[5][0]

    base_arr = make_crt_base(W, H)

    f_bar = font(FONT_MONO, 19)
    f_tag = font(FONT_MONO, 22)
    f_h1 = font(FONT_BOLD, 66)
    f_h2 = font(FONT_BOLD, 44)
    f_h3 = font(FONT_BOLD, 30)
    f_odo = font(FONT_MONO, 104)
    f_term = font(FONT_MONO, 24)
    f_term_lg = font(FONT_MONO, 30)
    f_term_sm = font(FONT_MONO_REG, 20)
    f_skull = font(FONT_MONO, 24)
    f_cart = font(FONT_MONO, 32)
    f_cart_sub = font(FONT_MONO_REG, 19)
    f_agent = font(FONT_BOLD, 28)

    ff_cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-vcodec", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
        "-i", str(vo_wav),
        "-i", str(srt_path),
        "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0",
        "-c:v", "libx264", "-preset", "medium", "-crf", "21",
        "-maxrate", "12M", "-bufsize", "24M",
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

    # Precomputed static node coordinates for WarGames radar (no overlapping labels)
    radar_nodes = [
        ("TV", 0.58, -0.95, 72, CRT_AMBER, False),
        ("OFFICE", 0.42, 0.25, 28, CRT_CYAN, False),
        ("DELL", 0.72, 1.35, 41, CRT_CYAN, False),
        ("ASUS", 0.50, 2.35, 11, CRT_GREEN, True),
        ("BOTPC", 0.76, -2.55, 34, CRT_CYAN, False),
        ("LAPTOP", 0.64, -1.78, 55, CRT_AMBER, False),
    ]

    companions = [
        ("ast-grep", "AST SEARCH", CRT_GREEN),
        ("difft", "CODE DIFF", CRT_CYAN),
        ("scc", "LOC STATS", CRT_AMBER),
        ("fd", "FAST FIND", CRT_GREEN),
        ("yq", "YAML / JSON", CRT_CYAN),
        ("sd", "REPLACE", CRT_AMBER),
        ("biome", "JS / TS LINT", CRT_GREEN),
        ("repomix", "REPO PACK", CRT_CYAN),
        ("serena", "LSP / MCP", CRT_AMBER),
    ]
    agents = ["Claude Code", "Antigravity", "Cursor", "Codex", "Grok", "Hermes"]

    def draw_centered_ov(d: ImageDraw.ImageDraw, text: str, y: int, fnt, fill):
        bb = d.textbbox((0, 0), text, font=fnt)
        tw = bb[2] - bb[0]
        d.text(((W - tw) // 2, y), text, font=fnt, fill=fill)

    def draw_top_bar(d: ImageDraw.ImageDraw, sec_label: str, t: float) -> None:
        d.rectangle([0, 0, W, 52], fill=(6, 18, 12, 235))
        d.line([(0, 52), (W, 52)], fill=CRT_GREEN_DIM, width=2)
        d.text((34, 14), "BAG-OS v2.2 // PIRATE MAINFRAME", font=f_bar, fill=CRT_GREEN)
        draw_centered_ov(d, sec_label, 14, f_bar, CRT_CYAN)
        tc = f"FTS5 OK  |  TC 00:{t:05.2f}"
        bb = d.textbbox((0, 0), tc, font=f_bar)
        d.text((W - (bb[2] - bb[0]) - 34, 14), tc, font=f_bar, fill=CRT_AMBER)

    for fi in range(n_frames):
        t = fi / FPS
        ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(ov)

        draw_tron_grid(d, W, H, t)

        if t < s1_end:
            # SCENE 1: BIOS / DIAL-UP BOOT & TOKEN BURN
            lt = t / max(0.1, s1_end)
            draw_top_bar(d, "SEC 01: BIOS BOOT & TOKEN BURN", t)
            draw_crt_window(d, (110, 84, 1810, 996), "BAG-OS v2.2 // PIRATE MAINFRAME // 2400 BAUD DIAL-UP", CRT_GREEN, f_title=f_tag)

            # Left: ASCII Jolly Roger pirate skull banner
            rrect(d, [148, 166, 704, 676], 12, (4, 14, 10, 230), outline=CRT_GREEN_MID, width=2)
            for si, sln in enumerate(SKULL_ASCII):
                d.text((196, 206 + si * 34), sln, font=f_skull, fill=CRT_GREEN)
            draw_centered_in(d, "CAP'N JULES MAINFRAME", 148, 704, 548, font(FONT_BOLD, 28), CRT_CYAN)
            draw_centered_in(d, "ZERO PIP DEPS  |  STDLIB", 148, 704, 594, f_term_sm, CRT_AMBER)

            # Right: naive agent meltdown log
            meltdown = [
                ("ATDT 555-BAG-V21 ... CONNECT 2400", CRT_CYAN),
                ("LOAD \"BLIND_AGENT.BAS\",8,1", CRT_GREEN),
                ("", CRT_WHITE),
                ("> find / -name '*.py' -o -name 'Cargo.toml'", CRT_AMBER),
                ("[SCANNING 100 REPOS ............ 13,642 TOK]", CRT_WHITE),
                ("> cat ~/.mcp/schemas/*.json", CRT_AMBER),
                ("[DUMPING 150 MCP SCHEMAS ....... +18,443 TOK]", CRT_RED),
                ("> tail -n 2000 build.log", CRT_AMBER),
                ("[SCROLLING ANSI STATIC ......... +7,845 TOK]", CRT_RED),
                ("READY? NO. ZERO CODE WRITTEN YET.", CRT_RED),
            ]
            max_chars = int(sum(len(txt) for txt, _ in meltdown) * min(1.0, lt * 1.9))
            used = 0
            lx, ly = 746, 178
            last_x, last_y = lx, ly
            for txt, col in meltdown:
                if used >= max_chars:
                    break
                show = txt[: max_chars - used]
                d.text((lx, ly), show, font=f_term, fill=col)
                last_x = lx + d.textbbox((0, 0), show, font=f_term)[2] + 6
                last_y = ly
                used += len(txt)
                ly += 48
            draw_block_cursor(d, last_x, last_y + 2, 24, CRT_GREEN, t)

            # Bottom flashing red CRT alert banner
            if lt > 0.24:
                pulse = 0.55 + 0.45 * math.sin(t * 14.0)
                border_c = (255, int(48 + 46 * pulse), int(62 + 40 * pulse), 255)
                fill_c = (int(48 + 18 * pulse), 10, 14, 240)
                rrect(d, [148, 720, 1772, 944], 14, fill_c, outline=border_c, width=4)
                draw_centered_in(d, "!! WARNING: 32,085 TOKENS BURNED BEFORE LINE 1 !!", 148, 1772, 766, font(FONT_BOLD, 44), CRT_RED)
                draw_centered_in(
                    d,
                    "13,642 manifest tokens  +  18,443 tool schema tokens  |  NO INDEX  |  NO CACHE",
                    148,
                    1772,
                    848,
                    f_term,
                    CRT_WHITE,
                )

        elif t < s2_end:
            # SCENE 2: SQLite FTS5 HYPER-SEARCH + -h ALARM
            lt = (t - s1_end) / max(0.1, s2_end - s1_end)
            draw_top_bar(d, "SEC 02: FTS5 HYPER-SEARCH & -h SHIELD", t)

            # Odometer strip
            roll = ease_out_expo(min(1.0, lt / 0.44))
            val = int(round(32085 - (32085 - 68) * roll))
            odo_col = CRT_RED if val > 5000 else (CRT_AMBER if val > 500 else CRT_GREEN)
            rrect(d, [110, 84, 1810, 326], 14, (6, 17, 12, 235), outline=odo_col, width=3)
            d.text((156, 108), "DIGITAL TOKEN ODOMETER  //  ./bin/bag bench --projects 100 --tools 150", font=f_tag, fill=CRT_MUTED)
            val_txt = f"{val:6,d}"
            d.text((156, 152), val_txt, font=f_odo, fill=odo_col)
            odo_end = 156 + d.textbbox((0, 0), val_txt, font=f_odo)[2]
            d.text((max(620, odo_end + 36), 174), "TOKENS", font=f_h2, fill=CRT_WHITE)
            pct = 99.8 * roll
            d.text((920, 158), f"{pct:5.1f}% SAVED  //  1.37 ms", font=font(FONT_BOLD, 42), fill=CRT_GREEN)
            d.text((920, 224), "32,085 -> 68 tokens  |  0.21% of original  |  100/100 mtime cached", font=f_term_sm, fill=CRT_CYAN)
            # Shrinking bar inside odometer strip
            rrect(d, [920, 266, 1756, 298], 6, (16, 28, 22, 255))
            frac = max(0.012, val / 32085.0)
            rrect(d, [920, 266, 920 + int((1756 - 920) * frac), 298], 6, odo_col)

            # Main terminal
            draw_crt_window(d, (110, 356, 1810, 748), "locations.json + tools.json + search.db (SQLite FTS5)", CRT_CYAN, f_title=f_tag)
            p2_term = [
                ("> bag find scene assembly", CRT_AMBER),
                ("[MATCH] scene_assembly -> /srv/projects/scene_assembly  (1.37 ms)", CRT_GREEN),
                ("  SQLite FTS5 BM25 + mtime cache (0 rescans, 0.19s warm SSH)", CRT_MUTED),
                ("", CRT_WHITE),
                ("> bag tool upscale", CRT_AMBER),
                ("[CLI] upscale_video.py  [runs-on-h] [gpu-heavy]", CRT_RED),
                ("  Static AST + regex scan only (never runs -h on live scripts)", CRT_CYAN),
            ]
            max_chars = int(sum(len(txt) for txt, _ in p2_term) * min(1.0, lt * 1.9))
            used = 0
            lx, ly = 154, 424
            cx_end, cy_end = lx, ly
            for txt, col in p2_term:
                if used >= max_chars:
                    break
                show = txt[: max_chars - used]
                d.text((lx, ly), show, font=f_term, fill=col)
                cx_end = lx + d.textbbox((0, 0), show, font=f_term)[2] + 6
                cy_end = ly
                used += len(txt)
                ly += 44
            draw_block_cursor(d, cx_end, cy_end + 2, 24, CRT_CYAN, t)

            # Flashing red alert flipping to neon green shield
            if lt < 0.56:
                blink = 0.5 + 0.5 * math.sin(t * 18.0)
                rrect(d, [110, 782, 1810, 976], 14, (int(56 + 22 * blink), 10, 14, 242), outline=CRT_RED, width=4)
                draw_centered_in(d, "!! ACCESS DENIED: script.py -h RUNS LIVE !!", 110, 1810, 824, font(FONT_BOLD, 48), CRT_RED)
                draw_centered_in(d, "Some shop scripts execute real writes if an agent blindly passes -h.", 110, 1810, 902, f_term, CRT_WHITE)
            else:
                rrect(d, [110, 782, 1810, 976], 14, (8, 42, 24, 242), outline=CRT_GREEN, width=4)
                draw_centered_in(d, "[SHIELDED BY STATIC AST FLAG: runs-on-h]", 110, 1810, 824, font(FONT_BOLD, 48), CRT_GREEN)
                draw_centered_in(d, "bag tool tags danger flags from AST + regex before any command runs.", 110, 1810, 902, f_term, CRT_WHITE)

        elif t < s3_end:
            # SCENE 3: SURGICAL CODE SLICING & NOISE KILLER
            lt = (t - s2_end) / max(0.1, s3_end - s2_end)
            draw_top_bar(d, "SEC 03: SURGICAL SLICING & NOISE KILLER", t)

            # Left panel: bag slice + bag diff
            draw_crt_window(d, (110, 86, 940, 868), "SURGICAL AST // SLICE + DIFF", CRT_CYAN, f_title=f_tag)
            # Slice card
            rrect(d, [144, 162, 906, 486], 12, (5, 15, 12, 235), outline=CRT_GREEN, width=2)
            d.text((174, 182), "bag slice", font=f_cart, fill=CRT_GREEN)
            d.text((544, 188), "89.4% SAVED", font=font(FONT_BOLD, 30), fill=CRT_AMBER)
            d.text((174, 234), "1,359 -> 144 tokens  (1 symbol + imports)", font=f_term_sm, fill=CRT_WHITE)
            rrect(d, [174, 274, 874, 298], 5, (64, 18, 22, 255))
            rrect(d, [174, 274, 174 + int(700 * 0.106), 298], 5, CRT_GREEN)
            d.text((174, 326), "> bag slice app/worker.py run_job", font=f_term_sm, fill=CRT_AMBER)
            d.text((174, 362), "from pathlib import Path", font=f_term_sm, fill=CRT_MUTED)
            d.text((174, 396), "def run_job(cfg):  # lines 42-79", font=f_term_sm, fill=CRT_GREEN)
            d.text((174, 430), "    ...  # skipped 1,215 unrelated tok", font=f_term_sm, fill=CRT_CYAN)

            # Diff card
            rrect(d, [144, 514, 906, 838], 12, (5, 15, 12, 235), outline=CRT_AMBER, width=2)
            d.text((174, 534), "bag diff", font=f_cart, fill=CRT_AMBER)
            d.text((544, 540), "98.9% SAVED", font=font(FONT_BOLD, 30), fill=CRT_GREEN)
            d.text((174, 586), "23,779 -> ~266 tokens  (lockfiles dropped)", font=f_term_sm, fill=CRT_WHITE)
            rrect(d, [174, 626, 874, 650], 5, (64, 18, 22, 255))
            rrect(d, [174, 626, 174 + max(12, int(700 * 0.011)), 650], 5, CRT_AMBER)
            d.text((174, 678), "> bag diff --max-tokens 300", font=f_term_sm, fill=CRT_AMBER)
            d.text((174, 714), "skip: package-lock.json, 2 binary PNGs", font=f_term_sm, fill=CRT_MUTED)
            d.text((174, 748), "fn build_manifest(): +14/-6 lines", font=f_term_sm, fill=CRT_GREEN)
            d.text((174, 782), "AST enclosing symbols stay intact", font=f_term_sm, fill=CRT_CYAN)

            # Right panel: bag log zapping progress-bar static into 1 clean green traceback
            draw_crt_window(d, (980, 86, 1810, 868), "NOISE KILLER // BAG LOG", CRT_GREEN, f_title=f_tag)
            d.text((1014, 158), "bag log", font=f_cart, fill=CRT_GREEN)
            d.text((1416, 164), "99.4% SAVED", font=font(FONT_BOLD, 30), fill=CRT_AMBER)
            d.text((1014, 210), "7,845 -> 48 tokens  (ANSI / \\r / err windows)", font=f_term_sm, fill=CRT_WHITE)
            rrect(d, [1014, 252, 1776, 838], 12, (4, 12, 9, 240), outline=CRT_RED if lt < 0.46 else CRT_GREEN, width=3)

            if lt < 0.48:
                static_rows = [
                    "\\x1b[33m[##........]  21% downloading pkg...",
                    "\\x1b[33m[####......]  43% compiling core.o",
                    "\\x1b[31mWARN retry 11/99 cache miss",
                    "\\x1b[33m[######....]  64% linking archive",
                    "\\x1b[33m[########..]  81% stripping symbols",
                    "\\x1b[32m[##########] 100% step 4 complete",
                    "\\x1b[31mWARN retry 12/99 backoff 0.5s",
                    "\\x1b[33m[###.......]  32% bundling assets",
                    "\\x1b[31mERROR KeyError: 'scene_id'",
                    "\\x1b[33m[#######...]  71% cleaning tmp...",
                    "\\x1b[33m[#########.]  92% packing layers",
                    "\\x1b[31mWARN spam repeated 418 times",
                ]
                scroll = int(t * 9.0)
                for ri in range(13):
                    txt = static_rows[(ri + scroll) % len(static_rows)]
                    col = CRT_RED if "ERROR" in txt or "WARN" in txt else (225, 118, 62)
                    d.text((1042, 276 + ri * 41), txt, font=f_term_sm, fill=col)
                # Horizontal cyan laser zap sweep
                if lt > 0.40:
                    zp = (lt - 0.40) / 0.08
                    zy = int(260 + zp * 568)
                    d.rectangle([1018, zy - 8, 1772, zy + 8], fill=CRT_CYAN)
                    d.line([(1018, zy), (1772, zy)], fill=CRT_WHITE, width=4)
            else:
                d.text((1046, 300), "> bag log build.log", font=f_term, fill=CRT_AMBER)
                d.text((1046, 366), "[ZAPPED 418 ANSI / PROGRESS LINES]", font=f_term, fill=CRT_CYAN)
                rrect(d, [1042, 444, 1748, 616], 10, (8, 36, 22, 240), outline=CRT_GREEN, width=3)
                d.text((1068, 474), "ERR line 142: KeyError('scene_id')", font=font(FONT_MONO, 25), fill=CRT_GREEN)
                d.text((1068, 522), "  in render_cut() -> aborting cleanly", font=f_term, fill=CRT_WHITE)
                d.text((1068, 566), "  (real traceback preserved verbatim)", font=f_term_sm, fill=CRT_MUTED)
                d.text((1046, 676), "48 tokens total (99.4% noise removed)", font=f_term, fill=CRT_GREEN)
                d.text((1046, 728), "One glance. Zero scrolling.", font=f_term_sm, fill=CRT_AMBER)

            # Bottom telemetry bar with bag json
            rrect(d, [110, 896, 1810, 992], 12, (6, 17, 12, 235), outline=CRT_CYAN_DIM, width=2)
            draw_centered_in(
                d,
                "> bag json response.json   |   985 -> 107 tokens (89.1% saved)   |   Instant schema peek",
                110,
                1810,
                930,
                f_term,
                CRT_CYAN,
            )

        elif t < s4_end:
            # SCENE 4: WARGAMES NORAD FLEET RADAR & GPU LOCK
            lt = (t - s3_end) / max(0.1, s4_end - s3_end)
            draw_top_bar(d, "SEC 04: NORAD FLEET RADAR & GPU LOCK", t)

            draw_crt_window(d, (110, 86, 1020, 994), "NORAD FLEET RADAR // bag fleet pick", CRT_GREEN, f_title=f_tag)
            rcx, rcy, rmax = 565, 536, 315
            # Radar rings & crosshairs
            for frac in (0.25, 0.50, 0.75, 1.0):
                rr = int(rmax * frac)
                d.ellipse([rcx - rr, rcy - rr, rcx + rr, rcy + rr], outline=CRT_GREEN_MID if frac == 1.0 else CRT_GREEN_DIM, width=2 if frac == 1.0 else 1)
            d.line([(rcx - rmax - 20, rcy), (rcx + rmax + 20, rcy)], fill=CRT_GREEN_DIM, width=1)
            d.line([(rcx, rcy - rmax - 20), (rcx, rcy + rmax + 20)], fill=CRT_GREEN_DIM, width=1)
            # Outer degree ticks
            for deg in range(0, 360, 15):
                ang = math.radians(deg)
                r0 = rmax - (12 if deg % 45 == 0 else 6)
                d.line(
                    [(rcx + r0 * math.cos(ang), rcy + r0 * math.sin(ang)), (rcx + rmax * math.cos(ang), rcy + rmax * math.sin(ang))],
                    fill=CRT_GREEN_MID if deg % 90 == 0 else CRT_GREEN_DIM,
                    width=2 if deg % 90 == 0 else 1,
                )

            # Rotating phosphor sweep beam with fading trail
            sweep_ang = t * 2.45
            for k in range(18):
                a_back = sweep_ang - k * 0.045
                alpha = int(135 * (1.0 - k / 18.0) ** 1.7)
                ex = rcx + rmax * math.cos(a_back)
                ey = rcy + rmax * math.sin(a_back)
                d.line([(rcx, rcy), (ex, ey)], fill=(57, 255, 138, alpha), width=6 if k < 3 else 4)
            d.line([(rcx, rcy), (rcx + rmax * math.cos(sweep_ang), rcy + rmax * math.sin(sweep_ang))], fill=CRT_WHITE, width=3)

            # Plot the 6 fleet nodes
            for name, r_frac, ang, load_pct, col, is_pick in radar_nodes:
                nx = int(rcx + rmax * r_frac * math.cos(ang))
                ny = int(rcy + rmax * r_frac * math.sin(ang))
                if is_pick and lt > 0.30:
                    pr = 18 + int(8 * math.sin(t * 10.0))
                    d.ellipse([nx - pr, ny - pr, nx + pr, ny + pr], outline=CRT_GREEN, width=3)
                    d.line([(nx - pr - 8, ny), (nx + pr + 8, ny)], fill=CRT_GREEN, width=2)
                    d.line([(nx, ny - pr - 8), (nx, ny + pr + 8)], fill=CRT_GREEN, width=2)
                d.ellipse([nx - 8, ny - 8, nx + 8, ny + 8], fill=col, outline=CRT_WHITE, width=2)
                lbl = f"{name} ({load_pct}%)"
                lx = nx + 16 if nx < rcx + 80 else nx - 16 - d.textbbox((0, 0), lbl, font=f_term_sm)[2]
                ly = ny - 12
                d.text((lx, ly), lbl, font=f_term_sm, fill=CRT_GREEN if (is_pick and lt > 0.30) else col)

            status_txt = "LOCK: ASUS (11% CPU)  |  0.19s warm SSH" if lt > 0.30 else "SCANNING 6 FLEET NODES..."
            draw_centered_in(d, status_txt, 110, 1020, 916, f_term, CRT_GREEN if lt > 0.30 else CRT_CYAN)

            # Right column: 3 hardware status modules
            # 1) Animated glowing padlock (bag guard --lock gpu)
            locked = lt >= 0.35
            lock_col = CRT_GREEN if locked else CRT_AMBER
            draw_crt_window(d, (1054, 86, 1810, 404), "bag guard --lock gpu", lock_col, f_title=f_tag)
            # Padlock graphic centered left inside module
            px, py = 1172, 232
            snap = ease_out_cubic(min(1.0, max(0.0, (lt - 0.20) / 0.16)))
            shackle_lift = int((1.0 - snap) * 26)
            d.arc([px - 38, py - 76 - shackle_lift, px + 38, py - 2 - shackle_lift], 180, 360, fill=lock_col, width=10)
            d.line([(px - 38, py - 39 - shackle_lift), (px - 38, py - 6 - shackle_lift)], fill=lock_col, width=10)
            d.line([(px + 38, py - 39 - shackle_lift), (px + 38, py - 6)], fill=lock_col, width=10)
            rrect(d, [px - 52, py - 8, px + 52, py + 76], 12, (12, 34, 22, 255), outline=lock_col, width=4)
            d.ellipse([px - 10, py + 18, px + 10, py + 38], fill=lock_col)
            d.polygon([(px - 5, py + 32), (px + 5, py + 32), (px + 9, py + 56), (px - 9, py + 56)], fill=lock_col)

            d.text((1268, 188), "LOCKED [PEP-446 FLOCK]" if locked else "ACQUIRING MUTEX...", font=font(FONT_BOLD, 30), fill=lock_col)
            d.text((1268, 240), "Heavy GPU/CPU renders queue cleanly.", font=f_term_sm, fill=CRT_WHITE)
            d.text((1268, 274), "Zero colliding jobs or OOM crashes.", font=f_term_sm, fill=CRT_MUTED)
            d.text((1268, 320), "nice -n 19  |  RAM floor guard", font=f_term_sm, fill=CRT_CYAN)

            # 2) bag scrub ALL CLEAR
            draw_crt_window(d, (1054, 434, 1810, 698), "bag scrub --staged", CRT_GREEN, f_title=f_tag)
            led_on = int(t * 4.0) % 2 == 0
            d.ellipse([1094, 528, 1126, 560], fill=CRT_GREEN if led_on else CRT_GREEN_MID, outline=CRT_WHITE, width=2)
            d.text((1154, 514), "ALL CLEAR // 0 LEAKED KEYS", font=font(FONT_BOLD, 34), fill=CRT_GREEN)
            d.text((1154, 574), "Blocks API tokens, .env values, and junk", font=f_term_sm, fill=CRT_WHITE)
            d.text((1154, 608), "inside pre-commit hooks before you push.", font=f_term_sm, fill=CRT_MUTED)

            # 3) bag media ALL CLEAR
            draw_crt_window(d, (1054, 728, 1810, 994), "bag media clip.mp4", CRT_CYAN, f_title=f_tag)
            d.ellipse([1094, 822, 1126, 854], fill=CRT_CYAN if not led_on else CRT_GREEN, outline=CRT_WHITE, width=2)
            d.text((1154, 808), "ALL CLEAR // H.264 L4.1", font=font(FONT_BOLD, 34), fill=CRT_CYAN)
            d.text((1154, 868), "4-line ffprobe card, Annex A bitrate check,", font=f_term_sm, fill=CRT_WHITE)
            d.text((1154, 902), "and contact sheet proof for every render.", font=f_term_sm, fill=CRT_MUTED)

        elif t < s5_end:
            # SCENE 5: 9 OPEN-SOURCE COMPANION POWER-UPS (ARCADE CARTRIDGE DECK)
            lt = (t - s4_end) / max(0.1, s5_end - s4_end)
            draw_top_bar(d, "SEC 05: 6 AGENTS + 9 COMPANION CARTRIDGES", t)
            draw_centered_ov(d, "ONE SNIPPET. SIX AGENTS. NINE POWER-UPS.", 76, font(FONT_BOLD, 48), CRT_WHITE)
            draw_centered_ov(d, "AGENTS_SNIPPET.md + agent skill  |  Zero extra pip packages", 140, f_tag, CRT_AMBER)

            # Top shelf: 6 agents
            aw, ah, agap = 266, 76, 20
            ax0 = (W - (aw * 6 + agap * 5)) // 2
            for ai, aname in enumerate(agents):
                ax = ax0 + ai * (aw + agap)
                lit = lt * 8.0 > ai * 0.6
                ac = CRT_CYAN if lit else CRT_CYAN_DIM
                rrect(d, [ax, 198, ax + aw, 198 + ah], 10, (6, 20, 24, 235), outline=ac, width=3 if lit else 2)
                draw_centered_in(d, aname, ax, ax + aw, 220, f_agent, CRT_WHITE if lit else CRT_MUTED)

            # 3x3 arcade ROM cartridge deck
            cw, ch, gx, gy = 532, 166, 36, 28
            cx0 = (W - (cw * 3 + gx * 2)) // 2
            cy0 = 324
            for ci, (cname, crole, ccol) in enumerate(companions):
                row = ci // 3
                col_i = ci % 3
                cx = cx0 + col_i * (cw + gx)
                cy = cy0 + row * (ch + gy)
                lit = lt * 10.5 > ci
                ec = ccol if lit else (28, 48, 40)
                bg = (8, 22, 17, 238) if lit else (5, 12, 10, 210)
                # Notched cartridge body
                rrect(d, [cx, cy, cx + cw, cy + ch], 12, bg, outline=ec, width=4 if lit else 2)
                # Cartridge top label slot notch
                d.rectangle([cx + 26, cy + 16, cx + cw - 26, cy + 40], fill=(4, 12, 9, 255), outline=ec, width=1)
                led = ccol if lit else (34, 48, 42)
                d.ellipse([cx + 38, cy + 22, cx + 52, cy + 36], fill=led)
                d.text((cx + 66, cy + 18), f"CART-0{ci + 1} // {'READY' if lit else 'LOAD '}", font=font(FONT_MONO_REG, 15), fill=ec)
                d.text((cx + 34, cy + 62), cname, font=font(FONT_MONO, 40), fill=CRT_WHITE if lit else CRT_MUTED)
                d.text((cx + 34, cy + 116), crole, font=f_cart_sub, fill=ec)

            rrect(d, [110, 916, 1810, 992], 12, (6, 17, 12, 235), outline=CRT_GREEN_DIM, width=2)
            draw_centered_in(
                d,
                "Install only the companion CLIs you already use  |  bag doctor checks every index & binary",
                110,
                1810,
                940,
                f_term,
                CRT_GREEN,
            )

        else:
            # SCENE 6: CLASSIC 80s OUTRO TERMINAL
            lt = (t - s5_end) / max(0.1, total_dur - s5_end)
            draw_top_bar(d, "SEC 06: CLONE, INSTALL & RUN", t)

            draw_centered_ov(d, "32,085  ->  68 TOKENS", 94, font(FONT_BOLD, 74), CRT_GREEN)
            draw_centered_ov(d, "99.8% SAVED  //  1.37 ms SQLite FTS5  //  0.19s WARM FLEET", 184, f_tag, CRT_CYAN)

            draw_crt_window(d, (110, 246, 1810, 748), "CAP'N JULES' BAG OF TRICKS v2.2 // SIGN-OFF", CRT_GREEN, f_title=f_tag)
            out_lines = [
                ("> git clone https://github.com/jollyroger1480/", CRT_AMBER),
                ("    capn-jules-bag-of-tricks.git", CRT_AMBER),
                ("> ./install.sh && bag bench", CRT_GREEN),
                ("", CRT_WHITE),
                ("[OK] 32,085 -> 68 tokens (99.8% saved // 1.37 ms FTS5)", CRT_CYAN),
                ("[OK] slice -89.4%  |  diff -98.9%  |  log -99.4%", CRT_CYAN),
                ("[READY] HAPPY HACKING, CAPTAIN.", CRT_GREEN),
            ]
            max_chars = int(sum(len(txt) for txt, _ in out_lines) * min(1.0, lt * 1.65))
            used = 0
            lx, ly = 160, 336
            last_x, last_y = lx, ly
            for txt, col in out_lines:
                if used >= max_chars:
                    break
                show = txt[: max_chars - used]
                d.text((lx, ly), show, font=f_term_lg, fill=col)
                last_x = lx + d.textbbox((0, 0), show, font=f_term_lg)[2] + 8
                last_y = ly
                used += len(txt)
                ly += 54
            draw_block_cursor(d, last_x, last_y + 4, 30, CRT_GREEN, t)

            rrect(d, [180, 796, 1740, 956], 14, (6, 20, 14, 240), outline=CRT_AMBER, width=3)
            draw_centered_in(d, "MIT LICENSE  //  ZERO PIP DEPS  //  @jollyroger1480", 180, 1740, 826, font(FONT_BOLD, 38), CRT_AMBER)
            draw_centered_in(
                d,
                "Python 3.9+ stdlib  |  Daily 4:15 AM timer via ./install.sh --systemd",
                180,
                1740,
                894,
                f_term,
                CRT_WHITE,
            )

        # Bottom phosphor progress bar
        prog_w = int(W * (t / total_dur))
        d.rectangle([0, H - 8, prog_w, H], fill=CRT_GREEN)
        if prog_w > 6:
            d.rectangle([max(0, prog_w - 14), H - 8, prog_w, H], fill=CRT_AMBER)

        fade = 1.0
        if t > total_dur - 0.85:
            fade = max(0.0, (total_dur - t) / 0.85)
        proc.stdin.write(composite_crt(base_arr, ov, fade=fade))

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
