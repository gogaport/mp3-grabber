from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app, rate_limiter
from app.movies import (
    MovieCandidate,
    WatchOption,
    _score_video_option,
    clear_movie_caches,
    parse_movie_query,
    rank_and_group_options,
)
from app.services import is_safe_cover_url

client = TestClient(app)


@pytest.fixture(autouse=True)
def _reset_state():
    clear_movie_caches()
    rate_limiter.reset()
    yield
    clear_movie_caches()


def test_parse_movie_query_extracts_year_and_validates():
    assert parse_movie_query("Брат 1997") == ("Брат", 1997)
    assert parse_movie_query("Интерстеллар (2014)") == ("Интерстеллар", 2014)
    assert parse_movie_query("1917") == ("1917", None)
    assert parse_movie_query("  Служебный   роман  ") == ("Служебный роман", None)

    with pytest.raises(ValueError):
        parse_movie_query(" ")
    with pytest.raises(ValueError):
        parse_movie_query("А")


def test_score_video_option_filters_noise_and_ranks_official_ru_highest():
    movie = MovieCandidate(
        id="itunes:movie:1",
        title="Брат",
        original_title="Brother",
        year=1997,
        duration_min=99,
    )

    # Trailers, reviews, short clips, and heavily cut uploads must be rejected
    assert (
        _score_video_option(
            platform="YouTube",
            video_title="Брат (1997) — официальный трейлер HD",
            url="https://www.youtube.com/watch?v=trailer1",
            channel="Кинокомпания СТВ",
            duration_sec=5900,
            views=500_000,
            is_official=True,
            movie=movie,
        )
        is None
    )
    assert (
        _score_video_option(
            platform="YouTube",
            video_title="Брат (1997) — полный разбор и обзор фильма",
            url="https://www.youtube.com/watch?v=review1",
            channel="Кинообзоры",
            duration_sec=4000,
            views=100_000,
            is_official=False,
            movie=movie,
        )
        is None
    )
    assert (
        _score_video_option(
            platform="YouTube",
            video_title="Брат (1997)",
            url="https://www.youtube.com/watch?v=short1",
            channel="Кинокомпания СТВ",
            duration_sec=600,
            views=200_000,
            is_official=True,
            movie=movie,
        )
        is None
    )
    assert (
        _score_video_option(
            platform="YouTube",
            video_title="Брат (1997) часть 1",
            url="https://www.youtube.com/watch?v=cut1",
            channel="Random",
            duration_sec=2500,  # < 55% of 99 min (5940s)
            views=50_000,
            is_official=False,
            movie=movie,
        )
        is None
    )

    official = _score_video_option(
        platform="YouTube",
        video_title="Брат (1997) фильм полностью Full HD",
        url="https://www.youtube.com/watch?v=official1",
        channel="Кинокомпания СТВ",
        duration_sec=5940,
        views=12_000_000,
        is_official=True,
        movie=movie,
    )
    unofficial = _score_video_option(
        platform="YouTube",
        video_title="Брат смотреть онлайн",
        url="https://www.youtube.com/watch?v=unofficial1",
        channel="Киноархив",
        duration_sec=5800,
        views=15_000,
        is_official=False,
        movie=movie,
    )
    foreign = _score_video_option(
        platform="YouTube",
        video_title="Brother (1997) Full Movie",
        url="https://www.youtube.com/watch?v=eng1",
        channel="World Cinema",
        duration_sec=5900,
        views=80_000,
        is_official=False,
        movie=movie,
    )

    assert official is not None and unofficial is not None and foreign is not None
    assert official.language == "Русский"
    assert official.quality == "HD"
    assert foreign.language == "Оригинал"
    assert official.score > unofficial.score > foreign.score


def test_noise_filter_allows_word_when_part_of_movie_title():
    movie = MovieCandidate(id="itunes:movie:2", title="Интервью", year=2014, duration_min=112)
    opt = _score_video_option(
        platform="Rutube",
        video_title="Интервью (2014) фильм полностью HD",
        url="https://rutube.ru/video/abc123/",
        channel="Киноканал",
        duration_sec=6700,
        views=40_000,
        is_official=False,
        movie=movie,
    )
    assert opt is not None
    assert opt.language == "Русский"


def test_rank_and_group_options_dedups_and_picks_best_badge():
    movie = MovieCandidate(id="tmdb:movie:1", title="Служебный роман", year=1977)
    opts = [
        WatchOption(
            platform="Кинопоиск",
            title="Смотреть по подписке",
            url="https://www.themoviedb.org/movie/1/watch?locale=RU",
            access="subscription",
            access_label="По подписке",
            score=45,
        ),
        WatchOption(
            platform="YouTube",
            title="Служебный роман (1977) Full HD",
            url="https://www.youtube.com/watch?v=mosfilm1",
            access="free",
            access_label="Бесплатно",
            channel="Киноконцерн «Мосфильм»",
            is_official=True,
            score=175,
        ),
        WatchOption(
            platform="YouTube",
            title="Служебный роман дубликат",
            url="https://www.youtube.com/watch?v=mosfilm1/",
            access="free",
            access_label="Бесплатно",
            score=110,
        ),
        WatchOption(
            platform="Rutube",
            title="Служебный роман (1977)",
            url="https://rutube.ru/video/mosfilm2/",
            access="free",
            access_label="Бесплатно",
            score=140,
        ),
    ]

    best, free_list, sub_list = rank_and_group_options(opts, movie)
    assert best is not None
    assert best.url == "https://www.youtube.com/watch?v=mosfilm1"
    assert best.badge == "Лучший вариант"
    assert len(free_list) == 2
    assert len(sub_list) == 1
    assert sub_list[0].platform == "Кинопоиск"


def test_movie_poster_hosts_allowed_in_cover_proxy():
    assert is_safe_cover_url("https://image.tmdb.org/t/p/w500/poster.jpg")
    assert is_safe_cover_url("https://upload.wikimedia.org/wikipedia/ru/a/a1/film.jpg")
    assert is_safe_cover_url("https://archive.org/services/img/sample")
    assert not is_safe_cover_url("https://evil.example.com/poster.jpg")


def test_movie_api_endpoints_and_ui_tab(monkeypatch: pytest.MonkeyPatch):
    async def fake_search_candidates(raw_query: str):
        return (
            "Брат",
            [
                MovieCandidate(
                    id="itunes:movie:100",
                    title="Брат",
                    original_title="Brother",
                    year=1997,
                    duration_min=99,
                    poster_url="https://is1-ssl.mzstatic.com/image/thumb/poster/600x600bb.jpg",
                    genres=["криминал", "драма"],
                    overview="Демобилизованный из армии Данила Багров приезжает в Петербург.",
                ),
                MovieCandidate(
                    id="itunes:movie:101",
                    title="Брат 2",
                    year=2000,
                    duration_min=127,
                ),
            ],
            False,
        )

    async def fake_yt(movie: MovieCandidate):
        return [
            WatchOption(
                platform="YouTube",
                title=f"{movie.title} ({movie.year}) фильм полностью HD",
                url=f"https://www.youtube.com/watch?v=yt_{movie.year}",
                access="free",
                access_label="Бесплатно",
                quality="HD",
                language="Русский",
                channel="Кинокомпания СТВ",
                is_official=True,
                duration_sec=5940,
                views=10_000_000,
                score=180,
                reason="Официальный канал · HD · 1 ч 39 мин · 10M просмотров",
            )
        ]

    async def fake_empty(movie: MovieCandidate):
        return []

    monkeypatch.setattr("app.movies.search_movie_candidates", fake_search_candidates)
    monkeypatch.setattr("app.movies._fetch_youtube_free_options", fake_yt)
    monkeypatch.setattr("app.movies._fetch_rutube_free_options", fake_empty)
    monkeypatch.setattr("app.movies._fetch_archive_free_options", fake_empty)

    resp = client.post("/api/movies/search", json={"query": "Брат 1997"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["movie"]["title"] == "Брат"
    assert len(data["candidates"]) == 2
    assert data["best_option"]["platform"] == "YouTube"
    assert data["best_option"]["badge"] == "Лучший вариант"
    assert len(data["free_options"]) == 1
    assert len(data["catalog_links"]) >= 4

    # Switching to an alternative candidate via /api/movies/watch
    watch_resp = client.post(
        "/api/movies/watch",
        json={"id": "itunes:movie:101", "title": "Брат 2", "year": 2000, "media_type": "movie"},
    )
    assert watch_resp.status_code == 200
    wdata = watch_resp.json()
    assert wdata["movie"]["title"] == "Брат 2"
    assert wdata["best_option"]["url"] == "https://www.youtube.com/watch?v=yt_2000"

    # Empty / too short query returns 400
    bad = client.post("/api/movies/search", json={"query": "а"})
    assert bad.status_code == 400

    # Health includes tmdb_api and index.html serves the Movies tab
    health = client.get("/api/health").json()
    assert "tmdb_api" in health

    root = client.get("/")
    assert root.status_code == 200
    assert "Фильмы · Бесплатно" in root.text
    assert 'id="movieResult"' in root.text
