"""Synthesize a bilingual editorial draft with the existing Azure Speech connection."""

import json
import os
import subprocess
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory

from pipeline.files import PipelineError
from pipeline.tts import azure

VOICES = {"ru": "ru-RU-DmitryNeural", "uz": "uz-UZ-SardorNeural"}


def main() -> None:
    inputs = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())["inputs"]
    scenes = json.loads(inputs["narration"])
    if set(scenes) != set(VOICES) or any(
        not isinstance(lines, list) or not 1 <= len(lines) <= 6 or any(
            not isinstance(line, str) or not 1 <= len(line) <= 600 for line in lines
        ) for lines in scenes.values()
    ):
        raise SystemExit("Invalid narration request")
    with TemporaryDirectory() as scratch:
        directory = Path(scratch)
        certificate = directory / "recipient.pem"
        certificate.write_text(inputs["recipient"], encoding="ascii")
        subprocess.run(["openssl", "x509", "-in", str(certificate), "-noout"], check=True)
        archive = directory / "narration.tar.gz"
        with tarfile.open(archive, "w:gz") as bundle:
            for language, voice in VOICES.items():
                for index, line in enumerate(scenes[language], 1):
                    wav = directory / f"{language}-{index}.wav"
                    marks = azure.synthesize(line, voice, "+0%", wav)
                    metadata = wav.with_suffix(".json")
                    metadata.write_text(json.dumps({"provider": "azure", "voice": voice,
                                                    "text": line, "words": marks}), encoding="utf-8")
                    for asset in (wav, metadata):
                        bundle.add(asset, arcname=asset.name)
                    print(f"{language} scene {index}: {voice}, {len(marks)} word boundaries", flush=True)
        subprocess.run(["openssl", "cms", "-encrypt", "-aes-256-gcm", "-binary", "-outform", "DER",
                        "-in", str(archive), "-out", "azure-narration.cms", str(certificate)], check=True)


if __name__ == "__main__":
    try:
        main()
    except PipelineError as error:
        raise SystemExit(str(error)) from None
