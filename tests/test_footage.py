from pipeline.footage.base import Asset
from pipeline.footage.pixabay import Pixabay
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
