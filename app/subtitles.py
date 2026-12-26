from __future__ import annotations

import asyncio
import html
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yt_dlp

from app.services import (
    VIDEO_SUPPORTED_SERVICES,
    _yt_dlp_base_opts,
    detect_service,
    resolve_yt_cookies_file,
    validate_url,
)
from app.tagger import sanitize_filename

LANG_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,24}$")
VTT_TS_RE = re.compile(
    r"(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{3})"
)
INLINE_TAG_RE = re.compile(r"<[^>]+>")
MULTI_SPACE_RE = re.compile(r"[ \t]+")

PREFERRED_LANG_ORDER = ("ru", "en", "uk", "es", "de", "fr", "it", "pt", "ja", "ko", "zh")

COMMON_LANG_NAMES = {
    "ru": "Русский",
    "en": "English",
    "uk": "Українська",
    "be": "Беларуская",
    "es": "Español",
    "de": "Deutsch",
    "fr": "Français",
    "it": "Italiano",
    "pt": "Português",
    "pl": "Polski",
    "tr": "Türkçe",
    "ja": "日本語",
    "ko": "한국어",
    "zh": "中文",
    "zh-Hans": "中文 (简体)",
    "zh-Hant": "中文 (繁體)",
    "ar": "العربية",
    "hi": "हिन्दी",
}


@dataclass
class SubtitleCue:
    start_ms: int
    end_ms: int
    text: str


def _ts_parts_to_ms(h: str | None, m: str, s: str, ms: str) -> int:
    return ((int(h or 0) * 3600) + (int(m) * 60) + int(s)) * 1000 + int(ms)


def _ms_to_srt_ts(ms: int) -> str:
    ms = max(0, int(ms))
    hours = ms // 3_600_000
    rem = ms % 3_600_000
    mins = rem // 60_000
    rem %= 60_000
    secs = rem // 1000
    millis = rem % 1000
    return f"{hours:02d}:{mins:02d}:{secs:02d},{millis:03d}"


def _ms_to_txt_ts(ms: int) -> str:
    sec = max(0, int(ms) // 1000)
    hours = sec // 3600
    mins = (sec % 3600) // 60
    rem = sec % 60
    if hours > 0:
        return f"{hours}:{mins:02d}:{rem:02d}"
    return f"{mins:02d}:{rem:02d}"


def _clean_cue_text(raw: str) -> str:
    text = INLINE_TAG_RE.sub("", raw)
    text = html.unescape(text)
    lines = []
    for line in text.splitlines():
        cleaned = MULTI_SPACE_RE.sub(" ", line).strip()
        if cleaned:
            lines.append(cleaned)
    return "\n".join(lines).strip()


def parse_subtitles_to_cues(raw_text: str) -> list[SubtitleCue]:
    """Parse WebVTT or SRT subtitle text into clean, deduplicated SubtitleCue entries."""
    if not raw_text or not raw_text.strip():
        return []

    text = raw_text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    blocks = re.split(r"\n\s*\n", text)
    raw_cues: list[SubtitleCue] = []

    for block in blocks:
        lines = [ln.rstrip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        first = lines[0].strip()
        if first.startswith(("WEBVTT", "NOTE", "STYLE", "REGION", "Kind:", "Language:")):
            # Some VTT headers have metadata lines right after WEBVTT; skip header blocks without timestamps.
            ts_idx = next((i for i, ln in enumerate(lines) if VTT_TS_RE.search(ln)), None)
            if ts_idx is None:
                continue
        else:
            ts_idx = next((i for i, ln in enumerate(lines) if VTT_TS_RE.search(ln)), None)
            if ts_idx is None:
                continue

        m = VTT_TS_RE.search(lines[ts_idx])
        if not m:
            continue
        start_ms = _ts_parts_to_ms(m.group(1), m.group(2), m.group(3), m.group(4))
        end_ms = _ts_parts_to_ms(m.group(5), m.group(6), m.group(7), m.group(8))
        if end_ms <= start_ms:
            end_ms = start_ms + 1000

        body = _clean_cue_text("\n".join(lines[ts_idx + 1 :]))
        if not body:
            continue
        raw_cues.append(SubtitleCue(start_ms=start_ms, end_ms=end_ms, text=body))

    # Deduplicate rolling auto-caption overlap (common in YouTube VTT auto-captions).
    deduped: list[SubtitleCue] = []
    for cue in raw_cues:
        if not deduped:
            deduped.append(cue)
            continue

        prev = deduped[-1]
        prev_lines = prev.text.splitlines()
        cur_lines = cue.text.splitlines()

        # Drop exact consecutive duplicates (merge time span).
        if cue.text == prev.text:
            prev.end_ms = max(prev.end_ms, cue.end_ms)
            continue

        # If YouTube rolling caption repeats previous line(s) as prefix of current cue, keep only the new lines.
        if len(cur_lines) > 1 and prev_lines and cur_lines[0] == prev_lines[-1]:
            cur_lines = cur_lines[1:]
            new_text = "\n".join(cur_lines).strip()
            if not new_text:
                prev.end_ms = max(prev.end_ms, cue.end_ms)
                continue
            cue = SubtitleCue(start_ms=cue.start_ms, end_ms=cue.end_ms, text=new_text)

        # If current cue is simply a progressive expansion of previous cue within a short window, replace previous text.
        if (
            cue.start_ms - prev.start_ms <= 2500
            and cue.text.startswith(prev.text)
            and len(cue.text) > len(prev.text)
        ):
            prev.text = cue.text
            prev.end_ms = max(prev.end_ms, cue.end_ms)
            continue

        # Ignore tiny flash cues whose entire text is already contained at the end of the previous cue.
        if cue.end_ms - cue.start_ms <= 250 and prev.text.endswith(cue.text):
            continue

        deduped.append(cue)

    return deduped


def cues_to_srt(cues: list[SubtitleCue]) -> str:
    """Format SubtitleCue list into standard SubRip (.srt)."""
    parts: list[str] = []
    for idx, cue in enumerate(cues, start=1):
        parts.append(f"{idx}\n{_ms_to_srt_ts(cue.start_ms)} --> {_ms_to_srt_ts(cue.end_ms)}\n{cue.text}")
    return "\n\n".join(parts) + ("\n" if parts else "")


def cues_to_txt(cues: list[SubtitleCue], include_timestamps: bool = True) -> str:
    """Format SubtitleCue list into a clean readable transcript (.txt)."""
    lines: list[str] = []
    for cue in cues:
        flat = " ".join(cue.text.splitlines()).strip()
        if not flat:
            continue
        if include_timestamps:
            lines.append(f"[{_ms_to_txt_ts(cue.start_ms)}] {flat}")
        else:
            lines.append(flat)
    return "\n".join(lines) + ("\n" if lines else "")


def _lang_label(code: str, tracks: list[dict[str, Any]], is_auto: bool) -> str:
    name = ""
    for tr in tracks or []:
        if tr.get("name"):
            name = str(tr["name"]).strip()
            break
    if not name:
        base = code.split("-")[0].lower()
        name = COMMON_LANG_NAMES.get(code) or COMMON_LANG_NAMES.get(base) or code.upper()
    return f"{name} (авто)" if is_auto else name


def _extract_sub_info_sync(url: str) -> dict[str, Any]:
    def _run(clients: list[str] | None) -> dict[str, Any]:
        opts = {
            **_yt_dlp_base_opts(clients),
            "writesubtitles": False,
            "writeautomaticsub": False,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if not info:
                raise ValueError("Не удалось получить данные о субтитрах.")
            if "entries" in info and info["entries"]:
                info = info["entries"][0]
            return info

    try:
        return _run(["tv_samsung"])
    except Exception:
        if not resolve_yt_cookies_file():
            raise
        return _run(["tv_downgraded", "web"])


def list_subtitles_sync(url: str) -> dict[str, Any]:
    """List available manual and automatic subtitle languages for a video."""
    info = _extract_sub_info_sync(url)
    title = (info.get("title") or "Video").strip()
    manual_subs: dict[str, list[dict[str, Any]]] = info.get("subtitles") or {}
    auto_subs: dict[str, list[dict[str, Any]]] = info.get("automatic_captions") or {}

    languages: list[dict[str, Any]] = []
    seen_manual: set[str] = set()

    for code, tracks in manual_subs.items():
        if code == "live_chat" or not tracks:
            continue
        seen_manual.add(code)
        languages.append(
            {
                "code": code,
                "label": _lang_label(code, tracks, is_auto=False),
                "auto": False,
            }
        )

    for code, tracks in auto_subs.items():
        if code == "live_chat" or not tracks or code in seen_manual:
            continue
        # Keep original/primary auto-captions concise when YouTube returns 100+ translated auto languages:
        # prioritize common languages + original video language.
        base = code.split("-")[0].lower()
        orig_lang = str(info.get("language") or "").split("-")[0].lower()
        if len(auto_subs) > 25 and base not in PREFERRED_LANG_ORDER and base != orig_lang and not code.endswith("-orig"):
            continue
        languages.append(
            {
                "code": code,
                "label": _lang_label(code, tracks, is_auto=True),
                "auto": True,
            }
        )

    def _sort_key(item: dict[str, Any]) -> tuple[int, int, str]:
        code = item["code"]
        base = code.split("-")[0].lower()
        pref_idx = PREFERRED_LANG_ORDER.index(base) if base in PREFERRED_LANG_ORDER else 999
        return (1 if item["auto"] else 0, pref_idx, code)

    languages.sort(key=_sort_key)
    default_lang = languages[0]["code"] if languages else ""
    return {
        "title": title,
        "languages": languages,
        "default_lang": default_lang,
    }


def fetch_subtitles_sync(
    url: str,
    lang: str,
    fmt: str = "txt",
    auto: bool | None = None,
) -> dict[str, Any]:
    """Download and clean subtitles for a given language, returning both TXT transcript and SRT."""
    clean_lang = (lang or "").strip()
    if not clean_lang or not LANG_CODE_RE.match(clean_lang):
        raise ValueError("Укажите корректный код языка субтитров (например, ru или en).")
    clean_fmt = (fmt or "txt").strip().lower()
    if clean_fmt not in ("txt", "srt"):
        raise ValueError("Поддерживаются только форматы txt и srt.")

    def _run(clients: list[str] | None, tmp_dir: Path) -> tuple[str, Path, bool]:
        opts: dict[str, Any] = {
            **_yt_dlp_base_opts(clients),
            "skip_download": True,
            "writesubtitles": auto is not True,
            "writeautomaticsub": auto is not False,
            "subtitleslangs": [clean_lang],
            "subtitlesformat": "vtt/srt/best",
            "outtmpl": str(tmp_dir / "subs.%(ext)s"),
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if not info:
                raise ValueError("Не удалось загрузить субтитры.")
            if "entries" in info and info["entries"]:
                info = info["entries"][0]
            title = (info.get("title") or "Video").strip()
            manual_subs = info.get("subtitles") or {}
            is_auto = clean_lang not in manual_subs

        files = [
            p
            for p in tmp_dir.iterdir()
            if p.is_file() and p.suffix.lower() in (".vtt", ".srt", ".ttml", ".srv3", ".txt")
        ]
        if not files:
            raise ValueError(f"Субтитры на языке «{clean_lang}» недоступны для этого видео.")
        # Prefer .vtt or .srt
        files.sort(key=lambda p: 0 if p.suffix.lower() in (".vtt", ".srt") else 1)
        return title, files[0], is_auto

    with tempfile.TemporaryDirectory(prefix="mp3grab_subs_") as td:
        tmp_dir = Path(td)
        try:
            title, sub_file, is_auto = _run(["tv_samsung"], tmp_dir)
        except ValueError:
            raise
        except Exception:
            if not resolve_yt_cookies_file():
                raise
            title, sub_file, is_auto = _run(["tv_downgraded", "web"], tmp_dir)

        raw = sub_file.read_text(encoding="utf-8", errors="replace")

    cues = parse_subtitles_to_cues(raw)
    if not cues:
        raise ValueError("Субтитры оказались пустыми или в неподдерживаемом формате.")

    srt_content = cues_to_srt(cues)
    txt_content = cues_to_txt(cues, include_timestamps=True)
    base_name = sanitize_filename(f"{title} [{clean_lang}]")

    return {
        "title": title,
        "lang": clean_lang,
        "auto": is_auto,
        "format": clean_fmt,
        "cues_count": len(cues),
        "content": srt_content if clean_fmt == "srt" else txt_content,
        "srt": srt_content,
        "txt": txt_content,
        "filename": f"{base_name}.{clean_fmt}",
        "srt_filename": f"{base_name}.srt",
        "txt_filename": f"{base_name}.txt",
    }


async def inspect_subtitles(raw_url: str) -> dict[str, Any]:
    url = validate_url(raw_url)
    service = detect_service(url)
    if service not in VIDEO_SUPPORTED_SERVICES:
        raise ValueError("Субтитры поддерживаются для ссылок YouTube и поддерживаемых видеосервисов.")
    return await asyncio.to_thread(list_subtitles_sync, url)


async def fetch_subtitles(raw_url: str, lang: str, fmt: str = "txt", auto: bool | None = None) -> dict[str, Any]:
    url = validate_url(raw_url)
    service = detect_service(url)
    if service not in VIDEO_SUPPORTED_SERVICES:
        raise ValueError("Субтитры поддерживаются для ссылок YouTube и поддерживаемых видеосервисов.")
    return await asyncio.to_thread(fetch_subtitles_sync, url, lang, fmt, auto)
