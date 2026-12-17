from __future__ import annotations

import os
import shutil
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.background import BackgroundTask

from app.media import download_tagged_mp3, download_youtube_mp4, schedule_audio_prefetch
from app.services import (
    BROWSER_UA,
    get_yandex_proxy,
    inspect_audio_url,
    inspect_video_url,
    is_safe_cover_url,
    resolve_yt_cookies_file,
)
from app.tagger import content_disposition_header, prepare_square_cover

load_dotenv()

ROOT_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT_DIR / "docs"
MAX_UPLOAD_COVER_BYTES = 10 * 1024 * 1024

app = FastAPI(title="MP3 Grabber", version="1.0.0")

cors_origins_raw = os.getenv("CORS_ORIGINS", "*").strip()
cors_origins = ["*"] if cors_origins_raw == "*" else [o.strip() for o in cors_origins_raw.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition", "X-Audio-Source", "X-Timing"],
)


class InspectRequest(BaseModel):
    url: str
    mode: str = "audio"  # "audio" | "video"


class VideoDownloadRequest(BaseModel):
    url: str
    quality: int = 1080


@app.get("/api/health")
async def health() -> dict:
    return {
        "status": "ok",
        "ffmpeg": shutil.which("ffmpeg") is not None,
        "deno": shutil.which("deno") is not None,
        "yandex_direct": bool(os.getenv("YANDEX_MUSIC_TOKEN", "").strip()),
        "yandex_proxy": get_yandex_proxy() is not None,
        "yt_cookies": resolve_yt_cookies_file() is not None,
        "spotify_api": bool(
            os.getenv("SPOTIFY_CLIENT_ID", "").strip() and os.getenv("SPOTIFY_CLIENT_SECRET", "").strip()
        ),
    }


@app.post("/api/inspect")
async def inspect_link(payload: InspectRequest) -> dict:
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


@app.get("/api/cover-proxy")
async def cover_proxy(url: str = Query(...)) -> Response:
    if not is_safe_cover_url(url):
        raise HTTPException(status_code=400, detail="Недопустимый источник обложки.")
    try:
        async with httpx.AsyncClient(
            timeout=12.0,
            headers={"User-Agent": BROWSER_UA},
            follow_redirects=True,
        ) as client:
            resp = await client.get(url)
            content_type = resp.headers.get("content-type", "")
            if resp.status_code != 200 or not content_type.startswith("image/"):
                raise HTTPException(status_code=404, detail="Обложка недоступна.")
            return Response(
                content=resp.content,
                media_type=content_type.split(";")[0],
                headers={"Cache-Control": "public, max-age=3600"},
            )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Не удалось загрузить обложку: {exc}") from exc


@app.post("/api/download/mp3")
async def api_download_mp3(
    url: str = Form(...),
    title: str = Form(...),
    artist: str = Form(""),
    album: str = Form(""),
    cover_url: str = Form(""),
    service: str = Form(""),
    track_id: str = Form(""),
    duration: int | None = Form(None),
    bitrate: int = Form(320),
    cover_file: UploadFile | None = File(None),
) -> FileResponse:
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

    title = title[:200]
    artist = artist[:200]
    album = album[:200]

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
async def api_download_mp4(payload: VideoDownloadRequest) -> FileResponse:
    try:
        tmp_dir, mp4_path, filename = await download_youtube_mp4(payload.url, payload.quality)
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


if STATIC_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
