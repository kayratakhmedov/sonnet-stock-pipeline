"""Authenticated MediaGrid surface over the shared Jobs service and run store."""

import hmac
import re
import secrets
import time
from collections import deque
from pathlib import Path
from threading import Lock
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, Field, ValidationError
from starlette.staticfiles import StaticFiles

from pipeline.agency_registry import search_agencies
from pipeline.brief_loader import Brief
from pipeline.design_system import FONT_FILES, design_tokens, web_tokens
from pipeline.files import PipelineError, read_json
from pipeline.packager import package_status
from pipeline.uz_language import search_key

from .jobs import Jobs
from .progress import STAGES

COOKIE = "mediagrid_session"
LOCALES = ("uz", "ru", "en")
CLIENT = Path(__file__).with_name("mediagrid_ui")
PACKAGE_ENTRY = re.compile(r"(?:ru|uz)(?:-(?:9x16|16x9|1x1))?")
DOWNLOADS = {"video.mp4", "cover.jpg", "subtitles.srt", "metadata.json", "qc_report.json",
             "script_audit.json", "fact_check.json", "final_audit.json", "audit_frames.zip"}


class Sessions:
    """Process-local sessions have a bounded lifetime and a shared credential check."""

    def __init__(self, username: str, password: str, *, secure: bool = False) -> None:
        self.username = username
        self.password = password
        self.secure = secure
        self.tokens: dict[str, float] = {}
        self.failures: dict[str, deque] = {}
        self.lock = Lock()

    def current_user(self, request: Request) -> str | None:
        token = request.cookies.get(COOKIE, "")
        with self.lock:
            if self.tokens.get(token, 0) > time.monotonic():
                return self.username
            self.tokens.pop(token, None)
        return None

    def login(self, request: Request, username: str, password: str) -> JSONResponse:
        assert_origin(request)
        address = request.client.host if request.client else "unknown"
        now = time.monotonic()
        with self.lock:
            self.failures = {key: hits for key, hits in self.failures.items() if hits and hits[-1] > now-300}
            recent = self.failures.setdefault(address, deque())
            while recent and recent[0] <= now - 300:
                recent.popleft()
            if len(recent) >= 8:
                raise HTTPException(429, "login_limited")
            matches = hmac.compare_digest(username.encode(), self.username.encode())
            matches &= hmac.compare_digest(password.encode(), self.password.encode())
            if not matches:
                recent.append(now)
                raise HTTPException(401, "login_invalid")
            self.failures.pop(address, None)
            self.tokens = {key: expires for key, expires in self.tokens.items() if expires > now}
            self.tokens.pop(request.cookies.get(COOKIE, ""), None)
            token = secrets.token_urlsafe(32)
            self.tokens[token] = now + 28800
        result = JSONResponse({"success": True}, headers={"Cache-Control": "no-store"})
        result.set_cookie(COOKIE, token, max_age=28800, httponly=True, samesite="lax",
                          secure=self.secure or request.url.scheme == "https", path="/")
        return result

    def logout(self, request: Request) -> JSONResponse:
        assert_origin(request)
        with self.lock:
            self.tokens.pop(request.cookies.get(COOKIE, ""), None)
        result = JSONResponse({"success": True}, headers={"Cache-Control": "no-store"})
        result.delete_cookie(COOKIE, path="/", httponly=True, samesite="lax",
                             secure=self.secure or request.url.scheme == "https")
        return result


def assert_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if request.headers.get("sec-fetch-site") == "cross-site" or (
        origin and urlsplit(origin).netloc != request.headers.get("host")
    ):
        raise HTTPException(403, "origin")


class ProtectedStatic(StaticFiles):
    def __init__(self, sessions: Sessions, **kwargs) -> None:
        super().__init__(**kwargs)
        self.sessions = sessions

    async def __call__(self, scope, receive, send) -> None:
        if not self.sessions.current_user(Request(scope)):
            await Response("Unauthorized", status_code=401)(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


class CreateMaterial(BaseModel):
    task: str = Field(min_length=1, max_length=8000)
    facts: str = Field(default="", max_length=100000)
    source_url: str = Field(default="", max_length=2048)
    # Links to real coverage of the story: the strongest guard against generic stock pictures.
    footage_urls: list[str] = Field(default_factory=list, max_length=8)
    agency_id: str | None = None
    languages: list[Literal["uz", "ru"]] = Field(min_length=1, max_length=2)
    voice: Literal["male", "female"] = "female"
    duration: int | None = Field(default=None, ge=30, le=120)
    category: Literal["social", "policy"] | None = None
    review: bool = False
    mock: bool = False


class MaterialAction(BaseModel):
    action: Literal["render", "retry", "approve", "revise", "remake", "edit", "rewrite"]
    scene: int = Field(default=1, ge=1, le=16)
    note: str = Field(default="", max_length=3000)
    label: str = Field(default="", max_length=85)
    label_uz: str = Field(default="", max_length=85)
    rows: list[list[str | int]] = Field(default_factory=list, max_length=16)
    version: int | None = Field(default=None, ge=1)


def _locale(value: str) -> str:
    return value if value in LOCALES else "uz"


def _package(jobs: Jobs, run_id: str, version: int | None = None) -> dict | None:
    base = jobs.store.home / "output" / run_id
    run = jobs.store.directory(run_id)
    if not (run / "run.json").is_file():
        raise PipelineError("Запуск не найден")
    if version is None:
        return jobs.manifest(run_id)
    path = base / f"v{version}" / "manifest.json"
    return read_json(path) if path.is_file() else None


def _metadata(jobs: Jobs, run_id: str, manifest: dict, key: str) -> Path:
    base = (jobs.store.home / "output" / run_id).resolve()
    path = (base / f"v{manifest['version']}" / key).resolve()
    if not PACKAGE_ENTRY.fullmatch(key) or not path.is_relative_to(base):
        raise HTTPException(404, "missing")
    return path


def _state(jobs: Jobs, run_id: str, manifest: dict | None) -> dict:
    info = jobs.state(run_id)
    if error := info.pop("error", None):
        info["error_key"] = _pipeline_error(PipelineError(error))
    if not manifest:
        return info
    if info["status"] in {"running", "queued", "blocked", "review", "error"}:
        return info
    approval = jobs.store.directory(run_id) / "approval.json"
    decision = read_json(approval) if approval.is_file() else {}
    if package_status(manifest) == "draft":
        return {**info, "status": "draft"}
    approved = decision.get("status") == "approved" and decision.get("version") == manifest["version"]
    return {**info, "status": "approved" if approved else "awaiting"}


def _pipeline_error(exc: PipelineError) -> str:
    value = str(exc).casefold()
    if "api_key" in value or "недоступен" in value and "источник" not in value:
        return "provider"
    if "источник" in value or "http" in value or "url" in value:
        return "source_error"
    if "ожида" in value or "выполняется" in value:
        return "busy"
    if "не найден" in value or "идентификатор" in value:
        return "missing"
    if "демо" in value:
        return "demo_unavailable"
    return "action_failed"


def mount_surface(api, jobs: Jobs, root: Path, prefix: str, sessions: Sessions) -> None:
    """Register product routes first. Legacy Gradio endpoints remain at their original prefix."""
    prefix = prefix.rstrip("/")
    if prefix and not re.fullmatch(r"(?:/[\w-]+)+", prefix, flags=re.ASCII):
        raise RuntimeError("Invalid PIPELINE_WEB_MOUNT")
    router = APIRouter(prefix=prefix)
    tokens = design_tokens(root)
    localized = read_json(CLIENT / "locale.json")

    def signed_in(request: Request) -> str:
        actor = sessions.current_user(request)
        if actor is None:
            raise HTTPException(401, "unauthenticated")
        return actor

    @router.get("/", response_class=HTMLResponse)
    def frontend(lang: str = "uz"):
        title = tokens["identity"]["official_name"][_locale(lang)]
        html = (CLIENT / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(html.replace("__BASE__", prefix + "/").replace("__TITLE__", title),
                            headers={"Cache-Control": "no-store",
                                     "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; "
                                     "base-uri 'self'; style-src 'self'; img-src 'self' data:",
                                     "X-Content-Type-Options": "nosniff"})

    @router.get("/mg/assets/{name}")
    def asset(name: str):
        if name in {"ui.css", "ui.js"}:
            return FileResponse(CLIENT / name)
        if name in {"parvoz.svg", "parvoz-inverse.svg"}:
            return FileResponse(root / "design/assets" / name, media_type="image/svg+xml")
        if name in FONT_FILES.values():
            return FileResponse(root / "design/assets/fonts" / name, media_type="font/ttf")
        if name == "tokens.css":
            return Response(web_tokens(root), media_type="text/css")
        raise HTTPException(404, "missing")

    @router.post("/login")
    def login(request: Request, username: str = Form(...), password: str = Form(...)):
        return sessions.login(request, username, password)

    @router.post("/mg/logout")
    def logout(request: Request):
        return sessions.logout(request)

    @router.get("/mg/bootstrap")
    def bootstrap(request: Request):
        signed = sessions.current_user(request) is not None
        return {"signed": signed, "mock": signed and jobs.mock_offered,
                "locales": localized, "identity": tokens["identity"]["official_name"],
                "navigation": tokens["web"]["navigation"]}

    private = APIRouter(prefix="/mg", dependencies=[Depends(signed_in)])

    @private.get("/agencies")
    def agencies(q: str = "", lang: str = "uz", demo: bool = False):
        return search_agencies(root, q[:250], _locale(lang), demo=jobs.mock_offered and demo)

    @private.get("/materials")
    def materials(q: str = ""):
        query = search_key(q[:250])
        runs = jobs.store.home / "runs"
        snapshots = []
        for path in runs.glob("*/run.json"):
            data = read_json(path)
            snapshots.append(data)
        recent = sorted(snapshots, key=lambda data: data["created_at"], reverse=True)
        output = []
        for item in recent:
            run_id = item["run_id"]
            brief = item["brief"]
            title = brief.get("task") or brief.get("source_url") or run_id
            searchable = search_key(title)
            if query and query not in searchable:
                continue
            manifest = _package(jobs, run_id)
            output.append({"id": run_id, "title": title, "date": item["created_at"],
                           "search": searchable,
                           "status": _state(jobs, run_id, manifest)["status"]})
            if len(output) == 100:
                break
        return output

    @private.post("/materials")
    def create(data: CreateMaterial, request: Request):
        assert_origin(request)
        if not data.task.strip():
            raise HTTPException(422, "invalid")
        draft = data.model_dump(exclude={"mock", "review", "duration", "category"})
        draft.update(target_duration_sec=data.duration or "auto", content_category=data.category)
        try:
            Brief.model_validate(draft)
            return {"id": jobs.start(draft, review=data.review, mock=data.mock)}
        except ValidationError as exc:
            raise HTTPException(422, "invalid") from exc
        except PipelineError as exc:
            raise HTTPException(400, _pipeline_error(exc)) from exc

    @private.get("/materials/{run_id}")
    def material(run_id: str, version: int | None = None):
        try:
            manifest = _package(jobs, run_id, version)
            run = jobs.store.directory(run_id)
            snapshot = jobs.store.load(run_id)
        except PipelineError as exc:
            raise HTTPException(404, "missing") from exc
        status = _state(jobs, run_id, manifest)
        last = read_json(run / "progress.json") if (run / "progress.json").is_file() else {}
        stage = next((i for i, group in enumerate(STAGES) if last.get("stage") in group[0]), 0)
        report = read_json(run / "script_audit/result.json") if (run / "script_audit/result.json").is_file() else {}
        artifacts = []
        for entry in manifest["versions"] if manifest else []:
            doc = _metadata(jobs, run_id, manifest, entry["path"])
            metadata = read_json(doc / "metadata.json")
            links = {name: f"materials/{run_id}/files/{manifest['version']}/{entry['path']}/{name}"
                     for name in DOWNLOADS if (doc / name).is_file()}
            artifacts.append({"language": entry["language"], "format": entry["format"],
                              "files": links, "title": metadata.get("title"),
                              "duration": entry["duration"], "verdict": entry["verdict"],
                              "issues": metadata["final_audit"].get("issues", []),
                              "voice": metadata.get("voice"), "voice_id": metadata.get("voice_id"),
                              "voice_delivery": metadata.get("voice_delivery", []),
                              "credits": metadata.get("credits", []),
                              "organization": metadata.get("organization"),
                              "coverage": metadata.get("qc", {}).get("media_coverage"),
                              "media_hold": bool(metadata.get("qc", {}).get("media_issues")),
                              "publication": metadata["platforms"] if status["status"] in {"approved", "awaiting"} else {}})
        versions = sorted(int(path.parent.name[1:]) for path in
                          (jobs.store.home / "output" / run_id).glob("v*/manifest.json")
                          if path.parent.name[1:].isdigit())
        approved_version = bool(manifest and versions and manifest["version"] == versions[-1]
                                and status["status"] == "awaiting")
        return {"id": run_id, "title": snapshot.brief.task or snapshot.brief.source_url or run_id,
                "date": snapshot.created_at, "state": status, "stage": stage,
                "progress": last.get("overall_percent"), "progress_state": last.get("status"),
                "report": report.get("audit"), "script": report.get("script"),
                "artifacts": artifacts, "versions": versions, "can_approve": approved_version,
                "version": manifest["version"] if manifest else None}

    @private.get("/materials/{run_id}/files/{version}/{key}/{filename}")
    def download(run_id: str, version: int, key: str, filename: str, download: bool = False):
        if filename not in DOWNLOADS:
            raise HTTPException(404, "missing")
        try:
            manifest = _package(jobs, run_id, version)
        except PipelineError as exc:
            raise HTTPException(404, "missing") from exc
        if not manifest or not any(entry["path"] == key for entry in manifest["versions"]):
            raise HTTPException(404, "missing")
        directory = _metadata(jobs, run_id, manifest, key)
        path = (directory / filename).resolve()
        if path.parent != directory or not path.is_file():
            raise HTTPException(404, "missing")
        return FileResponse(path, filename=filename if download else None, headers={"Cache-Control": "private, no-store"})

    @private.post("/materials/{run_id}/actions")
    def action(run_id: str, data: MaterialAction, request: Request):
        assert_origin(request)
        try:
            jobs.store.load(run_id)
            if data.action == "revise":
                return {"id": jobs.revision(run_id, data.scene, data.note, data.label, data.label_uz)}
            if data.action in {"edit", "rewrite"}:
                return {"id": jobs.edit_script(run_id, data.rows, data.note, rewrite=data.action == "rewrite")}
            if data.action == "approve":
                return {"id": jobs.approve(run_id, data.version)}
            operations = {"render": jobs.render, "retry": jobs.retry, "remake": jobs.remake}
            return {"id": operations[data.action](run_id)}
        except (PipelineError, ValidationError, OSError) as exc:
            if data.action == "approve":
                raise HTTPException(409, "not_approved") from exc
            raise HTTPException(400, _pipeline_error(exc) if isinstance(exc, PipelineError) else "invalid") from exc

    router.include_router(private)
    api.include_router(router)
    if prefix:
        api.add_api_route(prefix, lambda: RedirectResponse(prefix + "/", status_code=307), methods=["GET"],
                          include_in_schema=False)
