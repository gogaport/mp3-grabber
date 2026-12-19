from __future__ import annotations

import asyncio
import os
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import quote, quote_plus, urlparse

import httpx
import yt_dlp

from app.services import BROWSER_UA

MOVIE_CACHE_TTL_SEC = 900.0
MOVIE_CACHE_MAX_ITEMS = 256
HTTP_TIMEOUT_SEC = 8.0

_SEARCH_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_WATCH_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}

YEAR_SUFFIX_RE = re.compile(r"(?:\s*[\(\[]?\b((?:19|20)\d{2})\b[\)\]]?)\s*$")
CYRILLIC_RE = re.compile(r"[а-яёА-ЯЁ]")
TOKEN_RE = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)

NON_MOVIE_RE = re.compile(
    r"(?:^|[\s\-–—:|/(\[,«\"])"
    r"(?:трейлер|тизер|trailer|teaser|обзор|разбор|реакция|reaction|саундтрек|soundtrack|"
    r"ost|отрывок|фрагмент|сцена|момент|shorts|интервью|подкаст|рецензия|пересказ|"
    r"концовка|объяснение|теория|подборка|киноляпы|пасхалки|прохождение|gameplay|"
    r"кавер|cover|клип|ремикс|remix|аудиокнига|audiobook|спектакль|тиктоки?|"
    r"краткий\s+пересказ|за\s+\d+\s+минут|топ\s*\d+)"
    r"(?=$|[\s\-–—:|/)\],»\"!?\.])",
    re.IGNORECASE,
)

STOP_WORDS = {
    "the",
    "a",
    "an",
    "of",
    "in",
    "on",
    "at",
    "to",
    "and",
    "or",
    "for",
    "и",
    "в",
    "во",
    "на",
    "с",
    "со",
    "по",
    "о",
    "об",
    "от",
    "до",
    "из",
    "к",
    "у",
    "за",
    "над",
    "под",
    "не",
    "ни",
    "фильм",
    "кино",
    "сериал",
    "смотреть",
    "онлайн",
    "бесплатно",
    "полностью",
    "hd",
    "4k",
    "1080p",
    "720p",
}

OFFICIAL_CHANNEL_MARKERS = (
    "мосфильм",
    "mosfilm",
    "ленфильм",
    "lenfilm",
    "киностудия им. горького",
    "киностудия горького",
    "gorky film",
    "одесская киностудия",
    "беларусьфильм",
    "союзмультфильм",
    "гостелерадиофонд",
    "rvision",
    "star media",
    "кинокомпания ств",
    "ctb film",
    "централ партнершип",
    "central partnership",
    "кинопоиск",
    "kinopoisk",
    "телеканал стс",
    "стс",
    "тнт",
    "тв-3",
    "нтв",
    "россия 1",
    "первый канал",
    "вгтрк",
    "марс медиа",
    "базелевс",
    "bazelevs",
    "youtube movies",
    "youtube фильмы",
    "russian film hub",
    "soviet movies",
    "ivi",
    "иви",
    "okko",
    "wink",
    "premier",
    "start",
    "kion",
)

TMDB_PROVIDER_RU_NAMES = {
    "Kinopoisk": "Кинопоиск",
    "Ivi": "Иви",
    "Okko": "Okko",
    "Wink": "Wink",
    "More TV": "More.tv",
    "Premier": "PREMIER",
    "START": "START",
    "KION": "KION",
    "Amediateka": "Амедиатека",
    "YouTube": "YouTube",
    "YouTube Free": "YouTube (бесплатно)",
    "Plex": "Plex",
    "Pluto TV": "Pluto TV",
    "Tubi TV": "Tubi",
    "Rakuten TV": "Rakuten TV",
}

TMDB_GENRE_RU_MAP = {
    28: "боевик",
    12: "приключения",
    16: "мультфильм",
    35: "комедия",
    80: "криминал",
    99: "документальный",
    18: "драма",
    10751: "семейный",
    14: "фэнтези",
    36: "история",
    27: "ужасы",
    10402: "музыка",
    9648: "детектив",
    10749: "мелодрама",
    878: "фантастика",
    10770: "телефильм",
    53: "триллер",
    10752: "военный",
    37: "вестерн",
    10759: "боевик и приключения",
    10765: "фантастика и фэнтези",
}

ACCESS_LABELS = {
    "free": "Бесплатно",
    "ads": "Бесплатно с рекламой",
    "subscription": "По подписке",
    "catalog": "Проверить в каталоге",
}


@dataclass
class MovieCandidate:
    id: str
    title: str
    original_title: str = ""
    year: int | None = None
    media_type: str = "movie"  # "movie" | "tv"
    overview: str = ""
    poster_url: str = ""
    rating: float | None = None
    genres: list[str] = field(default_factory=list)
    duration_min: int | None = None
    tmdb_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class WatchOption:
    platform: str
    title: str
    url: str
    access: str  # "free" | "ads" | "subscription" | "catalog"
    access_label: str
    quality: str = ""
    language: str = "Русский"
    channel: str = ""
    is_official: bool = False
    duration_sec: int | None = None
    views: int | None = None
    score: int = 0
    reason: str = ""
    badge: str = ""
    region: str = "RU"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def clear_movie_caches() -> None:
    _SEARCH_CACHE.clear()
    _WATCH_CACHE.clear()


def _cache_get(cache: dict[str, tuple[float, dict[str, Any]]], key: str) -> dict[str, Any] | None:
    hit = cache.get(key)
    if not hit:
        return None
    expires_at, data = hit
    if time.monotonic() > expires_at:
        cache.pop(key, None)
        return None
    return data


def _cache_set(cache: dict[str, tuple[float, dict[str, Any]]], key: str, data: dict[str, Any]) -> None:
    now = time.monotonic()
    if len(cache) >= MOVIE_CACHE_MAX_ITEMS:
        for k in list(cache.keys()):
            if cache[k][0] <= now:
                cache.pop(k, None)
        while len(cache) >= MOVIE_CACHE_MAX_ITEMS:
            cache.pop(next(iter(cache)))
    cache[key] = (now + MOVIE_CACHE_TTL_SEC, data)


def _normalize_text(text: str) -> str:
    lowered = (text or "").lower().replace("ё", "е")
    return " ".join(TOKEN_RE.findall(lowered))


def _significant_tokens(text: str) -> list[str]:
    norm = _normalize_text(text)
    tokens = [t for t in norm.split() if len(t) >= 2 and t not in STOP_WORDS]
    if not tokens:
        tokens = [t for t in norm.split() if t]
    return tokens


def _has_cyrillic(text: str) -> bool:
    return bool(CYRILLIC_RE.search(text or ""))


def _is_safe_http_url(url: str) -> bool:
    if not url or any(ch in url for ch in ("\r", "\n", "\x00")):
        return False
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def parse_movie_query(raw_query: str) -> tuple[str, int | None]:
    """Validate and clean user movie query, extracting an optional trailing release year."""
    cleaned = re.sub(r"\s+", " ", (raw_query or "").strip())
    if len(cleaned) < 2:
        raise ValueError("Введите название фильма (минимум 2 символа).")
    if len(cleaned) > 150:
        cleaned = cleaned[:150].strip()

    year: int | None = None
    match = YEAR_SUFFIX_RE.search(cleaned)
    if match:
        candidate_year = int(match.group(1))
        title_without_year = cleaned[: match.start()].strip(" -–—:(")
        # Only split off a trailing year if something meaningful remains (so "1917" stays "1917")
        if len(title_without_year) >= 2 and 1900 <= candidate_year <= 2035:
            year = candidate_year
            cleaned = title_without_year
    return cleaned, year


def _title_match_strength(candidate_title: str, movie_title: str, original_title: str = "") -> tuple[bool, int]:
    """Return (matches, bonus_score) comparing a video title against Russian & original movie titles."""
    cand_norm = _normalize_text(candidate_title)
    if not cand_norm:
        return False, 0

    best_bonus = 0
    matched = False
    for target in (movie_title, original_title):
        t_norm = _normalize_text(target)
        if not t_norm:
            continue
        if cand_norm == t_norm or f" {t_norm} " in f" {cand_norm} ":
            matched = True
            best_bonus = max(best_bonus, 26)
            continue

        sig = _significant_tokens(target)
        if not sig:
            continue
        cand_tokens = set(cand_norm.split())
        hits = sum(1 for tok in sig if tok in cand_tokens)
        ratio = hits / len(sig)
        if len(sig) == 1:
            if hits == 1:
                matched = True
                best_bonus = max(best_bonus, 18)
        elif ratio >= 0.75:
            matched = True
            best_bonus = max(best_bonus, 16)
        elif ratio >= 0.55 and hits >= 2:
            matched = True
            best_bonus = max(best_bonus, 10)
    return matched, best_bonus


def _contains_non_movie_noise(video_title: str, movie_title: str, original_title: str = "") -> bool:
    """Detect trailers, reviews, recaps, clips while ignoring words that are part of the film's own title."""
    cleaned = (video_title or "").lower().replace("ё", "е")
    for own in (movie_title, original_title):
        own_clean = (own or "").strip().lower().replace("ё", "е")
        if own_clean and len(own_clean) >= 3:
            cleaned = cleaned.replace(own_clean, " ")
    return bool(NON_MOVIE_RE.search(cleaned))


def _is_official_channel(channel_name: str, api_official_flag: bool = False) -> bool:
    if api_official_flag:
        return True
    ch = (channel_name or "").lower().replace("ё", "е").strip()
    if not ch:
        return False
    return any(marker in ch for marker in OFFICIAL_CHANNEL_MARKERS)


def _detect_quality(title: str) -> str:
    upper = (title or "").upper()
    if any(tag in upper for tag in ("4K", "2160P", "UHD")):
        return "4K"
    if any(tag in upper for tag in ("1080P", "FULL HD", "FULLHD", "720P", " HD", "(HD)", "[HD]")):
        return "HD"
    return ""


def _format_duration_ru(duration_sec: int | None) -> str:
    if not duration_sec or duration_sec <= 0:
        return ""
    total_min = round(duration_sec / 60)
    h = total_min // 60
    m = total_min % 60
    if h > 0 and m > 0:
        return f"{h} ч {m} мин"
    if h > 0:
        return f"{h} ч"
    return f"{m} мин"


def _format_views_ru(views: int | None) -> str:
    if not views or views < 1000:
        return ""
    if views >= 1_000_000:
        return f"{views / 1_000_000:.1f}M просмотров".replace(".0M", "M")
    return f"{round(views / 1000)}K просмотров"


def _score_video_option(
    *,
    platform: str,
    video_title: str,
    url: str,
    channel: str,
    duration_sec: int | None,
    views: int | None,
    is_official: bool,
    movie: MovieCandidate,
    access: str = "free",
) -> WatchOption | None:
    """Validate and score a free full-length video candidate (YouTube, Rutube, Archive)."""
    if not _is_safe_http_url(url):
        return None
    if _contains_non_movie_noise(video_title, movie.title, movie.original_title):
        return None

    min_dur = 1200 if movie.media_type == "tv" else 2400
    if duration_sec is not None:
        if duration_sec < min_dur or duration_sec > 21600:
            return None
        if movie.duration_min and movie.duration_min >= 60 and movie.media_type == "movie":
            expected_sec = movie.duration_min * 60
            # Reject heavily cut/short uploads (< 55% of actual runtime)
            if duration_sec < expected_sec * 0.55:
                return None

    matched, match_bonus = _title_match_strength(video_title, movie.title, movie.original_title)
    if not matched:
        return None

    has_ru = _has_cyrillic(video_title) or _has_cyrillic(channel) or bool(
        re.search(r"\b(?:rus|russian|русск|озвучк|дубляж)\b", video_title, re.IGNORECASE)
    )
    language = "Русский" if has_ru else "Оригинал"

    score = 88 if access == "free" else 78
    if is_official:
        score += 34
    score += match_bonus
    score += 24 if has_ru else -12

    if movie.year and str(movie.year) in video_title:
        score += 14

    if duration_sec and movie.duration_min and movie.duration_min >= 30:
        expected_sec = movie.duration_min * 60
        ratio = duration_sec / expected_sec
        if 0.82 <= ratio <= 1.18:
            score += 15
        elif 0.68 <= ratio <= 1.35:
            score += 6

    quality = _detect_quality(video_title)
    if quality == "4K":
        score += 12
    elif quality == "HD":
        score += 8

    if views:
        if views >= 1_000_000:
            score += 12
        elif views >= 100_000:
            score += 7
        elif views >= 10_000:
            score += 3

    if re.search(r"\b(?:полностью|полный\s+фильм|full\s+movie)\b", video_title, re.IGNORECASE):
        score += 5

    reason_parts: list[str] = []
    if is_official:
        reason_parts.append("Официальный канал")
    else:
        reason_parts.append("Полный фильм")
    if quality:
        reason_parts.append(quality)
    dur_str = _format_duration_ru(duration_sec)
    if dur_str:
        reason_parts.append(dur_str)
    views_str = _format_views_ru(views)
    if views_str:
        reason_parts.append(views_str)

    return WatchOption(
        platform=platform,
        title=video_title.strip(),
        url=url,
        access=access,
        access_label=ACCESS_LABELS.get(access, "Бесплатно"),
        quality=quality,
        language=language,
        channel=channel.strip(),
        is_official=is_official,
        duration_sec=duration_sec,
        views=views,
        score=score,
        reason=" · ".join(reason_parts),
        region="RU" if has_ru else "ALL",
    )


def _get_tmdb_auth() -> tuple[dict[str, str], dict[str, str]] | None:
    """Return (headers, params) for TMDB API v3 key or v4 Bearer token, or None."""
    key = os.getenv("TMDB_API_KEY", "").strip()
    if not key:
        return None
    if key.startswith("eyJ") and len(key) > 60:
        return {"Authorization": f"Bearer {key}", "Accept": "application/json"}, {}
    return {"Accept": "application/json"}, {"api_key": key}


async def _search_tmdb_movies(query: str, hint_year: int | None) -> list[MovieCandidate]:
    auth = _get_tmdb_auth()
    if not auth:
        return []
    headers, base_params = auth
    params = {
        **base_params,
        "query": query,
        "language": "ru-RU",
        "include_adult": "false",
        "page": "1",
    }
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_SEC, headers={"User-Agent": BROWSER_UA, **headers}) as client:
            resp = await client.get("https://api.themoviedb.org/3/search/multi", params=params)
            if resp.status_code != 200:
                return []
            payload = resp.json()
    except Exception:
        return []

    out: list[MovieCandidate] = []
    for item in payload.get("results") or []:
        mtype = item.get("media_type")
        if mtype not in ("movie", "tv"):
            continue
        title = (item.get("title") or item.get("name") or "").strip()
        if not title:
            continue
        orig = (item.get("original_title") or item.get("original_name") or "").strip()
        date_str = item.get("release_date") or item.get("first_air_date") or ""
        year = int(date_str[:4]) if len(date_str) >= 4 and date_str[:4].isdigit() else None
        poster_path = item.get("poster_path") or ""
        poster_url = f"https://image.tmdb.org/t/p/w500{poster_path}" if poster_path else ""
        vote = item.get("vote_average")
        rating = round(float(vote), 1) if isinstance(vote, (int, float)) and vote > 0 else None
        genres = [TMDB_GENRE_RU_MAP[gid] for gid in (item.get("genre_ids") or []) if gid in TMDB_GENRE_RU_MAP][:3]
        tmdb_id = int(item["id"])
        out.append(
            MovieCandidate(
                id=f"tmdb:{mtype}:{tmdb_id}",
                title=title,
                original_title=orig if orig != title else "",
                year=year,
                media_type=mtype,
                overview=(item.get("overview") or "").strip()[:360],
                poster_url=poster_url,
                rating=rating,
                genres=genres,
                tmdb_id=tmdb_id,
            )
        )

    if hint_year:
        out.sort(key=lambda m: (0 if m.year == hint_year else 1))
    return out[:6]


async def _search_itunes_movies(query: str, hint_year: int | None) -> list[MovieCandidate]:
    """Zero-key Russian movie metadata search via Apple iTunes Search API."""
    params = {
        "term": query,
        "country": "ru",
        "media": "movie",
        "lang": "ru_ru",
        "limit": "8",
    }
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_SEC, headers={"User-Agent": BROWSER_UA}) as client:
            resp = await client.get("https://itunes.apple.com/search", params=params)
            if resp.status_code != 200:
                return []
            payload = resp.json()
    except Exception:
        return []

    out: list[MovieCandidate] = []
    seen: set[tuple[str, int | None]] = set()
    for item in payload.get("results") or []:
        title = (item.get("trackName") or "").strip()
        if not title:
            continue
        release = item.get("releaseDate") or ""
        year = int(release[:4]) if len(release) >= 4 and release[:4].isdigit() else None
        dedup_key = (_normalize_text(title), year)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        art = (item.get("artworkUrl100") or "").strip()
        if art:
            art = re.sub(r"\d+x\d+bb", "600x600bb", art)
        dur_ms = item.get("trackTimeMillis")
        dur_min = round(dur_ms / 60000) if isinstance(dur_ms, (int, float)) and dur_ms > 600_000 else None
        genre = (item.get("primaryGenreName") or "").strip()
        overview = (item.get("longDescription") or item.get("shortDescription") or "").strip()[:360]
        track_id = item.get("trackId") or len(out)

        out.append(
            MovieCandidate(
                id=f"itunes:movie:{track_id}",
                title=title,
                year=year,
                media_type="movie",
                overview=overview,
                poster_url=art,
                genres=[genre.lower()] if genre else [],
                duration_min=dur_min,
            )
        )

    if hint_year:
        out.sort(key=lambda m: (0 if m.year == hint_year else 1))
    return out[:6]


async def _search_wikipedia_ru_movies(query: str, hint_year: int | None) -> list[MovieCandidate]:
    """Zero-key fallback via Russian Wikipedia for Soviet/Russian classics missing from iTunes."""
    sr = f"{query} {hint_year} фильм" if hint_year else f"{query} фильм"
    params = {
        "action": "query",
        "list": "search",
        "srsearch": sr,
        "srlimit": "4",
        "format": "json",
        "utf8": "1",
    }
    try:
        async with httpx.AsyncClient(
            timeout=HTTP_TIMEOUT_SEC,
            headers={"User-Agent": "MP3Grabber/1.2 (https://github.com/gogaport/mp3-grabber)"},
        ) as client:
            resp = await client.get("https://ru.wikipedia.org/w/api.php", params=params)
            if resp.status_code != 200:
                return []
            results = (resp.json().get("query") or {}).get("search") or []
            if not results:
                return []

            out: list[MovieCandidate] = []
            for item in results[:3]:
                raw_title = (item.get("title") or "").strip()
                snippet = re.sub(r"<[^>]+>", "", item.get("snippet") or "")
                # Keep entries that look like films or TV series
                combined = f"{raw_title} {snippet}".lower()
                if not any(w in combined for w in ("фильм", "кино", "сериал", "мультфильм", "режисс")):
                    continue

                year_match = re.search(r"\b((?:19|20)\d{2})\b", raw_title) or re.search(r"\b((?:19|20)\d{2})\b", snippet)
                year = int(year_match.group(1)) if year_match else hint_year
                clean_title = re.sub(r"\s*\([^)]*(?:фильм|сериал|мультфильм|\d{4})[^)]*\)\s*$", "", raw_title, flags=re.IGNORECASE).strip()
                if not clean_title:
                    clean_title = raw_title
                media_type = "tv" if "сериал" in combined else "movie"

                poster_url = ""
                overview = snippet.strip()[:300]
                try:
                    sum_resp = await client.get(
                        f"https://ru.wikipedia.org/api/rest_v1/page/summary/{quote(raw_title, safe='')}",
                        timeout=4.0,
                    )
                    if sum_resp.status_code == 200:
                        sdata = sum_resp.json()
                        poster_url = (sdata.get("thumbnail") or {}).get("source") or ""
                        if sdata.get("extract"):
                            overview = str(sdata["extract"]).strip()[:360]
                except Exception:
                    pass

                out.append(
                    MovieCandidate(
                        id=f"wiki:{media_type}:{item.get('pageid', len(out))}",
                        title=clean_title,
                        year=year,
                        media_type=media_type,
                        overview=overview,
                        poster_url=poster_url,
                    )
                )
            return out
    except Exception:
        return []


async def search_movie_candidates(raw_query: str) -> tuple[str, list[MovieCandidate], bool]:
    """Search Russian-first movie metadata across TMDB (if configured) -> iTunes RU -> Wikipedia RU."""
    clean_query, hint_year = parse_movie_query(raw_query)
    tmdb_enabled = _get_tmdb_auth() is not None

    candidates: list[MovieCandidate] = []
    if tmdb_enabled:
        candidates = await _search_tmdb_movies(clean_query, hint_year)

    if not candidates:
        itunes_task = _search_itunes_movies(clean_query, hint_year)
        wiki_task = _search_wikipedia_ru_movies(clean_query, hint_year)
        itunes_res, wiki_res = await asyncio.gather(itunes_task, wiki_task, return_exceptions=True)

        merged: list[MovieCandidate] = []
        seen: set[tuple[str, int | None]] = set()
        for batch in (itunes_res, wiki_res):
            if not isinstance(batch, list):
                continue
            for cand in batch:
                key = (_normalize_text(cand.title), cand.year)
                if key in seen:
                    continue
                seen.add(key)
                merged.append(cand)

        # Rank candidates by closeness to user's query and optional year hint
        q_norm = _normalize_text(clean_query)

        def _cand_rank(c: MovieCandidate) -> tuple[int, int, int]:
            c_norm = _normalize_text(c.title)
            exact = 0 if c_norm == q_norm else (1 if q_norm in c_norm or c_norm in q_norm else 2)
            year_pen = 0 if (hint_year and c.year == hint_year) else (1 if hint_year else 0)
            has_poster = 0 if c.poster_url else 1
            return (exact, year_pen, has_poster)

        merged.sort(key=_cand_rank)
        candidates = merged[:6]

    if not candidates:
        candidates = [
            MovieCandidate(
                id=f"query:movie:{_normalize_text(clean_query)}",
                title=clean_query,
                year=hint_year,
                media_type="movie",
            )
        ]

    return clean_query, candidates, tmdb_enabled


async def _fetch_tmdb_watch_providers(movie: MovieCandidate) -> list[WatchOption]:
    auth = _get_tmdb_auth()
    if not auth or not movie.tmdb_id:
        return []
    headers, base_params = auth
    endpoint = f"https://api.themoviedb.org/3/{movie.media_type}/{movie.tmdb_id}/watch/providers"
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_SEC, headers={"User-Agent": BROWSER_UA, **headers}) as client:
            resp = await client.get(endpoint, params=base_params)
            if resp.status_code != 200:
                return []
            results = resp.json().get("results") or {}
    except Exception:
        return []

    options: list[WatchOption] = []
    seen_platforms: set[tuple[str, str]] = set()

    # Prioritize Russian-speaking regions first, then international free/AVOD fallback
    for region_idx, region_code in enumerate(("RU", "KZ", "BY", "UA", "ES", "US")):
        region_data = results.get(region_code)
        if not isinstance(region_data, dict):
            continue
        link = (region_data.get("link") or "").strip()
        if not _is_safe_http_url(link):
            continue
        is_ru_region = region_code in ("RU", "KZ", "BY", "UA")

        buckets: list[tuple[str, str, int]] = [
            ("free", "free", 132 if is_ru_region else 102),
            ("ads", "ads", 112 if is_ru_region else 88),
        ]
        if is_ru_region:
            buckets.append(("flatrate", "subscription", 45))

        for tmdb_key, access, base_score in buckets:
            for prov in region_data.get(tmdb_key) or []:
                raw_name = (prov.get("provider_name") or "").strip()
                if not raw_name:
                    continue
                platform = TMDB_PROVIDER_RU_NAMES.get(raw_name, raw_name)
                dedup = (platform.lower(), access)
                if dedup in seen_platforms:
                    continue
                seen_platforms.add(dedup)

                reason_parts = [ACCESS_LABELS[access], "Официальная площадка (TMDB / JustWatch)"]
                if not is_ru_region:
                    reason_parts.append(f"Регион {region_code}")

                options.append(
                    WatchOption(
                        platform=platform,
                        title=f"{movie.title} — смотреть на {platform}",
                        url=link,
                        access=access,
                        access_label=ACCESS_LABELS[access],
                        language="Русский" if is_ru_region else "Зависит от площадки",
                        channel=platform,
                        is_official=True,
                        score=base_score - region_idx * 2,
                        reason=" · ".join(reason_parts),
                        region=region_code,
                    )
                )
    return options


def _search_youtube_movies_sync(query_str: str, limit: int = 10) -> list[dict[str, Any]]:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "socket_timeout": 7,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch{limit}:{query_str}", download=False)
    if not isinstance(info, dict):
        return []
    return [e for e in (info.get("entries") or []) if isinstance(e, dict)]


async def _fetch_youtube_free_options(movie: MovieCandidate) -> list[WatchOption]:
    year_part = f" {movie.year}" if movie.year else ""
    kind_word = "сериал" if movie.media_type == "tv" else "фильм"
    search_query = f"{movie.title}{year_part} {kind_word} полностью"
    try:
        entries = await asyncio.wait_for(
            asyncio.to_thread(_search_youtube_movies_sync, search_query, 10),
            timeout=9.0,
        )
    except Exception:
        return []

    options: list[WatchOption] = []
    for entry in entries:
        vid_id = (entry.get("id") or "").strip()
        url = (entry.get("url") or "").strip()
        if not url.startswith("http") and vid_id:
            url = f"https://www.youtube.com/watch?v={vid_id}"
        title = (entry.get("title") or "").strip()
        channel = (entry.get("channel") or entry.get("uploader") or "").strip()
        dur = entry.get("duration")
        duration_sec = int(dur) if isinstance(dur, (int, float)) and dur > 0 else None
        views = entry.get("view_count")
        views_int = int(views) if isinstance(views, (int, float)) and views > 0 else None
        is_official = _is_official_channel(channel)

        opt = _score_video_option(
            platform="YouTube",
            video_title=title,
            url=url,
            channel=channel,
            duration_sec=duration_sec,
            views=views_int,
            is_official=is_official,
            movie=movie,
            access="free",
        )
        if opt:
            options.append(opt)
    return options


async def _fetch_rutube_free_options(movie: MovieCandidate) -> list[WatchOption]:
    """Search Rutube public API for full-length Russian movies (official studio channels & free uploads)."""
    year_part = f" {movie.year}" if movie.year else ""
    kind_word = "сериал" if movie.media_type == "tv" else "фильм"
    params = {
        "query": f"{movie.title}{year_part} {kind_word}",
        "format": "json",
        "page": "1",
        "page_size": "12",
    }
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_SEC, headers={"User-Agent": BROWSER_UA}) as client:
            resp = await client.get("https://rutube.ru/api/search/video/", params=params)
            if resp.status_code != 200:
                return []
            payload = resp.json()
    except Exception:
        return []

    options: list[WatchOption] = []
    for item in payload.get("results") or []:
        if not isinstance(item, dict):
            continue
        url = (item.get("video_url") or "").strip()
        if not url and item.get("id"):
            url = f"https://rutube.ru/video/{item['id']}/"
        title = (item.get("title") or "").strip()
        author = item.get("author") or {}
        channel = (author.get("name") or "").strip() if isinstance(author, dict) else ""
        is_official = _is_official_channel(
            channel,
            api_official_flag=bool(item.get("is_official") or (isinstance(author, dict) and author.get("is_official"))),
        )
        dur = item.get("duration")
        duration_sec = int(dur) if isinstance(dur, (int, float)) and dur > 0 else None
        hits = item.get("hits")
        views_int = int(hits) if isinstance(hits, (int, float)) and hits > 0 else None

        opt = _score_video_option(
            platform="Rutube",
            video_title=title,
            url=url,
            channel=channel,
            duration_sec=duration_sec,
            views=views_int,
            is_official=is_official,
            movie=movie,
            access="free",
        )
        if opt:
            options.append(opt)
    return options


async def _fetch_archive_free_options(movie: MovieCandidate) -> list[WatchOption]:
    """Search Internet Archive (archive.org) public open-movie API."""
    safe_title = re.sub(r'["\\]', "", movie.title).strip()
    if not safe_title:
        return []
    q = f'title:("{safe_title}") AND mediatype:(movies)'
    params = [
        ("q", q),
        ("fl[]", "identifier"),
        ("fl[]", "title"),
        ("fl[]", "year"),
        ("fl[]", "downloads"),
        ("fl[]", "creator"),
        ("sort[]", "downloads desc"),
        ("rows", "5"),
        ("output", "json"),
    ]
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_SEC, headers={"User-Agent": BROWSER_UA}) as client:
            resp = await client.get("https://archive.org/advancedsearch.php", params=params)
            if resp.status_code != 200:
                return []
            docs = ((resp.json().get("response") or {}).get("docs")) or []
    except Exception:
        return []

    options: list[WatchOption] = []
    for doc in docs:
        ident = (doc.get("identifier") or "").strip()
        title = doc.get("title") or ""
        if isinstance(title, list):
            title = title[0] if title else ""
        title = str(title).strip()
        if not ident or not title:
            continue
        creator = doc.get("creator") or "Internet Archive"
        if isinstance(creator, list):
            creator = creator[0] if creator else "Internet Archive"
        downloads = doc.get("downloads")
        views_int = int(downloads) if isinstance(downloads, (int, float)) and downloads > 0 else None

        opt = _score_video_option(
            platform="Internet Archive",
            video_title=title,
            url=f"https://archive.org/details/{quote(ident, safe='')}",
            channel=str(creator),
            duration_sec=None,
            views=views_int,
            is_official=True,
            movie=movie,
            access="free",
        )
        if opt:
            opt.reason = "Открытый архив · Бесплатно без рекламы" + (
                f" · {_format_views_ru(views_int)}" if _format_views_ru(views_int) else ""
            )
            options.append(opt)
    return options


def build_legal_catalog_links(movie: MovieCandidate) -> list[WatchOption]:
    """Build honest quick-check links to major Russian legal free/AVOD catalogs."""
    q_title = f"{movie.title} {movie.year}" if movie.year else movie.title
    q_enc = quote_plus(movie.title)
    q_full_enc = quote_plus(f"{q_title} фильм полностью")

    catalogs = [
        ("Иви", f"https://www.ivi.ru/search/?q={q_enc}", "Проверить бесплатный каталог Иви (с рекламой)"),
        ("Wink", f"https://wink.ru/search?query={q_enc}", "Проверить доступность в Wink"),
        ("Кинопоиск", f"https://www.kinopoisk.ru/index.php?kp_query={q_enc}", "Карточка фильма и легальный просмотр"),
        ("Rutube", f"https://rutube.ru/search/?query={q_full_enc}", "Поиск полных версий на Rutube"),
        ("YouTube", f"https://www.youtube.com/results?search_query={q_full_enc}&sp=EgIYAg%253D%253D", "Поиск длинных видео (20+ мин) на YouTube"),
    ]
    return [
        WatchOption(
            platform=name,
            title=f"Найти «{movie.title}» на {name}",
            url=url,
            access="catalog",
            access_label=ACCESS_LABELS["catalog"],
            language="Русский",
            score=10,
            reason=note,
            region="RU",
        )
        for name, url, note in catalogs
    ]


def rank_and_group_options(
    raw_options: list[WatchOption],
    movie: MovieCandidate,
) -> tuple[WatchOption | None, list[WatchOption], list[WatchOption]]:
    """Deduplicate, rank, pick the single best free/ads option, and split free vs subscription."""
    deduped: dict[str, WatchOption] = {}
    for opt in raw_options:
        key = opt.url.rstrip("/").lower()
        existing = deduped.get(key)
        if existing is None or opt.score > existing.score:
            deduped[key] = opt

    # Limit per video platform so one noisy platform doesn't crowd out others
    sorted_all = sorted(deduped.values(), key=lambda o: (-o.score, o.platform.lower(), o.title.lower()))

    free_options: list[WatchOption] = []
    sub_options: list[WatchOption] = []
    per_platform_count: dict[str, int] = {}

    for opt in sorted_all:
        if opt.access in ("free", "ads"):
            cap = 3 if opt.platform in ("YouTube", "Rutube") else 2
            cnt = per_platform_count.get(opt.platform, 0)
            if cnt >= cap:
                continue
            per_platform_count[opt.platform] = cnt + 1
            free_options.append(opt)
        elif opt.access == "subscription":
            sub_options.append(opt)

    free_options = free_options[:8]
    sub_options = sub_options[:6]

    best_option: WatchOption | None = None
    if free_options and free_options[0].score >= 70:
        best_option = free_options[0]
        best_option.badge = "Лучший вариант"

    return best_option, free_options, sub_options


async def resolve_movie_watch_options(movie: MovieCandidate) -> dict[str, Any]:
    """Resolve and rank legal free watch options for a specific movie candidate."""
    cache_key = f"{movie.id}|{_normalize_text(movie.title)}|{movie.year or ''}"
    cached = _cache_get(_WATCH_CACHE, cache_key)
    if cached is not None:
        return cached

    tmdb_enabled = _get_tmdb_auth() is not None
    sources_checked = ["YouTube", "Rutube", "Internet Archive"]
    tasks: list[Any] = [
        _fetch_youtube_free_options(movie),
        _fetch_rutube_free_options(movie),
        _fetch_archive_free_options(movie),
    ]
    if tmdb_enabled and movie.tmdb_id:
        sources_checked.insert(0, "TMDB / JustWatch")
        tasks.insert(0, _fetch_tmdb_watch_providers(movie))

    results = await asyncio.gather(*tasks, return_exceptions=True)
    collected: list[WatchOption] = []
    for batch in results:
        if isinstance(batch, list):
            collected.extend(batch)

    best_option, free_options, sub_options = rank_and_group_options(collected, movie)
    catalog_links = build_legal_catalog_links(movie)

    response_data = {
        "movie": movie.to_dict(),
        "best_option": best_option.to_dict() if best_option else None,
        "free_options": [o.to_dict() for o in free_options],
        "subscription_options": [o.to_dict() for o in sub_options],
        "catalog_links": [o.to_dict() for o in catalog_links],
        "sources_checked": sources_checked,
        "tmdb_enabled": tmdb_enabled,
    }
    _cache_set(_WATCH_CACHE, cache_key, response_data)
    return response_data


async def search_movie_and_watch(raw_query: str) -> dict[str, Any]:
    """Full pipeline: search Russian movie metadata + resolve best legal free watch options."""
    clean_query, hint_year = parse_movie_query(raw_query)
    cache_key = f"{_normalize_text(clean_query)}|{hint_year or ''}"
    cached = _cache_get(_SEARCH_CACHE, cache_key)
    if cached is not None:
        return cached

    _, candidates, tmdb_enabled = await search_movie_candidates(raw_query)
    primary = candidates[0]
    watch_data = await resolve_movie_watch_options(primary)

    result = {
        "query": raw_query.strip(),
        "movie": watch_data["movie"],
        "candidates": [c.to_dict() for c in candidates],
        "best_option": watch_data["best_option"],
        "free_options": watch_data["free_options"],
        "subscription_options": watch_data["subscription_options"],
        "catalog_links": watch_data["catalog_links"],
        "sources_checked": watch_data["sources_checked"],
        "tmdb_enabled": tmdb_enabled,
    }
    _cache_set(_SEARCH_CACHE, cache_key, result)
    return result
