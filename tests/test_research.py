from itertools import pairwise
from pathlib import Path

import pytest

from pipeline.brief_loader import Brief
from pipeline.cost_tracker import CostTracker
from pipeline.files import read_yaml
from pipeline.llm.schemas import (
    Claim,
    Criterion,
    FactReport,
    LanguageAudit,
    SceneReview,
    ScriptReview,
    StoryReview,
    TransitionReview,
)
from pipeline.research import ResearchDigest, ResearchFact, VideoLead, topic_research
from pipeline.run_store import RunStore
from pipeline.runner import StageContext
from pipeline.script_writer import _fixture, audit_stage, check_facts
from pipeline.settings import load_settings

ROOT = Path(__file__).resolve().parents[1]
EXCERPT = "С 1 марта 2026 года заявление на субсидию принимается только через my.gov.uz."


def _context(tmp_path, task="Помощь бездомным животным", lang="ru"):
    store = RunStore(tmp_path)
    snapshot = store.create(Brief(task=task), load_settings(ROOT), lang=lang)
    run = store.directory(snapshot.run_id)
    return StageContext(snapshot, run, {"brief": {}}, CostTracker(run / "cost.json", {}, warn_prompt_tokens=90_000))


def test_topic_research_keeps_cited_facts_and_only_seen_video_links(tmp_path, monkeypatch):
    context = _context(tmp_path)
    found = {
        "text": "Report. Video: https://youtu.be/abcdefghijk and https://kun.uz/news/video-report",
        "sources": [{"url": "https://kun.uz/news/video-report", "title": "Kun.uz", "page_age": "2026-11-30"}],
        "citations": [{"url": "https://gov.uz/news/1", "title": "Gov", "cited_text": EXCERPT}],
    }
    digest = ResearchDigest(
        summary="Subsidy applications move online.", angles=["Deadline"], freshness="November 2026",
        facts=[ResearchFact(statement="Applications only online from March 2026", citation=0),
               ResearchFact(statement="Uncited claim", citation=7)],
        videos=[VideoLead(url="https://www.youtube.com/shorts/abcdefghijk", publisher="UzA"),
                VideoLead(url="https://kun.uz/news/video-report", shows="Office queue"),
                VideoLead(url="https://invented.example/video.mp4")],
    )

    class Desk:
        def research(self, role, instruction, payload, **limits):
            assert role == "research" and "brief" in payload and limits["max_searches"] > 0
            return found

        def ask(self, role, instruction, payload, schema):
            assert payload["citations"][0]["cited_text"] == EXCERPT
            return digest

    monkeypatch.setattr("pipeline.research.Claude", lambda *_: Desk())
    result = topic_research(context, {"task": "Субсидии", "source_url": "https://gov.uz/news/1"})
    assert result["status"] == "ok"
    assert result["facts"] == [{"statement": "Applications only online from March 2026",
                                "excerpt": EXCERPT, "url": "https://gov.uz/news/1"}]
    assert [video["url"] for video in result["videos"]] == [
        "https://www.youtube.com/watch?v=abcdefghijk", "https://kun.uz/news/video-report"]
    assert result["videos"][0]["platform"] == "youtube"


def test_research_failure_leaves_the_brief_sources_in_charge(tmp_path, monkeypatch):
    from pipeline.files import PipelineError

    class Offline:
        def research(self, *args, **kwargs):
            raise PipelineError("network")

    monkeypatch.setattr("pipeline.research.Claude", lambda *_: Offline())
    result = topic_research(_context(tmp_path), {"task": "Тема"})
    assert result["status"] == "unavailable" and result["facts"] == []


def test_fact_guard_accepts_cited_research_and_elided_quotations(tmp_path, monkeypatch):
    context = _context(tmp_path)
    script = _fixture(context)
    version = script.versions[0]
    version.scenes[1].voiceover = "С марта 2026 года заявление подают только онлайн."
    context.results["research"] = {"status": "ok", "facts": [{"statement": "Online only", "excerpt": EXCERPT,
                                                              "url": "https://gov.uz/news/1"}]}

    class Guard:
        def ask(self, role, prompt, payload, schema):
            assert payload["research_excerpts"] == [{"excerpt": EXCERPT, "url": "https://gov.uz/news/1"}]
            claims = []
            for location, text in payload["fields_by_language"]["ru"].items():
                if location == "scene.2.voiceover":
                    claims.append(Claim(language="ru", location=f"ru.{location}", claim=text, classification="supported",
                                        evidence="«С 1 марта 2026 года заявление… только через my.gov.uz»"))
                else:
                    claims.append(Claim(language="ru", location=location, claim=text,
                                        classification="general_knowledge"))
            return FactReport(claims=claims)

    monkeypatch.setattr("pipeline.script_writer._client", lambda _: Guard())
    report = check_facts(context, script)
    unsupported = {claim.location for claim in report.claims if claim.classification == "unsupported"}
    assert "scene.2.voiceover" not in unsupported
    assert not unsupported


def test_fields_the_fact_guard_skipped_are_checked_in_a_second_pass(tmp_path, monkeypatch):
    context = _context(tmp_path)
    script = _fixture(context)
    asked = []

    class Guard:
        def ask(self, role, prompt, payload, schema):
            fields = payload["fields_by_language"]["ru"]
            asked.append(set(fields))
            return FactReport(claims=[
                Claim(language="ru", location=location, claim=text, classification="not_factual")
                for location, text in fields.items() if len(asked) > 1 or location != "description"])

    monkeypatch.setattr("pipeline.script_writer._client", lambda _: Guard())
    report = check_facts(context, script)
    assert asked[1] == {"description"}
    assert not any(location.startswith("hashtag") for location in asked[0])
    assert not [claim for claim in report.claims if claim.classification == "unsupported"]


def test_reviewer_quote_slips_get_a_second_review_instead_of_a_rewrite(tmp_path, monkeypatch):
    context = _context(tmp_path)
    script = _fixture(context)
    script.duration_sec = 45  # the demo text is voiced slower by the Azure voices than its 32 s
    context.results["script"] = {"script": script.model_dump(), "facts": {"claims": []}}
    criteria = read_yaml(ROOT / "config/audit_rubric.yaml")["criteria"]
    calls = []

    class Producer:
        def ask(self, role, prompt, payload, schema):
            calls.append(payload["review_corrections"])
            scenes = payload["script"]["versions"][0]["scenes"]
            sloppy = len(calls) == 1
            return ScriptReview(languages=[LanguageAudit(
                language="ru", selected_hook=1, hook_reason="Конкретнее", corrections=[],
                scores=[Criterion(criterion=c, score=9, reason="Якорь 9") for c in criteria],
                scenes=[SceneReview(scene=i, outcome="pass", visual_evidence="Кадр показывает действие",
                                    evidence="пересказ" if sloppy else scene["voiceover"])
                        for i, scene in enumerate(scenes, 1)],
                transitions=[TransitionReview(into_scene=i, previous_quote=left["voiceover"],
                                              next_quote=right["voiceover"], outcome="pass", reason="Следствие")
                             for i, (left, right) in enumerate(pairwise(scenes), 2)],
                story=StoryReview(payoff_scene=len(scenes), payoff_quote=scenes[-1]["voiceover"],
                                  outcome="pass", reason="Ответ", language_note="Живая речь"),
            )])

    def rewrite(*_):
        raise AssertionError("A sound script must not be rewritten because of the reviewer's quotes")

    monkeypatch.setattr("pipeline.script_writer._client", lambda _: Producer())
    monkeypatch.setattr("pipeline.script_writer.write_checked", rewrite)
    result = audit_stage(context, context.run_dir)
    assert result["audit"]["status"] == "pass"
    assert len(calls) == 2 and calls[0] == [] and any("точная цитата" in item for item in calls[1])
    assert result["audit"]["selected"] == {"ru": 1}


def test_stock_phrases_are_flagged_in_both_languages(tmp_path):
    from pipeline.script_writer import cliche_issues

    script = _fixture(_context(tmp_path))
    ru = script.versions[0]
    ru.scenes[1].voiceover = "Важно отметить: данная мера осуществляется поэтапно."
    ru.cta = "Подайте заявку на my.gov.uz до 1 марта."
    issues = cliche_issues(script)
    assert issues == ["RU сцена 2: убрать штамп «важно отметить», сказать конкретно"]
    ru.scenes[1].voiceover = "С марта заявку подают только онлайн. Данные проверят за три дня."
    assert cliche_issues(script) == []
    uz = ru.model_copy(update={"language": "uz", "title": "Shuni ta'kidlash kerakki, ariza onlayn"})
    script.versions.append(uz)
    assert cliche_issues(script) == ["UZ заголовок: убрать штамп «şuni ta’kidlaş kerak», сказать конкретно"]
    uz.title = "Şuni ta’kidlaş kerakki, ariza onlayn"
    assert len(cliche_issues(script)) == 1
    uz.title = "Шуни таъкидлаш керакки, ариза онлайн"
    assert len(cliche_issues(script)) == 1


def test_unreadable_source_page_falls_through_to_research(monkeypatch):
    from types import SimpleNamespace

    from pipeline import source
    from pipeline.files import PipelineError
    from pipeline.runner import prepare_brief

    def thin(_url):
        raise PipelineError("На странице слишком мало основного текста")

    monkeypatch.setattr(source, "read_article", thin)
    with_facts = Brief(task="Ролик о победе", facts="- Финал 5 декабря", source_url="https://example.org/news")
    data = prepare_brief(SimpleNamespace(snapshot=SimpleNamespace(brief=with_facts)), None)
    assert data["source_checked"] and "мало основного текста" in data["source_error"]
    assert "source_text" not in data

    bare = Brief(source_url="https://example.org/news")
    with pytest.raises(PipelineError):
        prepare_brief(SimpleNamespace(snapshot=SimpleNamespace(brief=bare)), None)


@pytest.mark.parametrize(("error", "issue"), [
    ("Fact Guard остановил сценарий после двух исправлений. ru scene.8", "не прошла проверку фактов"),
    ("invalid", "нарушила правила формата"),
])
def test_failed_audit_rewrite_keeps_the_checked_script(tmp_path, monkeypatch, error, issue):
    from pipeline.files import InvalidOutput, PipelineError

    context = _context(tmp_path)
    script = _fixture(context)
    context.results["script"] = {"script": script.model_dump(), "facts": {"claims": []}}
    criteria = read_yaml(ROOT / "config/audit_rubric.yaml")["criteria"]

    class Reviewer:
        def ask(self, role, prompt, payload, schema):
            scenes = payload["script"]["versions"][0]["scenes"]
            return ScriptReview(languages=[LanguageAudit(
                language="ru", selected_hook=0, hook_reason="Конкретнее", corrections=["Усилить финал"],
                scores=[Criterion(criterion=c, score=4, reason="Слабо") for c in criteria],
                scenes=[SceneReview(scene=i, outcome="pass", visual_evidence="Кадр показывает действие",
                                    evidence=scene["voiceover"]) for i, scene in enumerate(scenes, 1)],
                transitions=[TransitionReview(into_scene=i, previous_quote=left["voiceover"],
                                              next_quote=right["voiceover"], outcome="pass", reason="Следствие")
                             for i, (left, right) in enumerate(pairwise(scenes), 2)],
                story=StoryReview(payoff_scene=len(scenes), payoff_quote=scenes[-1]["voiceover"],
                                  outcome="pass", reason="Ответ", language_note="Живая речь"),
            )])

    def unverifiable(*_):
        if error == "invalid":
            raise InvalidOutput("Claude вернул некорректный JSON для роли script_writer: хук длиннее шести слов")
        raise PipelineError(error)

    monkeypatch.setattr("pipeline.script_writer._client", lambda _: Reviewer())
    monkeypatch.setattr("pipeline.script_writer.write_checked", unverifiable)
    result = audit_stage(context, context.run_dir)
    assert result["audit"]["status"] == "needs_human"
    assert result["script"] == script.model_dump(mode="json")
    assert any(issue in entry for entry in result["audit"]["issues"])


def test_fact_corrections_reach_the_writer_apart_from_review_notes(tmp_path, monkeypatch):
    from pipeline.script_writer import write_checked

    context = _context(tmp_path)
    monkeypatch.setattr("pipeline.script_writer._mock", lambda _: False)
    script = _fixture(context)
    payloads, checks = [], []

    class Writer:
        def ask(self, role, prompt, payload, schema):
            payloads.append(payload)
            return script

    def check(_context, _script):
        checks.append(1)
        claims = [] if len(checks) > 1 else [Claim(language="ru", location="scene.8.voiceover",
                                                   claim="Через два месяца", classification="unsupported",
                                                   evidence="")]
        return FactReport(claims=claims)

    monkeypatch.setattr("pipeline.script_writer._client", lambda _: Writer())
    monkeypatch.setattr("pipeline.script_writer.check_facts", check)
    monkeypatch.setattr("pipeline.script_writer._check_script", lambda *_: [])
    write_checked(context, ["Финал: «Через два месяца — Токио»"])
    assert "fact_corrections" not in payloads[0]
    assert payloads[1]["corrections"] == ["Финал: «Через два месяца — Токио»"]
    assert "«Через два месяца» is not stated" in payloads[1]["fact_corrections"][0]


def test_story_plan_names_loose_quotes_and_drops_them_on_the_last_try(tmp_path, monkeypatch):
    from pipeline.llm.schemas import StoryAngle, StoryPlan
    from pipeline.script_writer import plan_story

    context = _context(tmp_path)
    context.results["brief"] = {"facts": "- Финал 5 декабря, Токио. Золото досталось Келдиёровой."}
    sent = []

    def angle(n, evidence):
        return StoryAngle(opening=f"Начало {n}", question=f"Вопрос {n}", turning_point="Повтор",
                          payoff="Золото", evidence=evidence)

    class Writer:
        def ask(self, role, prompt, payload, schema):
            sent.append(payload["corrections"])
            return StoryPlan(angles=[angle(0, ["Золото досталось Келдиёровой.", "Абэ проиграла дома"]),
                                     angle(1, []), angle(2, [])], selected=0, reason="Сильнее")

    monkeypatch.setattr("pipeline.script_writer._client", lambda _: Writer())
    plan = plan_story(context)
    assert sent[0] == [] and "«Абэ проиграла дома»" in sent[1][0]
    assert plan.angles[0].evidence == ["Золото досталось Келдиёровой."]
