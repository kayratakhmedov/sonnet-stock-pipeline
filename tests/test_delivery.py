from pipeline.packager import srt
from pipeline.revisions import apply_revision


def test_subtitles_preserve_display_text_and_timing():
    content = srt([{"text": "Oʻzbekcha", "start": 0.340, "end": 0.9},
                   {"text": "ovoz", "start": 0.9, "end": 1.2}])
    assert content == "1\n00:00:00,340 --> 00:00:01,200\nOʻzbekcha ovoz\n"


def test_revision_targets_only_one_scene():
    timeline = {"scenes": [
        {"from": 0, "to": 200, "label": "One", "shots": [{"kind": "video", "asset": "a"}]},
        {"from": 200, "to": 400, "label": "Two", "shots": [{"kind": "video", "asset": "b"}]},
    ]}
    assert apply_revision(timeline, 2, "replace_clip", new_label="Water") == (200, 400)
    assert timeline["scenes"][0]["shots"][0]["asset"] == "a"
    assert timeline["scenes"][1]["shots"][0]["asset"] is None
