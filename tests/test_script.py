from pathlib import Path

import pytest
from pydantic import ValidationError

from pipeline.brief_loader import Brief
from pipeline.llm.schemas import Version
from pipeline.run_store import RunStore
from pipeline.runner import CORE_STAGES, StageContext, execute
from pipeline.script_writer import SCRIPT_STAGES, check_facts
from pipeline.settings import load_settings

ROOT = Path(__file__).resolve().parents[1]


def test_mock_script_and_fact_audit_are_identified(tmp_path):
    settings = load_settings(ROOT)
    settings.pipeline.llm.provider = "mock"
    store = RunStore(tmp_path)
    snapshot = store.create(Brief(task="Помощь бездомным животным"), settings, lang=None)
    result = execute(store, snapshot, (*CORE_STAGES, *SCRIPT_STAGES))
    assert result.completed[-1] == "script_audit"
    from pipeline.files import read_json
    result = read_json(store.directory(snapshot.run_id) / "script_audit/result.json")
    assert result["audit"]["mode"] == "fixture"
    assert result["audit"]["status"] == "needs_human"
    assert result["audit"]["history"] == []
    assert read_json(store.directory(snapshot.run_id) / "script_audit/fact_check.json")["claims"] == []
    versions = result["script"]["versions"]
    assert [v["language"] for v in versions] == ["uz", "ru"]
    assert len(versions[0]["scenes"]) == len(versions[1]["scenes"])


def test_fact_guard_rejects_scene_omitted_from_full_report(tmp_path, monkeypatch):
    from pipeline.cost_tracker import CostTracker
    from pipeline.llm.schemas import Claim, FactReport
    from pipeline.script_writer import _fixture

    settings = load_settings(ROOT)
    store = RunStore(tmp_path)
    brief = Brief(task="Помощь бездомным животным")
    snapshot = store.create(brief, settings, lang="ru")
    run = store.directory(snapshot.run_id)
    context = StageContext(snapshot, run, {"brief": {}}, CostTracker(run / "cost.json", {}, warn_prompt_tokens=90_000))
    script = _fixture(context)
    title = script.versions[0].title

    class Auditor:
        def ask(self, *args):
            return FactReport(claims=[Claim(language="ru", claim=title, location="title",
                                            classification="not_factual")])

    monkeypatch.setattr("pipeline.script_writer._client", lambda _: Auditor())
    report = check_facts(context, script)
    omitted = [claim.location for claim in report.claims if claim.classification == "unsupported"]
    assert "scene.3.voiceover" in omitted
    assert "cta" in omitted
    assert "title" not in omitted


def test_rejects_cyrillic_uzbek():
    scene = {"voiceover": "Кириллица", "on_screen_text": "Lotin", "visual_intent": "Street"}
    with pytest.raises(ValidationError, match="латиницей"):
        Version(
            language="uz", hook_options=["Birinchi", "Ikkinchi", "Uchinchi"],
            scenes=[scene] * 4, cta="Amal", title="Sarlavha", description="Izoh", hashtags=[],
        )
