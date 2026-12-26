# MP3 Grabber

Веб-сервис и встроенный Telegram-бот для скачивания музыки в **MP3 (до 320 kbps)** с обложками, текстами песен и **ID3v2.3-тегами**, выгрузки альбомов и плейлистов в **ZIP**, а также скачивания видео в **MP4** с **YouTube (до 4K)**, **TikTok**, **Instagram Reels**, **X/Twitter**, **Reddit**, **Pinterest**, **Twitch** и **VK Видео**.

**Онлайн-версия:** https://grabber.gogaportwine.online *(развёрнуто на Hetzner VPS в Docker)*

## Возможности

- **Музыка → MP3 (128–320 kbps)** — автоматическое заполнение ID3v2.3 (UTF-16): `Исполнитель`, `Название`, `Альбом`, квадратная обложка 1:1 (600×600 JPEG), текст песни (`USLT` + синхронизированный `SYLT` из LRCLIB) и имя файла `Исполнитель – Название.mp3`.
- **Обрезка и аудио-эффекты** — обрезка по таймкоду (`От` / `До`, включая кнопку «Из плеера») для MP3 и MP4, а также пресеты `Loudnorm`, `Slowed + Reverb (0.85×)`, `Nightcore (1.2×)` и настраиваемая скорость `0.5×–2.0×`.
- **Авто-тексты песен (LRCLIB)** — предпросмотр, редактирование и скачивание `.lrc` перед загрузкой MP3 + автоматическое вшивание `USLT`/`SYLT` тегов.
- **Видео из соцсетей → MP4 / MP3** — YouTube/Shorts (до 4K), TikTok (без водяного знака), Instagram Reels/Posts, X/Twitter, Reddit, Pinterest, Twitch Clips и VK Видео.
- **Субтитры и транскрипт YouTube** — выбор языка (включая авто-субтитры), копирование чистого текста и экспорт `.txt` с таймкодами или `.srt`.
- **Поиск по названию и альбомы в ZIP** — ввод `Исполнитель – Название` (Deezer → Apple Music → SoundCloud, включая анрелизы) и пакетная выгрузка альбомов/плейлистов до 50 треков в ZIP.
- **Встроенный Telegram-бот** — запускается автоматически внутри FastAPI при указании `TELEGRAM_BOT_TOKEN` (long-polling на `httpx`, поиск треков, MP3 с обложкой и текстом, кнопки «Видео MP4 / Аудио MP3» для соцсетей).

## Поддерживаемые сервисы

| Площадка | Треки / Аудио (MP3) | Альбомы / плейлисты (ZIP) | Видео (MP4) |
| --- | :---: | :---: | :---: |
| Spotify | ✓ | ✓ | — |
| YouTube Music | ✓ | ✓ | — |
| SoundCloud | ✓ | ✓ | — |
| Яндекс Музыка* | ✓ | ✓ | — |
| Apple Music | ✓ | Альбомы | — |
| Deezer | ✓ | ✓ | — |
| YouTube / Shorts | ✓ | ✓ | ✓ (до 4K + субтитры) |
| TikTok (без вотермарки) | ✓ | — | ✓ |
| Instagram Reels / Posts | ✓ | — | ✓ |
| X / Twitter | ✓ | — | ✓ |
| Reddit | ✓ | — | ✓ |
| Pinterest | ✓ | — | ✓ |
| Twitch Clips | ✓ | — | ✓ |
| VK Видео | ✓ | — | ✓ |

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
| `TELEGRAM_BOT_TOKEN` | Токен Telegram-бота от `@BotFather`. Если не задан — бот отключён |
| `TELEGRAM_ALLOWED_USERS` | Список числовых Telegram ID через запятую (пусто = доступ для всех) |
| `PUBLIC_WEB_URL` | Ссылка на веб-версию в подсказках бота (по умолчанию `https://grabber.gogaportwine.online`) |
| `YT_COOKIES_FILE` / `YT_COOKIES_CONTENT` / `YT_COOKIES_BASE64` | Cookies YouTube (формат Netscape) для обхода антибота на облачных IP и доступа к 2K/4K |
| `YANDEX_PROXY` | HTTP/SOCKS5 прокси (RU/СНГ) для запросов к Яндекс Музыке |
| `YANDEX_MUSIC_TOKEN` | OAuth-токен Яндекс Музыки для прямого скачивания MP3 |
| `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` | Опциональные ключи Spotify API |
| `CORS_ORIGINS` | Разрешённые домены для CORS (по умолчанию `*`) |
| `MAX_AUDIO_DURATION_SEC`, `MAX_AUDIO_SIZE_MB` | Лимиты аудио (`1800` сек / `150` МБ) |
| `MAX_VIDEO_DURATION_SEC`, `MAX_VIDEO_SIZE_MB` | Лимиты видео (`7200` сек / `1500` МБ) |
| `MAX_CONCURRENT_DOWNLOADS`, `MAX_PLAYLIST_TRACKS` | Ограничение параллельных загрузок (`2`) и треков в плейлисте (`50`) |

## HTTP API

- `GET /api/health` — статус сервера и компонентов (`ffmpeg`, `deno`, `yt_cookies`, `yandex_proxy`, `telegram_bot`).
- `POST /api/inspect` — разбор ссылки (музыка / альбом / плейлист / видео соцсетей) или текстового запроса.
- `POST /api/lyrics` — поиск обычного и синхронизированного (LRC) текста песни через LRCLIB.
- `POST /api/subtitles` — список языков и экспорт субтитров/транскрипта YouTube (`.txt` / `.srt`).
- `POST /api/download/mp3` — скачивание и тегирование MP3 (обложка, обрезка `start_sec`/`end_sec`, эффекты `audio_fx`/`speed`, текст `USLT`/`SYLT`).
- `POST /api/download/mp4` / `POST /api/jobs/mp4` — скачивание MP4 (YouTube + соцсети) с опциональной обрезкой `start_sec`/`end_sec` и SSE-прогрессом.
