from __future__ import annotations

import asyncio
import json
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.bot import TelegramBot, split_telegram_chunks
from app.main import app, rate_limiter
from app.transcribe import (
    DownloadError,
    PreparedMedia,
    TranscribeJobManager,
    TranscribeSettings,
    WhisperTranscriber,
    _load_audio_input,
    download_from_url,
    export_json,
    export_md,
    export_srt,
    export_transcript,
    export_txt,
    export_txt_ts,
    export_vtt,
    format_short_ts,
    format_srt_ts,
    format_vtt_ts,
    normalize_audio,
    transcribe_content_disposition_header,
    validate_transcribe_url,
    validate_upload_filename,
)


@dataclass
class _FakeWord:
    start: float
    end: float
    word: str
    probability: float = 0.95


@dataclass
class _FakeRawSegment:
    start: float
    end: float
    text: str
    words: list[_FakeWord] | None = None


@dataclass
class _FakeInfo:
    language: str = "ru"
    language_probability: float = 0.97
    duration: float = 4.2


class _FakeWhisperModel:
    def __init__(self, segments: list[_FakeRawSegment] | None = None, info: _FakeInfo | None = None) -> None:
        self.segments = segments if segments is not None else [
            _FakeRawSegment(
                0.0,
                1.8,
                "Привет, это gogaMedia.",
                words=[_FakeWord(0.0, 0.7, "Привет,"), _FakeWord(0.8, 1.8, "gogaMedia.")],
            ),
            _FakeRawSegment(
                2.0,
                4.2,
                "Расшифровка работает быстро и точно.",
                words=[_FakeWord(2.0, 3.0, "Расшифровка"), _FakeWord(3.1, 4.2, "точно.")],
            ),
        ]
        self.info = info or _FakeInfo()
        self.seen_inputs: list[Any] = []
        self.seen_kwargs: list[dict[str, Any]] = []

    def transcribe(self, audio_input: Any, **kwargs: Any):
        self.seen_inputs.append(audio_input)
        self.seen_kwargs.append(kwargs)
        return iter(self.segments), self.info


def _make_wav_file(path: Path, duration_sec: float = 1.5, sample_rate: int = 44100, channels: int = 2) -> Path:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration_sec}",
            "-ar",
            str(sample_rate),
            "-ac",
            str(channels),
            "-c:a",
            "pcm_s16le",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path


def _make_ogg_file(path: Path, duration_sec: float = 1.2) -> Path:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=520:duration={duration_sec}",
            "-ar",
            "48000",
            "-ac",
            "1",
            "-c:a",
            "libopus",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path


@pytest.fixture(autouse=True)
def _reset_limiter():
    rate_limiter.reset()
    yield
    rate_limiter.reset()


# ---------------------------------------------------------------------------
# 1. Exporter tests (all 6 formats + timestamps > 1h)
# ---------------------------------------------------------------------------


def test_exporter_all_six_formats_and_over_one_hour_timestamps():
    assert format_short_ts(0.0) == "00:00"
    assert format_short_ts(65.4) == "01:05"
    assert format_short_ts(3661.0) == "01:01:01"
    assert format_srt_ts(3661.9996) == "01:01:02,000"
    assert format_vtt_ts(3723.456) == "01:02:03.456"

    segments = [
        {"id": 0, "start": 0.0, "end": 2.4, "text": "Начало записи."},
        {"id": 1, "start": 6.0, "end": 9.5, "text": "Новый абзац после паузы."},
        {"id": 2, "start": 3665.25, "end": 3669.75, "text": "Спустя больше часа."},
    ]

    txt = export_txt(segments)
    assert "Начало записи.\n\nНовый абзац после паузы.\n\nСпустя больше часа." in txt

    txt_ts = export_txt_ts(segments)
    assert "[00:00] Начало записи." in txt_ts
    assert "[01:01:05] Спустя больше часа." in txt_ts

    srt = export_srt(segments)
    assert "1\n00:00:00,000 --> 00:00:02,400\nНачало записи." in srt
    assert "3\n01:01:05,250 --> 01:01:09,750\nСпустя больше часа." in srt

    vtt = export_vtt(segments)
    assert vtt.startswith("WEBVTT\n\n")
    assert "01:01:05.250 --> 01:01:09.750\nСпустя больше часа." in vtt

    md = export_md(segments, title="Интервью", language="ru", duration=3670.0)
    assert "# Интервью" in md
    assert "**Duration:** `01:01:10`" in md
    assert "## 01:01:05" in md
    assert "- **[01:01:05]** Спустя больше часа." in md

    raw_json = export_json(
        segments,
        title="Интервью",
        language="ru",
        duration=3670.0,
        language_probability=0.98765,
    )
    parsed = json.loads(raw_json)
    assert parsed["title"] == "Интервью"
    assert parsed["language"] == "ru"
    assert parsed["language_probability"] == 0.9877
    assert len(parsed["segments"]) == 3

    for fmt, expected_ext in (
        ("txt", "txt"),
        ("txt_ts", "txt"),
        ("srt", "srt"),
        ("vtt", "vtt"),
        ("md", "md"),
        ("json", "json"),
    ):
        blob, mime, ext = export_transcript(fmt, segments, title="Интервью", language="ru", duration=3670.0)
        assert ext == expected_ext
        assert len(blob) > 0
        assert "charset=utf-8" in mime

    cd = transcribe_content_disposition_header("Интервью.srt")
    assert "filename*=UTF-8''" in cd and ".srt" in cd


# ---------------------------------------------------------------------------
# 2. Real ffmpeg WAV normalization + PyAV-free float32 ndarray decode
# ---------------------------------------------------------------------------


def test_real_ffmpeg_normalization_and_pyav_free_wav_loader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Ensure PyAV is never touched during _load_audio_input or WhisperTranscriber.transcribe
    import av  # type: ignore[import-untyped]

    def _boom(*args, **kwargs):
        raise AssertionError("PyAV av.open must NOT be called for 16kHz PCM16 WAV!")

    monkeypatch.setattr(av, "open", _boom)

    src_ogg = _make_ogg_file(tmp_path / "telegram_voice.ogg", duration_sec=1.2)
    work_dir = tmp_path / "work"
    media = normalize_audio(src_ogg, work_dir, title="telegram_voice")

    assert media.wav_path.is_file()
    assert media.playback_path.is_file()
    assert media.playback_mime in ("audio/mpeg", "audio/ogg")
    assert 0.9 <= media.duration <= 1.6

    arr = _load_audio_input(media.wav_path)
    assert isinstance(arr, np.ndarray)
    assert arr.dtype == np.float32
    assert arr.ndim == 1
    # ~1.2s at 16000 Hz => ~19200 samples
    assert 14000 <= arr.shape[0] <= 24000
    assert float(np.max(np.abs(arr))) <= 1.0

    # Verify WhisperTranscriber feeds float32 ndarray straight to model.transcribe
    fake_model = _FakeWhisperModel()
    cfg = TranscribeSettings(whisper_model="base", temp_dir=str(tmp_path / "jobs"))
    transcriber = WhisperTranscriber(cfg, model_factory=lambda *a: fake_model)
    result = transcriber.transcribe(media.wav_path, language="auto", quality="fast", vad_filter=True)
    assert result.language == "ru"
    assert len(result.segments) == 2
    assert isinstance(fake_model.seen_inputs[0], np.ndarray)
    assert fake_model.seen_inputs[0].dtype == np.float32


def test_transcribe_validation_and_youtube_client_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    assert validate_transcribe_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ").startswith("https://")
    for bad_url in ("http://127.0.0.1:8000/a", "http://localhost/b", "ftp://example.com/c", "-evil"):
        with pytest.raises(DownloadError):
            validate_transcribe_url(bad_url)

    assert validate_upload_filename("voice_note.opus") == ("voice_note", "opus")
    with pytest.raises(DownloadError):
        validate_upload_filename("malware.exe")

    # Verify download_from_url reuses resolve_yt_cookies_file and falls back tv_samsung -> tv_downgraded, web
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    monkeypatch.setattr("app.transcribe.downloader.resolve_yt_cookies_file", lambda: str(cookie_file))

    seen_clients: list[list[str]] = []

    class _FakeYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url: str, download: bool = True):
            clients = (self.opts.get("extractor_args") or {}).get("youtube", {}).get("player_client") or []
            seen_clients.append(list(clients))
            if clients == ["tv_samsung"]:
                raise RuntimeError("tv_samsung temporarily failed")
            out_path = Path(self.opts["outtmpl"].replace("%(ext)s", "wav"))
            _make_wav_file(out_path, duration_sec=1.0)
            return {"id": "vid123", "title": "YouTube Demo", "ext": "wav"}

        def prepare_filename(self, info: dict[str, Any]) -> str:
            return self.opts["outtmpl"].replace("%(ext)s", info["ext"])

    import yt_dlp

    monkeypatch.setattr(yt_dlp, "YoutubeDL", _FakeYDL)

    cfg = TranscribeSettings(temp_dir=str(tmp_path / "dl"))
    prepared = download_from_url(
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        tmp_path / "job_yt",
        cfg,
    )
    assert seen_clients == [["tv_samsung"], ["tv_downgraded", "web"]]
    assert prepared.title == "YouTube Demo"
    assert prepared.wav_path.is_file()
    assert prepared.playback_path.is_file()


# ---------------------------------------------------------------------------
# 3. Idle model unload tests
# ---------------------------------------------------------------------------


def test_whisper_idle_model_unload(tmp_path: Path):
    created_count = 0

    def factory(*args):
        nonlocal created_count
        created_count += 1
        return _FakeWhisperModel()

    cfg = TranscribeSettings(whisper_idle_unload_sec=300, temp_dir=str(tmp_path))
    transcriber = WhisperTranscriber(cfg, model_factory=factory)
    assert not transcriber.is_model_loaded

    model = transcriber.get_model()
    assert model is not None
    assert transcriber.is_model_loaded
    assert transcriber.last_used_monotonic is not None
    t0 = transcriber.last_used_monotonic

    # Not yet idle -> stays loaded
    assert transcriber.unload_if_idle(active_jobs=0, now=t0 + 120.0) is False
    assert transcriber.is_model_loaded

    # Past timeout, but active job running -> stays loaded
    assert transcriber.unload_if_idle(active_jobs=1, now=t0 + 400.0) is False
    assert transcriber.is_model_loaded

    # Past timeout and no active jobs -> unloads cleanly
    assert transcriber.unload_if_idle(active_jobs=0, now=t0 + 305.0) is True
    assert not transcriber.is_model_loaded
    assert transcriber.last_used_monotonic is None

    # Next request lazily reloads model
    transcriber.get_model()
    assert created_count == 2
    assert transcriber.is_model_loaded

    # Disabled when WHISPER_IDLE_UNLOAD_SEC=0
    cfg_disabled = TranscribeSettings(whisper_idle_unload_sec=0, temp_dir=str(tmp_path))
    tr_disabled = WhisperTranscriber(cfg_disabled, model_factory=factory)
    tr_disabled.get_model()
    assert tr_disabled.unload_if_idle(active_jobs=0, now=time.monotonic() + 99999.0) is False
    assert tr_disabled.is_model_loaded


# ---------------------------------------------------------------------------
# 4. Full /api/transcribe/... API lifecycle tests
# ---------------------------------------------------------------------------


def _poll_until_done(client: TestClient, job_id: str, timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/api/transcribe/jobs/{job_id}")
        assert resp.status_code == 200
        last = resp.json()
        if last["status"] in ("done", "error"):
            return last
        time.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not finish in {timeout}s (last={last})")


def test_transcribe_full_api_lifecycle_upload_url_sse_range_patch_export_delete(tmp_path: Path):
    fake_model = _FakeWhisperModel()
    cfg = TranscribeSettings(
        whisper_model="base",
        whisper_idle_unload_sec=60,
        max_file_size_mb=50,
        temp_dir=str(tmp_path / "api_jobs"),
    )
    transcriber = WhisperTranscriber(cfg, model_factory=lambda *a: fake_model)

    def fake_url_dl(raw_url: str, work_dir: Path, settings: TranscribeSettings, **kwargs) -> PreparedMedia:
        src = _make_wav_file(work_dir / "url_src.wav", duration_sec=1.0)
        return normalize_audio(src, work_dir, title="URL Clip")

    mgr = TranscribeJobManager(cfg, transcriber, url_downloader=fake_url_dl)

    orig_mgr = app.state.transcribe_manager
    app.state.transcribe_manager = mgr
    try:
        with TestClient(app) as client:
            # 1. Health & config
            health = client.get("/api/health")
            assert health.status_code == 200
            h = health.json()
            assert h["service"] == "gogaMedia"
            assert isinstance(h["whisper"], bool)
            assert h["whisper_model"] == "base"

            cfg_resp = client.get("/api/transcribe/config")
            assert cfg_resp.status_code == 200
            c = cfg_resp.json()
            assert c["service"] == "gogaMedia"
            assert "ogg" in c["allowed_extensions"]
            assert "srt" in c["export_formats"]

            # 2. Upload job
            wav_src = _make_wav_file(tmp_path / "sample.wav", duration_sec=1.2)
            up_resp = client.post(
                "/api/transcribe/jobs/upload",
                data={"language": "auto", "quality": "fast", "vad_filter": "true"},
                files={"file": ("meeting_note.wav", wav_src.read_bytes(), "audio/wav")},
            )
            assert up_resp.status_code == 202
            job_id = up_resp.json()["id"]

            final = _poll_until_done(client, job_id)
            assert final["status"] == "done"
            assert final["language_detected"] == "ru"
            assert final["has_audio"] is True
            assert len(final["segments"]) == 2

            # 3. SSE replay stream contains status, segment, and done events
            sse_resp = client.get(f"/api/transcribe/jobs/{job_id}/events")
            assert sse_resp.status_code == 200
            assert "event: status" in sse_resp.text
            assert "event: segment" in sse_resp.text
            assert "event: done" in sse_resp.text

            # 4. Audio streaming with full (200), partial Range (206), suffix Range (206), and invalid Range (416)
            full_audio = client.get(f"/api/transcribe/jobs/{job_id}/audio")
            assert full_audio.status_code == 200
            assert full_audio.headers["accept-ranges"] == "bytes"
            total_size = len(full_audio.content)
            assert total_size > 100

            partial = client.get(
                f"/api/transcribe/jobs/{job_id}/audio",
                headers={"Range": "bytes=0-127"},
            )
            assert partial.status_code == 206
            assert len(partial.content) == 128
            assert partial.headers["content-range"] == f"bytes 0-127/{total_size}"
            assert partial.content == full_audio.content[:128]

            suffix = client.get(
                f"/api/transcribe/jobs/{job_id}/audio",
                headers={"Range": "bytes=-64"},
            )
            assert suffix.status_code == 206
            assert len(suffix.content) == 64
            assert suffix.content == full_audio.content[-64:]

            bad_range = client.get(
                f"/api/transcribe/jobs/{job_id}/audio",
                headers={"Range": f"bytes={total_size + 500}-"},
            )
            assert bad_range.status_code == 416

            # 5. Inline segment PATCH
            patch_resp = client.patch(
                f"/api/transcribe/jobs/{job_id}/segments",
                json={"segments": [{"id": 0, "text": "Отредактированная первая строка."}]},
            )
            assert patch_resp.status_code == 200
            assert patch_resp.json()["segments"][0]["text"] == "Отредактированная первая строка."

            # 6. Export in all 6 formats reflects the edited segment
            for fmt in ("txt", "txt_ts", "srt", "vtt", "md", "json"):
                exp = client.get(f"/api/transcribe/jobs/{job_id}/export", params={"format": fmt})
                assert exp.status_code == 200
                assert "Отредактированная первая строка." in exp.text
                assert "attachment;" in exp.headers["content-disposition"]

            # 7. URL job lifecycle
            url_resp = client.post(
                "/api/transcribe/jobs/url",
                json={"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "language": "ru", "quality": "accurate"},
            )
            assert url_resp.status_code == 202
            url_job_id = url_resp.json()["id"]
            url_final = _poll_until_done(client, url_job_id)
            assert url_final["status"] == "done"
            assert url_final["title"] == "URL Clip"

            # 8. Idle model unload through manager
            assert transcriber.is_model_loaded
            assert mgr.maybe_unload_idle_model(now=time.monotonic() + 120.0) is True
            assert not transcriber.is_model_loaded

            # 9. DELETE removes job and temp files
            work_dir = mgr.get_job(job_id).work_dir
            del_resp = client.delete(f"/api/transcribe/jobs/{job_id}")
            assert del_resp.status_code == 200
            assert del_resp.json() == {"deleted": True, "id": job_id}
            assert not work_dir.exists()
            assert client.get(f"/api/transcribe/jobs/{job_id}").status_code == 404
    finally:
        app.state.transcribe_manager = orig_mgr


def test_transcribe_returns_clean_503_when_whisper_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr("app.transcribe.engine.is_whisper_available", lambda: False)
    monkeypatch.setattr("app.main.is_whisper_available", lambda: False)

    cfg = TranscribeSettings(temp_dir=str(tmp_path / "no_whisper"))
    tr = WhisperTranscriber(cfg)  # default factory -> checks is_whisper_available()
    mgr = TranscribeJobManager(cfg, tr)

    orig_mgr = app.state.transcribe_manager
    app.state.transcribe_manager = mgr
    try:
        client = TestClient(app)
        # Main app still boots & /api/health works normally
        h = client.get("/api/health")
        assert h.status_code == 200
        assert h.json()["whisper"] is False

        # Transcription endpoints return clean 503
        url_resp = client.post(
            "/api/transcribe/jobs/url",
            json={"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
        )
        assert url_resp.status_code == 503
        assert "faster-whisper" in url_resp.json()["detail"]

        up_resp = client.post(
            "/api/transcribe/jobs/upload",
            files={"file": ("voice.ogg", b"OggSfake", "audio/ogg")},
        )
        assert up_resp.status_code == 503
    finally:
        app.state.transcribe_manager = orig_mgr


# ---------------------------------------------------------------------------
# 5. Telegram Bot voice & video_note transcription tests
# ---------------------------------------------------------------------------


def test_telegram_bot_voice_and_video_note_transcription(tmp_path: Path):
    ogg_bytes = _make_ogg_file(tmp_path / "tg_voice.ogg", duration_sec=1.0).read_bytes()
    calls: list[tuple[str, dict[str, Any], dict[str, Any] | None]] = []

    class _FakeResp:
        def __init__(self, payload: Any = None, content: bytes = b"", status_code: int = 200) -> None:
            self.status_code = status_code
            self._payload = payload
            self.content = content

        def json(self):
            return {"ok": True, "result": self._payload}

    class _FakeHttpClient:
        async def post(self, url: str, json=None, data=None, files=None, timeout=None):
            method = url.rsplit("/", 1)[-1]
            calls.append((method, json if json is not None else (data or {}), files))
            if method == "sendMessage":
                return _FakeResp({"message_id": 200 + len(calls)})
            if method == "getFile":
                fid = (json or {}).get("file_id", "")
                if fid == "vn_1":
                    return _FakeResp({"file_path": "video_notes/vn.mp4", "file_size": len(ogg_bytes)})
                return _FakeResp({"file_path": "voice/file_1.oga", "file_size": len(ogg_bytes)})
            return _FakeResp(True)

        async def get(self, url: str, timeout=None):
            return _FakeResp(content=ogg_bytes, status_code=200)

        async def aclose(self):
            pass

    # 1. Normal voice message -> edits status message with clean transcribed text
    fake_model = _FakeWhisperModel()
    cfg = TranscribeSettings(temp_dir=str(tmp_path / "bot_tr"))
    transcriber = WhisperTranscriber(cfg, model_factory=lambda *a: fake_model)
    bot = TelegramBot(
        token="123:TEST",
        allowed_users={42},
        client=_FakeHttpClient(),  # type: ignore[arg-type]
        transcriber=transcriber,
    )

    asyncio.run(
        bot.handle_update(
            {
                "message": {
                    "chat": {"id": 42},
                    "from": {"id": 42},
                    "voice": {"file_id": "voice_1", "duration": 2, "file_size": len(ogg_bytes)},
                }
            }
        )
    )
    assert any(c[0] == "getFile" for c in calls)
    edits = [c[1]["text"] for c in calls if c[0] == "editMessageText"]
    assert any("Привет, это gogaMedia." in txt and "Расшифровка" in txt for txt in edits)

    # 2. Video note (кружок) -> also transcribed
    calls.clear()
    asyncio.run(
        bot.handle_update(
            {
                "message": {
                    "chat": {"id": 42},
                    "from": {"id": 42},
                    "video_note": {"file_id": "vn_1", "duration": 2, "file_size": len(ogg_bytes)},
                }
            }
        )
    )
    edits_vn = [c[1]["text"] for c in calls if c[0] == "editMessageText"]
    assert any("Привет, это gogaMedia." in txt for txt in edits_vn)

    # 3. Long transcript (> 4000 chars) -> split into multiple messages
    long_chunk = ("Длинное предложение для проверки разбивки текста. " * 110).strip()
    assert 4000 < len(long_chunk) < 12000
    assert len(split_telegram_chunks(long_chunk, max_len=3600)) >= 2

    long_model = _FakeWhisperModel(segments=[_FakeRawSegment(0.0, 30.0, long_chunk)])
    bot_long = TelegramBot(
        token="123:TEST",
        allowed_users={42},
        client=_FakeHttpClient(),  # type: ignore[arg-type]
        transcriber=WhisperTranscriber(cfg, model_factory=lambda *a: long_model),
    )
    calls.clear()
    asyncio.run(
        bot_long.handle_update(
            {
                "message": {
                    "chat": {"id": 42},
                    "from": {"id": 42},
                    "voice": {"file_id": "voice_long", "duration": 30, "file_size": len(ogg_bytes)},
                }
            }
        )
    )
    sent_texts = [c[1]["text"] for c in calls if c[0] == "sendMessage"]
    # 1 initial status + >= 2 split transcript messages
    assert len(sent_texts) >= 3
    assert any(c[0] == "deleteMessage" for c in calls)

    # 4. Very long transcript (> 12000 chars) -> sent as transcript.txt via sendDocument
    huge_text = ("Очень длинный монолог. " * 700).strip()
    assert len(huge_text) > 12000
    huge_model = _FakeWhisperModel(segments=[_FakeRawSegment(0.0, 120.0, huge_text)])
    bot_huge = TelegramBot(
        token="123:TEST",
        allowed_users={42},
        client=_FakeHttpClient(),  # type: ignore[arg-type]
        transcriber=WhisperTranscriber(cfg, model_factory=lambda *a: huge_model),
    )
    calls.clear()
    asyncio.run(
        bot_huge.handle_update(
            {
                "message": {
                    "chat": {"id": 42},
                    "from": {"id": 42},
                    "voice": {"file_id": "voice_huge", "duration": 120, "file_size": len(ogg_bytes)},
                }
            }
        )
    )
    doc_calls = [c for c in calls if c[0] == "sendDocument"]
    assert len(doc_calls) == 1
    assert doc_calls[0][2] is not None and "document" in doc_calls[0][2]
    assert doc_calls[0][2]["document"][0] == "transcript.txt"
