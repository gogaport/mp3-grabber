from __future__ import annotations

import re
from typing import Any

import httpx

LRCLIB_USER_AGENT = "MP3-Grabber/1.2 (https://grabber.gogaportwine.online)"
LRC_LINE_TS_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
LRC_META_TAG_RE = re.compile(r"^\[[a-zA-Z]+:.*\]$")


def parse_lrc_timestamps(lrc_text: str) -> list[tuple[str, int]]:
    """Parse LRC text into a chronologically sorted list of (line_text, timestamp_ms) for ID3 SYLT."""
    if not lrc_text or not lrc_text.strip():
        return []

    entries: list[tuple[int, int, str]] = []
    order = 0
    for raw_line in lrc_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        matches = list(LRC_LINE_TS_RE.finditer(line))
        if not matches:
            continue
        text = LRC_LINE_TS_RE.sub("", line).strip()
        # Keep instrumental / blank timing cues only if text is non-empty so players stay clean.
        if not text:
            continue
        for m in matches:
            mins = int(m.group(1))
            secs = int(m.group(2))
            frac = m.group(3) or "0"
            if len(frac) == 1:
                ms = int(frac) * 100
            elif len(frac) == 2:
                ms = int(frac) * 10
            else:
                ms = int(frac[:3])
            ts_ms = (mins * 60 + secs) * 1000 + ms
            entries.append((ts_ms, order, text))
            order += 1

    entries.sort(key=lambda item: (item[0], item[1]))
    return [(text, ts_ms) for ts_ms, _, text in entries]


def has_lrc_timestamps(text: str) -> bool:
    return bool(text and LRC_LINE_TS_RE.search(text))


def lrc_to_plain(lrc_text: str) -> str:
    """Strip LRC timestamps and metadata tags to produce clean plain lyrics."""
    if not lrc_text:
        return ""
    lines: list[str] = []
    for raw_line in lrc_text.splitlines():
        line = raw_line.strip()
        if not line:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        if LRC_META_TAG_RE.match(line) and not LRC_LINE_TS_RE.search(line):
            continue
        cleaned = LRC_LINE_TS_RE.sub("", line).strip()
        if cleaned:
            lines.append(cleaned)
    return "\n".join(lines).strip()


def _pick_best_lrclib_match(
    candidates: list[dict[str, Any]],
    artist: str,
    title: str,
    duration: int | None,
) -> dict[str, Any] | None:
    if not candidates:
        return None

    artist_low = artist.lower().strip()
    title_low = title.lower().strip()

    def _score(item: dict[str, Any]) -> tuple[int, float]:
        synced = (item.get("syncedLyrics") or "").strip()
        plain = (item.get("plainLyrics") or "").strip()
        if not synced and not plain:
            return (-10, -1000.0)
        score = 0.0
        item_title = (item.get("trackName") or "").lower().strip()
        item_artist = (item.get("artistName") or "").lower().strip()
        if title_low and title_low == item_title:
            score += 40.0
        elif title_low and (title_low in item_title or item_title in title_low):
            score += 20.0
        if artist_low and artist_low == item_artist:
            score += 35.0
        elif artist_low and (artist_low in item_artist or item_artist in artist_low):
            score += 18.0
        if synced:
            score += 15.0
        item_dur = item.get("duration")
        if duration and item_dur:
            diff = abs(float(item_dur) - float(duration))
            if diff <= 3:
                score += 20.0
            elif diff <= 10:
                score += 10.0
            elif diff > 30:
                score -= 25.0
        return (1 if synced else 0, score)

    best = max(candidates, key=_score)
    if _score(best)[0] < 0:
        return None
    return best


def _format_lrclib_result(data: dict[str, Any], artist: str, title: str) -> dict[str, Any]:
    synced = (data.get("syncedLyrics") or "").strip()
    plain = (data.get("plainLyrics") or "").strip()
    if synced and not plain:
        plain = lrc_to_plain(synced)
    found = bool(plain or synced)
    return {
        "found": found,
        "plain_lyrics": plain,
        "synced_lyrics": synced,
        "instrumental": bool(data.get("instrumental")),
        "track_name": (data.get("trackName") or title or "").strip(),
        "artist_name": (data.get("artistName") or artist or "").strip(),
        "album_name": (data.get("albumName") or "").strip(),
        "source": "lrclib" if found else "",
    }


async def fetch_lyrics(
    artist: str,
    title: str,
    album: str = "",
    duration: int | None = None,
    timeout: float = 4.5,
) -> dict[str, Any]:
    """Fetch plain & synced (LRC) lyrics from LRCLIB with short timeout and graceful failure."""
    clean_artist = (artist or "").strip()[:200]
    clean_title = (title or "").strip()[:200]
    clean_album = (album or "").strip()[:200]
    empty = {
        "found": False,
        "plain_lyrics": "",
        "synced_lyrics": "",
        "instrumental": False,
        "track_name": clean_title,
        "artist_name": clean_artist,
        "album_name": clean_album,
        "source": "",
    }
    if not clean_title and not clean_artist:
        return empty

    headers = {"User-Agent": LRCLIB_USER_AGENT, "Accept": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=timeout, headers=headers, follow_redirects=True) as client:
            # 1. Exact lookup via /api/get when both artist and title are known.
            if clean_artist and clean_title:
                params: dict[str, Any] = {
                    "artist_name": clean_artist,
                    "track_name": clean_title,
                }
                if clean_album:
                    params["album_name"] = clean_album
                if duration and duration > 0:
                    params["duration"] = int(duration)
                try:
                    resp = await client.get("https://lrclib.net/api/get", params=params)
                    if resp.status_code == 200:
                        data = resp.json()
                        if isinstance(data, dict):
                            res = _format_lrclib_result(data, clean_artist, clean_title)
                            if res["found"]:
                                return res
                except Exception:
                    pass

            # 2. Fallback via /api/search.
            search_params: dict[str, str] = {}
            if clean_title and clean_artist:
                search_params["track_name"] = clean_title
                search_params["artist_name"] = clean_artist
            else:
                search_params["q"] = f"{clean_artist} {clean_title}".strip()

            resp = await client.get("https://lrclib.net/api/search", params=search_params)
            if resp.status_code == 200:
                items = resp.json()
                if isinstance(items, list) and items:
                    best = _pick_best_lrclib_match(items, clean_artist, clean_title, duration)
                    if best:
                        return _format_lrclib_result(best, clean_artist, clean_title)

            # 3. Broad query fallback if artist/track split was imperfect (e.g. featured artists).
            if clean_artist and clean_title:
                primary_artist = re.split(r"[,&;/]|(?:\s+(?:feat\.?|ft\.?)\s+)", clean_artist, maxsplit=1, flags=re.I)[0].strip()
                if primary_artist and primary_artist.lower() != clean_artist.lower():
                    resp2 = await client.get(
                        "https://lrclib.net/api/search",
                        params={"q": f"{primary_artist} {clean_title}"},
                    )
                    if resp2.status_code == 200:
                        items2 = resp2.json()
                        if isinstance(items2, list) and items2:
                            best2 = _pick_best_lrclib_match(items2, primary_artist, clean_title, duration)
                            if best2:
                                return _format_lrclib_result(best2, clean_artist, clean_title)
    except Exception:
        return empty

    return empty
