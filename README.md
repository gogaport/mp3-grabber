# MP3 Grabber

Веб-сервис для скачивания музыки в **MP3 (до 320 kbps)** с обложками и корректными **ID3v2.3-тегами**, выгрузки публичных альбомов и плейлистов в **ZIP**, скачивания видео с **YouTube в MP4** (до 4K), а также поиска **где посмотреть фильмы бесплатно на русском**.

**Онлайн-версия:** https://grabber.gogaportwine.online *(развёрнуто на Hetzner VPS в Docker)*

## Возможности

- **Музыка → MP3 (128–320 kbps)** — автоматическое заполнение ID3v2.3 (UTF-16): `Исполнитель`, `Название`, `Альбом`, квадратная обложка 1:1 (600×600 JPEG) и имя файла `Исполнитель – Название.mp3`.
- **Редактор перед скачиванием** — можно изменить теги или загрузить свою обложку.
- **Поиск по названию** — достаточно ввести `Исполнитель – Название` вместо ссылки (поиск идёт по цепочке Deezer → Apple Music → SoundCloud, включая анрелизы и демки).
- **Альбомы и плейлисты → ZIP** — пакетная выгрузка открытых альбомов и плейлистов одним архивом (до 50 треков за раз) с выбором отдельных треков.
- **YouTube → MP4** — выбор качества от `360p` до `1080p Full HD`, `1440p 2K` и `2160p 4K` (включая 21:9 и Shorts).
- **Фильмы · Бесплатно** — поиск фильмов и сериалов на русском с ранжированием лучших легальных бесплатных площадок (YouTube, Rutube, Internet Archive, TMDB / JustWatch).

## Поддерживаемые сервисы

| Площадка | Треки (MP3) | Альбомы / плейлисты (ZIP) | Видео (MP4) |
| --- | :---: | :---: | :---: |
| Spotify | ✓ | ✓ | — |
| YouTube Music | ✓ | ✓ | — |
| SoundCloud | ✓ | ✓ | — |
| Яндекс Музыка* | ✓ | ✓ | — |
| Apple Music | ✓ | Альбомы | — |
| Deezer | ✓ | ✓ | — |
| YouTube | ✓ | ✓ | ✓ (до 4K) |

*\*Для серверов за пределами РФ/СНГ (например, Hetzner) Яндекс Музыка может ограничивать доступ по региону — в таком случае помогает поиск по названию или переменная `YANDEX_PROXY`.*

## Стек и инфраструктура

- **Backend:** Python 3.12, FastAPI, `yt-dlp[default,deno]`, `ffmpeg`, `mutagen`, `Pillow`, `httpx`
- **Frontend:** Vanilla HTML/CSS/JS (встроенная сборка UTF-8 ZIP в браузере без сторонних зависимостей, PWA)
- **Хостинг:** Hetzner VPS (Docker Compose, обратный прокси на `https://grabber.gogaportwine.online`)

## Запуск и обновление на VPS (Hetzner)

### Docker Compose (рекомендуется)

```bash
git clone https://github.com/gogaport/mp3-grabber.git
cd mp3-grabber
cp .env.example .env
docker compose up -d --build
```

Интерфейс и API будут доступны на `http://localhost:8000`.

Обновление после `git push`:

```bash
cd mp3-grabber
git pull
docker compose up -d --build
```

### Локально

Требуются Python 3.10+ и установленный `ffmpeg`:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Запуск тестов:

```bash
python -m pytest
```

## Переменные окружения

Все настройки в [`.env.example`](.env.example) опциональны — базовый функционал работает без ключей.

| Переменная | Назначение |
| --- | --- |
| `YT_COOKIES_FILE` / `YT_COOKIES_CONTENT` / `YT_COOKIES_BASE64` | Cookies YouTube (формат Netscape) для обхода антибота на облачных IP и доступа к 2K/4K |
| `YANDEX_PROXY` | HTTP/SOCKS5 прокси (RU/СНГ) для запросов к Яндекс Музыке |
| `YANDEX_MUSIC_TOKEN` | OAuth-токен Яндекс Музыки для прямого скачивания MP3 |
| `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` | Опциональные ключи Spotify API |
| `TMDB_API_KEY` | Опциональный ключ TMDB (v3 key или v4 Bearer) для расширенных метаданных фильмов и площадок JustWatch |
| `CORS_ORIGINS` | Разрешённые домены для CORS (по умолчанию `*`) |
| `MAX_AUDIO_DURATION_SEC`, `MAX_AUDIO_SIZE_MB` | Лимиты аудио (`1800` сек / `150` МБ) |
| `MAX_VIDEO_DURATION_SEC`, `MAX_VIDEO_SIZE_MB` | Лимиты видео (`7200` сек / `1500` МБ) |
| `MAX_CONCURRENT_DOWNLOADS`, `MAX_PLAYLIST_TRACKS` | Ограничение параллельных загрузок (`2`) и треков в плейлисте (`50`) |

## HTTP API

- `GET /api/health` — статус сервера и доступных компонентов (`ffmpeg`, `deno`, `yt_cookies`, `yandex_proxy`, `tmdb_api`).
- `POST /api/inspect` — разбор ссылки (трек / альбом / плейлист / видео) или текстового запроса.
- `POST /api/movies/search` — поиск фильма на русском и подбор лучших легальных бесплатных площадок (YouTube, Rutube, Internet Archive, TMDB / JustWatch).
- `POST /api/movies/watch` — подбор легальных бесплатных вариантов для выбранного кандидата из результатов поиска.
- `POST /api/download/mp3` — скачивание и тегирование MP3 (с опциональной пользовательской обложкой).
- `POST /api/download/mp4` — скачивание видео с YouTube в выбранном качестве.
