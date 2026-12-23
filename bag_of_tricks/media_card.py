"""Compact 4-line ffprobe media spec card + contact sheet & crop (`bag media`).

Reports resolution, FPS (CFR vs VFR), codec, profile@level, bitrate with an
accurate H.264 Annex A Level bitrate check (High=1.0x, High 10=2.4x,
High 4:2:2/4:4:4=3.2x, Main/Baseline=0.8x), color/pix_fmt/duration/size,
audio stream summary, and subtitle languages.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

# H.264 High profile MaxBR in Mbps (ITU-T H.264 Annex A Table A-1, where
# cpbBrVclFactor is 1500 for High vs 1200 for Baseline/Main/Extended).
# Exact Table A-1 / A.3.3 multipliers relative to High (1500):
#   Baseline/Main/Extended: 1200 / 1500 = 0.8x  (L6.2 =  800 Mbps)
#   High:                   1500 / 1500 = 1.0x  (L6.2 = 1000 Mbps)
#   High 10:                3600 / 1500 = 2.4x  (L6.2 = 2400 Mbps)
#   High 4:2:2:             4800 / 1500 = 3.2x  (L6.2 = 3200 Mbps)
#   High 4:4:4 Predictive:  4800 / 1500 = 3.2x  (L6.2 = 3200 Mbps)
H264_HIGH_MAX_MBPS: dict[int, float] = {
    10: 0.08,
    11: 0.24,
    12: 0.48,
    13: 0.96,
    20: 2.5,
    21: 5.0,
    22: 5.0,
    30: 12.5,
    31: 17.5,
    32: 25.0,
    40: 25.0,
    41: 62.5,
    42: 62.5,
    50: 168.75,
    51: 300.0,
    52: 300.0,
    60: 300.0,
    61: 600.0,
    62: 1000.0,
}

_BITRATE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([kKmMgG]?)(?:b(?:ps|/s)?)?\s*$")
_BITRATE_MULT = {"": 1.0, "k": 1_000.0, "m": 1_000_000.0, "g": 1_000_000_000.0}


def _safe_resolve(path: Path) -> Path:
    raw = str(path)
    if "\x00" in raw:
        raise ValueError("Path contains NUL byte")
    return path.resolve()


def _parse_bitrate_bps(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    s = str(raw).strip()
    if not s:
        return None
    m = _BITRATE_RE.match(s)
    if not m:
        return None
    bps = int(round(float(m.group(1)) * _BITRATE_MULT[m.group(2).lower()]))
    return bps if bps > 0 else None


def _h264_profile_multiplier(profile: str) -> float:
    low = (profile or "").strip().lower()
    if "4:4:4" in low:
        # High 4:4:4 Predictive: cpbBrVclFactor 4800 (3.2x High's 1500)
        return 3.2
    if "4:2:2" in low:
        # High 4:2:2: cpbBrVclFactor 4800 (3.2x High's 1500)
        return 3.2
    if "high 10" in low:
        # High 10: cpbBrVclFactor 3600 (2.4x High's 1500)
        return 2.4
    if "high" in low:
        return 1.0
    if any(k in low for k in ("main", "baseline", "extended")):
        # Baseline/Main/Extended: cpbBrVclFactor 1200 (0.8x High's 1500)
        return 0.8
    return 1.0


def check_h264_level_bitrate(
    codec_name: str,
    profile: str,
    level: Any,
    bit_rate_raw: Any,
    *,
    bitrate_source: str = "stream",
) -> dict[str, Any]:
    """Validate an H.264 stream bitrate against Annex A Table A-1 caps.

    Guards against unknown ffprobe levels (e.g. -99) and non-numeric bit_rate
    strings (e.g. "N/A"). Container-only fallback produces WARN instead of FAIL.
    """
    out: dict[str, Any] = {
        "checked": False,
        "status": "N/A",
        "bitrate_mbps": None,
        "cap_mbps": None,
        "multiplier": None,
        "source": bitrate_source,
        "note": "",
    }
    br_bps = _parse_bitrate_bps(bit_rate_raw)
    if br_bps is None:
        return out
    mbps = br_bps / 1_000_000.0
    out["bitrate_mbps"] = round(mbps, 2)

    if (codec_name or "").lower() not in ("h264", "avc", "avc1"):
        return out
    try:
        lvl = int(level)
    except (TypeError, ValueError):
        return out
    if lvl <= 0 or lvl not in H264_HIGH_MAX_MBPS:
        return out

    mult = _h264_profile_multiplier(profile)
    cap = H264_HIGH_MAX_MBPS[lvl] * mult
    out["checked"] = True
    out["cap_mbps"] = round(cap, 2)
    out["multiplier"] = mult

    if mbps <= cap:
        out["status"] = "OK"
        out["note"] = f"OK <= {cap:.2f} Mbps"
    elif bitrate_source == "container":
        out["status"] = "WARN"
        out["note"] = f"WARN container {mbps:.2f} > {cap:.2f} Mbps"
    else:
        out["status"] = "FAIL"
        out["note"] = f"FAIL {mbps:.2f} > {cap:.2f} Mbps"
    return out


def _parse_fps(rate_str: str | None) -> float | None:
    if not rate_str or rate_str in ("0/0", "N/A"):
        return None
    if "/" in rate_str:
        num_s, den_s = rate_str.split("/", 1)
        try:
            num, den = float(num_s), float(den_s)
        except ValueError:
            return None
        return (num / den) if den > 0 else None
    try:
        val = float(rate_str)
        return val if val > 0 else None
    except ValueError:
        return None


def _fmt_duration(sec: float | None) -> str:
    if sec is None or sec < 0:
        return "unknown"
    total_tenths = round(sec * 10)
    total_sec, tenth = divmod(total_tenths, 10)
    h, rem = divmod(total_sec, 3600)
    m, s = divmod(rem, 60)
    h_str = f"{h:02d}" if h < 100 else str(h)
    return f"{h_str}:{m:02d}:{s:02d}.{tenth}"


def _fmt_level(level: Any) -> str:
    try:
        lvl = int(level)
    except (TypeError, ValueError):
        return "unknown"
    if lvl <= 0:
        return "unknown"
    return f"L{lvl // 10}.{lvl % 10}"


def parse_ffprobe_card(media_path: Path, probe: dict[str, Any]) -> dict[str, Any]:
    fmt = probe.get("format") or {}
    streams = probe.get("streams") or []

    v_stream = next((s for s in streams if s.get("codec_type") == "video" and s.get("disposition", {}).get("attached_pic") != 1), None)
    a_streams = [s for s in streams if s.get("codec_type") == "audio"]
    s_streams = [s for s in streams if s.get("codec_type") == "subtitle"]

    dur: float | None = None
    dur_raw = fmt.get("duration") or (v_stream.get("duration") if v_stream else None)
    if dur_raw not in (None, "", "N/A"):
        try:
            dur = float(dur_raw)
        except ValueError:
            dur = None

    size_mb: float | None = None
    size_raw = fmt.get("size")
    if size_raw is not None and str(size_raw).isdigit():
        size_mb = round(int(size_raw) / (1024 * 1024), 2)
    elif media_path.is_file():
        size_mb = round(media_path.stat().st_size / (1024 * 1024), 2)

    if v_stream:
        width = v_stream.get("width")
        height = v_stream.get("height")
        res = f"{width}x{height}" if width and height else "unknown"
        avg_fps = _parse_fps(v_stream.get("avg_frame_rate"))
        r_fps = _parse_fps(v_stream.get("r_frame_rate"))
        if avg_fps and r_fps:
            fps_mode = "CFR" if abs(avg_fps - r_fps) <= 0.05 else "VFR"
            fps_val = round(avg_fps, 2)
        elif avg_fps or r_fps:
            fps_mode = "CFR"
            fps_val = round((avg_fps or r_fps) or 0.0, 2)
        else:
            fps_mode = "?"
            fps_val = None
        codec = str(v_stream.get("codec_name") or "unknown")
        profile = str(v_stream.get("profile") or "")
        level = v_stream.get("level")
        level_str = _fmt_level(level)

        v_br = v_stream.get("bit_rate")
        f_br = fmt.get("bit_rate")
        if _parse_bitrate_bps(v_br) is not None:
            br_raw, br_src = v_br, "stream"
        elif _parse_bitrate_bps(f_br) is not None:
            br_raw, br_src = f_br, "container"
        else:
            br_raw, br_src = None, "none"

        h264_check = check_h264_level_bitrate(codec, profile, level, br_raw, bitrate_source=br_src)
        color_space = str(v_stream.get("color_space") or "unknown")
        color_prim = str(v_stream.get("color_primaries") or "unknown")
        color_tr = str(v_stream.get("color_transfer") or "unknown")
        pix_fmt = str(v_stream.get("pix_fmt") or "unknown")
    else:
        res = "no-video"
        fps_val = None
        fps_mode = "?"
        codec = "none"
        profile = ""
        level = None
        level_str = "unknown"
        br_src = "none"
        h264_check = {
            "checked": False,
            "status": "N/A",
            "bitrate_mbps": None,
            "cap_mbps": None,
            "multiplier": None,
            "source": "none",
            "note": "",
        }
        color_space = color_prim = color_tr = pix_fmt = "n/a"

    if profile and level_str != "unknown":
        prof_lvl = f"{profile}@{level_str}"
    elif profile:
        prof_lvl = profile
    else:
        prof_lvl = level_str
    fps_str = f"{fps_val:.2f} fps ({fps_mode})" if fps_val is not None else "unknown fps"
    if h264_check["bitrate_mbps"] is not None:
        src_tag = " [container]" if br_src == "container" else ""
        if h264_check["checked"]:
            br_part = f"{h264_check['bitrate_mbps']:.2f} Mbps{src_tag} [{h264_check['note']}]"
        else:
            br_part = f"{h264_check['bitrate_mbps']:.2f} Mbps{src_tag}"
    else:
        br_part = "bitrate N/A"

    audio_parts: list[str] = []
    for a in a_streams:
        ac = str(a.get("codec_name") or "?")
        ch = a.get("channels")
        sr = a.get("sample_rate")
        ch_s = f"{ch}ch" if ch else "?ch"
        sr_s = f"{sr} Hz" if sr else "? Hz"
        audio_parts.append(f"{ac} {ch_s} {sr_s}")
    audio_line = ", ".join(audio_parts) if audio_parts else "none"

    sub_langs: list[str] = []
    for s in s_streams:
        lang = ((s.get("tags") or {}).get("language") or "und").strip()
        sub_langs.append(lang)
    subs_line = ", ".join(sub_langs) if sub_langs else "none"

    size_str = f"{size_mb:.2f} MB" if size_mb is not None else "unknown"
    line1 = f"{media_path.name} | {res} | {fps_str} | {codec} {prof_lvl} | {br_part}"
    line2 = f"Color: {color_space}/{color_prim}/{color_tr} | pix_fmt: {pix_fmt} | Dur: {_fmt_duration(dur)} | Size: {size_str}"
    line3 = f"Audio: {audio_line}"
    line4 = f"Subs: {subs_line}"
    card_text = "\n".join((line1, line2, line3, line4)) + "\n"

    return {
        "file": str(media_path),
        "resolution": res,
        "fps": fps_val,
        "fps_mode": fps_mode,
        "codec": codec,
        "profile": profile,
        "level": level,
        "bitrate_mbps": h264_check["bitrate_mbps"],
        "bitrate_source": br_src,
        "h264_check": h264_check,
        "color_space": color_space,
        "color_primaries": color_prim,
        "color_transfer": color_tr,
        "pix_fmt": pix_fmt,
        "duration_sec": round(dur, 3) if dur is not None else None,
        "size_mb": size_mb,
        "audio": audio_parts,
        "subtitles": sub_langs,
        "text": card_text,
    }


def generate_contact_sheet(media_path: Path, out_path: Path, duration_sec: float | None) -> tuple[bool, str]:
    try:
        src = _safe_resolve(media_path)
        dst = _safe_resolve(out_path)
    except (OSError, ValueError) as exc:
        return False, f"Invalid path: {exc}"
    if not src.is_file():
        return False, f"File not found: {src}"
    if not shutil.which("ffmpeg"):
        return False, "ffmpeg not found on PATH"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_file() and dst != src:
        dst.unlink()  # an old image must not pass for this run's result
    dur = max(float(duration_sec or 1.0), 0.5)
    fps_val = min(16.0 / dur, 30.0)
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(src),
        "-vf", f"fps={fps_val:.6f},scale=320:-2,tile=4x4",
        "-frames:v", "1", "-q:v", "3",
        str(dst),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    if proc.returncode != 0:
        return False, proc.stderr.strip() or f"ffmpeg exited {proc.returncode}"
    if not dst.is_file() or dst.stat().st_size == 0:
        # ffmpeg exits 0 when the seek point is past the end and no frame was written.
        return False, "ffmpeg wrote no image (is the time past the end of the file?)"
    return True, str(dst)


def generate_center_crop(
    media_path: Path,
    out_path: Path,
    duration_sec: float | None,
    *,
    at_sec: float | None = None,
) -> tuple[bool, str]:
    try:
        src = _safe_resolve(media_path)
        dst = _safe_resolve(out_path)
    except (OSError, ValueError) as exc:
        return False, f"Invalid path: {exc}"
    if not src.is_file():
        return False, f"File not found: {src}"
    if not shutil.which("ffmpeg"):
        return False, "ffmpeg not found on PATH"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_file() and dst != src:
        dst.unlink()  # an old image must not pass for this run's result
    if at_sec is None:
        ts = max(0.0, float(duration_sec or 0.0) * 0.35)
    else:
        ts = max(0.0, float(at_sec))
    vf = "crop=min(iw\\,640):min(ih\\,360):(iw-min(iw\\,640))/2:(ih-min(ih\\,360))/2"
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-ss", f"{ts:.3f}",
        "-i", str(src),
        "-frames:v", "1",
        "-vf", vf,
        str(dst),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    if proc.returncode != 0:
        return False, proc.stderr.strip() or f"ffmpeg exited {proc.returncode}"
    if not dst.is_file() or dst.stat().st_size == 0:
        # ffmpeg exits 0 when the seek point is past the end and no frame was written.
        return False, "ffmpeg wrote no image (is the time past the end of the file?)"
    return True, str(dst)


def inspect_media(
    media_path: Path,
    *,
    sheet_out: Path | None = None,
    crop_out: Path | None = None,
    at_sec: float | None = None,
) -> dict[str, Any]:
    try:
        src = _safe_resolve(media_path)
        resolved_sheet = _safe_resolve(sheet_out) if sheet_out is not None else None
        resolved_crop = _safe_resolve(crop_out) if crop_out is not None else None
    except (OSError, ValueError) as exc:
        return {"file": str(media_path), "error": f"Invalid path: {exc}"}

    if not src.exists():
        return {"file": str(src), "error": f"File not found: {src}"}
    if not src.is_file():
        return {"file": str(src), "error": f"Not a file: {src}"}
    if not shutil.which("ffprobe"):
        return {"file": str(src), "error": "ffprobe not found on PATH (install ffmpeg to use `bag media`)."}

    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(src)],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"file": str(src), "error": f"ffprobe failed: {exc}"}

    if proc.returncode != 0:
        return {"file": str(src), "error": proc.stderr.strip() or f"ffprobe exited {proc.returncode}"}

    try:
        probe = json.loads(proc.stdout)
    except ValueError as exc:
        return {"file": str(src), "error": f"Invalid ffprobe JSON: {exc}"}

    card = parse_ffprobe_card(src, probe)
    extras: list[str] = []
    errors: list[str] = []
    if resolved_sheet is not None:
        ok, msg = generate_contact_sheet(src, resolved_sheet, card["duration_sec"])
        card["sheet"] = {"ok": ok, "path": str(resolved_sheet) if ok else None, "error": None if ok else msg}
        extras.append(f"Sheet: {msg}" if ok else f"Sheet ERROR: {msg}")
        if not ok:
            errors.append(f"sheet failed: {msg}")
    if resolved_crop is not None:
        ok, msg = generate_center_crop(src, resolved_crop, card["duration_sec"], at_sec=at_sec)
        card["crop"] = {"ok": ok, "path": str(resolved_crop) if ok else None, "error": None if ok else msg}
        extras.append(f"Crop: {msg}" if ok else f"Crop ERROR: {msg}")
        if not ok:
            errors.append(f"crop failed: {msg}")
    if errors:
        card["error"] = "; ".join(errors)
    if extras:
        card["text"] = card["text"] + "\n".join(extras) + "\n"
    return card
