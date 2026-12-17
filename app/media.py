from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import httpx
import yt_dlp

from app.services import (
    BROWSER_UA,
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

# Server safety limits (override via env vars on larger servers).
MAX_AUDIO_DURATION_SEC = int(os.getenv("MAX_AUDIO_DURATION_SEC", "1800"))  # 30 min
MAX_AUDIO_SIZE_MB = int(os.getenv("MAX_AUDIO_SIZE_MB", "150"))
MAX_VIDEO_DURATION_SEC = int(os.getenv("MAX_VIDEO_DURATION_SEC", "7200"))  # 2 hours
MAX_VIDEO_SIZE_MB = int(os.getenv("MAX_VIDEO_SIZE_MB", "1500"))  # 1.5 GB
MAX_CONCURRENT_DOWNLOADS = max(1, int(os.getenv("MAX_CONCURRENT_DOWNLOADS", "2")))
_DOWNLOAD_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)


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
_ACTIVE_PREFETCH: tuple[str, asyncio.Task[None]] | None = None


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


async def _lookup_odesli_links(source_url: str) -> dict[str, str]:
    """Resolve exact official YouTube Music / YouTube / SoundCloud URLs via Song.link (Odesli) ISRC matching."""
    if not source_url:
        return {}
    try:
        async with httpx.AsyncClient(timeout=6.0, headers={"User-Agent": BROWSER_UA}) as client:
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
        **_yt_dlp_common_opts(),
        "skip_download": True,
        "extract_flat": "in_playlist",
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
    opts = {
        **_yt_dlp_common_opts(["tv_samsung"]),
        "format": "bestaudio[protocol^=http]/bestaudio/best",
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


def _is_native_mp3_bytes(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            head = fh.read(3)
        if len(head) < 2:
            return False
        return head == b"ID3" or (head[0] == 0xFF and (head[1] & 0xE0) == 0xE0)
    except Exception:
        return False


def schedule_audio_prefetch(
    source_url: str,
    service: str = "",
    artist: str = "",
    title: str = "",
    duration: int | None = None,
) -> None:
    """Kick off a single background prefetch while the user reviews track tags."""
    global _ACTIVE_PREFETCH
    if not source_url or _get_cached_stream(source_url):
        return
    if _ACTIVE_PREFETCH is not None:
        prev_url, prev_task = _ACTIVE_PREFETCH
        if prev_url == source_url and not prev_task.done():
            return
        if not prev_task.done():
            prev_task.cancel()

    async def _run() -> None:
        try:
            target_url = source_url
            if service in ("spotify", "yandex", "apple_music", "deezer", "soundcloud_drm"):
                odesli_links = await _lookup_odesli_links(source_url)
                platforms = ["youtubeMusic", "youtube"]
                if service != "soundcloud_drm":
                    platforms.append("soundcloud")
                matched = next((odesli_links[p] for p in platforms if odesli_links.get(p)), "")
                if not matched and (artist or title):
                    matched = await asyncio.to_thread(_find_best_youtube_audio_url_sync, artist, title, duration)
                if not matched:
                    return
                target_url = matched

            res = await asyncio.to_thread(_resolve_direct_audio_stream_sync, target_url)
            if res:
                _store_cached_stream(source_url, res[0], res[1])
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    _ACTIVE_PREFETCH = (source_url, asyncio.create_task(_run()))


async def _await_or_get_cached_stream(source_url: str) -> tuple[str, dict[str, str]] | None:
    cached = _get_cached_stream(source_url)
    if cached:
        return cached
    if _ACTIVE_PREFETCH is not None and _ACTIVE_PREFETCH[0] == source_url and not _ACTIVE_PREFETCH[1].done():
        try:
            await asyncio.wait_for(asyncio.shield(_ACTIVE_PREFETCH[1]), timeout=45.0)
        except Exception:
            pass
        return _get_cached_stream(source_url)
    return None


def _encode_to_mp3_sync(raw_path: Path, mp3_path: Path, bitrate: int) -> None:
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
    )


async def _try_download_from_cached_stream(source_url: str, tmp_dir: Path, bitrate: int) -> Path | None:
    cached = await _await_or_get_cached_stream(source_url)
    if not cached:
        return None
    stream_url, headers = cached
    if stream_url == "__REJECTED__":
        raise ValueError(headers.get("reason") or "Трек превышает лимит сервера.")

    raw_path = tmp_dir / "raw_audio"
    mp3_path = tmp_dir / "track.mp3"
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
            return None
        # Skip ffmpeg re-encoding when the upstream stream is already native MP3 (e.g. SoundCloud progressive MP3).
        if (
            "audio/mpeg" in content_type or stream_url.lower().split("?")[0].endswith(".mp3")
        ) and _is_native_mp3_bytes(raw_path):
            raw_path.rename(mp3_path)
            return mp3_path
        await asyncio.to_thread(_encode_to_mp3_sync, raw_path, mp3_path, bitrate)
        return mp3_path
    except ValueError:
        raise
    except Exception:
        _AUDIO_STREAM_CACHE.pop(source_url, None)
        return None


def _download_mp3_via_ytdlp_sync(source_url: str, tmp_dir: Path, bitrate: int) -> Path:
    out_tmpl = str(tmp_dir / "track.%(ext)s")

    def _run(clients: list[str] | None) -> Path:
        opts = {
            **_yt_dlp_common_opts(clients),
            "format": "bestaudio/best",
            "outtmpl": out_tmpl,
            "max_filesize": MAX_AUDIO_SIZE_MB * 1024 * 1024,
            "match_filter": _make_limit_filter(MAX_AUDIO_DURATION_SEC, MAX_AUDIO_SIZE_MB, "audio"),
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": str(bitrate),
                }
            ],
            "postprocessor_args": {
                "extractaudio": ["-compression_level", "9"],
            },
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([source_url])
        mp3_files = list(tmp_dir.glob("*.mp3"))
        if not mp3_files:
            raise RuntimeError("Не удалось сконвертировать аудио в MP3.")
        return mp3_files[0]

    try:
        return _run(["tv_samsung"])
    except ValueError:
        raise
    except Exception:
        if not resolve_yt_cookies_file():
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
) -> tuple[Path, Path, str, str]:
    """Download MP3, write clean ID3v2.3 tags + square cover, return (tmp_dir, mp3_path, filename, audio_origin)."""
    clean_url = validate_url(url)
    resolved_service = service or detect_service(clean_url)
    bitrate = bitrate if bitrate in VALID_BITRATES else 320
    if duration and MAX_AUDIO_DURATION_SEC > 0 and duration > MAX_AUDIO_DURATION_SEC:
        raise ValueError(
            f"Трек слишком длинный (лимит сервера — {_format_limit_duration(MAX_AUDIO_DURATION_SEC)})."
        )

    async with _DOWNLOAD_SEMAPHORE:
        tmp_dir = Path(tempfile.mkdtemp(prefix="mp3grab_audio_"))
        cover_task: asyncio.Task[bytes | None] | None = None
        if not custom_cover_bytes and cover_url:
            cover_task = asyncio.create_task(_fetch_cover_bytes(cover_url))
        try:
            mp3_path = tmp_dir / "track.mp3"
            audio_origin = resolved_service

            async def _download_via_odesli_or_search(skip_soundcloud: bool = False) -> tuple[Path, str]:
                odesli_links = await _lookup_odesli_links(clean_url)
                platforms = [
                    ("youtubeMusic", "odesli_youtube_music"),
                    ("youtube", "odesli_youtube"),
                ]
                if not skip_soundcloud:
                    platforms.append(("soundcloud", "odesli_soundcloud"))
                for platform_key, origin_label in platforms:
                    matched_url = odesli_links.get(platform_key)
                    if not matched_url:
                        continue
                    try:
                        out = await asyncio.to_thread(_download_mp3_via_ytdlp_sync, matched_url, tmp_dir, bitrate)
                        return out, origin_label
                    except ValueError:
                        raise
                    except Exception:
                        continue

                try:
                    yt_url = await asyncio.to_thread(_find_best_youtube_audio_url_sync, artist, title, duration)
                    out = await asyncio.to_thread(_download_mp3_via_ytdlp_sync, yt_url, tmp_dir, bitrate)
                    return out, "youtube_match"
                except ValueError:
                    raise
                except Exception as yt_err:
                    if not skip_soundcloud:
                        try:
                            sc_url = await asyncio.to_thread(
                                _find_best_soundcloud_audio_url_sync, artist, title, duration
                            )
                            out = await asyncio.to_thread(_download_mp3_via_ytdlp_sync, sc_url, tmp_dir, bitrate)
                            return out, "soundcloud_match"
                        except ValueError:
                            raise
                        except Exception:
                            pass
                    if _is_youtube_auth_error(yt_err):
                        raise RuntimeError(
                            "YouTube запросил авторизацию с IP сервера (и трек не найден на SoundCloud). "
                            "Добавьте файл cookies.txt в Render → Environment → Secret Files."
                        ) from yt_err
                    raise yt_err

            if resolved_service == "yandex" and await _try_yandex_direct_mp3(track_id, mp3_path):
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
                        mp3_path = await asyncio.to_thread(_download_mp3_via_ytdlp_sync, clean_url, tmp_dir, bitrate)
                    except ValueError:
                        raise
                    except Exception as exc:
                        if resolved_service == "soundcloud" and "drm" in str(exc).lower() and (artist or title):
                            mp3_path, audio_origin = await _download_via_odesli_or_search(skip_soundcloud=True)
                        elif _is_youtube_auth_error(exc):
                            raise RuntimeError(
                                "YouTube запросил авторизацию с IP сервера. "
                                "Добавьте файл cookies.txt в Render → Environment → Secret Files."
                            ) from exc
                        else:
                            raise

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

            await asyncio.to_thread(tag_mp3, mp3_path, title, artist, album, cover_bytes)
            filename = build_audio_filename(artist, title, "mp3")
            return tmp_dir, mp3_path, filename, audio_origin
        except Exception:
            if cover_task is not None and not cover_task.done():
                cover_task.cancel()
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


def _download_youtube_mp4_sync(url: str, quality: int, tmp_dir: Path) -> tuple[Path, str]:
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

    def _run(clients: list[str] | None) -> tuple[Path, str]:
        opts = {
            **_yt_dlp_common_opts(clients),
            "format": fmt,
            "outtmpl": out_tmpl,
            "merge_output_format": "mp4",
            "max_filesize": MAX_VIDEO_SIZE_MB * 1024 * 1024,
            "match_filter": _make_limit_filter(MAX_VIDEO_DURATION_SEC, MAX_VIDEO_SIZE_MB, "video"),
            "postprocessor_args": {
                "merger": ["-movflags", "+faststart"],
            },
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            title = (info or {}).get("title") or "YouTube Video"

        mp4_files = list(tmp_dir.glob("*.mp4"))
        if not mp4_files:
            candidates = [p for p in tmp_dir.iterdir() if p.is_file()]
            if not candidates:
                raise RuntimeError("Не удалось скачать видео в MP4.")
            mp4_files = candidates
        return mp4_files[0], title

    try:
        return _run(["tv_samsung"])
    except ValueError:
        raise
    except Exception:
        if not resolve_yt_cookies_file():
            raise
        return _run(["tv_downgraded", "web"])


async def download_youtube_mp4(url: str, quality: int = 1080) -> tuple[Path, Path, str]:
    """Download YouTube video in MP4 up to requested quality (360..2160p), return (tmp_dir, mp4_path, filename)."""
    clean_url = validate_url(url)
    service = detect_service(clean_url)
    if service not in ("youtube", "youtube_music"):
        raise ValueError("Для скачивания MP4 нужна ссылка на YouTube.")

    q = quality if quality in VALID_VIDEO_QUALITIES else 1080
    async with _DOWNLOAD_SEMAPHORE:
        tmp_dir = Path(tempfile.mkdtemp(prefix="mp3grab_video_"))
        try:
            mp4_path, title = await asyncio.to_thread(_download_youtube_mp4_sync, clean_url, q, tmp_dir)
            filename = build_video_filename(title, q, "mp4")
            return tmp_dir, mp4_path, filename
        except ValueError:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise
        except Exception as exc:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            if _is_youtube_auth_error(exc):
                raise RuntimeError(
                    "YouTube запросил авторизацию с IP сервера. "
                    "Добавьте файл cookies.txt в Render → Environment → Secret Files."
                ) from exc
            raise
