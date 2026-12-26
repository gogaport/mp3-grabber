# gogaMedia

Единый приватный веб-сервис и встроенный Telegram-бот для:
- скачивания музыки в **MP3 (до 320 kbps)** с обложками, текстами песен и **ID3v2.3-тегами** (включая альбомы и плейлисты в **ZIP**),
- скачивания видео в **MP4** с **YouTube (до 4K)**, **TikTok**, **Instagram Reels**, **X/Twitter**, **Reddit**, **Pinterest**, **Twitch** и **VK Видео**,
- **расшифровки аудио, голосовых сообщений Telegram, записи с микрофона и видео по ссылке в текст** на базе `faster-whisper` с живым стримингом прогресса, синхронизированным плеером, поиском, редактированием и экспортом в `.txt`, `.srt`, `.vtt`, `.md` и `.json`.

**Онлайн-версия:** https://grabber.gogaportwine.online *(развёрнуто на Hetzner VPS)*

## Возможности

- **Музыка → MP3 (128–320 kbps)** — автоматическое заполнение ID3v2.3 (UTF-16): `Исполнитель`, `Название`, `Альбом`, квадратная обложка 1:1 (600×600 JPEG), текст песни (`USLT` + синхронизированный `SYLT` из LRCLIB) и имя файла `Исполнитель – Название.mp3`.
- **Обрезка и аудио-эффекты** — обрезка по таймкоду (`От` / `До`, включая кнопку «Из плеера») для MP3 и MP4, а также пресеты `Loudnorm`, `Slowed + Reverb (0.85×)`, `Nightcore (1.2×)` и настраиваемая скорость `0.5×–2.0×`.
- **Видео из соцсетей → MP4 / MP3** — YouTube/Shorts (до 4K), TikTok (без водяного знака), Instagram Reels/Posts, X/Twitter, Reddit, Pinterest, Twitch Clips и VK Видео + экспорт субтитров YouTube.
- **Поиск по названию и альбомы в ZIP** — ввод `Исполнитель – Название` (Deezer → Apple Music → SoundCloud, включая анрелизы) и пакетная выгрузка альбомов/плейлистов до 50 треков в ZIP.
- **Расшифровка речи (Whisper)** — 3 способа ввода:
  - **Файл** (Drag & Drop аудио/видео, включая Telegram `.ogg`/`.opus`, до 200 МБ),
  - **Ссылка** (YouTube, Shorts, Reels, TikTok, X, Reddit, Twitch, прямые ссылки с общим `YT_COOKIES_FILE`),
  - **Микрофон** (`MediaRecorder` с визуализатором уровня сигнала и таймером).
  - Живой SSE-прогресс, синхронизированный плеер с регулировкой скорости (`0.75×–2×`), поиск с подсветкой совпадений, inline-редактирование и экспорт (`.txt`, `.srt`, `.vtt`, `.md`, `.json`).
  - Автоматическая выгрузка модели из ОЗУ после простоя (`WHISPER_IDLE_UNLOAD_SEC=300`) — безопасно работает на VPS с 2 ГБ RAM.
- **Встроенный Telegram-бот** — запускается автоматически внутри FastAPI при указании `TELEGRAM_BOT_TOKEN`:
  - музыка → MP3 с обложкой и текстом,
  - видео → кнопки «Видео MP4 / Аудио MP3»,
  - **голосовые сообщения и кружки** → автоматическая расшифровка в текст (с разбивкой на части или отправкой `.txt` для длинных записей).

## Поддерживаемые сервисы

| Площадка | Музыка (MP3) | Альбомы / плейлисты (ZIP) | Видео (MP4) | Расшифровка (Текст) |
| --- | :---: | :---: | :---: | :---: |
| Spotify | ✓ | ✓ | — | — |
| YouTube Music | ✓ | ✓ | — | ✓ |
| SoundCloud | ✓ | ✓ | — | ✓ |
| Яндекс Музыка* | ✓ | ✓ | — | — |
| Apple Music | ✓ | Альбомы | — | — |
| Deezer | ✓ | ✓ | — | — |
| YouTube / Shorts | ✓ | ✓ | ✓ (до 4K + субтитры) | ✓ |
| TikTok (без вотермарки) | ✓ | — | ✓ | ✓ |
| Instagram Reels / Posts | ✓ | — | ✓ | ✓ |
| X / Twitter | ✓ | — | ✓ | ✓ |
| Reddit | ✓ | — | ✓ | ✓ |
| Pinterest | ✓ | — | ✓ | — |
| Twitch Clips | ✓ | — | ✓ | ✓ |
| VK Видео | ✓ | — | ✓ | ✓ |
| Локальные файлы / Микрофон / Telegram Voice | — | — | — | ✓ |

*\*Для серверов за пределами РФ/СНГ (например, Hetzner) Яндекс Музыка может ограничивать доступ по региону — помогает поиск по названию или переменная `YANDEX_PROXY`.*

## Стек и инфраструктура

- **Backend:** Python 3.12, FastAPI, `faster-whisper`, `yt-dlp[default,deno]`, `ffmpeg`, `mutagen`, `Pillow`, `httpx`
- **Frontend:** Vanilla HTML/CSS/JS (сборка UTF-8 ZIP в браузере, PWA, SSE)
- **Хостинг:** Hetzner VPS (Docker Compose или systemd, `https://grabber.gogaportwine.online`)

## Запуск и обновление на VPS (Hetzner)

### Docker Compose (рекомендуется)

```bash
git clone https://github.com/gogaport/mp3-grabber.git
cd mp3-grabber
cp .env.example .env
docker compose up -d --build
```

Кеш моделей Whisper сохраняется в Docker volume `whisper_models` (`/data/models`), поэтому модель не скачивается заново при пересборке контейнера.

Обновление после `git push`:

```bash
cd mp3-grabber
git pull
docker compose up -d --build
```

### Локально / systemd VPS

Требуются Python 3.10+ и установленный `ffmpeg`:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Для systemd VPS рекомендуется указать в `.env` `WHISPER_MODEL_DIR=/opt/mp3-grabber/models`.

Запуск тестов:

```bash
python -m pytest -v
```

## Переменные окружения

Все настройки в [`.env.example`](.env.example) опциональны — базовый функционал работает без ключей.

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `WHISPER_MODEL` | `base` | Модель Whisper (`tiny`, `base`, `small`, `medium`, `large-v3-turbo`) |
| `WHISPER_DEVICE` / `WHISPER_COMPUTE_TYPE` | `cpu` / `int8` | Устройство и квантизация CTranslate2 |
| `WHISPER_CPU_THREADS` | `1` | Количество потоков CPU для Whisper |
| `WHISPER_MODEL_DIR` | `/tmp/gogamedia_models` | Папка кеша моделей (`/opt/mp3-grabber/models` на VPS, `/data/models` в Docker) |
| `WHISPER_IDLE_UNLOAD_SEC` | `300` | Автовыгрузка модели из ОЗУ после простоя (сек; `0` — отключить) |
| `TRANSCRIBE_MAX_FILE_SIZE_MB` / `TRANSCRIBE_MAX_DURATION_SEC` | `200` / `7200` | Лимит размера (МБ) и длительности (сек) для расшифровки |
| `TRANSCRIBE_MAX_CONCURRENT_JOBS` / `TRANSCRIBE_JOB_TTL_SEC` | `1` / `1800` | Лимит параллельных расшифровок и TTL временных файлов |
| `TELEGRAM_BOT_TOKEN` | — | Токен Telegram-бота от `@BotFather` (если пусто — бот отключён) |
| `TELEGRAM_ALLOWED_USERS` | — | Список числовых Telegram ID через запятую (пусто = доступ для всех) |
| `PUBLIC_WEB_URL` | `https://grabber.gogaportwine.online` | Ссылка на веб-версию в подсказках бота |
| `YT_COOKIES_FILE` / `YT_COOKIES_CONTENT` / `YT_COOKIES_BASE64` | — | Cookies YouTube (Netscape) — используются и для MP3/MP4, и для расшифровки по ссылке |
| `YANDEX_PROXY` / `YANDEX_MUSIC_TOKEN` | — | Прокси (RU/СНГ) и OAuth-токен для Яндекс Музыки |

## HTTP API

- `GET /api/health` — статус сервера и компонентов (`service`, `ffmpeg`, `deno`, `whisper`, `whisper_model`, `yt_cookies`, `yandex_proxy`, `telegram_bot`).
- `POST /api/inspect` — разбор ссылки (музыка / альбом / плейлист / видео соцсетей) или текстового запроса.
- `POST /api/lyrics` — поиск обычного и синхронизированного (LRC) текста песни через LRCLIB.
- `POST /api/subtitles` — список языков и экспорт субтитров YouTube (`.txt` / `.srt`).
- `POST /api/download/mp3` — скачивание и тегирование MP3 (обложка, обрезка, эффекты, `USLT`/`SYLT`).
- `POST /api/download/mp4` / `POST /api/jobs/mp4` — скачивание MP4 с обрезкой и SSE-прогрессом.
- `GET /api/transcribe/config` — лимиты, форматы и языки модуля расшифровки.
- `POST /api/transcribe/jobs/upload` / `POST /api/transcribe/jobs/url` — запуск расшифровки файла или ссылки.
- `GET /api/transcribe/jobs/{job_id}` & `/events` — состояние задачи и живой SSE-поток сегментов.
- `GET /api/transcribe/jobs/{job_id}/audio` — стриминг аудио с поддержкой HTTP `Range` (`200`/`206`/`416`).
- `PATCH /api/transcribe/jobs/{job_id}/segments` — сохранение правок текста сегментов.
- `GET /api/transcribe/jobs/{job_id}/export?format=txt|txt_ts|srt|vtt|md|json` — экспорт расшифровки.
- `DELETE /api/transcribe/jobs/{job_id}` — отмена и удаление временных файлов.
