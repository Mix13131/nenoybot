"""Bounded Telegram transport for the separate coach, with sanitized failures."""
from __future__ import annotations

import logging
from typing import Any

import httpx

from app_v2.adapters.telegram_archive import group_delivery_matches_thread


_SAFE_TELEGRAM_METHODS = frozenset({
    "sendMessage", "getMe", "getFile", "setMySettings", "getChat", "getChatMember",
    "getChatAdministrators", "getWebhookInfo", "setWebhook", "setMyCommands",
})
_SAFE_TELEGRAM_REASONS = frozenset({
    "telegram_token_missing", "telegram_http_error", "telegram_api_rejected",
    "telegram_result_unknown", "invalid_output_text", "invalid_output_scope",
    "invalid_output_topic", "invalid_reply_message", "telegram_identity_unknown",
    "telegram_group_reading_settings_rejected", "telegram_group_reading_settings_not_verified",
    "configured_chat_is_not_a_group", "bot_not_in_configured_group",
    "bot_cannot_receive_ordinary_group_messages", "telegram_existing_webhook_unknown",
    "telegram_webhook_belongs_to_another_deployment", "telegram_webhook_rejected",
    "telegram_webhook_not_verified", "history_author_identity_unverified",
    "history_administrators_unverified", "history_author_not_in_verified_administrators",
    "telegram_commands_rejected",
    "telegram_file_missing", "telegram_file_unavailable", "telegram_file_too_large",
    "telegram_file_path_invalid", "telegram_file_download_failed",
})


class CoachTelegramError(RuntimeError):
    """No token-bearing URL, provider response or participant text in the error."""

    def __init__(self, reason: str, *, method: str | None = None, http_status: int | None = None):
        super().__init__(reason)
        self.reason_code = reason if reason in _SAFE_TELEGRAM_REASONS else "telegram_error"
        self.method = method if method in _SAFE_TELEGRAM_METHODS else None
        self.http_status = http_status if type(http_status) is int and 100 <= http_status <= 599 else None


class CoachTelegramClient:
    def __init__(self, token: str, *, client: Any | None = None, timeout_seconds: float = 10.0):
        if not token:
            raise CoachTelegramError("telegram_token_missing")
        self._token = token
        self._owns_client = client is None
        self._client = client or httpx.Client(timeout=timeout_seconds, follow_redirects=False)
        # One import may verify several authors. Store only IDs and bot flags,
        # never the administrator names or other profile fields.
        self._history_administrators: dict[int, dict[int, bool]] = {}
        for name in ("httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.WARNING)

    def close(self):
        if self._owns_client:
            self._client.close()

    def _call(self, method: str, body: dict[str, Any]):
        http_status = None
        try:
            response = self._client.post(f"https://api.telegram.org/bot{self._token}/{method}", json=body)
            http_status = response.status_code
            if response.status_code >= 400:
                raise CoachTelegramError("telegram_http_error", method=method, http_status=http_status)
            payload = response.json()
            if not isinstance(payload, dict) or payload.get("ok") is not True:
                raise CoachTelegramError("telegram_api_rejected", method=method, http_status=http_status)
            return payload.get("result")
        except CoachTelegramError:
            raise
        except Exception:
            # Even chaining an httpx exception can reveal its credential-bearing URL.
            raise CoachTelegramError("telegram_result_unknown", method=method, http_status=http_status) from None

    def send(self, output):
        text = output.text
        if not isinstance(text, str) or not text.strip() or len(text.encode("utf-16-le")) // 2 > 4096:
            raise CoachTelegramError("invalid_output_text")
        if type(output.chat_id) is not int or output.chat_id >= 0:
            raise CoachTelegramError("invalid_output_scope")
        if type(output.message_thread_id) is not int or output.message_thread_id <= 0:
            raise CoachTelegramError("invalid_output_topic")
        body = {
            "chat_id": output.chat_id,
            "text": text, "link_preview_options": {"is_disabled": True},
        }
        # Canonical root 1 is General in a forum and the ordinary group itself.
        # Telegram expects no explicit topic argument for that destination.
        if output.message_thread_id != 1:
            body["message_thread_id"] = output.message_thread_id
        if output.request_message_id is not None:
            if type(output.request_message_id) is not int or output.request_message_id <= 0:
                raise CoachTelegramError("invalid_reply_message")
            body["reply_parameters"] = {"message_id": output.request_message_id}
        result = self._call("sendMessage", body)
        if not isinstance(result, dict) or type(result.get("message_id")) is not int or result["message_id"] <= 0:
            raise CoachTelegramError("telegram_result_unknown")
        if (not isinstance(result.get("chat"), dict) or result["chat"].get("id") != output.chat_id
                or not group_delivery_matches_thread(result, output.message_thread_id)):
            raise CoachTelegramError("telegram_result_unknown")
        return result

    def download_file(self, file_id: str, *, max_bytes: int = 12_000_000) -> tuple[bytes, str]:
        """GetFile -> bounded HTTPS download, never log token/path/response body.

        The Bot API download ceiling is 20 MB. Only the Telegram-owned host is
        contacted, redirects are refused and bytes are held in memory only.
        """
        import re
        if not isinstance(file_id, str) or not 0 < len(file_id) <= 2048:
            raise CoachTelegramError("telegram_file_missing")
        if type(max_bytes) is not int or not 0 < max_bytes <= 20_000_000:
            raise CoachTelegramError("telegram_file_too_large")
        info = self._call("getFile", {"file_id": file_id})
        if not isinstance(info, dict):
            raise CoachTelegramError("telegram_file_unavailable")
        size = info.get("file_size")
        if size is not None and (type(size) is not int or size < 0 or size > max_bytes):
            raise CoachTelegramError("telegram_file_too_large")
        path = info.get("file_path")
        if (not isinstance(path, str) or len(path) > 300 or
                re.fullmatch(r"[A-Za-z0-9_./+-]+", path) is None or
                path.startswith("/") or ".." in path or "//" in path):
            raise CoachTelegramError("telegram_file_path_invalid")
        try:
            # iter_bytes has a cap even when Telegram omits file_size.
            with self._client.stream(
                "GET", f"https://api.telegram.org/file/bot{self._token}/{path}",
                follow_redirects=False,
            ) as response:
                if response.status_code != 200:
                    raise CoachTelegramError("telegram_file_download_failed")
                data = bytearray()
                for chunk in response.iter_bytes():
                    if len(data) + len(chunk) > max_bytes:
                        raise CoachTelegramError("telegram_file_too_large")
                    data.extend(chunk)
            if not data:
                raise CoachTelegramError("telegram_file_unavailable")
            return bytes(data), path
        except CoachTelegramError:
            raise
        except Exception:
            raise CoachTelegramError("telegram_file_download_failed") from None

    def get_me(self) -> dict[str, Any]:
        result = self._call("getMe", {})
        if not isinstance(result, dict) or result.get("is_bot") is not True or type(result.get("id")) is not int:
            raise CoachTelegramError("telegram_identity_unknown")
        return result

    def configure_group_reading(self) -> dict[str, Any]:
        """Enable joined-group access, leaving every unrelated bot setting alone.

        Bot API 10.5 supports these settings directly. This method is called only
        by the explicit installation flow, after identity and DB checks.
        """
        result = self._call("setMySettings", {
            "can_join_groups": True, "can_read_all_group_messages": True,
        })
        if result is not True:
            raise CoachTelegramError("telegram_group_reading_settings_rejected")
        identity = self.get_me()
        if (identity.get("can_join_groups") is not True
                or identity.get("can_read_all_group_messages") is not True):
            raise CoachTelegramError("telegram_group_reading_settings_not_verified")
        return identity

    def check_group_access(self, *, chat_id: int, bot_user_id: int, can_read_all_group_messages: bool):
        chat = self._call("getChat", {"chat_id": chat_id})
        if not isinstance(chat, dict) or chat.get("id") != chat_id or chat.get("type") not in {"group", "supergroup"}:
            raise CoachTelegramError("configured_chat_is_not_a_group")
        member = self._call("getChatMember", {"chat_id": chat_id, "user_id": bot_user_id})
        if not isinstance(member, dict) or member.get("status") not in {"member", "administrator", "creator"}:
            raise CoachTelegramError("bot_not_in_configured_group")
        if member["status"] == "member" and not can_read_all_group_messages:
            raise CoachTelegramError("bot_cannot_receive_ordinary_group_messages")

    def configure_webhook(self, *, public_base_url: str, secret: str):
        expected = public_base_url.rstrip("/") + "/webhooks/telegram"
        existing = self._call("getWebhookInfo", {})
        if not isinstance(existing, dict) or not isinstance(existing.get("url"), str):
            raise CoachTelegramError("telegram_existing_webhook_unknown")
        if existing["url"] and existing["url"] != expected:
            raise CoachTelegramError("telegram_webhook_belongs_to_another_deployment")
        result = self._call("setWebhook", {
            "url": expected, "secret_token": secret,
            "allowed_updates": ["message", "edited_message", "my_chat_member"], "drop_pending_updates": False,
        })
        if result is not True:
            raise CoachTelegramError("telegram_webhook_rejected")
        info = self._call("getWebhookInfo", {})
        if not isinstance(info, dict) or info.get("url") != expected:
            raise CoachTelegramError("telegram_webhook_not_verified")
        return {"verified": True, "pending_update_count": info.get("pending_update_count", 0),
                "last_error_present": bool(info.get("last_error_message"))}

    def history_author_is_human(self, *, chat_id: int, user_id: int) -> bool:
        """Desktop exports omit is_bot; verify identity instead of guessing names."""
        try:
            member = self._call("getChatMember", {"chat_id": chat_id, "user_id": user_id})
        except CoachTelegramError as exc:
            # Telegram guarantees other-user lookup only for bot admins. An
            # explicitly returned administrator identity is equally concrete
            # evidence; absence from this list proves nothing about an author.
            if (exc.method != "getChatMember" or exc.reason_code != "telegram_http_error"
                    or exc.http_status not in {400, 403}):
                raise
            administrators = self._history_administrator_identities(chat_id)
            if user_id not in administrators:
                raise CoachTelegramError("history_author_not_in_verified_administrators",
                                         method="getChatAdministrators") from None
            return not administrators[user_id]
        user = member.get("user") if isinstance(member, dict) else None
        if (not isinstance(user, dict) or type(user.get("id")) is not int
                or user["id"] != user_id or type(user.get("is_bot")) is not bool):
            raise CoachTelegramError("history_author_identity_unverified", method="getChatMember")
        return not user["is_bot"]

    def _history_administrator_identities(self, chat_id: int) -> dict[int, bool]:
        if chat_id in self._history_administrators:
            return self._history_administrators[chat_id]
        result = self._call("getChatAdministrators", {"chat_id": chat_id, "return_bots": True})
        if not isinstance(result, list):
            raise CoachTelegramError("history_administrators_unverified", method="getChatAdministrators")
        identities: dict[int, bool] = {}
        for member in result:
            user = member.get("user") if isinstance(member, dict) else None
            if (not isinstance(member, dict) or member.get("status") not in {"creator", "administrator"}
                    or not isinstance(user, dict) or type(user.get("id")) is not int
                    or not 0 < user["id"] < 2**63 or type(user.get("is_bot")) is not bool
                    or user["id"] in identities):
                raise CoachTelegramError("history_administrators_unverified", method="getChatAdministrators")
            identities[user["id"]] = user["is_bot"]
        self._history_administrators[chat_id] = identities
        return identities

    def configure_commands(self):
        # Natural language is the participant interface. Existing slash aliases
        # remain compatible, but installation does not present a command form.
        result = self._call("setMyCommands", {"commands": []})
        if result is not True:
            raise CoachTelegramError("telegram_commands_rejected")
