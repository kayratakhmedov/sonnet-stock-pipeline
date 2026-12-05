"""Send a review copy and record authorized Telegram approval callbacks."""

import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel

from .files import PipelineError, read_json, write_json
from .packager import latest_manifest, package_status
from .runner import Stage, StageContext

LOGGER = logging.getLogger(__name__)


class Decision(BaseModel):
    status: Literal["approved", "revise"]
    comment: str = ""
    channel: str
    timestamp: str
    version: int | None = None


def save_decision(directory: Path, status: Literal["approved", "revise"],
                  comment: str = "", channel: str = "web", expected_version: int | None = None) -> dict:
    manifest = latest_manifest(directory.parent.parent / "output" / directory.name)
    if status == "approved" and (not manifest or package_status(manifest) != "done"
                                 or expected_version is not None and manifest["version"] != expected_version):
        raise PipelineError("Одобрить можно только текущую версию, прошедшую все проверки")
    payload = Decision(status=status, comment=comment, channel=channel,
                       version=manifest["version"] if manifest else None,
                       timestamp=datetime.now(UTC).isoformat()).model_dump()
    write_json(directory / "approval.json", payload)
    return payload


class Telegram:
    def __init__(self, token: str, chat: str) -> None:
        self.url = f"https://api.telegram.org/bot{token}"
        self.chat = chat

    @classmethod
    def configured(cls) -> "Telegram | None":
        token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
        return cls(token, chat) if token and chat else None

    def send(self, method: str, **kwargs) -> dict:
        try:
            response = httpx.post(f"{self.url}/{method}", timeout=65, **kwargs)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise PipelineError(f"Telegram Bot API: {type(exc).__name__}") from exc
        if not data.get("ok"):
            raise PipelineError(f"Telegram Bot API отклонил {method}")
        return data


def telegram_stage(context: StageContext, directory: Path) -> dict:
    bot = Telegram.configured()
    if not bot:
        return {"status": "skipped"}
    manifest = context.results["package"]
    sent_path = context.run_dir / "telegram_delivery.json"
    sent = read_json(sent_path) if sent_path.exists() else []
    for entry in manifest["versions"]:
        key = entry["path"]
        if key in sent:
            continue
        package = Path(manifest["directory"]) / key
        metadata = read_json(package / "metadata.json")
        label = "Черновик · " if entry["verdict"] == "needs_human" else ""
        actions = [{"text": "Переделать", "callback_data": f"r:{context.snapshot.run_id}"}]
        if package_status(manifest) == "done":
            actions.insert(0, {"text": "Одобрить", "callback_data": f"a:{context.snapshot.run_id}"})
        buttons = {"inline_keyboard": [actions]}
        import json
        try:
            with (package / "video.mp4").open("rb") as video:
                bot.send("sendVideo", files={"video": video}, data={
                    "chat_id": bot.chat, "caption":
                    f"{label}{metadata['title']} · QC {metadata['qc']['status']} · {entry['verdict']}",
                    "reply_markup": json.dumps(buttons),
                })
        except PipelineError:
            LOGGER.warning("Отправка в Telegram прервана. Повторите запуск через --resume")
            raise
        sent.append(key)
        write_json(sent_path, sent)
    return {"status": "awaiting", "sent": sent}


def sync_telegram(home: Path) -> int:
    from .run_store import RunStore

    bot = Telegram.configured()
    if not bot:
        return 0
    store = RunStore(home)
    home.mkdir(parents=True, exist_ok=True)
    index = home / "telegram-updates.json"
    state = read_json(index) if index.exists() else {"offset": 0, "replies": {}}
    updates = bot.send("getUpdates", json={
        "offset": state["offset"], "timeout": 1, "allowed_updates": ["callback_query", "message"],
    })["result"]
    count = 0
    for update in updates:
        callback = update.get("callback_query")
        message = update.get("message")
        if callback and str(callback.get("message", {}).get("chat", {}).get("id")) == bot.chat:
            action, _, run_id = callback.get("data", "").partition(":")
            if action in {"a", "r"}:
                try:
                    with store.lock(run_id) as directory:
                        save_decision(directory, "approved" if action == "a" else "revise",
                                      channel="telegram", expected_version=1)
                except PipelineError as exc:
                    bot.send("answerCallbackQuery", json={"callback_query_id": callback["id"], "text": str(exc)})
                    state["offset"] = update["update_id"] + 1
                    write_json(index, state)
                    continue
                bot.send("answerCallbackQuery", json={"callback_query_id": callback["id"]})
                if action == "r":
                    prompt = bot.send("sendMessage", json={
                        "chat_id": bot.chat, "text": "Что нужно переделать?",
                        "reply_markup": {"force_reply": True},
                    })["result"]
                    state["replies"][str(prompt["message_id"])] = run_id
                count += 1
        if message and str(message.get("chat", {}).get("id")) == bot.chat:
            reply = str(message.get("reply_to_message", {}).get("message_id"))
            if message.get("text") and reply in state["replies"]:
                run_id = state["replies"].pop(reply)
                with store.lock(run_id) as directory:
                    save_decision(directory, "revise", message["text"], channel="telegram")
                count += 1
        state["offset"] = update["update_id"] + 1
        write_json(index, state)
    return count


TELEGRAM_STAGE = Stage("approval", "Одобрение", "Tasdiqlash", telegram_stage)
