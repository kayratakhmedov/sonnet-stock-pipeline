from pipeline.footage.base import Asset
from pipeline.footage.pixabay import Pixabay
from pipeline.footage_stage import _pooled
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
