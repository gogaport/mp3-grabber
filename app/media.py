from __future__ import annotations

import asyncio
import hashlib
import math
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yt_dlp

from app.lyrics import fetch_lyrics
from app.services import (
    BROWSER_UA,
    VIDEO_SUPPORTED_SERVICES,
    detect_service,
    get_yandex_proxy,
    is_safe_cover_url,
    resolve_yt_cookies_file,
    validate_url,
)
from app.tagger import build_audio_filename, build_video_filename, tag_mp3

YANDEX_SIGN_SALT = "XGRlBW9FXlekgbPrRHuSiA"
PENALTY_KEYWORDS = (
    "live",
    "concert",
    "cover",
    "karaoke",
    "instrumental",
    "slowed",
    "sped up",
    "speed up",
    "nightcore",
    "8d audio",
    "reverb",
    "remix",
    "reaction",
    "реакция",
    "tutorial",
    "podcast",
    "подкаст",
    "interview",
    "интервью",
    "разбор",
    "обзор",
    "documentary",
    "explained",
    "review",
)
VALID_BITRATES = {128, 192, 256, 320}
VALID_VIDEO_QUALITIES = {360, 480, 720, 1080, 1440, 2160}
VALID_AUDIO_FX = frozenset({"none", "loudnorm", "slowed", "nightcore", "custom"})
MIN_AUDIO_SPEED = 0.5
MAX_AUDIO_SPEED = 2.0
MAX_TIMECODE_SEC = 86400.0

_NUMERIC_SEC_RE = re.compile(r"^\d+(?:\.\d{1,3})?$")
_MM_SS_RE = re.compile(r"^(\d{1,3}):([0-5]\d(?:\.\d{1,3})?)$")
_HH_MM_SS_RE = re.compile(r"^(\d{1,2}):([0-5]\d):([0-5]\d(?:\.\d{1,3})?)$")

# Server safety limits (override via env vars on larger servers).
MAX_AUDIO_DURATION_SEC = int(os.getenv("MAX_AUDIO_DURATION_SEC", "1800"))  # 30 min
MAX_AUDIO_SIZE_MB = int(os.getenv("MAX_AUDIO_SIZE_MB", "150"))
MAX_VIDEO_DURATION_SEC = int(os.getenv("MAX_VIDEO_DURATION_SEC", "7200"))  # 2 hours
MAX_VIDEO_SIZE_MB = int(os.getenv("MAX_VIDEO_SIZE_MB", "1500"))  # 1.5 GB
MAX_CONCURRENT_DOWNLOADS = max(1, int(os.getenv("MAX_CONCURRENT_DOWNLOADS", "2")))
FFMPEG_TIMEOUT_SEC = max(30, int(os.getenv("FFMPEG_TIMEOUT_SEC", "180")))
AUDIO_DOWNLOAD_TIMEOUT_SEC = max(60, int(os.getenv("AUDIO_DOWNLOAD_TIMEOUT_SEC", "240")))
VIDEO_DOWNLOAD_TIMEOUT_SEC = max(120, int(os.getenv("VIDEO_DOWNLOAD_TIMEOUT_SEC", "1200")))
MP4_JOB_TTL_SEC = max(60, int(os.getenv("MP4_JOB_TTL_SEC", "600")))
_DOWNLOAD_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)
_PREFETCH_SEMAPHORE = asyncio.Semaphore(2)


def parse_timecode(value: str | float | int | None) -> float | None:
    """Strictly parse a timecode from seconds, MM:SS, or HH:MM:SS into non-negative float seconds."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("Некорректный формат таймкода.")
    if isinstance(value, (int, float)):
        fval = float(value)
        if not math.isfinite(fval) or fval < 0 or fval > MAX_TIMECODE_SEC:
            raise ValueError("Таймкод должен быть в пределах от 0 до 24 часов.")
        return round(fval, 3)

    raw = str(value).strip()
    if not raw:
        return None

    if _NUMERIC_SEC_RE.match(raw):
        sec = float(raw)
    else:
        m_hms = _HH_MM_SS_RE.match(raw)
        if m_hms:
            sec = int(m_hms.group(1)) * 3600 + int(m_hms.group(2)) * 60 + float(m_hms.group(3))
        else:
            m_ms = _MM_SS_RE.match(raw)
            if m_ms:
                sec = int(m_ms.group(1)) * 60 + float(m_ms.group(2))
            else:
                raise ValueError(
                    f"Некорректный таймкод «{raw}». Используйте секунды (45), ММ:СС (01:30) или ЧЧ:ММ:СС (01:02:03)."
                )

    if not math.isfinite(sec) or sec < 0 or sec > MAX_TIMECODE_SEC:
        raise ValueError("Таймкод должен быть в пределах от 0 до 24 часов.")
    return round(sec, 3)


def validate_trim_range(
    start_raw: str | float | int | None,
    end_raw: str | float | int | None,
    duration: int | float | None = None,
) -> tuple[float | None, float | None]:
    """Parse and validate optional trim [start_sec, end_sec] bounds."""
    start_sec = parse_timecode(start_raw)
    end_sec = parse_timecode(end_raw)

    if start_sec is not None and end_sec is not None:
        if end_sec <= start_sec:
            raise ValueError("Время окончания обрезки («До») должно быть больше времени начала («От»).")
        if end_sec - start_sec < 0.2:
            raise ValueError("Минимальная длина обрезаемого фрагмента — 0.2 секунды.")
    if start_sec is not None and duration and duration > 0 and start_sec >= float(duration):
        raise ValueError("Время начала обрезки («От») превышает длительность файла.")
    if start_sec == 0.0 and end_sec is None:
        start_sec = None
    return start_sec, end_sec


def validate_audio_fx(audio_fx: str = "none", speed: float | None = None) -> tuple[str, float | None]:
    """Validate audio FX preset and optional custom playback speed (0.5x–2.0x)."""
    fx = (audio_fx or "none").strip().lower()
    if fx not in VALID_AUDIO_FX:
        raise ValueError("Неизвестный аудио-эффект. Доступно: none, loudnorm, slowed, nightcore, custom.")

    clean_speed: float | None = None
    if speed is not None:
        try:
            sp = float(speed)
        except (TypeError, ValueError) as exc:
            raise ValueError("Скорость должна быть числом от 0.5 до 2.0.") from exc
        if not math.isfinite(sp) or sp < MIN_AUDIO_SPEED or sp > MAX_AUDIO_SPEED:
            raise ValueError("Скорость должна быть в диапазоне от 0.5 до 2.0.")
        clean_speed = round(sp, 3)
        if fx == "none" and abs(clean_speed - 1.0) > 1e-3:
            fx = "custom"

    if fx == "custom":
        if clean_speed is None or abs(clean_speed - 1.0) <= 1e-3:
            return "none", None
    return fx, clean_speed


def build_audio_fx_filter(audio_fx: str = "none", speed: float | None = None) -> str:
    """Build a safe, deterministic ffmpeg -af filter graph for the requested audio FX preset."""
    fx, clean_speed = validate_audio_fx(audio_fx, speed)
    if fx == "none":
        return ""
    if fx == "loudnorm":
        return "loudnorm=I=-14:TP=-1.5:LRA=11"
    if fx == "slowed":
        # 0.85x pitch+tempo + subtle ambient reverb
        return "aresample=44100,asetrate=44100*0.85,aresample=44100,aecho=0.8:0.88:60:0.35"
    if fx == "nightcore":
        # 1.2x pitch+tempo
        return "aresample=44100,asetrate=44100*1.2,aresample=44100"
    if fx == "custom" and clean_speed is not None:
        return f"atempo={clean_speed:.3f}"
    return ""


def apply_audio_trim_fx_sync(
    src_path: Path,
    dst_path: Path,
    bitrate: int = 320,
    start_sec: float | None = None,
    end_sec: float | None = None,
    fx_filter: str = "",
) -> Path:
    """Apply optional trim and/or ffmpeg audio FX filters to an audio file and encode to MP3."""
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    if start_sec is not None:
        cmd.extend(["-ss", f"{start_sec:.3f}"])
    if end_sec is not None:
        cmd.extend(["-to", f"{end_sec:.3f}"])
    cmd.extend(["-i", str(src_path)])
    if fx_filter:
        cmd.extend(["-af", fx_filter])
    cmd.extend(
        [
            "-vn",
            "-c:a",
            "libmp3lame",
            "-b:a",
            f"{bitrate}k",
            "-compression_level",
            "9",
            str(dst_path),
        ]
    )
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=FFMPEG_TIMEOUT_SEC)
    except subprocess.TimeoutExpired as exc:
        dst_path.unlink(missing_ok=True)
        raise RuntimeError(f"Превышено время обработки аудио ({FFMPEG_TIMEOUT_SEC} сек).") from exc
    except subprocess.CalledProcessError as exc:
        dst_path.unlink(missing_ok=True)
        err = (exc.stderr or b"").decode("utf-8", errors="ignore").strip()
        raise RuntimeError(f"Ошибка обработки аудио в ffmpeg: {err or exc}") from exc

    if not dst_path.exists() or dst_path.stat().st_size < 256:
        dst_path.unlink(missing_ok=True)
        raise ValueError("После обрезки получился пустой фрагмент. Проверьте таймкоды «От» и «До».")
    return dst_path


def trim_video_sync(
    src_path: Path,
    dst_path: Path,
    start_sec: float | None = None,
    end_sec: float | None = None,
) -> Path:
    """Trim an MP4 video cleanly (fast stream-copy first, re-encode fallback if stream-copy fails)."""
    if start_sec is None and end_sec is None:
        return src_path

    dur_args: list[str] = []
    if end_sec is not None:
        seg_len = end_sec - (start_sec or 0.0)
        if seg_len <= 0:
            raise ValueError("Время окончания обрезки («До») должно быть больше времени начала («От»).")
        dur_args = ["-t", f"{seg_len:.3f}"]

    ss_args = ["-ss", f"{start_sec:.3f}"] if start_sec is not None else []

    fast_cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        *ss_args,
        "-i",
        str(src_path),
        *dur_args,
        "-c",
        "copy",
        "-avoid_negative_ts",
        "make_zero",
        "-movflags",
        "+faststart",
        str(dst_path),
    ]
    try:
        subprocess.run(fast_cmd, check=True, capture_output=True, timeout=FFMPEG_TIMEOUT_SEC)
        if dst_path.exists() and dst_path.stat().st_size >= 1024:
            return dst_path
    except subprocess.TimeoutExpired as exc:
        dst_path.unlink(missing_ok=True)
        raise RuntimeError(f"Превышено время обрезки видео ({FFMPEG_TIMEOUT_SEC} сек).") from exc
    except subprocess.CalledProcessError:
        dst_path.unlink(missing_ok=True)

    # Fallback: accurate H.264/AAC re-encode if stream copy fails or yields empty output.
    reencode_cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        *ss_args,
        "-i",
        str(src_path),
        *dur_args,
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "23",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-movflags",
        "+faststart",
        str(dst_path),
    ]
    try:
        subprocess.run(reencode_cmd, check=True, capture_output=True, timeout=FFMPEG_TIMEOUT_SEC)
    except subprocess.TimeoutExpired as exc:
        dst_path.unlink(missing_ok=True)
        raise RuntimeError(f"Превышено время обрезки видео ({FFMPEG_TIMEOUT_SEC} сек).") from exc
    except subprocess.CalledProcessError as exc:
        dst_path.unlink(missing_ok=True)
        err = (exc.stderr or b"").decode("utf-8", errors="ignore").strip()
        raise RuntimeError(f"Ошибка обрезки видео в ffmpeg: {err or exc}") from exc

    if not dst_path.exists() or dst_path.stat().st_size < 1024:
        dst_path.unlink(missing_ok=True)
        raise ValueError("После обрезки видео получился пустой файл. Проверьте таймкоды «От» и «До».")
    return dst_path


def _format_limit_duration(sec: int) -> str:
    if sec >= 3600 and sec % 3600 == 0:
        return f"{sec // 3600} ч"
    return f"{max(1, sec // 60)} мин"


def _format_limit_size(mb: int) -> str:
    if mb >= 1024:
        return f"{mb / 1024:.1f} ГБ"
    return f"{mb} МБ"


def _make_limit_filter(max_duration_sec: int, max_size_mb: int, kind: str):
    """yt-dlp match_filter that aborts before downloading if media is live, too long, or too large."""
    max_bytes = max_size_mb * 1024 * 1024

    def _check(info: dict[str, Any], *, incomplete: bool = False):
        if info.get("is_live"):
            raise ValueError("Прямые трансляции нельзя скачать.")
        dur = info.get("duration")
        if dur and max_duration_sec > 0 and float(dur) > max_duration_sec:
            label = "Трек" if kind == "audio" else "Видео"
            raise ValueError(
                f"{label} слишком длинн{'ый' if kind == 'audio' else 'ое'} "
                f"(лимит сервера — {_format_limit_duration(max_duration_sec)})."
            )
        req_formats = info.get("requested_formats") or [info]
        total_est = sum(int(f.get("filesize") or f.get("filesize_approx") or 0) for f in req_formats)
        if total_est and total_est > max_bytes:
            hint = " Попробуйте выбрать качество пониже." if kind == "video" else ""
            raise ValueError(
                f"Файл превышает лимит сервера ({_format_limit_size(max_size_mb)}).{hint}"
            )
        return None

    return _check


# Small in-memory cache of resolved direct audio stream URLs (15 min TTL) so download skips a second yt-dlp/Deno run.
_STREAM_CACHE_TTL_SEC = 900.0
_STREAM_CACHE_MAX = 32
_AUDIO_STREAM_CACHE: dict[str, tuple[float, str, dict[str, str]]] = {}
_PREFETCH_DIR = Path(tempfile.gettempdir()) / "mp3grab_prefetch"
_PREFETCH_FILE_TTL_SEC = 300.0
_PREFETCH_FILE_MAX = 6
_PREFETCH_MAX_ACTIVE = 3
# source_url -> (expires_at, mp3_path, bitrate_or_0_if_native_mp3, origin)
_PREFETCHED_FILES: dict[str, tuple[float, Path, int, str]] = {}
_ACTIVE_PREFETCHES: dict[str, asyncio.Task[None]] = {}


def _yt_dlp_common_opts(yt_clients: list[str] | None = None) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 25,
        "concurrent_fragment_downloads": 4,
        "http_chunk_size": 10 * 1024 * 1024,
    }
    cookies = resolve_yt_cookies_file()
    if cookies:
        opts["cookiefile"] = cookies
        clients = yt_clients or ["tv_samsung"]
        opts["extractor_args"] = {"youtube": {"player_client": clients}}
    return opts


async def _fetch_cover_bytes(cover_url: str) -> bytes | None:
    if not cover_url or not is_safe_cover_url(cover_url):
        return None
    try:
        async with httpx.AsyncClient(
            timeout=15.0,
            headers={"User-Agent": BROWSER_UA},
            follow_redirects=True,
        ) as client:
            resp = await client.get(cover_url)
            if resp.status_code == 200 and len(resp.content) <= 15 * 1024 * 1024:
                return resp.content
    except Exception:
        return None
    return None


async def _try_yandex_direct_mp3(track_id: str, out_path: Path) -> bool:
    """Download original MP3 directly from Yandex Music if YANDEX_MUSIC_TOKEN is configured."""
    token = os.getenv("YANDEX_MUSIC_TOKEN", "").strip()
    if not token or not track_id:
        return False

    headers = {
        "User-Agent": "Yandex-Music-API",
        "X-Yandex-Music-Client": "YandexMusicAndroid/24023621",
        "Authorization": f"OAuth {token}",
    }
    try:
        async with httpx.AsyncClient(
            timeout=20.0, headers=headers, follow_redirects=True, proxy=get_yandex_proxy()
        ) as client:
            info_resp = await client.get(f"https://api.music.yandex.net/tracks/{track_id}/download-info")
            if info_resp.status_code != 200:
                return False
            entries = info_resp.json().get("result") or []
            mp3_entries = [e for e in entries if e.get("codec") == "mp3" and e.get("downloadInfoUrl")]
            if not mp3_entries:
                return False
            best = max(mp3_entries, key=lambda e: e.get("bitrateInKbps", 0))
            xml_resp = await client.get(best["downloadInfoUrl"])
            if xml_resp.status_code != 200:
                return False

            root = ET.fromstring(xml_resp.text)
            host = root.findtext("host") or ""
            path = root.findtext("path") or ""
            ts = root.findtext("ts") or ""
            s = root.findtext("s") or ""
            if not (host and path and ts and s):
                return False

            sign = hashlib.md5(f"{YANDEX_SIGN_SALT}{path[1:]}{s}".encode()).hexdigest()
            direct_url = f"https://{host}/get-mp3/{sign}/{ts}{path}"
            audio_resp = await client.get(direct_url, timeout=60.0)
            if audio_resp.status_code != 200 or len(audio_resp.content) < 10_000:
                return False
            out_path.write_bytes(audio_resp.content)
            return True
    except Exception:
        return False


async def _lookup_odesli_links(source_url: str, timeout: float = 1.8) -> dict[str, str]:
    """Resolve exact official YouTube Music / YouTube / SoundCloud URLs via Song.link (Odesli) ISRC matching."""
    if not source_url:
        return {}
    try:
        async with httpx.AsyncClient(timeout=timeout, headers={"User-Agent": BROWSER_UA}) as client:
            resp = await client.get(
                "https://api.song.link/v1-alpha.1/links",
                params={"url": source_url},
            )
            if resp.status_code != 200:
                return {}
            links = resp.json().get("linksByPlatform") or {}
            out: dict[str, str] = {}
            for key in ("youtubeMusic", "youtube", "soundcloud"):
                u = (links.get(key) or {}).get("url")
                if isinstance(u, str) and u.startswith("http"):
                    out[key] = u
            return out
    except Exception:
        return {}


def _extract_tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9а-яё]+", text.lower()) if len(t) >= 2]


def _score_candidate(entry: dict[str, Any], artist: str, title: str, target_duration: int | None) -> float:
    score = 0.0
    cand_title = (entry.get("title") or "").lower()
    cand_channel = (entry.get("channel") or entry.get("uploader") or "").lower()
    cand_combined = f"{cand_title} {cand_channel}"
    wanted_text = f"{artist} {title}".lower()

    artist_tokens = _extract_tokens(artist)
    title_tokens = _extract_tokens(title)

    # Require artist overlap when artist is specified; prevents unrelated podcasts/clips with the same title word.
    if artist_tokens:
        artist_hits = sum(1 for tok in artist_tokens if tok in cand_combined)
        if artist_hits == 0:
            return -120.0
        score += 30.0 * (artist_hits / len(artist_tokens))

    # Require at least half of meaningful title tokens to appear in the candidate title.
    if title_tokens:
        title_hits = sum(1 for tok in title_tokens if tok in cand_title)
        ratio = title_hits / len(title_tokens)
        if ratio < 0.5:
            return -120.0
        score += 35.0 * ratio

    # Official auto-generated YouTube Music art tracks are almost always the cleanest studio audio.
    if cand_channel.endswith(" - topic"):
        score += 35.0

    # Penalize unwanted variants (podcasts, interviews, live, slowed, remix) unless requested in track title.
    for kw in PENALTY_KEYWORDS:
        if kw in cand_combined and kw not in wanted_text:
            score -= 35.0

    # Duration match is a strong signal for picking the exact studio version.
    cand_duration = entry.get("duration")
    if target_duration and cand_duration:
        diff = abs(float(cand_duration) - float(target_duration))
        if diff <= 5:
            score += 40.0
        elif diff <= 12:
            score += 25.0
        elif diff <= 25:
            score += 8.0
        elif diff <= 45:
            score -= 20.0
        else:
            score -= min(100.0, 40.0 + diff * 0.5)

    return score


def _find_best_audio_url_sync(
    artist: str,
    title: str,
    target_duration: int | None,
    queries: list[str],
    default_url_prefix: str = "",
    min_score: float = 15.0,
) -> str:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": "in_playlist",
        "socket_timeout": 15,
    }
    seen: set[str] = set()
    candidates: list[dict[str, Any]] = []

    with yt_dlp.YoutubeDL(opts) as ydl:
        for sq in queries:
            try:
                res = ydl.extract_info(sq, download=False)
                for e in (res or {}).get("entries") or []:
                    if not e or not (e.get("url") or e.get("id")):
                        continue
                    key = str(e.get("id") or e.get("url"))
                    if key not in seen:
                        seen.add(key)
                        candidates.append(e)
            except Exception:
                continue
            if candidates and max(_score_candidate(e, artist, title, target_duration) for e in candidates) >= 60.0:
                break

    if not candidates:
        raise ValueError(f"Не удалось найти аудио для «{artist} - {title}».")

    best = max(candidates, key=lambda e: _score_candidate(e, artist, title, target_duration))
    best_score = _score_candidate(best, artist, title, target_duration)
    if best_score < min_score:
        raise ValueError(
            f"Точное совпадение для «{artist} – {title}» не найдено (чтобы не скачать чужое видео, загрузка остановлена)."
        )

    url = best.get("url") or best.get("webpage_url") or ""
    if url.startswith("http"):
        return url
    if default_url_prefix and best.get("id"):
        return f"{default_url_prefix}{best['id']}"
    raise ValueError("Не удалось определить ссылку на аудио-источник.")


def _primary_artist(artist: str) -> str:
    return re.split(r"[,&;/]|(?:\s+(?:feat\.?|ft\.?|x)\s+)", artist, maxsplit=1, flags=re.IGNORECASE)[0].strip()


def _find_best_youtube_audio_url_sync(artist: str, title: str, target_duration: int | None) -> str:
    primary = _primary_artist(artist)
    queries: list[str] = []
    if primary:
        queries.append(f"ytsearch5:{primary} - {title}")
    full_q = f"{artist} {title}".strip()
    if full_q and (not primary or primary.lower() != artist.strip().lower()):
        queries.append(f"ytsearch5:{full_q}")
    if not queries:
        raise ValueError("Не указаны исполнитель и название трека для поиска аудио.")
    return _find_best_audio_url_sync(
        artist,
        title,
        target_duration,
        queries=queries,
        default_url_prefix="https://www.youtube.com/watch?v=",
    )


def _find_best_soundcloud_audio_url_sync(artist: str, title: str, target_duration: int | None) -> str:
    primary = _primary_artist(artist)
    queries: list[str] = []
    if primary:
        queries.append(f"scsearch5:{primary} {title}")
    full_q = f"{artist} {title}".strip()
    if full_q and (not primary or primary.lower() != artist.strip().lower()):
        queries.append(f"scsearch5:{full_q}")
    if not queries:
        raise ValueError("Не указаны исполнитель и название трека для поиска аудио.")
    return _find_best_audio_url_sync(
        artist,
        title,
        target_duration,
        queries=queries,
    )


def _is_youtube_auth_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "sign in to confirm" in msg or "not a bot" in msg or "use --cookies" in msg


def _resolve_direct_audio_stream_sync(source_url: str) -> tuple[str, dict[str, str]] | None:
    """Resolve a direct HTTPS bestaudio stream URL once using a single fast client."""
    is_sc = "soundcloud.com" in source_url.lower()
    fmt = (
        "bestaudio[ext=mp3][protocol^=http]/bestaudio[protocol^=http]/bestaudio/best"
        if is_sc
        else "bestaudio[protocol^=http]/bestaudio/best"
    )
    opts = {
        **_yt_dlp_common_opts(["tv_samsung"]),
        "format": fmt,
        "skip_download": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(source_url, download=False)
    if not info:
        return None
    if "entries" in info and info["entries"]:
        info = info["entries"][0]

    # Validate duration, live-stream, and filesize limits before caching or downloading.
    try:
        _make_limit_filter(MAX_AUDIO_DURATION_SEC, MAX_AUDIO_SIZE_MB, "audio")(info)
    except ValueError as exc:
        return "__REJECTED__", {"reason": str(exc)}

    stream_url = info.get("url") or ""
    protocol = str(info.get("protocol") or "")
    if stream_url.startswith("http") and protocol in ("https", "http"):
        headers = dict(info.get("http_headers") or {})
        return stream_url, headers
    return None


def _get_cached_stream(source_url: str) -> tuple[str, dict[str, str]] | None:
    entry = _AUDIO_STREAM_CACHE.get(source_url)
    if not entry:
        return None
    expires_at, stream_url, headers = entry
    if time.monotonic() >= expires_at:
        _AUDIO_STREAM_CACHE.pop(source_url, None)
        return None
    return stream_url, headers


def _store_cached_stream(source_url: str, stream_url: str, headers: dict[str, str]) -> None:
    if len(_AUDIO_STREAM_CACHE) >= _STREAM_CACHE_MAX:
        oldest_key = min(_AUDIO_STREAM_CACHE, key=lambda k: _AUDIO_STREAM_CACHE[k][0])
        _AUDIO_STREAM_CACHE.pop(oldest_key, None)
    _AUDIO_STREAM_CACHE[source_url] = (time.monotonic() + _STREAM_CACHE_TTL_SEC, stream_url, headers)


def _prune_prefetched_files() -> None:
    now = time.monotonic()
    for key in [k for k, v in _PREFETCHED_FILES.items() if now >= v[0] or not v[1].exists()]:
        _, old_path, _, _ = _PREFETCHED_FILES.pop(key)
        old_path.unlink(missing_ok=True)
    while len(_PREFETCHED_FILES) >= _PREFETCH_FILE_MAX:
        oldest_key = min(_PREFETCHED_FILES, key=lambda k: _PREFETCHED_FILES[k][0])
        _, old_path, _, _ = _PREFETCHED_FILES.pop(oldest_key)
        old_path.unlink(missing_ok=True)


def _get_prefetched_file(source_url: str, bitrate: int) -> tuple[Path, str] | None:
    entry = _PREFETCHED_FILES.get(source_url)
    if not entry:
        return None
    expires_at, path, cached_bitrate, origin = entry
    if time.monotonic() >= expires_at or not path.exists():
        _PREFETCHED_FILES.pop(source_url, None)
        path.unlink(missing_ok=True)
        return None
    # cached_bitrate == 0 means native MP3 (valid for any requested bitrate without re-encoding).
    if cached_bitrate in (0, bitrate):
        return path, origin
    return None


def _store_prefetched_file(source_url: str, mp3_path: Path, bitrate: int, origin: str) -> None:
    _prune_prefetched_files()
    old = _PREFETCHED_FILES.pop(source_url, None)
    if old and old[1] != mp3_path:
        old[1].unlink(missing_ok=True)
    _PREFETCHED_FILES[source_url] = (time.monotonic() + _PREFETCH_FILE_TTL_SEC, mp3_path, bitrate, origin)


def get_prefetched_preview_path(source_url: str) -> Path | None:
    """Return path to already-prefetched MP3 on disk (any bitrate) if valid and unexpired."""
    entry = _PREFETCHED_FILES.get(source_url)
    if not entry:
        return None
    expires_at, path, _, _ = entry
    if time.monotonic() >= expires_at or not path.exists():
        _PREFETCHED_FILES.pop(source_url, None)
        path.unlink(missing_ok=True)
        return None
    return path


async def await_prefetched_preview_path(source_url: str, timeout: float = 20.0) -> Path | None:
    """Return prefetched MP3 path immediately if ready, or await an active prefetch task."""
    ready = get_prefetched_preview_path(source_url)
    if ready is not None:
        return ready
    task = _same_loop_active_task(source_url)
    if task is not None:
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        except Exception:
            pass
        return get_prefetched_preview_path(source_url)
    return None


def _is_native_mp3_bytes(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            head = fh.read(3)
        if len(head) < 2:
            return False
        return head == b"ID3" or (head[0] == 0xFF and (head[1] & 0xE0) == 0xE0)
    except Exception:
        return False


def _encode_to_mp3_sync(raw_path: Path, mp3_path: Path, bitrate: int) -> None:
    try:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(raw_path),
                "-vn",
                "-c:a",
                "libmp3lame",
                "-b:a",
                f"{bitrate}k",
                "-compression_level",
                "9",
                str(mp3_path),
            ],
            check=True,
            capture_output=True,
            timeout=FFMPEG_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired as exc:
        mp3_path.unlink(missing_ok=True)
        raise RuntimeError(f"Превышено время конвертации MP3 ({FFMPEG_TIMEOUT_SEC} сек).") from exc


async def _download_stream_to_mp3(
    source_url: str,
    stream_url: str,
    headers: dict[str, str],
    out_dir: Path,
    bitrate: int,
) -> tuple[Path, bool] | None:
    """Download direct HTTPS audio stream and convert to MP3 (skipping ffmpeg if already MP3)."""
    if stream_url == "__REJECTED__":
        raise ValueError(headers.get("reason") or "Трек превышает лимит сервера.")

    raw_path = out_dir / "raw_audio"
    mp3_path = out_dir / "track.mp3"
    max_bytes = MAX_AUDIO_SIZE_MB * 1024 * 1024
    content_type = ""
    try:
        async with httpx.AsyncClient(timeout=90.0, headers=headers, follow_redirects=True) as client:
            async with client.stream("GET", stream_url) as resp:
                if resp.status_code != 200:
                    _AUDIO_STREAM_CACHE.pop(source_url, None)
                    return None
                content_type = (resp.headers.get("content-type") or "").lower()
                cl = resp.headers.get("content-length")
                if cl and cl.isdigit() and int(cl) > max_bytes:
                    raise ValueError(
                        f"Файл превышает лимит сервера ({_format_limit_size(MAX_AUDIO_SIZE_MB)})."
                    )
                written = 0
                with raw_path.open("wb") as fh:
                    async for chunk in resp.aiter_bytes(chunk_size=256 * 1024):
                        written += len(chunk)
                        if written > max_bytes:
                            raise ValueError(
                                f"Файл превышает лимит сервера ({_format_limit_size(MAX_AUDIO_SIZE_MB)})."
                            )
                        fh.write(chunk)
        if raw_path.stat().st_size < 10_000:
            raw_path.unlink(missing_ok=True)
            return None
        if (
            "audio/mpeg" in content_type or stream_url.lower().split("?")[0].endswith(".mp3")
        ) and _is_native_mp3_bytes(raw_path):
            raw_path.rename(mp3_path)
            return mp3_path, True
        await asyncio.to_thread(_encode_to_mp3_sync, raw_path, mp3_path, bitrate)
        raw_path.unlink(missing_ok=True)
        return mp3_path, False
    except ValueError:
        raw_path.unlink(missing_ok=True)
        raise
    except Exception:
        raw_path.unlink(missing_ok=True)
        _AUDIO_STREAM_CACHE.pop(source_url, None)
        return None


async def _resolve_matched_url_parallel(
    source_url: str,
    artist: str,
    title: str,
    duration: int | None,
    skip_soundcloud: bool = False,
) -> list[tuple[str, str]]:
    """Run Odesli (2.5s timeout) and YouTube search in parallel; return prioritized (url, origin) list."""
    odesli_task = asyncio.create_task(_lookup_odesli_links(source_url))
    yt_task: asyncio.Task[str] | None = None
    if artist or title:
        yt_task = asyncio.create_task(asyncio.to_thread(_find_best_youtube_audio_url_sync, artist, title, duration))

    candidates: list[tuple[str, str]] = []
    seen: set[str] = set()
    try:
        odesli_links = await odesli_task
        platforms = [("youtubeMusic", "odesli_youtube_music"), ("youtube", "odesli_youtube")]
        if not skip_soundcloud:
            platforms.append(("soundcloud", "odesli_soundcloud"))
        for key, label in platforms:
            u = odesli_links.get(key)
            if u and u not in seen:
                seen.add(u)
                candidates.append((u, label))
    except Exception:
        pass

    if candidates:
        if yt_task is not None and not yt_task.done():
            yt_task.cancel()
        return candidates

    if yt_task is not None:
        try:
            yt_url = await yt_task
            if yt_url and yt_url not in seen:
                candidates.append((yt_url, "youtube_match"))
        except ValueError:
            raise
        except Exception:
            pass

    return candidates


def _same_loop_active_task(source_url: str) -> asyncio.Task[None] | None:
    task = _ACTIVE_PREFETCHES.get(source_url)
    if task is None:
        return None
    if task.done():
        _ACTIVE_PREFETCHES.pop(source_url, None)
        return None
    try:
        if task.get_loop() is not asyncio.get_running_loop():
            return None
    except RuntimeError:
        return None
    return task


def schedule_audio_prefetch(
    source_url: str,
    service: str = "",
    artist: str = "",
    title: str = "",
    duration: int | None = None,
) -> None:
    """Prefetch ready 320kbps MP3 in background while the user reviews track tags (bounded concurrent pool)."""
    if not source_url or _get_prefetched_file(source_url, 320):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    # Clean up finished or stale-loop tasks
    for url_key in list(_ACTIVE_PREFETCHES.keys()):
        t = _ACTIVE_PREFETCHES[url_key]
        if t.done():
            _ACTIVE_PREFETCHES.pop(url_key, None)

    existing = _ACTIVE_PREFETCHES.get(source_url)
    if existing is not None:
        try:
            if existing.get_loop() is loop and not existing.done():
                return
        except RuntimeError:
            pass

    # Cap active prefetch tasks; only evict the oldest task when the pool is full.
    same_loop_keys = [
        k for k, t in _ACTIVE_PREFETCHES.items() if not t.done() and t.get_loop() is loop
    ]
    while len(same_loop_keys) >= _PREFETCH_MAX_ACTIVE:
        oldest = same_loop_keys.pop(0)
        old_task = _ACTIVE_PREFETCHES.pop(oldest, None)
        if old_task is not None and not old_task.done():
            old_task.cancel()

    async def _run() -> None:
        work_dir: Path | None = None
        try:
            async with _PREFETCH_SEMAPHORE:
                target_url = source_url
                origin = f"{service or 'audio'}_prefetched"
                if service in ("spotify", "yandex", "apple_music", "deezer", "soundcloud_drm"):
                    matched = await _resolve_matched_url_parallel(
                        source_url,
                        artist,
                        title,
                        duration,
                        skip_soundcloud=(service == "soundcloud_drm"),
                    )
                    if not matched:
                        return
                    target_url, base_origin = matched[0]
                    origin = f"{base_origin}_prefetched"

                _PREFETCH_DIR.mkdir(parents=True, exist_ok=True)
                work_dir = Path(tempfile.mkdtemp(prefix="pf_", dir=_PREFETCH_DIR))
                try:
                    ready_mp3 = await asyncio.wait_for(
                        asyncio.to_thread(_download_mp3_via_ytdlp_sync, target_url, work_dir, 320),
                        timeout=AUDIO_DOWNLOAD_TIMEOUT_SEC,
                    )
                except ValueError as limit_err:
                    _store_cached_stream(source_url, "__REJECTED__", {"reason": str(limit_err)})
                    return
                digest = hashlib.sha256(source_url.encode()).hexdigest()[:16]
                final_path = _PREFETCH_DIR / f"{digest}.mp3"
                ready_mp3.replace(final_path)
                is_native_sc = "soundcloud.com" in target_url.lower()
                _store_prefetched_file(source_url, final_path, 0 if is_native_sc else 320, origin)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        finally:
            if _ACTIVE_PREFETCHES.get(source_url) is asyncio.current_task():
                _ACTIVE_PREFETCHES.pop(source_url, None)
            if work_dir is not None:
                shutil.rmtree(work_dir, ignore_errors=True)

    _ACTIVE_PREFETCHES[source_url] = asyncio.create_task(_run())


async def _await_or_get_prefetched_file(source_url: str, bitrate: int) -> tuple[Path, str] | None:
    cached = _get_prefetched_file(source_url, bitrate)
    if cached:
        return cached
    task = _same_loop_active_task(source_url)
    if task is not None:
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=45.0)
        except Exception:
            pass
        return _get_prefetched_file(source_url, bitrate)
    return None


async def _await_or_get_cached_stream(source_url: str) -> tuple[str, dict[str, str]] | None:
    cached = _get_cached_stream(source_url)
    if cached:
        return cached
    task = _same_loop_active_task(source_url)
    if task is not None:
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=45.0)
        except Exception:
            pass
        return _get_cached_stream(source_url)
    return None


async def _try_download_from_cached_stream(source_url: str, tmp_dir: Path, bitrate: int) -> Path | None:
    cached = await _await_or_get_cached_stream(source_url)
    if not cached:
        return None
    dl = await _download_stream_to_mp3(source_url, cached[0], cached[1], tmp_dir, bitrate)
    return dl[0] if dl else None


def _download_mp3_via_ytdlp_sync(source_url: str, tmp_dir: Path, bitrate: int) -> Path:
    out_tmpl = str(tmp_dir / "raw_ytdlp.%(ext)s")
    is_sc = "soundcloud.com" in source_url.lower()
    is_yt = detect_service(source_url) in ("youtube", "youtube_music")
    fmt = "bestaudio[ext=mp3][protocol^=http]/bestaudio[ext=mp3]/bestaudio/best" if is_sc else "bestaudio/best"

    def _run(clients: list[str] | None) -> Path:
        common = _yt_dlp_common_opts(clients)
        if not is_yt:
            common.pop("extractor_args", None)
        opts = {
            **common,
            "format": fmt,
            "outtmpl": out_tmpl,
            "max_filesize": MAX_AUDIO_SIZE_MB * 1024 * 1024,
            "match_filter": _make_limit_filter(MAX_AUDIO_DURATION_SEC, MAX_AUDIO_SIZE_MB, "audio"),
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([source_url])
        downloaded = [p for p in tmp_dir.glob("raw_ytdlp.*") if not p.name.endswith(".part")]
        if not downloaded:
            raise RuntimeError("Не удалось скачать аудиопоток.")
        raw_file = downloaded[0]
        mp3_path = tmp_dir / "track.mp3"
        if _is_native_mp3_bytes(raw_file):
            raw_file.rename(mp3_path)
            return mp3_path
        _encode_to_mp3_sync(raw_file, mp3_path, bitrate)
        raw_file.unlink(missing_ok=True)
        return mp3_path

    try:
        return _run(["tv_samsung"] if is_yt else None)
    except ValueError:
        raise
    except Exception:
        if not is_yt or not resolve_yt_cookies_file():
            raise
        return _run(["tv_downgraded", "web"])


async def download_tagged_mp3(
    url: str,
    title: str,
    artist: str,
    album: str = "",
    cover_url: str = "",
    service: str = "",
    track_id: str = "",
    duration: int | None = None,
    bitrate: int = 320,
    custom_cover_bytes: bytes | None = None,
    start_sec: str | float | int | None = None,
    end_sec: str | float | int | None = None,
    audio_fx: str = "none",
    speed: float | None = None,
    auto_lyrics: bool = True,
    lyrics_text: str = "",
    synced_lyrics: str = "",
) -> tuple[Path, Path, str, str, str]:
    """Download MP3, optionally trim/apply FX, write clean ID3v2.3 tags + cover + lyrics."""
    t0 = time.monotonic()
    clean_url = validate_url(url)
    resolved_service = service or detect_service(clean_url)
    bitrate = bitrate if bitrate in VALID_BITRATES else 320
    if duration and MAX_AUDIO_DURATION_SEC > 0 and duration > MAX_AUDIO_DURATION_SEC:
        raise ValueError(
            f"Трек слишком длинный (лимит сервера — {_format_limit_duration(MAX_AUDIO_DURATION_SEC)})."
        )

    trim_start, trim_end = validate_trim_range(start_sec, end_sec, duration=duration)
    fx_filter = build_audio_fx_filter(audio_fx, speed)

    user_plain_lyrics = (lyrics_text or "").strip()
    user_synced_lyrics = (synced_lyrics or "").strip()

    async with _DOWNLOAD_SEMAPHORE:
        tmp_dir = Path(tempfile.mkdtemp(prefix="mp3grab_audio_"))
        cover_task: asyncio.Task[bytes | None] | None = None
        if not custom_cover_bytes and cover_url:
            cover_task = asyncio.create_task(_fetch_cover_bytes(cover_url))

        lyrics_task: asyncio.Task[dict[str, Any]] | None = None
        if auto_lyrics and not user_plain_lyrics and not user_synced_lyrics and (artist or title):
            lyrics_task = asyncio.create_task(
                fetch_lyrics(artist=artist, title=title, album=album, duration=duration, timeout=3.5)
            )

        try:
            mp3_path = tmp_dir / "track.mp3"
            audio_origin = resolved_service

            async def _ytdlp_audio_with_timeout(target_url: str) -> Path:
                try:
                    return await asyncio.wait_for(
                        asyncio.to_thread(_download_mp3_via_ytdlp_sync, target_url, tmp_dir, bitrate),
                        timeout=AUDIO_DOWNLOAD_TIMEOUT_SEC,
                    )
                except asyncio.TimeoutError as exc:
                    raise RuntimeError(
                        f"Превышено время загрузки аудио ({AUDIO_DOWNLOAD_TIMEOUT_SEC} сек)."
                    ) from exc

            async def _download_via_odesli_or_search(skip_soundcloud: bool = False) -> tuple[Path, str]:
                matched_list = await _resolve_matched_url_parallel(
                    clean_url, artist, title, duration, skip_soundcloud=skip_soundcloud
                )
                last_err: Exception | None = None
                used_yt_search = any(lbl == "youtube_match" for _, lbl in matched_list)

                for matched_url, origin_label in matched_list:
                    try:
                        out = await _ytdlp_audio_with_timeout(matched_url)
                        return out, origin_label
                    except ValueError:
                        raise
                    except Exception as exc:
                        last_err = exc
                        continue

                if not used_yt_search and (artist or title):
                    try:
                        yt_url = await asyncio.to_thread(_find_best_youtube_audio_url_sync, artist, title, duration)
                        out = await _ytdlp_audio_with_timeout(yt_url)
                        return out, "youtube_match"
                    except ValueError:
                        raise
                    except Exception as exc:
                        last_err = exc

                if not skip_soundcloud and (artist or title):
                    try:
                        sc_url = await asyncio.to_thread(_find_best_soundcloud_audio_url_sync, artist, title, duration)
                        out = await _ytdlp_audio_with_timeout(sc_url)
                        return out, "soundcloud_match"
                    except ValueError:
                        raise
                    except Exception:
                        pass

                if last_err is not None:
                    if _is_youtube_auth_error(last_err):
                        raise RuntimeError(
                            "YouTube запросил авторизацию с IP сервера (и трек не найден на SoundCloud). "
                            "Проверьте файл cookies.txt."
                        ) from last_err
                    raise last_err
                raise ValueError(f"Не удалось найти аудио для «{artist} - {title}».")

            t_audio_start = time.monotonic()
            prefetched = await _await_or_get_prefetched_file(clean_url, bitrate)
            if prefetched is not None:
                shutil.copyfile(prefetched[0], mp3_path)
                audio_origin = prefetched[1]
            elif resolved_service == "yandex" and await _try_yandex_direct_mp3(track_id, mp3_path):
                audio_origin = "yandex_direct"
            elif resolved_service in ("spotify", "yandex", "apple_music", "deezer", "soundcloud_drm"):
                cached_mp3 = await _try_download_from_cached_stream(clean_url, tmp_dir, bitrate)
                if cached_mp3 is not None:
                    mp3_path = cached_mp3
                    audio_origin = f"{resolved_service}_cached"
                else:
                    mp3_path, audio_origin = await _download_via_odesli_or_search(
                        skip_soundcloud=(resolved_service == "soundcloud_drm")
                    )
            else:
                cached_mp3 = await _try_download_from_cached_stream(clean_url, tmp_dir, bitrate)
                if cached_mp3 is not None:
                    mp3_path = cached_mp3
                    audio_origin = f"{resolved_service}_cached"
                else:
                    try:
                        mp3_path = await _ytdlp_audio_with_timeout(clean_url)
                    except ValueError:
                        raise
                    except Exception as exc:
                        if resolved_service == "soundcloud" and "drm" in str(exc).lower() and (artist or title):
                            mp3_path, audio_origin = await _download_via_odesli_or_search(skip_soundcloud=True)
                        elif _is_youtube_auth_error(exc):
                            raise RuntimeError(
                                "YouTube запросил авторизацию с IP сервера. Проверьте файл cookies.txt."
                            ) from exc
                        else:
                            raise
            t_audio = time.monotonic() - t_audio_start

            # Optional trim / audio FX processing via ffmpeg
            if trim_start is not None or trim_end is not None or fx_filter:
                processed_path = tmp_dir / "track_fx.mp3"
                await asyncio.to_thread(
                    apply_audio_trim_fx_sync,
                    mp3_path,
                    processed_path,
                    bitrate,
                    trim_start,
                    trim_end,
                    fx_filter,
                )
                processed_path.replace(mp3_path)

            cover_bytes = custom_cover_bytes
            if cover_task is not None:
                cover_bytes = await cover_task
            elif not cover_bytes and not cover_url and resolved_service == "spotify" and track_id:
                try:
                    async with httpx.AsyncClient(timeout=8.0, headers={"User-Agent": BROWSER_UA}) as client:
                        oe = await client.get(
                            "https://open.spotify.com/oembed",
                            params={"url": f"https://open.spotify.com/track/{track_id}"},
                        )
                        if oe.status_code == 200:
                            cover_url = oe.json().get("thumbnail_url") or ""
                except Exception:
                    pass
                if cover_url:
                    cover_bytes = await _fetch_cover_bytes(cover_url)

            final_plain_lyrics = user_plain_lyrics
            final_synced_lyrics = user_synced_lyrics
            if lyrics_task is not None:
                try:
                    lyr = await asyncio.wait_for(lyrics_task, timeout=1.5)
                    if isinstance(lyr, dict) and lyr.get("found"):
                        final_plain_lyrics = lyr.get("plain_lyrics") or ""
                        final_synced_lyrics = lyr.get("synced_lyrics") or ""
                except Exception:
                    if not lyrics_task.done():
                        lyrics_task.cancel()

            t_tag_start = time.monotonic()
            await asyncio.to_thread(
                tag_mp3,
                mp3_path,
                title,
                artist,
                album,
                cover_bytes,
                final_plain_lyrics,
                final_synced_lyrics,
            )
            t_tag = time.monotonic() - t_tag_start
            t_total = time.monotonic() - t0
            timing = f"total={t_total:.2f}s, audio={t_audio:.2f}s, tag={t_tag:.2f}s"

            filename = build_audio_filename(artist, title, "mp3")
            return tmp_dir, mp3_path, filename, audio_origin, timing
        except Exception:
            if cover_task is not None and not cover_task.done():
                cover_task.cancel()
            if lyrics_task is not None and not lyrics_task.done():
                lyrics_task.cancel()
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise


TIER_MAX_LONG = {
    2160: 3840,
    1440: 2560,
    1080: 1920,
    720: 1280,
    480: 854,
    360: 640,
}


class _JobCancelledError(Exception):
    pass


def _download_youtube_mp4_sync(
    url: str,
    quality: int,
    tmp_dir: Path,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[Path, str]:
    out_tmpl = str(tmp_dir / "video.%(ext)s")
    max_long = TIER_MAX_LONG.get(quality, 1920)
    # Landscape/ultrawide: width<=max_long & height<=quality; portrait Shorts: width<=quality & height<=max_long.
    land = f"[width<={max_long}][height<={quality}]"
    port = f"[width<={quality}][height<={max_long}]"

    if quality <= 1080:
        # Prefer H.264 + AAC for universal playback on iOS, macOS, Windows, and browsers.
        fmt = (
            f"bestvideo{land}[vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
            f"bestvideo{port}[vcodec^=avc1]+bestaudio[acodec^=mp4a]/"
            f"bestvideo{land}[ext=mp4]+bestaudio[ext=m4a]/"
            f"bestvideo{port}[ext=mp4]+bestaudio[ext=m4a]/"
            f"bestvideo{land}+bestaudio/bestvideo{port}+bestaudio/best[height<={quality}]/best"
        )
    else:
        # 2K / 4K streams on YouTube are VP9/AV1; prefer MP4/M4A mux without slow video re-encoding.
        fmt = (
            f"bestvideo{land}[ext=mp4]+bestaudio[ext=m4a]/"
            f"bestvideo{port}[ext=mp4]+bestaudio[ext=m4a]/"
            f"bestvideo{land}+bestaudio[acodec^=mp4a]/"
            f"bestvideo{port}+bestaudio[acodec^=mp4a]/"
            f"bestvideo{land}+bestaudio/bestvideo{port}+bestaudio/best[height<={quality}]/best"
        )

    stream_state = {"seen_files": [], "last_pct": 0.0}

    def _progress_hook(d: dict[str, Any]) -> None:
        if cancel_check and cancel_check():
            raise _JobCancelledError("Скачивание отменено.")
        if not progress_cb:
            return
        status = d.get("status")
        fname = str(d.get("filename") or "")
        if fname and fname not in stream_state["seen_files"]:
            stream_state["seen_files"].append(fname)
        stream_idx = max(0, len(stream_state["seen_files"]) - 1)

        if status == "downloading":
            dl = int(d.get("downloaded_bytes") or 0)
            total = int(d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
            frac = min(1.0, dl / total) if total > 0 else 0.0
            if stream_idx == 0:
                pct = frac * 84.0
                stage = "Скачиваем видеопоток..."
            else:
                pct = 84.0 + frac * 11.0
                stage = "Скачиваем аудиопоток..."
            pct = max(stream_state["last_pct"], min(95.0, pct))
            stream_state["last_pct"] = pct
            progress_cb(
                {
                    "status": "downloading",
                    "percent": round(pct, 1),
                    "downloaded_bytes": dl,
                    "total_bytes": total,
                    "speed_bytes_s": float(d.get("speed") or 0.0),
                    "eta_sec": int(d["eta"]) if d.get("eta") is not None else None,
                    "stage_label": stage,
                }
            )
        elif status == "finished":
            pct = max(stream_state["last_pct"], 84.0 if stream_idx == 0 else 95.0)
            stream_state["last_pct"] = pct
            progress_cb(
                {
                    "status": "downloading" if stream_idx == 0 else "merging",
                    "percent": round(pct, 1),
                    "stage_label": "Видео загружено, скачиваем аудио..." if stream_idx == 0 else "Склеиваем видео и аудио в MP4...",
                }
            )

    def _postprocessor_hook(d: dict[str, Any]) -> None:
        if cancel_check and cancel_check():
            raise _JobCancelledError("Скачивание отменено.")
        if not progress_cb:
            return
        if d.get("status") in ("started", "processing"):
            pct = max(stream_state["last_pct"], 96.0)
            stream_state["last_pct"] = pct
            progress_cb(
                {
                    "status": "merging",
                    "percent": round(pct, 1),
                    "speed_bytes_s": 0.0,
                    "eta_sec": None,
                    "stage_label": "Склеиваем видео и аудио в MP4...",
                }
            )

    is_yt = detect_service(url) in ("youtube", "youtube_music")

    def _run(clients: list[str] | None) -> tuple[Path, str]:
        common = _yt_dlp_common_opts(clients)
        if not is_yt:
            common.pop("extractor_args", None)
        opts: dict[str, Any] = {
            **common,
            "format": fmt,
            "outtmpl": out_tmpl,
            "merge_output_format": "mp4",
            "max_filesize": MAX_VIDEO_SIZE_MB * 1024 * 1024,
            "match_filter": _make_limit_filter(MAX_VIDEO_DURATION_SEC, MAX_VIDEO_SIZE_MB, "video"),
            "postprocessor_args": {
                "merger": ["-movflags", "+faststart"],
            },
        }
        if progress_cb or cancel_check:
            opts["progress_hooks"] = [_progress_hook]
            opts["postprocessor_hooks"] = [_postprocessor_hook]
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            title = (info or {}).get("title") or "Video"

        mp4_files = list(tmp_dir.glob("*.mp4"))
        if not mp4_files:
            candidates = [p for p in tmp_dir.iterdir() if p.is_file()]
            if not candidates:
                raise RuntimeError("Не удалось скачать видео в MP4.")
            mp4_files = candidates
        return mp4_files[0], title

    try:
        return _run(["tv_samsung"] if is_yt else None)
    except (ValueError, _JobCancelledError):
        raise
    except Exception:
        if cancel_check and cancel_check():
            raise _JobCancelledError("Скачивание отменено.")
        if not is_yt or not resolve_yt_cookies_file():
            raise
        return _run(["tv_downgraded", "web"])


async def download_youtube_mp4(
    url: str,
    quality: int = 1080,
    start_sec: str | float | int | None = None,
    end_sec: str | float | int | None = None,
) -> tuple[Path, Path, str]:
    """Download video (YouTube & social platforms) in MP4 with optional trim, return (tmp_dir, mp4_path, filename)."""
    clean_url = validate_url(url)
    service = detect_service(clean_url)
    if service not in VIDEO_SUPPORTED_SERVICES:
        raise ValueError(
            "Для скачивания MP4 нужна ссылка на YouTube, TikTok, Instagram Reels, X/Twitter, Reddit, Pinterest, Twitch или VK Видео."
        )

    trim_start, trim_end = validate_trim_range(start_sec, end_sec)
    q = quality if quality in VALID_VIDEO_QUALITIES else 1080
    async with _DOWNLOAD_SEMAPHORE:
        tmp_dir = Path(tempfile.mkdtemp(prefix="mp3grab_video_"))
        try:
            mp4_path, title = await asyncio.wait_for(
                asyncio.to_thread(_download_youtube_mp4_sync, clean_url, q, tmp_dir),
                timeout=VIDEO_DOWNLOAD_TIMEOUT_SEC,
            )
            if trim_start is not None or trim_end is not None:
                trimmed_path = tmp_dir / "video_trimmed.mp4"
                await asyncio.to_thread(trim_video_sync, mp4_path, trimmed_path, trim_start, trim_end)
                trimmed_path.replace(mp4_path)
            filename = build_video_filename(title, q, "mp4")
            return tmp_dir, mp4_path, filename
        except asyncio.TimeoutError as exc:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise RuntimeError("Превышено время загрузки видео. Попробуйте качество пониже.") from exc
        except ValueError:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise
        except Exception as exc:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            if _is_youtube_auth_error(exc):
                raise RuntimeError(
                    "YouTube запросил авторизацию с IP сервера. "
                    "Добавьте cookies.txt на сервер (YT_COOKIES_FILE, YT_COOKIES_BASE64 или /etc/secrets/cookies.txt)."
                ) from exc
            raise


@dataclass
class Mp4Job:
    job_id: str
    url: str
    quality: int
    start_sec: float | None = None
    end_sec: float | None = None
    status: str = "queued"  # queued | downloading | merging | ready | error | cancelled
    percent: float = 0.0
    downloaded_bytes: int = 0
    total_bytes: int = 0
    speed_bytes_s: float = 0.0
    eta_sec: int | None = None
    stage_label: str = "В очереди..."
    filename: str = ""
    file_size_bytes: int = 0
    error: str = ""
    tmp_dir: Path | None = None
    file_path: Path | None = None
    created_at: float = field(default_factory=time.monotonic)
    updated_at: float = field(default_factory=time.monotonic)
    expires_at: float = 0.0
    cancel_requested: bool = False
    task: asyncio.Task[None] | None = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "quality": self.quality,
            "percent": round(self.percent, 1),
            "downloaded_mb": round(self.downloaded_bytes / (1024 * 1024), 1) if self.downloaded_bytes else 0.0,
            "total_mb": round(self.total_bytes / (1024 * 1024), 1) if self.total_bytes else 0.0,
            "speed_mb_s": round(self.speed_bytes_s / (1024 * 1024), 2) if self.speed_bytes_s else 0.0,
            "eta_sec": self.eta_sec,
            "stage_label": self.stage_label,
            "filename": self.filename,
            "file_size_mb": round(self.file_size_bytes / (1024 * 1024), 1) if self.file_size_bytes else 0.0,
            "download_url": f"/api/jobs/mp4/{self.job_id}/file" if self.status == "ready" else "",
            "error": self.error,
        }


_MP4_JOBS: dict[str, Mp4Job] = {}
_MAX_MP4_JOBS = 12


def _cleanup_job_files(job: Mp4Job) -> None:
    if job.tmp_dir is not None:
        shutil.rmtree(job.tmp_dir, ignore_errors=True)
        job.tmp_dir = None
        job.file_path = None


def prune_mp4_jobs() -> int:
    now = time.monotonic()
    removed = 0
    for jid in list(_MP4_JOBS.keys()):
        job = _MP4_JOBS[jid]
        if job.status in ("ready", "error", "cancelled") and job.expires_at and now >= job.expires_at:
            _cleanup_job_files(job)
            _MP4_JOBS.pop(jid, None)
            removed += 1
    while len(_MP4_JOBS) >= _MAX_MP4_JOBS:
        finished = [j for j in _MP4_JOBS.values() if j.status in ("ready", "error", "cancelled")]
        if not finished:
            break
        oldest = min(finished, key=lambda j: j.created_at)
        _cleanup_job_files(oldest)
        _MP4_JOBS.pop(oldest.job_id, None)
        removed += 1
    return removed


async def _run_mp4_job(job: Mp4Job) -> None:
    tmp_dir: Path | None = None
    try:
        async with _DOWNLOAD_SEMAPHORE:
            if job.cancel_requested:
                job.status = "cancelled"
                job.stage_label = "Отменено."
                job.expires_at = time.monotonic() + 60.0
                return
            tmp_dir = Path(tempfile.mkdtemp(prefix="mp3grab_mp4job_"))
            job.tmp_dir = tmp_dir
            job.status = "downloading"
            job.stage_label = f"Подготовка видео ({job.quality}p)..."
            job.updated_at = time.monotonic()

            def _on_progress(update: dict[str, Any]) -> None:
                for key in (
                    "status",
                    "percent",
                    "downloaded_bytes",
                    "total_bytes",
                    "speed_bytes_s",
                    "eta_sec",
                    "stage_label",
                ):
                    if key in update:
                        setattr(job, key, update[key])
                job.updated_at = time.monotonic()

            mp4_path, title = await asyncio.wait_for(
                asyncio.to_thread(
                    _download_youtube_mp4_sync,
                    job.url,
                    job.quality,
                    tmp_dir,
                    _on_progress,
                    lambda: job.cancel_requested,
                ),
                timeout=VIDEO_DOWNLOAD_TIMEOUT_SEC,
            )

            if job.cancel_requested:
                raise _JobCancelledError("Скачивание отменено.")

            if job.start_sec is not None or job.end_sec is not None:
                job.status = "merging"
                job.percent = max(job.percent, 97.0)
                job.stage_label = "Обрезаем видео по таймкоду..."
                job.speed_bytes_s = 0.0
                job.eta_sec = None
                job.updated_at = time.monotonic()
                trimmed_path = tmp_dir / "video_trimmed.mp4"
                await asyncio.to_thread(trim_video_sync, mp4_path, trimmed_path, job.start_sec, job.end_sec)
                trimmed_path.replace(mp4_path)

            if job.cancel_requested:
                raise _JobCancelledError("Скачивание отменено.")

            job.filename = build_video_filename(title, job.quality, "mp4")
            job.file_path = mp4_path
            job.file_size_bytes = mp4_path.stat().st_size if mp4_path.exists() else 0
            job.percent = 100.0
            job.status = "ready"
            job.stage_label = "Готово к скачиванию"
            job.speed_bytes_s = 0.0
            job.eta_sec = 0
            job.updated_at = time.monotonic()
            job.expires_at = time.monotonic() + MP4_JOB_TTL_SEC
    except (_JobCancelledError, asyncio.CancelledError):
        _cleanup_job_files(job)
        job.status = "cancelled"
        job.stage_label = "Скачивание отменено."
        job.updated_at = time.monotonic()
        job.expires_at = time.monotonic() + 60.0
    except asyncio.TimeoutError:
        _cleanup_job_files(job)
        job.status = "error"
        job.error = "Превышено время загрузки видео. Попробуйте качество пониже."
        job.stage_label = "Ошибка"
        job.updated_at = time.monotonic()
        job.expires_at = time.monotonic() + 120.0
    except ValueError as exc:
        _cleanup_job_files(job)
        job.status = "error"
        job.error = str(exc)
        job.stage_label = "Ошибка"
        job.updated_at = time.monotonic()
        job.expires_at = time.monotonic() + 120.0
    except Exception as exc:
        _cleanup_job_files(job)
        job.status = "error"
        if _is_youtube_auth_error(exc):
            job.error = (
                "YouTube запросил авторизацию с IP сервера. "
                "Добавьте cookies.txt на сервер (YT_COOKIES_FILE, YT_COOKIES_BASE64 или /etc/secrets/cookies.txt)."
            )
        else:
            job.error = f"Ошибка скачивания MP4: {exc}"
        job.stage_label = "Ошибка"
        job.updated_at = time.monotonic()
        job.expires_at = time.monotonic() + 120.0


def start_mp4_job(
    url: str,
    quality: int = 1080,
    start_sec: str | float | int | None = None,
    end_sec: str | float | int | None = None,
) -> Mp4Job:
    clean_url = validate_url(url)
    service = detect_service(clean_url)
    if service not in VIDEO_SUPPORTED_SERVICES:
        raise ValueError(
            "Для скачивания MP4 нужна ссылка на YouTube, TikTok, Instagram Reels, X/Twitter, Reddit, Pinterest, Twitch или VK Видео."
        )
    trim_start, trim_end = validate_trim_range(start_sec, end_sec)
    q = quality if quality in VALID_VIDEO_QUALITIES else 1080
    prune_mp4_jobs()

    job_id = secrets.token_urlsafe(16)
    job = Mp4Job(job_id=job_id, url=clean_url, quality=q, start_sec=trim_start, end_sec=trim_end)
    _MP4_JOBS[job_id] = job
    job.task = asyncio.create_task(_run_mp4_job(job))
    return job


def get_mp4_job(job_id: str) -> Mp4Job | None:
    prune_mp4_jobs()
    return _MP4_JOBS.get(job_id)


def cancel_mp4_job(job_id: str) -> bool:
    job = _MP4_JOBS.get(job_id)
    if not job:
        return False
    job.cancel_requested = True
    if job.status in ("queued", "downloading", "merging"):
        if job.task is not None and not job.task.done():
            job.task.cancel()
        job.status = "cancelled"
        job.stage_label = "Скачивание отменено."
        job.expires_at = time.monotonic() + 60.0
    _cleanup_job_files(job)
    return True


def cleanup_stale_temp_dirs(max_age_sec: float = 1800.0) -> int:
    """Remove orphaned mp3grab_* temp directories and prune expired prefetch/job files."""
    removed = 0
    _prune_prefetched_files()
    prune_mp4_jobs()
    tmp_root = Path(tempfile.gettempdir())
    now = time.time()
    active_job_dirs = {j.tmp_dir for j in _MP4_JOBS.values() if j.tmp_dir is not None}
    for prefix in ("mp3grab_audio_", "mp3grab_video_", "mp3grab_mp4job_"):
        for path in tmp_root.glob(f"{prefix}*"):
            if path in active_job_dirs or not path.is_dir():
                continue
            try:
                if max_age_sec <= 0 or (now - path.stat().st_mtime) >= max_age_sec:
                    shutil.rmtree(path, ignore_errors=True)
                    removed += 1
            except Exception:
                continue
    if _PREFETCH_DIR.is_dir():
        active_pf_paths = {v[1] for v in _PREFETCHED_FILES.values()}
        for item in _PREFETCH_DIR.iterdir():
            if item in active_pf_paths:
                continue
            try:
                if max_age_sec <= 0 or (now - item.stat().st_mtime) >= max_age_sec:
                    if item.is_dir():
                        shutil.rmtree(item, ignore_errors=True)
                    else:
                        item.unlink(missing_ok=True)
                    removed += 1
            except Exception:
                continue
    return removed
