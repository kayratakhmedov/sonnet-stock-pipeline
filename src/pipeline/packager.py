"""Package each rendered language and aspect with captions, credits and reports."""

import shutil
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from .captions import caption_pages
from .files import PipelineError, file_sha256, read_json, write_json
from .footage_stage import audited_script
from .media import ffmpeg
from .runner import Stage, StageContext, editorial_warnings


def _timestamp(seconds: float) -> str:
    total = max(0, round(seconds * 1000))
    minutes, remainder = divmod(total, 60_000)
    hours, minutes = divmod(minutes, 60)
    whole, milli = divmod(remainder, 1000)
    return f"{hours:02}:{minutes:02}:{whole:02},{milli:03}"


def srt(words: list[dict], pages: list[dict] | None = None) -> str:
    cues = []
    for page in caption_pages(words) if pages is None else pages:
        text = " ".join(word["text"] for word in page["words"])
        start, end = page["start"], page["end"]
        cues.append(f"{len(cues) + 1}\n{_timestamp(start)} --> {_timestamp(end)}\n{text}\n")
    return "\n".join(cues)


def package_entry(
    output: Path, file: Path, timeline: dict, metadata: dict, checks: dict | None = None,
) -> None:
    output.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(file, output / "video.mp4")
    (output / "subtitles.srt").write_text(
        srt(timeline["words"], timeline.get("captionPages")), encoding="utf-8",
    )
    ffmpeg("-loglevel", "error", "-ss", "1.35", "-i", str(file), "-frames:v", "1",
           "-q:v", "2", str(output / "cover.jpg"))
    write_json(output / "metadata.json", metadata)
    if checks is not None:
        write_json(output / "qc_report.json", checks)


def media_credits(timeline: dict, music: dict) -> list[dict]:
    used = {(shot["credit"]["provider"], shot["credit"]["id"]): shot["credit"]
            for scene in timeline["scenes"] for shot in scene["shots"]
            if shot.get("asset") and shot.get("credit")}
    return [*used.values(), music]


def description_with_credits(body: str, badge: str, credits: list[dict]) -> str:
    reference = "\n".join(
        " · ".join(dict.fromkeys(value for value in (
            credit.get("author") or credit.get("provider"), credit.get("page"),
            credit.get("license_url"), credit.get("changes"),
        ) if value))
        for credit in credits
    )
    return f"{body}\n\n{badge}\n{reference}"


def package_status(manifest: dict) -> str:
    versions = manifest["versions"]
    return "done" if versions and all(entry["verdict"] in {"good", "excellent"} for entry in versions) else "draft"


def latest_manifest(output: Path) -> dict | None:
    manifests = [path for path in output.glob("v*/manifest.json") if path.parent.name[1:].isdigit()]
    return read_json(max(manifests, key=lambda path: int(path.parent.name[1:]))) if manifests else None


def packaged_version(root: Path, videos: dict[str, str | None]) -> tuple[dict | None, int]:
    """Return the manifest that already holds these audited files, or the next version number.

    A run resumed with --redo audits new files: they become the next version beside the earlier
    ones instead of being hidden behind a manifest of the old files.
    """
    latest = latest_manifest(root)
    if latest and latest.get("videos") == videos:
        return latest, latest["version"]
    return None, latest["version"] + 1 if latest else 1


def package(context: StageContext, _directory: Path) -> dict:
    stage = context.run_dir / "final_audit"
    root = context.run_dir.parent.parent / "output" / context.snapshot.run_id
    root.mkdir(parents=True, exist_ok=True)
    videos = {f"{entry['language']}-{entry['format']}": entry.get("video_sha256")
              for entry in context.results["final_audit"]["versions"]}
    existing, number = packaged_version(root, videos)
    if existing:
        return existing
    target = root / f"v{number}"
    script = audited_script(context)
    voices = {voice["language"]: voice for voice in context.results["music"]["versions"]}
    media_cost = context.cost.report().model_dump(mode="json")
    entries = []
    with TemporaryDirectory(dir=root, prefix=".package-") as temporary:
        draft = Path(temporary)
        for entry in context.results["final_audit"]["versions"]:
            if entry["metrics"]["status"] == "fail":
                raise PipelineError(f"QC не пройден для {entry['language']}")
            lang = entry["language"]
            video = context.run_dir / entry["path"]
            if entry.get("video_sha256") and file_sha256(video) != entry["video_sha256"]:
                raise PipelineError(f"Файл {lang} изменился после итогового аудита")
            aspect = entry["format"]
            key = lang if aspect == "9x16" else f"{lang}-{aspect}"
            version = next(version for version in script.versions if version.language == lang)
            timeline = read_json(stage / entry["timeline"])
            credits = media_credits(timeline, context.results["music"]["credit"])
            source = context.results["script"].get("brief", context.results["brief"]).get("source_url")
            body = f"{version.description}\n{source}" if source else version.description
            description = description_with_credits(body, timeline["badge"], credits)
            metadata = {
                "id": context.snapshot.run_id, "language": lang, "format": aspect,
                "layout": timeline.get("layout", "classic"),
                "layout_version": timeline.get("layoutVersion"),
                "organization": timeline.get("organization"),
                "ai_disclosure": timeline["badge"],
                "title": version.title, "description": description, "hashtags": version.hashtags,
                "platforms": {
                    "youtube": {"title": version.title, "description": description,
                                "hashtags": [*version.hashtags, "#Shorts"]},
                    "instagram": {"title": version.title, "description": description,
                                  "hashtags": version.hashtags},
                    "telegram": {"title": version.title, "description": description,
                                 "hashtags": version.hashtags},
                },
                "credits": credits, "voice": voices[lang]["provider"],
                "voice_id": voices[lang].get("voice_id"), "voice_delivery": voices[lang].get("delivery", []),
                "footage_search": [{"scene": row["scene"], "attempts": row["search"]}
                                    for row in context.results["footage"]["scenes"] if row.get("search")],
                "alignment": voices[lang]["alignment"], "api_cost": media_cost,
                "cost_scope": "whole_run", "qc": entry["metrics"],
                "editorial_warnings": editorial_warnings(context.run_dir),
                "music_synthetic": context.results["music"].get("music_synthetic", False),
                "final_audit": {key: entry[key] for key in (
                    "mode", "verdict", "history", "changes", "issues", "media_coverage", "media_source", "model",
                    "video_sha256", "review_evidence",
                ) if key in entry},
                "created_at": datetime.now(UTC).isoformat(),
                "time": {"render_seconds_all_versions": context.results["render"]["seconds"]},
            }
            package_entry(draft / key, video, timeline, metadata, entry["metrics"])
            if frames := entry.get("review_evidence"):
                with ZipFile(draft / key / "audit_frames.zip", "w") as archive:
                    for name in frames[-1]["contact_sheets"]:
                        path = context.run_dir / name
                        archive.write(path, path.name)
            shutil.copyfile(context.run_dir / "script_audit/script_audit.json", draft / key / "script_audit.json")
            shutil.copyfile(context.run_dir / "script_audit/fact_check.json", draft / key / "fact_check.json")
            write_json(draft / key / "final_audit.json", metadata["final_audit"])
            entries.append({"language": lang, "format": aspect, "path": key,
                            "duration": entry["metrics"]["duration"], "verdict": entry["verdict"]})
        manifest = {"run_id": context.snapshot.run_id, "version": number, "directory": str(target),
                    "versions": entries, "videos": videos, "api_cost_usd": media_cost["total_usd"]}
        manifest["status"] = package_status(manifest)
        write_json(draft / "manifest.json", manifest)
        draft.rename(target)
    return manifest


PACKAGE_STAGE = Stage("package", "Упаковка и результаты", "Fayllarni tayyorlash", package)
