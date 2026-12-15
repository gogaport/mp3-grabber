# MP3 Grabber

Сервер и веб-интерфейс для скачивания музыки в **MP3 (до 320 kbps)** с обложкой и корректными **ID3v2.3-тегами** (`Исполнитель – Название`), выгрузки публичных альбомов/плейлистов в **ZIP**, а также скачивания видео с **YouTube в MP4** (до Full HD, 2K и 4K).

## Возможности

- **Треки по ссылке → MP3**: Spotify, Яндекс Музыка, YouTube Music, SoundCloud, Apple Music, Deezer (и другие площадки через `yt-dlp`).
- **Поиск по тексту (`Исполнитель – Название`)**: можно ввести название прямо в поле ссылки — поиск идёт по цепочке **Deezer → Apple Music → SoundCloud** (включая нерелизнутые демки на SoundCloud).
- **Альбомы и плейлисты → ZIP**: вставьте ссылку на открытый альбом или плейлист (Spotify, YouTube Music, SoundCloud, Deezer, Apple Music, Яндекс Музыка), выберите нужные треки и скачайте одним ZIP-архивом с тегами и обложками (до 50 треков за раз).
- **Видео → MP4**: YouTube (`360p`, `480p`, `720p`, **1080p Full HD**, **1440p 2K**, **2160p 4K**, включая 21:9 и Shorts).
- **Точный подбор аудио**: для метаданных без прямого потока используется связка **Song.link (Odesli)** по ISRC + проверка совпадения исполнителя, названия и длительности на YouTube/SoundCloud.

### Что записывается в MP3

- `ID3v2.3` (UTF-16) — стабильно читается плеерами, мобильными ОС и мессенджерами.
- `TPE1` / `TPE2` (исполнители), `TIT2` (название), `TALB` (альбом).
- `APIC` (обложка Front Cover, центрируется и обрезается в квадрат 1:1 JPEG до 600×600).
- Имя файла: `Исполнитель – Название.mp3`.
- Перед скачиванием можно отредактировать теги, выбрать битрейт (128 / 192 / 256 / 320 kbps) и загрузить свою обложку.

## Деплой

**GitHub Pages** хостит только статику (HTML/CSS/JS) и не запускает `Python`, `yt-dlp`, `deno` и `ffmpeg`. Проект работает в двух вариантах:

1. **Один сервер (Docker / Render / Railway / VPS)**
   Контейнер из [`Dockerfile`](Dockerfile) (или [`render.yaml`](render.yaml)) запускает FastAPI, который сам раздаёт и API, и интерфейс из папки `docs/`.
2. **Фронтенд на GitHub Pages + бэкенд отдельно**
   - Включите **Settings → Pages → Branch: `main`, Folder: `/docs`**.
   - Разверните бэкенд через Docker / Render и укажите его URL в [`docs/config.js`](docs/config.js) (`window.MP3_GRABBER_API_BASE`) или через кнопку **«Сервер»** в интерфейсе.

## Быстрый запуск локально

Требуется Python 3.10+ и `ffmpeg` (`deno` ставится автоматически вместе с `yt-dlp[default,deno]`).

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Откройте `http://localhost:8000`. Проверка тестами: `python -m pytest`.

## Запуск через Docker

```bash
docker compose up -d --build
```

## Настройки (`.env`)

Из коробки сервис работает **без ключей**. Все переменные в [`.env.example`](.env.example) опциональны:

- `YT_COOKIES_FILE` / `YT_COOKIES_CONTENT` / `YT_COOKIES_BASE64` — cookies YouTube (формат Netscape) для обхода проверки бота на облачных IP и доступа к 2K/4K. На Render достаточно загрузить Secret File с именем `cookies.txt` — он подхватывается автоматически из `/etc/secrets/cookies.txt`.
- `YANDEX_PROXY` — HTTP или SOCKS5 прокси с RU/СНГ IP (например `socks5://user:pass@host:1080`) для ссылок Яндекс Музыки на зарубежных серверах. Без него ссылки ЯМ могут блокироваться по гео, но любой трек можно найти текстом (`Исполнитель – Название`).
- `YANDEX_MUSIC_TOKEN` — OAuth-токен Яндекс Музыки для прямого скачивания MP3 с Яндекса.
- `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET` — опциональные ключи Spotify API (без них работает встроенный парсер).
- `CORS_ORIGINS` — разрешённые домены для CORS (по умолчанию `*`).
- Лимиты сервера (защита от стримов и гигантских файлов): `MAX_AUDIO_DURATION_SEC` (`1800`), `MAX_AUDIO_SIZE_MB` (`150`), `MAX_VIDEO_DURATION_SEC` (`7200`), `MAX_VIDEO_SIZE_MB` (`1500`), `MAX_CONCURRENT_DOWNLOADS` (`2`), `MAX_PLAYLIST_TRACKS` (`50`).
