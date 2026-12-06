---
name: video-review
description: Watch and listen to a whole video, picture and sound, and review it like a picture editor and sound mixer. Lays the video out as captioned frames for every second and every shot, a full timed transcript (Whisper), and an audio picture with loudness, pauses, speech rate, music level under the voice and cuts, then guides a second-by-second critique. Use it whenever someone asks to watch, check, review, critique or compare a video or its audio (an .mp4, .mov or .webm, a rendered MediaGrid short, "посмотри ролик", "проверь видео и звук", "оцени монтаж/озвучку/музыку", "почему ролик скучный"), and before calling any rendered video good, even when the request only mentions the voice, music, subtitles or pacing.
---

# Video review

You cannot take in a video or an audio stream directly: you read text and images. This skill turns the whole video into those two forms so nothing is skipped: every second as a frame captioned with the words heard in it, one frame per shot, full-resolution key frames, the timed transcript, and one image of the sound over time. Measurements stand in for the ear: loudness, peaks, pauses, speech rate, how far the voice sits above the music, words the recogniser could not make out, and where the speech differs from the subtitles.

Tone of voice, timbre and musical taste are still not directly perceivable. Judge them through the measurements and say plainly when a point needs a human listener.

## 1. Run the script

```bash
python3 .claude/skills/video-review/scripts/watch_video.py VIDEO --out <scratch dir>/review-<name> \
  [--language auto|ru|uz|en] [--reference subtitles.srt] [--model small] [--every 1.0]
```

- In this repository use `.venv/bin/python` (it has numpy, Pillow and faster-whisper). Elsewhere: `pip install numpy pillow faster-whisper` and ffmpeg on PATH.
- The speech model (about 460 MB for `small`) downloads from huggingface.co on first use. If that host is blocked, the report says why and everything else still works. Subtitles found next to the video then give approximate word timing.
- Uzbek: pass `--language uz --model medium`, because `small` is weak on Uzbek. When Uzbek recognition disagrees with the subtitles, suspect the recogniser before the voice and check the audio picture at that moment.
- MediaGrid package: point at `output/<run>/v<N>/<lang>/video.mp4`. `subtitles.srt` and `metadata.json` beside it are read automatically (reference text, verdict, documentary share, synthetic music).
- A one-minute short takes about 15-60 s on CPU. The timeline is capped at 150 frames, so long videos get a wider interval.
- Put `--out` in a scratch directory, not in the repository.

## 2. Watch all of it, in this order

Open images with the Read tool. Look at every sheet: a skipped sheet is a part of the video you did not watch.

1. **`report.md`**, all of it: flags, measurements, heard-vs-subtitles table and the second-by-second timeline.
2. **`audio.png`**: the rhythm of the whole piece on one axis (lanes: waveform, spectrogram, loudness, speech, motion; red lines are cuts).
   - Do cuts land between words or mid-word?
   - Where is dead air, and does loudness jump?
   - Is there music in the pauses? Steady horizontal lines or regular vertical ticks in the spectrogram mean music. A dark spectrogram between words means a dry voice with no bed.
3. **`shots-*.jpg`**, one frame per shot with its words: does the picture alone tell the story? Look for variety of framing, stock-looking or repeated shots, and real footage versus cards.
4. **`timeline-*.jpg`**, every cell in order: read the words under each frame and check that the picture at that second shows what is being said. Note each second where they diverge. Red tags mark CUT, FROZEN and BLACK.
5. **`key/`**, full-resolution frames of the opening, middle and end: legibility of on-screen text, typos, safe zones, and overlap between captions and titles.

## 3. Read the measurements

The targets are for vertical news shorts. They point at what to look at and are not verdicts on their own.

| Measurement | Healthy | What it tells you |
| --- | --- | --- |
| Integrated loudness | -14 ± 2 LUFS, true peak ≤ -1 dBTP | Platforms normalise to about -14: quieter sounds weak, peaks above -1 distort after encoding |
| `voice_over_bed_db` | 10-20 dB | Under 8: music masks the voice. Over 25 with `pause_lufs` under -45: no music bed, the piece feels empty |
| `words_per_minute` | 150-185 (RU); a little lower for UZ, whose words are longer | Under 130 sounds sluggish, over 200 rushed |
| Long pauses | none over 0.8 s inside narration | Dead air, unless a deliberate beat after a key fact |
| Shot length | median 2-3 s; first cut by 3 s; none over 4.5 s | Long holds lose a scrolling viewer; check whether the shot moves |
| Motion | gentle camera move 1-4 | Under 0.5 for a whole shot is a still image or static card, which reads as cheap unless it is designed motion graphics |
| FROZEN / BLACK | none (FROZEN is fine on a short title card) | Stalled or missing picture |
| Unclear words (p < 0.5) | a few at most | Mispronunciation, music masking (check the loudness at that time) or recogniser weakness |
| Word error rate vs subtitles | under 15% | Voice and subtitles disagree: TTS misreads a word, or the subtitles are wrong |
| Tempo confidence | above 0.3 means a steady beat | Pace of the music; compare with the cutting rhythm |

Whisper's word end times can swallow short pauses: for gaps, trust the waveform and loudness lanes.

## 4. Write the review

Separate what was measured, what you saw in the frames, and what needs a human ear. Use this structure:

1. **Verdict** in one line (publish, fix, or redo) and the single biggest problem.
2. **First 3 seconds**: what is seen, what is heard, and whether a scrolling viewer would stop.
3. **Moments**, only where something is wrong or notably good, as `0:07-0:09 — the words say X, the picture shows Y`.
4. **Sound**:
   - voice: rate, clarity, pauses, mispronounced words;
   - music: present or not, level under the voice, tempo against the cutting;
   - mix: loudness and peaks.
5. **Editing**: rhythm, shot lengths, cuts against words, frozen or black frames, repeated shots, stock look.
6. **On-screen text**: legibility, typos, collisions.
7. **MediaGrid only**: the acceptance criteria in `docs/launch-checklist.md`, using the package data in the report (documentary share, `music_synthetic`, final-audit verdict and issues).
8. **Fixes**, ranked, each concrete: which scene or second, and what to change.

To compare two versions, run the script on each with its own `--out` and compare `metrics.json` and the sheets side by side.
