import json
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from pipeline.brief_loader import Brief
from pipeline.cost_tracker import CostTracker, TokenUsage
from pipeline.files import PipelineError, read_json
from pipeline.run_store import RunStore
from pipeline.runner import CORE_STAGES, Stage, execute
from pipeline.settings import data_home, load_settings

ROOT = Path(__file__).resolve().parents[1]
MODEL = "claude-haiku-5-5"


def cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "pipeline.cli", *map(str, args), "--through", "brief"],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )


def test_cli_run_and_resume_reuse_saved_brief(tmp_path):
    brief = tmp_path / "бриф.yaml"
    brief.write_text("id: Защита животных\ntask: Бережное отношение к животным\n", encoding="utf-8")
    home = tmp_path / "data"
    first = cli("run", "--brief", brief, "--lang", "ru", "--home", home)
    assert first.returncode == 0, first.stderr
    result = json.loads(first.stdout)
    assert result["languages"] == ["ru"]
    assert result["run_id"].startswith("zashchita-zhivotnykh-")
    run = Path(result["run_dir"])
    checkpoint = run / "brief/result.json"
    original_mtime = checkpoint.stat().st_mtime_ns
    assert read_json(checkpoint)["task"] == "Бережное отношение к животным"
    assert (home / "cache").is_dir() and (home / "output").is_dir()

    resumed = cli("run", "--resume", result["run_id"], "--brief", brief, "--home", home)
    assert resumed.returncode == 0, resumed.stderr
    assert json.loads(resumed.stdout)["reused_steps"] == ["brief"]
    assert checkpoint.stat().st_mtime_ns == original_mtime
    assert read_json(run / "progress.json")["substep"] == "resume"
    assert read_json(run / "cost.json") == {"total_usd": "0", "calls": []}

    brief.write_text("task: Другая задача\n", encoding="utf-8")
    mismatched = cli("run", "--resume", result["run_id"], "--brief", brief, "--home", home)
    assert mismatched.returncode == 1
    assert "Бриф отличается" in mismatched.stderr
    assert checkpoint.stat().st_mtime_ns == original_mtime


def test_quick_source_fields(tmp_path, monkeypatch):
    facts = tmp_path / "facts.txt"
    facts.write_text("Условные данные для демо", encoding="utf-8")
    from pipeline.cli import main

    monkeypatch.setattr("pipeline.source.read_article", lambda url: {
        "url": url, "title": "Тест", "text": "Проверяемый текст источника",
    })
    assert main([
        "quick", "--url", "https://example.org/source", "--facts", str(facts),
        "--home", str(tmp_path), "--through", "brief",
    ]) == 0
    directory = next((tmp_path / "runs").iterdir())
    brief = read_json(directory / "brief/result.json")
    assert brief["languages"] == ["uz", "ru"]
    assert brief["source_url"] == "https://example.org/source"
    assert brief["facts"] == "Условные данные для демо"


@pytest.mark.parametrize("invalid", [
    {"facts": "Одни факты"},
    {"task": "Демо", "target_duration_sec": True},
    {"task": "Демо", "target_duration_sec": 29},
    {"task": "Демо", "languages": ["ru", "ru"]},
    {"source_url": "file:///etc/passwd"},
])
def test_invalid_briefs_are_rejected(invalid):
    with pytest.raises(ValidationError):
        Brief.model_validate(invalid)


def test_settings_precedence_and_nested_merge(tmp_path, monkeypatch):
    config = tmp_path / "custom.yaml"
    config.write_text("storage:\n  home: saved\ntts:\n  rate: '+4%'\n", encoding="utf-8")
    settings = load_settings(ROOT, config=config)
    assert settings.pipeline.tts["rate"] == "+4%"
    assert settings.pipeline.tts["provider"] == "azure"
    monkeypatch.delenv("PIPELINE_HOME", raising=False)
    assert data_home(ROOT, settings, None) == ROOT / "saved"
    monkeypatch.setenv("PIPELINE_HOME", str(tmp_path / "environment"))
    assert data_home(ROOT, settings, None) == tmp_path / "environment"
    assert data_home(ROOT, settings, tmp_path / "flag") == tmp_path / "flag"


def test_settings_reject_secrets_before_snapshot(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text("tts:\n  gemini:\n    api_key: test-value\n", encoding="utf-8")
    with pytest.raises(PipelineError, match="переменных окружения"):
        load_settings(ROOT, config=config)


def test_resume_preserves_completed_steps_and_cost_after_failure(tmp_path):
    settings = load_settings(ROOT)
    store = RunStore(tmp_path)
    snapshot = store.create(Brief(task="Демо"), settings, lang=None)
    directory = store.directory(snapshot.run_id)
    calls = []

    def script(context, _directory):
        calls.append("script")
        context.cost.record(
            request_id="script-1", role="script_writer", model=MODEL,
            usage=TokenUsage(input_tokens=500, output_tokens=100),
        )
        return {"text": "fixture"}

    def review(context, staging):
        calls.append("review")
        assert context.results["script"] == {"text": "fixture"}
        assert not (staging / "draft.txt").exists()
        (staging / "draft.txt").write_text("temporary result", encoding="utf-8")
        if calls.count("review") == 1:
            raise PipelineError("Сбой тестового шага")
        return {"accepted": True}

    stages = (*CORE_STAGES, Stage("script", "Сценарий", "Ssenariy", script),
              Stage("review", "Проверка", "Tekshiruv", review))
    with pytest.raises(PipelineError, match="Сбой тестового"):
        execute(store, snapshot, stages)
    assert not (directory / "review").exists()
    assert read_json(directory / "progress.json")["status"] == "error"

    with (directory / "progress.jsonl").open("ab") as journal:
        journal.write(b'{"interrupted":')
    result = execute(store, store.load(snapshot.run_id), stages)
    assert result.reused == ["brief", "script"]
    assert calls == ["script", "review", "review"]
    assert result.cost.total_usd == Decimal("0.00010")
    assert len(result.cost.calls) == 1
    events = [json.loads(line) for line in (directory / "progress.jsonl").read_text().splitlines()]
    assert events[-1]["overall_percent"] == 100
    assert (directory / "review/draft.txt").is_file()


def test_lock_and_invalid_run_id(tmp_path):
    store = RunStore(tmp_path)
    snapshot = store.create(Brief(task="Демо"), load_settings(ROOT), lang=None)
    with store.lock(snapshot.run_id), pytest.raises(PipelineError, match="уже выполняется"):
        execute(store, snapshot, CORE_STAGES)
    with pytest.raises(PipelineError, match="Некорректный"):
        store.load("../environment-check")


def test_anthropic_cost_threshold_cache_batch_and_duplicate(tmp_path, caplog):
    llm = load_settings(ROOT).pipeline.llm
    tracker = CostTracker(tmp_path / "cost.json", llm.pricing, warn_prompt_tokens=90_000)
    tracker.initialize()
    before_threshold = TokenUsage(
        input_tokens=90_000, cache_creation_5m_input_tokens=4_000,
        cache_creation_1h_input_tokens=1_000, cache_read_input_tokens=5_000,
        output_tokens=3_000,
    )
    usage = before_threshold.model_copy(update={"input_tokens": 100_000})
    request = {"request_id": "msg-1", "role": "script_writer", "model": MODEL, "usage": usage}

    assert llm.pricing[MODEL].price(before_threshold, batch=False) == Decimal("0.01125")
    first = tracker.record(**request, batch=True)
    assert first.cost_usd == Decimal("0.030625")
    assert tracker.record(**request, batch=True) == first
    assert tracker.report().total_usd == first.cost_usd
    assert len(tracker.report().calls) == 1
    assert "110000 входных токенов" in caplog.text
    with pytest.raises(PipelineError, match="Повторный идентификатор"):
        tracker.record(**request, batch=False)


def test_batch_checkpoints_are_scoped_by_language_and_keep_variants(tmp_path):
    from pipeline.automation import batch

    settings = load_settings(ROOT)
    settings.pipeline.llm.provider = "mock"
    store = RunStore(tmp_path / "data")
    queue = tmp_path / "queue"
    queue.mkdir()
    (queue / "demo.yaml").write_text("task: Помощь бездомным животным\nvariants: 2\n")
    first, = batch(queue, store, settings, lang="uz", through="script_audit")
    repeated, = batch(queue, store, settings, lang="uz", through="script_audit")
    russian, = batch(queue, store, settings, lang="ru", through="script_audit")
    assert first["status"] == "done"
    assert repeated["status"] == "reused"
    assert len(first["variants"]) == 2
    assert repeated["variants"] == first["variants"]
    assert all(store.load(run).brief.languages == ["ru"] for run in russian["variants"])
    assert set(russian["variants"]).isdisjoint(first["variants"])


def test_resumed_run_takes_the_current_claude_models(tmp_path):
    from argparse import Namespace

    from pipeline.cli import resume_run

    current = load_settings(ROOT)
    llm = current.pipeline.llm.model_copy(update={"models": dict.fromkeys(current.pipeline.llm.models,
                                                                          "claude-older-model")})
    older = current.model_copy(update={"pipeline": current.pipeline.model_copy(update={"llm": llm})})
    store = RunStore(tmp_path)
    saved = store.create(Brief(task="Ролик о победе"), older, lang=None)
    args = Namespace(resume=saved.run_id, lang=None, config=None, style=None, brief=None)
    resumed = resume_run(args, store, current)
    assert resumed.settings.pipeline.llm.models == current.pipeline.llm.models
    assert store.load(saved.run_id).settings.pipeline.llm == current.pipeline.llm
    assert resumed.settings.pipeline.footage == older.pipeline.footage


def test_resume_can_redo_a_stage_and_the_stages_after_it(tmp_path):
    from argparse import Namespace

    from pipeline.cli import resume_run

    store = RunStore(tmp_path)
    saved = store.create(Brief(task="Ролик о победе"), load_settings(ROOT), lang=None)
    directory = store.directory(saved.run_id)
    for name in ("brief", "script", "script_audit", "shot_plan"):
        (directory / name).mkdir()
    args = Namespace(resume=saved.run_id, lang=None, config=None, style=None, brief=None, redo="script_audit")
    resume_run(args, store, load_settings(ROOT))
    assert sorted(path.name for path in directory.iterdir() if path.is_dir()) == ["brief", "script"]
    with pytest.raises(PipelineError, match="Неизвестный этап"):
        resume_run(Namespace(**{**vars(args), "redo": "scripts"}), store, load_settings(ROOT))
