"""Bilingual progress strip and elapsed-time view for the press desk."""

import json
import time
from html import escape
from pathlib import Path

STAGES = [
    ({"brief", "script"}, "Сценарий", "Ssenariy"),
    ({"script_audit"}, "Аудит сценария", "Ssenariy auditi"),
    ({"shot_plan", "footage", "editor"}, "Кадры", "Kadrlar"),
    ({"tts"}, "Озвучка", "Ovoz"),
    ({"music", "composition", "render"}, "Монтаж", "Montaj"),
    ({"qc", "final_audit"}, "Проверка", "Tekshiruv"),
    ({"package", "approval"}, "Готово", "Tayyor"),
]
LABELS = {
    "waiting": ("◌", "Ожидает", "Kutilmoqda"),
    "running": ("●", "Выполняется", "Bajarilmoqda"),
    "done": ("✓", "Готово", "Tayyor"),
    "retrying": ("↻", "Исправление", "Tuzatilmoqda"),
    "needs_human": ("◇", "Ждёт решения", "Qaror kutilmoqda"),
    "draft": ("◇", "Черновик", "Qoralama"),
    "error": ("!", "Ошибка", "Xato"),
}


def events(directory: Path) -> list[dict]:
    journal = directory / "progress.jsonl"
    if not journal.exists():
        return []
    rows = journal.read_text(encoding="utf-8").splitlines()
    try:
        return [json.loads(row) for row in rows if row]
    except json.JSONDecodeError:
        return [json.loads(row) for row in rows[:-1] if row]


def _eta(job: dict, past_seconds: list[float], percent: int) -> str:
    if job["status"] != "running":
        return ""
    elapsed = max(0, round(time.time() - job.get("started", time.time())))
    estimated = (sum(past_seconds) / len(past_seconds)) if past_seconds else None
    remaining = (max(0, round(estimated - elapsed)) if estimated else
                 round(elapsed * (100 - percent) / percent) if percent > 5 else None)
    return f" · {elapsed} s" + (f" / ~{remaining} s" if remaining is not None else "")


def strip(entries: list[dict], job: dict, language: str, past_seconds: list[float]) -> str:
    uz = language == "uz"
    selected = entries[-1] if entries else {}
    position = next((i for i, item in enumerate(STAGES) if selected.get("stage") in item[0]), -1)
    stage_states = ["done" if i < position else "waiting" for i in range(len(STAGES))]
    status = job.get("status", "queued")
    if status == "done":
        stage_states = ["done"] * len(STAGES)
    elif status in {"review", "blocked", "error", "draft"}:
        stage_states[max(0, position)] = {"error": "error", "draft": "draft"}.get(status, "needs_human")
    elif position >= 0:
        stage_states[position] = selected.get("status", "running")
    percent = 100 if status in {"done", "draft"} else selected.get("overall_percent", 0)
    segments = []
    for index, (_, ru, uz_title) in enumerate(STAGES):
        state = stage_states[index]
        icon, ru_status, uz_status = LABELS[state]
        class_name = f"segment {state}" + (" current" if index == position else "")
        fill = selected.get("percent", 0) if index == position and state == "running" else 100
        label = escape(uz_title if uz else ru)
        value = escape(uz_status if uz else ru_status)
        segments.append(f'<div class="{class_name}" aria-label="{label} · {value}">'
                        f'<i style="--fill:{fill}%"></i><span>{icon} {label}</span></div>')
    message = selected.get("message_uz" if uz else "message_ru") or (
        "Navbatda" if uz else "В очереди"
    )
    if status == "done":
        message = "Natija tayyor" if uz else "Результат готов"
    if status == "draft":
        message = "Qoralama koʻrib chiqish uchun tayyor" if uz else "Черновик на редакторскую проверку"
    if status in {"review", "blocked"}:
        message = job.get("issue_uz" if uz else "issue", message)
    if status == "error":
        message = job.get("error", message)
    timing = _eta(job, past_seconds, percent)
    action = f'{percent}%{timing}'
    if position in {3, 4} and status == "running":
        latest_language = selected.get("substep", "").upper()
        if latest_language in {"UZ", "RU"}:
            action += f" · {latest_language}"
    stage_percent = selected.get("percent", 0)
    if status == "running":
        action += f" · {'bosqich' if uz else 'этап'} {stage_percent}%"
    return (f'<div class="production" role="status"><div class="strip">{"".join(segments)}</div>'
            f'<div class="progress-summary"><strong>{escape(str(message))}</strong>'
            f'<span>{escape(action)}</span></div></div>')
