"""Deploy the committed Docker application to a private Hugging Face Space."""

import argparse
import io
import os
import subprocess
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import load_dotenv
from huggingface_hub import HfApi

ROOT = Path(__file__).resolve().parents[1]
SECRET_NAMES = (
    "WEB_USERNAME", "WEB_PASSWORD", "ANTHROPIC_API_KEY", "PEXELS_API_KEY", "PIXABAY_API_KEY",
    "GEMINI_API_KEY", "COVERR_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID",
    "AZURE_SPEECH_KEY", "AZURE_SPEECH_REGION",
)
FRONT_MATTER = """---
title: Sonnet Stock Pipeline
sdk: docker
app_port: 3000
---
"""


def deploy(space: str) -> None:
    load_dotenv(ROOT / ".env")
    for name in ("HF_TOKEN", "WEB_USERNAME", "WEB_PASSWORD"):
        if not os.getenv(name):
            raise SystemExit(f"Отсутствует переменная {name}")
    api = HfApi(token=os.environ["HF_TOKEN"])
    api.create_repo(space, repo_type="space", space_sdk="docker", private=True, exist_ok=True)
    if not api.repo_info(space, repo_type="space").private:
        raise SystemExit("Для развёртывания нужен приватный Space")
    for secret in SECRET_NAMES:
        if value := os.getenv(secret):
            api.add_space_secret(space, secret, value)
    source = subprocess.check_output(["git", "archive", "HEAD"], cwd=ROOT)
    with TemporaryDirectory() as directory:
        destination = Path(directory)
        with tarfile.open(fileobj=io.BytesIO(source)) as archive:
            archive.extractall(destination, filter="data")
        readme = destination / "README.md"
        readme.write_text(FRONT_MATTER + readme.read_text(encoding="utf-8"), encoding="utf-8")
        api.upload_folder(
            repo_id=space, repo_type="space", folder_path=destination,
            ignore_patterns=[".github/**", ".agents/**", ".claude/**", "vendor_reference/**"],
            commit_message="Deploy Sonnet Stock Pipeline",
        )
    print(f"https://huggingface.co/spaces/{space}")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("space", metavar="OWNER/SPACE")
    deploy(cli.parse_args().space)
