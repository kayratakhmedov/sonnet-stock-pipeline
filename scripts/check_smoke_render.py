"""Verify the encoded result of the Remotion environment check."""

import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path


def main(path: Path) -> None:
    probe = subprocess.check_output(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=codec_name,width,height,avg_frame_rate:format=duration",
            "-of", "json", str(path),
        ],
        text=True,
    )
    info = json.loads(probe)
    stream = info["streams"][0]
    dimensions = (stream["width"], stream["height"])
    fps = Fraction(stream["avg_frame_rate"])
    duration = float(info["format"]["duration"])
    if stream["codec_name"] != "h264" or dimensions != (1080, 1920):
        raise SystemExit(f"Ожидалось видео H.264 1080×1920, получено {stream}")
    if fps != 30 or abs(duration - 3.0) > 1 / 30:
        raise SystemExit(f"Ожидалось 30 fps и 3 с, получено {fps} fps и {duration} с")
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "null", "-"], check=True)
    print(f"Проверено FFmpeg: H.264, 1080×1920, {fps} fps, {duration:.2f} с")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
