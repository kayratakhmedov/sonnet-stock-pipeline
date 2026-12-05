"""Password-protected Gradio press desk running in the shared cloud image."""

import logging
import os
from functools import wraps
from html import escape
from pathlib import Path

import gradio as gr
import uvicorn
from fastapi import FastAPI
from pydantic import ValidationError

from pipeline.design_system import design_tokens
from pipeline.files import PipelineError, read_json
from pipeline.run_store import RunStore
from pipeline.settings import data_home, load_settings, project_root
from pipeline.uz_language import display_uz

from .jobs import Jobs
from .mediagrid import ProtectedStatic, Sessions, mount_surface
from .progress import events, strip

TEXT = {
    "ru": {
        "desk": "Пресс-служба", "new": "Новый ролик",
        "production": "Производство", "script": "Сценарий", "result": "Результат",
        "history": "История", "agency": "Ведомство", "task": "Задача своими словами",
        "facts": "Тезисы, факты, цифры", "url": "Ссылка на источник", "languages": "Языки",
        "voice": "Голос", "duration": "Длительность", "auto": "Авто по теме",
        "category": "Категория", "mode": "Режим", "start": "Создать сценарий",
        "render": "Сделать ролик", "rewrite": "Переписать сценарий",
        "check": "Проверить правки", "retry": "Повторить с этого шага", "note": "Комментарий",
        "approve": "Одобрить", "revise": "Переделать сцену", "remake": "Переделать целиком",
        "scene": "Номер сцены", "edit_label": "Новый текст RU, до пяти слов",
        "edit_label_uz": "Новый текст UZ, до пяти слов",
        "log": "Подробный журнал", "download": "Скачать файлы",
        "publish": "Тексты для публикации", "open": "Открыть из истории", "show": "Открыть",
        "assessment": "Оценки сценария и проверка фактов",
        "mock": "Демо-черновик из тестовых материалов",
    },
    "uz": {
        "desk": "Matbuot xizmati", "new": "Yangi video",
        "production": "Ishlab chiqarish", "script": "Ssenariy", "result": "Natija",
        "history": "Tarix", "agency": "Idora", "task": "Vazifani yozing",
        "facts": "Tezislar, faktlar va raqamlar", "url": "Manba havolasi", "languages": "Tillar",
        "voice": "Ovoz", "duration": "Davomiylik", "auto": "Mavzuga qarab",
        "category": "Toifa", "mode": "Rejim", "start": "Ssenariy yaratish",
        "render": "Videoni yaratish", "rewrite": "Ssenariyni qayta yozish",
        "check": "Tahrirlarni tekshirish", "retry": "Shu bosqichni takrorlash", "note": "Izoh",
        "approve": "Tasdiqlash", "revise": "Sahnani qayta ishlash", "remake": "Qayta yaratish",
        "scene": "Sahna raqami", "edit_label": "Yangi ruscha matn, besh soʻzgacha",
        "edit_label_uz": "Yangi oʻzbekcha matn, besh soʻzgacha",
        "log": "Batafsil jurnal", "download": "Fayllarni yuklab olish",
        "publish": "Nashr matnlari", "open": "Tarixdan ochish", "show": "Ochish",
        "assessment": "Ssenariy baholari va faktlar tekshiruvi",
        "mock": "Sinov materiallaridan qoralama",
    },
}
OPTION_TEXT = {
    "ru": {
        "voice": [("Женский", "female"), ("Мужской", "male")],
        "category": [("Определить автоматически", "auto"), ("Социальная тема", "social"),
                     ("Решение ведомства", "policy")],
        "mode": [("С проверкой сценария", "review"), ("Полностью автоматически", "automatic")],
    },
    "uz": {
        "voice": [("Ayol ovozi", "female"), ("Erkak ovozi", "male")],
        "category": [("Avtomatik aniqlash", "auto"), ("Ijtimoiy mavzu", "social"),
                     ("Idora qarori", "policy")],
        "mode": [("Ssenariy tekshiruvi", "review"), ("Toʻliq avtomatik", "automatic")],
    },
}


def _guard(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (PipelineError, OSError, ValidationError) as exc:
            message = str(exc) if isinstance(exc, PipelineError) else "Проверьте заполнение полей"
            raise gr.Error(message) from exc
    return wrapped


def _display_script(payload: dict) -> tuple[list[list], str]:
    versions = {version["language"]: version for version in payload["script"]["versions"]}
    rows = []
    for index in range(len(next(iter(versions.values()))["scenes"])):
        row = [index + 1]
        for lang in ("uz", "ru"):
            scene = versions[lang]["scenes"][index] if lang in versions else {}
            row.extend([scene.get("voiceover", ""), scene.get("on_screen_text", "")])
        rows.append(row)
    lines = []
    for lang, version in versions.items():
        hooks = version["hook_options"]
        selected = payload["audit"]["selected"].get(lang, 0)
        alternate = " · ".join(hook for index, hook in enumerate(hooks) if index != selected)
        lines.append(f"**{lang.upper()}** · {hooks[selected]}\n\n{alternate}")
    return rows, "\n\n".join(lines)


def _result(manifest: dict | None, language: str) -> tuple:
    if not manifest:
        return None, None, None, None, [], "", ""
    root = Path(manifest["directory"])
    selected = {entry["language"]: root / entry["path"] for entry in manifest["versions"]
                if entry["format"] == "9x16"}
    files = []
    copy = []
    lines = []
    for lang, directory in selected.items():
        metadata = read_json(directory / "metadata.json")
        files.extend(str(directory / name) for name in (
            "video.mp4", "subtitles.srt", "cover.jpg", "metadata.json", "qc_report.json",
            "script_audit.json", "fact_check.json", "final_audit.json",
        ))
        if (audit_frames := directory / "audit_frames.zip").is_file():
            files.append(str(audit_frames))
        lines.append(f"**{lang.upper()}** · QC {metadata['qc']['status']} · "
                     f"{metadata.get('voice_id') or metadata['voice']} · {metadata['final_audit']['verdict']}")
        if coverage := metadata["final_audit"].get("media_coverage"):
            labels = (("Video", "Foto", "Grafika") if language == "uz"
                      else ("Видео", "Фото", "Графика"))
            lines.append(" · ".join(f"{label} {coverage['frames'][kind] / 30:.1f} с"
                                    for label, kind in zip(labels, ("video", "photo", "graphics"), strict=True))
                         + f" · {'Xronika' if language == 'uz' else 'Хроника'} "
                           f"{coverage.get('documentary_frames', 0) / 30:.1f} с")
            if metadata["final_audit"].get("mode") == "fixture":
                lines.append("Claude tekshiruvi bajarilmadi" if language == "uz" else "Редакторский аудит Claude не запускался")
            if issues := metadata["final_audit"].get("issues"):
                lines.append(" · ".join(issues))
        if metadata["final_audit"]["verdict"] in {"good", "excellent"}:
            for platform, data in metadata["platforms"].items():
                copy.append(f"{lang.upper()} / {platform}\n{data['title']}\n{data['description']}\n"
                            + " ".join(data["hashtags"]))
    cost = "Jami API" if language == "uz" else "Стоимость API за запуск"
    lines.append(f"v{manifest['version']} · {cost} ${manifest['api_cost_usd']}")
    return (
        *(str(selected[lang] / "video.mp4") if lang in selected else None for lang in ("uz", "ru")),
        *(str(selected[lang] / "cover.jpg") if lang in selected else None for lang in ("uz", "ru")),
        files, "\n\n".join(lines), "\n\n".join(copy),
    )


def build_desk(jobs: Jobs) -> gr.Blocks:
    css = Path(__file__).with_name("desk.css").read_text(encoding="utf-8")
    labels = TEXT["ru"]
    choices = OPTION_TEXT["ru"]
    theme = gr.themes.Soft(primary_hue="teal", secondary_hue="slate", neutral_hue="slate")
    brand = design_tokens(project_root())["identity"]["official_name"]["ru"]
    with gr.Blocks(title=brand, theme=theme, css=css, analytics_enabled=False) as ui:
        run = gr.State("")
        shown = gr.State("")
        with gr.Row():
            with gr.Column(scale=6):
                heading = gr.HTML(
                    f'<header class="desk-head"><small>{escape(brand)}</small><h1>Пресс-служба</h1></header>',
                )
            language = gr.Radio([("Русский", "ru"), ("Oʻzbekcha", "uz")], value="ru",
                                show_label=False, scale=1, min_width=138)
        with gr.Tabs() as tabs:
            with gr.Tab(labels["new"], id="brief") as new_tab, gr.Column(elem_classes="desk-card"):
                agency = gr.Textbox(value="Demo Agency", label=labels["agency"])
                task = gr.Textbox(label=labels["task"], lines=4)
                facts = gr.Textbox(label=labels["facts"], lines=3)
                url = gr.Textbox(label=labels["url"])
                with gr.Row():
                    languages = gr.CheckboxGroup(["uz", "ru"], value=["uz", "ru"], label=labels["languages"])
                    voice = gr.Radio(choices["voice"], value="female", label=labels["voice"])
                    category = gr.Dropdown(choices["category"], value="auto", label=labels["category"])
                with gr.Row():
                    auto = gr.Checkbox(value=True, label=labels["auto"])
                    duration = gr.Slider(30, 120, step=1, value=45, label=labels["duration"], interactive=False)
                mode = gr.Radio(choices["mode"], value="review", label=labels["mode"])
                mock = gr.Checkbox(value=False, visible=jobs.mock_offered, label=labels["mock"])
                start = gr.Button(labels["start"], variant="primary")
            with gr.Tab(labels["production"], id="production") as progress_tab:
                progress = gr.HTML()
                review_panel = gr.Column(visible=False, elem_classes="desk-card")
                with review_panel:
                    hook = gr.Markdown()
                    table = gr.Dataframe(
                        headers=["#", "UZ · Ovoz", "UZ · Ekran", "RU · Озвучка", "RU · Экран"],
                        datatype=["number", "str", "str", "str", "str"],
                        row_count=(1, "dynamic"), col_count=(5, "fixed"), type="array", interactive=True,
                        wrap=True,
                    )
                    with gr.Accordion(labels["assessment"], open=False) as assessment:
                        audit = gr.JSON()
                    note = gr.Textbox(label=labels["note"])
                    with gr.Row():
                        check_script = gr.Button(labels["check"])
                        rewrite = gr.Button(labels["rewrite"])
                        render = gr.Button(labels["render"], variant="primary")
                retry = gr.Button(labels["retry"], visible=False)
                with gr.Accordion(labels["log"], open=False) as log_accordion:
                    log = gr.Textbox(lines=8, show_label=False, interactive=False)
            with gr.Tab(labels["result"], id="result") as result_tab:
                output_panel = gr.Column(visible=False, elem_classes="desk-card")
                with output_panel:
                    summary = gr.Markdown()
                    with gr.Row():
                        with gr.Column():
                            uz_video = gr.Video(label="Oʻzbekcha", height=430, interactive=False)
                            uz_cover = gr.Image(label="UZ", height=160, interactive=False)
                        with gr.Column():
                            ru_video = gr.Video(label="Русский", height=430, interactive=False)
                            ru_cover = gr.Image(label="RU", height=160, interactive=False)
                    downloads = gr.File(label=labels["download"], file_count="multiple", interactive=False)
                    publish = gr.Textbox(label=labels["publish"], lines=7, show_copy_button=True,
                                        interactive=False)
                    scene = gr.Number(value=1, precision=0, minimum=1, maximum=16, label=labels["scene"])
                    edit_note = gr.Textbox(label=labels["note"])
                    edit_label = gr.Textbox(label=labels["edit_label"])
                    edit_label_uz = gr.Textbox(label=labels["edit_label_uz"])
                    with gr.Row():
                        approve = gr.Button(labels["approve"], variant="primary")
                        revise = gr.Button(labels["revise"])
                        remake = gr.Button(labels["remake"])
            with gr.Tab(labels["history"], id="history") as history_tab:
                history = gr.Dropdown(jobs.history(), label=labels["open"])
                open_history = gr.Button(labels["show"])
                history_list = gr.HTML()
        timer = gr.Timer(1.35)

        @_guard
        def start_job(agency, task, facts, url, languages, voice, auto, duration, category, mode, mock):
            return jobs.start({
                "agency": agency, "task": task, "facts": facts, "source_url": url,
                "languages": languages, "voice": voice,
                "target_duration_sec": "auto" if auto else int(duration),
                "content_category": None if category == "auto" else category,
            }, review=mode == "review", mock=mock), ""

        @_guard
        def review_job(run_id, rows, note, rewrite):
            return jobs.edit_script(run_id, rows, note, rewrite=rewrite)

        def _history() -> tuple:
            choices = jobs.history()
            rows = ("<div class='desk-card'>" + "<br>".join(escape(label) for label, _ in choices[:8])
                    + "</div>") if choices else ""
            return gr.update(choices=choices), rows

        def poll(run_id, language, version_seen):
            history_update = (gr.skip(), gr.skip())
            if not run_id:
                return (gr.skip(), gr.skip(), gr.skip(), gr.skip(), *[gr.skip()] * 11,
                        version_seen, *history_update)
            directory = jobs.store.directory(run_id)
            job = jobs.state(run_id)
            items = events(directory)
            past = [state["seconds"] for _, rid in jobs.history()[:10]
                    if (state := jobs.state(rid)).get("status") == "done" and state.get("seconds")]
            status = strip(items, job, language, past)
            transcript = "\n".join(
                f"{item['timestamp'][11:19]}  {item['message_uz' if language == 'uz' else 'message_ru']}"
                for item in items[-80:]
            )
            manifest = jobs.manifest(run_id)
            path = directory / "script_audit/result.json"
            marker = f"{run_id}:{path.stat().st_mtime_ns if path.exists() else 0}:"
            marker += f"{manifest['version'] if manifest else 0}:{language}:{job['status']}"
            view = [gr.skip()] * 11
            if version_seen != marker and path.exists():
                script = read_json(path)
                rows, hooks = _display_script(script)
                facts_path = directory / "script_audit/fact_check.json"
                audit_value = {"audit": script["audit"], "facts": read_json(facts_path)}
                for stage in ("editor", "composition"):
                    report = directory / stage / "result.json"
                    if report.exists():
                        result = read_json(report)
                        audit_value[stage] = ([{key: entry.get(key) for key in
                                               ("language", "format", "status", "issues", "evidence")}
                                              for entry in result["versions"]] if stage == "composition"
                                              else {key: result[key] for key in ("status", "issues")})
                view = [hooks, rows, audit_value, gr.update(visible=bool(manifest)),
                        *_result(manifest, language)]
            return (status, transcript, gr.update(visible=job["status"] in {"review", "blocked"}),
                    gr.update(visible=job["status"] == "error"), *view, marker, *history_update)

        outputs = [progress, log, review_panel, retry, hook, table, audit, output_panel,
                   uz_video, ru_video, uz_cover, ru_cover, downloads, summary, publish,
                   shown, history, history_list]
        auto.change(lambda value: gr.update(interactive=not value), auto, duration, queue=False)
        start.click(start_job, [agency, task, facts, url, languages, voice, auto, duration, category,
                               mode, mock], [run, shown], api_name="create_run", queue=False).then(
            lambda: gr.Tabs(selected="production"), outputs=tabs, queue=False,
        )
        run.change(poll, [run, language, shown], outputs, queue=False)
        timer.tick(poll, [run, language, shown], outputs, queue=False)
        history_tab.select(_history, None, [history, history_list], queue=False)
        open_history.click(lambda item: (item or "", ""), history, [run, shown], queue=False).then(
            lambda: gr.Tabs(selected="production"), outputs=tabs, queue=False,
        )
        render.click(_guard(jobs.render), run, run, api_name="render_run", queue=False)
        retry.click(_guard(jobs.retry), run, run, queue=False)
        check_script.click(lambda rid, rows, note: review_job(rid, rows, note, False),
                           [run, table, note], run, queue=False)
        rewrite.click(lambda rid, rows, note: review_job(rid, rows, note, True),
                      [run, table, note], run, queue=False)
        revise.click(_guard(jobs.revision), [run, scene, edit_note, edit_label, edit_label_uz], run, queue=False)
        approve.click(_guard(jobs.approve), run, run, queue=False).then(
            lambda lang: gr.Info("Tasdiqlandi" if lang == "uz" else "Ролик одобрен"), language, None,
            queue=False,
        )
        remake.click(_guard(jobs.remake), run, run, queue=False)

        fields = {
            "agency": agency, "task": task, "facts": facts, "url": url, "languages": languages,
            "voice": voice, "category": category, "auto": auto, "duration": duration, "mode": mode,
            "mock": mock, "open": history, "scene": scene, "note": note, "edit_label": edit_label,
            "edit_label_uz": edit_label_uz,
            "download": downloads, "publish": publish,
            "new": new_tab, "production": progress_tab, "result": result_tab, "script": review_panel,
            "history": history_tab, "assessment": assessment, "log": log_accordion,
        }
        fields.pop("script")
        buttons = {"start": start, "render": render, "retry": retry, "check": check_script,
                   "rewrite": rewrite, "approve": approve, "revise": revise, "remake": remake, "show": open_history}

        def localize(lang, voice, category, mode):
            words = TEXT[lang]
            selected = {"voice": voice, "category": category, "mode": mode}
            updates = [gr.update(label=words[key], choices=OPTION_TEXT[lang][key], value=selected[key])
                       if key in selected else gr.update(label=words[key]) for key in fields]
            header = (f'<header class="desk-head"><small>{words["brand"]}</small>'
                      f'<h1>{words["desk"]}</h1></header>')
            return [header, *updates, *(gr.update(value=words[key]) for key in buttons),
                    gr.update(label=words["note"])]

        language.change(localize, [language, voice, category, mode],
                        [heading, *fields.values(), *buttons.values(), edit_note], queue=False).then(
            poll, [run, language, shown], outputs, queue=False,
        )
    return ui


def create_app() -> FastAPI:
    logging.getLogger("httpx").setLevel(logging.WARNING)
    root = project_root()
    settings = load_settings(root)
    store = RunStore(data_home(root, settings, None))
    password = os.getenv("WEB_PASSWORD")
    username = os.getenv("WEB_USERNAME")
    if not username or not password:
        raise RuntimeError("Настройте WEB_USERNAME и WEB_PASSWORD")
    output = store.home / "output"
    output.mkdir(parents=True, exist_ok=True)
    jobs = Jobs(store, settings, mock_offered=os.getenv("PIPELINE_WEB_MOCK") == "1")
    names = design_tokens(root)["identity"]["official_name"]
    for language in ("uz", "ru"):
        if language == "uz":
            TEXT[language].update({key: display_uz(value) for key, value in TEXT[language].items()})
            for key, choices in OPTION_TEXT[language].items():
                OPTION_TEXT[language][key] = [(display_uz(label), value) for label, value in choices]
        TEXT[language]["brand"] = names[language]
    api = FastAPI(title=names["uz"], docs_url=None, redoc_url=None, openapi_url=None)
    mount = os.getenv("PIPELINE_WEB_MOUNT", "/")
    sessions = Sessions(username, password, secure=os.getenv("WEB_SECURE_COOKIES") == "1")
    mount_surface(api, jobs, root, mount, sessions)
    gr.mount_gradio_app(api, build_desk(jobs), path=mount, auth_dependency=sessions.current_user,
                        allowed_paths=[str(output)], max_file_size="100mb",
                        show_api=False, show_error=False)
    if evidence_root := os.getenv("PIPELINE_PREVIEW_FILES"):
        if mount == "/":
            raise RuntimeError("Для страницы артефактов укажите отдельный путь интерфейса")
        api.mount("/", ProtectedStatic(sessions, directory=evidence_root, html=True), name="artifacts")
    return api


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    uvicorn.run(create_app(), host="0.0.0.0", port=int(os.getenv("PORT", "7860")))
