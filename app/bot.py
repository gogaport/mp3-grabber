from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Any

import httpx

from app.media import _fetch_cover_bytes, download_tagged_mp3, download_youtube_mp4
from app.services import (
    SERVICE_LABELS,
    SOCIAL_VIDEO_SERVICES,
    detect_service,
    inspect_audio_url,
    validate_url,
)
from app.tagger import prepare_square_cover

logger = logging.getLogger("mp3grabber.bot")

TELEGRAM_MAX_FILE_BYTES = 50 * 1024 * 1024  # Telegram Bot API upload limit (50 MB)
DEFAULT_WEB_URL = "https://grabber.gogaportwine.online"
URL_EXTRACT_RE = re.compile(r"https?://\S+", re.IGNORECASE)
PENDING_LINK_TTL_SEC = 900.0
PENDING_LINK_MAX = 256

# Video links where we ask the user to choose between MP4 video and MP3 audio.
BOT_VIDEO_CHOICE_SERVICES = frozenset({"youtube"}) | SOCIAL_VIDEO_SERVICES

HELP_TEXT = (
    "👋 Привет! Я <b>MP3 Grabber Bot</b>.\n\n"
    "Что я умею:\n"
    "• <b>Музыка → MP3 (320 kbps)</b> с обложкой, тегами и текстом песни (LRCLIB):\n"
    "  Spotify, Яндекс Музыка, YouTube Music, SoundCloud, Apple Music, Deezer\n"
    "• <b>Поиск по названию</b>: просто отправь <code>Исполнитель - Название</code>\n"
    "• <b>Видео → MP4 или MP3</b>:\n"
    "  YouTube / Shorts, TikTok (без водяного знака), Instagram Reels, X/Twitter, Reddit, Pinterest, Twitch, VK Видео\n\n"
    f"🌐 Веб-версия (альбомы ZIP, 4K, обрезка, субтитры): {DEFAULT_WEB_URL}"
)


def parse_allowed_users(raw: str | None) -> set[int]:
    """Parse comma-separated Telegram numeric user IDs into a set (empty = public)."""
    if not raw:
        return set()
    allowed: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        try:
            allowed.add(int(cleaned))
        except ValueError:
            logger.warning("Ignoring invalid TELEGRAM_ALLOWED_USERS entry: %r", cleaned)
    return allowed


def extract_first_url(text: str) -> str:
    m = URL_EXTRACT_RE.search(text or "")
    if not m:
        return ""
    return m.group(0).rstrip(").,;]>'\"")


class TelegramBot:
    """Lightweight async Telegram Bot using httpx long-polling."""

    def __init__(
        self,
        token: str,
        allowed_users: set[int] | None = None,
        web_url: str = DEFAULT_WEB_URL,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.token = token.strip()
        self.api_base = f"https://api.telegram.org/bot{self.token}"
        self.allowed_users: set[int] = set(allowed_users or ())
        self.web_url = web_url.rstrip("/")
        self._external_client = client is not None
        self._client: httpx.AsyncClient = client or httpx.AsyncClient(timeout=45.0)
        self._offset: int = 0
        self._pending_links: dict[str, tuple[float, str]] = {}
        self._active_tasks: set[asyncio.Task[None]] = set()
        self._running = False

    def is_user_allowed(self, user_id: int | None) -> bool:
        if not self.allowed_users:
            return True
        return user_id is not None and user_id in self.allowed_users

    def _store_pending_link(self, url: str) -> str:
        now = time.monotonic()
        for k in [key for key, (exp, _) in self._pending_links.items() if now >= exp]:
            self._pending_links.pop(k, None)
        while len(self._pending_links) >= PENDING_LINK_MAX:
            oldest = min(self._pending_links, key=lambda k: self._pending_links[k][0])
            self._pending_links.pop(oldest, None)
        token = secrets.token_urlsafe(8)
        self._pending_links[token] = (now + PENDING_LINK_TTL_SEC, url)
        return token

    def _get_pending_link(self, token: str) -> str | None:
        entry = self._pending_links.get(token)
        if not entry:
            return None
        exp, url = entry
        if time.monotonic() >= exp:
            self._pending_links.pop(token, None)
            return None
        return url

    async def api_call(
        self,
        method: str,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        timeout: float = 60.0,
    ) -> dict[str, Any]:
        url = f"{self.api_base}/{method}"
        if files:
            resp = await self._client.post(url, data=data or {}, files=files, timeout=timeout)
        else:
            resp = await self._client.post(url, json=data or {}, timeout=timeout)
        body = resp.json()
        if not body.get("ok"):
            desc = body.get("description") or f"HTTP {resp.status_code}"
            raise RuntimeError(f"Telegram API {method} failed: {desc}")
        return body

    async def send_message(
        self,
        chat_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str = "HTML",
    ) -> int | None:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": True,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        res = await self.api_call("sendMessage", data=payload)
        return (res.get("result") or {}).get("message_id")

    async def edit_message(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        try:
            await self.api_call("editMessageText", data=payload)
        except Exception:
            pass

    async def delete_message(self, chat_id: int, message_id: int | None) -> None:
        if not message_id:
            return
        try:
            await self.api_call("deleteMessage", data={"chat_id": chat_id, "message_id": message_id})
        except Exception:
            pass

    async def send_chat_action(self, chat_id: int, action: str) -> None:
        try:
            await self.api_call("sendChatAction", data={"chat_id": chat_id, "action": action}, timeout=10.0)
        except Exception:
            pass

    async def answer_callback(self, callback_id: str, text: str = "") -> None:
        try:
            payload: dict[str, Any] = {"callback_query_id": callback_id}
            if text:
                payload["text"] = text
            await self.api_call("answerCallbackQuery", data=payload, timeout=10.0)
        except Exception:
            pass

    async def _send_mp3_for_query(self, chat_id: int, query: str, status_msg_id: int | None = None) -> None:
        if status_msg_id is None:
            status_msg_id = await self.send_message(chat_id, "🔎 Ищу трек...")
        else:
            await self.edit_message(chat_id, status_msg_id, "🔎 Получаю данные трека...")

        tmp_dir: Path | None = None
        try:
            meta = await inspect_audio_url(query)
            if meta.kind == "collection":
                await self.edit_message(
                    chat_id,
                    status_msg_id,
                    (
                        f"📦 <b>{meta.title}</b> — это альбом/плейлист ({meta.total_count} треков).\n"
                        f"Скачать целиком в ZIP можно в веб-версии:\n{self.web_url}"
                    ),
                )
                return

            label = f"{meta.artist} – {meta.title}" if meta.artist else meta.title
            await self.edit_message(chat_id, status_msg_id, f"⬇️ Скачиваю MP3: <b>{label}</b>...")
            await self.send_chat_action(chat_id, "upload_audio")

            tmp_dir, mp3_path, filename, _, _ = await download_tagged_mp3(
                url=meta.source_url or query,
                title=meta.title,
                artist=meta.artist,
                album=meta.album,
                cover_url=meta.cover_url,
                service=meta.service,
                track_id=meta.track_id,
                duration=meta.duration,
                bitrate=320,
                auto_lyrics=True,
            )

            size = mp3_path.stat().st_size if mp3_path.exists() else 0
            if size > TELEGRAM_MAX_FILE_BYTES:
                mb = size / (1024 * 1024)
                await self.edit_message(
                    chat_id,
                    status_msg_id,
                    (
                        f"⚠️ Аудиофайл весит {mb:.1f} МБ — это больше лимита Telegram для ботов (50 МБ).\n"
                        f"Скачайте напрямую в веб-версии: {self.web_url}"
                    ),
                )
                return

            thumb_bytes: bytes | None = None
            if meta.cover_url:
                raw_cov = await _fetch_cover_bytes(meta.cover_url)
                if raw_cov:
                    try:
                        thumb_bytes = prepare_square_cover(raw_cov, max_size=320)
                    except Exception:
                        thumb_bytes = None

            data: dict[str, Any] = {
                "chat_id": str(chat_id),
                "title": (meta.title or "Track")[:64],
            }
            if meta.artist:
                data["performer"] = meta.artist[:64]
            if meta.duration:
                data["duration"] = str(int(meta.duration))

            files: dict[str, Any] = {
                "audio": (filename, mp3_path.read_bytes(), "audio/mpeg"),
            }
            if thumb_bytes and len(thumb_bytes) <= 200 * 1024:
                files["thumbnail"] = ("cover.jpg", thumb_bytes, "image/jpeg")

            await self.api_call("sendAudio", data=data, files=files, timeout=120.0)
            await self.delete_message(chat_id, status_msg_id)
        except Exception as exc:
            err_msg = str(exc) or "Не удалось скачать трек."
            if status_msg_id:
                await self.edit_message(chat_id, status_msg_id, f"❌ {err_msg}")
            else:
                await self.send_message(chat_id, f"❌ {err_msg}")
        finally:
            if tmp_dir is not None:
                shutil.rmtree(tmp_dir, ignore_errors=True)

    async def _send_mp4_for_url(self, chat_id: int, url: str, status_msg_id: int | None = None) -> None:
        if status_msg_id is None:
            status_msg_id = await self.send_message(chat_id, "🎬 Скачиваю видео (MP4)...")
        else:
            await self.edit_message(chat_id, status_msg_id, "🎬 Скачиваю видео (MP4)...")

        tmp_dir: Path | None = None
        try:
            await self.send_chat_action(chat_id, "upload_video")
            # Prefer 720p first to balance quality with Telegram's 50 MB Bot API file limit.
            tmp_dir, mp4_path, filename = await download_youtube_mp4(url, quality=720)
            size = mp4_path.stat().st_size if mp4_path.exists() else 0

            # If 720p exceeds Telegram's 50 MB limit, automatically try 480p once.
            if size > TELEGRAM_MAX_FILE_BYTES:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                tmp_dir = None
                await self.edit_message(
                    chat_id,
                    status_msg_id,
                    "📦 Видео в 720p больше 50 МБ (лимит Telegram). Пробую 480p...",
                )
                tmp_dir, mp4_path, filename = await download_youtube_mp4(url, quality=480)
                size = mp4_path.stat().st_size if mp4_path.exists() else 0

            if size > TELEGRAM_MAX_FILE_BYTES:
                mb = size / (1024 * 1024)
                await self.edit_message(
                    chat_id,
                    status_msg_id,
                    (
                        f"⚠️ Видео весит {mb:.1f} МБ — превышает лимит Telegram для ботов (50 МБ).\n"
                        f"Скачайте в любом качестве (до 4K) на сайте: {self.web_url}"
                    ),
                )
                return

            data = {
                "chat_id": str(chat_id),
                "supports_streaming": "true",
                "caption": filename.rsplit(".", 1)[0][:200],
            }
            files = {
                "video": (filename, mp4_path.read_bytes(), "video/mp4"),
            }
            await self.api_call("sendVideo", data=data, files=files, timeout=180.0)
            await self.delete_message(chat_id, status_msg_id)
        except Exception as exc:
            err_msg = str(exc) or "Не удалось скачать видео."
            if status_msg_id:
                await self.edit_message(chat_id, status_msg_id, f"❌ {err_msg}")
            else:
                await self.send_message(chat_id, f"❌ {err_msg}")
        finally:
            if tmp_dir is not None:
                shutil.rmtree(tmp_dir, ignore_errors=True)

    async def handle_update(self, update: dict[str, Any]) -> None:
        """Process a single Telegram update (message or callback_query)."""
        if "callback_query" in update:
            cb = update["callback_query"] or {}
            cb_id = str(cb.get("id") or "")
            user_id = (cb.get("from") or {}).get("id")
            msg = cb.get("message") or {}
            chat_id = (msg.get("chat") or {}).get("id")
            message_id = msg.get("message_id")
            cb_data = str(cb.get("data") or "")

            if not self.is_user_allowed(user_id):
                await self.answer_callback(cb_id, "⛔ Доступ ограничен.")
                return

            await self.answer_callback(cb_id)
            if not chat_id:
                return

            parts = cb_data.split(":", 2)
            if len(parts) != 3 or parts[0] != "dl" or parts[1] not in ("mp4", "mp3"):
                return
            action, token = parts[1], parts[2]
            url = self._get_pending_link(token)
            if not url:
                if message_id:
                    await self.edit_message(chat_id, message_id, "⌛ Ссылка устарела — отправьте её ещё раз.")
                return

            if action == "mp4":
                await self._send_mp4_for_url(chat_id, url, status_msg_id=message_id)
            else:
                await self._send_mp3_for_query(chat_id, url, status_msg_id=message_id)
            return

        msg = update.get("message")
        if not isinstance(msg, dict):
            return
        chat_id = (msg.get("chat") or {}).get("id")
        user_id = (msg.get("from") or {}).get("id")
        text = (msg.get("text") or "").strip()
        if not chat_id or not text:
            return

        if not self.is_user_allowed(user_id):
            await self.send_message(chat_id, "⛔ Доступ к этому боту ограничен администратором.")
            return

        lower = text.lower()
        if lower.startswith("/start") or lower.startswith("/help"):
            await self.send_message(chat_id, HELP_TEXT)
            return
        if text.startswith("/"):
            await self.send_message(chat_id, "Отправьте ссылку на трек/видео или напишите «Исполнитель - Название».")
            return

        found_url = extract_first_url(text)
        if found_url:
            try:
                clean_url = validate_url(found_url)
            except ValueError as exc:
                await self.send_message(chat_id, f"❌ {exc}")
                return
            service = detect_service(clean_url)
            if service in BOT_VIDEO_CHOICE_SERVICES:
                token = self._store_pending_link(clean_url)
                svc_label = SERVICE_LABELS.get(service, "Видео")
                keyboard = {
                    "inline_keyboard": [
                        [
                            {"text": "🎬 Видео (MP4)", "callback_data": f"dl:mp4:{token}"},
                            {"text": "🎵 Аудио (MP3)", "callback_data": f"dl:mp3:{token}"},
                        ]
                    ]
                }
                await self.send_message(
                    chat_id,
                    f"🔗 <b>{svc_label}</b> — выберите формат загрузки:",
                    reply_markup=keyboard,
                )
                return
            await self._send_mp3_for_query(chat_id, clean_url)
            return

        # Plain text track search query ("Исполнитель - Название")
        await self._send_mp3_for_query(chat_id, text)

    def _spawn_update_task(self, update: dict[str, Any]) -> None:
        async def _guarded() -> None:
            try:
                await self.handle_update(update)
            except Exception as exc:
                logger.exception("Telegram update handling error: %s", exc)

        task = asyncio.create_task(_guarded())
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)

    async def poll_once(self, timeout_sec: int = 25) -> list[dict[str, Any]]:
        res = await self.api_call(
            "getUpdates",
            data={
                "offset": self._offset,
                "timeout": timeout_sec,
                "allowed_updates": ["message", "callback_query"],
            },
            timeout=timeout_sec + 15.0,
        )
        updates = res.get("result") or []
        for upd in updates:
            uid = upd.get("update_id")
            if isinstance(uid, int) and uid >= self._offset:
                self._offset = uid + 1
        return updates

    async def run_forever(self) -> None:
        self._running = True
        backoff = 2.0
        logger.info(
            "Starting embedded Telegram bot long-polling (allowed_users=%s).",
            len(self.allowed_users) if self.allowed_users else "public",
        )
        try:
            while self._running:
                try:
                    updates = await self.poll_once(timeout_sec=25)
                    backoff = 2.0
                    for upd in updates:
                        self._spawn_update_task(upd)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Telegram polling error (retrying in %.1fs): %s", backoff, exc)
                    await asyncio.sleep(backoff)
                    backoff = min(30.0, backoff * 1.8)
        finally:
            self._running = False

    async def close(self) -> None:
        self._running = False
        for task in list(self._active_tasks):
            if not task.done():
                task.cancel()
        if self._active_tasks:
            await asyncio.gather(*self._active_tasks, return_exceptions=True)
        if not self._external_client:
            await self._client.aclose()


def create_telegram_bot_from_env() -> TelegramBot | None:
    """Create a TelegramBot instance if TELEGRAM_BOT_TOKEN is configured, else return None."""
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        logger.info("TELEGRAM_BOT_TOKEN is not set; embedded Telegram bot is disabled.")
        return None
    allowed = parse_allowed_users(os.getenv("TELEGRAM_ALLOWED_USERS", ""))
    web_url = os.getenv("PUBLIC_WEB_URL", DEFAULT_WEB_URL).strip() or DEFAULT_WEB_URL
    return TelegramBot(token=token, allowed_users=allowed, web_url=web_url)
