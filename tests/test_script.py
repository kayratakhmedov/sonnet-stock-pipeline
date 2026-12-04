from pathlib import Path

import pytest
from pydantic import ValidationError

from pipeline.brief_loader import Brief
from pipeline.llm.schemas import Version
from pipeline.run_store import RunStore
from pipeline.runner import CORE_STAGES, execute
from pipeline.script_writer import SCRIPT_STAGES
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
    assert result["audit"]["status"] == "pass"
    versions = result["script"]["versions"]
    assert [v["language"] for v in versions] == ["uz", "ru"]
    assert len(versions[0]["scenes"]) == len(versions[1]["scenes"])


def test_rejects_cyrillic_uzbek():
    scene = {"voiceover": "Кириллица", "on_screen_text": "Lotin", "visual_intent": "Street"}
    with pytest.raises(ValidationError, match="латиницей"):
        Version(
            language="uz", hook_options=["Birinchi", "Ikkinchi", "Uchinchi"],
            scenes=[scene] * 4, cta="Amal", title="Sarlavha", description="Izoh", hashtags=[],
        )
