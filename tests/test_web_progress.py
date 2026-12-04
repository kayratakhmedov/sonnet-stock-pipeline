from web.progress import strip


def test_progress_wording_and_escaping():
    event = {"stage": "script_audit", "status": "needs_human", "percent": 100,
             "overall_percent": 23, "message_ru": "<Тест>", "message_uz": "Tekshiruv"}
    ru = strip([event], {"status": "review"}, "ru", [])
    assert "Ждёт решения" in ru
    assert "&lt;Тест&gt;" in ru
    uz = strip([event], {"status": "review"}, "uz", [])
    assert "Qaror kutilmoqda" in uz
    assert "23%" in uz


def test_retry_replays_failed_revision_instead_of_initial_render(tmp_path, monkeypatch):
    from pathlib import Path

    from pipeline.brief_loader import Brief
    from pipeline.files import PipelineError
    from pipeline.run_store import RunStore
    from pipeline.settings import load_settings
    from web.jobs import Jobs

    settings = load_settings(Path(__file__).resolve().parents[1])
    store = RunStore(tmp_path)
    snapshot = store.create(Brief(task="Проверка повторного запуска"), settings, lang=None)
    jobs = Jobs(store, settings, mock_offered=True)
    calls = []

    def revise(store, run_id, scene, note, *, label, label_uz):
        calls.append((scene, note, label, label_uz))
        if len(calls) == 1:
            raise PipelineError("Имитация сбоя при рендере сцены")

    monkeypatch.setattr("web.jobs.revise", revise)
    run_id = jobs.revision(snapshot.run_id, 3, "Точнее", "Чистая вода", "Toza suv")
    jobs.active[run_id].result(10)
    assert jobs.state(run_id)["status"] == "error"
    jobs.retry(run_id)
    jobs.active[run_id].result(10)
    assert jobs.state(run_id)["status"] == "done"
    assert calls == [(3, "Точнее", "Чистая вода", "Toza suv")] * 2
    jobs.pool.shutdown()
