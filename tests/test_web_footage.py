from types import SimpleNamespace

from pipeline.footage.base import Asset
from pipeline.footage.web import discover, media_from_page, social_page
from pipeline.footage_stage import Rating, select_footage, source_windows
from pipeline.timeline_builder import _scene_shots


def test_official_page_resolves_video_file_and_public_embed(monkeypatch):
    page = "https://news.example.org/opening"
    html = """<meta property="og:title" content="New bridge opened in Tashkent">
              <video><source src="/new-bridge.mp4"></video>
              <iframe src="https://www.youtube-nocookie.com/embed/abcdefghijk"></iframe>
              <iframe src="https://other.example.org/ads"></iframe>"""
    monkeypatch.setattr("pipeline.footage.web.read_public_html", lambda url: (url, html))
    local, embed = media_from_page(page)
    assert local.page == embed.page == page
    assert local.download == "https://news.example.org/new-bridge.mp4"
    assert local.source_type == "file" and local.tags == "New bridge opened in Tashkent"
    assert embed.download == "https://www.youtube.com/watch?v=abcdefghijk"
    assert embed.source_type == "extractor"
    assert social_page("https://www.instagram.com/reel/abcdef/?igsh=tracking") == (
        "instagram", "https://www.instagram.com/reel/abcdef/",
    )


def test_telegram_needs_an_actual_file_in_public_embed(monkeypatch):
    page = "https://t.me/s/citynews/123"
    requested = []

    def fetch(url):
        requested.append(url)
        return url, '<video src="https://cdn.example.org/bridge.mp4"></video>'

    monkeypatch.setattr("pipeline.footage.web.read_public_html", fetch)
    video, = media_from_page(page)
    assert requested == ["https://t.me/citynews/123?embed=1"]
    assert video.provider == "telegram" and video.page == "https://t.me/citynews/123"
    assert video.source_type == "file"
    assert social_page("https://t.me/c/987654/123") is None


def test_verified_web_excerpt_wins_and_is_used_for_the_actual_cut(tmp_path, monkeypatch):
    settings = SimpleNamespace(footage={"providers": [], "web": {"enabled": True, "per_scene_search": True}},
                               llm=SimpleNamespace(provider="anthropic"), license_guard={}, editing=None)
    story = SimpleNamespace(category="policy", versions=[SimpleNamespace(language="uz", scenes=[
        SimpleNamespace(visual_mode="footage", voiceover="Yangi koʻprik ochildi."),
    ])])
    context = SimpleNamespace(snapshot=SimpleNamespace(settings=SimpleNamespace(pipeline=settings)),
                              run_dir=tmp_path / "runs/test", cost=None, report=lambda *_: None,
                              results={"shot_plan": {"scenes": [{"queries": ["opening", "bridge"],
                                       "description": "The bridge opens", "web_query": "Toshkent yangi ko‘prik",
                                       "event_footage": True}]}})
    asset = Asset(provider="web", id="bridge", page="https://example.org/news", download="https://example.org/video.mp4",
                  license_url="", duration=30, tags="Tashkent bridge opening, 10 May", source_type="file")
    rating = Rating(index=0, score=9, craft_score=9, quality_issues=[], shows_required_action=True,
                    has_identifiable_people=False, has_logos=False, has_text=False, watermark=False,
                    framing="wide", focus_x=.5, reason="Cars cross the bridge after the ribbon is cut",
                    window=2, event_evidence="Tashkent bridge opening")
    monkeypatch.setattr("pipeline.footage_stage.Claude", lambda *_: None)
    monkeypatch.setattr("pipeline.footage_stage.audited_script", lambda *_: story)
    monkeypatch.setattr("pipeline.footage_stage.discover", lambda *_: ([asset], []))
    monkeypatch.setattr("pipeline.footage_stage.build_pool", lambda *_: {"sources": [], "issues": []})
    monkeypatch.setattr("pipeline.footage_stage._rank_batch",
                        lambda *_, **_kwargs: [(rating, asset, tmp_path / "source.mp4")])
    scene, = select_footage(context, tmp_path)["scenes"]
    left, _ = source_windows(30)[1]
    assert scene["reason"] == "public_video"
    assert scene["items"][0]["source_window"] == list(source_windows(30)[1])

    monkeypatch.setattr("pipeline.timeline_builder._prepare_asset", lambda *_: "chosen.mp4")
    cuts, _ = _scene_shots(scene, [0, 90], tmp_path, "bridge", 1080, 1920)
    assert cuts[0]["asset"] == "chosen.mp4"
    assert cuts[0]["credit"]["source_start_sec"] == left
    assert cuts[0]["credit"]["source_end_sec"] == round(left + 3, 3)

    rating.event_evidence = "a different opening"
    scene, = select_footage(context, tmp_path)["scenes"]
    assert scene["reason"] == "no_verified_event_video" and not scene["items"]


def test_search_results_are_cached_in_a_fresh_container(tmp_path, monkeypatch):
    hit = {"url": "https://www.youtube.com/watch?v=abcdefghijk", "title": "Tokyo final"}
    monkeypatch.delenv("BRAVE_SEARCH_API_KEY", raising=False)
    monkeypatch.setattr("pipeline.footage.web._youtube_search", lambda query: [hit])
    monkeypatch.setattr("pipeline.footage.web.media_from_page", lambda url, **_: [])
    cache = tmp_path / "cache" / "web-search"
    _, issues = discover("Keldiyorova Tokyo final", [], cache, {"max_candidates": 2})
    assert issues == ["no_brave_search_key"]
    assert len(list(cache.glob("*.json"))) == 1
