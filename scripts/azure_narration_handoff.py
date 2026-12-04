"""Synthesize a bilingual editorial draft with the existing Azure Speech connection."""

import json
import os
import re
import subprocess
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from pipeline.files import PipelineError, read_yaml
from pipeline.tts import azure

VOICES = {"ru": "ru-RU-Masha:MAI-Voice-2-Flash", "uz": "uz-UZ-MadinaNeural"}


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def check_azure_authorization() -> None:
    key = os.environ.get("AZURE_SPEECH_KEY", "").strip()
    region = os.environ.get("AZURE_SPEECH_REGION", "").strip().lower()
    if not key or not re.fullmatch(r"[a-z][a-z0-9]+", region):
        raise SystemExit("Azure Speech settings are missing or malformed.")
    url = f"https://{region}.api.cognitive.microsoft.com/sts/v1.0/issueToken"
    request = Request(url, data=b"", headers={"Ocp-Apim-Subscription-Key": key})
    try:
        with build_opener(RejectRedirects()).open(request, timeout=20) as response:
            print(f"Microsoft Speech token endpoint returned HTTP {response.status}.")
    except HTTPError as error:
        raise SystemExit(f"Microsoft Speech token endpoint returned HTTP {error.code}.") from None
    os.environ["AZURE_SPEECH_KEY"] = key
    os.environ["AZURE_SPEECH_REGION"] = region

    voices_url = f"https://{region}.tts.speech.microsoft.com/cognitiveservices/voices/list"
    request = Request(voices_url, headers={"Ocp-Apim-Subscription-Key": key})
    with build_opener(RejectRedirects()).open(request, timeout=20) as response:
        names = {voice["ShortName"] for voice in json.load(response)}
    for voice in VOICES.values():
        listed = "listed in regional catalog" if voice in names else "not listed in regional catalog"
        print(f"{voice}: {listed}", flush=True)


def main() -> None:
    inputs = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())["inputs"]
    scenes = json.loads(inputs["narration"])
    if set(scenes) != set(VOICES) or any(
        not isinstance(lines, list) or not 1 <= len(lines) <= 6 or any(
            not isinstance(line, str) or not 1 <= len(line) <= 600 for line in lines
        ) for lines in scenes.values()
    ):
        raise SystemExit("Invalid narration request")
    check_azure_authorization()
    tts = read_yaml(Path("config/pipeline.yaml"))["tts"]
    with TemporaryDirectory() as scratch:
        directory = Path(scratch)
        certificate = directory / "recipient.pem"
        certificate.write_text(inputs["recipient"], encoding="ascii")
        subprocess.run(["openssl", "x509", "-in", str(certificate), "-noout"], check=True)
        archive = directory / "narration.tar.gz"
        with tarfile.open(archive, "w:gz") as bundle:
            for language, voice in VOICES.items():
                tone = tts["azure"]["prosody"][voice]
                options = {key: value for key, value in tone.items() if key != "rate"}
                for index, line in enumerate(scenes[language], 1):
                    wav = directory / f"{language}-{index}.wav"
                    marks = azure.synthesize(line, voice, tone["rate"], wav, **options)
                    metadata = wav.with_suffix(".json")
                    metadata.write_text(json.dumps({"provider": "azure", "voice": voice,
                                                    "text": line, "words": marks, "prosody": tone}),
                                        encoding="utf-8")
                    for asset in (wav, metadata):
                        bundle.add(asset, arcname=asset.name)
                    print(f"{language} scene {index}: {voice} {tone!r}, {len(marks)} word boundaries",
                          flush=True)
        subprocess.run(["openssl", "cms", "-encrypt", "-aes-256-gcm", "-binary", "-outform", "DER",
                        "-in", str(archive), "-out", "azure-narration.cms", str(certificate)], check=True)


if __name__ == "__main__":
    try:
        main()
    except PipelineError as error:
        raise SystemExit(str(error)) from None
