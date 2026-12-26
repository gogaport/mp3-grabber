from __future__ import annotations

import io
import re
from pathlib import Path
from urllib.parse import quote

from mutagen.id3 import APIC, ID3, SYLT, TALB, TIT2, TPE1, TPE2, USLT, ID3NoHeaderError
from PIL import Image, ImageOps

from app.lyrics import has_lrc_timestamps, lrc_to_plain, parse_lrc_timestamps

INVALID_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
MULTISPACE_RE = re.compile(r"\s+")
ALLOWED_COVER_FORMATS = {"JPEG", "PNG", "WEBP", "GIF", "BMP"}

# Cap decoded pixels to 25MP (~5000x5000) so decompression-bomb PNGs cannot OOM a 512MB container.
Image.MAX_IMAGE_PIXELS = 25_000_000


def prepare_square_cover(image_bytes: bytes, max_size: int = 600) -> bytes:
    """Validate and re-encode cover art as a clean 1:1 square JPEG (strips metadata/polyglots)."""
    with Image.open(io.BytesIO(image_bytes)) as img:
        if img.format not in ALLOWED_COVER_FORMATS:
            raise ValueError("Неподдерживаемый формат обложки (нужен JPEG, PNG или WebP).")
        img.load()
        img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "LA", "P"):
            rgba = img.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (18, 18, 18))
            bg.paste(rgba, mask=rgba.split()[-1])
            img = bg
        elif img.mode != "RGB":
            img = img.convert("RGB")

        w, h = img.size
        side = min(w, h)
        left = (w - side) // 2
        top = (h - side) // 2
        img = img.crop((left, top, left + side, top + side))

        if side > max_size:
            img = img.resize((max_size, max_size), Image.Resampling.LANCZOS)

        out = io.BytesIO()
        img.save(out, format="JPEG", quality=92, optimize=True)
        return out.getvalue()


def tag_mp3(
    mp3_path: Path,
    title: str,
    artist: str,
    album: str = "",
    cover_bytes: bytes | None = None,
    plain_lyrics: str = "",
    synced_lyrics: str = "",
) -> None:
    """Write clean ID3v2.3 tags (UTF-16 + square JPEG cover + optional USLT/SYLT lyrics) for Telegram compatibility."""
    try:
        tags = ID3(str(mp3_path))
        tags.delete()
    except ID3NoHeaderError:
        pass

    tags = ID3()
    clean_title = title.strip() or "Untitled"
    clean_artist = artist.strip()
    clean_album = album.strip()

    # encoding=1 (UTF-16 with BOM) + v2_version=3 is universally supported by Telegram clients.
    tags.add(TIT2(encoding=1, text=[clean_title]))
    if clean_artist:
        tags.add(TPE1(encoding=1, text=[clean_artist]))
        tags.add(TPE2(encoding=1, text=[clean_artist]))
    if clean_album:
        tags.add(TALB(encoding=1, text=[clean_album]))

    # Lyrics: embed SYLT (synced) if LRC timestamps are present, and USLT (plain) for universal player display.
    raw_synced = (synced_lyrics or "").strip()
    raw_plain = (plain_lyrics or "").strip()
    if not raw_synced and raw_plain and has_lrc_timestamps(raw_plain):
        raw_synced = raw_plain
        raw_plain = lrc_to_plain(raw_plain)
    if raw_synced and not raw_plain:
        raw_plain = lrc_to_plain(raw_synced)

    if raw_plain:
        tags.add(USLT(encoding=1, lang="xxx", desc="", text=raw_plain))
    if raw_synced:
        sylt_entries = parse_lrc_timestamps(raw_synced)
        if sylt_entries:
            tags.add(
                SYLT(
                    encoding=1,
                    lang="xxx",
                    format=2,  # absolute time in milliseconds
                    type=1,  # lyrics
                    desc="",
                    text=sylt_entries,
                )
            )

    if cover_bytes:
        try:
            square_jpeg = prepare_square_cover(cover_bytes)
            tags.add(
                APIC(
                    encoding=1,
                    mime="image/jpeg",
                    type=3,  # Front cover
                    desc="Cover",
                    data=square_jpeg,
                )
            )
        except Exception:
            # Never fail an MP3 download just because cover image decoding failed.
            pass

    tags.save(str(mp3_path), v2_version=3)


def sanitize_filename(name: str, max_len: int = 160) -> str:
    cleaned = INVALID_FILENAME_RE.sub(" ", name)
    cleaned = MULTISPACE_RE.sub(" ", cleaned).strip(" .")
    if not cleaned:
        return "download"
    return cleaned[:max_len].rstrip(" .")


def build_audio_filename(artist: str, title: str, ext: str = "mp3") -> str:
    artist = artist.strip()
    title = title.strip() or "Track"
    base = f"{artist} – {title}" if artist else title
    return f"{sanitize_filename(base)}.{ext}"


def build_video_filename(title: str, quality: int, ext: str = "mp4") -> str:
    base = f"{title.strip() or 'Video'} ({quality}p)"
    return f"{sanitize_filename(base)}.{ext}"


def content_disposition_header(filename: str) -> str:
    ascii_fallback = filename.encode("ascii", "ignore").decode("ascii").strip()
    ascii_fallback = re.sub(r'["\\]', "", ascii_fallback)
    if not ascii_fallback or ascii_fallback.startswith("."):
        ext = filename.rsplit(".", 1)[-1] if "." in filename else "bin"
        ascii_fallback = f"download.{ext}"
    encoded = quote(filename, safe="")
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'
