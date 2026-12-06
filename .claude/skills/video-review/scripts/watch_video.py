#!/usr/bin/env python3
"""Turn a video into material Claude can review from start to end, picture and sound.

Claude reads text and images, not video or audio streams. This script lays the whole video
out in those two forms:
  - every second (or every --every seconds) as a captioned frame, with the words spoken then;
  - one frame per shot (a storyboard) and full-resolution key frames for reading on-screen text;
  - the full timed transcript (faster-whisper, when installed) and the reference subtitles;
  - an audio picture: waveform, spectrogram, loudness curve, speech and motion lanes, cuts;
  - measurements: EBU R128 loudness, true peak, pauses, speech rate, music level under the
    voice, music tempo estimate, low-confidence words, transcript vs subtitle mismatches.

Usage:
  watch_video.py VIDEO [--out DIR] [--every SECONDS] [--language auto|ru|uz|en|...]
                 [--model small] [--no-asr] [--reference subtitles.srt]

Needs ffmpeg/ffprobe, numpy and Pillow. faster-whisper is optional (pip install faster-whisper);
its model is downloaded from huggingface.co on first use.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
import wave
from difflib import SequenceMatcher
from itertools import pairwise
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "C:/Windows/Fonts/arial.ttf",
]
SAMPLE_RATE = 16_000
MAX_CELLS = 150

# Heuristic targets for vertical news shorts. They flag what to look at, not verdicts.
TARGETS = {
    "integrated_lufs": (-16.0, -12.0),
    "true_peak_max": -1.0,
    "longest_shot": 4.5,
    "first_cut_by": 3.0,
    "speech_starts_by": 1.0,
    "pause_inside_speech": 0.8,
    "words_per_minute": (130, 200),
    "voice_over_music_db": 8.0,
    "freeze_seconds": 0.6,
}


def font(size: int) -> ImageFont.ImageFont:
    for path in FONTS:
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def run(*args: str, timeout: int = 1800) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)


def tc(seconds: float) -> str:
    seconds = max(0.0, seconds)
    return f"{int(seconds // 60):02d}:{seconds % 60:04.1f}"


def short_tc(seconds: float) -> str:
    whole = abs(seconds - round(seconds)) < 0.05
    return f"{int(seconds // 60)}:{round(seconds) % 60:02d}" if whole else f"{int(seconds // 60)}:{seconds % 60:04.1f}"


def probe(path: Path) -> dict:
    result = run("ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path))
    if result.returncode:
        sys.exit(f"ffprobe could not read {path}: {result.stderr.strip()[:300]}")
    data = json.loads(result.stdout)
    video = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    audio = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
    if video is None:
        sys.exit("No video stream")
    num, _, den = video.get("avg_frame_rate", "0/1").partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 0.0
    return {"duration": float(data["format"]["duration"]), "width": int(video["width"]),
            "height": int(video["height"]), "fps": round(fps, 3), "video_codec": video.get("codec_name"),
            "audio": bool(audio), "audio_codec": audio.get("codec_name") if audio else None,
            "sample_rate": int(audio.get("sample_rate", 0)) if audio else 0,
            "channels": int(audio.get("channels", 0)) if audio else 0}


# ---------------------------------------------------------------- picture analysis

def detect_cuts(path: Path, threshold: float) -> list[float]:
    err = run("ffmpeg", "-hide_banner", "-nostdin", "-i", str(path), "-an", "-vf",
              f"scale=320:-2,select='gt(scene,{threshold})',showinfo", "-f", "null", "-").stderr
    return sorted({round(float(t), 2) for t in re.findall(r"pts_time:([0-9.]+)", err) if float(t) > 0.05})


def black_and_freeze(path: Path, duration: float) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    err = run("ffmpeg", "-hide_banner", "-nostdin", "-i", str(path), "-an", "-vf",
              f"blackdetect=d=0.1:pix_th=0.10,freezedetect=n=0.002:d={TARGETS['freeze_seconds']}",
              "-f", "null", "-").stderr
    black = [(float(a), float(b)) for a, b in re.findall(r"black_start:([0-9.]+) black_end:([0-9.]+)", err)]
    starts = [float(v) for v in re.findall(r"freeze_start: ([0-9.]+)", err)]
    ends = [float(v) for v in re.findall(r"freeze_end: ([0-9.]+)", err)]
    ends += [duration] * (len(starts) - len(ends))
    merged: list[tuple[float, float]] = []
    for start, end in zip(starts, ends, strict=True):
        if merged and start - merged[-1][1] < 0.05:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return black, merged


def motion_curve(path: Path, info: dict) -> np.ndarray:
    """Mean absolute luma change between frames 0.1 s apart (0-255 scale), one value per 0.1 s."""
    width = 64 if info["width"] >= info["height"] else 36
    height = max(2, round(width * info["height"] / info["width"] / 2) * 2)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-an", "-vf",
                          f"fps=10,scale={width}:{height},format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, timeout=1800, check=False).stdout
    frames = np.frombuffer(raw, np.uint8)
    frames = frames[: len(frames) // (width * height) * width * height].reshape(-1, height, width)
    if len(frames) < 2:
        return np.zeros(1)
    diff = np.abs(np.diff(frames.astype(np.float32), axis=0)).mean(axis=(1, 2))
    return np.concatenate([[0.0], diff])


def grab(path: Path, at: float, target: Path, width: int | None = None) -> Path | None:
    scale = ["-vf", f"scale={width}:-2"] if width else []
    run("ffmpeg", "-v", "error", "-nostdin", "-y", "-ss", f"{max(0.0, at):.3f}", "-i", str(path),
        "-frames:v", "1", *scale, "-q:v", "3", str(target))
    return target if target.is_file() else None


# ---------------------------------------------------------------- sound analysis

def loudness(path: Path) -> dict:
    err = run("ffmpeg", "-hide_banner", "-nostats", "-nostdin", "-i", str(path), "-vn",
              "-af", "ebur128=peak=true:framelog=info", "-f", "null", "-").stderr
    series = [(float(t), float(m)) for t, m in re.findall(r"t: ([0-9.]+)\s+TARGET:.*?M:\s*(-?[0-9.]+)", err)]
    summary = err[err.rfind("Summary:"):] if "Summary:" in err else ""

    def value(pattern: str) -> float | None:
        found = re.search(pattern, summary)
        return float(found.group(1)) if found else None

    return {"integrated_lufs": value(r"I:\s+(-?[0-9.]+) LUFS"), "range_lu": value(r"LRA:\s+(-?[0-9.]+) LU"),
            "true_peak_dbtp": value(r"Peak:\s+(-?[0-9.]+) dBFS"), "momentary": series}


def silences(path: Path) -> list[tuple[float, float]]:
    err = run("ffmpeg", "-hide_banner", "-nostats", "-nostdin", "-i", str(path), "-vn",
              "-af", "silencedetect=noise=-45dB:d=0.35", "-f", "null", "-").stderr
    starts = [float(v) for v in re.findall(r"silence_start: (-?[0-9.]+)", err)]
    ends = [float(v) for v in re.findall(r"silence_end: ([0-9.]+)", err)]
    return list(zip(starts, ends + [float("nan")] * (len(starts) - len(ends)), strict=True))


def read_audio(path: Path, work: Path) -> tuple[np.ndarray, Path]:
    target = work / "audio-16k.wav"
    run("ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(path), "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE),
        "-c:a", "pcm_s16le", str(target))
    with wave.open(str(target)) as handle:
        samples = np.frombuffer(handle.readframes(handle.getnframes()), np.int16).astype(np.float32) / 32768
    return samples, target


def spectrogram(samples: np.ndarray) -> np.ndarray:
    """Magnitude in dB, 10 ms hop, 0-8 kHz; rows are frequencies from low to high."""
    size, hop = 512, SAMPLE_RATE // 100
    if len(samples) < size:
        return np.full((size // 2 + 1, 1), -100.0)
    count = 1 + (len(samples) - size) // hop
    index = np.arange(size)[None, :] + hop * np.arange(count)[:, None]
    frames = samples[index] * np.hanning(size)[None, :]
    magnitude = np.abs(np.fft.rfft(frames, axis=1)).T
    return 20 * np.log10(magnitude + 1e-6)


def tempo(spec: np.ndarray) -> tuple[float | None, float]:
    """Rough music tempo from spectral flux autocorrelation, with a 0-1 confidence."""
    flux = np.maximum(np.diff(spec, axis=1), 0).sum(axis=0)
    if len(flux) < 600:
        return None, 0.0
    flux = flux - flux.mean()
    corr = np.correlate(flux, flux, mode="full")[len(flux) - 1:]
    lags = np.arange(len(corr))
    window = (lags >= 100 * 60 / 180) & (lags <= 100 * 60 / 70)  # 70-180 BPM at 100 frames/s
    if not window.any() or corr[0] <= 0:
        return None, 0.0
    best = lags[window][np.argmax(corr[window])]
    confidence = float(corr[best] / corr[0])
    return round(6000 / best, 1), round(confidence, 2)


# ---------------------------------------------------------------- words

def transcribe(samples: np.ndarray, language: str, model_name: str) -> tuple[list[dict], str]:
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return [], "faster-whisper is not installed (pip install faster-whisper)"
    try:
        model = WhisperModel(model_name, device="cpu", compute_type="int8")
        # Decoded samples, not a path: faster-whisper's own file reader breaks on some PyAV versions.
        segments, details = model.transcribe(samples, language=None if language == "auto" else language,
                                             word_timestamps=True, vad_filter=True, beam_size=5)
        words = [{"start": round(w.start, 2), "end": round(w.end, 2), "text": w.word.strip(),
                  "probability": round(w.probability, 2)} for segment in segments for w in (segment.words or [])]
    except Exception as exc:  # noqa: BLE001 - a blocked model download or CPU issue must not stop the review
        return [], f"transcription failed: {type(exc).__name__}: {str(exc)[:200]}"
    return words, f"faster-whisper {model_name}, language {details.language} (p={details.language_probability:.2f})"


def read_srt(path: Path) -> list[dict]:
    cues = []
    stamp = r"(\d+):(\d+):(\d+)[,.](\d+)"
    for block in re.split(r"\n\s*\n", path.read_text(encoding="utf-8-sig")):
        found = re.search(stamp + r"\s*-->\s*" + stamp, block)
        if not found:
            continue
        h1, m1, s1, f1, h2, m2, s2, f2 = map(int, found.groups())
        text = " ".join(line.strip() for line in block[found.end():].strip().splitlines())
        text = re.sub(r"<[^>]+>", "", text).strip()
        if text:
            cues.append({"start": h1 * 3600 + m1 * 60 + s1 + f1 / 1000,
                         "end": h2 * 3600 + m2 * 60 + s2 + f2 / 1000, "text": text})
    return cues


def cue_words(cues: list[dict]) -> list[dict]:
    """Spread each subtitle cue's words evenly over the cue: approximate word timings."""
    words = []
    for cue in cues:
        tokens = cue["text"].split()
        step = (cue["end"] - cue["start"]) / max(1, len(tokens))
        words += [{"start": round(cue["start"] + i * step, 2), "end": round(cue["start"] + (i + 1) * step, 2),
                   "text": token, "probability": None} for i, token in enumerate(tokens)]
    return words


# One spelling for comparison: Whisper writes Uzbek in old Latin or Cyrillic, MediaGrid subtitles
# use the new alphabet (ş, ç, ö, ğ). Both sides go through the same map, so Russian is unaffected.
CYRILLIC = dict(zip("абвгдезийклмнопрстуфхцчшщъыьэюяёўқғҳ",
                    ["a", "b", "v", "g", "d", "e", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s", "t",
                     "u", "f", "x", "ts", "ch", "sh", "sh", "", "i", "", "e", "yu", "ya", "yo", "o", "q", "g", "h"]))
CYRILLIC["ж"] = "j"
LATIN = {"ş": "sh", "ç": "ch", "ö": "o", "ğ": "g", "ñ": "ng"}


def norm(token: str) -> str:
    text = token.casefold()
    text = "".join(LATIN.get(ch, CYRILLIC.get(ch, ch)) for ch in text)
    return re.sub(r"[^\w]", "", text)


def compare(heard: list[dict], expected: list[dict]) -> tuple[float | None, list[dict]]:
    """Word error rate of the recognised speech against the subtitles, and where they differ."""
    a = [norm(w["text"]) for w in expected]
    b = [norm(w["text"]) for w in heard]
    keep_a = [i for i, t in enumerate(a) if t]
    keep_b = [i for i, t in enumerate(b) if t]
    if not keep_a or not keep_b:
        return None, []
    matcher = SequenceMatcher(a=[a[i] for i in keep_a], b=[b[i] for i in keep_b], autojunk=False)
    edits, diffs = 0, []
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal":
            continue
        edits += max(i2 - i1, j2 - j1)
        at = heard[keep_b[j1]]["start"] if j1 < len(keep_b) else heard[keep_b[-1]]["end"]
        diffs.append({"at": at, "expected": " ".join(expected[keep_a[i]]["text"] for i in range(i1, i2)),
                      "heard": " ".join(heard[keep_b[j]]["text"] for j in range(j1, j2))})
    return round(edits / len(keep_a), 3), diffs


# ---------------------------------------------------------------- layout

def wrap(draw: ImageDraw.ImageDraw, text: str, face, width: int, lines: int) -> list[str]:
    out, line = [], ""
    for word in text.split():
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=face) <= width:
            line = trial
            continue
        if line:
            out.append(line)
        line = word
        if len(out) == lines:
            break
    if line and len(out) < lines:
        out.append(line)
    if len(out) == lines and " ".join(out) != text.strip():
        out[-1] = out[-1].rstrip(".,") + "…"
    return out


def sheet(cells: list[dict], target: Path, columns: int, cell: tuple[int, int], caption_lines: int = 3) -> Path:
    """Grid of frames, each with a header line (timecode, marks) and the words spoken under it."""
    head, body, tag = font(16), font(15), font(14)
    band = 24 + 19 * caption_lines
    rows = math.ceil(len(cells) / columns)
    columns = min(columns, len(cells))
    image = Image.new("RGB", (columns * cell[0], rows * (cell[1] + band)), "#111")
    draw = ImageDraw.Draw(image)
    for index, item in enumerate(cells):
        x, y = index % columns * cell[0], index // columns * (cell[1] + band)
        if item.get("frame") and Path(item["frame"]).is_file():
            with Image.open(item["frame"]) as frame:
                fitted = frame.convert("RGB")
                fitted.thumbnail(cell)
                image.paste(fitted, (x + (cell[0] - fitted.width) // 2, y + (cell[1] - fitted.height) // 2))
        # Marks sit on the picture's lower edge so the caption band keeps its full width.
        tx = x + 4
        for mark in item.get("tags", []):
            size = draw.textlength(mark, font=tag)
            draw.rectangle((tx, y + cell[1] - 22, tx + size + 8, y + cell[1] - 3), fill="#d7261e")
            draw.text((tx + 4, y + cell[1] - 21), mark, font=tag, fill="white")
            tx += size + 12
        colour = "#ff5a4f" if item.get("alert") else "#ffd84d"
        draw.rectangle((x, y + cell[1], x + cell[0] - 1, y + cell[1] + band - 1), fill="#1d1d1d")
        draw.text((x + 6, y + cell[1] + 3), item["header"], font=head, fill=colour)
        for n, line in enumerate(wrap(draw, item.get("words") or "·", body, cell[0] - 12, caption_lines)):
            draw.text((x + 6, y + cell[1] + 24 + n * 19), line, font=body, fill="#f2f2f2")
        draw.rectangle((x, y, x + cell[0] - 1, y + cell[1] + band - 1), outline="#000", width=2)
    image.save(target, quality=86)
    return target


def colourmap(values: np.ndarray) -> np.ndarray:
    stops = np.array([[8, 8, 30], [70, 20, 110], [190, 50, 90], [250, 150, 40], [252, 250, 180]], np.float32)
    position = np.clip(values, 0, 1) * (len(stops) - 1)
    low = np.floor(position).astype(int).clip(0, len(stops) - 2)
    frac = (position - low)[..., None]
    return (stops[low] * (1 - frac) + stops[low + 1] * frac).astype(np.uint8)


def audio_picture(target: Path, duration: float, samples: np.ndarray | None, spec: np.ndarray | None,
                  momentary: list[tuple[float, float]], words: list[dict], motion: np.ndarray,
                  cuts: list[float], silences_: list[tuple[float, float]]) -> Path:
    width, left = 1700, 110
    lanes = [("Waveform", 110), ("Spectrogram\n0-8 kHz", 220), ("Loudness\nLUFS", 150), ("Speech", 34),
             ("Motion", 70)]
    height = 40 + sum(h + 8 for _, h in lanes) + 30
    image = Image.new("RGB", (width, height), "#0d0d0d")
    draw = ImageDraw.Draw(image)
    label, small = font(15), font(13)
    plot = width - left - 10

    def x_of(t: float) -> int:
        return left + int(plot * min(max(t, 0), duration) / max(duration, 1e-6))

    step = 1 if duration <= 40 else 2 if duration <= 90 else 5 if duration <= 300 else 30
    for second in range(0, int(duration) + 1, step):
        draw.line((x_of(second), 30, x_of(second), height - 25), fill="#262626")
        draw.text((x_of(second) - 8, 8), tc(second)[:5] if duration >= 60 else f"{second}s", font=small, fill="#aaa")
    y = 40
    for name, lane_height in lanes:
        draw.multiline_text((8, y + 4), name, font=label, fill="#ddd")
        box = (left, y, left + plot, y + lane_height)
        draw.rectangle(box, outline="#333")
        if name == "Waveform" and samples is not None and len(samples):
            columns = np.array_split(np.abs(samples), plot)
            for i, column in enumerate(columns):
                peak = float(column.max()) if len(column) else 0.0
                rms = float(np.sqrt((column ** 2).mean())) if len(column) else 0.0
                mid = y + lane_height / 2
                draw.line((left + i, mid - peak * lane_height / 2, left + i, mid + peak * lane_height / 2), fill="#3d6f9e")
                draw.line((left + i, mid - rms * lane_height / 2, left + i, mid + rms * lane_height / 2), fill="#8fd3ff")
        elif name.startswith("Spectrogram") and spec is not None:
            scaled = np.clip((spec - (spec.max() - 80)) / 80, 0, 1)[::-1]
            picture = Image.fromarray(colourmap(scaled)).resize((plot, lane_height), Image.BILINEAR)
            image.paste(picture, (left, y))
        elif name.startswith("Loudness") and momentary:
            for ref, colour in ((-14, "#2f7d32"), (-23, "#555"), (-30, "#444")):
                ry = y + lane_height * (0 - ref) / 50
                draw.line((left, ry, left + plot, ry), fill=colour)
                draw.text((left + 4, ry - 15), f"{ref}", font=small, fill=colour)
            points = [(x_of(t), y + lane_height * min(50.0, max(0.0, -m)) / 50) for t, m in momentary]
            if len(points) > 1:
                draw.line(points, fill="#ffcf40", width=2)
        elif name == "Speech":
            for word in words:
                draw.rectangle((x_of(word["start"]), y + 4, max(x_of(word["start"]) + 1, x_of(word["end"])),
                                y + lane_height - 4), fill="#4fc36a")
            for start, end in silences_:
                end = duration if math.isnan(end) else end
                draw.rectangle((x_of(start), y + lane_height - 6, x_of(end), y + lane_height - 2), fill="#666")
        elif name == "Motion" and len(motion) > 1:
            scale = max(8.0, float(np.percentile(motion, 98)))
            points = [(x_of(i / 10), y + lane_height - lane_height * min(1.0, v / scale)) for i, v in enumerate(motion)]
            draw.line(points, fill="#c792ea", width=1)
        y += lane_height + 8
    for cut in cuts:
        draw.line((x_of(cut), 30, x_of(cut), height - 25), fill="#ff5a4f", width=2)
    draw.text((left, height - 22), "red lines: picture cuts · green: speech · grey: silence · loudness lines at -14/-23/-30 LUFS",
              font=small, fill="#999")
    image.save(target)
    return target


# ---------------------------------------------------------------- report

def within(items: list[dict], start: float, end: float) -> list[dict]:
    return [w for w in items if w["end"] > start and w["start"] < end]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("video", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--every", type=float, default=1.0, help="seconds between timeline frames")
    parser.add_argument("--language", default="auto", help="speech language for recognition: auto, ru, uz, en...")
    parser.add_argument("--model", default="small", help="faster-whisper model: tiny, base, small, medium, large-v3")
    parser.add_argument("--no-asr", action="store_true", help="skip speech recognition")
    parser.add_argument("--reference", type=Path, help="subtitles (.srt) of what should be said")
    parser.add_argument("--cut-threshold", type=float, default=0.3)
    args = parser.parse_args()

    video = args.video.resolve()
    if not video.is_file():
        sys.exit(f"No such file: {video}")
    out = (args.out or Path.cwd() / "video-review" / video.stem).resolve()
    (out / "frames").mkdir(parents=True, exist_ok=True)
    (out / "shots").mkdir(exist_ok=True)
    (out / "key").mkdir(exist_ok=True)
    info = probe(video)
    duration = info["duration"]
    every = max(args.every, duration / MAX_CELLS)
    print(f"Reviewing {video.name}: {duration:.1f} s, {info['width']}x{info['height']}, one frame every {every:.2f} s")

    cuts = detect_cuts(video, args.cut_threshold)
    black, frozen = black_and_freeze(video, duration)
    motion = motion_curve(video, info)
    bounds = [0.0, *cuts, duration]
    shots = [(a, b) for a, b in pairwise(bounds) if b - a > 0.04]

    samples = spec = None
    loud = {"integrated_lufs": None, "range_lu": None, "true_peak_dbtp": None, "momentary": []}
    quiet: list[tuple[float, float]] = []
    words: list[dict] = []
    asr_note = "no audio stream"
    bpm, bpm_confidence = None, 0.0
    if info["audio"]:
        loud = loudness(video)
        quiet = silences(video)
        samples, wav = read_audio(video, out)
        spec = spectrogram(samples)
        bpm, bpm_confidence = tempo(spec)
        words, asr_note = ([], "speech recognition skipped (--no-asr)") if args.no_asr else transcribe(
            samples, args.language, args.model)
        wav.unlink(missing_ok=True)

    reference_path = args.reference or next((p for p in (video.with_suffix(".srt"), video.parent / "subtitles.srt")
                                             if p.is_file()), None)
    expected = cue_words(read_srt(reference_path)) if reference_path else []
    timing = words or expected  # recognised words first; subtitles give approximate timing otherwise
    wer, mismatches = compare(words, expected) if words and expected else (None, [])

    # Timeline frames, each captioned with the words heard in its interval.
    cells, rows = [], []
    momentary = loud["momentary"]
    for i in range(math.ceil(duration / every)):
        start = i * every
        end = min(duration, start + every)
        frame = grab(video, min(start + 0.04, duration - 0.05), out / "frames" / f"{i:04d}.jpg", 270)
        heard = " ".join(w["text"] for w in within(timing, start, end))
        marks = []
        if any(start <= c < end for c in cuts):
            marks.append("CUT")
        if any(a < end and b > start for a, b in black):
            marks.append("BLACK")
        if any(a < end and b > start for a, b in frozen):
            marks.append("FROZEN")
        window = [m for t, m in momentary if start <= t < end and m > -70]
        level = round(float(np.mean(window)), 1) if window else None
        moves = motion[int(start * 10): max(int(start * 10) + 1, int(end * 10))]
        movement = round(float(np.median(moves)), 1) if len(moves) else 0.0
        shot = next(n for n, (a, b) in enumerate(shots, 1) if a <= start + 1e-6 < b or n == len(shots))
        header = f"{short_tc(start)}  #{shot}  {'' if level is None else f'{level:.0f} LUFS'}".strip()
        cells.append({"frame": frame, "header": header, "words": heard, "tags": marks,
                      "alert": bool({"BLACK", "FROZEN"} & set(marks))})
        rows.append({"start": round(start, 2), "shot": shot, "words": heard, "lufs": level, "motion": movement,
                     "events": marks})

    portrait = info["height"] > info["width"]
    cell = (216, 384) if portrait else (384, 216)
    columns = 6 if portrait else 4
    per_sheet = columns * (2 if portrait else 3)
    sheets = [sheet(cells[i:i + per_sheet], out / f"timeline-{n:02d}.jpg", columns, cell)
              for n, i in enumerate(range(0, len(cells), per_sheet), 1)]

    # One frame per shot, a little after the cut so transitions have settled.
    shot_cells = []
    for n, (a, b) in enumerate(shots, 1):
        frame = grab(video, a + min(0.3, (b - a) / 3), out / "shots" / f"{n:03d}.jpg", 270)
        spoken = " ".join(w["text"] for w in within(timing, a, b))
        long = b - a > TARGETS["longest_shot"]
        shot_cells.append({"frame": frame, "header": f"#{n}  {short_tc(a)}  {b - a:.1f} s", "words": spoken,
                           "alert": long, "tags": ["LONG"] if long else []})
    storyboards = [sheet(shot_cells[i:i + per_sheet], out / f"shots-{n:02d}.jpg", columns, cell, caption_lines=4)
                   for n, i in enumerate(range(0, len(shot_cells), per_sheet), 1)]

    keys = []
    for at in sorted({0.0, 0.5, 1.0, 2.0, round(duration / 2, 1), max(0.0, round(duration - 0.6, 1))}):
        if (frame := grab(video, at, out / "key" / f"{at:06.1f}s.jpg")) is not None:
            keys.append(frame)

    picture = audio_picture(out / "audio.png", duration, samples, spec, momentary, timing, motion, cuts, quiet)

    # Measurements and flags.
    lengths = [b - a for a, b in shots]
    flags = []
    lufs, peak = loud["integrated_lufs"], loud["true_peak_dbtp"]
    low, high = TARGETS["integrated_lufs"]
    if lufs is not None and not low <= lufs <= high:
        flags.append(f"Integrated loudness {lufs} LUFS is outside {low}..{high} (social platforms normalise near -14)")
    if peak is not None and peak > TARGETS["true_peak_max"]:
        flags.append(f"True peak {peak} dBTP is above {TARGETS['true_peak_max']}: risk of clipping after encoding")
    long_shots = [(n, a, b) for n, (a, b) in enumerate(shots, 1) if b - a > TARGETS["longest_shot"]]
    if long_shots:
        flags.append("Long shots: " + ", ".join(f"#{n} {tc(a)} ({b - a:.1f} s)" for n, a, b in long_shots))
    if not cuts or cuts[0] > TARGETS["first_cut_by"]:
        flags.append(f"First cut at {tc(cuts[0]) if cuts else 'none'}: the opening holds one picture too long")
    if black:
        flags.append("Black frames: " + ", ".join(f"{tc(a)}-{tc(b)}" for a, b in black))
    if frozen:
        flags.append("Frozen picture: " + ", ".join(f"{tc(a)}-{tc(b)}" for a, b in frozen))
    speech_stats = {}
    if timing:
        first, last = timing[0]["start"], timing[-1]["end"]
        gaps = [(x["end"], y["start"]) for x, y in pairwise(timing)
                if y["start"] - x["end"] > TARGETS["pause_inside_speech"]]
        spoken = sum(1 for w in timing if norm(w["text"]))
        rate = spoken / max(1e-6, (last - first) / 60)
        speech_stats = {"first_word": round(first, 2), "last_word": round(last, 2), "words": spoken,
                        "words_per_minute": round(rate), "long_pauses": [[round(a, 2), round(b, 2)] for a, b in gaps],
                        "source": "speech recognition" if words else "subtitles (approximate timing)"}
        if first > TARGETS["speech_starts_by"]:
            flags.append(f"Speech starts at {tc(first)}: silent opening")
        if gaps:
            flags.append("Pauses inside narration: " + ", ".join(f"{tc(a)} ({b - a:.1f} s)" for a, b in gaps))
        lo, hi = TARGETS["words_per_minute"]
        if not lo <= rate <= hi:
            flags.append(f"Speech rate {rate:.0f} words/min is outside {lo}-{hi}")
        # Music level: loudness where no word is near, against loudness during words.
        busy = np.zeros(int(duration * 10) + 2, bool)
        for w in timing:
            busy[max(0, int((w["start"] - 0.4) * 10)): int((w["end"] + 0.1) * 10) + 1] = True
        during = [m for t, m in momentary if busy[min(int(t * 10), len(busy) - 1)] and m > -70]
        between = [m for t, m in momentary if first < t < last and not busy[min(int(t * 10), len(busy) - 1)]]
        if during:
            speech_stats["speech_lufs"] = round(float(np.median(during)), 1)
        if len(between) >= 3:
            bed = float(np.median(between))
            speech_stats["pause_lufs"] = round(bed, 1)
            margin = speech_stats.get("speech_lufs", bed) - bed
            speech_stats["voice_over_bed_db"] = round(margin, 1)
            if bed > -70 and margin < TARGETS["voice_over_music_db"]:
                flags.append(f"Music or background in pauses is only {margin:.1f} dB below speech: voice may be masked")
    unclear = [w for w in words if w["probability"] is not None and w["probability"] < 0.5]
    if len(unclear) > max(2, len(words) // 20):
        flags.append(f"{len(unclear)} words were hard to recognise: check pronunciation and mix around them")
    if wer is not None and wer > 0.15:
        flags.append(f"Recognised speech differs from the subtitles: word error rate {wer:.0%}")

    package = {}
    metadata = video.parent / "metadata.json"
    if metadata.is_file():
        data = json.loads(metadata.read_text(encoding="utf-8"))
        audit = data.get("final_audit", {})
        coverage = audit.get("media_coverage") or {}
        frames_total = sum((coverage.get("frames") or {}).values()) or None
        package = {"verdict": audit.get("verdict"), "issues": audit.get("issues", []),
                   "documentary_share": round(coverage.get("documentary_frames", 0) / frames_total, 2)
                   if frames_total else None,
                   "music_synthetic": data.get("music_synthetic"),
                   "editorial_warnings": len(data.get("editorial_warnings") or [])}

    metrics = {"video": str(video), "info": info, "every": round(every, 3),
               "shots": {"count": len(shots), "median": round(float(np.median(lengths)), 2) if lengths else None,
                         "longest": round(max(lengths), 2) if lengths else None, "cuts": cuts},
               "black": black, "frozen": frozen,
               "loudness": {k: v for k, v in loud.items() if k != "momentary"}, "silences": quiet,
               "music_tempo_bpm": bpm, "tempo_confidence": bpm_confidence,
               "speech": speech_stats, "recognition": asr_note, "reference": str(reference_path or ""),
               "word_error_rate": wer, "mismatches": mismatches[:40],
               "unclear_words": [{"at": w["start"], "word": w["text"], "p": w["probability"]} for w in unclear][:40],
               "package": package, "flags": flags}
    (out / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "transcript.json").write_text(json.dumps({"recognised": words, "reference": expected},
                                                    ensure_ascii=False, indent=1), encoding="utf-8")

    lines = [f"# Review material: {video.name}", "",
             (f"{duration:.1f} s · {info['width']}x{info['height']} · {info['fps']} fps · {info['video_codec']}"
              f" · audio: {info['audio_codec'] or 'none'} {info['channels']}ch {info['sample_rate']} Hz"), "",
             "## Look at, in this order", "",
             f"1. `{picture.name}`: the sound and rhythm of the whole video on one time axis.",
             "2. " + ", ".join(f"`{p.name}`" for p in storyboards) + ": one frame per shot with its words.",
             "3. " + ", ".join(f"`{p.name}`" for p in sheets) + f": a frame every {every:.2f} s with the words heard then.",
             "4. `key/`: full-resolution frames (opening, middle, ending) for reading on-screen text.", "",
             "## Flags (heuristic targets for news shorts)", ""]
    lines += [f"- {flag}" for flag in flags] or ["- none"]
    lines += ["", "## Measurements", "",
              f"- Shots: {len(shots)}, median {metrics['shots']['median']} s, longest {metrics['shots']['longest']} s",
              f"- Loudness: {lufs} LUFS integrated, range {loud['range_lu']} LU, true peak {peak} dBTP",
              f"- Speech: {json.dumps(speech_stats, ensure_ascii=False) if speech_stats else 'no words found'}",
              f"- Music tempo estimate: {bpm} BPM (confidence {bpm_confidence}; below 0.3 means no steady beat)",
              f"- Recognition: {asr_note}",
              f"- Reference subtitles: {reference_path.name if reference_path else 'none'}"
              + (f", word error rate {wer:.0%}" if wer is not None else "")]
    if package:
        lines += [f"- MediaGrid package: {json.dumps(package, ensure_ascii=False)}"]
    if mismatches:
        lines += ["", "## Heard vs subtitles", "", "| at | expected | heard |", "| --- | --- | --- |"]
        lines += [f"| {tc(m['at'])} | {m['expected'] or '—'} | {m['heard'] or '—'} |" for m in mismatches[:40]]
    if unclear:
        lines += ["", "## Words the recogniser was unsure of", "",
                  ", ".join(f"{tc(w['start'])} «{w['text']}» ({w['probability']})" for w in unclear[:40])]
    lines += ["", "## Timeline", "", "| time | shot | words | LUFS | motion | events |", "| --- | --- | --- | --- | --- | --- |"]
    lines += [f"| {tc(r['start'])} | {r['shot']} | {r['words'] or ''} | {'' if r['lufs'] is None else r['lufs']} | "
              f"{r['motion']} | {' '.join(r['events'])} |" for r in rows]
    lines += ["", ("Motion is the mean luma change per 0.1 s (0-255): under 0.5 reads as a still image, "
                   "1-4 as gentle camera movement, above 8 as fast action or a transition.")]
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Done: {out / 'report.md'}")
    print(f"{len(sheets)} timeline sheets, {len(storyboards)} storyboard sheets, {len(flags)} flags · {asr_note}")


if __name__ == "__main__":
    main()
