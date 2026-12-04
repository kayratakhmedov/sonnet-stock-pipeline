"""Choose a steady sharp clip segment and estimate the subject's horizontal position."""

from pathlib import Path


def best_segment(path: Path, length: float, seconds: float, fallback_focus: float) -> tuple[float, float]:
    try:
        import cv2
        import numpy as np
    except ImportError:
        return min(.5, max(0., length - seconds)), fallback_focus
    capture = cv2.VideoCapture(str(path))
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    starts = [.5, max(.5, (length - seconds) / 2), max(.5, length - seconds - .5)]
    ranked = []
    try:
        for start in dict.fromkeys(starts):
            sharpness, changes, faces = [], [], []
            previous = None
            for position in (start, start + seconds * .4, start + seconds * .8):
                capture.set(cv2.CAP_PROP_POS_MSEC, position * 1000)
                ok, frame = capture.read()
                if not ok:
                    continue
                frame = cv2.resize(frame, (320, 180))
                grey = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                sharpness.append(cv2.Laplacian(grey, cv2.CV_64F).var())
                if previous is not None:
                    changes.append(float(cv2.absdiff(grey, previous).mean()))
                previous = grey
                for x, _, width, _ in cascade.detectMultiScale(grey, 1.12, 5):
                    faces.append((x + width / 2) / 320)
            if sharpness:
                score = float(np.median(sharpness)) / (1 + sum(changes) / max(1, len(changes)))
                ranked.append((score, start, float(np.median(faces)) if faces else fallback_focus))
    finally:
        capture.release()
    if not ranked:
        return min(.5, max(0., length - seconds)), fallback_focus
    _, start, focus = max(ranked)
    return start, focus
