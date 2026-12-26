from __future__ import annotations

import asyncio
import json
import secrets
import shutil
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from app.transcribe.config import QUALITY_BEAM_SIZES, SUPPORTED_LANGUAGE_CODES, TranscribeSettings
from app.transcribe.downloader import (
    DownloadError,
    PreparedMedia,
    download_from_url,
    prepare_uploaded_file,
    validate_transcribe_url,
    validate_upload_filename,
)
from app.transcribe.engine import (
    TranscriptionCancelled,
    TranscriptSegment,
    WhisperTranscriber,
    WhisperUnavailableError,
)

TERMINAL_STATUSES = frozenset({"done", "error"})


@dataclass
class JobRecord:
    id: str
    source_type: str  # "upload" | "url"
    title: str
    work_dir: Path
    language_requested: str = "auto"
    quality: str = "fast"
    vad_filter: bool = True
    source_url: str | None = None
    status: str = "queued"
    stage_detail: str = ""
    progress: float = 0.0
    duration: float | None = None
    language_detected: str | None = None
    language_probability: float | None = None
    segments: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    wav_path: Path | None = None
    playback_path: Path | None = None
    playback_mime: str = "audio/mpeg"
    cancelled: bool = False
    subscribers: set[asyncio.Queue[tuple[str, dict[str, Any]] | None]] = field(default_factory=set)
    task: asyncio.Task[Any] | None = None

    def has_audio(self) -> bool:
        return bool(self.playback_path and self.playback_path.is_file())

    def to_status_payload(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status,
            "stage_detail": self.stage_detail,
            "progress": round(self.progress, 1),
            "title": self.title,
            "duration": self.duration,
            "language_detected": self.language_detected,
            "language_probability": (
                round(self.language_probability, 4) if self.language_probability is not None else None
            ),
            "has_audio": self.has_audio(),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source_type": self.source_type,
            "title": self.title,
            "source_url": self.source_url,
            "status": self.status,
            "stage_detail": self.stage_detail,
            "progress": round(self.progress, 1),
            "language_requested": self.language_requested,
            "language_detected": self.language_detected,
            "language_probability": (
                round(self.language_probability, 4) if self.language_probability is not None else None
            ),
            "quality": self.quality,
            "vad_filter": self.vad_filter,
            "duration": self.duration,
            "segments": self.segments,
            "has_audio": self.has_audio(),
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


def _format_sse(event: str, data: dict[str, Any]) -> str:
    payload = json.dumps(data, ensure_ascii=False)
    return f"event: {event}\ndata: {payload}\n\n"


def validate_job_options(language: str, quality: str) -> tuple[str, str]:
    lang = (language or "auto").strip().lower()
    if lang not in SUPPORTED_LANGUAGE_CODES:
        raise HTTPException(status_code=400, detail=f"Неподдерживаемый язык: {language}")
    qual = (quality or "fast").strip().lower()
    if qual not in QUALITY_BEAM_SIZES:
        raise HTTPException(status_code=400, detail=f"Неподдерживаемый режим качества: {quality}")
    return lang, qual


class TranscribeJobManager:
    """Async transcription job orchestrator with concurrency limits, SSE streaming, TTL cleanup, and idle unload."""

    def __init__(
        self,
        settings: TranscribeSettings,
        transcriber: WhisperTranscriber,
        url_downloader: Callable[..., PreparedMedia] = download_from_url,
    ) -> None:
        self.settings = settings
        self.transcriber = transcriber
        self._url_downloader = url_downloader
        self._jobs: dict[str, JobRecord] = {}
        self._semaphore: asyncio.Semaphore | None = None
        self._semaphore_loop: asyncio.AbstractEventLoop | None = None

    def _get_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        if self._semaphore is None or self._semaphore_loop is not loop:
            self._semaphore = asyncio.Semaphore(self.settings.max_concurrent_jobs)
            self._semaphore_loop = loop
        return self._semaphore

    @property
    def active_job_count(self) -> int:
        return sum(1 for j in self._jobs.values() if j.status not in TERMINAL_STATUSES)

    def ensure_available(self) -> None:
        if not self.transcriber.is_available():
            raise HTTPException(
                status_code=503,
                detail="Модуль распознавания речи (faster-whisper) не установлен на сервере.",
            )

    def make_work_dir(self, job_id: str) -> Path:
        root = self.settings.jobs_temp_root
        root.mkdir(parents=True, exist_ok=True)
        work_dir = root / f"job_{job_id}"
        work_dir.mkdir(parents=True, exist_ok=True)
        return work_dir

    def new_job_id(self) -> str:
        return secrets.token_hex(6)

    def get_job(self, job_id: str) -> JobRecord:
        job = self._jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Задача не найдена или уже удалена.")
        return job

    def _emit(self, job: JobRecord, event: str, data: dict[str, Any]) -> None:
        job.updated_at = time.time()
        for q in list(job.subscribers):
            try:
                q.put_nowait((event, data))
            except asyncio.QueueFull:
                pass

    def _close_subscribers(self, job: JobRecord) -> None:
        for q in list(job.subscribers):
            try:
                q.put_nowait(None)
            except asyncio.QueueFull:
                pass

    def _set_status(self, job: JobRecord, status: str, detail: str = "", progress: float | None = None) -> None:
        job.status = status
        job.stage_detail = detail
        if progress is not None:
            job.progress = progress
        self._emit(job, "status", job.to_status_payload())

    def create_upload_job(
        self,
        *,
        job_id: str,
        work_dir: Path,
        upload_path: Path,
        original_filename: str,
        language: str = "auto",
        quality: str = "fast",
        vad_filter: bool = True,
    ) -> JobRecord:
        self.ensure_available()
        lang, qual = validate_job_options(language, quality)
        try:
            title, _ = validate_upload_filename(original_filename)
        except DownloadError as exc:
            shutil.rmtree(work_dir, ignore_errors=True)
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

        job = JobRecord(
            id=job_id,
            source_type="upload",
            title=title,
            work_dir=work_dir,
            language_requested=lang,
            quality=qual,
            vad_filter=bool(vad_filter),
            status="queued",
            stage_detail="queued",
        )
        self._jobs[job.id] = job
        job.task = asyncio.create_task(self._run_upload_pipeline(job, upload_path, original_filename))
        return job

    def create_url_job(
        self,
        *,
        raw_url: str,
        language: str = "auto",
        quality: str = "fast",
        vad_filter: bool = True,
    ) -> JobRecord:
        self.ensure_available()
        lang, qual = validate_job_options(language, quality)
        try:
            url = validate_transcribe_url(raw_url)
        except DownloadError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

        job_id = self.new_job_id()
        work_dir = self.make_work_dir(job_id)
        job = JobRecord(
            id=job_id,
            source_type="url",
            title=url,
            source_url=url,
            work_dir=work_dir,
            language_requested=lang,
            quality=qual,
            vad_filter=bool(vad_filter),
            status="queued",
            stage_detail="queued",
        )
        self._jobs[job.id] = job
        job.task = asyncio.create_task(self._run_url_pipeline(job, url))
        return job

    async def _run_upload_pipeline(self, job: JobRecord, upload_path: Path, original_filename: str) -> None:
        try:
            async with self._get_semaphore():
                if job.cancelled:
                    return
                self._set_status(job, "preparing", "normalizing_audio", progress=5.0)
                media = await asyncio.to_thread(
                    prepare_uploaded_file,
                    upload_path,
                    original_filename,
                    job.work_dir,
                    max_duration_sec=self.settings.max_duration_sec,
                    ffmpeg_timeout_sec=self.settings.ffmpeg_timeout_sec,
                )
                await self._transcribe_prepared(job, media)
        except asyncio.CancelledError:
            job.cancelled = True
        except TranscriptionCancelled:
            job.cancelled = True
        except WhisperUnavailableError as exc:
            self._fail_job(job, str(exc))
        except DownloadError as exc:
            self._fail_job(job, exc.message)
        except Exception as exc:
            self._fail_job(job, f"Ошибка обработки: {str(exc)[:240]}")
        finally:
            upload_path.unlink(missing_ok=True)
            if job.wav_path is not None:
                job.wav_path.unlink(missing_ok=True)
                job.wav_path = None
            if job.cancelled:
                shutil.rmtree(job.work_dir, ignore_errors=True)
            self._close_subscribers(job)

    async def _run_url_pipeline(self, job: JobRecord, url: str) -> None:
        loop = asyncio.get_running_loop()

        def on_dl_progress(pct: float, stage: str) -> None:
            if job.cancelled:
                return
            rounded = round(pct, 1)
            loop.call_soon_threadsafe(self._emit_download_progress, job, rounded, stage)

        def on_stage(stage: str) -> None:
            if job.cancelled:
                return
            loop.call_soon_threadsafe(self._set_status, job, stage, "normalizing_audio", 0.0)

        try:
            async with self._get_semaphore():
                if job.cancelled:
                    return
                self._set_status(job, "downloading", "fetching_url", progress=0.0)
                media = await asyncio.to_thread(
                    self._url_downloader,
                    url,
                    job.work_dir,
                    self.settings,
                    progress_cb=on_dl_progress,
                    stage_cb=on_stage,
                    cancel_check=lambda: job.cancelled,
                )
                await self._transcribe_prepared(job, media)
        except asyncio.CancelledError:
            job.cancelled = True
        except TranscriptionCancelled:
            job.cancelled = True
        except WhisperUnavailableError as exc:
            self._fail_job(job, str(exc))
        except DownloadError as exc:
            self._fail_job(job, exc.message)
        except Exception as exc:
            self._fail_job(job, f"Ошибка обработки: {str(exc)[:240]}")
        finally:
            if job.wav_path is not None:
                job.wav_path.unlink(missing_ok=True)
                job.wav_path = None
            if job.cancelled:
                shutil.rmtree(job.work_dir, ignore_errors=True)
            self._close_subscribers(job)

    def _emit_download_progress(self, job: JobRecord, pct: float, stage: str) -> None:
        if job.status != "downloading":
            return
        if abs(pct - job.progress) < 1.0 and pct < 100.0:
            return
        job.progress = pct
        self._emit(
            job,
            "progress",
            {"id": job.id, "status": "downloading", "stage_detail": stage, "progress": pct},
        )

    async def _transcribe_prepared(self, job: JobRecord, media: PreparedMedia) -> None:
        if job.cancelled:
            return
        job.title = media.title
        job.duration = media.duration
        job.wav_path = media.wav_path
        job.playback_path = media.playback_path
        job.playback_mime = media.playback_mime

        self._set_status(job, "transcribing", "whisper", progress=0.0)

        loop = asyncio.get_running_loop()

        def on_info(lang: str, prob: float, duration: float) -> None:
            if job.cancelled:
                return
            loop.call_soon_threadsafe(self._apply_info, job, lang, prob, duration)

        def on_segment(segment: TranscriptSegment, progress: float) -> None:
            if job.cancelled:
                return
            loop.call_soon_threadsafe(self._append_segment, job, segment.to_dict(), progress)

        result = await asyncio.to_thread(
            self.transcriber.transcribe,
            media.wav_path,
            language=job.language_requested,
            quality=job.quality,
            vad_filter=job.vad_filter,
            duration_hint=media.duration,
            on_segment=on_segment,
            on_info=on_info,
            cancel_check=lambda: job.cancelled,
        )

        if job.cancelled:
            return

        job.language_detected = result.language
        job.language_probability = result.language_probability
        if result.duration > 0:
            job.duration = round(result.duration, 3)

        if len(job.segments) != len(result.segments):
            job.segments = [s.to_dict() for s in result.segments]

        job.status = "done"
        job.stage_detail = "completed"
        job.progress = 100.0
        self._emit(
            job,
            "done",
            {
                **job.to_status_payload(),
                "segments_count": len(job.segments),
            },
        )

    def _apply_info(self, job: JobRecord, lang: str, prob: float, duration: float) -> None:
        job.language_detected = lang
        job.language_probability = prob
        if duration > 0 and not job.duration:
            job.duration = round(duration, 3)
        self._emit(job, "status", job.to_status_payload())

    def _append_segment(self, job: JobRecord, seg_dict: dict[str, Any], progress: float) -> None:
        if job.cancelled or job.status in TERMINAL_STATUSES:
            return
        job.segments.append(seg_dict)
        job.progress = round(progress, 1)
        self._emit(
            job,
            "segment",
            {
                "id": job.id,
                "segment": seg_dict,
                "progress": job.progress,
            },
        )
        self._emit(
            job,
            "progress",
            {
                "id": job.id,
                "status": "transcribing",
                "stage_detail": "whisper",
                "progress": job.progress,
            },
        )

    def _fail_job(self, job: JobRecord, message: str) -> None:
        if job.cancelled:
            return
        job.status = "error"
        job.stage_detail = "failed"
        job.error = message
        self._emit(job, "error", {"id": job.id, "status": "error", "error": message})

    async def subscribe(self, job_id: str) -> AsyncIterator[str]:
        """Yield SSE events for a job, replaying current state and segments first."""
        job = self.get_job(job_id)
        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue(maxsize=1024)
        job.subscribers.add(queue)
        sent_segment_ids: set[int] = set()

        try:
            yield _format_sse("status", job.to_status_payload())
            for seg in list(job.segments):
                sent_segment_ids.add(int(seg["id"]))
                yield _format_sse(
                    "segment",
                    {"id": job.id, "segment": seg, "progress": round(job.progress, 1)},
                )

            if job.status == "done":
                yield _format_sse(
                    "done",
                    {**job.to_status_payload(), "segments_count": len(job.segments)},
                )
                return
            if job.status == "error":
                yield _format_sse(
                    "error",
                    {"id": job.id, "status": "error", "error": job.error or "Ошибка обработки."},
                )
                return

            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue

                if item is None:
                    break
                event, data = item
                if event == "segment":
                    seg = data.get("segment")
                    if isinstance(seg, dict) and int(seg.get("id", -1)) in sent_segment_ids:
                        continue
                    if isinstance(seg, dict):
                        sent_segment_ids.add(int(seg.get("id", -1)))
                yield _format_sse(event, data)
                if event in ("done", "error"):
                    break
        finally:
            job.subscribers.discard(queue)

    def update_segments(self, job_id: str, updates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        job = self.get_job(job_id)
        by_id = {int(seg["id"]): seg for seg in job.segments}
        for item in updates:
            seg_id = int(item["id"])
            if seg_id in by_id:
                by_id[seg_id]["text"] = str(item["text"]).strip()
        job.updated_at = time.time()
        return job.segments

    async def delete_job(self, job_id: str) -> None:
        job = self.get_job(job_id)
        job.cancelled = True
        self._jobs.pop(job_id, None)
        self._close_subscribers(job)
        if job.task and not job.task.done():
            job.task.cancel()
            try:
                await job.task
            except (asyncio.CancelledError, Exception):
                pass
        shutil.rmtree(job.work_dir, ignore_errors=True)

    def cleanup_expired_jobs(self) -> int:
        now = time.time()
        ttl = self.settings.job_ttl_sec
        removed = 0
        for job_id, job in list(self._jobs.items()):
            age = now - job.updated_at
            if (job.status in TERMINAL_STATUSES and age >= ttl) or age >= max(ttl * 4, 7200):
                job.cancelled = True
                self._jobs.pop(job_id, None)
                self._close_subscribers(job)
                if job.task and not job.task.done():
                    job.task.cancel()
                shutil.rmtree(job.work_dir, ignore_errors=True)
                removed += 1
        return removed

    def cleanup_stale_temp_dirs(self, max_age_sec: float = 0.0) -> int:
        root = self.settings.jobs_temp_root
        if not root.exists():
            return 0
        now = time.time()
        active_dirs = {j.work_dir.resolve() for j in self._jobs.values()}
        removed = 0
        for entry in root.iterdir():
            if not entry.is_dir() or not entry.name.startswith("job_"):
                continue
            if entry.resolve() in active_dirs:
                continue
            try:
                mtime = entry.stat().st_mtime
                if max_age_sec <= 0 or (now - mtime) >= max_age_sec:
                    shutil.rmtree(entry, ignore_errors=True)
                    removed += 1
            except OSError:
                continue
        return removed

    def maybe_unload_idle_model(self, now: float | None = None) -> bool:
        return self.transcriber.unload_if_idle(active_jobs=self.active_job_count, now=now)

    async def shutdown(self) -> None:
        for job in list(self._jobs.values()):
            job.cancelled = True
            self._close_subscribers(job)
            if job.task and not job.task.done():
                job.task.cancel()
        tasks = [j.task for j in self._jobs.values() if j.task is not None]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for job in list(self._jobs.values()):
            shutil.rmtree(job.work_dir, ignore_errors=True)
        self._jobs.clear()
