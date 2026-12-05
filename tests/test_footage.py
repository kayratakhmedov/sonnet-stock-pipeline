from types import SimpleNamespace

from pipeline.footage.base import Asset
from pipeline.footage.pixabay import Pixabay
from pipeline.footage_stage import Rating, _pooled, select_footage
from pipeline.license_guard import rejection


def test_pixabay_selects_usable_rendition_and_records_credit(tmp_path, monkeypatch):
    provider = Pixabay("fixture", tmp_path)
    monkeypatch.setattr(provider, "request", lambda *args, **kw: {"hits": [{
        "id": 19, "duration": 6, "pageURL": "https://pixabay.com/videos/test-19/", "user": "Demo",
        "videos": {
            "medium": {"url": "https://cdn.example.org/medium.mp4", "width": 1080, "height": 1920},
            "small": {"url": "https://cdn.example.org/small.mp4", "width": 540, "height": 960},
        },
    }]})
    clip, = provider.search("dog outdoors")
    assert clip.download.endswith("/medium.mp4")
    assert clip.credit()["author"] == "Demo"
    assert provider.search("DOG OUTDOORS") == [clip]


def test_policy_flags_and_logos():
    item = Asset(provider="pexels", id="1", page="source", download="media", license_url="license")
    flags = {"has_identifiable_people": True}
    assert rejection(item, "policy", flags, {}) == "pexels_policy_people"
    assert rejection(item, "social", flags, {}) is None
    assert rejection(item.model_copy(update={"provider": "pixabay"}), "social",
                     {"has_logos": True}, {}) == "pixabay_logos"


def test_malformed_stock_payload_does_not_block_other_providers(tmp_path, monkeypatch):
    from pipeline.footage.pexels import Pexels

    broken = Pexels("fixture", tmp_path)
    healthy = Pixabay("fixture", tmp_path)
    monkeypatch.setattr(broken, "request", lambda *args, **kw: {"photos": [{"id": "incomplete"}]})
    clip = Asset(provider="pixabay", id="1", page="source", download="media", license_url="license")
    monkeypatch.setattr(healthy, "fetch", lambda *args, **kw: [clip])
    assert _pooled([broken, healthy], ["water"], set(), photo=True) == [clip]


def test_weak_but_relevant_stock_is_rejected_before_trying_photos(tmp_path, monkeypatch):
    scene = SimpleNamespace(visual_mode="footage", voiceover="Проверьте, кто звонит.")
    script = SimpleNamespace(category="social", versions=[SimpleNamespace(language="ru", scenes=[scene])])
    config = SimpleNamespace(llm=SimpleNamespace(provider="anthropic"),
                             footage={"providers": ["pixabay"], "clip_preselection": False},
                             license_guard={"enabled": True})
    context = SimpleNamespace(snapshot=SimpleNamespace(settings=SimpleNamespace(pipeline=config)),
                              run_dir=tmp_path / "runs" / "id", cost=None,
                              report=lambda *args: None,
                              results={"shot_plan": {"scenes": [
                                  {"queries": ["modern smartphone", "holding telephone"],
                                   "description": "modern smartphone"},
                              ]}})
    clips = [Asset(provider="pixabay", id=str(i), page="source", download="source",
                   license_url="license") for i in range(9)]
    calls = []

    def search(*args, photo):
        calls.append(photo)
        return [] if photo else clips

    def rate(*args):
        return [(Rating(index=i, score=10, craft_score=9, shows_required_action=True,
                        quality_issues=["dated_look"] if clip.id != "8" else [],
                        has_identifiable_people=False, has_logos=False, has_text=False,
                        watermark=False, framing="close", focus_x=.5, reason="Hand holding phone"),
                 clip, tmp_path / f"{clip.id}.mp4") for i, clip in enumerate(args[2])]

    monkeypatch.setenv("PIXABAY_API_KEY", "fixture")
    monkeypatch.setattr("pipeline.footage_stage.Claude", lambda *args: None)
    monkeypatch.setattr("pipeline.footage_stage.audited_script", lambda *args: script)
    monkeypatch.setattr("pipeline.footage_stage._pooled", search)
    monkeypatch.setattr("pipeline.footage_stage._rank_batch", rate)
    row, = select_footage(context, tmp_path)["scenes"]
    assert calls == [False]
    assert [item["credit"]["id"] for item in row["items"]] == ["8"]
    assert row["kind"] == "video"
