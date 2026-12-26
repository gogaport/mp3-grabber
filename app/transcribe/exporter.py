from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import quote

from app.transcribe.config import EXPORT_FORMATS

_FILENAME_UNSAFE_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_SENTENCE_END_RE = re.compile(r"[.!?…»\"')\]\u3002\uff01\uff1f]$")


def _extract_segment(seg: Any) -> tuple[int, float, float, str]:
    if isinstance(seg, dict):
        seg_id = int(seg.get("id", 0))
        start = max(0.0, float(seg.get("start", 0.0)))
        end = max(start, float(seg.get("end", start)))
        text = str(seg.get("text", "")).strip()
        return seg_id, start, end, text
    seg_id = int(getattr(seg, "id", 0))
    start = max(0.0, float(getattr(seg, "start", 0.0)))
    end = max(start, float(getattr(seg, "end", start)))
    text = str(getattr(seg, "text", "")).strip()
    return seg_id, start, end, text


def format_short_ts(seconds: float) -> str:
    """Format seconds as MM:SS, or HH:MM:SS when >= 1 hour."""
    total_sec = int(max(0.0, round(float(seconds))))
    hours, rem = divmod(total_sec, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_srt_ts(seconds: float) -> str:
    """Format seconds as SubRip timestamp HH:MM:SS,mmm with safe millisecond rounding."""
    total_ms = int(round(max(0.0, float(seconds)) * 1000))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def format_vtt_ts(seconds: float) -> str:
    """Format seconds as WebVTT timestamp HH:MM:SS.mmm with safe millisecond rounding."""
    total_ms = int(round(max(0.0, float(seconds)) * 1000))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


def _normalize_segments(segments: Iterable[Any]) -> list[tuple[int, float, float, str]]:
    result: list[tuple[int, float, float, str]] = []
    for seg in segments:
        seg_id, start, end, text = _extract_segment(seg)
        if text:
            result.append((seg_id, start, end, text))
    return result


def export_txt(segments: Iterable[Any]) -> str:
    """Export clean paragraph-grouped plain text."""
    items = _normalize_segments(segments)
    if not items:
        return ""

    paragraphs: list[str] = []
    current_parts: list[str] = []
    current_len = 0
    prev_end: float | None = None

    for _, start, end, text in items:
        gap = (start - prev_end) if prev_end is not None else 0.0
        prev_text = current_parts[-1] if current_parts else ""
        should_break = False
        if current_parts:
            if gap >= 2.5:
                should_break = True
            elif current_len >= 420 and _SENTENCE_END_RE.search(prev_text):
                should_break = True

        if should_break:
            paragraphs.append(" ".join(current_parts))
            current_parts = [text]
            current_len = len(text)
        else:
            current_parts.append(text)
            current_len += len(text) + 1
        prev_end = end

    if current_parts:
        paragraphs.append(" ".join(current_parts))

    return "\n\n".join(paragraphs) + "\n"


def export_txt_ts(segments: Iterable[Any]) -> str:
    """Export text with [MM:SS] (or [HH:MM:SS]) timestamps per segment."""
    items = _normalize_segments(segments)
    if not items:
        return ""
    lines = [f"[{format_short_ts(start)}] {text}" for _, start, _, text in items]
    return "\n".join(lines) + "\n"


def export_srt(segments: Iterable[Any]) -> str:
    """Export valid SubRip (.srt) subtitles."""
    items = _normalize_segments(segments)
    if not items:
        return ""
    blocks: list[str] = []
    for idx, (_, start, end, text) in enumerate(items, start=1):
        adj_end = end if end > start else start + 0.001
        blocks.append(f"{idx}\n{format_srt_ts(start)} --> {format_srt_ts(adj_end)}\n{text}")
    return "\n\n".join(blocks) + "\n"


def export_vtt(segments: Iterable[Any]) -> str:
    """Export valid WebVTT (.vtt) subtitles."""
    items = _normalize_segments(segments)
    blocks: list[str] = ["WEBVTT"]
    for _, start, end, text in items:
        adj_end = end if end > start else start + 0.001
        blocks.append(f"{format_vtt_ts(start)} --> {format_vtt_ts(adj_end)}\n{text}")
    return "\n\n".join(blocks) + "\n"


def export_md(
    segments: Iterable[Any],
    *,
    title: str = "Transcript",
    language: str = "",
    duration: float = 0.0,
) -> str:
    """Export structured Markdown document with metadata and timestamped sections."""
    items = _normalize_segments(segments)
    safe_title = (title or "Transcript").strip()
    lines: list[str] = [f"# {safe_title}", ""]

    meta_parts: list[str] = []
    if language:
        meta_parts.append(f"**Language:** `{language}`")
    if duration and duration > 0:
        meta_parts.append(f"**Duration:** `{format_short_ts(duration)}`")
    meta_parts.append(f"**Segments:** `{len(items)}`")
    lines.append(" · ".join(meta_parts))
    lines.append("")
    lines.append("---")
    lines.append("")

    if not items:
        lines.append("_No speech detected._")
        return "\n".join(lines) + "\n"

    section_start: float | None = None
    section_lines: list[str] = []
    prev_end: float | None = None

    def flush_section() -> None:
        nonlocal section_start, section_lines
        if section_start is not None and section_lines:
            lines.append(f"## {format_short_ts(section_start)}")
            lines.append("")
            lines.extend(section_lines)
            lines.append("")
        section_start = None
        section_lines = []

    for _, start, end, text in items:
        gap = (start - prev_end) if prev_end is not None else 0.0
        if section_start is None:
            section_start = start
        elif (start - section_start) >= 60.0 or gap >= 4.0:
            flush_section()
            section_start = start

        section_lines.append(f"- **[{format_short_ts(start)}]** {text}")
        prev_end = end

    flush_section()
    return "\n".join(lines).rstrip() + "\n"


def export_json(
    segments: Iterable[Any],
    *,
    title: str = "",
    language: str = "",
    duration: float = 0.0,
    language_probability: float | None = None,
) -> str:
    """Export structured JSON transcript."""
    payload_segments: list[dict[str, Any]] = []
    for seg in segments:
        seg_id, start, end, text = _extract_segment(seg)
        if not text:
            continue
        item: dict[str, Any] = {
            "id": seg_id,
            "start": round(start, 3),
            "end": round(end, 3),
            "text": text,
        }
        words = seg.get("words") if isinstance(seg, dict) else getattr(seg, "words", None)
        if words:
            item["words"] = words
        payload_segments.append(item)

    data: dict[str, Any] = {
        "title": title or "Transcript",
        "language": language or None,
        "language_probability": round(float(language_probability), 4) if language_probability is not None else None,
        "duration": round(float(duration), 3) if duration else 0.0,
        "text": export_txt(payload_segments).strip(),
        "segments": payload_segments,
    }
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def export_transcript(
    fmt: str,
    segments: Iterable[Any],
    *,
    title: str = "Transcript",
    language: str = "",
    duration: float = 0.0,
    language_probability: float | None = None,
) -> tuple[bytes, str, str]:
    """Return (content_bytes, media_type, extension) for the requested format."""
    norm_fmt = (fmt or "").strip().lower()
    if norm_fmt not in EXPORT_FORMATS:
        raise ValueError(f"Unsupported export format: {fmt}")

    if norm_fmt == "txt":
        content = export_txt(segments)
        return content.encode("utf-8"), "text/plain; charset=utf-8", "txt"
    if norm_fmt == "txt_ts":
        content = export_txt_ts(segments)
        return content.encode("utf-8"), "text/plain; charset=utf-8", "txt"
    if norm_fmt == "srt":
        content = export_srt(segments)
        return content.encode("utf-8"), "application/x-subrip; charset=utf-8", "srt"
    if norm_fmt == "vtt":
        content = export_vtt(segments)
        return content.encode("utf-8"), "text/vtt; charset=utf-8", "vtt"
    if norm_fmt == "md":
        content = export_md(segments, title=title, language=language, duration=duration)
        return content.encode("utf-8"), "text/markdown; charset=utf-8", "md"
    content = export_json(
        segments,
        title=title,
        language=language,
        duration=duration,
        language_probability=language_probability,
    )
    return content.encode("utf-8"), "application/json; charset=utf-8", "json"


def sanitize_filename(name: str, fallback: str = "transcript") -> str:
    cleaned = _FILENAME_UNSAFE_RE.sub(" ", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._-")
    if not cleaned:
        cleaned = fallback
    return cleaned[:100]


def content_disposition_header(filename: str) -> str:
    """Build RFC 5987 Content-Disposition header supporting Unicode filenames."""
    ascii_fallback = filename.encode("ascii", "ignore").decode("ascii").strip()
    ascii_fallback = re.sub(r'["\\]', "", ascii_fallback) or "transcript"
    if "." not in ascii_fallback and "." in filename:
        ext = filename.rsplit(".", 1)[-1]
        ascii_fallback = f"transcript.{ext}"
    encoded = quote(filename, safe="")
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'
