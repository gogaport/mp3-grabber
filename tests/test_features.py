from __future__ import annotations

import asyncio
import io
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mutagen.id3 import ID3
from mutagen.mp3 import MP3
from PIL import Image

from app.bot import TelegramBot, create_telegram_bot_from_env, parse_allowed_users
from app.lyrics import fetch_lyrics, lrc_to_plain, parse_lrc_timestamps
from app.main import app, rate_limiter
from app.media import (
    apply_audio_trim_fx_sync,
    build_audio_fx_filter,
    parse_timecode,
    trim_video_sync,
    validate_audio_fx,
    validate_trim_range,
)
from app.services import TrackMetadata, detect_service, is_safe_cover_url
from app.subtitles import cues_to_srt, cues_to_txt, parse_subtitles_to_cues
from app.tagger import tag_mp3

client = TestClient(app)


@pytest.fixture(autouse=True)
def _reset_rate_limiter():
    rate_limiter.reset()
    yield
    rate_limiter.reset()


def _make_test_mp3(path: Path, duration_sec: int = 6) -> Path:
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
            "44100",
            "-ac",
            "2",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path


def _make_test_mp4(path: Path, duration_sec: int = 5) -> Path:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c=blue:s=320x240:d={duration_sec}:r=24",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration_sec}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-g",
            "12",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path


def _probe_duration_sec(path: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        text=True,
    ).strip()
    return float(out)


# ---------------------------------------------------------------------------
# 1. Social Video Downloads (mini cobalt.tools)
# ---------------------------------------------------------------------------


def test_social_url_detection_and_cover_allowlist():
    cases = [
        ("https://www.tiktok.com/@creator/video/7321000000000000000", "tiktok"),
        ("https://vm.tiktok.com/ZM6abcdef/", "tiktok"),
        ("https://vt.tiktok.com/ZSNxyz/", "tiktok"),
        ("https://www.instagram.com/reel/C1234567890/", "instagram"),
        ("https://instagr.am/p/C1234567890/", "instagram"),
        ("https://x.com/user/status/1800000000000000000", "twitter"),
        ("https://twitter.com/user/status/1800000000000000000", "twitter"),
        ("https://vxtwitter.com/user/status/1800000000000000000", "twitter"),
        ("https://www.reddit.com/r/videos/comments/abc123/cool_clip/", "reddit"),
        ("https://v.redd.it/xyz123abc", "reddit"),
        ("https://www.pinterest.com/pin/123456789012345678/", "pinterest"),
        ("https://pin.it/1a2b3c4d", "pinterest"),
        ("https://clips.twitch.tv/FunClipSlug123", "twitch"),
        ("https://www.twitch.tv/streamer/clip/FunClipSlug123", "twitch"),
        ("https://vk.com/video-12345_67890", "vk"),
        ("https://vkvideo.ru/video-12345_67890", "vk"),
    ]
    for url, expected in cases:
        assert detect_service(url) == expected, f"Failed for {url}"

    assert is_safe_cover_url("https://p16-sign-sg.tiktokcdn.com/thumb.jpeg")
    assert is_safe_cover_url("https://scontent.cdninstagram.com/v/t51/pic.jpg")
    assert is_safe_cover_url("https://pbs.twimg.com/media/abc.jpg")
    assert is_safe_cover_url("https://i.pinimg.com/736x/a/b/c.jpg")
    assert is_safe_cover_url("https://sun9-12.userapi.com/impf/video.jpg")
    assert not is_safe_cover_url("https://malicious.invalid/thumb.jpg")


def test_social_video_inspect_and_mp4_job_routing(monkeypatch: pytest.MonkeyPatch):
    def fake_extract_info(url: str) -> dict[str, Any]:
        return {
            "title": "Funny TikTok Clip",
            "uploader": "@creator",
            "duration": 18,
            "thumbnail": "https://p16-sign-sg.tiktokcdn.com/thumb.jpeg",
            "webpage_url": url,
            "formats": [
                {"vcodec": "h264", "acodec": "aac", "width": 720, "height": 1280, "filesize": 4 * 1024 * 1024},
                {"vcodec": "h264", "acodec": "aac", "width": 1080, "height": 1920, "filesize": 8 * 1024 * 1024},
            ],
        }

    monkeypatch.setattr("app.services._extract_info_with_client_fallback", fake_extract_info)

    resp = client.post(
        "/api/inspect",
        json={"url": "https://www.tiktok.com/@creator/video/7321000000000000000", "mode": "video"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["service"] == "tiktok"
    assert body["service_label"] == "TikTok"
    assert body["supports_subtitles"] is False
    assert body["title"] == "Funny TikTok Clip"
    heights = [q["height"] for q in body["qualities"]]
    assert 1080 in heights and 720 in heights

    # Audio mode also works for social video links (extracts audio metadata)
    audio_resp = client.post(
        "/api/inspect",
        json={"url": "https://www.instagram.com/reel/C1234567890/", "mode": "audio"},
    )
    assert audio_resp.status_code == 200
    ab = audio_resp.json()
    assert ab["service"] == "instagram"
    assert ab["service_label"] == "Instagram"

    # MP4 job accepts social video URLs (e.g. VK Video)
    def fake_mp4_dl(url: str, quality: int, out_dir: Path, progress_cb=None, cancel_check=None):
        p = out_dir / "video.mp4"
        p.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 128)
        return p, "VK Clip"

    monkeypatch.setattr("app.media._download_youtube_mp4_sync", fake_mp4_dl)
    job_resp = client.post("/api/jobs/mp4", json={"url": "https://vkvideo.ru/video-12345_67890", "quality": 720})
    assert job_resp.status_code == 200
    assert job_resp.json()["job_id"]


# ---------------------------------------------------------------------------
# 2. Trim validation & real ffmpeg trim / audio FX execution
# ---------------------------------------------------------------------------


def test_trim_timecode_and_fx_validation():
    assert parse_timecode(None) is None
    assert parse_timecode("") is None
    assert parse_timecode("45") == 45.0
    assert parse_timecode("12.5") == 12.5
    assert parse_timecode("01:30") == 90.0
    assert parse_timecode("1:02:03.5") == 3723.5
    assert validate_trim_range("00:10", "01:00", duration=180) == (10.0, 60.0)

    for bad in ("-5", "01:99", "abc", "1:2:3:4", "999999"):
        with pytest.raises(ValueError):
            parse_timecode(bad)

    with pytest.raises(ValueError):
        validate_trim_range("01:00", "00:30")
    with pytest.raises(ValueError):
        validate_trim_range("10", "10.05")
    with pytest.raises(ValueError):
        validate_trim_range("200", None, duration=180)

    assert validate_audio_fx("none", None) == ("none", None)
    assert build_audio_fx_filter("loudnorm") == "loudnorm=I=-14:TP=-1.5:LRA=11"
    assert "asetrate=44100*0.85" in build_audio_fx_filter("slowed")
    assert "aecho=" in build_audio_fx_filter("slowed")
    assert "asetrate=44100*1.2" in build_audio_fx_filter("nightcore")
    assert build_audio_fx_filter("custom", 1.5) == "atempo=1.500"
    assert build_audio_fx_filter("none", 0.75) == "atempo=0.750"

    with pytest.raises(ValueError):
        validate_audio_fx("unknown_fx")
    with pytest.raises(ValueError):
        validate_audio_fx("custom", 3.0)
    with pytest.raises(ValueError):
        validate_audio_fx("custom", 0.2)


def test_real_ffmpeg_audio_trim_and_fx_filters(tmp_path: Path):
    src = _make_test_mp3(tmp_path / "src.mp3", duration_sec=6)

    # 1. Trim 1.0s -> 3.0s => ~2.0s output
    trimmed = apply_audio_trim_fx_sync(src, tmp_path / "trimmed.mp3", bitrate=192, start_sec=1.0, end_sec=3.0)
    trimmed_dur = MP3(str(trimmed)).info.length
    assert 1.7 <= trimmed_dur <= 2.3

    # 2. Slowed + Reverb (0.85x) on 3s clip => longer duration (~3.5s)
    slowed = apply_audio_trim_fx_sync(
        src,
        tmp_path / "slowed.mp3",
        bitrate=192,
        start_sec=0.0,
        end_sec=3.0,
        fx_filter=build_audio_fx_filter("slowed"),
    )
    slowed_dur = MP3(str(slowed)).info.length
    assert slowed_dur > 3.2

    # 3. Nightcore (1.2x) on 3s clip => shorter duration (~2.5s)
    nightcore = apply_audio_trim_fx_sync(
        src,
        tmp_path / "nightcore.mp3",
        bitrate=192,
        start_sec=0.0,
        end_sec=3.0,
        fx_filter=build_audio_fx_filter("nightcore"),
    )
    nightcore_dur = MP3(str(nightcore)).info.length
    assert 2.1 <= nightcore_dur <= 2.8

    # 4. Loudnorm & Custom speed (1.5x)
    loud = apply_audio_trim_fx_sync(
        src,
        tmp_path / "loud.mp3",
        bitrate=192,
        start_sec=0.0,
        end_sec=2.0,
        fx_filter=build_audio_fx_filter("loudnorm"),
    )
    assert loud.stat().st_size > 1000

    fast = apply_audio_trim_fx_sync(
        src,
        tmp_path / "fast.mp3",
        bitrate=192,
        start_sec=0.0,
        end_sec=3.0,
        fx_filter=build_audio_fx_filter("custom", 1.5),
    )
    assert 1.7 <= MP3(str(fast)).info.length <= 2.3


def test_real_ffmpeg_video_trim(tmp_path: Path):
    src_mp4 = _make_test_mp4(tmp_path / "src.mp4", duration_sec=5)
    dst_mp4 = trim_video_sync(src_mp4, tmp_path / "trimmed.mp4", start_sec=1.0, end_sec=3.0)
    assert dst_mp4.exists() and dst_mp4.stat().st_size > 1024
    dur = _probe_duration_sec(dst_mp4)
    assert 1.4 <= dur <= 2.6


def test_download_mp3_endpoint_rejects_bad_trim_and_applies_fx_and_lyrics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    bad_trim = client.post(
        "/api/download/mp3",
        data={
            "url": "https://soundcloud.com/a/b",
            "title": "Test",
            "artist": "Art",
            "start_sec": "02:00",
            "end_sec": "01:00",
        },
    )
    assert bad_trim.status_code == 400

    bad_fx = client.post(
        "/api/download/mp3",
        data={
            "url": "https://soundcloud.com/a/b",
            "title": "Test",
            "artist": "Art",
            "audio_fx": "custom",
            "speed": "5.0",
        },
    )
    assert bad_fx.status_code == 400

    def fake_dl(source_url: str, out_dir: Path, bitrate: int) -> Path:
        return _make_test_mp3(out_dir / "track.mp3", duration_sec=5)

    monkeypatch.setattr("app.media._download_mp3_via_ytdlp_sync", fake_dl)

    lrc_sample = "[00:01.00]First line\n[00:02.50]Second line"
    resp = client.post(
        "/api/download/mp3",
        data={
            "url": "https://soundcloud.com/artist/demo-fx",
            "service": "soundcloud",
            "title": "Demo FX",
            "artist": "Artist",
            "start_sec": "0:01",
            "end_sec": "0:03",
            "audio_fx": "nightcore",
            "auto_lyrics": "false",
            "lyrics_text": lrc_sample,
        },
    )
    assert resp.status_code == 200
    out_file = tmp_path / "out.mp3"
    out_file.write_bytes(resp.content)
    assert MP3(str(out_file)).info.length < 2.1
    tags = ID3(str(out_file))
    uslts = tags.getall("USLT")
    sylts = tags.getall("SYLT")
    assert len(uslts) == 1 and "First line" in uslts[0].text
    assert len(sylts) == 1 and sylts[0].text == [("First line", 1000), ("Second line", 2500)]


# ---------------------------------------------------------------------------
# 3. Auto Lyrics (LRCLIB) + USLT/SYLT ID3 tagging
# ---------------------------------------------------------------------------


def test_lrc_parsing_and_id3_uslt_sylt_readback(tmp_path: Path):
    lrc = (
        "[ar:Кино]\n"
        "[ti:Группа крови]\n"
        "[00:12.50]Тёплое место, но улицы ждут\n"
        "[00:16.00][01:02.25]Отпечатков наших ног\n"
    )
    parsed = parse_lrc_timestamps(lrc)
    assert parsed == [
        ("Тёплое место, но улицы ждут", 12500),
        ("Отпечатков наших ног", 16000),
        ("Отпечатков наших ног", 62250),
    ]
    plain = lrc_to_plain(lrc)
    assert plain == "Тёплое место, но улицы ждут\nОтпечатков наших ног"

    mp3_path = _make_test_mp3(tmp_path / "tagged.mp3", duration_sec=2)
    tag_mp3(
        mp3_path,
        title="Группа крови",
        artist="Кино",
        album="Группа крови",
        synced_lyrics=lrc,
    )
    tags = ID3(str(mp3_path))
    assert tags.version == (2, 3, 0)
    assert len(tags.getall("USLT")) == 1
    assert "Тёплое место" in tags.getall("USLT")[0].text
    sylt = tags.getall("SYLT")[0]
    assert sylt.format == 2
    assert sylt.type == 1
    assert sylt.text[0] == ("Тёплое место, но улицы ждут", 12500)
    assert sylt.text[-1] == ("Отпечатков наших ног", 62250)


def test_lrclib_fetch_search_fallback_and_graceful_failure(monkeypatch: pytest.MonkeyPatch):
    class FakeResp:
        def __init__(self, status_code: int, payload: Any):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    class FallbackClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url: str, params=None, **kwargs):
            if url.endswith("/api/get"):
                return FakeResp(404, {})
            return FakeResp(
                200,
                [
                    {
                        "trackName": "Get Lucky",
                        "artistName": "Daft Punk",
                        "duration": 248,
                        "plainLyrics": "Like the legend of the phoenix",
                        "syncedLyrics": "[00:05.00]Like the legend of the phoenix",
                    }
                ],
            )

    monkeypatch.setattr("app.lyrics.httpx.AsyncClient", FallbackClient)
    res = asyncio.run(fetch_lyrics("Daft Punk", "Get Lucky", duration=248))
    assert res["found"] is True
    assert res["source"] == "lrclib"
    assert "phoenix" in res["plain_lyrics"]
    assert "[00:05.00]" in res["synced_lyrics"]

    # Endpoint test
    api_resp = client.post("/api/lyrics", json={"artist": "Daft Punk", "title": "Get Lucky", "duration": 248})
    assert api_resp.status_code == 200
    assert api_resp.json()["found"] is True

    # Graceful failure when network raises
    class BrokenClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *args, **kwargs):
            raise RuntimeError("network down")

    monkeypatch.setattr("app.lyrics.httpx.AsyncClient", BrokenClient)
    err_res = asyncio.run(fetch_lyrics("Any", "Song"))
    assert err_res["found"] is False
    assert err_res["plain_lyrics"] == ""


# ---------------------------------------------------------------------------
# 4. YouTube Subtitles / Transcript export
# ---------------------------------------------------------------------------


def test_subtitle_vtt_cleaning_dedup_and_formatting():
    raw_vtt = (
        "WEBVTT\n"
        "Kind: captions\n"
        "Language: en\n\n"
        "00:00:01.000 --> 00:00:03.000 align:start position:0%\n"
        "Hello <00:00:01.500><c>world</c> &amp; friends\n\n"
        "00:00:03.000 --> 00:00:05.500\n"
        "Hello world &amp; friends\n"
        "<b>Second line</b> here\n\n"
        "00:00:05.500 --> 00:00:05.600\n"
        "Second line here\n\n"
        "00:00:06.000 --> 00:00:09.250\n"
        "Final sentence.\n"
    )
    cues = parse_subtitles_to_cues(raw_vtt)
    assert len(cues) == 3
    assert cues[0].text == "Hello world & friends"
    assert cues[1].text == "Second line here"
    assert cues[2].text == "Final sentence."

    srt = cues_to_srt(cues)
    assert "1\n00:00:01,000 --> 00:00:03,000\nHello world & friends" in srt
    assert "3\n00:00:06,000 --> 00:00:09,250\nFinal sentence." in srt

    txt = cues_to_txt(cues, include_timestamps=True)
    assert "[00:01] Hello world & friends" in txt
    assert "[00:03] Second line here" in txt
    assert "[00:06] Final sentence." in txt


def test_subtitles_api_endpoint_list_and_fetch(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "app.subtitles.list_subtitles_sync",
        lambda url: {
            "title": "Demo Talk",
            "languages": [
                {"code": "ru", "label": "Русский", "auto": False},
                {"code": "en", "label": "English (авто)", "auto": True},
            ],
            "default_lang": "ru",
        },
    )
    monkeypatch.setattr(
        "app.subtitles.fetch_subtitles_sync",
        lambda url, lang, fmt="txt", auto=None: {
            "title": "Demo Talk",
            "lang": lang,
            "auto": False,
            "format": fmt,
            "cues_count": 2,
            "content": "[00:01] Привет мир\n",
            "txt": "[00:01] Привет мир\n",
            "srt": "1\n00:00:01,000 --> 00:00:03,000\nПривет мир\n",
            "filename": "Demo Talk [ru].txt",
            "txt_filename": "Demo Talk [ru].txt",
            "srt_filename": "Demo Talk [ru].srt",
        },
    )

    bad = client.post("/api/subtitles", json={"url": "https://open.spotify.com/track/123", "action": "list"})
    assert bad.status_code == 400

    listed = client.post("/api/subtitles", json={"url": "https://youtu.be/dQw4w9WgXcQ", "action": "list"})
    assert listed.status_code == 200
    assert listed.json()["default_lang"] == "ru"
    assert len(listed.json()["languages"]) == 2

    fetched = client.post(
        "/api/subtitles",
        json={"url": "https://youtu.be/dQw4w9WgXcQ", "action": "fetch", "lang": "ru", "format": "txt"},
    )
    assert fetched.status_code == 200
    assert "[00:01] Привет мир" in fetched.json()["txt"]
    assert "00:00:01,000 -->" in fetched.json()["srt"]


# ---------------------------------------------------------------------------
# 5. Embedded Telegram Bot (mocked httpx)
# ---------------------------------------------------------------------------


def test_telegram_bot_env_factory_and_allowed_users(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    assert create_telegram_bot_from_env() is None
    assert parse_allowed_users("101, 202, invalid, 303") == {101, 202, 303}
    assert parse_allowed_users("") == set()

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:TESTTOKEN")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USERS", "42,99")
    bot = create_telegram_bot_from_env()
    assert bot is not None
    assert bot.is_user_allowed(42) is True
    assert bot.is_user_allowed(777) is False
    asyncio.run(bot.close())


def test_telegram_bot_handlers_search_video_choice_and_callbacks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    calls: list[tuple[str, dict[str, Any], dict[str, Any] | None]] = []

    class FakeHttpResp:
        def __init__(self, result: Any):
            self.status_code = 200
            self._result = result

        def json(self):
            return {"ok": True, "result": self._result}

    class FakeHttpClient:
        async def post(self, url: str, json=None, data=None, files=None, timeout=None):
            method = url.rsplit("/", 1)[-1]
            calls.append((method, json if json is not None else (data or {}), files))
            if method == "sendMessage":
                return FakeHttpResp({"message_id": 100 + len(calls)})
            return FakeHttpResp(True)

        async def aclose(self):
            pass

    bot = TelegramBot(token="123:TEST", allowed_users={10}, client=FakeHttpClient())  # type: ignore[arg-type]

    # 1. Unauthorized user is politely rejected
    asyncio.run(
        bot.handle_update(
            {"message": {"chat": {"id": 999}, "from": {"id": 999}, "text": "/start"}}
        )
    )
    assert calls[-1][0] == "sendMessage"
    assert "ограничен" in calls[-1][1]["text"]

    # 2. /start sends help message
    asyncio.run(
        bot.handle_update(
            {"message": {"chat": {"id": 10}, "from": {"id": 10}, "text": "/start"}}
        )
    )
    assert calls[-1][0] == "sendMessage"
    assert "MP3 Grabber Bot" in calls[-1][1]["text"]

    # 3. Track search query downloads & sends MP3 via sendAudio
    async def fake_inspect_audio(query: str):
        return TrackMetadata(
            service="deezer",
            service_label="Deezer",
            title="Группа крови",
            artist="Кино",
            album="Группа крови",
            duration=285,
            cover_url="https://cdn-images.dzcdn.net/cover.jpg",
            source_url="https://www.deezer.com/track/123",
            track_id="123",
        )

    async def fake_dl_mp3(**kwargs):
        d = tmp_path / f"bot_mp3_{len(calls)}"
        d.mkdir(parents=True, exist_ok=True)
        mp3 = _make_test_mp3(d / "track.mp3", duration_sec=1)
        return d, mp3, "Кино – Группа крови.mp3", "deezer", "total=0.1s"

    async def fake_cover_bytes(url: str) -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", (400, 400), (30, 80, 140)).save(buf, format="JPEG")
        return buf.getvalue()

    monkeypatch.setattr("app.bot.inspect_audio_url", fake_inspect_audio)
    monkeypatch.setattr("app.bot.download_tagged_mp3", fake_dl_mp3)
    monkeypatch.setattr("app.bot._fetch_cover_bytes", fake_cover_bytes)

    calls.clear()
    asyncio.run(
        bot.handle_update(
            {"message": {"chat": {"id": 10}, "from": {"id": 10}, "text": "Кино - Группа крови"}}
        )
    )
    audio_calls = [c for c in calls if c[0] == "sendAudio"]
    assert len(audio_calls) == 1
    assert audio_calls[0][1]["title"] == "Группа крови"
    assert audio_calls[0][1]["performer"] == "Кино"
    assert audio_calls[0][2] is not None and "audio" in audio_calls[0][2] and "thumbnail" in audio_calls[0][2]

    # 4. TikTok video link sends inline keyboard choice (MP4 vs MP3)
    calls.clear()
    asyncio.run(
        bot.handle_update(
            {
                "message": {
                    "chat": {"id": 10},
                    "from": {"id": 10},
                    "text": "https://www.tiktok.com/@creator/video/7321000000000000000",
                }
            }
        )
    )
    assert len(calls) == 1 and calls[0][0] == "sendMessage"
    kb = calls[0][1]["reply_markup"]["inline_keyboard"][0]
    mp4_cb = kb[0]["callback_data"]
    mp3_cb = kb[1]["callback_data"]
    assert mp4_cb.startswith("dl:mp4:")
    assert mp3_cb.startswith("dl:mp3:")

    # 5. Callback dl:mp4:<token> downloads MP4 and sends via sendVideo
    async def fake_dl_mp4(url: str, quality: int = 720, **kwargs):
        d = tmp_path / f"bot_mp4_{quality}"
        d.mkdir(parents=True, exist_ok=True)
        mp4 = d / "clip.mp4"
        mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 512)
        return d, mp4, f"TikTok Clip ({quality}p).mp4"

    monkeypatch.setattr("app.bot.download_youtube_mp4", fake_dl_mp4)

    calls.clear()
    asyncio.run(
        bot.handle_update(
            {
                "callback_query": {
                    "id": "cb_1",
                    "from": {"id": 10},
                    "data": mp4_cb,
                    "message": {"chat": {"id": 10}, "message_id": 55},
                }
            }
        )
    )
    assert any(c[0] == "answerCallbackQuery" for c in calls)
    video_calls = [c for c in calls if c[0] == "sendVideo"]
    assert len(video_calls) == 1
    assert video_calls[0][2] is not None and "video" in video_calls[0][2]

    # 6. Graceful handling when video exceeds Telegram's 50 MB Bot API limit
    async def fake_huge_mp4(url: str, quality: int = 720, **kwargs):
        d = tmp_path / f"bot_huge_{quality}"
        d.mkdir(parents=True, exist_ok=True)
        mp4 = d / "huge.mp4"
        with mp4.open("wb") as fh:
            fh.truncate(51 * 1024 * 1024)  # sparse 51 MB file
        return d, mp4, f"Huge Video ({quality}p).mp4"

    monkeypatch.setattr("app.bot.download_youtube_mp4", fake_huge_mp4)

    calls.clear()
    asyncio.run(
        bot.handle_update(
            {
                "callback_query": {
                    "id": "cb_2",
                    "from": {"id": 10},
                    "data": mp4_cb,
                    "message": {"chat": {"id": 10}, "message_id": 56},
                }
            }
        )
    )
    assert not any(c[0] == "sendVideo" for c in calls)
    edits = [c[1]["text"] for c in calls if c[0] == "editMessageText"]
    assert any("50 МБ" in txt for txt in edits)

    # 7. Callback dl:mp3:<token> downloads audio and calls sendAudio
    calls.clear()
    asyncio.run(
        bot.handle_update(
            {
                "callback_query": {
                    "id": "cb_3",
                    "from": {"id": 10},
                    "data": mp3_cb,
                    "message": {"chat": {"id": 10}, "message_id": 57},
                }
            }
        )
    )
    assert any(c[0] == "sendAudio" for c in calls)
