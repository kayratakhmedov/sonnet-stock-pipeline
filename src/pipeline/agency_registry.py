"""Offline agency directory. Verification of a name is distinct from permission to use a mark."""

import os
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator

from .files import PipelineError, read_json
from .uz_language import search_key


@lru_cache
def registry(root: Path) -> dict[str, dict]:
    base = root / "design/agencies"
    data = read_json(base / "registry.json")
    schema = read_json(base / "registry.schema.json")
    validator = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)
    if not validator.is_valid(data):
        raise PipelineError("Некорректная запись справочника организаций")
    entries = {}
    for entry in data["organizations"]:
        key, symbol = entry["id"], entry["symbol"]
        if key in entries:
            raise PipelineError("Повторяется идентификатор организации")
        if symbol["asset"]:
            _asset(base, symbol["asset"])
        if symbol["permission_status"] == "authorized" and (
            not symbol["asset"] or not symbol["source_url"] or entry["status"] != "verified"
        ):
            raise PipelineError("Для ведомственного знака требуется файл, источник и проверенная запись")
        entries[key] = entry
    return entries


def _asset(base: Path, relative: str) -> Path:
    path = (base / relative).resolve()
    if not path.is_relative_to(base.resolve()) or not path.is_file() or path.suffix not in {".png", ".svg"}:
        raise PipelineError("Неверный путь к разрешённому ведомственному знаку")
    return path


def lookup(root: Path, agency_id: str) -> dict:
    entry = registry(root).get(agency_id)
    if entry is None or entry["status"] not in {"verified", "demo"}:
        raise PipelineError("Организация недоступна в справочнике")
    return entry


def search_agencies(root: Path, term: str, locale: str, *, demo: bool = False) -> list[dict]:
    query = search_key(term)
    rows = []
    for entry in registry(root).values():
        if entry["status"] != "verified" and not (demo and entry["status"] == "demo"):
            continue
        names = entry["names"]
        variants = [*names.values(), *entry.get("short_names", {}).values(),
                    *entry.get("original_names", {}).values()]
        if not query or any(query in search_key(name) for name in variants if name):
            rows.append({"id": entry["id"], "name": names.get(locale) or names["uz"], "names": names,
                         "status": entry["status"], "url": entry["official_url"],
                         "permission": entry["symbol"]["permission_status"]})
    return rows


def agency_identity(root: Path, agency_id: str | None, language: str, *, demo: bool) -> dict | None:
    if not agency_id:
        return None
    entry = lookup(root, agency_id)
    names, symbol = entry["names"], entry["symbol"]
    identity = {"id": agency_id, "name": names.get(language) or names["uz"],
                "names": names, "sources": entry["sources"], "verified_at": entry["verified_at"],
                "status": entry["status"], "permission": symbol["permission_status"]}
    allowed = set(os.getenv("MEDIAGRID_AGENCY_GRANTS", "").replace(",", " ").split())
    if not demo and agency_id in allowed and symbol["permission_status"] == "authorized":
        identity["asset_path"] = _asset(root / "design/agencies", symbol["asset"])
    elif demo and entry["status"] == "demo":
        identity["demo_mark"] = True
    return identity
