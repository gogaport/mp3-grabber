from __future__ import annotations

import gc
import logging
import os
import threading
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.transcribe.config import (
    QUALITY_BEAM_SIZES,
    SUPPORTED_LANGUAGE_CODES,
    TranscribeSettings,
    is_whisper_available,
)

logger = logging.getLogger("gogamedia.transcribe")


class TranscriptionCancelled(Exception):
    """Raised when an in-flight transcription is cancelled by the user."""


class WhisperUnavailableError(RuntimeError):
    """Raised when faster-whisper is not installed in the current environment."""


@dataclass
class TranscriptSegment:
    id: int
    start: float
    end: float
    text: str
    words: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "text": self.text,
        }
        if self.words:
            payload["words"] = self.words
        return payload


@dataclass
class TranscriptionResult:
    language: str
    language_probability: float
    duration: float
    segments: list[TranscriptSegment]


def _default_model_factory(
    model_name: str,
    device: str,
    compute_type: str,
    cpu_threads: int,
    download_root: str,
) -> Any:
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise WhisperUnavailableError(
            "Модуль распознавания речи (faster-whisper) не установлен на сервере."
        ) from exc

    os.makedirs(download_root, exist_ok=True)
    return WhisperModel(
        model_name,
        device=device,
        compute_type=compute_type,
        cpu_threads=cpu_threads,
        download_root=download_root,
    )


def _load_audio_input(audio_path: Path) -> Any:
    """Load 16kHz mono PCM16 WAV directly to float32 ndarray to avoid PyAV av.open() decode issues."""
    try:
        if audio_path.is_file() and audio_path.suffix.lower() == ".wav":
            import numpy as np

            with wave.open(str(audio_path), "rb") as wf:
                if (
                    wf.getnchannels() == 1
                    and wf.getsampwidth() == 2
                    and wf.getframerate() == 16000
                ):
                    raw = wf.readframes(wf.getnframes())
                    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    except Exception:
        pass
    return str(audio_path)


class WhisperTranscriber:
    """Thread-safe lazy-loading wrapper around faster-whisper with automatic idle model unload."""

    def __init__(
        self,
        settings: TranscribeSettings,
        model_factory: Callable[[str, str, str, int, str], Any] | None = None,
    ) -> None:
        self.settings = settings
        self._custom_factory = model_factory is not None
        self._model_factory = model_factory or _default_model_factory
        self._models: dict[tuple[str, str, str, int, str], Any] = {}
        self._lock = threading.Lock()
        self.last_used_monotonic: float | None = None

    def is_available(self) -> bool:
        """Return True if a custom model factory is supplied or faster_whisper is installed."""
        return self._custom_factory or is_whisper_available()

    @property
    def is_model_loaded(self) -> bool:
        return bool(self._models)

    def get_model(self, model_name: str | None = None) -> Any:
        name = (model_name or self.settings.whisper_model).strip() or "base"
        key = (
            name,
            self.settings.whisper_device,
            self.settings.whisper_compute_type,
            self.settings.whisper_cpu_threads,
            self.settings.whisper_model_dir,
        )
        with self._lock:
            model = self._models.get(key)
            if model is None:
                model = self._model_factory(*key)
                self._models[key] = model
            self.last_used_monotonic = time.monotonic()
            return model

    def clear_cache(self) -> None:
        with self._lock:
            self._models.clear()
            self.last_used_monotonic = None
        gc.collect()

    def unload_if_idle(self, *, active_jobs: int = 0, now: float | None = None) -> bool:
        """Unload cached Whisper model(s) if idle past WHISPER_IDLE_UNLOAD_SEC and no jobs are running."""
        idle_sec = self.settings.whisper_idle_unload_sec
        if idle_sec <= 0 or active_jobs > 0:
            return False

        cur_time = time.monotonic() if now is None else now
        unloaded = False
        with self._lock:
            if self._models and self.last_used_monotonic is not None:
                if (cur_time - self.last_used_monotonic) >= idle_sec:
                    self._models.clear()
                    self.last_used_monotonic = None
                    unloaded = True

        if unloaded:
            gc.collect()
            logger.info("Unloaded idle Whisper model after %ds to free RAM.", idle_sec)
        return unloaded

    def transcribe(
        self,
        audio_path: Path,
        *,
        language: str = "auto",
        quality: str = "fast",
        vad_filter: bool = True,
        duration_hint: float | None = None,
        on_segment: Callable[[TranscriptSegment, float], None] | None = None,
        on_info: Callable[[str, float, float], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> TranscriptionResult:
        lang = (language or "auto").strip().lower()
        if lang not in SUPPORTED_LANGUAGE_CODES:
            raise ValueError(f"Unsupported language: {language}")
        lang_arg = None if lang == "auto" else lang

        qual = (quality or "fast").strip().lower()
        if qual not in QUALITY_BEAM_SIZES:
            raise ValueError(f"Unsupported quality mode: {quality}")
        beam_size = QUALITY_BEAM_SIZES[qual]

        if cancel_check and cancel_check():
            raise TranscriptionCancelled()

        model = self.get_model()

        if cancel_check and cancel_check():
            raise TranscriptionCancelled()

        transcribe_kwargs: dict[str, Any] = {
            "language": lang_arg,
            "beam_size": beam_size,
            "vad_filter": bool(vad_filter),
            "word_timestamps": True,
            "condition_on_previous_text": True,
        }
        if vad_filter:
            transcribe_kwargs["vad_parameters"] = {"min_silence_duration_ms": 500}

        try:
            audio_input = _load_audio_input(audio_path)
            segments_iter, info = model.transcribe(audio_input, **transcribe_kwargs)

            detected_lang = str(getattr(info, "language", "") or (lang_arg or "unknown"))
            lang_prob = float(getattr(info, "language_probability", 0.0) or 0.0)
            info_duration = float(getattr(info, "duration", 0.0) or 0.0)
            total_duration = info_duration if info_duration > 0 else float(duration_hint or 0.0)

            if on_info is not None:
                on_info(detected_lang, lang_prob, total_duration)

            collected: list[TranscriptSegment] = []
            seg_index = 0

            for raw_seg in segments_iter:
                if cancel_check and cancel_check():
                    raise TranscriptionCancelled()

                text = str(getattr(raw_seg, "text", "") or "").strip()
                if not text:
                    continue

                start = max(0.0, float(getattr(raw_seg, "start", 0.0) or 0.0))
                end = max(start, float(getattr(raw_seg, "end", start) or start))

                words_payload: list[dict[str, Any]] = []
                raw_words = getattr(raw_seg, "words", None)
                if raw_words:
                    for w in raw_words:
                        w_text = str(getattr(w, "word", "") or "")
                        if not w_text.strip():
                            continue
                        w_start = max(0.0, float(getattr(w, "start", start) or start))
                        w_end = max(w_start, float(getattr(w, "end", w_start) or w_start))
                        w_prob = getattr(w, "probability", None)
                        entry: dict[str, Any] = {
                            "start": round(w_start, 3),
                            "end": round(w_end, 3),
                            "word": w_text,
                        }
                        if w_prob is not None:
                            entry["probability"] = round(float(w_prob), 4)
                        words_payload.append(entry)

                segment = TranscriptSegment(
                    id=seg_index,
                    start=start,
                    end=end,
                    text=text,
                    words=words_payload,
                )
                seg_index += 1
                collected.append(segment)

                progress = 0.0
                if total_duration > 0:
                    progress = min(99.0, max(0.0, (end / total_duration) * 100.0))

                if on_segment is not None:
                    on_segment(segment, progress)

            return TranscriptionResult(
                language=detected_lang,
                language_probability=lang_prob,
                duration=total_duration,
                segments=collected,
            )
        finally:
            with self._lock:
                if self._models:
                    self.last_used_monotonic = time.monotonic()
