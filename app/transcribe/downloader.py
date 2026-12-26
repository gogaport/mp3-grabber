from __future__ import annotations

import ipaddress
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.services import BROWSER_UA, resolve_yt_cookies_file
from app.transcribe.config import ALLOWED_EXTENSIONS, TranscribeSettings


class DownloadError(Exception):
    """Domain error raised during validation, downloading, or audio normalization."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass
class PreparedMedia:
    wav_path: Path
    playback_path: Path
    playback_mime: str
    duration: float
    title: str


def validate_transcribe_url(raw_url: str) -> str:
    """Validate and sanitize a user-supplied URL, blocking local/private SSRF targets."""
    url = (raw_url or "").strip()
    if not url or url.startswith("-") or len(url) > 2048:
        raise DownloadError("Введите корректную ссылку (http:// или https://).", status_code=400)

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise DownloadError("Ссылка должна начинаться с http:// или https://.", status_code=400)

    host = parsed.hostname.lower().rstrip(".")
    if (
        host in ("localhost", "localhost.localdomain", "0.0.0.0", "broadcasthost")
        or host.endswith(".local")
        or host.endswith(".internal")
        or host.endswith(".localhost")
    ):
        raise DownloadError("Локальные и внутренние адреса не поддерживаются.", status_code=400)

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None

    if ip is not None and (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        raise DownloadError("Локальные и внутренние адреса не поддерживаются.", status_code=400)

    return url


def validate_upload_filename(filename: str | None) -> tuple[str, str]:
    """Validate uploaded filename extension and return (clean_title, lowercase_ext)."""
    raw_name = Path(filename or "").name.strip()
    if not raw_name or "." not in raw_name:
        raise DownloadError(
            "Не удалось определить формат файла. Поддерживаются аудио и видео форматы.",
            status_code=400,
        )

    stem, ext = raw_name.rsplit(".", 1)
    ext_lower = ext.strip().lower()
    if ext_lower not in ALLOWED_EXTENSIONS:
        supported = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise DownloadError(
            f"Формат «.{ext_lower}» не поддерживается. Доступные форматы: {supported}.",
            status_code=400,
        )

    title = stem.strip() or "audio"
    return title, ext_lower


def probe_duration(path: Path, timeout_sec: int = 30) -> float | None:
    """Probe media duration in seconds using ffprobe, returning None if unavailable."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(path),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None

    if proc.returncode != 0:
        return None

    raw = (proc.stdout or "").strip().splitlines()
    if not raw:
        return None
    try:
        val = float(raw[0].strip())
    except ValueError:
        return None
    if val != val or val <= 0:
        return None
    return val


def _run_ffmpeg(args: list[str], timeout_sec: int) -> None:
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *args]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise DownloadError("Превышено время обработки аудио (ffmpeg).", status_code=504) from exc
    except FileNotFoundError as exc:
        raise DownloadError("ffmpeg не установлен на сервере.", status_code=500) from exc

    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        tail = stderr.splitlines()[-1] if stderr else "неизвестная ошибка"
        raise DownloadError(f"Не удалось обработать медиафайл: {tail}", status_code=400)


def normalize_audio(
    source_path: Path,
    work_dir: Path,
    *,
    title: str = "audio",
    max_duration_sec: int = 7200,
    ffmpeg_timeout_sec: int = 300,
    make_playback: bool = True,
) -> PreparedMedia:
    """Convert any audio/video file into 16kHz mono PCM16 WAV + optional MP3 playback copy."""
    if not source_path.is_file() or source_path.stat().st_size == 0:
        raise DownloadError("Файл пуст или повреждён.", status_code=400)

    work_dir.mkdir(parents=True, exist_ok=True)

    pre_duration = probe_duration(source_path)
    if pre_duration is not None and pre_duration > max_duration_sec:
        max_min = max_duration_sec // 60
        raise DownloadError(
            f"Длительность файла превышает лимит ({max_min} мин).",
            status_code=400,
        )

    wav_path = work_dir / "audio_16k.wav"
    playback_path = work_dir / "playback.mp3"
    playback_mime = "audio/mpeg"

    _run_ffmpeg(
        [
            "-i",
            str(source_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(wav_path),
        ],
        timeout_sec=ffmpeg_timeout_sec,
    )

    if not wav_path.is_file() or wav_path.stat().st_size <= 44:
        raise DownloadError("В файле не найдена аудиодорожка.", status_code=400)

    duration = probe_duration(wav_path) or pre_duration
    if duration is None or duration <= 0:
        raise DownloadError("Не удалось определить длительность аудио.", status_code=400)
    if duration > max_duration_sec:
        max_min = max_duration_sec // 60
        wav_path.unlink(missing_ok=True)
        raise DownloadError(
            f"Длительность файла превышает лимит ({max_min} мин).",
            status_code=400,
        )

    if make_playback:
        try:
            _run_ffmpeg(
                [
                    "-i",
                    str(wav_path),
                    "-c:a",
                    "libmp3lame",
                    "-b:a",
                    "64k",
                    "-ac",
                    "1",
                    str(playback_path),
                ],
                timeout_sec=ffmpeg_timeout_sec,
            )
        except DownloadError:
            playback_path = work_dir / "playback.ogg"
            playback_mime = "audio/ogg"
            _run_ffmpeg(
                [
                    "-i",
                    str(wav_path),
                    "-c:a",
                    "libopus",
                    "-b:a",
                    "48k",
                    "-ac",
                    "1",
                    str(playback_path),
                ],
                timeout_sec=ffmpeg_timeout_sec,
            )
    else:
        playback_path = wav_path
        playback_mime = "audio/wav"

    return PreparedMedia(
        wav_path=wav_path,
        playback_path=playback_path,
        playback_mime=playback_mime,
        duration=round(duration, 3),
        title=title or "audio",
    )


def prepare_uploaded_file(
    upload_path: Path,
    original_filename: str,
    work_dir: Path,
    *,
    max_duration_sec: int,
    ffmpeg_timeout_sec: int = 300,
) -> PreparedMedia:
    """Validate and normalize an uploaded audio/video file, then remove raw upload."""
    title, _ = validate_upload_filename(original_filename)
    try:
        return normalize_audio(
            upload_path,
            work_dir,
            title=title,
            max_duration_sec=max_duration_sec,
            ffmpeg_timeout_sec=ffmpeg_timeout_sec,
        )
    finally:
        upload_path.unlink(missing_ok=True)


def download_from_url(
    raw_url: str,
    work_dir: Path,
    settings: TranscribeSettings,
    *,
    progress_cb: Callable[[float, str], None] | None = None,
    stage_cb: Callable[[str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> PreparedMedia:
    """Download audio from a supported URL via yt-dlp (reusing shared cookies & YT client fallback) and normalize."""
    url = validate_transcribe_url(raw_url)
    work_dir.mkdir(parents=True, exist_ok=True)

    import yt_dlp

    started_at = time.monotonic()
    max_bytes = settings.max_file_size_bytes
    max_duration = settings.max_duration_sec
    download_timeout = settings.download_timeout_sec

    class _AbortDownload(Exception):
        pass

    def _match_filter(info_dict: dict[str, Any], *, incomplete: bool = False) -> str | None:
        if info_dict.get("is_live"):
            return "Прямые трансляции не поддерживаются."
        dur = info_dict.get("duration")
        if dur is not None and float(dur) > max_duration:
            return f"Длительность превышает лимит ({max_duration // 60} мин)."
        fsize = info_dict.get("filesize") or info_dict.get("filesize_approx")
        if fsize is not None and int(fsize) > max_bytes:
            return f"Размер файла превышает лимит ({settings.max_file_size_mb} МБ)."
        return None

    def _progress_hook(d: dict[str, Any]) -> None:
        if cancel_check and cancel_check():
            raise _AbortDownload("Задача отменена.")
        if (time.monotonic() - started_at) > download_timeout:
            raise _AbortDownload("Превышено время скачивания по ссылке.")
        downloaded = d.get("downloaded_bytes") or 0
        if downloaded > max_bytes:
            raise _AbortDownload(f"Размер файла превышает лимит ({settings.max_file_size_mb} МБ).")
        total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
        if progress_cb and total > 0:
            pct = min(100.0, max(0.0, (downloaded / total) * 100.0))
            progress_cb(pct, "downloading")

    outtmpl = str(work_dir / "source.%(ext)s")
    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "format": "bestaudio/best",
        "outtmpl": outtmpl,
        "max_filesize": max_bytes,
        "socket_timeout": 30,
        "retries": 2,
        "fragment_retries": 2,
        "http_headers": {"User-Agent": BROWSER_UA},
        "match_filter": _match_filter,
        "progress_hooks": [_progress_hook],
        "restrictfilenames": True,
    }

    cookies = resolve_yt_cookies_file()
    if cookies:
        ydl_opts["cookiefile"] = cookies

    host = (urlparse(url).hostname or "").lower()
    is_youtube = any(
        host == dom or host.endswith(f".{dom}")
        for dom in ("youtube.com", "youtu.be", "youtube-nocookie.com")
    )

    title = "audio"
    downloaded_file: Path | None = None

    def _run_extract(clients: list[str] | None) -> tuple[str, Path | None]:
        opts = dict(ydl_opts)
        if is_youtube and cookies and clients:
            opts["extractor_args"] = {"youtube": {"player_client": clients}}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if not info:
                raise DownloadError("Не удалось получить данные по этой ссылке.", status_code=400)
            if "entries" in info and info["entries"]:
                info = info["entries"][0]
            extracted_title = str(info.get("title") or info.get("id") or "audio").strip()
            candidate = ydl.prepare_filename(info)
            found = Path(candidate) if candidate and Path(candidate).is_file() else None
            return extracted_title, found

    def _is_yt_bot_error(msg: str) -> bool:
        low = msg.lower()
        return "sign in to confirm" in low or "not a bot" in low or "use --cookies" in low

    try:
        try:
            title, downloaded_file = _run_extract(["tv_samsung"] if (is_youtube and cookies) else None)
        except (_AbortDownload, DownloadError):
            raise
        except Exception:
            if not (is_youtube and cookies):
                raise
            for leftover in work_dir.glob("source.*"):
                leftover.unlink(missing_ok=True)
            title, downloaded_file = _run_extract(["tv_downgraded", "web"])
    except _AbortDownload as exc:
        raise DownloadError(str(exc), status_code=400) from exc
    except DownloadError:
        raise
    except yt_dlp.utils.DownloadError as exc:
        msg = str(exc).replace("ERROR:", "").strip()
        if "File is larger than max-filesize" in msg:
            raise DownloadError(
                f"Размер файла превышает лимит ({settings.max_file_size_mb} МБ).",
                status_code=413,
            ) from exc
        if _is_yt_bot_error(msg):
            hint = (
                "YouTube запросил авторизацию с IP сервера. Проверьте файл cookies.txt."
                if cookies
                else "YouTube запросил авторизацию с IP сервера. Добавьте YT_COOKIES_FILE в .env."
            )
            raise DownloadError(hint, status_code=400) from exc
        raise DownloadError(f"Не удалось скачать аудио по ссылке: {msg[:240]}", status_code=400) from exc
    except Exception as exc:
        raise DownloadError(f"Ошибка скачивания по ссылке: {str(exc)[:240]}", status_code=400) from exc

    if downloaded_file is None or not downloaded_file.is_file():
        matches = sorted(p for p in work_dir.glob("source.*") if not p.name.endswith(".part"))
        if matches:
            downloaded_file = matches[0]

    if downloaded_file is None or not downloaded_file.is_file():
        raise DownloadError(
            "Видео пропущено из-за ограничений (прямой эфир, размер или длительность).",
            status_code=400,
        )

    if downloaded_file.stat().st_size > max_bytes:
        downloaded_file.unlink(missing_ok=True)
        raise DownloadError(
            f"Размер файла превышает лимит ({settings.max_file_size_mb} МБ).",
            status_code=413,
        )

    if stage_cb:
        stage_cb("preparing")

    try:
        return normalize_audio(
            downloaded_file,
            work_dir,
            title=title,
            max_duration_sec=max_duration,
            ffmpeg_timeout_sec=settings.ffmpeg_timeout_sec,
        )
    finally:
        for leftover in work_dir.glob("source.*"):
            leftover.unlink(missing_ok=True)
