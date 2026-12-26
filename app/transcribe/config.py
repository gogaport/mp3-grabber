from __future__ import annotations

import importlib.util
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ALLOWED_EXTENSIONS: frozenset[str] = frozenset(
    {
        "mp3",
        "wav",
        "m4a",
        "ogg",
        "opus",
        "flac",
        "aac",
        "webm",
        "mp4",
        "mkv",
        "mov",
        "amr",
        "3gp",
    }
)

SUPPORTED_LANGUAGES: tuple[dict[str, str], ...] = (
    {"code": "auto", "label_ru": "Автоопределение", "label_en": "Auto-detect"},
    {"code": "ru", "label_ru": "Русский", "label_en": "Russian"},
    {"code": "en", "label_ru": "Английский", "label_en": "English"},
    {"code": "uk", "label_ru": "Украинский", "label_en": "Ukrainian"},
    {"code": "es", "label_ru": "Испанский", "label_en": "Spanish"},
    {"code": "de", "label_ru": "Немецкий", "label_en": "German"},
    {"code": "fr", "label_ru": "Французский", "label_en": "French"},
    {"code": "it", "label_ru": "Итальянский", "label_en": "Italian"},
    {"code": "pt", "label_ru": "Португальский", "label_en": "Portuguese"},
    {"code": "pl", "label_ru": "Польский", "label_en": "Polish"},
    {"code": "tr", "label_ru": "Турецкий", "label_en": "Turkish"},
    {"code": "zh", "label_ru": "Китайский", "label_en": "Chinese"},
    {"code": "ja", "label_ru": "Японский", "label_en": "Japanese"},
    {"code": "ko", "label_ru": "Корейский", "label_en": "Korean"},
)

SUPPORTED_LANGUAGE_CODES: frozenset[str] = frozenset(item["code"] for item in SUPPORTED_LANGUAGES)

QUALITY_BEAM_SIZES: dict[str, int] = {
    "fast": 1,
    "accurate": 5,
}

EXPORT_FORMATS: tuple[str, ...] = ("txt", "txt_ts", "srt", "vtt", "md", "json")


def is_whisper_available() -> bool:
    """Return True if faster_whisper can be imported in the current environment."""
    return importlib.util.find_spec("faster_whisper") is not None


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
    except ValueError:
        return default
    return max(minimum, val)


@dataclass(frozen=True)
class TranscribeSettings:
    whisper_model: str = "base"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    whisper_cpu_threads: int = 1
    whisper_model_dir: str = "/tmp/gogamedia_models"
    whisper_idle_unload_sec: int = 300
    max_file_size_mb: int = 200
    max_duration_sec: int = 7200
    max_concurrent_jobs: int = 1
    job_ttl_sec: int = 1800
    rate_limit_per_min: int = 20
    download_timeout_sec: int = 300
    ffmpeg_timeout_sec: int = 300
    temp_dir: str = ""

    @property
    def max_file_size_bytes(self) -> int:
        return self.max_file_size_mb * 1024 * 1024

    @property
    def jobs_temp_root(self) -> Path:
        if self.temp_dir.strip():
            return Path(self.temp_dir.strip())
        return Path(tempfile.gettempdir()) / "gogamedia_transcribe_jobs"

    def public_config(self) -> dict:
        return {
            "service": "gogaMedia",
            "whisper_available": is_whisper_available(),
            "whisper_model": self.whisper_model,
            "max_file_size_mb": self.max_file_size_mb,
            "max_duration_sec": self.max_duration_sec,
            "max_concurrent_jobs": self.max_concurrent_jobs,
            "job_ttl_sec": self.job_ttl_sec,
            "allowed_extensions": sorted(ALLOWED_EXTENSIONS),
            "languages": list(SUPPORTED_LANGUAGES),
            "quality_modes": list(QUALITY_BEAM_SIZES.keys()),
            "export_formats": list(EXPORT_FORMATS),
        }

    @classmethod
    def from_env(cls) -> "TranscribeSettings":
        return cls(
            whisper_model=os.getenv("WHISPER_MODEL", "base").strip() or "base",
            whisper_device=os.getenv("WHISPER_DEVICE", "cpu").strip() or "cpu",
            whisper_compute_type=os.getenv("WHISPER_COMPUTE_TYPE", "int8").strip() or "int8",
            whisper_cpu_threads=_env_int("WHISPER_CPU_THREADS", 1, minimum=0),
            whisper_model_dir=os.getenv("WHISPER_MODEL_DIR", "/tmp/gogamedia_models").strip()
            or "/tmp/gogamedia_models",
            whisper_idle_unload_sec=_env_int("WHISPER_IDLE_UNLOAD_SEC", 300, minimum=0),
            max_file_size_mb=_env_int("TRANSCRIBE_MAX_FILE_SIZE_MB", 200, minimum=1),
            max_duration_sec=_env_int("TRANSCRIBE_MAX_DURATION_SEC", 7200, minimum=10),
            max_concurrent_jobs=_env_int("TRANSCRIBE_MAX_CONCURRENT_JOBS", 1, minimum=1),
            job_ttl_sec=_env_int("TRANSCRIBE_JOB_TTL_SEC", 1800, minimum=60),
            rate_limit_per_min=_env_int("TRANSCRIBE_RATE_LIMIT_PER_MIN", 20, minimum=0),
            download_timeout_sec=_env_int("TRANSCRIBE_DOWNLOAD_TIMEOUT_SEC", 300, minimum=15),
            ffmpeg_timeout_sec=_env_int("TRANSCRIBE_FFMPEG_TIMEOUT_SEC", 300, minimum=15),
            temp_dir=os.getenv("TRANSCRIBE_TEMP_DIR", "").strip(),
        )
