import wave
from pathlib import Path

import numpy as np

from pipeline import music_picker
from pipeline.music_picker import bed, choose


class Response:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        return None

    def json(self):
        return self.data


def test_openverse_skips_songs_and_credits_the_creator(tmp_path, monkeypatch):
    results = [
        {"id": "song", "title": "Summer song", "duration": 180_000, "url": "https://cdn.example/song.mp3",
         "tags": [{"name": "vocal"}], "license_url": "https://creativecommons.org/licenses/by/4.0/"},
        {"id": "short", "title": "Sting", "duration": 9_000, "url": "https://cdn.example/sting.mp3"},
        {"id": "bed", "title": "Forward", "duration": 150_000, "url": "https://cdn.example/bed.mp3",
         "filetype": "mp3", "creator": "Composer", "source": "jamendo",
         "foreign_landing_url": "https://www.jamendo.com/track/1",
         "license_url": "https://creativecommons.org/licenses/by/4.0/"},
    ]
    requested = []
    monkeypatch.setattr(music_picker.httpx, "get", lambda *args, **kwargs: Response({"results": results}))
    monkeypatch.setattr(music_picker, "download", lambda url, *args, **kwargs: requested.append(url) or tmp_path / "bed.mp3")
    monkeypatch.setattr(music_picker, "_tempo", lambda *args: 112)
    track, credit, bpm = music_picker._openverse(60, tmp_path, tmp_path)
    assert requested == ["https://cdn.example/bed.mp3"]
    assert credit["author"] == "Composer" and credit["provider"] == "openverse:jamendo"
    assert credit["license_url"].endswith("/by/4.0/") and bpm == 112 and track == tmp_path / "bed.mp3"


def test_fallback_underscore_is_musical_and_marked_synthetic(tmp_path, monkeypatch):
    monkeypatch.setattr(music_picker, "_coverr", lambda *args: None)
    monkeypatch.setattr(music_picker, "_openverse", lambda *args: None)
    path, credit, bpm = choose(tmp_path, tmp_path, 12, cache=tmp_path)
    assert credit["synthetic"] and bpm == music_picker.BPM
    with wave.open(str(path), "rb") as stream:
        samples = np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2").astype(float)
        assert abs(stream.getnframes() / stream.getframerate() - 12) < .01
    assert 0 < np.max(np.abs(samples)) <= 32767 * .51
    # Energy changes from beat to beat: a groove, not a constant tone.
    beats = samples[:len(samples) // 1000 * 1000].reshape(-1, 1000)
    assert np.std(np.sqrt(np.mean(beats ** 2, axis=1))) > 50


def test_bed_is_deterministic(tmp_path):
    bed(tmp_path / "a.wav", 5)
    bed(tmp_path / "b.wav", 5)
    assert Path(tmp_path / "a.wav").read_bytes() == Path(tmp_path / "b.wav").read_bytes()
