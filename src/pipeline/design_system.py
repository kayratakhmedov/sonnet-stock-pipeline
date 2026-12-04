"""Shared MediaGrid design assets and validated, versioned public tokens."""

import re
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from .files import PipelineError, read_json

LAYOUT = "editorial_motion_v1"
FONT_FILES = {"Inter": "Inter.ttf", "Noto Sans": "NotoSans.ttf"}


@lru_cache
def design_tokens(root: Path) -> dict:
    data = read_json(root / "design/design-tokens.json")
    try:
        names = data["identity"]["official_name"]
        web, video = data["web"], data["video"]
        if set(names) != {"uz", "ru", "en"} or not all(isinstance(x, str) and x for x in names.values()):
            raise ValueError
        if web["main_sections"] != ["create", "materials"] or video["layout_id"] != LAYOUT:
            raise ValueError
        if not all(re.fullmatch(r"#[0-9a-fA-F]{6}", color) for color in data["color"].values()):
            raise ValueError
        for key in ("radius_px", "max_content_width_px", "desktop_padding_px", "mobile_padding_px",
                    "control_height_min_px", "header_logo_width_px", "login_logo_width_px",
                    "login_max_width_px", "icon_px"):
            if type(web[key]) is not int or web[key] <= 0:
                raise ValueError
        if "Noto Sans" not in data["font"]["fallback"] or data["font"]["family"] != "Inter":
            raise ValueError
        if video["max_caption_lines"] != 2 or video["include_platform_logo"] is not False:
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise PipelineError("Некорректные токены MediaGrid") from exc
    return data


def design_revision(root: Path) -> str:
    digest = sha256((root / "design/design-tokens.json").read_bytes())
    for name in FONT_FILES.values():
        digest.update((root / "design/assets/fonts" / name).read_bytes())
    return digest.hexdigest()


def web_tokens(root: Path) -> str:
    tokens = design_tokens(root)
    web = tokens["web"]
    values = {name.replace("_", "-"): value for name, value in tokens["color"].items()}
    values.update({name.removesuffix("_px").replace("_", "-"): f"{value}px"
                   for name, value in web.items() if name.endswith("_px")})
    values.update({f"font-{name.replace('_', '-')}": f"{value}px"
                   for name, value in web["font_px"].items()})
    return ":root{" + ";".join(f"--{name}:{value}" for name, value in values.items()) + "}"
