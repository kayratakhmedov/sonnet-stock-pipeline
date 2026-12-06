from itertools import pairwise

from pipeline.captions import caption_pages
from pipeline.packager import srt
from pipeline.revisions import apply_revision
from pipeline.timeline_builder import cuts_between, editorial_cut_points


def test_motion_check_distinguishes_a_repeated_fragment_from_a_still():
    import numpy as np

    from pipeline.qc import repeated_motion

    sample = np.random.default_rng(1).integers(32, 224, (8, 64)).astype(np.float32)
    assert repeated_motion(np.concatenate([sample, sample])) == 2
    assert repeated_motion(np.concatenate([sample, sample[::-1]])) is None
    assert repeated_motion(np.repeat(sample[:1], 16, axis=0)) is None


def test_final_repair_preserves_approved_shot_when_search_has_no_replacement(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from pipeline.final_audit import repair
    from pipeline.llm.schemas import FinalVisualReview, Revision

    monkeypatch.setattr('pipeline.final_audit.replacement_footage', lambda *args: [])
    timeline = {'hook': 'Opening', 'scenes': [
        {'from': 0, 'to': 120, 'shots': [{'kind': 'video', 'asset': 'approved.mp4', 'credit': None}]},
    ]}
    review = FinalVisualReview(scores=[], scenes=[], frames=[], revisions=[
        Revision(scene=1, issue='Find a better shot', action='replace_clip'),
    ])
    file = tmp_path / 'original.mp4'
    result, props, _, change, issues = repair(None, file, timeline, tmp_path, tmp_path,
                                              {'file': file.name}, {}, SimpleNamespace(hook_options=[]), review, 0)
    assert result == file and props == timeline and change is None
    assert timeline['scenes'][0]['shots'][0]['asset'] == 'approved.mp4'
    assert issues == ['Сцена 1: подходящая замена не найдена']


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


def test_paced_cuts_follow_speech_and_never_outrun_a_clip():
    from pipeline.timeline_builder import paced_cut_points

    words = [{"text": text, "start": i * .5, "end": i * .5 + .4} for i, text in enumerate(
        ["Метро.", "Новая", "линия", "откроется", "весной,", "и", "поезда", "будут", "ходить", "чаще.", "Это", "сократит", "дорогу."])]
    points = paced_cut_points(0, 240, words, [None, None, None, None], 78)
    lengths = [right - left for left, right in pairwise(points)]
    assert len(points) == 4 and all(length >= 39 for length in lengths)
    assert set(points[1:-1]) <= {round(word["start"] * 30) for word in words} | {round(word["end"] * 30) for word in words}
    # A 1.5 s first clip cannot carry an 8 s scene alone: the next clip takes over in time.
    short = paced_cut_points(0, 240, words, [45, 300], 300)
    assert len(short) == 3 and short[1] <= 45 + 15
    assert paced_cut_points(0, 240, words, [None], 78) == [0, 240]
    # A 5 s clip then a 2.3 s one over a 6.7 s scene: the cut comes late enough for the second
    # clip to reach the end, instead of halfway and a text card for the last 0.3 s.
    late = paced_cut_points(0, 201, words, [151, 68], 78)
    assert len(late) == 3 and 201 - late[1] <= 68 + 15 and late[1] <= 151 + 15


def test_editorial_cut_prefers_phrase_boundary_and_preserves_approved_footage():
    words = [{"text": "Съезд.", "start": .7, "end": 1.25},
             {"text": "Голосуют", "start": 1.6, "end": 1.9},
             {"text": "делегаты", "start": 2.05, "end": 2.65}]
    assert editorial_cut_points(0, 120, words, 2) == [0, 48, 120]
    current = [{"from": 0, "to": 60, "asset": "hall.mp4", "kind": "video"},
               {"from": 60, "to": 120, "asset": "vote.mp4", "kind": "video"}]
    timeline = {"footageLeads": True, "words": words, "scenes": [
        {"from": 0, "to": 120, "shots": current},
    ]}
    apply_revision(timeline, 1, "pace")
    assert timeline["scenes"][0]["shots"] == current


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


def test_media_inventory_counts_actual_frames_and_exposes_missing_scene(tmp_path):
    from pipeline.timeline_builder import _scene_shots
    from pipeline.visual_review import coverage_issues, media_coverage

    shots, reason = _scene_shots(
        {'kind': 'kinetic', 'items': [], 'reason': 'no_stock_credentials'},
        [0, 60], tmp_path, 'ru', 1080, 1920,
    )
    timeline = {'scenes': [
        {'shots': shots, 'mediaReason': reason, 'visualMode': 'footage'},
        {'shots': [{'from': 60, 'to': 120, 'kind': 'photo', 'asset': 'dog.jpg'}], 'visualMode': 'footage'},
        {'shots': [{'from': 120, 'to': 270, 'kind': 'video', 'asset': 'tap.mp4'}], 'visualMode': 'footage'},
    ]}
    coverage = media_coverage(timeline)
    assert coverage['frames'] == {'video': 150, 'photo': 60, 'graphics': 60}
    assert coverage['scenes'][0]['reason'] == 'no_stock_credentials'
    assert coverage_issues(coverage, {}) == ['Нет запланированного видеоряда в сценах 1']


def test_little_real_coverage_is_flagged_for_the_approver():
    from pipeline.visual_review import documentary_issues, media_coverage

    def timeline(provider):
        return {'scenes': [{'shots': [
            {'from': 0, 'to': 90, 'kind': 'video', 'asset': 'a.mp4', 'credit': {'provider': provider, 'id': '1'}},
            {'from': 90, 'to': 180, 'kind': 'video', 'asset': 'b.mp4', 'credit': {'provider': 'pexels', 'id': '2'}},
        ]}]}

    real = media_coverage(timeline('youtube'))
    assert real['documentary_frames'] == 90 and documentary_issues(real, {}) == []
    stock = media_coverage(timeline('pixabay'))
    assert documentary_issues(stock, {})[0].startswith('Реальной хроники по теме 0%')
    assert documentary_issues(stock, {'minimum_documentary_fraction': 0}) == []


def test_storyboard_requires_a_unique_judgment_for_every_scene():
    from pipeline.llm.schemas import SceneReview, VisualReview
    from pipeline.visual_review import visual_review_issues

    review = VisualReview(scores=[], revisions=[], scenes=[
        SceneReview(scene=1, outcome='pass', evidence='A dog is visible.'),
        SceneReview(scene=1, outcome='pass', evidence='A dog is visible.'),
        SceneReview(scene=3, outcome='visual_mismatch', evidence='The shot shows a sink.',
                    correction='Show a safe distance.'),
    ])
    issues = visual_review_issues(review, 3)
    assert 'каждую сцену' in issues[0]
    assert issues[1] == 'Сцена 3: Show a safe distance.'


def test_short_movie_tail_rests_briefly_then_hands_over_to_graphics(tmp_path, monkeypatch):
    from pipeline.timeline_builder import _scene_shots

    monkeypatch.setattr('pipeline.timeline_builder._asset_duration', lambda path: 2.0)
    monkeypatch.setattr('pipeline.timeline_builder._prepare_asset', lambda *args: 'tap.mp4')
    source = {'kind': 'video', 'path': 'source.webm', 'credit': {'provider': 'commons_demo', 'id': 'tap'}}
    shots, reason = _scene_shots({'kind': 'video', 'items': [source], 'reason': 'curated_demo'},
                                 [0, 60, 120, 180], tmp_path, 'test', 1080, 1920)
    # A clip may rest on its last frame for at most half a second, never loop or stretch.
    assert [(shot['kind'], shot['from'], shot['to']) for shot in shots] == [
        ('video', 0, 73), ('kinetic', 73, 180),
    ]
    assert reason == 'video_ends_before_scene' and shots[1]['asset'] is None


def test_final_audit_rejects_all_graphics_even_with_perfect_scores(tmp_path, monkeypatch):
    from pathlib import Path

    from pipeline.brief_loader import Brief
    from pipeline.cost_tracker import CostTracker
    from pipeline.files import file_sha256, write_json
    from pipeline.final_audit import CRITERIA, audit_final, final_review_issues
    from pipeline.llm.schemas import Criterion, FinalVisualReview, FrameReview, SceneReview
    from pipeline.run_store import RunStore
    from pipeline.runner import StageContext
    from pipeline.script_writer import _fixture
    from pipeline.settings import load_settings

    settings = load_settings(Path(__file__).resolve().parents[1])
    store = RunStore(tmp_path)
    snapshot = store.create(Brief(task="Помощь бездомным животным"), settings, lang="ru")
    run = store.directory(snapshot.run_id)
    cost = CostTracker(run / 'cost.json', {}, warn_prompt_tokens=90_000)
    context = StageContext(snapshot, run, {}, cost)
    script = _fixture(context)
    version = script.versions[0]
    decisions = [SceneReview(scene=i, outcome='pass', evidence=scene.voiceover,
                             visual_evidence='Проверка запланированного изображения')
                 for i, scene in enumerate(version.scenes, 1)]
    perfect = FinalVisualReview(scores=[Criterion(criterion=c, score=10, reason='Test') for c in CRITERIA],
                                revisions=[], scenes=decisions,
                                frames=[FrameReview(frame=12, outcome='pass', observation='A graphic', defects=[])])
    timeline = {'cta': version.cta, 'words': [], 'scenes': [
        {'visualMode': 'footage', 'shots': [
            {'from': i * 150, 'to': (i + 1) * 150, 'kind': 'kinetic', 'asset': None},
        ]} for i, scene in enumerate(version.scenes)
    ]}
    (run / 'qc').mkdir()
    (run / 'render').mkdir()
    (run / 'final_audit').mkdir()
    video = run / 'render/ru.mp4'
    video.write_bytes(b'encoded fixture')
    inspected = [{'frame': 12, 'label': 'test'}]
    write_json(run / 'qc' / 'ru.json', timeline)
    context.results.update(
        script_audit={'script': script.model_dump(), 'audit': {'status': 'pass', 'history': [
            {'languages': [{'language': 'ru', 'selected_hook': 0, 'hook_reason': 'Test',
                            'scores': [], 'corrections': [], 'scenes': [s.model_dump() for s in decisions]}]},
        ]}},
        editor={'status': 'pass', 'history': [perfect.model_dump(exclude={'frames'})]},
        footage={'providers': []},
        music={'versions': [{'language': 'ru', 'provider': 'edge'}]},
        qc={'versions': [{'file': 'ru.mp4', 'path': 'render/ru.mp4', 'language': 'ru',
                          'timeline': 'ru.json', 'evidence': ['sheet.jpg'], 'inspected_frames': inspected,
                          'video_sha256': file_sha256(video), 'checks': [{'status': 'pass', 'errors': []}]}]},
    )

    class Auditor:
        def ask(self, role, prompt, payload, schema, *, images):
            assert payload['coverage']['frames']['video'] == 0
            assert payload['frames'] == inspected and images == [run / 'qc/sheet.jpg']
            return perfect

    monkeypatch.setattr('pipeline.final_audit.Claude', lambda *args: Auditor())
    entry, = audit_final(context, run / 'final_audit')['versions']
    assert entry['review_evidence'][0]['video_sha256'] == file_sha256(video)
    issues = final_review_issues(perfect, timeline, [*inspected, {'frame': 29}], {'errors': []},
                                 {'minimum_score': 7, 'minimum_mean': 8})
    assert any('каждый показанный кадр' in issue for issue in issues)
    assert entry['verdict'] == 'needs_human'
    assert 'Недостаточно времени с видео или фото' in entry['issues']
    assert entry['history'][0]['scores'][0]['score'] == 10


def test_a_redone_audit_is_packaged_as_the_next_version(tmp_path):
    from pipeline.files import write_json
    from pipeline.packager import packaged_version

    videos = {"uz-9x16": "aaa", "ru-9x16": "bbb"}
    assert packaged_version(tmp_path, videos) == (None, 1)
    # A manifest written before the files were recorded is never mistaken for the new files.
    write_json(tmp_path / "v1/manifest.json", {"version": 1, "versions": []})
    assert packaged_version(tmp_path, videos) == (None, 2)
    write_json(tmp_path / "v2/manifest.json", {"version": 2, "versions": [], "videos": videos})
    assert packaged_version(tmp_path, videos)[1] == 2 and packaged_version(tmp_path, videos)[0]["version"] == 2
    assert packaged_version(tmp_path, {**videos, "ru-9x16": "ccc"}) == (None, 3)
