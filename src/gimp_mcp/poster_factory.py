from __future__ import annotations

import re
import textwrap
import unicodedata
from pathlib import Path
from typing import Any, Callable

"""Deterministic Brumo Poster Factory.

One validated recipe becomes bounded semantic GIMP plans for the three
social formats from ProjectSheets design entry 265.  The module never
executes model-provided code: it only emits an allowlisted sequence of the
existing semantic MCP tools and, when asked, runs that sequence through an
injected tool dispatcher.
"""

FORMATS: dict[str, dict[str, int]] = {
    "feed": {"width": 1080, "height": 1080},
    "story": {"width": 1080, "height": 1920},
    "link": {"width": 1200, "height": 630},
}
EXPORT_FORMATS = ("xcf", "png", "jpg")
ALLOWED_STEPS = {
    "session_create", "shape_create", "text_create",
    "preview_render", "vision_capture", "export_artwork",
}
SAFE_MARGIN = 64
_ALLOWED_FIELDS = {
    "title", "subtitle", "footer", "slug", "background_color",
    "accent_color", "text_color", "formats", "output_dir",
    "overwrite", "cooler",
}
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class PosterRecipeError(ValueError):
    """Raised when a poster recipe is unsafe or cannot pass QA."""


def _clean_text(value: Any, field: str, *, limit: int, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise PosterRecipeError(f"{field} must be a string")
    text = " ".join(value.split())
    if any(unicodedata.category(ch).startswith("C") for ch in text):
        raise PosterRecipeError(f"{field} contains control characters")
    if required and not text:
        raise PosterRecipeError(f"{field} is required")
    if len(text) > limit:
        raise PosterRecipeError(f"{field} exceeds {limit} characters")
    return text


def _color(value: Any, field: str, default: str) -> str:
    raw = default if value is None else value
    if not isinstance(raw, str) or not _HEX.fullmatch(raw.strip()):
        raise PosterRecipeError(f"{field} must be a #RRGGBB color")
    return raw.strip().lower()


def _luminance(color: str) -> float:
    channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast_ratio(foreground: str, background: str) -> float:
    """WCAG contrast ratio between two #RRGGBB colors."""
    a, b = _luminance(_color(foreground, "foreground", "#ffffff")), _luminance(
        _color(background, "background", "#000000"))
    lighter, darker = max(a, b), min(a, b)
    return (lighter + 0.05) / (darker + 0.05)


def slugify(value: str) -> str:
    folded = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", folded.lower()).strip("-")
    return slug[:64].strip("-") or "brumo-poster"


def validate_recipe(raw: Any) -> dict[str, Any]:
    """Validate and normalize an untrusted poster recipe."""
    if not isinstance(raw, dict):
        raise PosterRecipeError("recipe must be an object")
    unknown = sorted(set(raw) - _ALLOWED_FIELDS)
    if unknown:
        raise PosterRecipeError(f"unsupported recipe fields: {', '.join(unknown)}")

    title = _clean_text(raw.get("title"), "title", limit=80, required=True)
    subtitle = _clean_text(raw.get("subtitle"), "subtitle", limit=140)
    footer = _clean_text(raw.get("footer", "ailinux.me"), "footer", limit=80) or "ailinux.me"

    slug_raw = raw.get("slug")
    if slug_raw is None:
        slug = slugify(title)
    elif isinstance(slug_raw, str) and _SLUG.fullmatch(slug_raw.strip()):
        slug = slug_raw.strip()
    else:
        raise PosterRecipeError("slug must contain only lowercase letters, digits and single hyphens")

    background = _color(raw.get("background_color"), "background_color", "#101820")
    accent = _color(raw.get("accent_color"), "accent_color", "#f2b705")
    text_color = _color(raw.get("text_color"), "text_color", "#ffffff")
    if contrast_ratio(text_color, background) < 4.5:
        raise PosterRecipeError("text_color/background_color contrast must be at least 4.5:1")
    if contrast_ratio(accent, background) < 3.0:
        raise PosterRecipeError("accent_color/background_color contrast must be at least 3:1")

    formats_raw = raw.get("formats", list(FORMATS))
    if not isinstance(formats_raw, list) or not formats_raw:
        raise PosterRecipeError("formats must be a non-empty list")
    formats: list[str] = []
    for item in formats_raw:
        if item not in FORMATS:
            raise PosterRecipeError(f"unsupported poster format: {item!r}")
        if item in formats:
            raise PosterRecipeError(f"duplicate poster format: {item}")
        formats.append(item)

    output_dir = raw.get("output_dir", "~/Pictures/brumo-posters")
    if not isinstance(output_dir, str) or not output_dir.strip() or "\x00" in output_dir:
        raise PosterRecipeError("output_dir must be a non-empty path string")

    for field in ("overwrite", "cooler"):
        if field in raw and not isinstance(raw[field], bool):
            raise PosterRecipeError(f"{field} must be a boolean")

    return {
        "title": title,
        "subtitle": subtitle,
        "footer": footer,
        "slug": slug,
        "background_color": background,
        "accent_color": accent,
        "text_color": text_color,
        "formats": formats,
        "output_dir": output_dir.strip(),
        "overwrite": bool(raw.get("overwrite", False)),
        "cooler": bool(raw.get("cooler", False)),
    }


def _wrap(text: str, width: int, size: float) -> list[str]:
    max_chars = max(8, int((width - 2 * SAFE_MARGIN) / (size * 0.56)))
    return textwrap.wrap(text, width=max_chars, break_long_words=True, break_on_hyphens=False) or [""]


def _step(tool: str, arguments: dict[str, Any], reason: str) -> dict[str, Any]:
    if tool not in ALLOWED_STEPS:  # defensive: plans are built only below
        raise PosterRecipeError(f"internal plan uses unsupported tool: {tool}")
    return {"tool": tool, "arguments": arguments, "reason": reason}


def _format_plan(recipe: dict[str, Any], name: str) -> dict[str, Any]:
    width, height = FORMATS[name]["width"], FORMATS[name]["height"]
    margin = SAFE_MARGIN
    title_size = {"feed": 92, "story": 96, "link": 64}[name]
    title_lines = _wrap(recipe["title"], width, title_size)
    while len(title_lines) > 3 and title_size > 40:
        title_size -= 8
        title_lines = _wrap(recipe["title"], width, title_size)
    if len(title_lines) > 4:
        raise PosterRecipeError(f"title does not fit the {name} format within the safe margin")

    subtitle_size = {"feed": 38, "story": 40, "link": 30}[name]
    subtitle_lines = _wrap(recipe["subtitle"], width, subtitle_size) if recipe["subtitle"] else []
    if len(subtitle_lines) > 4:
        raise PosterRecipeError(f"subtitle does not fit the {name} format within the safe margin")

    title_y = int(height * {"feed": 0.30, "story": 0.30, "link": 0.24}[name])
    title_height = int(len(title_lines) * title_size * 1.15)
    subtitle_y = title_y + title_height + 36
    footer_y = height - margin - 34
    if subtitle_lines and subtitle_y + len(subtitle_lines) * subtitle_size * 1.25 > footer_y - 24:
        raise PosterRecipeError(f"text does not fit the {name} format within the safe margin")

    diameter = min(180, int(width * 0.16))
    steps = [
        _step("session_create", {
            "width": width, "height": height,
            "background_name": "Background",
            "background_color": recipe["background_color"],
        }, f"Create the {name} canvas"),
        _step("shape_create", {
            "session_id": "$session_id", "name": "Accent bar", "shape": "rectangle",
            "x": margin, "y": margin, "width": width - 2 * margin, "height": 14,
            "color": recipe["accent_color"],
        }, "Brand accent inside the safe margin"),
        _step("shape_create", {
            "session_id": "$session_id", "name": "Honey drop", "shape": "ellipse",
            "x": width - margin - diameter, "y": margin + 42,
            "width": diameter, "height": diameter, "color": recipe["accent_color"],
        }, "Brumo honey-drop motif"),
    ]
    if recipe["cooler"]:
        steps.append(_step("shape_create", {
            "session_id": "$session_id", "name": "Honey echo", "shape": "ellipse",
            "x": width - margin - diameter - 54, "y": margin + 96,
            "width": diameter // 2, "height": diameter // 2,
            "color": recipe["accent_color"],
        }, "Deterministic Make-it-Cooler echo"))
    steps.append(_step("text_create", {
        "session_id": "$session_id", "text": "\n".join(title_lines),
        "x": margin, "y": title_y, "size": title_size,
        "font_name": "Sans", "color": recipe["text_color"],
    }, "Poster title"))
    if subtitle_lines:
        steps.append(_step("text_create", {
            "session_id": "$session_id", "text": "\n".join(subtitle_lines),
            "x": margin, "y": subtitle_y, "size": subtitle_size,
            "font_name": "Sans", "color": recipe["text_color"],
        }, "Poster subtitle"))
    steps.append(_step("text_create", {
        "session_id": "$session_id", "text": recipe["footer"],
        "x": margin, "y": footer_y, "size": 28,
        "font_name": "Sans", "color": recipe["accent_color"],
    }, "Poster footer"))
    steps.append(_step("preview_render", {
        "session_id": "$session_id", "max_width": 1200, "max_height": 1200,
    }, "Fresh preview before export"))
    steps.append(_step("vision_capture", {
        "session_id": "$session_id", "grid_px": 64,
    }, "Vision QA frame; overlay is not written into the artwork"))

    exports = []
    for fmt in EXPORT_FORMATS:
        output = str(Path(recipe["output_dir"]) / f"{recipe['slug']}-{name}.{fmt}")
        exports.append(output)
        steps.append(_step("export_artwork", {
            "session_id": "$session_id", "output_path": output,
            "format": fmt, "overwrite": recipe["overwrite"],
        }, f"Export {fmt.upper()}"))

    return {
        "name": name, "width": width, "height": height,
        "exports": exports, "steps": steps,
        "qa": {
            "safe_margin_px": margin,
            "title_lines": title_lines,
            "subtitle_lines": subtitle_lines,
            "text_contrast": round(contrast_ratio(recipe["text_color"], recipe["background_color"]), 2),
            "accent_contrast": round(contrast_ratio(recipe["accent_color"], recipe["background_color"]), 2),
            "preview_before_export": True,
            "vision_capture_before_export": True,
        },
    }


def build_poster_plan(raw_recipe: Any) -> dict[str, Any]:
    """Build the complete deterministic plan without touching GIMP."""
    recipe = validate_recipe(raw_recipe)
    return {
        "recipe": recipe,
        "formats": [_format_plan(recipe, name) for name in recipe["formats"]],
    }


def run_poster_factory(
    raw_recipe: Any,
    tool_call: Callable[[str, dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    """Execute a validated plan through an injected semantic-tool dispatcher.

    Stops at the first failed step.  Formats completed before a failure are
    reported honestly; nothing is silently retried or overwritten beyond the
    recipe's explicit overwrite flag.
    """
    plan = build_poster_plan(raw_recipe)
    completed: list[dict[str, Any]] = []
    for fmt in plan["formats"]:
        session_id: str | None = None
        outputs: list[Any] = []
        for index, step in enumerate(fmt["steps"], start=1):
            arguments = {
                key: (session_id if value == "$session_id" else value)
                for key, value in step["arguments"].items()
            }
            if "$session_id" in step["arguments"].values() and not session_id:
                return {"ok": False, "completed": completed, "failed": {
                    "format": fmt["name"], "step": index, "tool": step["tool"],
                    "error": {"code": "NO_SESSION", "message": "session_create returned no session_id"},
                }}
            result = tool_call(step["tool"], dict(arguments))
            if not isinstance(result, dict) or not result.get("ok"):
                error = result.get("error") if isinstance(result, dict) else None
                return {"ok": False, "completed": completed, "failed": {
                    "format": fmt["name"], "step": index, "tool": step["tool"],
                    "session_id": session_id,
                    "error": error or {"code": "TOOL_FAILED", "message": "tool returned no ok result"},
                }}
            data = result.get("data") if isinstance(result.get("data"), dict) else {}
            if step["tool"] == "session_create":
                session_id = data.get("session_id")
            if step["tool"] == "export_artwork":
                outputs.append(data)
        completed.append({
            "format": fmt["name"], "width": fmt["width"], "height": fmt["height"],
            "session_id": session_id, "exports": outputs, "qa": fmt["qa"],
        })
    return {"ok": True, "recipe": plan["recipe"], "completed": completed}
