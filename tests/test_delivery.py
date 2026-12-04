from pipeline.captions import caption_pages
from pipeline.packager import srt
from pipeline.revisions import apply_revision
from pipeline.timeline_builder import cuts_between


def test_subtitles_preserve_display_text_and_timing():
    content = srt([{"text": "Oʻzbekcha", "start": 0.340, "end": 0.9},
                   {"text": "ovoz", "start": 0.9, "end": 1.2}])
    assert content == "1\n00:00:00,340 --> 00:00:01,340\nOʻzbekcha ovoz\n"


def test_captions_do_not_show_next_scene_or_hold_through_pause():
    pages = caption_pages([{"text": "Алло?", "start": 0.15, "end": .39, "scene": 1},
                           {"text": "Слушаю.", "start": 1.6, "end": 1.9, "scene": 2}], 2.1)
    assert len(pages) == 2
    assert pages[0]["end"] < 1
    assert pages[1]["end"] == 2.1


def test_cut_planning_avoids_short_tail_when_boundaries_allow():
    assert cuts_between(0, 138, [], [2.0, 2.3, 4.1], False) == [0, 69, 138]


def test_revision_targets_only_one_scene():
    timeline = {"scenes": [
        {"from": 0, "to": 200, "label": "One", "shots": [{"kind": "video", "asset": "a"}]},
        {"from": 200, "to": 400, "label": "Two",
         "shots": [{"kind": "video", "asset": "b", "credit": {"id": "old"}}]},
    ]}
    assert apply_revision(timeline, 2, "replace_clip", new_label="Water") == (200, 400)
    assert timeline["scenes"][0]["shots"][0]["asset"] == "a"
    assert timeline["scenes"][1]["shots"][0]["asset"] is None
    assert timeline["scenes"][1]["shots"][0]["credit"] is None
