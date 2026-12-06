import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from pipeline.files import PipelineError
from pipeline.footage.base import Asset
from pipeline.footage.pool import assign, contact_sheet, detect_shots, shots_needed
from pipeline.footage_stage import Rating, select_footage
from pipeline.llm.schemas import Scene, Script, Version
from pipeline.media import ffmpeg


def _clip(path: Path) -> Path:
    colours = ["white", "firebrick", "gray"]  # distinct brightness, as at real cuts
    inputs = []
    for colour in colours:
        inputs += ["-f", "lavfi", "-i", f"color={colour}:s=640x360:d=3:r=25"]
    ffmpeg("-loglevel", "error", *inputs, "-filter_complex", "[0][1][2]concat=n=3:v=1[v]", "-map", "[v]",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path))
    return path


def test_detect_shots_splits_at_camera_cuts_and_keeps_away_from_them(tmp_path):
    path = _clip(tmp_path / "report.mp4")
    shots = detect_shots(path, 9.0)
    assert len(shots) == 3
    for (left, right), cut in zip(shots, (0, 3, 6), strict=True):
        assert cut + .25 <= left < right <= cut + 2.75
    sheet = contact_sheet(path, shots, tmp_path / "sheet.jpg")
    with Image.open(sheet) as image:
        assert image.width == 6 * 240 and image.height == 135 + 18


def test_detect_shots_leaves_out_a_fade_through_black(tmp_path):
    # Two subjects joined by a fade through black, as in news montages: the scene score sees no
    # cut there, so without the black detection both would end up in one shot.
    path = tmp_path / "montage.mp4"
    ffmpeg("-loglevel", "error",
           "-f", "lavfi", "-i", "color=white:s=640x360:d=3:r=25,fade=t=out:st=2.5:d=0.5",
           "-f", "lavfi", "-i", "color=black:s=640x360:d=1:r=25",
           "-f", "lavfi", "-i", "color=gray:s=640x360:d=3:r=25,fade=t=in:st=0:d=0.5",
           "-filter_complex", "[0][1][2]concat=n=3:v=1[v]", "-map", "[v]",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path))
    shots = detect_shots(path, 7.0)
    assert len(shots) == 2
    assert shots[0][0] >= .25 and shots[0][1] <= 2.6
    assert shots[1][0] >= 4.1 and shots[1][1] <= 6.75


def _source(asset_id: str, shots: list[dict]) -> dict:
    asset = Asset(provider="youtube", id=asset_id, page=f"https://www.youtube.com/watch?v={asset_id}",
                  download=f"https://www.youtube.com/watch?v={asset_id}", license_url="", author="UzA",
                  tags="Toshkent metro", source_type="extractor")
    return {"asset": asset.model_dump(), "path": f"/cache/{asset_id}.mp4", "shots": [
        {"window": [i * 4 + .3, i * 4 + 3.7], "shot": i, "focus_x": .5, "has_identifiable_people": False,
         "shows": "Train arrives", "issues": [], "framing": "wide", "relevance": 8, "quality": 7, "scenes": [1],
         **shot} for i, shot in enumerate(shots)]}


def test_a_corner_logo_does_not_block_event_footage_but_a_dominant_watermark_does():
    pool = {"sources": [_source("aaaaaaaaaaa", [{"issues": ["logo_or_watermark"], "relevance": 7},
                                                {"issues": ["dominant_watermark"], "relevance": 10}])]}
    chosen = assign(pool, {1: 2}, {"min_relevance": 6, "min_quality": 5}, set(), [1])
    assert [item["credit"]["id"] for item in chosen[1]] == ["aaaaaaaaaaa@0.30"]
    scorebar = {"sources": [_source("bbbbbbbbbbb", [{"issues": ["burned_in_text"], "relevance": 8},
                                                    {"issues": ["burned_in_text"], "relevance": 6}])]}
    chosen = assign(scorebar, {1: 2}, {"min_relevance": 6, "min_quality": 5}, set(), [1])
    assert [item["credit"]["id"] for item in chosen[1]] == ["bbbbbbbbbbb@0.30"]


def test_assign_uses_the_best_unused_shots_and_varies_framing():
    pool = {"sources": [
        _source("aaaaaaaaaaa", [{"relevance": 10}, {"relevance": 9}, {"framing": "close", "relevance": 8},
                                {"issues": ["burned_in_text"], "relevance": 6},
                                {"issues": ["talking_head"], "relevance": 7},
                                {"quality": 3}, {"scenes": [2], "relevance": 6}]),
        _source("bbbbbbbbbbb", [{"scenes": [2], "relevance": 9}]),
    ]}
    used = {"youtube:aaaaaaaaaaa@0.30"}
    chosen = assign(pool, {1: 3, 2: 2}, {"min_relevance": 6, "min_quality": 5}, used, [1, 2])
    first = chosen[1]
    assert [item["credit"]["id"] for item in first] == ["aaaaaaaaaaa@4.30", "aaaaaaaaaaa@8.30"]
    assert [item["framing"] for item in first] == ["wide", "close"]
    assert all(item["documentary"] and item["source_window"] for item in first)
    assert [item["credit"]["id"] for item in chosen[2]] == ["bbbbbbbbbbb@0.30", "aaaaaaaaaaa@24.30"]
    assert "youtube:bbbbbbbbbbb@0.30" in used


def test_a_scene_takes_another_shot_when_its_best_one_is_too_short():
    pool = {"sources": [_source("aaaaaaaaaaa", [{"relevance": 9, "window": [3.2, 5.1]},
                                                {"relevance": 8, "framing": "close", "window": [44.3, 47.8]},
                                                {"relevance": 7, "window": [60., 66.]}])]}
    chosen = assign(pool, {1: 1}, {}, set(), [1], {1: 3.4})
    assert [item["source_window"] for item in chosen[1]] == [[3.2, 5.1], [44.3, 47.8]]
    assert len(assign(pool, {1: 1}, {}, set(), [1])[1]) == 1


def test_shot_count_follows_the_longer_spoken_version():
    scenes = [Scene(voiceover="Короткая фраза.", on_screen_text="Факт", visual_intent="Street"),
              Scene(voiceover="Очень длинная реплика " * 6, on_screen_text="Факт", visual_intent="Street")]
    script = Script(category="policy", category_reason="r", duration_sec=30, duration_reason="r", versions=[
        Version(language="ru", hook_options=["Один", "Два", "Три"], scenes=scenes * 2, cta="Действие",
                title="Заголовок", description="Описание", hashtags=[]),
    ])
    needs = shots_needed(script, 2.6)
    assert needs[1] == 1 and needs[2] >= 3


def test_documentary_shots_lead_and_stock_only_tops_up(tmp_path, monkeypatch):
    scene = SimpleNamespace(visual_mode="footage", voiceover="Длинная реплика о новом метро " * 4)
    script = SimpleNamespace(category="policy", versions=[SimpleNamespace(language="ru", scenes=[scene])])
    config = SimpleNamespace(llm=SimpleNamespace(provider="anthropic"), license_guard={}, editing=None,
                             footage={"providers": ["pixabay"], "clip_preselection": False, "shot_seconds": 2.6,
                                      "web": {"enabled": True}})
    context = SimpleNamespace(snapshot=SimpleNamespace(settings=SimpleNamespace(pipeline=config)),
                              run_dir=tmp_path / "runs/id", cost=None, report=lambda *_: None,
                              results={"shot_plan": {"scenes": [{"queries": ["metro train", "subway"],
                                                                 "description": "Metro train"}]}})
    pool = {"sources": [_source("aaaaaaaaaaa", [{}])], "issues": []}
    clips = [Asset(provider="pixabay", id=str(i), page="p", download="d", license_url="l") for i in range(3)]

    def rate(*args, **kwargs):
        return [(Rating(index=i, score=9, craft_score=9, shows_required_action=True, quality_issues=[],
                        has_identifiable_people=False, has_logos=False, has_text=False, watermark=False,
                        framing=("close", "medium", "wide")[i], focus_x=.5, reason="Train"),
                 clip, tmp_path / f"{clip.id}.mp4") for i, clip in enumerate(args[2])]

    photos = []
    monkeypatch.setenv("PIXABAY_API_KEY", "fixture")
    monkeypatch.setattr("pipeline.footage_stage.Claude", lambda *_: None)
    monkeypatch.setattr("pipeline.footage_stage.audited_script", lambda *_: script)
    monkeypatch.setattr("pipeline.footage_stage.build_pool", lambda *_: pool)
    monkeypatch.setattr("pipeline.footage_stage._pooled",
                        lambda *args, photo: photos.append(photo) or ([] if photo else clips))
    monkeypatch.setattr("pipeline.footage_stage._rank_batch", rate)
    result = select_footage(context, tmp_path)
    row, = result["scenes"]
    assert row["items"][0]["documentary"] and row["items"][0]["credit"]["provider"] == "youtube"
    assert all(item["credit"]["provider"] == "pixabay" for item in row["items"][1:])
    assert len(row["items"]) >= 3 and row["reason"] == "documentary_video_and_stock_selected"
    assert photos == [False]
    assert result["documentary"]["shots"] == 1
    # An editor replacement plans one scene and names it in scene_numbers.
    context.results["shot_plan"]["scene_numbers"] = [1]
    assert len(select_footage(context, tmp_path)["scenes"]) == 1


def test_yt_dlp_uses_cookies_and_proxy_from_secrets(monkeypatch):
    from pipeline.footage import web

    web._cookie_file.cache_clear()
    monkeypatch.delenv("YTDLP_COOKIES_FILE", raising=False)
    monkeypatch.setenv("YTDLP_COOKIES", "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tx\n")
    monkeypatch.setenv("YTDLP_PROXY", "http://proxy.example:8080")
    options = web.access_options()
    cookies = Path(options[options.index("--cookies") + 1])
    assert cookies.read_text() == "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tx\n"
    assert stat.S_IMODE(cookies.stat().st_mode) == 0o600
    assert options[-2:] == ["--proxy", "http://proxy.example:8080"]
    cookies.unlink()
    web._cookie_file.cache_clear()


def test_pasted_and_exported_cookies_become_a_netscape_file():
    from pipeline.footage.web import netscape_cookies

    spaces = "# Netscape HTTP Cookie File\n.youtube.com  TRUE  /  TRUE  1800000000  SID  abc\n#HttpOnly_.youtube.com TRUE / TRUE 0 HSID\n"
    body, domains = netscape_cookies(spaces)
    assert body.splitlines()[1:] == [".youtube.com\tTRUE\t/\tTRUE\t1800000000\tSID\tabc",
                                     "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t0\tHSID\t"]
    assert domains == ["youtube.com", "youtube.com"]
    exported = ('[{"domain": ".youtube.com", "hostOnly": false, "path": "/", "secure": true, '
                '"expirationDate": 1800000000.5, "name": "SID", "value": "abc"}]')
    assert netscape_cookies(exported)[0].splitlines()[1] == ".youtube.com\tTRUE\t/\tTRUE\t1800000000\tSID\tabc"


def test_yt_dlp_failure_keeps_its_error_line(monkeypatch):
    from pipeline.footage import web

    stderr = ("WARNING: [youtube] cookies are no longer valid\n"
              "ERROR: [youtube] PT2R9lBS4xw: Sign in to confirm you're not a bot. Use --cookies\n")
    monkeypatch.setattr(web, "access_options", list)
    monkeypatch.setattr(web.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stderr=stderr, stdout=""))
    with pytest.raises(PipelineError, match="access_restricted: ERROR: .*not a bot"):
        web._yt_dlp("--dump-json", "https://www.youtube.com/shorts/PT2R9lBS4xw", timeout=5)


def test_scene_one_gets_the_strongest_shot_for_the_hook():
    # The best shot fits scenes 1 and 2; scene 2 has fewer options but the hook picks first.
    pool = {"sources": [_source("aaaaaaaaaaa", [{"scenes": [1, 2], "relevance": 10},
                                                {"scenes": [1], "relevance": 7},
                                                {"scenes": [1], "relevance": 6},
                                                {"scenes": [2], "relevance": 7}])]}
    chosen = assign(pool, {1: 1, 2: 1}, {}, set(), [1, 2])
    assert chosen[1][0]["score"] == 10 and chosen[2][0]["score"] == 7


def test_few_video_leads_start_a_footage_research_pass(tmp_path, monkeypatch):
    from pipeline.footage import pool as module

    brief = SimpleNamespace(footage_urls=[])
    research = SimpleNamespace(get=lambda key, default=None: {"enabled": True}.get(key, default))
    settings = SimpleNamespace(llm=SimpleNamespace(provider="anthropic"), research=research)
    context = SimpleNamespace(snapshot=SimpleNamespace(brief=brief, settings=SimpleNamespace(pipeline=settings)),
                              results={"brief": {"task": "Метро"}, "script": {"research": {"videos": []}}})
    scenes = [{"scene": 1, "voiceover": "Новая линия метро"}]
    asked, searched = [], []
    monkeypatch.setattr("pipeline.research.footage_research", lambda ctx, rows, brief: asked.append(rows) or [
        {"url": "https://www.youtube.com/watch?v=aaaaaaaaaaa"}])
    monkeypatch.setattr(module, "discover", lambda query, pages, cache, settings: searched.append(pages) or ([], []))
    plan = {"scenes": []}
    script = SimpleNamespace(versions=[SimpleNamespace(title="Метро")])
    module.gather_sources(context, plan, script, {"min_leads": 4}, tmp_path, scenes)
    assert asked == [scenes] and searched[0] == ["https://www.youtube.com/watch?v=aaaaaaaaaaa"]


def test_a_saved_pool_whose_videos_are_gone_is_built_again(tmp_path, monkeypatch):
    from pipeline.footage import pool as module

    run = tmp_path / "runs/demo"
    run.mkdir(parents=True)
    llm = SimpleNamespace(provider="anthropic", models={"footage_logger": "claude-sonnet-5-5"})
    context = SimpleNamespace(run_dir=run, cost=None, report=lambda *args: None,
                              snapshot=SimpleNamespace(settings=SimpleNamespace(pipeline=SimpleNamespace(llm=llm))))
    script = SimpleNamespace(versions=[SimpleNamespace(scenes=[SimpleNamespace(
        voiceover="Финал", visual_intent="Финал", takeaway="", visual_mode="footage")])])
    asset = Asset(id="a", provider="web", page="https://example.org/final", download="https://example.org/a.mp4",
                  license_url="https://example.org/final", author="Example", tags="Финал")
    video = tmp_path / "a.mp4"
    video.write_bytes(b"x")
    searches = []
    monkeypatch.setattr(module, "gather_sources", lambda *args: searches.append(1) or ([asset], []))
    monkeypatch.setattr(module, "_prepare", lambda asset, *args: {
        "asset": asset, "path": video, "shots": [(0., 3.)], "sheet": tmp_path / "a.jpg"})

    class Logger:
        def __init__(self, *args):
            pass

        def ask(self, *args, **kwargs):
            return module.ShotLog(shots=[module.LoggedShot(shot=0, relevance=8, quality=7, shows="Финал")])

    monkeypatch.setattr(module, "Claude", Logger)
    module.build_pool(context, script, {"scenes": []}, {}, tmp_path / "work")
    module.build_pool(context, script, {"scenes": []}, {}, tmp_path / "work")
    assert len(searches) == 1
    video.unlink()  # a new cloud machine: the JSON came back, the download did not
    module.build_pool(context, script, {"scenes": []}, {}, tmp_path / "work")
    assert len(searches) == 2


def test_a_pool_waiting_for_the_desk_stops_the_run_unsaved(tmp_path, monkeypatch):
    from pipeline.footage import pool as module
    from pipeline.llm.client import DeskPending

    run = tmp_path / "runs/demo"
    run.mkdir(parents=True)
    llm = SimpleNamespace(provider="anthropic", models={"footage_logger": "claude-sonnet-5-5"})
    context = SimpleNamespace(run_dir=run, cost=None, report=lambda *args: None,
                              snapshot=SimpleNamespace(settings=SimpleNamespace(pipeline=SimpleNamespace(llm=llm))))
    script = SimpleNamespace(versions=[SimpleNamespace(scenes=[SimpleNamespace(
        voiceover="Финал", visual_intent="Финал", takeaway="", visual_mode="footage")])])
    asset = Asset(id="a", provider="web", page="https://example.org/final", download="https://example.org/a.mp4",
                  license_url="https://example.org/final", author="Example", tags="Финал")
    monkeypatch.setattr(module, "gather_sources", lambda *args: ([asset], []))
    monkeypatch.setattr(module, "_prepare", lambda asset, *args: {
        "asset": asset, "path": tmp_path / "a.mp4", "shots": [(0., 3.)], "sheet": tmp_path / "a.jpg"})

    class Desk:
        def __init__(self, *args):
            pass

        def ask(self, *args, **kwargs):
            raise DeskPending("Запрос footage_logger ждёт ответа редакции: llm-cache/x.json")

    monkeypatch.setattr(module, "Claude", Desk)
    # The run stops at the footage stage instead of cutting a video without its event footage.
    with pytest.raises(DeskPending, match="ждёт ответа редакции"):
        module.build_pool(context, script, {"scenes": []}, {}, tmp_path / "work")
    assert not (run / "documentary-pool.json").exists()
