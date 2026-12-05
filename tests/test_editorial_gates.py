from dataclasses import replace
from pathlib import Path

import pytest

from pipeline.brief_loader import Brief
from pipeline.composition import _media_digest, _renderer_digest
from pipeline.files import EditorialHold, file_sha256, json_digest, read_json, write_json
from pipeline.production import pipeline_stages
from pipeline.run_store import RunStore
from pipeline.runner import Stage, editorial_warnings, execute
from pipeline.settings import load_settings
from web.progress import strip

ROOT = Path(__file__).resolve().parents[1]


def holding_settings():
    """The press desk's behaviour: every failed editorial check pauses the run."""
    settings = load_settings(ROOT)
    settings.pipeline.editorial.update(hold_on_script=True, hold_on_storyboard=True, hold_on_composition=True)
    return settings


@pytest.mark.parametrize("cached", [False, True])
def test_rejected_script_stops_before_footage_even_on_resume(tmp_path, cached):
    store = RunStore(tmp_path)
    snapshot = store.create(Brief(task="Сценарий с несвязанными сценами"), holding_settings(), lang="ru")
    directory = store.directory(snapshot.run_id)
    shot_plan = pipeline_stages("shot_plan")[-1]

    def old_audit(context, staging):
        return {"script": {}, "audit": {"mode": "claude", "status": "needs_human",
                                        "issues": ["Нет перехода от второй сцены к третьей"]}}

    def forbidden(context, staging):
        pytest.fail("Rejected narration reached stock search")

    stages = (Stage("script_audit", "Аудит", "Audit", old_audit), replace(shot_plan, execute=forbidden))
    if cached:
        checkpoint = directory / "shot_plan"
        checkpoint.mkdir()
        write_json(checkpoint / "result.json", {"scenes": ["stale"]})
    with pytest.raises(EditorialHold, match="Нет перехода"):
        execute(store, snapshot, stages)
    assert (directory / "script_audit" / "result.json").is_file()
    assert read_json(directory / "progress.json")["status"] == "needs_human"


def test_storyboard_veto_stops_before_azure_or_edge(tmp_path):
    store = RunStore(tmp_path)
    snapshot = store.create(Brief(task="Проверка кадров"), holding_settings(), lang="ru")
    directory = store.directory(snapshot.run_id)
    script = {"category": "social", "category_reason": "Бриф", "duration_sec": 32, "duration_reason": "Тема",
              "versions": [{"language": "ru", "title": "Заголовок", "cta": "Позвоните",
                            "description": "Сюжет", "hashtags": [],
                            "hook_options": ["Хук один", "Хук два", "Хук три"],
                            "scenes": [{"voiceover": "Текст", "on_screen_text": "Подпись",
                                        "visual_intent": "Person calling"}] * 4}]}
    tts = pipeline_stages("tts")[-1]
    stages = (
        Stage("script_audit", "Аудит", "Audit", lambda *_: {"script": script}),
        Stage("editor", "Кадры", "Kadrlar", lambda *_: {
            "status": "needs_human", "issues": ["Провайдер не дал подходящих клипов"],
            "script_digest": json_digest(script),
        }),
        replace(tts, execute=lambda *_: pytest.fail("Unapproved footage reached TTS")),
    )
    with pytest.raises(EditorialHold, match="Провайдер не дал"):
        execute(store, snapshot, stages)
    assert not (directory / "tts").exists()


@pytest.mark.parametrize(("outcome", "defects"), [("revise", []), ("pass", ["text_overlap"]), ("pass", [])])
def test_render_only_uses_the_reviewed_composition(tmp_path, outcome, defects):
    store = RunStore(tmp_path)
    snapshot = store.create(Brief(task="Проверка оформления"), holding_settings(), lang="ru")
    directory = store.directory(snapshot.run_id)
    render = pipeline_stages("render")[-1]
    started = []

    def proof(context, staging):
        timeline = staging / "ru-9x16.json"
        write_json(timeline, {"layout": "editorial", "headline": "Читаемый заголовок"})
        media = staging / "media"
        media.mkdir()
        (media / "clip.mp4").write_bytes(b"original video")
        return {"renderer_digest": _renderer_digest(), "media_digest": _media_digest(media),
                "input_digest": "current preview",
                "versions": [{"language": "ru", "format": "9x16", "timeline": timeline.name,
                              "timeline_digest": file_sha256(timeline), "reviewed_frames": [45],
                              "status": "pass", "issues": [], "review": {"frames": [{
                                  "frame": 45, "outcome": outcome, "defects": defects,
                                  "observation": "Заголовок перекрывает субтитры" if outcome == "revise"
                                  else "Заголовок и субтитры имеют отдельные зоны",
                              }]}}]}

    def encode(context, staging):
        started.append(True)
        return {"versions": [], "composition_digest": context.results["composition"]["input_digest"]}

    stages = (
        Stage("music", "Звук", "Ovoz", lambda *_: {"versions": [{"language": "ru"}]}),
        Stage("composition", "Оформление", "Bezak", proof),
        replace(render, execute=encode),
    )
    if outcome == "revise" or defects:
        with pytest.raises(EditorialHold, match="перед рендером"):
            execute(store, snapshot, stages)
        assert not started and not (directory / "render").exists()
    else:
        execute(store, snapshot, stages)
        assert started == [True]
        assert "render" in execute(store, snapshot, stages).reused
        cached_render = directory / "render/result.json"
        write_json(cached_render, {"composition_digest": "prior preview"})
        with pytest.raises(EditorialHold, match="другой версии"):
            execute(store, snapshot, stages)
        write_json(cached_render, {"composition_digest": "current preview"})
        (directory / "composition/media/clip.mp4").write_bytes(b"changed after approval")
        with pytest.raises(EditorialHold):
            execute(store, snapshot, stages)
        assert started == [True]


def test_automatic_run_continues_past_a_failed_script_audit_and_records_it(tmp_path):
    store = RunStore(tmp_path)
    snapshot = store.create(Brief(task="Автоматический запуск"), load_settings(ROOT), lang="ru")
    directory = store.directory(snapshot.run_id)
    shot_plan = pipeline_stages("shot_plan")[-1]
    audit = {"script": {}, "audit": {"mode": "claude", "status": "needs_human", "issues": ["Слабый хук"]}}
    stages = (Stage("script_audit", "Аудит", "Audit", lambda *_: audit),
              replace(shot_plan, execute=lambda *_: {"scenes": []}))
    assert execute(store, snapshot, stages).completed == ["script_audit", "shot_plan"]
    warning, = editorial_warnings(directory)
    assert warning["stage"] == "script_audit" and "Слабый хук" in warning["message_ru"]


def test_draft_does_not_display_as_ready():
    event = {"stage": "package", "status": "done", "message_ru": "Упаковка готова"}
    html = strip([event], {"status": "draft"}, "ru", [])
    assert "Черновик на редакторскую проверку" in html
    assert "Результат готов" not in html
