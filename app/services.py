from __future__ import annotations

import asyncio
import base64
import html
import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import yt_dlp

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

ALLOWED_COVER_HOST_SUFFIXES = (
    "scdn.co",
    "spotifycdn.com",
    "yandex.net",
    "yandex.ru",
    "yandex.com",
    "ytimg.com",
    "ggpht.com",
    "googleusercontent.com",
    "sndcdn.com",
    "mzstatic.com",
    "dzcdn.net",
    "deezer.com",
    "bcbits.com",
    # Social video platforms (TikTok, Instagram, X/Twitter, Reddit, Pinterest, Twitch, VK)
    "tiktokcdn.com",
    "tiktokcdn-us.com",
    "tiktokcdn-eu.com",
    "tiktokv.com",
    "ibyteimg.com",
    "muscdn.com",
    "byteoversea.com",
    "cdninstagram.com",
    "fbcdn.net",
    "twimg.com",
    "redd.it",
    "redditmedia.com",
    "redditstatic.com",
    "pinimg.com",
    "jtvnw.net",
    "twitchcdn.net",
    "userapi.com",
    "vkuserphoto.ru",
    "vkuservideo.net",
    "vk-cdn.net",
    "mycdn.me",
)

ALLOWED_PREVIEW_HOST_SUFFIXES = (
    "dzcdn.net",
    "deezer.com",
    "mzstatic.com",
    "itunes.apple.com",
    "apple.com",
    "scdn.co",
    "spotifycdn.com",
)

SOCIAL_VIDEO_SERVICES = frozenset(
    {
        "tiktok",
        "instagram",
        "twitter",
        "reddit",
        "pinterest",
        "twitch",
        "vk",
    }
)
VIDEO_SUPPORTED_SERVICES = frozenset({"youtube", "youtube_music"}) | SOCIAL_VIDEO_SERVICES

SERVICE_LABELS = {
    "spotify": "Spotify",
    "yandex": "Яндекс Музыка",
    "youtube_music": "YouTube Music",
    "youtube": "YouTube",
    "soundcloud": "SoundCloud",
    "apple_music": "Apple Music",
    "deezer": "Deezer",
    "tiktok": "TikTok",
    "instagram": "Instagram",
    "twitter": "X / Twitter",
    "reddit": "Reddit",
    "pinterest": "Pinterest",
    "twitch": "Twitch",
    "vk": "VK Видео",
    "other": "Audio",
}

NOISE_SUFFIX_RE = re.compile(
    r"\s*[\(\[]"
    r"(?:official\s+(?:music\s+)?(?:video|audio|visualizer|lyric\s+video|hd|4k)|"
    r"lyrics?|audio|lyric\s+video|visualizer|music\s+video|hd|hq|4k|"
    r"explicit|clean|prod\.?[^)\]]*)"
    r"[\)\]]\s*$",
    re.IGNORECASE,
)

TOPIC_SUFFIX_RE = re.compile(r"\s*-\s*Topic$", re.IGNORECASE)
DASH_SPLIT_RE = re.compile(r"\s+[–—-]\s+")

VIDEO_QUALITY_TIERS = [
    (2160, "4K · 2160p"),
    (1440, "2K · 1440p"),
    (1080, "Full HD · 1080p"),
    (720, "HD · 720p"),
    (480, "SD · 480p"),
    (360, "360p"),
]


MAX_PLAYLIST_TRACKS = max(1, int(os.getenv("MAX_PLAYLIST_TRACKS", "50")))
_SPOTIFY_TOKEN_CACHE: tuple[float, str, str] | None = None  # (expires_at, creds_key, token)


@dataclass
class TrackMetadata:
    service: str
    service_label: str
    title: str
    artist: str
    album: str = ""
    duration: int | None = None
    cover_url: str = ""
    source_url: str = ""
    track_id: str = ""
    preview_url: str = ""
    alternatives: list[dict[str, Any]] = field(default_factory=list)
    kind: str = "track"

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        if not data.get("alternatives"):
            data.pop("alternatives", None)
        return data


@dataclass
class CollectionMetadata:
    service: str
    service_label: str
    collection_type: str  # "album" | "playlist"
    title: str
    subtitle: str = ""
    cover_url: str = ""
    source_url: str = ""
    total_count: int = 0
    truncated: bool = False
    tracks: list[TrackMetadata] = field(default_factory=list)
    kind: str = "collection"

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        for tr in data.get("tracks") or []:
            if not tr.get("alternatives"):
                tr.pop("alternatives", None)
        return data


def validate_url(raw_url: str) -> str:
    import ipaddress

    url = raw_url.strip()
    if not url or url.startswith("-") or len(url) > 2048:
        raise ValueError("Введите корректную ссылку (http:// или https://).")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Ссылка должна начинаться с http:// или https://.")
    host = (parsed.hostname or "").lower()
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local") or host.endswith(".internal"):
        raise ValueError("Локальные адреса не поддерживаются.")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved:
            raise ValueError("Локальные адреса не поддерживаются.")
    except ValueError as exc:
        if "Локальные" in str(exc):
            raise
    return url


def detect_service(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]

    if host in ("open.spotify.com", "spotify.com", "play.spotify.com", "spotify.link", "spoti.fi"):
        return "spotify"
    if host.startswith("music.yandex."):
        return "yandex"
    if host == "music.youtube.com":
        return "youtube_music"
    if host in ("youtube.com", "m.youtube.com", "youtu.be"):
        return "youtube"
    if host in ("soundcloud.com", "m.soundcloud.com", "on.soundcloud.com"):
        return "soundcloud"
    if host == "music.apple.com":
        return "apple_music"
    if host in ("deezer.com", "deezer.page.link", "link.deezer.com"):
        return "deezer"
    if host in ("tiktok.com", "m.tiktok.com", "vm.tiktok.com", "vt.tiktok.com") or host.endswith(".tiktok.com"):
        return "tiktok"
    if host in ("instagram.com", "m.instagram.com", "instagr.am", "ddinstagram.com"):
        return "instagram"
    if host in ("twitter.com", "mobile.twitter.com", "x.com", "mobile.x.com", "fxtwitter.com", "vxtwitter.com"):
        return "twitter"
    if host in ("reddit.com", "old.reddit.com", "m.reddit.com", "redd.it", "v.redd.it") or host.endswith(".reddit.com"):
        return "reddit"
    if host == "pin.it" or host == "pinterest.com" or host.startswith("pinterest.") or host.endswith(".pinterest.com"):
        return "pinterest"
    if host in ("twitch.tv", "m.twitch.tv", "clips.twitch.tv") or host.endswith(".twitch.tv"):
        return "twitch"
    if host in ("vk.com", "m.vk.com", "vkvideo.ru", "m.vkvideo.ru", "vk.ru"):
        return "vk"
    return "other"


def is_safe_cover_url(url: str) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    return any(host == suffix or host.endswith("." + suffix) for suffix in ALLOWED_COVER_HOST_SUFFIXES)


def is_safe_preview_url(url: str) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    return any(host == suffix or host.endswith("." + suffix) for suffix in ALLOWED_PREVIEW_HOST_SUFFIXES)


def clean_track_title(title: str) -> str:
    cleaned = title.strip()
    # Strip up to two trailing YouTube noise annotations like "(Official Video) [HD]"
    for _ in range(2):
        updated = NOISE_SUFFIX_RE.sub("", cleaned).strip()
        if updated == cleaned:
            break
        cleaned = updated
    return cleaned


def clean_artist_name(artist: str) -> str:
    return TOPIC_SUFFIX_RE.sub("", artist.strip()).strip()


def split_artist_title(raw_title: str, fallback_artist: str = "") -> tuple[str, str]:
    cleaned = clean_track_title(raw_title)
    parts = DASH_SPLIT_RE.split(cleaned, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        return parts[0].strip(), parts[1].strip()
    return clean_artist_name(fallback_artist), cleaned


def resolve_yt_cookies_file() -> str | None:
    """Resolve YouTube cookies from YT_COOKIES_FILE, /etc/secrets/cookies.txt, or env var."""
    import shutil
    import tempfile

    writable_copy = Path(tempfile.gettempdir()) / "mp3grab_yt_cookies.txt"

    file_candidates = [
        os.getenv("YT_COOKIES_FILE", "").strip(),
        "/etc/secrets/cookies.txt",
    ]
    for path in file_candidates:
        if path and os.path.isfile(path):
            # Copy to /tmp because mounted secret/cookies files may be read-only and yt-dlp may update cookies.
            shutil.copyfile(path, writable_copy)
            os.chmod(writable_copy, 0o600)
            return str(writable_copy)

    raw_b64 = os.getenv("YT_COOKIES_BASE64", "").strip()
    if raw_b64:
        try:
            decoded = base64.b64decode(raw_b64)
            writable_copy.write_bytes(decoded)
            os.chmod(writable_copy, 0o600)
            return str(writable_copy)
        except Exception:
            return None

    raw_text = os.getenv("YT_COOKIES_CONTENT", "").strip()
    if raw_text:
        writable_copy.write_text(raw_text + "\n", encoding="utf-8")
        os.chmod(writable_copy, 0o600)
        return str(writable_copy)

    return None


def _yt_dlp_base_opts(yt_clients: list[str] | None = None) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "socket_timeout": 20,
    }
    cookies = resolve_yt_cookies_file()
    if cookies:
        opts["cookiefile"] = cookies
        # Run a single fast 4K-capable client first to avoid 3x Deno/JS overhead on low-CPU servers.
        clients = yt_clients or ["tv_samsung"]
        opts["extractor_args"] = {"youtube": {"player_client": clients}}
    return opts


def _extract_info_with_client_fallback(url: str) -> dict[str, Any]:
    """Try fast single-client yt-dlp extraction first; fall back to secondary YouTube clients only on error."""
    is_yt = detect_service(url) in ("youtube", "youtube_music")
    try:
        opts = _yt_dlp_base_opts(["tv_samsung"] if is_yt else None)
        if not is_yt:
            opts.pop("extractor_args", None)
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if info:
                return info
    except Exception:
        if not is_yt or not resolve_yt_cookies_file():
            raise
    if not is_yt:
        raise ValueError("Не удалось получить информацию о треке или видео.")
    with yt_dlp.YoutubeDL(_yt_dlp_base_opts(["tv_downgraded", "web"])) as ydl:
        info = ydl.extract_info(url, download=False)
        if not info:
            raise ValueError("Не удалось получить информацию о треке или видео.")
        return info


def _extract_meta_tag(page_html: str, prop: str) -> str:
    patterns = [
        rf'<meta[^>]+(?:property|name)=["\']{re.escape(prop)}["\'][^>]+content=["\']([^"\']+)["\']',
        rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']{re.escape(prop)}["\']',
    ]
    for pattern in patterns:
        m = re.search(pattern, page_html, re.IGNORECASE)
        if m:
            return html.unescape(m.group(1)).strip()
    return ""


async def _resolve_redirects(client: httpx.AsyncClient, url: str) -> str:
    try:
        resp = await client.get(url, follow_redirects=True)
        return str(resp.url)
    except Exception:
        return url


async def _fetch_spotify_api_metadata(client: httpx.AsyncClient, track_id: str) -> TrackMetadata | None:
    global _SPOTIFY_TOKEN_CACHE
    client_id = os.getenv("SPOTIFY_CLIENT_ID", "").strip()
    client_secret = os.getenv("SPOTIFY_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        return None
    creds_key = f"{client_id}:{client_secret}"
    access_token = ""
    now = time.monotonic()
    if _SPOTIFY_TOKEN_CACHE and _SPOTIFY_TOKEN_CACHE[1] == creds_key and now < _SPOTIFY_TOKEN_CACHE[0]:
        access_token = _SPOTIFY_TOKEN_CACHE[2]
    else:
        auth = base64.b64encode(creds_key.encode()).decode()
        tok = await client.post(
            "https://accounts.spotify.com/api/token",
            headers={"Authorization": f"Basic {auth}"},
            data={"grant_type": "client_credentials"},
        )
        if tok.status_code != 200:
            return None
        tok_data = tok.json()
        access_token = tok_data.get("access_token") or ""
        if not access_token:
            return None
        expires_in = max(60, int(tok_data.get("expires_in") or 3600) - 60)
        _SPOTIFY_TOKEN_CACHE = (now + expires_in, creds_key, access_token)
    res = await client.get(
        f"https://api.spotify.com/v1/tracks/{track_id}",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    if res.status_code == 401:
        _SPOTIFY_TOKEN_CACHE = None
        return None
    if res.status_code != 200:
        return None
    data = res.json()
    artists = ", ".join(a["name"] for a in data.get("artists", []) if a.get("name"))
    images = data.get("album", {}).get("images", [])
    cover_url = images[0]["url"] if images else ""
    duration_ms = data.get("duration_ms")
    return TrackMetadata(
        service="spotify",
        service_label=SERVICE_LABELS["spotify"],
        title=data.get("name", ""),
        artist=artists,
        album=data.get("album", {}).get("name", ""),
        duration=round(duration_ms / 1000) if duration_ms else None,
        cover_url=cover_url,
        source_url=f"https://open.spotify.com/track/{track_id}",
        track_id=track_id,
        preview_url=data.get("preview_url") or "",
    )


async def fetch_spotify_metadata(url: str) -> TrackMetadata:
    async with httpx.AsyncClient(
        timeout=15.0,
        headers={"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"},
        follow_redirects=True,
    ) as client:
        resolved = url
        if urlparse(url).hostname in ("spotify.link", "spoti.fi"):
            resolved = await _resolve_redirects(client, url)

        m = re.search(r"/track/([A-Za-z0-9]+)", resolved)
        if not m:
            raise ValueError("Нужна ссылка именно на трек Spotify (например, open.spotify.com/track/...).")
        track_id = m.group(1)
        canonical_url = f"https://open.spotify.com/track/{track_id}"

        api_meta = await _fetch_spotify_api_metadata(client, track_id)
        if api_meta and api_meta.title:
            return api_meta

        # Primary zero-config source: Spotify's public embed page includes full JSON metadata.
        embed_resp = await client.get(f"https://open.spotify.com/embed/track/{track_id}")
        if embed_resp.status_code == 200:
            next_data_match = re.search(
                r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
                embed_resp.text,
                re.DOTALL,
            )
            if next_data_match:
                try:
                    payload = json.loads(next_data_match.group(1))
                    entity = (
                        payload.get("props", {})
                        .get("pageProps", {})
                        .get("state", {})
                        .get("data", {})
                        .get("entity", {})
                    )
                    title = entity.get("name") or entity.get("title") or ""
                    artists = ", ".join(
                        a.get("name", "") for a in entity.get("artists", []) if a.get("name")
                    )
                    cover_url = ""
                    images = (
                        entity.get("visualIdentity", {}).get("image")
                        or entity.get("coverArt", {}).get("sources")
                        or []
                    )
                    if images:
                        best = max(images, key=lambda item: item.get("maxWidth") or item.get("width") or 0)
                        cover_url = best.get("url", "")
                    duration_ms = entity.get("duration")
                    preview_url = (entity.get("audioPreview") or {}).get("url") or ""
                    if title:
                        return TrackMetadata(
                            service="spotify",
                            service_label=SERVICE_LABELS["spotify"],
                            title=title,
                            artist=artists,
                            album="",
                            duration=round(duration_ms / 1000) if duration_ms else None,
                            cover_url=cover_url,
                            source_url=canonical_url,
                            track_id=track_id,
                            preview_url=preview_url,
                        )
                except Exception:
                    pass

        # Fallback: Spotify page OG tags + oEmbed.
        title, artist, cover_url = "", "", ""
        oembed = await client.get("https://open.spotify.com/oembed", params={"url": canonical_url})
        if oembed.status_code == 200:
            odata = oembed.json()
            title = odata.get("title", "")
            cover_url = odata.get("thumbnail_url", "")

        page_resp = await client.get(canonical_url)
        if page_resp.status_code == 200:
            og_title = _extract_meta_tag(page_resp.text, "og:title")
            og_desc = _extract_meta_tag(page_resp.text, "og:description")
            og_image = _extract_meta_tag(page_resp.text, "og:image")
            if og_title and not title:
                title = og_title
            if og_image and not cover_url:
                cover_url = og_image
            if og_desc:
                # Typical Spotify og:description: "Artist1, Artist2 · Album · Song · 2023"
                artist = og_desc.split("·")[0].strip()

        if not title:
            raise ValueError("Не удалось получить данные трека из Spotify. Проверьте ссылку.")

        return TrackMetadata(
            service="spotify",
            service_label=SERVICE_LABELS["spotify"],
            title=title,
            artist=artist,
            album="",
            duration=None,
            cover_url=cover_url,
            source_url=canonical_url,
            track_id=track_id,
        )


def _format_yandex_cover(cover_uri: str) -> str:
    if not cover_uri:
        return ""
    uri = cover_uri.replace("%%", "600x600")
    if uri.startswith("http"):
        return uri
    return f"https://{uri.lstrip('/')}"


def _parse_yandex_track_obj(track: dict[str, Any], canonical_url: str, track_id: str) -> TrackMetadata | None:
    title = (track.get("title") or "").strip()
    if not title:
        return None
    version = (track.get("version") or "").strip()
    if version and version.lower() not in title.lower():
        title = f"{title} ({version})"
    artists = ", ".join(a.get("name", "").strip() for a in (track.get("artists") or []) if a.get("name"))
    albums = track.get("albums") or []
    album_title = (albums[0].get("title") or "").strip() if albums else ""
    cover_uri = track.get("coverUri") or (albums[0].get("coverUri", "") if albums else "")
    duration_ms = track.get("durationMs")
    return TrackMetadata(
        service="yandex",
        service_label=SERVICE_LABELS["yandex"],
        title=title,
        artist=artists,
        album=album_title,
        duration=round(duration_ms / 1000) if duration_ms else None,
        cover_url=_format_yandex_cover(cover_uri),
        source_url=canonical_url,
        track_id=track_id,
    )


def get_yandex_proxy() -> str | None:
    val = os.getenv("YANDEX_PROXY", "").strip()
    if not val:
        return None
    parsed = urlparse(val)
    if parsed.scheme not in ("http", "https", "socks5", "socks5h") or not parsed.netloc:
        return None
    return val


async def _fetch_yandex_via_odesli(
    client: httpx.AsyncClient, canonical_url: str, track_id: str
) -> TrackMetadata | None:
    """Resolve Yandex Music track metadata via Song.link (Odesli), bypassing regional/captcha blocks on cloud IPs."""
    for candidate_url in (canonical_url, canonical_url.replace("music.yandex.ru", "music.yandex.com")):
        try:
            resp = await client.get(
                "https://api.song.link/v1-alpha.1/links",
                params={"url": candidate_url, "userCountry": "RU"},
                headers={"User-Agent": BROWSER_UA},
                timeout=10.0,
            )
            if resp.status_code != 200:
                continue
            data = resp.json()
            entities = data.get("entitiesByUniqueId") or {}
            if not entities:
                continue

            preferred_keys = [data.get("entityUniqueId") or ""]
            for prefix in ("YANDEX_SONG::", "SPOTIFY_SONG::", "APPLE_MUSIC_SONG::", "DEEZER_SONG::", "YOUTUBE_VIDEO::"):
                preferred_keys.extend(k for k in entities if k.startswith(prefix))

            for key in preferred_keys:
                ent = entities.get(key)
                if not ent:
                    continue
                title = (ent.get("title") or "").strip()
                artist = (ent.get("artistName") or "").strip()
                thumb = (ent.get("thumbnailUrl") or "").strip()
                if title:
                    return TrackMetadata(
                        service="yandex",
                        service_label=SERVICE_LABELS["yandex"],
                        title=title,
                        artist=artist,
                        album="",
                        duration=None,
                        cover_url=thumb,
                        source_url=canonical_url,
                        track_id=track_id,
                    )
        except Exception:
            continue
    return None


def _parse_yandex_og_tags(page_html: str, canonical_url: str, track_id: str) -> TrackMetadata | None:
    og_title = _extract_meta_tag(page_html, "og:title")
    og_image = _extract_meta_tag(page_html, "og:image")
    if not og_title:
        return None
    low = og_title.lower().strip()
    # Skip Yandex SmartCaptcha, regional blocks, and generic landing page titles.
    if any(bad in low for bad in ("вы не робот", "captcha", "ой!", "smartcaptcha")) or low in (
        "яндекс музыка",
        "яндекс.музыка",
        "yandex music",
    ):
        return None

    # Strip Yandex suffix like ". Слушать онлайн на Яндекс Музыке" or " — Яндекс Музыка"
    cleaned = re.sub(r"\.\s*Слушать\s+онлайн.*$", "", og_title, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"\s*[—–-]\s*Яндекс\.?\s*Музык[аеи].*$", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"\s*[—–-]\s*Yandex\s+Music.*$", "", cleaned, flags=re.IGNORECASE).strip()
    if not cleaned:
        return None

    parts = DASH_SPLIT_RE.split(cleaned, maxsplit=1)
    if len(parts) == 2:
        # Yandex OG title is typically "Track — Artist"
        title, artist = parts[0].strip(), parts[1].strip()
    else:
        title, artist = cleaned, ""

    if og_image and og_image.startswith("//"):
        og_image = "https:" + og_image
    if og_image and "%%" in og_image:
        og_image = _format_yandex_cover(og_image)

    return TrackMetadata(
        service="yandex",
        service_label=SERVICE_LABELS["yandex"],
        title=title,
        artist=artist,
        album="",
        duration=None,
        cover_url=og_image,
        source_url=canonical_url,
        track_id=track_id,
    )


async def fetch_yandex_metadata(url: str) -> TrackMetadata:
    m_track = re.search(r"/track/(\d+)", url)
    if not m_track:
        raise ValueError(
            "Нужна ссылка на конкретный трек Яндекс Музыки (например, music.yandex.ru/album/.../track/...)."
        )
    track_id = m_track.group(1)
    m_album = re.search(r"/album/(\d+)", url)
    album_id = m_album.group(1) if m_album else ""
    track_param = f"{track_id}:{album_id}" if album_id else track_id
    canonical_url = (
        f"https://music.yandex.ru/album/{album_id}/track/{track_id}"
        if album_id
        else f"https://music.yandex.ru/track/{track_id}"
    )

    api_headers = {
        "User-Agent": "Yandex-Music-API",
        "X-Yandex-Music-Client": "YandexMusicAndroid/24023621",
        "Accept": "application/json",
        "Accept-Language": "ru",
    }
    token = os.getenv("YANDEX_MUSIC_TOKEN", "").strip()
    if token:
        api_headers["Authorization"] = f"OAuth {token}"

    ya_proxy = get_yandex_proxy()
    async with httpx.AsyncClient(timeout=12.0, follow_redirects=True, proxy=ya_proxy) as ya_client:
        # 1. Yandex Music mobile API (GET and POST /tracks) with official mobile client header.
        for method, req_url, kwargs in (
            ("GET", f"https://api.music.yandex.net/tracks/{track_param}", {}),
            ("GET", f"https://api.music.yandex.net/tracks/{track_id}", {}),
            ("POST", "https://api.music.yandex.net/tracks", {"data": {"track-ids": track_param}}),
        ):
            try:
                api_resp = await ya_client.request(method, req_url, headers=api_headers, **kwargs)
                if api_resp.status_code == 200:
                    result = api_resp.json().get("result") or []
                    if result:
                        meta = _parse_yandex_track_obj(result[0], canonical_url, track_id)
                        if meta:
                            return meta
            except Exception:
                continue

        # 2. Song.link / Odesli API (direct, without RU proxy).
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as direct_client:
            odesli_meta = await _fetch_yandex_via_odesli(direct_client, canonical_url, track_id)
            if odesli_meta:
                return odesli_meta

        # 3. Yandex Music public web handler (uses trackId:albumId when album is known).
        web_headers = {
            "User-Agent": BROWSER_UA,
            "Accept-Language": "ru-RU,ru;q=0.9",
            "Referer": "https://music.yandex.ru/",
            "X-Retpath-Y": canonical_url,
        }
        try:
            handler_resp = await ya_client.get(
                "https://music.yandex.ru/handlers/track.jsx",
                params={"track": track_param},
                headers=web_headers,
            )
            if handler_resp.status_code == 200:
                track = handler_resp.json().get("track") or {}
                meta = _parse_yandex_track_obj(track, canonical_url, track_id)
                if meta:
                    return meta
        except Exception:
            pass

        # 4. OpenGraph tags on canonical track page (.ru and .com).
        for page_url in (canonical_url, canonical_url.replace("music.yandex.ru", "music.yandex.com")):
            try:
                page_resp = await ya_client.get(page_url, headers=web_headers)
                if page_resp.status_code == 200:
                    meta = _parse_yandex_og_tags(page_resp.text, canonical_url, track_id)
                    if meta:
                        return meta
            except Exception:
                continue

    raise ValueError(
        "Яндекс Музыка заблокировала запрос с зарубежного сервера (гео-ограничение вне РФ/СНГ). "
        "Вставьте ссылку Spotify / YouTube Music / SoundCloud — или просто введите «Исполнитель – Название» прямо в поле поиска."
    )


async def fetch_apple_music_metadata(url: str) -> TrackMetadata:
    parsed = urlparse(url)
    track_id = (parse_qs(parsed.query).get("i") or [""])[0]
    if not track_id:
        m = re.search(r"/song/[^/]+/(\d+)", parsed.path)
        track_id = m.group(1) if m else ""
    if not track_id:
        raise ValueError("Нужна ссылка на конкретный трек Apple Music (с параметром ?i=... или /song/...).")

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get("https://itunes.apple.com/lookup", params={"id": track_id})
        if resp.status_code == 200:
            results = resp.json().get("results") or []
            if results:
                item = results[0]
                artwork = item.get("artworkUrl100", "").replace("100x100bb", "600x600bb")
                duration_ms = item.get("trackTimeMillis")
                return TrackMetadata(
                    service="apple_music",
                    service_label=SERVICE_LABELS["apple_music"],
                    title=item.get("trackName", ""),
                    artist=item.get("artistName", ""),
                    album=item.get("collectionName", ""),
                    duration=round(duration_ms / 1000) if duration_ms else None,
                    cover_url=artwork,
                    source_url=url,
                    track_id=track_id,
                    preview_url=item.get("previewUrl") or "",
                )
    raise ValueError("Не удалось получить данные трека из Apple Music.")


async def fetch_deezer_metadata(url: str) -> TrackMetadata:
    async with httpx.AsyncClient(timeout=15.0, headers={"User-Agent": BROWSER_UA}, follow_redirects=True) as client:
        resolved = await _resolve_redirects(client, url)
        m = re.search(r"/track/(\d+)", resolved)
        if not m:
            raise ValueError("Нужна ссылка на конкретный трек Deezer (deezer.com/track/...).")
        track_id = m.group(1)
        resp = await client.get(f"https://api.deezer.com/track/{track_id}")
        if resp.status_code == 200:
            data = resp.json()
            if data.get("title"):
                contributors = data.get("contributors") or []
                artists = ", ".join(c["name"] for c in contributors if c.get("name"))
                if not artists:
                    artists = (data.get("artist") or {}).get("name", "")
                album = data.get("album") or {}
                cover_url = album.get("cover_xl") or album.get("cover_big") or album.get("cover_medium") or ""
                return TrackMetadata(
                    service="deezer",
                    service_label=SERVICE_LABELS["deezer"],
                    title=data["title"],
                    artist=artists,
                    album=album.get("title", ""),
                    duration=data.get("duration"),
                    cover_url=cover_url,
                    source_url=f"https://www.deezer.com/track/{track_id}",
                    track_id=track_id,
                    preview_url=data.get("preview") or "",
                )
    raise ValueError("Не удалось получить данные трека из Deezer.")


def _pick_best_thumbnail(info: dict[str, Any], service: str) -> str:
    thumb = info.get("thumbnail") or ""
    thumbnails = info.get("thumbnails") or []

    if service == "soundcloud":
        for t in reversed(thumbnails):
            u = t.get("url", "")
            if "t500x500" in u or "original" in u:
                return u
        if thumb:
            return re.sub(r"-(large|t300x300)\.", "-t500x500.", thumb)
        return thumb

    # For YouTube Music, prefer square thumbnails (lh3.googleusercontent.com or equal width/height).
    square_candidates = [
        t
        for t in thumbnails
        if t.get("url") and t.get("width") and t.get("height") and t["width"] == t["height"]
    ]
    if square_candidates:
        return max(square_candidates, key=lambda t: t["width"])["url"]

    for t in reversed(thumbnails):
        u = t.get("url", "")
        if "lh3.googleusercontent.com" in u or "maxresdefault" in u or "sddefault" in u:
            return u
    return thumb


def extract_youtube_video_id(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().replace("www.", "")
    if host == "youtu.be":
        return parsed.path.strip("/").split("/")[0]
    qs_v = (parse_qs(parsed.query).get("v") or [""])[0]
    if qs_v:
        return qs_v
    m = re.search(r"/(?:shorts|embed|live)/([A-Za-z0-9_-]{6,})", parsed.path)
    return m.group(1) if m else ""


async def fetch_youtube_oembed_metadata(url: str, service: str) -> TrackMetadata | None:
    """Fast (~0.3s) metadata lookup via YouTube oEmbed, skipping yt-dlp/Deno during audio inspect."""
    vid = extract_youtube_video_id(url)
    if not vid:
        return None
    canonical = f"https://www.youtube.com/watch?v={vid}"
    try:
        async with httpx.AsyncClient(timeout=8.0, headers={"User-Agent": BROWSER_UA}) as client:
            resp = await client.get("https://www.youtube.com/oembed", params={"url": canonical, "format": "json"})
            if resp.status_code != 200:
                return None
            data = resp.json()
            raw_title = (data.get("title") or "").strip()
            author = clean_artist_name(data.get("author_name") or "")
            if not raw_title:
                return None

            # Pick crisp cover thumbnail (maxres -> sd -> oEmbed thumbnail)
            cover_url = data.get("thumbnail_url") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
            for variant in ("maxresdefault.jpg", "sddefault.jpg"):
                candidate = f"https://i.ytimg.com/vi/{vid}/{variant}"
                head = await client.head(candidate)
                if head.status_code == 200:
                    cover_url = candidate
                    break

            if service == "youtube":
                artist, title = split_artist_title(raw_title, fallback_artist=author)
            else:
                artist, title = author, clean_track_title(raw_title)

            return TrackMetadata(
                service=service,
                service_label=SERVICE_LABELS.get(service, "YouTube"),
                title=title,
                artist=artist,
                album="",
                duration=None,
                cover_url=cover_url,
                source_url=canonical,
                track_id=vid,
            )
    except Exception:
        return None


def _extract_ytdlp_audio_sync(url: str, service: str) -> TrackMetadata:
    info = _extract_info_with_client_fallback(url)
    if "entries" in info and info["entries"]:
        info = info["entries"][0]

    raw_title = info.get("track") or info.get("title") or ""
    artists_list = info.get("artists")
    if isinstance(artists_list, list) and artists_list:
        explicit_artist = ", ".join(clean_artist_name(str(a)) for a in artists_list if a)
    else:
        explicit_artist = clean_artist_name(str(info.get("artist") or info.get("creator") or ""))

    uploader = clean_artist_name(str(info.get("uploader") or info.get("channel") or ""))

    if info.get("track") and explicit_artist:
        artist, title = explicit_artist, str(info["track"]).strip()
    elif service in ("soundcloud", "youtube", "other"):
        artist, title = split_artist_title(raw_title, fallback_artist=explicit_artist or uploader)
    else:
        artist = explicit_artist or uploader
        title = clean_track_title(raw_title)

    return TrackMetadata(
        service=service,
        service_label=SERVICE_LABELS.get(service, "Audio"),
        title=title,
        artist=artist,
        album=str(info.get("album") or "").strip(),
        duration=int(info["duration"]) if info.get("duration") else None,
        cover_url=_pick_best_thumbnail(info, service),
        source_url=info.get("webpage_url") or url,
        track_id=str(info.get("id") or ""),
    )


def _canonical_soundcloud_url(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host == "m.soundcloud.com":
        host = "soundcloud.com"
    path = parsed.path.rstrip("/")
    return f"https://{host}{path}" if host and path else url.split("?")[0]


async def _fetch_soundcloud_fallback_metadata(url: str) -> TrackMetadata | None:
    """Resolve SoundCloud Go+ (DRM-protected) track metadata via oEmbed, Odesli, or OG tags."""
    canonical = _canonical_soundcloud_url(url)
    async with httpx.AsyncClient(timeout=12.0, headers={"User-Agent": BROWSER_UA}, follow_redirects=True) as client:
        # 1. SoundCloud public oEmbed (works on Go+ DRM tracks with zero auth).
        try:
            resp = await client.get("https://soundcloud.com/oembed", params={"format": "json", "url": canonical})
            if resp.status_code == 200:
                data = resp.json()
                raw_title = (data.get("title") or "").strip()
                author = clean_artist_name(data.get("author_name") or "")
                if raw_title:
                    # SoundCloud oEmbed formats title as "<Track> by <Author>"
                    if author and raw_title.lower().endswith(f" by {author.lower()}"):
                        raw_title = raw_title[: -(len(author) + 4)].strip()
                    artist, title = split_artist_title(raw_title, fallback_artist=author)
                    thumb = (data.get("thumbnail_url") or "").strip()
                    if thumb:
                        thumb = re.sub(r"-(large|t300x300)\.", "-t500x500.", thumb)
                    return TrackMetadata(
                        service="soundcloud_drm",
                        service_label=SERVICE_LABELS["soundcloud"],
                        title=title or raw_title,
                        artist=artist,
                        album="",
                        duration=None,
                        cover_url=thumb,
                        source_url=canonical,
                    )
        except Exception:
            pass

        # 2. Song.link / Odesli lookup.
        try:
            resp = await client.get("https://api.song.link/v1-alpha.1/links", params={"url": canonical})
            if resp.status_code == 200:
                data = resp.json()
                entities = data.get("entitiesByUniqueId") or {}
                keys = [data.get("entityUniqueId") or ""]
                for prefix in ("SOUNDCLOUD_SONG::", "SPOTIFY_SONG::", "APPLE_MUSIC_SONG::", "YOUTUBE_VIDEO::"):
                    keys.extend(k for k in entities if k.startswith(prefix))
                for key in keys:
                    ent = entities.get(key)
                    if ent and ent.get("title"):
                        return TrackMetadata(
                            service="soundcloud_drm",
                            service_label=SERVICE_LABELS["soundcloud"],
                            title=(ent.get("title") or "").strip(),
                            artist=(ent.get("artistName") or "").strip(),
                            album="",
                            duration=None,
                            cover_url=(ent.get("thumbnailUrl") or "").strip(),
                            source_url=canonical,
                        )
        except Exception:
            pass

        # 3. HTML OpenGraph meta tags fallback.
        try:
            page = await client.get(canonical)
            if page.status_code == 200:
                og_title = _extract_meta_tag(page.text, "og:title")
                og_image = _extract_meta_tag(page.text, "og:image")
                if og_title:
                    cleaned = re.sub(r"^Stream\s+", "", og_title, flags=re.IGNORECASE)
                    cleaned = re.sub(r"\s*\|\s*Listen online.*$", "", cleaned, flags=re.IGNORECASE).strip()
                    m_by = re.match(r"^(.+?)\s+by\s+(.+)$", cleaned, flags=re.IGNORECASE)
                    if m_by:
                        artist, title = split_artist_title(m_by.group(1).strip(), fallback_artist=m_by.group(2).strip())
                    else:
                        artist, title = split_artist_title(cleaned)
                    if title:
                        return TrackMetadata(
                            service="soundcloud_drm",
                            service_label=SERVICE_LABELS["soundcloud"],
                            title=title,
                            artist=artist,
                            album="",
                            duration=None,
                            cover_url=og_image,
                            source_url=canonical,
                        )
        except Exception:
            pass

    return None


async def fetch_soundcloud_metadata(url: str) -> TrackMetadata:
    try:
        return await asyncio.to_thread(_extract_ytdlp_audio_sync, url, "soundcloud")
    except Exception as exc:
        fallback = await _fetch_soundcloud_fallback_metadata(url)
        if fallback is not None:
            return fallback
        if "drm" in str(exc).lower():
            raise ValueError(
                "Этот трек защищён DRM (SoundCloud Go+), и не удалось получить его данные. "
                "Введите «Исполнитель – Название» прямо в поле поиска."
            ) from exc
        raise


def is_collection_url(url: str, service: str) -> str | None:
    """Detect whether a URL points to a public album or playlist rather than a single track."""
    parsed = urlparse(url)
    path = parsed.path or ""
    qs = parse_qs(parsed.query)

    if service == "spotify":
        if re.search(r"/album/[A-Za-z0-9]+", path):
            return "album"
        if re.search(r"/playlist/[A-Za-z0-9]+", path):
            return "playlist"
    elif service == "yandex":
        if re.search(r"/album/\d+", path) and not re.search(r"/track/\d+", path):
            return "album"
        if re.search(r"/users/[^/]+/playlists/\d+", path) or re.search(r"/playlists/[A-Za-z0-9._-]+", path):
            return "playlist"
    elif service in ("youtube", "youtube_music"):
        if path.rstrip("/") == "/playlist" and qs.get("list") and not qs.get("v"):
            return "playlist"
        if re.search(r"/browse/MPREb_", path):
            return "album"
        if re.search(r"/browse/VL", path):
            return "playlist"
    elif service == "soundcloud":
        if "/sets/" in path:
            return "playlist"
    elif service == "deezer":
        if re.search(r"/album/\d+", path):
            return "album"
        if re.search(r"/playlist/\d+", path):
            return "playlist"
    elif service == "apple_music":
        if "/album/" in path and not qs.get("i"):
            return "album"
    return None


def _parse_spotify_embed_collection(
    payload: dict[str, Any], collection_type: str, canonical_url: str
) -> CollectionMetadata | None:
    entity = (
        payload.get("props", {})
        .get("pageProps", {})
        .get("state", {})
        .get("data", {})
        .get("entity", {})
    )
    raw_tracks = entity.get("trackList") or []
    if not raw_tracks:
        return None

    col_title = (entity.get("name") or entity.get("title") or "").strip() or "Spotify"
    col_sub = (entity.get("subtitle") or "").replace("\xa0", " ").strip()
    images = (
        entity.get("visualIdentity", {}).get("image")
        or entity.get("coverArt", {}).get("sources")
        or []
    )
    cover_url = ""
    if images:
        best = max(images, key=lambda item: item.get("maxWidth") or item.get("width") or 0)
        cover_url = best.get("url", "")

    tracks: list[TrackMetadata] = []
    for item in raw_tracks[:MAX_PLAYLIST_TRACKS]:
        title = (item.get("title") or item.get("name") or "").strip()
        if not title:
            continue
        artist = (item.get("subtitle") or col_sub or "").replace("\xa0", " ").strip()
        uri = str(item.get("uri") or "")
        tid = uri.split(":")[-1] if uri.startswith("spotify:track:") else ""
        src_url = f"https://open.spotify.com/track/{tid}" if tid else canonical_url
        dur_ms = item.get("duration")
        tracks.append(
            TrackMetadata(
                service="spotify",
                service_label=SERVICE_LABELS["spotify"],
                title=title,
                artist=artist,
                album=col_title if collection_type == "album" else "",
                duration=round(dur_ms / 1000) if dur_ms else None,
                # For albums every track shares the album cover; for playlists each track resolves its own cover on download.
                cover_url=cover_url if collection_type == "album" else "",
                source_url=src_url,
                track_id=tid,
            )
        )

    if not tracks:
        return None

    return CollectionMetadata(
        service="spotify",
        service_label=SERVICE_LABELS["spotify"],
        collection_type=collection_type,
        title=col_title,
        subtitle=col_sub,
        cover_url=cover_url,
        source_url=canonical_url,
        total_count=len(raw_tracks),
        truncated=len(raw_tracks) > MAX_PLAYLIST_TRACKS,
        tracks=tracks,
    )


async def fetch_spotify_collection(url: str, collection_type: str) -> CollectionMetadata:
    m = re.search(rf"/{collection_type}/([A-Za-z0-9]+)", url)
    if not m:
        raise ValueError("Не удалось определить ID альбома или плейлиста Spotify.")
    col_id = m.group(1)
    canonical_url = f"https://open.spotify.com/{collection_type}/{col_id}"

    async with httpx.AsyncClient(
        timeout=15.0,
        headers={"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"},
        follow_redirects=True,
    ) as client:
        embed_resp = await client.get(f"https://open.spotify.com/embed/{collection_type}/{col_id}")
        if embed_resp.status_code == 200:
            next_data_match = re.search(
                r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
                embed_resp.text,
                re.DOTALL,
            )
            if next_data_match:
                try:
                    payload = json.loads(next_data_match.group(1))
                    col = _parse_spotify_embed_collection(payload, collection_type, canonical_url)
                    if col:
                        return col
                except Exception:
                    pass

    raise ValueError(
        "Не удалось загрузить треки из Spotify. Убедитесь, что альбом или плейлист открытый (публичный)."
    )


def _parse_yandex_collection_data(
    data: dict[str, Any], collection_type: str, canonical_url: str
) -> CollectionMetadata | None:
    col_title = (data.get("title") or "").strip() or "Яндекс Музыка"
    cover_uri = data.get("coverUri") or data.get("ogImage") or (data.get("cover") or {}).get("uri") or ""
    col_cover = _format_yandex_cover(cover_uri)

    raw_items: list[dict[str, Any]] = []
    subtitle = ""
    if collection_type == "album":
        subtitle = ", ".join(a.get("name", "").strip() for a in (data.get("artists") or []) if a.get("name"))
        for vol in data.get("volumes") or []:
            if isinstance(vol, list):
                raw_items.extend(vol)
    else:
        owner = data.get("owner") or {}
        subtitle = (owner.get("name") or owner.get("login") or "").strip()
        for item in data.get("tracks") or []:
            tr = item.get("track") if isinstance(item, dict) and "track" in item else item
            if isinstance(tr, dict):
                raw_items.append(tr)

    tracks: list[TrackMetadata] = []
    for raw in raw_items[:MAX_PLAYLIST_TRACKS]:
        tid = str(raw.get("id") or "").strip()
        albums = raw.get("albums") or []
        aid = str(albums[0].get("id") or "").strip() if albums else ""
        t_url = (
            f"https://music.yandex.ru/album/{aid}/track/{tid}"
            if aid and tid
            else (f"https://music.yandex.ru/track/{tid}" if tid else canonical_url)
        )
        meta = _parse_yandex_track_obj(raw, t_url, tid)
        if meta:
            if not meta.cover_url:
                meta.cover_url = col_cover
            if not meta.album and collection_type == "album":
                meta.album = col_title
            tracks.append(meta)

    if not tracks:
        return None

    return CollectionMetadata(
        service="yandex",
        service_label=SERVICE_LABELS["yandex"],
        collection_type=collection_type,
        title=col_title,
        subtitle=subtitle,
        cover_url=col_cover,
        source_url=canonical_url,
        total_count=len(raw_items),
        truncated=len(raw_items) > MAX_PLAYLIST_TRACKS,
        tracks=tracks,
    )


async def fetch_yandex_collection(url: str, collection_type: str) -> CollectionMetadata:
    api_headers = {
        "User-Agent": "Yandex-Music-API",
        "X-Yandex-Music-Client": "YandexMusicAndroid/24023621",
        "Accept": "application/json",
        "Accept-Language": "ru",
    }
    token = os.getenv("YANDEX_MUSIC_TOKEN", "").strip()
    if token:
        api_headers["Authorization"] = f"OAuth {token}"

    web_headers = {
        "User-Agent": BROWSER_UA,
        "Accept-Language": "ru-RU,ru;q=0.9",
        "Referer": "https://music.yandex.ru/",
    }

    endpoints: list[tuple[str, dict[str, str], dict[str, str]]] = []
    canonical_url = url.split("?")[0]

    if collection_type == "album":
        m = re.search(r"/album/(\d+)", url)
        if not m:
            raise ValueError("Не удалось определить ID альбома Яндекс Музыки.")
        album_id = m.group(1)
        canonical_url = f"https://music.yandex.ru/album/{album_id}"
        endpoints.append((f"https://api.music.yandex.net/albums/{album_id}/with-tracks", api_headers, {}))
        endpoints.append(("https://music.yandex.ru/handlers/album.jsx", web_headers, {"album": album_id}))
    else:
        m_user = re.search(r"/users/([^/]+)/playlists/(\d+)", url)
        m_uuid = re.search(r"/playlists/([A-Za-z0-9._-]+)", url)
        if m_user:
            owner, kind = m_user.group(1), m_user.group(2)
            canonical_url = f"https://music.yandex.ru/users/{owner}/playlists/{kind}"
            endpoints.append((f"https://api.music.yandex.net/users/{owner}/playlists/{kind}", api_headers, {}))
            endpoints.append(
                ("https://music.yandex.ru/handlers/playlist.jsx", web_headers, {"owner": owner, "kinds": kind})
            )
        elif m_uuid:
            uuid = m_uuid.group(1)
            canonical_url = f"https://music.yandex.ru/playlists/{uuid}"
            endpoints.append((f"https://api.music.yandex.net/playlist/{uuid}", api_headers, {}))
        else:
            raise ValueError("Не удалось определить адрес плейлиста Яндекс Музыки.")

    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, proxy=get_yandex_proxy()) as client:
        for req_url, headers, params in endpoints:
            try:
                resp = await client.get(req_url, headers=headers, params=params)
                if resp.status_code != 200:
                    continue
                body = resp.json()
                data = body.get("result") or body.get("playlist") or body
                if isinstance(data, dict):
                    col = _parse_yandex_collection_data(data, collection_type, canonical_url)
                    if col:
                        return col
            except Exception:
                continue

    raise ValueError(
        "Яндекс Музыка заблокировала загрузку альбома/плейлиста с зарубежного сервера. "
        "Попробуйте ссылку Spotify / YouTube Music / SoundCloud."
    )


async def fetch_deezer_collection(url: str, collection_type: str) -> CollectionMetadata:
    m = re.search(rf"/{collection_type}/(\d+)", url)
    if not m:
        raise ValueError("Не удалось определить ID альбома или плейлиста Deezer.")
    col_id = m.group(1)
    canonical_url = f"https://www.deezer.com/{collection_type}/{col_id}"

    async with httpx.AsyncClient(timeout=15.0, headers={"User-Agent": BROWSER_UA}) as client:
        resp = await client.get(f"https://api.deezer.com/{collection_type}/{col_id}")
        if resp.status_code == 200:
            data = resp.json()
            raw_tracks = (data.get("tracks") or {}).get("data") or []
            col_title = data.get("title") or "Deezer"
            col_cover = data.get("cover_xl") or data.get("picture_xl") or data.get("cover_big") or ""
            subtitle = (data.get("artist") or {}).get("name") or (data.get("creator") or {}).get("name") or ""
            tracks: list[TrackMetadata] = []
            for item in raw_tracks[:MAX_PLAYLIST_TRACKS]:
                title = (item.get("title") or "").strip()
                if not title:
                    continue
                artist = (item.get("artist") or {}).get("name") or subtitle
                t_album = (item.get("album") or {}).get("title") or (col_title if collection_type == "album" else "")
                t_cover = (item.get("album") or {}).get("cover_xl") or col_cover
                tid = str(item.get("id") or "")
                tracks.append(
                    TrackMetadata(
                        service="deezer",
                        service_label=SERVICE_LABELS["deezer"],
                        title=title,
                        artist=artist,
                        album=t_album,
                        duration=item.get("duration"),
                        cover_url=t_cover,
                        source_url=f"https://www.deezer.com/track/{tid}" if tid else canonical_url,
                        track_id=tid,
                        preview_url=item.get("preview") or "",
                    )
                )
            if tracks:
                return CollectionMetadata(
                    service="deezer",
                    service_label=SERVICE_LABELS["deezer"],
                    collection_type=collection_type,
                    title=col_title,
                    subtitle=subtitle,
                    cover_url=col_cover,
                    source_url=canonical_url,
                    total_count=len(raw_tracks),
                    truncated=len(raw_tracks) > MAX_PLAYLIST_TRACKS,
                    tracks=tracks,
                )
    raise ValueError("Не удалось загрузить альбом или плейлист Deezer.")


async def fetch_apple_music_album(url: str) -> CollectionMetadata:
    m = re.search(r"/album/[^/]+/(\d+)", urlparse(url).path)
    if not m:
        raise ValueError("Нужна ссылка на публичный альбом Apple Music.")
    album_id = m.group(1)

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get("https://itunes.apple.com/lookup", params={"id": album_id, "entity": "song"})
        if resp.status_code == 200:
            results = resp.json().get("results") or []
            collection_info = next((r for r in results if r.get("wrapperType") == "collection"), {})
            song_rows = [r for r in results if r.get("wrapperType") == "track"]
            col_title = collection_info.get("collectionName") or "Apple Music"
            col_artist = collection_info.get("artistName") or ""
            col_cover = (collection_info.get("artworkUrl100") or "").replace("100x100bb", "600x600bb")
            tracks: list[TrackMetadata] = []
            for item in song_rows[:MAX_PLAYLIST_TRACKS]:
                title = (item.get("trackName") or "").strip()
                if not title:
                    continue
                dur_ms = item.get("trackTimeMillis")
                tid = str(item.get("trackId") or "")
                tracks.append(
                    TrackMetadata(
                        service="apple_music",
                        service_label=SERVICE_LABELS["apple_music"],
                        title=title,
                        artist=item.get("artistName") or col_artist,
                        album=item.get("collectionName") or col_title,
                        duration=round(dur_ms / 1000) if dur_ms else None,
                        cover_url=(item.get("artworkUrl100") or "").replace("100x100bb", "600x600bb") or col_cover,
                        source_url=item.get("trackViewUrl") or url,
                        track_id=tid,
                        preview_url=item.get("previewUrl") or "",
                    )
                )
            if tracks:
                return CollectionMetadata(
                    service="apple_music",
                    service_label=SERVICE_LABELS["apple_music"],
                    collection_type="album",
                    title=col_title,
                    subtitle=col_artist,
                    cover_url=col_cover,
                    source_url=url,
                    total_count=len(song_rows),
                    truncated=len(song_rows) > MAX_PLAYLIST_TRACKS,
                    tracks=tracks,
                )
    raise ValueError("Не удалось загрузить альбом Apple Music.")


def _extract_ytdlp_collection_sync(url: str, service: str, collection_type: str) -> CollectionMetadata:
    opts = {
        **_yt_dlp_base_opts(["tv_samsung"]),
        "noplaylist": False,
        "extract_flat": "in_playlist",
        "playlistend": MAX_PLAYLIST_TRACKS + 1,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        raise ValueError("Не удалось загрузить плейлист или альбом.")

    raw_entries = [e for e in (info.get("entries") or []) if e]
    if not raw_entries:
        raise ValueError("Плейлист пуст или закрыт приватностью.")

    col_title = (info.get("title") or "").strip() or SERVICE_LABELS.get(service, "Плейлист")
    col_sub = clean_artist_name(str(info.get("uploader") or info.get("channel") or ""))
    col_cover = _pick_best_thumbnail(info, service)
    truncated = len(raw_entries) > MAX_PLAYLIST_TRACKS
    total_count = int(info.get("playlist_count") or len(raw_entries))

    tracks: list[TrackMetadata] = []
    for entry in raw_entries[:MAX_PLAYLIST_TRACKS]:
        raw_title = (entry.get("title") or "").strip()
        if not raw_title or raw_title in ("[Deleted video]", "[Private video]"):
            continue
        eid = str(entry.get("id") or "")
        e_url = entry.get("url") or entry.get("webpage_url") or ""
        if not str(e_url).startswith("http") and service in ("youtube", "youtube_music") and eid:
            e_url = f"https://www.youtube.com/watch?v={eid}"

        uploader = clean_artist_name(str(entry.get("uploader") or entry.get("channel") or col_sub))
        if service in ("soundcloud", "youtube", "other"):
            artist, title = split_artist_title(raw_title, fallback_artist=uploader)
        else:
            artist, title = uploader, clean_track_title(raw_title)

        thumb = _pick_best_thumbnail(entry, service)
        if not thumb and service in ("youtube", "youtube_music") and eid:
            thumb = f"https://i.ytimg.com/vi/{eid}/hqdefault.jpg"

        tracks.append(
            TrackMetadata(
                service=service,
                service_label=SERVICE_LABELS.get(service, "Audio"),
                title=title,
                artist=artist,
                album=col_title if collection_type == "album" else "",
                duration=int(entry["duration"]) if entry.get("duration") else None,
                cover_url=thumb or col_cover,
                source_url=str(e_url or url),
                track_id=eid,
            )
        )

    if not tracks:
        raise ValueError("В плейлисте не найдено доступных треков.")

    return CollectionMetadata(
        service=service,
        service_label=SERVICE_LABELS.get(service, "Audio"),
        collection_type=collection_type,
        title=col_title,
        subtitle=col_sub,
        cover_url=col_cover or tracks[0].cover_url,
        source_url=info.get("webpage_url") or url,
        total_count=max(total_count, len(tracks)),
        truncated=truncated or total_count > MAX_PLAYLIST_TRACKS,
        tracks=tracks,
    )


_SEARCH_STOPWORDS = frozenset({"ft", "feat", "featuring", "prod", "by", "x", "and", "the", "от", "и"})


def _search_tokens(text: str) -> list[str]:
    norm = text.lower().replace("ё", "е")
    tokens = re.findall(r"[0-9a-zа-я]+", norm)
    filtered = [t for t in tokens if t not in _SEARCH_STOPWORDS]
    return filtered or tokens


def _text_match_score(query: str, artist: str, title: str) -> float:
    """Return fraction (0..1) of meaningful query tokens matched in candidate artist + title."""
    q_tokens = _search_tokens(query)
    if not q_tokens:
        return 0.0
    hay_str = f"{artist} {title}".lower().replace("ё", "е")
    hay_tokens = set(_search_tokens(hay_str))
    matched = sum(
        1 for tok in q_tokens if tok in hay_tokens or (len(tok) >= 4 and tok in hay_str)
    )
    return matched / len(q_tokens)


def _dedupe_key(artist: str, title: str, duration: int | None) -> str:
    a = " ".join(_search_tokens(artist))
    t = " ".join(_search_tokens(title))
    dur_bucket = str(round(duration / 10)) if duration else ""
    return f"{a}|{t}|{dur_bucket}"


def _search_soundcloud_track_sync(query: str) -> TrackMetadata | None:
    """Search SoundCloud via yt-dlp scsearch5 (fallback for unreleased/indie demos)."""
    opts = {
        **_yt_dlp_base_opts(),
        "noplaylist": False,
        "extract_flat": "in_playlist",
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"scsearch5:{query}", download=False)
    except Exception:
        return None

    entries = [e for e in (info or {}).get("entries") or [] if isinstance(e, dict)]
    if not entries:
        return None

    scored_entries: list[tuple[float, dict[str, Any]]] = []
    for idx, entry in enumerate(entries):
        raw_title = (entry.get("title") or "").strip()
        if not raw_title:
            continue
        sc_url = entry.get("webpage_url") or entry.get("url") or ""
        if not sc_url.startswith(("http://", "https://")):
            continue
        uploader = clean_artist_name(entry.get("uploader") or entry.get("channel") or "")
        score = _text_match_score(query, uploader, raw_title) - idx * 0.01
        scored_entries.append((score, entry))

    if not scored_entries:
        return None

    scored_entries.sort(key=lambda item: item[0], reverse=True)

    def _entry_to_meta(entry: dict[str, Any], fetch_full_cover: bool = False) -> TrackMetadata:
        sc_url = entry.get("webpage_url") or entry.get("url") or ""
        raw_title = (entry.get("title") or "").strip()
        uploader = clean_artist_name(entry.get("uploader") or entry.get("channel") or "")
        artist, title = split_artist_title(raw_title, fallback_artist=uploader)
        cover = _pick_best_thumbnail(entry, "soundcloud")
        duration = int(entry["duration"]) if entry.get("duration") else None

        if fetch_full_cover and not cover:
            try:
                full = _extract_ytdlp_audio_sync(sc_url, "soundcloud")
                full.service_label = "Поиск · SoundCloud"
                return full
            except Exception:
                pass

        return TrackMetadata(
            service="soundcloud",
            service_label="Поиск · SoundCloud",
            title=title or raw_title or query,
            artist=artist,
            album="",
            duration=duration,
            cover_url=cover,
            source_url=sc_url,
            track_id=str(entry.get("id") or ""),
        )

    best = _entry_to_meta(scored_entries[0][1], fetch_full_cover=True)
    extras = [_entry_to_meta(entry, fetch_full_cover=False).to_dict() for _, entry in scored_entries[1:4]]
    if extras:
        best.alternatives = extras
    return best


async def search_track_by_text(query: str) -> TrackMetadata:
    """Search track metadata, covers & 30s previews by text: Deezer + Apple Music in parallel -> SoundCloud fallback."""
    q = query.strip()[:200]
    if len(q) < 2:
        raise ValueError("Введите ссылку или название трека (например, «Исполнитель – Название»).")

    async def _fetch_deezer(client: httpx.AsyncClient) -> list[TrackMetadata]:
        out: list[TrackMetadata] = []
        try:
            resp = await client.get("https://api.deezer.com/search", params={"q": q, "limit": 6})
            if resp.status_code == 200:
                for item in resp.json().get("data") or []:
                    tid = str(item.get("id") or "")
                    album = item.get("album") or {}
                    cover = album.get("cover_xl") or album.get("cover_big") or album.get("cover_medium") or ""
                    out.append(
                        TrackMetadata(
                            service="deezer",
                            service_label="Поиск · Deezer",
                            title=(item.get("title") or "").strip() or q,
                            artist=((item.get("artist") or {}).get("name") or "").strip(),
                            album=(album.get("title") or "").strip(),
                            duration=item.get("duration"),
                            cover_url=cover,
                            source_url=f"https://www.deezer.com/track/{tid}" if tid else "https://www.deezer.com/",
                            track_id=tid,
                            preview_url=(item.get("preview") or "").strip(),
                        )
                    )
        except Exception:
            pass
        return out

    async def _fetch_itunes(client: httpx.AsyncClient) -> list[TrackMetadata]:
        out: list[TrackMetadata] = []
        try:
            resp = await client.get(
                "https://itunes.apple.com/search",
                params={"term": q, "entity": "song", "limit": 5, "country": "ru"},
            )
            if resp.status_code == 200:
                for item in resp.json().get("results") or []:
                    dur_ms = item.get("trackTimeMillis")
                    artwork = (item.get("artworkUrl100") or "").replace("100x100bb", "600x600bb")
                    out.append(
                        TrackMetadata(
                            service="apple_music",
                            service_label="Поиск · Apple Music",
                            title=(item.get("trackName") or "").strip() or q,
                            artist=(item.get("artistName") or "").strip(),
                            album=(item.get("collectionName") or "").strip(),
                            duration=round(dur_ms / 1000) if dur_ms else None,
                            cover_url=artwork,
                            source_url=item.get("trackViewUrl") or "https://music.apple.com/",
                            track_id=str(item.get("trackId") or ""),
                            preview_url=(item.get("previewUrl") or "").strip(),
                        )
                    )
        except Exception:
            pass
        return out

    async with httpx.AsyncClient(timeout=12.0, headers={"User-Agent": BROWSER_UA}) as client:
        dz_items, am_items = await asyncio.gather(_fetch_deezer(client), _fetch_itunes(client))

    all_candidates: list[tuple[float, int, TrackMetadata]] = []
    source_rank = {"deezer": 2, "apple_music": 1, "soundcloud": 0}

    for idx, cand in enumerate(dz_items):
        score = _text_match_score(q, cand.artist, cand.title)
        all_candidates.append((score, source_rank["deezer"] * 100 - idx, cand))

    for idx, cand in enumerate(am_items):
        score = _text_match_score(q, cand.artist, cand.title)
        all_candidates.append((score, source_rank["apple_music"] * 100 - idx, cand))

    best_catalog_score = max((c[0] for c in all_candidates), default=-1.0)

    # 3. SoundCloud fallback (for unreleased demos / underground tracks missing from official catalogs).
    if best_catalog_score < 0.75:
        sc_meta = await asyncio.to_thread(_search_soundcloud_track_sync, q)
        if sc_meta is not None:
            sc_extras = list(sc_meta.alternatives or [])
            sc_meta.alternatives = []
            sc_score = _text_match_score(q, sc_meta.artist, sc_meta.title)
            # Prefer SoundCloud on tie when official catalogs had no strong match (<0.75).
            all_candidates.append((sc_score, 300, sc_meta))
            for idx, extra in enumerate(sc_extras):
                em = TrackMetadata(
                    service=extra.get("service") or "soundcloud",
                    service_label=extra.get("service_label") or "Поиск · SoundCloud",
                    title=extra.get("title") or "",
                    artist=extra.get("artist") or "",
                    album=extra.get("album") or "",
                    duration=extra.get("duration"),
                    cover_url=extra.get("cover_url") or "",
                    source_url=extra.get("source_url") or "",
                    track_id=extra.get("track_id") or "",
                    preview_url=extra.get("preview_url") or "",
                )
                if em.title and em.source_url:
                    e_score = _text_match_score(q, em.artist, em.title)
                    all_candidates.append((e_score, 250 - idx, em))

    if not all_candidates:
        raise ValueError(f"По запросу «{q}» трек не найден. Попробуйте уточнить исполнителя и название.")

    # Rank by relevance score, then preview availability, then source priority.
    all_candidates.sort(
        key=lambda item: (
            round(item[0], 3),
            1 if item[2].preview_url else 0,
            1 if item[2].cover_url else 0,
            item[1],
        ),
        reverse=True,
    )

    deduped: list[TrackMetadata] = []
    seen_keys: set[str] = set()
    seen_urls: set[str] = set()
    for _, _, cand in all_candidates:
        key = _dedupe_key(cand.artist, cand.title, cand.duration)
        if key in seen_keys or (cand.source_url and cand.source_url in seen_urls):
            continue
        seen_keys.add(key)
        if cand.source_url:
            seen_urls.add(cand.source_url)
        deduped.append(cand)
        if len(deduped) >= 6:
            break

    best = deduped[0]
    if len(deduped) > 1:
        best.alternatives = [item.to_dict() for item in deduped[1:]]
    return best


_PREVIEW_LOOKUP_CACHE: dict[str, tuple[float, str]] = {}
_PREVIEW_LOOKUP_TTL_SEC = 1800.0
_PREVIEW_LOOKUP_MAX = 256


async def lookup_catalog_preview_url(artist: str, title: str) -> str:
    """Fast parallel Deezer + iTunes lookup for a 30s audio preview URL matching artist & title."""
    clean_artist = artist.strip()
    clean_title = title.strip()
    q = f"{clean_artist} {clean_title}".strip()[:180]
    if len(q) < 2:
        return ""

    cache_key = q.lower()
    now = time.monotonic()
    cached = _PREVIEW_LOOKUP_CACHE.get(cache_key)
    if cached and now < cached[0]:
        return cached[1]

    artist_tokens = set(_search_tokens(clean_artist)) if clean_artist else set()

    def _is_good_match(cand_artist: str, cand_title: str) -> float:
        score = _text_match_score(q, cand_artist, cand_title)
        if score < 0.72:
            return -1.0
        if artist_tokens:
            hay_artist = f"{cand_artist} {cand_title}".lower().replace("ё", "е")
            hay_tokens = set(_search_tokens(hay_artist))
            if not any(t in hay_tokens or (len(t) >= 4 and t in hay_artist) for t in artist_tokens):
                return -1.0
        return score

    async def _dz(client: httpx.AsyncClient) -> list[tuple[float, str]]:
        out: list[tuple[float, str]] = []
        try:
            resp = await client.get("https://api.deezer.com/search", params={"q": q, "limit": 4})
            if resp.status_code == 200:
                for item in resp.json().get("data") or []:
                    prev = (item.get("preview") or "").strip()
                    if not prev or not is_safe_preview_url(prev):
                        continue
                    sc = _is_good_match(
                        ((item.get("artist") or {}).get("name") or "").strip(),
                        (item.get("title") or "").strip(),
                    )
                    if sc >= 0:
                        out.append((sc + 0.02, prev))
        except Exception:
            pass
        return out

    async def _am(client: httpx.AsyncClient) -> list[tuple[float, str]]:
        out: list[tuple[float, str]] = []
        try:
            resp = await client.get(
                "https://itunes.apple.com/search",
                params={"term": q, "entity": "song", "limit": 4, "country": "ru"},
            )
            if resp.status_code == 200:
                for item in resp.json().get("results") or []:
                    prev = (item.get("previewUrl") or "").strip()
                    if not prev or not is_safe_preview_url(prev):
                        continue
                    sc = _is_good_match(
                        (item.get("artistName") or "").strip(),
                        (item.get("trackName") or "").strip(),
                    )
                    if sc >= 0:
                        out.append((sc, prev))
        except Exception:
            pass
        return out

    async with httpx.AsyncClient(timeout=6.0, headers={"User-Agent": BROWSER_UA}) as client:
        dz_hits, am_hits = await asyncio.gather(_dz(client), _am(client))

    hits = dz_hits + am_hits
    best_url = max(hits, key=lambda h: h[0])[1] if hits else ""

    if len(_PREVIEW_LOOKUP_CACHE) >= _PREVIEW_LOOKUP_MAX:
        oldest_key = min(_PREVIEW_LOOKUP_CACHE, key=lambda k: _PREVIEW_LOOKUP_CACHE[k][0])
        _PREVIEW_LOOKUP_CACHE.pop(oldest_key, None)
    _PREVIEW_LOOKUP_CACHE[cache_key] = (now + _PREVIEW_LOOKUP_TTL_SEC, best_url)
    return best_url


async def inspect_audio_url(raw_url: str) -> TrackMetadata | CollectionMetadata:
    stripped = raw_url.strip()
    if stripped and not stripped.startswith(("http://", "https://", "-")) and "://" not in stripped:
        return await search_track_by_text(stripped)

    url = validate_url(raw_url)
    service = detect_service(url)

    # Resolve shortlinks first so album/playlist links behind spotify.link / deezer.page.link are detected properly.
    host = (urlparse(url).hostname or "").lower()
    if host in ("spotify.link", "spoti.fi", "deezer.page.link", "link.deezer.com", "on.soundcloud.com"):
        async with httpx.AsyncClient(timeout=12.0, headers={"User-Agent": BROWSER_UA}, follow_redirects=True) as client:
            url = await _resolve_redirects(client, url)
        service = detect_service(url)

    col_type = is_collection_url(url, service)
    if col_type:
        if service == "spotify":
            return await fetch_spotify_collection(url, col_type)
        if service == "yandex":
            return await fetch_yandex_collection(url, col_type)
        if service == "deezer":
            return await fetch_deezer_collection(url, col_type)
        if service == "apple_music":
            return await fetch_apple_music_album(url)
        return await asyncio.to_thread(_extract_ytdlp_collection_sync, url, service, col_type)

    if service == "spotify":
        return await fetch_spotify_metadata(url)
    if service == "yandex":
        return await fetch_yandex_metadata(url)
    if service == "apple_music":
        return await fetch_apple_music_metadata(url)
    if service == "deezer":
        return await fetch_deezer_metadata(url)
    if service == "soundcloud":
        return await fetch_soundcloud_metadata(url)
    if service in ("youtube_music", "youtube"):
        fast_meta = await fetch_youtube_oembed_metadata(url, service)
        if fast_meta:
            return fast_meta

    return await asyncio.to_thread(_extract_ytdlp_audio_sync, url, service)


def _classify_video_tier(fmt: dict[str, Any]) -> int | None:
    """Map a YouTube video format to its standard tier (360..2160) across 16:9, 21:9 ultrawide, and 9:16 Shorts."""
    valid_tiers = [t for t, _ in VIDEO_QUALITY_TIERS]

    # 1. Trust YouTube's own format_note when present (e.g. "2160p", "2160p60", "1440p HDR").
    note = str(fmt.get("format_note") or "")
    m = re.match(r"^(\d{3,4})p", note.strip(), re.IGNORECASE)
    if m:
        noted = int(m.group(1))
        for tier in valid_tiers:
            if abs(noted - tier) <= 20:
                return tier

    h = fmt.get("height") or 0
    w = fmt.get("width") or 0
    if not h and not w:
        return None

    # 2. Match by short side (16:9, 9:16, 4:3, 1:1) and long side (21:9 ultrawide); take the higher canonical tier.
    short_side = min(w, h) if (w and h) else (h or w)
    long_side = max(w, h)

    matched: list[int] = []
    for tier in valid_tiers:
        if abs(short_side - tier) <= 25:
            matched.append(tier)
            break
    for min_long, tier in ((3600, 2160), (2400, 1440), (1800, 1080), (1200, 720), (800, 480), (600, 360)):
        if long_side >= min_long:
            matched.append(tier)
            break
    return max(matched) if matched else None


def _extract_youtube_video_sync(url: str, service: str = "") -> dict[str, Any]:
    resolved_service = service or detect_service(url)
    info = _extract_info_with_client_fallback(url)
    if "entries" in info and info["entries"]:
        info = info["entries"][0]

    canonical_url = info.get("webpage_url") or url
    if resolved_service == "other":
        resolved_service = detect_service(canonical_url)
    if resolved_service == "youtube_music":
        resolved_service = "youtube"

    formats = info.get("formats") or []
    best_audio_size = 0
    for f in formats:
        if f.get("vcodec") == "none" and f.get("acodec") != "none":
            sz = f.get("filesize") or f.get("filesize_approx") or 0
            if sz > best_audio_size:
                best_audio_size = sz

    tier_sizes: dict[int, tuple[int, bool]] = {}  # tier -> (size_bytes, has_embedded_audio)
    for f in formats:
        vcodec = f.get("vcodec")
        if vcodec == "none":
            continue
        if not vcodec and not (f.get("height") or f.get("width")):
            continue
        tier = _classify_video_tier(f)
        if not tier:
            continue
        sz = f.get("filesize") or f.get("filesize_approx") or 0
        has_audio = bool(f.get("acodec") and f.get("acodec") != "none")
        prev = tier_sizes.get(tier)
        if prev is None or (sz and sz > prev[0]):
            tier_sizes[tier] = (sz, has_audio)

    available_qualities: list[dict[str, Any]] = []
    for tier_height, label in VIDEO_QUALITY_TIERS:
        if tier_height in tier_sizes:
            v_sz, has_audio = tier_sizes[tier_height]
            est_bytes = (v_sz + (0 if has_audio else best_audio_size)) if v_sz else None
            available_qualities.append(
                {
                    "height": tier_height,
                    "label": label,
                    "est_size_mb": round(est_bytes / (1024 * 1024), 1) if est_bytes else None,
                }
            )

    if not available_qualities:
        single_h = info.get("height")
        single_sz = info.get("filesize") or info.get("filesize_approx") or 0
        single_tier = _classify_video_tier(info) if single_h else None
        if single_tier:
            lbl = dict(VIDEO_QUALITY_TIERS).get(single_tier, f"{single_tier}p")
            available_qualities = [
                {
                    "height": single_tier,
                    "label": lbl,
                    "est_size_mb": round(single_sz / (1024 * 1024), 1) if single_sz else None,
                }
            ]
        else:
            available_qualities = [
                {"height": 1080, "label": "Full HD · 1080p", "est_size_mb": None},
                {"height": 720, "label": "HD · 720p", "est_size_mb": None},
            ]

    heights = [q["height"] for q in available_qualities]
    default_quality = 1080 if 1080 in heights else min(heights, key=lambda h: abs(h - 1080))

    max_video_duration = int(os.getenv("MAX_VIDEO_DURATION_SEC", "7200"))
    max_video_size_mb = int(os.getenv("MAX_VIDEO_SIZE_MB", "1500"))
    service_label = SERVICE_LABELS.get(resolved_service, "Видео")

    return {
        "service": resolved_service,
        "service_label": service_label,
        "title": info.get("title") or f"{service_label} Video",
        "channel": info.get("channel") or info.get("uploader") or info.get("creator") or "",
        "duration": int(info["duration"]) if info.get("duration") else None,
        "is_live": bool(info.get("is_live")),
        "thumbnail": info.get("thumbnail") or "",
        "source_url": canonical_url,
        "qualities": available_qualities,
        "default_quality": default_quality,
        "supports_subtitles": resolved_service in ("youtube", "youtube_music"),
        "max_video_duration_sec": max_video_duration,
        "max_video_size_mb": max_video_size_mb,
    }


async def inspect_video_url(raw_url: str) -> dict[str, Any]:
    url = validate_url(raw_url)
    service = detect_service(url)
    if service not in VIDEO_SUPPORTED_SERVICES:
        raise ValueError(
            "Для скачивания MP4 вставьте ссылку на YouTube, TikTok, Instagram Reels, X/Twitter, Reddit, Pinterest, Twitch или VK Видео."
        )
    return await asyncio.to_thread(_extract_youtube_video_sync, url, service)
