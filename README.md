# MP3 Grabber

Сервер и веб-интерфейс для скачивания треков в **MP3 (до 320 kbps)** с обложкой и корректными **ID3v2.3-тегами** (`Исполнитель – Название`), а также видео с **YouTube в MP4** (до Full HD, 2K и 4K).

## Поддерживаемые сервисы

- **Музыка → MP3**: Spotify, Яндекс Музыка, YouTube Music, SoundCloud, Apple Music, Deezer (плюс YouTube и другие площадки через `yt-dlp`).
- **Видео → MP4**: YouTube (360p, 480p, 720p, **1080p Full HD** по умолчанию, **1440p 2K**, **2160p 4K**).

### Что записывается в MP3

- `ID3v2.3` (UTF-16) — стабильно читается плеерами, мобильными ОС и мессенджерами.
- `TPE1` / `TPE2` (исполнители через запятую), `TIT2` (название), `TALB` (альбом).
- `APIC` (обложка Front Cover, автоматически центрируется и обрезается в квадрат 1:1 JPEG до 600×600).
- Имя файла: `Исполнитель – Название.mp3`.
- В интерфейсе есть предпросмотр трека и возможность подправить теги или загрузить свою обложку перед скачиванием.

## Как быть с GitHub Pages?

**GitHub Pages** хостит только статические файлы (HTML/CSS/JS) и не умеет запускать `Python`, `yt-dlp` и `ffmpeg`. Поэтому проект устроен так, что работает в обоих вариантах:

1. **Проще всего — один сервер (VPS / Docker / Render / Railway / Fly.io)**
   Запустите контейнер из `Dockerfile`: FastAPI сам раздаёт и API, и сайт из папки `docs/` на одном адресе.
2. **Фронтенд на GitHub Pages + бэкенд на сервере (например, бесплатный Render)**
   - В настройках репозитория GitHub включите **Settings → Pages → Branch: `main`, Folder: `/docs`**.
   - Разверните бэкенд (например, подключив этот же репозиторий к [Render](https://render.com) — `render.yaml` уже готов, или на свой VPS через Docker).
   - Укажите URL бэкенда в [`docs/config.js`](docs/config.js) (`window.MP3_GRABBER_API_BASE = "https://your-backend.onrender.com"`) или прямо в интерфейсе сайта через кнопку **«Сервер»** в правом верхнем углу.

## Быстрый запуск локально

Требуется Python 3.10+ и `ffmpeg`.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Откройте `http://localhost:8000`.

## Запуск через Docker

```bash
docker compose up -d --build
```

## Опциональные настройки (`.env`)

Из коробки сервис работает **без ключей**: для Spotify и Яндекс Музыки подтягиваются оригинальные метаданные и обложка, а аудио автоматически подбирается на YouTube Music.

При желании можно добавить в `.env`:

- `YANDEX_MUSIC_TOKEN` — OAuth-токен Яндекс Музыки для прямого скачивания оригинального MP3 с Яндекса.
- `YT_COOKIES_FILE` — путь к файлу `cookies.txt` (формат Netscape), если на облачном VPS YouTube просит авторизацию / проверку бота.
- `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET` — опциональные ключи Spotify API (без них работает встроенный парсер Spotify Embed).
- `CORS_ORIGINS` — разрешённые домены для CORS (по умолчанию `*`, можно сузить до `https://<user>.github.io`).
