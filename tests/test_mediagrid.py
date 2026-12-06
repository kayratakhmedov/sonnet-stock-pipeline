from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from pipeline.agency_registry import agency_identity, search_agencies
from pipeline.approval_telegram import save_decision
from pipeline.brief_loader import Brief
from pipeline.design_system import LAYOUT, design_revision, design_tokens, web_tokens
from pipeline.files import PipelineError, write_json
from pipeline.revisions import apply_revision
from pipeline.run_store import RunStore
from pipeline.settings import load_settings
from pipeline.timeline_builder import editorial_captions
from pipeline.uz_language import display_uz, search_key, speech_uz
from web.jobs import Jobs
from web.mediagrid import Sessions, mount_surface

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(("old", "new"), [
    ("O‘zbekiston O'zbekcha", "Özbekiston Özbekça"),
    ("tashkilotlari uchun yaratish", "taşkilotlari uçun yaratiş"),
    ("Tizimga kirish", "Tizimga kiriş"),
    ("qo‘shimcha Ko‘rib chiqish", "qöşimça Körib çiqiş"),
    ("ma’lumot, e’tibor, san’at, Is’hoq", "ma’lumot, e’tibor, san’at, Is’hoq"),
    ("to‘g‘ri yangi, keng", "töğri yangi, keng"),
    ("Sun’iy intellekt yordamida tayyorlangan", "Sun’iy intellekt yordamida tayyorlangan"),
])
def test_uzbek_display_and_legacy_search(old, new):
    assert display_uz(old) == new
    assert display_uz(new) == new
    assert search_key(old) == search_key(new)
    assert search_key(speech_uz(new)) == search_key(new)


def test_uzbek_keeps_sources_and_technical_tokens():
    value = 'Ko‘rib chiqish «Shoshilinch chaqiruv» WhatsApp https://gov.uz/uz/g‘alla UZ demo.mp4'
    assert display_uz(value, preserved=("Shoshilinch chaqiruv", "WhatsApp")) == (
        'Körib çiqiş «Shoshilinch chaqiruv» WhatsApp https://gov.uz/uz/g‘alla UZ demo.mp4'
    )
    assert search_key("Ўзбекистон") == search_key("Özbekiston")


def test_design_tokens_and_agency_permissions(monkeypatch):
    tokens = design_tokens(ROOT)
    assert tokens["web"]["main_sections"] == ["create", "materials"]
    assert tokens["video"]["layout_id"] == LAYOUT
    assert "--max-content-width:1200px" in web_tokens(ROOT)
    assert len(design_revision(ROOT)) == 64
    old = search_agencies(ROOT, "O‘zbekiston", "uz")
    assert old and old == search_agencies(ROOT, "Özbekiston", "uz")
    assert old == search_agencies(ROOT, "Ўзбекистон", "uz")
    real_id = old[0]["id"]
    monkeypatch.setenv("MEDIAGRID_AGENCY_GRANTS", real_id)
    assert "asset_path" not in agency_identity(ROOT, real_id, "uz", demo=False)
    assert "demo_mark" not in agency_identity(ROOT, real_id, "uz", demo=True)
    fixtures = search_agencies(ROOT, "", "en", demo=True)
    demo_id = next(row["id"] for row in fixtures if row["status"] == "demo")
    assert agency_identity(ROOT, demo_id, "uz", demo=True)["demo_mark"]
    assert demo_id not in {row["id"] for row in old}


def test_wide_caption_batches_and_revision_bounds():
    words = [{"text": "Ш" * 13, "start": i / 3, "end": (i + 1) / 3, "scene": 1} for i in range(4)]
    pages = editorial_captions(words, 2.0, ROOT)
    assert len(pages) == 2
    assert [word for page in pages for word in page["words"]] == words
    assert pages[0]["end"] <= pages[1]["start"]
    timeline = {"layout": LAYOUT, "scenes": [{"from": 80, "to": 280, "shots": []}]}
    assert apply_revision(timeline, 1, "replace_clip", new_label="Körib çiqiş") == (80, 280)
    assert timeline["scenes"][0]["accent"]["heading"] == "Körib çiqiş"
    assert timeline["scenes"][0]["accent"]["outFrame"] == 200


def test_plate_rows_appear_as_their_inflected_place_is_spoken():
    from pipeline.timeline_builder import row_cue

    words = [{"text": text, "start": float(i)} for i, text in enumerate(
        ["Они", "встречались", "и", "раньше:", "в", "Токио", "победила", "Абэ,", "в", "Париже", "—", "Келдиёрова."])]
    assert row_cue("Токио, 2019: победила Абэ", words, -1.) == 5.
    assert row_cue("Париж, 2024: Келдиёрова, иппон", words, -1.) == 9.
    uz = [{"text": text, "start": float(i)} for i, text in enumerate(["Ular", "Tokiodagi", "çempionatda"])]
    assert row_cue("Tokio, 2019: Abe ğolib", uz, -1.) == 1.
    assert row_cue("2024: ippon", uz, -1.) == -1.


def test_web_guards_drafts_and_current_versions(tmp_path):
    store = RunStore(tmp_path)
    settings = load_settings(ROOT)
    snapshot = store.create(Brief(task="O‘zbekiston haqida"), settings, lang=None)
    run_id = snapshot.run_id
    directory = store.directory(run_id)
    output = store.home / "output" / run_id
    jobs = Jobs(store, settings, mock_offered=True)
    app = FastAPI()
    mount_surface(app, jobs, ROOT, "/desk", Sessions("user", "test-pass"))
    with TestClient(app) as client:
        route = f"/desk/mg/materials/{run_id}"
        file = route + "/files/1/uz/video.mp4"
        assert client.get(route).status_code == 401
        assert client.get(file).status_code == 401
        login = "/desk/login"
        assert client.post(login, data={"username": "user", "password": "wrong"}).status_code == 401
        resp = client.post(login, data={"username": "user", "password": "test-pass"})
        assert "HttpOnly" in resp.headers["set-cookie"]
        assert client.get("/desk/mg/materials", params={"q": "Özbekiston"}).json()[0]["id"] == run_id
        assert client.get("/desk/mg/materials", params={"q": "unknown"}).json() == []
        drafts, start = [], jobs.start
        jobs.start = lambda draft, **_: drafts.append(draft) or run_id
        body = {"task": "Metro", "languages": ["uz"], "footage_urls": ["https://t.me/uza_uz/1234"]}
        assert client.post("/desk/mg/materials", json=body).status_code == 200
        assert drafts[0]["footage_urls"] == ["https://t.me/uza_uz/1234"]
        assert client.post("/desk/mg/materials", json={**body, "footage_urls": ["not a link"]}).status_code == 422
        jobs.start = start
        assert client.post(route + "/actions", json={"action": "approve"},
                           headers={"Origin": "https://elsewhere.example"}).status_code == 403

        manifest = {"version": 1, "versions": [{"path": "uz", "verdict": "needs_human"}]}
        (output / "v1/uz").mkdir(parents=True)
        (directory / "package").mkdir()
        write_json(output / "v1/manifest.json", manifest)
        write_json(directory / "package/result.json", manifest)
        (output / "v1/uz/video.mp4").write_bytes(b"test-media")
        assert client.get(file, headers={"Range": "bytes=0-3"}).content == b"test"
        assert client.post(route + "/actions", json={"action": "approve", "version": 1}).status_code == 409
        with pytest.raises(PipelineError):
            save_decision(directory, "approved", channel="telegram", expected_version=1)

        manifest["version"] = 2
        manifest["versions"][0]["verdict"] = "good"
        (output / "v2").mkdir()
        write_json(output / "v2/manifest.json", manifest)
        assert client.post(route + "/actions", json={"action": "approve", "version": 1}).status_code == 409
        assert client.post(route + "/actions", json={"action": "approve", "version": 2}).status_code == 200
        assert client.post("/desk/mg/logout").status_code == 200
        assert client.get(file).status_code == 401
    jobs.pool.shutdown()
