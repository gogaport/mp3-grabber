from __future__ import annotations

import io
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mutagen.id3 import ID3
from PIL import Image

from app.main import app
from app.media import _score_candidate
from app.services import (
    clean_artist_name,
    clean_track_title,
    detect_service,
    is_safe_cover_url,
    split_artist_title,
    validate_url,
)
from app.tagger import (
    build_audio_filename,
    build_video_filename,
    content_disposition_header,
    prepare_square_cover,
    tag_mp3,
)

client = TestClient(app)


def test_url_validation_and_service_detection():
    assert detect_service("https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT") == "spotify"
    assert detect_service("https://music.yandex.ru/album/1234/track/5678") == "yandex"
    assert detect_service("https://music.youtube.com/watch?v=dQw4w9WgXcQ") == "youtube_music"
    assert detect_service("https://youtu.be/dQw4w9WgXcQ") == "youtube"
    assert detect_service("https://soundcloud.com/artist/track-name") == "soundcloud"
    assert detect_service("https://music.apple.com/us/album/foo/123?i=456") == "apple_music"
    assert detect_service("https://www.deezer.com/track/3135556") == "deezer"

    with pytest.raises(ValueError):
        validate_url("file:///etc/passwd")
    with pytest.raises(ValueError):
        validate_url("http://127.0.0.1:8000/secret")
    with pytest.raises(ValueError):
        validate_url("--exec=evil")


def test_artist_title_cleaning_and_splitting():
    assert clean_artist_name("Daft Punk - Topic") == "Daft Punk"
    assert clean_track_title("From the Dirt (Official Audio) [HQ]") == "From the Dirt"
    assert split_artist_title("NEET, h4rtbrkr, DethTech - From the Dirt (Official Video)") == (
        "NEET, h4rtbrkr, DethTech",
        "From the Dirt",
    )
    assert split_artist_title("Solo Track", fallback_artist="Artist - Topic") == (
        "Artist",
        "Solo Track",
    )


def test_cover_square_crop_and_id3v23_tagging(tmp_path: Path):
    # Create a tiny valid MP3 using ffmpeg
    mp3_path = tmp_path / "sample.mp3"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=stereo",
            "-t",
            "1",
            "-q:a",
            "2",
            str(mp3_path),
        ],
        check=True,
        capture_output=True,
    )

    # Create a rectangular 1200x675 RGBA PNG cover (like a YouTube 16:9 thumbnail)
    buf = io.BytesIO()
    Image.new("RGBA", (1200, 675), (46, 166, 255, 255)).save(buf, format="PNG")
    raw_png = buf.getvalue()

    cropped = prepare_square_cover(raw_png, max_size=600)
    with Image.open(io.BytesIO(cropped)) as square_img:
        assert square_img.size == (600, 600)
        assert square_img.format == "JPEG"

    tag_mp3(
        mp3_path,
        title="From the Dirt",
        artist="NEET, h4rtbrkr, DethTech",
        album="Dirt EP",
        cover_bytes=raw_png,
    )

    tags = ID3(str(mp3_path))
    assert tags.version == (2, 3, 0)
    assert str(tags["TIT2"]) == "From the Dirt"
    assert str(tags["TPE1"]) == "NEET, h4rtbrkr, DethTech"
    assert str(tags["TALB"]) == "Dirt EP"
    apics = tags.getall("APIC")
    assert len(apics) == 1
    assert apics[0].type == 3
    assert apics[0].mime == "image/jpeg"
    with Image.open(io.BytesIO(apics[0].data)) as embedded:
        assert embedded.size == (600, 600)


def test_filenames_and_content_disposition():
    fname = build_audio_filename("NEET, h4rtbrkr, DethTech", "From the Dirt")
    assert fname == "NEET, h4rtbrkr, DethTech – From the Dirt.mp3"
    ru_fname = build_audio_filename("Кино", "Группа крови")
    assert ru_fname == "Кино – Группа крови.mp3"
    cd = content_disposition_header(ru_fname)
    assert "filename*=UTF-8''" in cd
    assert build_video_filename("My / Video: Test?", 1080) == "My Video Test (1080p).mp4"


def test_youtube_candidate_scoring():
    studio = {"title": "From the Dirt", "channel": "NEET - Topic", "duration": 170}
    slowed = {"title": "NEET - From the Dirt (slowed + reverb)", "channel": "Random", "duration": 220}
    assert _score_candidate(studio, "NEET", "From the Dirt", 170) > _score_candidate(
        slowed, "NEET", "From the Dirt", 170
    )


def test_cover_proxy_allowlist_and_api_routes():
    assert is_safe_cover_url("https://i.scdn.co/image/abc")
    assert is_safe_cover_url("https://avatars.yandex.net/get-music-content/1/2/600x600")
    assert not is_safe_cover_url("https://evil.example.com/cover.jpg")
    assert not is_safe_cover_url("http://127.0.0.1/internal")

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["service"] == "gogaMedia"
    assert health.json()["ffmpeg"] is True
    assert "whisper" in health.json()
    assert "whisper_model" in health.json()

    root = client.get("/")
    assert root.status_code == 200
    assert "gogaMedia" in root.text

    bad_proxy = client.get("/api/cover-proxy", params={"url": "https://evil.example.com/a.jpg"})
    assert bad_proxy.status_code == 400

    bad_video = client.post("/api/inspect", json={"url": "https://open.spotify.com/track/123", "mode": "video"})
    assert bad_video.status_code == 400


def test_download_mp3_endpoint_tags_and_headers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    def fake_download_mp3(source_url: str, out_dir: Path, bitrate: int) -> Path:
        mp3_path = out_dir / "track.mp3"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=44100:cl=stereo",
                "-t",
                "1",
                "-q:a",
                "2",
                str(mp3_path),
            ],
            check=True,
            capture_output=True,
        )
        return mp3_path

    monkeypatch.setattr("app.media._download_mp3_via_ytdlp_sync", fake_download_mp3)

    cover_buf = io.BytesIO()
    Image.new("RGB", (800, 400), (20, 120, 210)).save(cover_buf, format="PNG")
    cover_buf.seek(0)

    resp = client.post(
        "/api/download/mp3",
        data={
            "url": "https://soundcloud.com/neet/from-the-dirt",
            "service": "soundcloud",
            "title": "From the Dirt",
            "artist": "NEET, h4rtbrkr, DethTech",
            "album": "Single",
            "bitrate": "320",
        },
        files={"cover_file": ("cover.png", cover_buf.getvalue(), "image/png")},
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "audio/mpeg"
    assert "From%20the%20Dirt.mp3" in resp.headers["content-disposition"]

    saved = tmp_path / "downloaded.mp3"
    saved.write_bytes(resp.content)
    tags = ID3(str(saved))
    assert tags.version == (2, 3, 0)
    assert str(tags["TPE1"]) == "NEET, h4rtbrkr, DethTech"
    assert str(tags["TIT2"]) == "From the Dirt"
    assert len(tags.getall("APIC")) == 1


def test_resolve_yt_cookies_file_and_soundcloud_fallback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    import base64
    from app.services import resolve_yt_cookies_file

    # 1. File-based cookie is copied to a writable location
    src_cookie = tmp_path / "ro_cookies.txt"
    src_cookie.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    monkeypatch.setenv("YT_COOKIES_FILE", str(src_cookie))
    monkeypatch.delenv("YT_COOKIES_CONTENT", raising=False)
    monkeypatch.delenv("YT_COOKIES_BASE64", raising=False)
    resolved = resolve_yt_cookies_file()
    assert resolved is not None and resolved != str(src_cookie)
    assert Path(resolved).read_text(encoding="utf-8").startswith("# Netscape")

    # 2. Base64 env var works without a file on disk
    monkeypatch.delenv("YT_COOKIES_FILE", raising=False)
    monkeypatch.setenv("YT_COOKIES_BASE64", base64.b64encode(b"# Netscape B64\n").decode())
    resolved_b64 = resolve_yt_cookies_file()
    assert resolved_b64 is not None
    assert Path(resolved_b64).read_text(encoding="utf-8").startswith("# Netscape B64")

    # 3. Spotify track falls back to SoundCloud when YouTube rejects cloud IP
    def fail_yt(*args, **kwargs):
        raise RuntimeError("ERROR: [youtube] Sign in to confirm you're not a bot")

    def fake_sc_search(*args, **kwargs):
        return "https://soundcloud.com/surrenderdorothy/whatcouldpossiblygowrong"

    def fake_dl(source_url: str, out_dir: Path, bitrate: int) -> Path:
        assert "soundcloud.com" in source_url
        mp3_path = out_dir / "track.mp3"
        subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "1", "-q:a", "2", str(mp3_path)],
            check=True,
            capture_output=True,
        )
        return mp3_path

    monkeypatch.setattr("app.media._find_best_youtube_audio_url_sync", fail_yt)
    monkeypatch.setattr("app.media._find_best_soundcloud_audio_url_sync", fake_sc_search)
    monkeypatch.setattr("app.media._download_mp3_via_ytdlp_sync", fake_dl)

    resp = client.post(
        "/api/download/mp3",
        data={
            "url": "https://open.spotify.com/track/3i4Lpiypfpay0UieoRixGl",
            "service": "spotify",
            "title": "WhatCouldPossiblyGoWrong",
            "artist": "surrenderdorothy",
            "bitrate": "320",
        },
    )
    assert resp.status_code == 200
    assert resp.headers["x-audio-source"] == "soundcloud_match"


def test_video_tier_classification_2k_4k_ultrawide_and_shorts():
    from app.services import _classify_video_tier

    # Standard 16:9
    assert _classify_video_tier({"width": 3840, "height": 2160, "format_note": "2160p60"}) == 2160
    assert _classify_video_tier({"width": 2560, "height": 1440, "format_note": "1440p"}) == 1440
    # Ultrawide 21:9 without format_note
    assert _classify_video_tier({"width": 3840, "height": 1608, "format_note": ""}) == 2160
    assert _classify_video_tier({"width": 2560, "height": 1072, "format_note": ""}) == 1440
    assert _classify_video_tier({"width": 1920, "height": 804, "format_note": ""}) == 1080
    # Vertical 9:16 Shorts
    assert _classify_video_tier({"width": 1080, "height": 1920, "format_note": ""}) == 1080


def test_youtube_id_and_stream_cache():
    from app.media import _get_cached_stream, _store_cached_stream
    from app.services import extract_youtube_video_id

    assert extract_youtube_video_id("https://music.youtube.com/watch?v=dQw4w9WgXcQ&list=RDAMVM") == "dQw4w9WgXcQ"
    assert extract_youtube_video_id("https://youtu.be/V9zKi9puP7U?si=abc") == "V9zKi9puP7U"
    assert extract_youtube_video_id("https://www.youtube.com/shorts/abcDEF12345") == "abcDEF12345"

    _store_cached_stream("https://www.youtube.com/watch?v=test1", "https://cdn.example/audio", {"User-Agent": "ua"})
    hit = _get_cached_stream("https://www.youtube.com/watch?v=test1")
    assert hit == ("https://cdn.example/audio", {"User-Agent": "ua"})


def test_rejects_unrelated_podcast_and_prefers_real_track():
    podcast = {"title": "What is Adrenochrome? Joe Rogan Clip", "channel": "Random Podcast", "duration": 185}
    real_track = {"title": "ADRENACHROME", "channel": "CODE80 - Topic", "duration": 136}

    podcast_score = _score_candidate(podcast, "CODE80, ALLME", "ADRENACHROME", 136)
    track_score = _score_candidate(real_track, "CODE80, ALLME", "ADRENACHROME", 136)
    assert podcast_score < 0
    assert track_score > 50


def test_yandex_og_and_track_parsing():
    from app.services import _parse_yandex_og_tags, _parse_yandex_track_obj

    valid_html = (
        '<meta property="og:title" content="Группа крови — Кино. Слушать онлайн на Яндекс Музыке">'
        '<meta property="og:image" content="//avatars.yandex.net/get-music-content/1/2/%%">'
    )
    meta = _parse_yandex_og_tags(valid_html, "https://music.yandex.ru/track/123", "123")
    assert meta is not None
    assert meta.title == "Группа крови"
    assert meta.artist == "Кино"
    assert meta.cover_url == "https://avatars.yandex.net/get-music-content/1/2/600x600"

    captcha_html = '<meta property="og:title" content="Вы не робот? — Яндекс Музыка">'
    assert _parse_yandex_og_tags(captcha_html, "https://music.yandex.ru/track/123", "123") is None

    obj_meta = _parse_yandex_track_obj(
        {
            "title": "ADRENACHROME",
            "artists": [{"name": "CODE80"}, {"name": "ALLME"}],
            "albums": [{"title": "Single", "coverUri": "avatars.yandex.net/get-music-content/1/2/%%"}],
            "durationMs": 136000,
        },
        "https://music.yandex.ru/track/999",
        "999",
    )
    assert obj_meta is not None
    assert obj_meta.artist == "CODE80, ALLME"
    assert obj_meta.duration == 136


def test_server_safety_limits_reject_huge_media():
    from app.media import _make_limit_filter

    video_filter = _make_limit_filter(7200, 1500, "video")
    # 94-hour Minecraft let's play -> rejected immediately
    with pytest.raises(ValueError, match="слишком длинное"):
        video_filter({"duration": 94 * 3600 + 31 * 60, "filesize": 100 * 1024 * 1024 * 1024})
    # 1-hour 4K video weighing 3 GB -> rejected by size limit
    with pytest.raises(ValueError, match="превышает лимит"):
        video_filter({"duration": 3600, "filesize": 3000 * 1024 * 1024})
    # Live stream -> rejected
    with pytest.raises(ValueError, match="Прямые трансляции"):
        video_filter({"is_live": True})
    # Normal 10-min 1080p video -> passes
    assert video_filter({"duration": 600, "filesize": 120 * 1024 * 1024}) is None

    # Oversized audio rejected at API level before downloading
    resp = client.post(
        "/api/download/mp3",
        data={
            "url": "https://www.youtube.com/watch?v=HRbW75fYLvo",
            "title": "майнкрафт летс плей серия 1",
            "artist": "kriper2004",
            "duration": str(94 * 3600),
        },
    )
    assert resp.status_code == 400
    assert "слишком длинный" in resp.json()["detail"]

    # Cached prefetch rejection blocks immediately even when client omits duration (YouTube oEmbed)
    from app.media import _store_cached_stream

    _store_cached_stream(
        "https://www.youtube.com/watch?v=HRbW75fYLvo",
        "__REJECTED__",
        {"reason": "Трек слишком длинный (лимит сервера — 30 мин)."},
    )
    resp2 = client.post(
        "/api/download/mp3",
        data={
            "url": "https://www.youtube.com/watch?v=HRbW75fYLvo",
            "title": "майнкрафт летс плей серия 1",
            "artist": "kriper2004",
        },
    )
    assert resp2.status_code == 400
    assert "слишком длинный" in resp2.json()["detail"]


def test_cover_upload_security_rejects_non_images_and_private_ips():
    # Executable / EICAR / SVG uploaded as cover image -> rejected immediately with 400
    for name, payload, ctype in (
        ("evil.exe", b"MZ\x90\x00\x03\x00fake-pe-binary", "application/octet-stream"),
        ("xss.svg", b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"></svg>', "image/svg+xml"),
        ("eicar.png", b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*", "image/png"),
    ):
        resp = client.post(
            "/api/download/mp3",
            data={"url": "https://soundcloud.com/a/b", "title": "Test", "artist": "Art"},
            files={"cover_file": (name, payload, ctype)},
        )
        assert resp.status_code == 400
        assert "изображение" in resp.json()["detail"]

    # Private RFC1918 IP SSRF blocked
    with pytest.raises(ValueError):
        validate_url("http://10.0.0.1/admin")
    with pytest.raises(ValueError):
        validate_url("http://192.168.1.1/")


def test_collection_detection_and_parsers():
    from app.services import (
        _parse_spotify_embed_collection,
        _parse_yandex_collection_data,
        is_collection_url,
    )

    assert is_collection_url("https://open.spotify.com/album/4aawyAB9vmqN3uQ7FjRGTy", "spotify") == "album"
    assert is_collection_url("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M", "spotify") == "playlist"
    assert is_collection_url("https://open.spotify.com/track/1k7KiEjaHaQxwUBO87k1FN", "spotify") is None

    assert is_collection_url("https://music.yandex.ru/album/12345", "yandex") == "album"
    assert is_collection_url("https://music.yandex.ru/album/12345/track/67890", "yandex") is None
    assert is_collection_url("https://music.yandex.ru/users/goga/playlists/1000", "yandex") == "playlist"
    assert is_collection_url("https://music.yandex.ru/playlists/lk.abc-123", "yandex") == "playlist"

    assert is_collection_url("https://music.youtube.com/playlist?list=PL12345", "youtube_music") == "playlist"
    assert is_collection_url("https://music.youtube.com/watch?v=abc&list=RDAMVM", "youtube_music") is None
    assert is_collection_url("https://soundcloud.com/artist/sets/my-ep", "soundcloud") == "playlist"
    assert is_collection_url("https://music.apple.com/us/album/foo/12345", "apple_music") == "album"
    assert is_collection_url("https://music.apple.com/us/album/foo/12345?i=678", "apple_music") is None
    assert is_collection_url("https://www.deezer.com/playlist/908622995", "deezer") == "playlist"

    # Spotify embed collection parser
    sp_payload = {
        "props": {
            "pageProps": {
                "state": {
                    "data": {
                        "entity": {
                            "name": "Test Album",
                            "subtitle": "CODE80",
                            "coverArt": {"sources": [{"url": "https://i.scdn.co/image/cover", "width": 640}]},
                            "trackList": [
                                {
                                    "title": "ADRENACHROME",
                                    "subtitle": "CODE80,\xa0ALLME",
                                    "uri": "spotify:track:1k7KiEjaHaQxwUBO87k1FN",
                                    "duration": 136000,
                                }
                            ],
                        }
                    }
                }
            }
        }
    }
    sp_col = _parse_spotify_embed_collection(sp_payload, "album", "https://open.spotify.com/album/abc")
    assert sp_col is not None
    assert sp_col.kind == "collection"
    assert sp_col.title == "Test Album"
    assert len(sp_col.tracks) == 1
    assert sp_col.tracks[0].artist == "CODE80, ALLME"
    assert sp_col.tracks[0].cover_url == "https://i.scdn.co/image/cover"

    # Yandex album parser
    ya_album = _parse_yandex_collection_data(
        {
            "title": "Звезда по имени Солнце",
            "artists": [{"name": "Кино"}],
            "coverUri": "avatars.yandex.net/get-music-content/1/2/%%",
            "volumes": [
                [
                    {
                        "id": 101,
                        "title": "Пачка сигарет",
                        "artists": [{"name": "Кино"}],
                        "albums": [{"id": 55, "title": "Звезда по имени Солнце"}],
                        "durationMs": 268000,
                    }
                ]
            ],
        },
        "album",
        "https://music.yandex.ru/album/55",
    )
    assert ya_album is not None
    assert ya_album.collection_type == "album"
    assert len(ya_album.tracks) == 1
    assert ya_album.tracks[0].title == "Пачка сигарет"
    assert ya_album.tracks[0].cover_url == "https://avatars.yandex.net/get-music-content/1/2/600x600"


def test_yandex_proxy_and_text_search_routing(monkeypatch: pytest.MonkeyPatch):
    from app.services import TrackMetadata, get_yandex_proxy

    monkeypatch.delenv("YANDEX_PROXY", raising=False)
    assert get_yandex_proxy() is None

    monkeypatch.setenv("YANDEX_PROXY", "socks5://user:pass@ru-proxy.example:1080")
    assert get_yandex_proxy() == "socks5://user:pass@ru-proxy.example:1080"
    assert client.get("/api/health").json()["yandex_proxy"] is True

    monkeypatch.setenv("YANDEX_PROXY", "not-a-proxy")
    assert get_yandex_proxy() is None

    async def fake_search(query: str) -> TrackMetadata:
        return TrackMetadata(
            service="deezer",
            service_label="Поиск · Deezer",
            title="Группа крови",
            artist="Кино",
            album="Группа крови",
            duration=286,
            cover_url="https://cdn-images.dzcdn.net/images/cover/abc/500x500.jpg",
            source_url="https://www.deezer.com/track/12345",
            track_id="12345",
        )

    monkeypatch.setattr("app.services.search_track_by_text", fake_search)

    ok_resp = client.post("/api/inspect", json={"url": "Кино - Группа крови", "mode": "audio"})
    assert ok_resp.status_code == 200
    body = ok_resp.json()
    assert body["artist"] == "Кино"
    assert body["title"] == "Группа крови"
    assert body["service"] == "deezer"

    # URLs with schemes still go through validate_url (private/local blocked)
    bad_resp = client.post("/api/inspect", json={"url": "http://127.0.0.1/track", "mode": "audio"})
    assert bad_resp.status_code == 400


def test_text_search_falls_back_to_soundcloud_for_unreleased_demos(monkeypatch: pytest.MonkeyPatch):
    import asyncio
    from app.services import TrackMetadata, _text_match_score, search_track_by_text

    assert _text_match_score("королевский 17 - faustian bargain", "королевский 17", "faustian bargain") == 1.0
    assert _text_match_score("королевский 17 - faustian bargain", "Some Random Band", "Faustian Bargain") == 0.5

    class FakeResp:
        def __init__(self, payload: dict):
            self.status_code = 200
            self._payload = payload

        def json(self) -> dict:
            return self._payload

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url: str, **kwargs):
            if "api.deezer.com" in url:
                return FakeResp(
                    {
                        "data": [
                            {
                                "id": 999,
                                "title": "Faustian Bargain",
                                "artist": {"name": "Unrelated Band"},
                                "album": {"title": "Other", "cover_xl": ""},
                                "duration": 200,
                            }
                        ]
                    }
                )
            return FakeResp({"results": []})

    monkeypatch.setattr("app.services.httpx.AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(
        "app.services._search_soundcloud_track_sync",
        lambda q: TrackMetadata(
            service="soundcloud",
            service_label="Поиск · SoundCloud",
            title="faustian bargain",
            artist="королевский 17",
            album="",
            duration=145,
            cover_url="https://i1.sndcdn.com/artworks-demo-t500x500.jpg",
            source_url="https://soundcloud.com/korolevsky17/faustian-bargain",
            track_id="777",
        ),
    )

    result = asyncio.run(search_track_by_text("королевский 17 - faustian bargain"))
    assert result.service == "soundcloud"
    assert result.artist == "королевский 17"
    assert result.title == "faustian bargain"
    assert "soundcloud.com" in result.source_url


def test_soundcloud_drm_fallback_inspect_and_download(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    def fail_drm(url: str, service: str):
        raise RuntimeError("ERROR: [soundcloud] 951001351: This video is DRM protected")

    class FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload

        def json(self) -> dict:
            return self._payload

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url: str, **kwargs):
            if "soundcloud.com/oembed" in url:
                return FakeResp(
                    200,
                    {
                        "title": "Test Song by Test Artist",
                        "author_name": "Test Artist",
                        "thumbnail_url": "https://i1.sndcdn.com/artworks-123-large.jpg",
                    },
                )
            return FakeResp(404, {})

    monkeypatch.setattr("app.services._extract_ytdlp_audio_sync", fail_drm)
    monkeypatch.setattr("app.services.httpx.AsyncClient", FakeAsyncClient)

    resp = client.post(
        "/api/inspect",
        json={"url": "https://m.soundcloud.com/test-artist/test-song?si=abc", "mode": "audio"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["service"] == "soundcloud_drm"
    assert body["artist"] == "Test Artist"
    assert body["title"] == "Test Song"
    assert body["cover_url"] == "https://i1.sndcdn.com/artworks-123-t500x500.jpg"
    assert body["source_url"] == "https://soundcloud.com/test-artist/test-song"

    # Verify download routes soundcloud_drm to YouTube instead of retrying DRM SoundCloud
    async def empty_odesli(_url: str) -> dict[str, str]:
        return {}

    def fake_yt_search(artist: str, title: str, dur):
        assert artist == "Test Artist" and title == "Test Song"
        return "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    def fake_dl(source_url: str, out_dir: Path, bitrate: int) -> Path:
        assert "youtube.com" in source_url
        mp3_path = out_dir / "track.mp3"
        subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "1", "-q:a", "2", str(mp3_path)],
            check=True,
            capture_output=True,
        )
        return mp3_path

    monkeypatch.setattr("app.media._lookup_odesli_links", empty_odesli)
    monkeypatch.setattr("app.media._find_best_youtube_audio_url_sync", fake_yt_search)
    monkeypatch.setattr("app.media._download_mp3_via_ytdlp_sync", fake_dl)

    dl = client.post(
        "/api/download/mp3",
        data={
            "url": body["source_url"],
            "service": body["service"],
            "title": body["title"],
            "artist": body["artist"],
            "bitrate": "320",
        },
    )
    assert dl.status_code == 200
    assert dl.headers["x-audio-source"] == "youtube_match"


def test_native_mp3_detection(tmp_path: Path):
    from app.media import _is_native_mp3_bytes

    id3_file = tmp_path / "id3.mp3"
    id3_file.write_bytes(b"ID3\x03\x00\x00" + b"\x00" * 32)
    assert _is_native_mp3_bytes(id3_file) is True

    frame_file = tmp_path / "frame.mp3"
    frame_file.write_bytes(b"\xff\xfb\x90\x00" + b"\x00" * 32)
    assert _is_native_mp3_bytes(frame_file) is True

    webm_file = tmp_path / "audio.webm"
    webm_file.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 32)
    assert _is_native_mp3_bytes(webm_file) is False


def test_prefetched_mp3_cache_and_timing_header(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from app.media import _PREFETCHED_FILES, _store_prefetched_file

    cached_mp3 = tmp_path / "prefetched.mp3"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "1", "-q:a", "2", str(cached_mp3)],
        check=True,
        capture_output=True,
    )
    track_url = "https://open.spotify.com/track/prefetchtest123"
    _store_prefetched_file(track_url, cached_mp3, 320, "odesli_youtube_music_prefetched")

    # Fail if any network/yt-dlp path is touched — cached MP3 must serve directly.
    monkeypatch.setattr(
        "app.media._download_mp3_via_ytdlp_sync",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not invoke yt-dlp on prefetched hit")),
    )
    try:
        resp = client.post(
            "/api/download/mp3",
            data={
                "url": track_url,
                "service": "spotify",
                "title": "Prefetch Song",
                "artist": "Fast Artist",
                "bitrate": "320",
            },
        )
        assert resp.status_code == 200
        assert resp.headers["x-audio-source"] == "odesli_youtube_music_prefetched"
        assert "total=" in resp.headers.get("x-timing", "")
    finally:
        _PREFETCHED_FILES.pop(track_url, None)


def test_multi_result_text_search_returns_ranked_alternatives_with_previews(monkeypatch: pytest.MonkeyPatch):
    import asyncio
    from app.services import search_track_by_text

    class FakeResp:
        def __init__(self, payload: dict):
            self.status_code = 200
            self._payload = payload

        def json(self) -> dict:
            return self._payload

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url: str, **kwargs):
            if "api.deezer.com" in url:
                return FakeResp(
                    {
                        "data": [
                            {
                                "id": 101,
                                "title": "Get Lucky (Radio Edit)",
                                "artist": {"name": "Daft Punk"},
                                "album": {"title": "Random Access Memories", "cover_xl": "https://cdn-images.dzcdn.net/1.jpg"},
                                "duration": 248,
                                "preview": "https://cdnt-preview.dzcdn.net/api/1/1/a.mp3",
                            },
                            {
                                "id": 102,
                                "title": "Get Lucky (Album Version)",
                                "artist": {"name": "Daft Punk"},
                                "album": {"title": "Random Access Memories", "cover_xl": "https://cdn-images.dzcdn.net/2.jpg"},
                                "duration": 369,
                                "preview": "https://cdnt-preview.dzcdn.net/api/1/1/b.mp3",
                            },
                        ]
                    }
                )
            if "itunes.apple.com" in url:
                return FakeResp(
                    {
                        "results": [
                            {
                                "trackId": 201,
                                "trackName": "Get Lucky (Remix)",
                                "artistName": "Daft Punk",
                                "collectionName": "Remixes",
                                "trackTimeMillis": 310000,
                                "artworkUrl100": "https://is1-ssl.mzstatic.com/image/100x100bb.jpg",
                                "trackViewUrl": "https://music.apple.com/us/album/get-lucky/1?i=201",
                                "previewUrl": "https://audio-ssl.itunes.apple.com/preview.m4a",
                            }
                        ]
                    }
                )
            return FakeResp({})

    monkeypatch.setattr("app.services.httpx.AsyncClient", FakeAsyncClient)

    result = asyncio.run(search_track_by_text("Daft Punk - Get Lucky"))
    assert result.artist == "Daft Punk"
    assert result.preview_url.startswith("https://")
    assert len(result.alternatives) == 2
    alt_titles = {a["title"] for a in result.alternatives}
    assert "Get Lucky (Remix)" in alt_titles
    assert all(a["preview_url"].startswith("https://") for a in result.alternatives)


def test_preview_proxy_and_redirect_ssrf_protection(monkeypatch: pytest.MonkeyPatch):
    from app.services import is_safe_preview_url

    assert is_safe_preview_url("https://cdnt-preview.dzcdn.net/api/1/1/sample.mp3")
    assert is_safe_preview_url("https://audio-ssl.itunes.apple.com/itunes-assets/sample.m4a")
    assert not is_safe_preview_url("https://evil.example.com/audio.mp3")
    assert not is_safe_preview_url("http://127.0.0.1:8000/audio.mp3")

    bad_preview = client.get("/api/preview-proxy", params={"url": "https://evil.example.com/a.mp3"})
    assert bad_preview.status_code == 400

    # Verify redirect to unsafe private host is rejected even if initial URL is allowlisted.
    class RedirectResp:
        status_code = 302
        headers = {"location": "http://127.0.0.1/secret.png"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method: str, url: str):
            return RedirectResp()

    monkeypatch.setattr("app.main.httpx.AsyncClient", FakeClient)
    ssrf_resp = client.get("/api/cover-proxy", params={"url": "https://i.scdn.co/image/redirect"})
    assert ssrf_resp.status_code == 400


def test_mp4_job_lifecycle_progress_sse_and_native_download(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    import time

    def fake_mp4_download(url: str, quality: int, out_dir: Path, progress_cb=None, cancel_check=None):
        if progress_cb:
            progress_cb(
                {
                    "status": "downloading",
                    "percent": 50.0,
                    "downloaded_bytes": 5 * 1024 * 1024,
                    "total_bytes": 10 * 1024 * 1024,
                    "speed_bytes_s": 2 * 1024 * 1024,
                    "eta_sec": 3,
                    "stage_label": "Скачиваем видеопоток...",
                }
            )
            progress_cb({"status": "merging", "percent": 96.0, "stage_label": "Склеиваем видео и аудио в MP4..."})
        mp4_path = out_dir / "video.mp4"
        mp4_path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 128)
        return mp4_path, "Demo Clip"

    monkeypatch.setattr("app.media._download_youtube_mp4_sync", fake_mp4_download)

    bad = client.post("/api/jobs/mp4", json={"url": "https://open.spotify.com/track/123", "quality": 1080})
    assert bad.status_code == 400

    created = client.post("/api/jobs/mp4", json={"url": "https://youtu.be/dQw4w9WgXcQ", "quality": 720})
    assert created.status_code == 200
    job_id = created.json()["job_id"]
    assert job_id

    # Wait briefly for background job thread to finish
    final_state = None
    for _ in range(30):
        poll = client.get(f"/api/jobs/mp4/{job_id}")
        assert poll.status_code == 200
        final_state = poll.json()
        if final_state["status"] == "ready":
            break
        time.sleep(0.05)

    assert final_state is not None
    assert final_state["status"] == "ready"
    assert final_state["percent"] == 100.0
    assert final_state["filename"] == "Demo Clip (720p).mp4"
    assert final_state["download_url"] == f"/api/jobs/mp4/{job_id}/file"

    # SSE stream emits ready payload immediately and closes
    sse = client.get(f"/api/jobs/mp4/{job_id}/events")
    assert sse.status_code == 200
    assert "text/event-stream" in sse.headers["content-type"]
    assert '"status": "ready"' in sse.text

    # Native GET file download works with Content-Disposition
    file_resp = client.get(final_state["download_url"])
    assert file_resp.status_code == 200
    assert file_resp.headers["content-type"] == "video/mp4"
    assert "Demo%20Clip%20%28720p%29.mp4" in file_resp.headers["content-disposition"]
    assert file_resp.content.startswith(b"\x00\x00\x00\x18ftypmp42")

    # Delete / cancel cleans up job files
    del_resp = client.delete(f"/api/jobs/mp4/{job_id}")
    assert del_resp.status_code == 200
    assert client.get(final_state["download_url"]).status_code == 404


def test_rate_limiter_temp_cleanup_and_pwa_assets(tmp_path: Path):
    from fastapi import HTTPException
    from app.main import SlidingWindowLimiter
    from app.media import cleanup_stale_temp_dirs

    limiter = SlidingWindowLimiter(window_sec=60.0)
    limiter.check("test", "1.2.3.4", 2)
    limiter.check("test", "1.2.3.4", 2)
    with pytest.raises(HTTPException) as exc_info:
        limiter.check("test", "1.2.3.4", 2)
    assert exc_info.value.status_code == 429
    assert "Retry-After" in (exc_info.value.headers or {})

    # Prefetch endpoint validates URL and schedules cleanly
    pf_bad = client.post("/api/prefetch", json={"url": "http://127.0.0.1/internal"})
    assert pf_bad.status_code == 400

    # Stale temp cleanup removes old mp3grab_audio_* dirs
    import tempfile

    stale_dir = Path(tempfile.mkdtemp(prefix="mp3grab_audio_"))
    assert stale_dir.exists()
    cleanup_stale_temp_dirs(max_age_sec=0)
    assert not stale_dir.exists()

    # PWA manifest, service worker, and icons are served cleanly
    manifest = client.get("/manifest.webmanifest")
    assert manifest.status_code == 200
    assert manifest.json()["share_target"]["action"] == "./"
    assert client.get("/sw.js").status_code == 200
    assert client.get("/icon.svg").status_code == 200
    assert client.get("/icon-192.png").status_code == 200


def test_universal_preview_resolve_prefetch_and_catalog_fallback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from app.media import _PREFETCHED_FILES, _store_prefetched_file

    # 1. Instant hit from prefetched MP3 cache (works for SoundCloud demos / YouTube / any platform)
    pf_mp3 = tmp_path / "pf_preview.mp3"
    pf_mp3.write_bytes(b"ID3\x03\x00\x00" + b"\x00" * 64)
    sc_url = "https://soundcloud.com/indie/unreleased-demo-preview"
    _store_prefetched_file(sc_url, pf_mp3, 0, "soundcloud_prefetched")
    try:
        res_pf = client.post(
            "/api/preview/resolve",
            json={"url": sc_url, "service": "soundcloud", "artist": "Indie", "title": "Demo"},
        )
        assert res_pf.status_code == 200
        body = res_pf.json()
        assert body["mode"] == "prefetch"
        assert body["audio_url"].startswith("/api/preview/prefetched?url=")

        stream = client.get(body["audio_url"])
        assert stream.status_code == 200
        assert stream.headers["content-type"] == "audio/mpeg"
        assert stream.content.startswith(b"ID3")
    finally:
        _PREFETCHED_FILES.pop(sc_url, None)

    # 2. Fast Deezer/iTunes catalog fallback when prefetch is not cached (e.g., Yandex / Spotify / playlist rows)
    async def fake_catalog_lookup(artist: str, title: str) -> str:
        if "кино" in artist.lower():
            return "https://cdnt-preview.dzcdn.net/api/1/1/kino-preview.mp3"
        return ""

    monkeypatch.setattr("app.main.lookup_catalog_preview_url", fake_catalog_lookup)

    res_cat = client.post(
        "/api/preview/resolve",
        json={
            "url": "https://music.yandex.ru/track/12345",
            "service": "yandex",
            "artist": "Кино",
            "title": "Группа крови",
            "allow_prefetch_wait": False,
        },
    )
    assert res_cat.status_code == 200
    assert res_cat.json() == {
        "mode": "catalog",
        "audio_url": "https://cdnt-preview.dzcdn.net/api/1/1/kino-preview.mp3",
    }

    # 3. Missing preview with allow_prefetch_wait=False returns 404 cleanly
    res_miss = client.post(
        "/api/preview/resolve",
        json={
            "url": "https://soundcloud.com/nobody/missing-track",
            "artist": "Nobody",
            "title": "Missing",
            "allow_prefetch_wait": False,
        },
    )
    assert res_miss.status_code == 404











