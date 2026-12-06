import json
import subprocess
import sys
from pathlib import Path

import pytest

from pipeline.media import ffmpeg

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".claude/skills/video-review/scripts/watch_video.py"
# The production image leaves agent tooling out (.dockerignore), so CI inside Docker skips this.
pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="video-review skill is not in this checkout")


def test_video_review_lays_out_picture_sound_and_words(tmp_path):
    video = tmp_path / "video.mp4"
    ffmpeg("-loglevel", "error", "-f", "lavfi", "-i", "color=white:s=360x640:d=2:r=25",
           "-f", "lavfi", "-i", "color=black:s=360x640:d=2:r=25",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=4,volume=0.3",
           "-filter_complex", "[0][1]concat=n=2:v=1[v]", "-map", "[v]", "-map", "2:a",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(video))
    (tmp_path / "subtitles.srt").write_text(
        "1\n00:00:00,200 --> 00:00:03,800\nКод из СМС никому не называйте\n", encoding="utf-8")
    out = tmp_path / "review"
    result = subprocess.run([sys.executable, str(SCRIPT), str(video), "--out", str(out), "--no-asr"],
                            capture_output=True, text=True, timeout=300, check=False)
    assert result.returncode == 0, result.stderr
    metrics = json.loads((out / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["shots"]["count"] == 2 and abs(metrics["shots"]["cuts"][0] - 2.0) < 0.1
    assert metrics["speech"]["source"] == "subtitles (approximate timing)" and metrics["speech"]["words"] == 6
    assert -60 < metrics["loudness"]["integrated_lufs"] < 0  # measured, whatever the level
    assert any("Frozen picture" in flag for flag in metrics["flags"])  # two still colour plates
    report = (out / "report.md").read_text(encoding="utf-8")
    assert "| 00:00.0 | 1 | Код" in report
    for name in ("audio.png", "timeline-01.jpg", "shots-01.jpg"):
        assert (out / name).stat().st_size > 1000
