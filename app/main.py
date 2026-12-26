from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
from collections import deque
from collections.abc import Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from app.bot import create_telegram_bot_from_env
from app.lyrics import fetch_lyrics
from app.media import (
    await_prefetched_preview_path,
    cancel_mp4_job,
    cleanup_stale_temp_dirs,
    download_tagged_mp3,
    download_youtube_mp4,
    get_mp4_job,
    get_prefetched_preview_path,
    schedule_audio_prefetch,
    start_mp4_job,
)
from app.services import (
    BROWSER_UA,
    get_yandex_proxy,
    inspect_audio_url,
    inspect_video_url,
    is_safe_cover_url,
    is_safe_preview_url,
    lookup_catalog_preview_url,
    resolve_yt_cookies_file,
    validate_url,
)
from app.subtitles import fetch_subtitles, inspect_subtitles
from app.tagger import content_disposition_header, prepare_square_cover
from app.transcribe import (
    EXPORT_FORMATS,
    DownloadError,
    TranscribeJobManager,
    TranscribeSettings,
    WhisperTranscriber,
    export_transcript,
    is_whisper_available,
    sanitize_filename,
    transcribe_content_disposition_header,
    validate_job_options,
    validate_upload_filename,
)

load_dotenv()

ROOT_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT_DIR / "docs"
MAX_UPLOAD_COVER_BYTES = 10 * 1024 * 1024
MAX_PROXY_COVER_BYTES = 15 * 1024 * 1024
MAX_PROXY_PREVIEW_BYTES = 8 * 1024 * 1024
TRANSCRIBE_CHUNK_SIZE = 64 * 1024
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")

RATE_LIMIT_INSPECT_PER_MIN = int(os.getenv("RATE_LIMIT_INSPECT_PER_MIN", "40"))
RATE_LIMIT_DOWNLOAD_PER_MIN = int(os.getenv("RATE_LIMIT_DOWNLOAD_PER_MIN", "60"))
RATE_LIMIT_VIDEO_PER_MIN = int(os.getenv("RATE_LIMIT_VIDEO_PER_MIN", "12"))

transcribe_settings = TranscribeSettings.from_env()
whisper_transcriber = WhisperTranscriber(transcribe_settings)
transcribe_manager = TranscribeJobManager(transcribe_settings, whisper_transcriber)


def _parse_byte_range(range_header: str, file_size: int) -> tuple[int, int]:
    """Parse an HTTP single byte Range header, returning inclusive (start, end)."""
    header = range_header.strip()
    match = _RANGE_RE.match(header)
    if not match:
        raise ValueError("Invalid Range header")

    start_str, end_str = match.groups()
    if not start_str and not end_str:
        raise ValueError("Empty Range header")

    if not start_str:
        suffix_len = int(end_str)
        if suffix_len <= 0:
            raise ValueError("Invalid suffix range")
        start = max(0, file_size - suffix_len)
        end = file_size - 1
        return start, end

    start = int(start_str)
    if start >= file_size:
        raise ValueError("Range start past EOF")

    end = int(end_str) if end_str else file_size - 1
    end = min(end, file_size - 1)
    if end < start:
        raise ValueError("Range end before start")
    return start, end


def _iter_file_range(path: Path, start: int, end: int) -> Iterator[bytes]:
    remaining = end - start + 1
    with path.open("rb") as fh:
        fh.seek(start)
        while remaining > 0:
            chunk = fh.read(min(TRANSCRIBE_CHUNK_SIZE, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


class SlidingWindowLimiter:
    """Simple per-IP in-memory sliding-window rate limiter (60s window)."""

    def __init__(self, window_sec: float = 60.0) -> None:
        self.window_sec = window_sec
        self._buckets: dict[tuple[str, str], deque[float]] = {}

    def check(self, scope: str, key: str, limit: int) -> None:
        if limit <= 0:
            return
        now = time.monotonic()
        cutoff = now - self.window_sec
        bucket_key = (scope, key)
        q = self._buckets.get(bucket_key)
        if q is None:
            q = deque()
            self._buckets[bucket_key] = q
        while q and q[0] <= cutoff:
            q.popleft()
        if len(q) >= limit:
            retry_after = max(1, int(self.window_sec - (now - q[0])) + 1)
            raise HTTPException(
                status_code=429,
                detail=f"Слишком много запросов. Повторите через {retry_after} сек.",
                headers={"Retry-After": str(retry_after)},
            )
        q.append(now)
        # Periodically prune stale IP keys so memory stays bounded.
        if len(self._buckets) > 2048:
            for k in list(self._buckets.keys()):
                if not self._buckets[k] or self._buckets[k][-1] <= cutoff:
                    self._buckets.pop(k, None)

    def reset(self) -> None:
        self._buckets.clear()


rate_limiter = SlidingWindowLimiter()


def _client_ip(request: Request) -> str:
    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        return xff.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


async def _fetch_safe_proxied_bytes(
    url: str,
    validator,
    max_bytes: int,
    expected_prefix: str,
    timeout: float = 12.0,
) -> tuple[bytes, str]:
    """Fetch remote asset with per-hop allowlist redirect checks and streaming byte cap."""
    current = url
    async with httpx.AsyncClient(
        timeout=timeout,
        headers={"User-Agent": BROWSER_UA},
        follow_redirects=False,
    ) as client:
        for _ in range(4):
            if not validator(current):
                raise HTTPException(status_code=400, detail="Недопустимый источник файла.")
            async with client.stream("GET", current) as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("location")
                    if not loc:
                        raise HTTPException(status_code=502, detail="Некорректный редирект.")
                    current = urljoin(current, loc)
                    continue
                content_type = (resp.headers.get("content-type") or "").lower()
                if resp.status_code != 200 or not content_type.startswith(expected_prefix):
                    raise HTTPException(status_code=404, detail="Ресурс недоступен.")
                cl = resp.headers.get("content-length")
                if cl and cl.isdigit() and int(cl) > max_bytes:
                    raise HTTPException(status_code=413, detail="Файл слишком большой.")
                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.aiter_bytes(chunk_size=64 * 1024):
                    total += len(chunk)
                    if total > max_bytes:
                        raise HTTPException(status_code=413, detail="Файл слишком большой.")
                    chunks.append(chunk)
                return b"".join(chunks), content_type.split(";")[0]
    raise HTTPException(status_code=502, detail="Слишком много перенаправлений.")


@asynccontextmanager
async def lifespan(application: FastAPI):
    cleanup_stale_temp_dirs(max_age_sec=0)
    mgr: TranscribeJobManager = application.state.transcribe_manager
    mgr.cleanup_stale_temp_dirs(max_age_sec=0)

    async def _periodic_cleanup() -> None:
        while True:
            try:
                await asyncio.sleep(60.0)
                cleanup_stale_temp_dirs(max_age_sec=1800.0)
                cur_mgr: TranscribeJobManager = application.state.transcribe_manager
                cur_mgr.cleanup_expired_jobs()
                cur_mgr.cleanup_stale_temp_dirs(max_age_sec=float(cur_mgr.settings.job_ttl_sec))
                cur_mgr.maybe_unload_idle_model()
            except asyncio.CancelledError:
                break
            except Exception:
                continue

    task = asyncio.create_task(_periodic_cleanup())
    bot = create_telegram_bot_from_env(transcriber=mgr.transcriber)
    bot_task: asyncio.Task[None] | None = None
    if bot is not None:
        bot_task = asyncio.create_task(bot.run_forever())

    try:
        yield
    finally:
        task.cancel()
        if bot_task is not None:
            bot_task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        if bot_task is not None:
            try:
                await bot_task
            except asyncio.CancelledError:
                pass
        if bot is not None:
            await bot.close()
        await application.state.transcribe_manager.shutdown()


app = FastAPI(title="gogaMedia", version="2.0.0", lifespan=lifespan)
app.state.transcribe_settings = transcribe_settings
app.state.transcriber = whisper_transcriber
app.state.transcribe_manager = transcribe_manager

cors_origins_raw = os.getenv("CORS_ORIGINS", "*").strip()
cors_origins = ["*"] if cors_origins_raw == "*" else [o.strip() for o in cors_origins_raw.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition", "Content-Range", "Accept-Ranges", "X-Audio-Source", "X-Timing"],
)


class InspectRequest(BaseModel):
    url: str
    mode: str = "audio"  # "audio" | "video"


class PrefetchRequest(BaseModel):
    url: str
    service: str = ""
    artist: str = ""
    title: str = ""
    duration: int | None = None


class VideoDownloadRequest(BaseModel):
    url: str
    quality: int = 1080
    start_sec: str | float | None = None
    end_sec: str | float | None = None


class LyricsRequest(BaseModel):
    artist: str = ""
    title: str = ""
    album: str = ""
    duration: int | None = None


class SubtitlesRequest(BaseModel):
    url: str
    action: str = "list"  # "list" | "fetch"
    lang: str = ""
    format: str = "txt"  # "txt" | "srt"
    auto: bool | None = None


class TranscribeUrlJobRequest(BaseModel):
    url: str = Field(..., min_length=1, max_length=2048)
    language: str = "auto"
    quality: str = "fast"
    vad_filter: bool = True


class SegmentEditItem(BaseModel):
    id: int = Field(..., ge=0)
    text: str


class SegmentPatchRequest(BaseModel):
    segments: list[SegmentEditItem] = Field(..., min_length=1)


def _get_transcribe_manager(request: Request) -> TranscribeJobManager:
    return request.app.state.transcribe_manager


@app.get("/api/health")
async def health(request: Request) -> dict:
    mgr = _get_transcribe_manager(request)
    return {
        "status": "ok",
        "service": "gogaMedia",
        "ffmpeg": shutil.which("ffmpeg") is not None,
        "deno": shutil.which("deno") is not None,
        "whisper": is_whisper_available(),
        "whisper_model": mgr.settings.whisper_model,
        "yandex_direct": bool(os.getenv("YANDEX_MUSIC_TOKEN", "").strip()),
        "yandex_proxy": get_yandex_proxy() is not None,
        "yt_cookies": resolve_yt_cookies_file() is not None,
        "spotify_api": bool(
            os.getenv("SPOTIFY_CLIENT_ID", "").strip() and os.getenv("SPOTIFY_CLIENT_SECRET", "").strip()
        ),
        "telegram_bot": bool(os.getenv("TELEGRAM_BOT_TOKEN", "").strip()),
    }


@app.post("/api/inspect")
async def inspect_link(payload: InspectRequest, request: Request) -> dict:
    rate_limiter.check("inspect", _client_ip(request), RATE_LIMIT_INSPECT_PER_MIN)
    try:
        if payload.mode == "video":
            return await inspect_video_url(payload.url)
        meta = await inspect_audio_url(payload.url)
        if meta.kind == "track" and meta.source_url:
            schedule_audio_prefetch(
                meta.source_url,
                service=meta.service,
                artist=meta.artist,
                title=meta.title,
                duration=meta.duration,
            )
        return meta.to_dict()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Ошибка при получении данных: {exc}") from exc


@app.post("/api/prefetch")
async def trigger_prefetch(payload: PrefetchRequest, request: Request) -> dict:
    rate_limiter.check("inspect", _client_ip(request), RATE_LIMIT_INSPECT_PER_MIN)
    try:
        clean_url = validate_url(payload.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    schedule_audio_prefetch(
        clean_url,
        service=payload.service,
        artist=payload.artist[:200],
        title=payload.title[:200],
        duration=payload.duration,
    )
    return {"status": "scheduled"}


@app.get("/api/cover-proxy")
async def cover_proxy(url: str = Query(...)) -> Response:
    if not is_safe_cover_url(url):
        raise HTTPException(status_code=400, detail="Недопустимый источник обложки.")
    try:
        data, media_type = await _fetch_safe_proxied_bytes(
            url,
            validator=is_safe_cover_url,
            max_bytes=MAX_PROXY_COVER_BYTES,
            expected_prefix="image/",
            timeout=12.0,
        )
        return Response(
            content=data,
            media_type=media_type,
            headers={"Cache-Control": "public, max-age=3600"},
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Не удалось загрузить обложку: {exc}") from exc


@app.get("/api/preview-proxy")
async def preview_proxy(url: str = Query(...)) -> Response:
    if not is_safe_preview_url(url):
        raise HTTPException(status_code=400, detail="Недопустимый источник аудио-превью.")
    try:
        data, media_type = await _fetch_safe_proxied_bytes(
            url,
            validator=is_safe_preview_url,
            max_bytes=MAX_PROXY_PREVIEW_BYTES,
            expected_prefix="audio/",
            timeout=15.0,
        )
        return Response(
            content=data,
            media_type=media_type,
            headers={"Cache-Control": "public, max-age=1800"},
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Не удалось загрузить превью: {exc}") from exc


class PreviewResolveRequest(BaseModel):
    url: str = ""
    service: str = ""
    artist: str = ""
    title: str = ""
    duration: int | None = None
    allow_prefetch_wait: bool = True


@app.post("/api/preview/resolve")
async def resolve_preview(payload: PreviewResolveRequest, request: Request) -> dict:
    """Resolve playable preview audio for any platform: ready prefetch -> Deezer/iTunes catalog -> await prefetch."""
    rate_limiter.check("inspect", _client_ip(request), RATE_LIMIT_INSPECT_PER_MIN)
    clean_url = ""
    if payload.url.strip():
        try:
            clean_url = validate_url(payload.url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # 1. Instant hit (~0ms) if the full MP3 is already warmed up in the prefetch cache.
    if clean_url and get_prefetched_preview_path(clean_url) is not None:
        return {
            "mode": "prefetch",
            "audio_url": f"/api/preview/prefetched?url={quote(clean_url, safe='')}",
        }

    # 2. Fast (~250ms) Deezer / iTunes 30s catalog preview lookup by artist + title.
    artist = payload.artist[:200].strip()
    title = payload.title[:200].strip()
    if artist or title:
        catalog_url = await lookup_catalog_preview_url(artist, title)
        if catalog_url:
            return {"mode": "catalog", "audio_url": catalog_url}

    # 3. For unreleased tracks / YouTube clips missing from catalogs, await active prefetch (or schedule one).
    if payload.allow_prefetch_wait and clean_url:
        schedule_audio_prefetch(
            clean_url,
            service=payload.service,
            artist=artist,
            title=title,
            duration=payload.duration,
        )
        ready_path = await await_prefetched_preview_path(clean_url, timeout=20.0)
        if ready_path is not None:
            return {
                "mode": "prefetch",
                "audio_url": f"/api/preview/prefetched?url={quote(clean_url, safe='')}",
            }

    raise HTTPException(status_code=404, detail="Превью для этого трека недоступно.")


@app.get("/api/preview/prefetched")
async def stream_prefetched_preview(url: str = Query(...)) -> FileResponse:
    try:
        clean_url = validate_url(url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    path = get_prefetched_preview_path(clean_url)
    if path is None or not path.exists():
        raise HTTPException(status_code=404, detail="Кеш превью истёк.")
    return FileResponse(
        path=str(path),
        media_type="audio/mpeg",
        headers={"Cache-Control": "private, max-age=300"},
    )


@app.post("/api/lyrics")
async def api_lyrics(payload: LyricsRequest, request: Request) -> dict:
    rate_limiter.check("inspect", _client_ip(request), RATE_LIMIT_INSPECT_PER_MIN)
    return await fetch_lyrics(
        artist=payload.artist[:200],
        title=payload.title[:200],
        album=payload.album[:200],
        duration=payload.duration,
        timeout=5.0,
    )


@app.post("/api/subtitles")
async def api_subtitles(payload: SubtitlesRequest, request: Request) -> dict:
    rate_limiter.check("inspect", _client_ip(request), RATE_LIMIT_INSPECT_PER_MIN)
    try:
        action = (payload.action or "list").strip().lower()
        if action == "fetch" or (payload.lang.strip() and action != "list"):
            return await fetch_subtitles(
                payload.url,
                lang=payload.lang,
                fmt=payload.format,
                auto=payload.auto,
            )
        return await inspect_subtitles(payload.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Ошибка загрузки субтитров: {exc}") from exc


@app.post("/api/download/mp3")
async def api_download_mp3(
    request: Request,
    url: str = Form(...),
    title: str = Form(...),
    artist: str = Form(""),
    album: str = Form(""),
    cover_url: str = Form(""),
    service: str = Form(""),
    track_id: str = Form(""),
    duration: int | None = Form(None),
    bitrate: int = Form(320),
    start_sec: str = Form(""),
    end_sec: str = Form(""),
    audio_fx: str = Form("none"),
    speed: str = Form(""),
    auto_lyrics: bool = Form(True),
    lyrics_text: str = Form(""),
    synced_lyrics: str = Form(""),
    cover_file: UploadFile | None = File(None),
) -> FileResponse:
    rate_limiter.check("download_mp3", _client_ip(request), RATE_LIMIT_DOWNLOAD_PER_MIN)
    custom_cover_bytes: bytes | None = None
    if cover_file is not None and cover_file.filename:
        raw = await cover_file.read(MAX_UPLOAD_COVER_BYTES + 1)
        if len(raw) > MAX_UPLOAD_COVER_BYTES:
            raise HTTPException(status_code=413, detail="Файл обложки слишком большой (максимум 10 МБ).")
        if raw:
            try:
                # Validate & re-encode at the trust boundary so fake/malicious files fail immediately.
                custom_cover_bytes = prepare_square_cover(raw)
            except Exception as exc:
                raise HTTPException(
                    status_code=400,
                    detail="Файл обложки не похож на корректное изображение (нужен JPEG, PNG или WebP).",
                ) from exc

    parsed_speed: float | None = None
    if speed.strip():
        try:
            parsed_speed = float(speed.strip().replace(",", "."))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Скорость должна быть числом от 0.5 до 2.0.") from exc

    title = title[:200]
    artist = artist[:200]
    album = album[:200]
    lyrics_text = lyrics_text[:100_000]
    synced_lyrics = synced_lyrics[:100_000]

    try:
        tmp_dir, mp3_path, filename, audio_origin, timing = await download_tagged_mp3(
            url=url,
            title=title,
            artist=artist,
            album=album,
            cover_url=cover_url,
            service=service,
            track_id=track_id,
            duration=duration,
            bitrate=bitrate,
            custom_cover_bytes=custom_cover_bytes,
            start_sec=start_sec or None,
            end_sec=end_sec or None,
            audio_fx=audio_fx,
            speed=parsed_speed,
            auto_lyrics=auto_lyrics,
            lyrics_text=lyrics_text,
            synced_lyrics=synced_lyrics,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Ошибка скачивания MP3: {exc}") from exc

    return FileResponse(
        path=str(mp3_path),
        media_type="audio/mpeg",
        headers={
            "Content-Disposition": content_disposition_header(filename),
            "X-Audio-Source": audio_origin,
            "X-Timing": timing,
        },
        background=BackgroundTask(shutil.rmtree, tmp_dir, True),
    )


@app.post("/api/download/mp4")
async def api_download_mp4(payload: VideoDownloadRequest, request: Request) -> FileResponse:
    rate_limiter.check("download_mp4", _client_ip(request), RATE_LIMIT_VIDEO_PER_MIN)
    try:
        tmp_dir, mp4_path, filename = await download_youtube_mp4(
            payload.url,
            payload.quality,
            start_sec=payload.start_sec,
            end_sec=payload.end_sec,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Ошибка скачивания MP4: {exc}") from exc

    return FileResponse(
        path=str(mp4_path),
        media_type="video/mp4",
        headers={"Content-Disposition": content_disposition_header(filename)},
        background=BackgroundTask(shutil.rmtree, tmp_dir, True),
    )


@app.post("/api/jobs/mp4")
async def create_mp4_job(payload: VideoDownloadRequest, request: Request) -> dict:
    rate_limiter.check("download_mp4", _client_ip(request), RATE_LIMIT_VIDEO_PER_MIN)
    try:
        job = start_mp4_job(
            payload.url,
            payload.quality,
            start_sec=payload.start_sec,
            end_sec=payload.end_sec,
        )
        return job.to_public_dict()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Не удалось запустить загрузку MP4: {exc}") from exc


@app.get("/api/jobs/mp4/{job_id}")
async def read_mp4_job(job_id: str) -> dict:
    job = get_mp4_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Задача скачивания не найдена или истекла.")
    return job.to_public_dict()


@app.get("/api/jobs/mp4/{job_id}/events")
async def stream_mp4_job_events(job_id: str, request: Request) -> StreamingResponse:
    job = get_mp4_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Задача скачивания не найдена или истекла.")

    async def _gen():
        last_payload = ""
        heartbeat_at = time.monotonic()
        while True:
            if await request.is_disconnected():
                break
            cur = get_mp4_job(job_id)
            if cur is None:
                yield f"data: {json.dumps({'status': 'error', 'error': 'Задача истекла.'}, ensure_ascii=False)}\n\n"
                break
            snapshot = json.dumps(cur.to_public_dict(), ensure_ascii=False)
            if snapshot != last_payload:
                yield f"data: {snapshot}\n\n"
                last_payload = snapshot
                heartbeat_at = time.monotonic()
            elif time.monotonic() - heartbeat_at >= 10.0:
                yield ": keepalive\n\n"
                heartbeat_at = time.monotonic()
            if cur.status in ("ready", "error", "cancelled"):
                break
            await asyncio.sleep(0.35)

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/jobs/mp4/{job_id}/file")
async def download_mp4_job_file(job_id: str) -> FileResponse:
    job = get_mp4_job(job_id)
    if job is None or job.status != "ready" or job.file_path is None or not job.file_path.exists():
        raise HTTPException(status_code=404, detail="Файл MP4 ещё не готов или срок хранения истёк.")
    return FileResponse(
        path=str(job.file_path),
        media_type="video/mp4",
        headers={"Content-Disposition": content_disposition_header(job.filename or "video.mp4")},
    )


@app.delete("/api/jobs/mp4/{job_id}")
async def delete_mp4_job(job_id: str) -> dict:
    if not cancel_mp4_job(job_id):
        raise HTTPException(status_code=404, detail="Задача не найдена.")
    return {"status": "cancelled"}


# ---------------------------------------------------------------------------
# Speech-to-Text Transcription API (/api/transcribe/...)
# ---------------------------------------------------------------------------


@app.get("/api/transcribe/config")
async def transcribe_public_config(request: Request) -> dict[str, Any]:
    mgr = _get_transcribe_manager(request)
    return mgr.settings.public_config()


@app.post("/api/transcribe/jobs/upload", status_code=202)
async def create_transcribe_upload_job(
    request: Request,
    file: UploadFile = File(...),
    language: str = Form("auto"),
    quality: str = Form("fast"),
    vad_filter: bool = Form(True),
) -> dict[str, Any]:
    mgr = _get_transcribe_manager(request)
    rate_limiter.check("transcribe", _client_ip(request), mgr.settings.rate_limit_per_min)
    mgr.ensure_available()
    validate_job_options(language, quality)

    original_filename = file.filename or ""
    try:
        _, ext = validate_upload_filename(original_filename)
    except DownloadError as exc:
        await file.close()
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    job_id = mgr.new_job_id()
    work_dir = mgr.make_work_dir(job_id)
    upload_path = work_dir / f"upload.{ext}"
    max_bytes = mgr.settings.max_file_size_bytes
    total_written = 0

    try:
        with upload_path.open("wb") as out:
            while True:
                chunk = await file.read(TRANSCRIBE_CHUNK_SIZE)
                if not chunk:
                    break
                total_written += len(chunk)
                if total_written > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"Файл превышает максимальный размер ({mgr.settings.max_file_size_mb} МБ).",
                    )
                out.write(chunk)
    except Exception:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise
    finally:
        await file.close()

    if total_written == 0:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise HTTPException(status_code=400, detail="Загруженный файл пуст.")

    job = mgr.create_upload_job(
        job_id=job_id,
        work_dir=work_dir,
        upload_path=upload_path,
        original_filename=original_filename,
        language=language,
        quality=quality,
        vad_filter=vad_filter,
    )
    return job.to_dict()


@app.post("/api/transcribe/jobs/url", status_code=202)
async def create_transcribe_url_job(request: Request, payload: TranscribeUrlJobRequest) -> dict[str, Any]:
    mgr = _get_transcribe_manager(request)
    rate_limiter.check("transcribe", _client_ip(request), mgr.settings.rate_limit_per_min)
    job = mgr.create_url_job(
        raw_url=payload.url,
        language=payload.language,
        quality=payload.quality,
        vad_filter=payload.vad_filter,
    )
    return job.to_dict()


@app.get("/api/transcribe/jobs/{job_id}")
async def get_transcribe_job(job_id: str, request: Request) -> dict[str, Any]:
    mgr = _get_transcribe_manager(request)
    return mgr.get_job(job_id).to_dict()


@app.get("/api/transcribe/jobs/{job_id}/events")
async def stream_transcribe_job_events(job_id: str, request: Request) -> StreamingResponse:
    mgr = _get_transcribe_manager(request)
    mgr.get_job(job_id)  # Ensure 404 before opening SSE stream
    return StreamingResponse(
        mgr.subscribe(job_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/transcribe/jobs/{job_id}/audio")
async def stream_transcribe_job_audio(job_id: str, request: Request) -> Response:
    mgr = _get_transcribe_manager(request)
    job = mgr.get_job(job_id)
    if not job.playback_path or not job.playback_path.is_file():
        raise HTTPException(status_code=404, detail="Аудиофайл ещё не готов или недоступен.")

    audio_path = job.playback_path
    file_size = audio_path.stat().st_size
    if file_size <= 0:
        raise HTTPException(status_code=404, detail="Аудиофайл пуст.")

    range_header = request.headers.get("range")
    if range_header:
        try:
            start, end = _parse_byte_range(range_header, file_size)
        except ValueError:
            return Response(
                status_code=416,
                headers={
                    "Content-Range": f"bytes */{file_size}",
                    "Accept-Ranges": "bytes",
                },
            )
        content_length = end - start + 1
        return StreamingResponse(
            _iter_file_range(audio_path, start, end),
            status_code=206,
            media_type=job.playback_mime,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Content-Length": str(content_length),
                "Cache-Control": f"private, max-age={mgr.settings.job_ttl_sec}",
            },
        )

    return StreamingResponse(
        _iter_file_range(audio_path, 0, file_size - 1),
        status_code=200,
        media_type=job.playback_mime,
        headers={
            "Accept-Ranges": "bytes",
            "Content-Length": str(file_size),
            "Cache-Control": f"private, max-age={mgr.settings.job_ttl_sec}",
        },
    )


@app.patch("/api/transcribe/jobs/{job_id}/segments")
async def patch_transcribe_segments(
    job_id: str,
    payload: SegmentPatchRequest,
    request: Request,
) -> dict[str, Any]:
    mgr = _get_transcribe_manager(request)
    updates = [{"id": item.id, "text": item.text} for item in payload.segments]
    segments = mgr.update_segments(job_id, updates)
    return {"id": job_id, "segments": segments}


@app.get("/api/transcribe/jobs/{job_id}/export")
async def export_transcribe_job(
    job_id: str,
    request: Request,
    format: str = Query("txt", alias="format"),
) -> Response:
    mgr = _get_transcribe_manager(request)
    job = mgr.get_job(job_id)
    if format.strip().lower() not in EXPORT_FORMATS:
        raise HTTPException(
            status_code=400,
            detail=f"Неподдерживаемый формат экспорта: {format}. Доступны: {', '.join(EXPORT_FORMATS)}.",
        )
    if job.status not in ("done", "transcribing") and not job.segments:
        raise HTTPException(status_code=409, detail="Расшифровка ещё не завершена.")

    content, media_type, ext = export_transcript(
        format,
        job.segments,
        title=job.title,
        language=job.language_detected or job.language_requested,
        duration=job.duration or 0.0,
        language_probability=job.language_probability,
    )
    suffix = "_timestamps" if format.strip().lower() == "txt_ts" else ""
    filename = f"{sanitize_filename(job.title)}{suffix}.{ext}"
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": transcribe_content_disposition_header(filename),
            "Cache-Control": "no-store",
        },
    )


@app.delete("/api/transcribe/jobs/{job_id}")
async def delete_transcribe_job(job_id: str, request: Request) -> dict[str, Any]:
    mgr = _get_transcribe_manager(request)
    await mgr.delete_job(job_id)
    return {"deleted": True, "id": job_id}


if STATIC_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
