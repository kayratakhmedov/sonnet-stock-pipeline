from itertools import pairwise
from pathlib import Path

import pytest
from pydantic import ValidationError

from pipeline.brief_loader import Brief
from pipeline.cost_tracker import CostTracker
from pipeline.files import read_yaml
from pipeline.llm.schemas import (
    Criterion,
    EditorialAccent,
    LanguageAudit,
    SceneReview,
    ScriptReview,
    StoryReview,
    TransitionReview,
    Version,
)
from pipeline.run_store import RunStore
from pipeline.runner import CORE_STAGES, StageContext, execute
from pipeline.script_writer import (
    SCRIPT_STAGES,
    _check_script,
    _fixture,
    audit_stage,
    check_facts,
    repeated_points,
    script_review_issues,
)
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


def test_narration_longer_than_the_duration_is_sent_back_to_be_cut(tmp_path):
    from pipeline.script_writer import _check_script, spoken_budget

    settings = load_settings(ROOT)
    store = RunStore(tmp_path)
    snapshot = store.create(Brief(task="Помощь бездомным животным", languages=["ru"]), settings, lang="ru")
    run = store.directory(snapshot.run_id)
    context = StageContext(snapshot, run, {"brief": {}}, CostTracker(run / "cost.json", {}, warn_prompt_tokens=90_000))
    script = _fixture(context)
    script.duration_sec = 45
    budget = spoken_budget(context, script.duration_sec, "ru")
    assert budget == int((min(120, script.duration_sec * 1.1) - .18 - 1.3) * 1.12 * 11)
    assert spoken_budget(context, 45, "uz") > spoken_budget(context, 45, "ru")
    assert not [issue for issue in _check_script(context, script) if "знаков" in issue]
    script.versions[0].scenes[0].voiceover = "Финал в Токио. " * (budget // 10)
    issue, = [issue for issue in _check_script(context, script) if "знаков" in issue]
    assert issue.startswith("RU: озвучка") and f"до {budget} знаков" in issue


def test_long_hook_is_named_and_a_dash_is_not_a_word():
    scene = {"voiceover": "Final", "on_screen_text": "Final", "visual_intent": "Tatami"}
    fields = {"language": "uz", "scenes": [scene] * 4, "cta": "Amal", "title": "Sarlavha",
              "description": "Izoh", "hashtags": []}
    with pytest.raises(ValidationError, match="«Abe öz yurtida yuko bilan oldinda edi» \\(uz\\): 7 слов"):
        Version(hook_options=["Videotakror finalni hal qildi", "Abe öz yurtida yuko bilan oldinda edi", "Oltin"],
                **fields)
    Version(hook_options=["Ona bo’lgach — Tokio oltini", "Abe yana yutqazdi — videotakror hal qildi", "Oltin"],
            **fields)


def test_document_graphic_requires_a_source_and_verbatim_evidence(tmp_path):
    settings = load_settings(ROOT)
    store = RunStore(tmp_path)
    snapshot = store.create(Brief(task="Помощь бездомным животным", languages=["ru"]), settings, lang="ru")
    run = store.directory(snapshot.run_id)
    context = StageContext(snapshot, run, {"brief": {}}, CostTracker(run / "cost.json", {}, warn_prompt_tokens=90_000))
    script = _fixture(context)
    scene = script.versions[0].scenes[1]
    scene.accent = EditorialAccent(kind="document", heading="Памятка", evidence="Сохраняйте дистанцию.")
    assert "Сцена 2: нужна точная цитата из источника графики" in _check_script(context, script)
    assert "Сцена 2: для выдержки нужна ссылка на документ" in _check_script(context, script)
    context.results["brief"].update(source_text="Сохраняйте дистанцию.", source_url="https://gov.uz/ru")
    assert not any("цитата" in issue or "выдержка" in issue for issue in _check_script(context, script))


def test_high_scores_cannot_hide_a_mismatched_scene(tmp_path, monkeypatch):
    from pipeline.llm.schemas import FactReport

    settings = load_settings(ROOT)
    store = RunStore(tmp_path)
    snapshot = store.create(Brief(task="Помощь бездомным животным"), settings, lang="ru")
    run = store.directory(snapshot.run_id)
    context = StageContext(snapshot, run, {"brief": {}}, CostTracker(run / "cost.json", {}, warn_prompt_tokens=90_000))
    script = _fixture(context)
    script.duration_sec = 45  # the demo text is voiced slower by the Azure voices than its 32 s
    wrong = script.model_copy(deep=True)
    wrong.versions[0].scenes[1].illustration = "tap"
    context.results["script"] = {"script": wrong.model_dump(), "facts": {"claims": []}}
    criteria = read_yaml(ROOT / "config/audit_rubric.yaml")["criteria"]

    class Auditor:
        def ask(self, role, prompt, payload, schema):
            submitted = payload["script"]["versions"][0]["scenes"]
            decisions = [SceneReview(
                scene=i, outcome="visual_mismatch" if i == 2 and entry["illustration"] == "tap" else "pass",
                evidence=entry["voiceover"], correction="Замените кран на обозначение дистанции" if i == 2 else "",
                visual_evidence="Проверка запланированного изображения",
            ) for i, entry in enumerate(submitted, 1)]
            return ScriptReview(languages=[LanguageAudit(
                language="ru", selected_hook=0, hook_reason="Открытие",
                scores=[Criterion(criterion=c, score=10, reason="Тест") for c in criteria],
                scenes=decisions, corrections=[],
                transitions=[TransitionReview(
                    into_scene=i, previous_quote=left["voiceover"], next_quote=right["voiceover"],
                    reason="Из реплики следует следующее действие", outcome="pass",
                ) for i, (left, right) in enumerate(pairwise(submitted), 2)],
                story=StoryReview(payoff_scene=4, payoff_quote=submitted[3]["voiceover"],
                                  outcome="pass", reason="Ответ на вопрос", language_note="Разговорная речь"),
            )])

    def rewrite(context, corrections, previous):
        assert any("Замените кран" in change for change in corrections)
        return script, FactReport(claims=[])

    monkeypatch.setattr("pipeline.script_writer._client", lambda _: Auditor())
    monkeypatch.setattr("pipeline.script_writer.write_checked", rewrite)
    review = audit_stage(context, run)["audit"]
    assert review["status"] == "pass"
    assert len(review["history"]) == 2
    assert review["history"][0]["languages"][0]["scenes"][1]["outcome"] == "visual_mismatch"


def test_script_review_requires_real_evidence_for_story_payoff_and_transitions(tmp_path):
    settings = load_settings(ROOT)
    store = RunStore(tmp_path)
    snapshot = store.create(Brief(task="Телефонное мошенничество"), settings, lang="uz")
    run = store.directory(snapshot.run_id)
    script = _fixture(StageContext(snapshot, run, {}, CostTracker(run / "cost.json", {}, warn_prompt_tokens=90_000)))
    version, = script.versions
    review = ScriptReview(languages=[LanguageAudit(
        language="uz", selected_hook=0, hook_reason="Начало", corrections=[], scores=[],
        scenes=[SceneReview(scene=i, outcome="pass", evidence=scene.voiceover,
                            visual_evidence="Обоснование") for i, scene in enumerate(version.scenes, 1)],
        story=StoryReview(payoff_scene=4, payoff_quote="Придуманная цитата", outcome="pass",
                          reason="Ответ", language_note="Язык"),
        transitions=[TransitionReview(
            into_scene=i, previous_quote=left.voiceover, next_quote=right.voiceover,
            outcome="weak" if i == 3 else "pass", reason="Нет логической связи",
        ) for i, (left, right) in enumerate(pairwise(version.scenes), 2)],
    )])
    issues = script_review_issues(script, review)
    assert any("точную реплику" in issue for issue in issues)
    assert "UZ переход к сцене 3: Нет логической связи" in issues


def test_editorial_takeaway_detects_repeated_advice_even_with_different_screen_text(tmp_path):
    settings = load_settings(ROOT)
    store = RunStore(tmp_path)
    snapshot = store.create(Brief(task="Помощь бездомным животным"), settings, lang="ru")
    run = store.directory(snapshot.run_id)
    context = StageContext(snapshot, run, {"brief": {}}, CostTracker(run / "cost.json", {}, warn_prompt_tokens=90_000))
    script = _fixture(context)
    earlier, later = script.versions[0].scenes[1:3]
    later.voiceover = "Не подходите вплотную к напуганному животному."
    later.takeaway = earlier.takeaway
    assert repeated_points(script) == ["RU сцена 3 повторяет сцену 2"]


def test_a_plate_credits_the_page_its_quote_comes_from():
    from pydantic import ValidationError

    plate = EditorialAccent(kind="stat", heading="Пауза", value="2+ года", detail="Возвращение в Актау",
                            evidence="после более чем двухлетнего перерыва",
                            source="https://www.uznews.uz/ru/news/113555")
    assert plate.source.startswith("https://www.uznews.uz/")
    with pytest.raises(ValidationError, match="ссылкой на страницу"):
        EditorialAccent(kind="title", heading="Пауза", source="uznews.uz")
