"""Wrapper prototype: one artwork, AI + manual editing loop.

Markus idea (2026-12-18): GIMP + MCP in one wrapper app for Android, PC and
Horizon OS. Known AI models connect, images are created by prompting, and a
finished image can be edited further by the AI *and* manually: open it in
GIMP, edit, save, then continue with the AI from the changed save. Basic
media tools sit above the AI prompt. The MCP server runs on localhost; AI
commands from the network go through the complete wrapper.

This module is the platform-neutral core of that wrapper. It deliberately
does not render anything itself:

- ``QUICK_TOOLS`` is the registry of basic media tools shown above the
  prompt. Every entry maps to an existing semantic MCP tool; there is no
  raw Python, shell or free-form PDB in the quick bar.
- ``WrapperStore`` keeps the version history of one artwork. XCF is the
  editable state, PNG/JPG/WebP is the preview. Every AI run, quick-tool
  action and manual GIMP save becomes a new version with a content hash,
  so "continue from the changed save" is detectable instead of guessed.
- ``build_wrapper_plan`` turns a validated prompt request into the bounded
  step list a client (Android/PC/Horizon) executes against the localhost
  MCP server, including the async-job and manual-edit loop.
- ``validate_bind`` / ``require_token`` encode the localhost rule: loopback
  by default, anything else needs an explicit opt-in *and* a token. Remote
  AI commands must arrive through an authenticated relay (TriForce/Helper),
  never through an unauthenticated network bind.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

MAX_PROMPT_CHARS = 4000
MAX_FILE_BYTES = 256 * 1024 * 1024
# Preview download cap: base64 inflates by ~4/3 and the Android client
# bounds responses at 2 MiB, so 1 MiB of image stays safely inside it.
MAX_PREVIEW_BYTES = 1024 * 1024
PREVIEW_MIME_TYPES = {".png": "image/png", ".jpg": "image/jpeg",
                      ".jpeg": "image/jpeg", ".webp": "image/webp"}
EDITABLE_EXTENSIONS = {".xcf"}
PREVIEW_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
ORIGINS = {"ai", "manual", "quick", "import"}
PLATFORMS = {"android", "pc", "horizon"}
MODES = {"create", "edit"}
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


class WrapperError(ValueError):
    """Invalid wrapper request; safe to show to the user."""


# Basic media tools above the AI prompt. ``tool`` is always an existing
# semantic MCP tool; ``arguments`` is a template the client fills from its
# own controls. ``needs_layer`` tells the UI to ask for a layer first.
QUICK_TOOLS: tuple[dict[str, Any], ...] = (
    {"id": "crop", "label": "Crop", "category": "canvas", "tool": "document_crop",
     "arguments": {"width": None, "height": None, "x": 0, "y": 0}, "mutating": True, "needs_layer": False},
    {"id": "resize", "label": "Resize image", "category": "canvas", "tool": "document_scale",
     "arguments": {"width": None, "height": None}, "mutating": True, "needs_layer": False},
    {"id": "autocrop", "label": "Autocrop", "category": "canvas", "tool": "document_autocrop",
     "arguments": {}, "mutating": True, "needs_layer": False},
    {"id": "flatten", "label": "Flatten", "category": "canvas", "tool": "document_flatten",
     "arguments": {}, "mutating": True, "needs_layer": False},
    {"id": "rotate-layer", "label": "Rotate layer", "category": "transform", "tool": "transform_layer",
     "arguments": {"layer_id": None, "action": "rotate", "values": [90]}, "mutating": True, "needs_layer": True},
    {"id": "move-layer", "label": "Move layer", "category": "transform", "tool": "transform_layer",
     "arguments": {"layer_id": None, "action": "translate", "values": [0, 0]}, "mutating": True, "needs_layer": True},
    {"id": "brightness-contrast", "label": "Brightness / contrast", "category": "color", "tool": "filter_apply",
     "arguments": {"layer_id": None, "operation": "gegl:brightness-contrast",
                   "parameters": {"brightness": 0.0, "contrast": 1.0}}, "mutating": True, "needs_layer": True},
    {"id": "blur", "label": "Blur", "category": "filter", "tool": "filter_apply",
     "arguments": {"layer_id": None, "operation": "gegl:gaussian-blur",
                   "parameters": {"std-dev-x": 2.0, "std-dev-y": 2.0}}, "mutating": True, "needs_layer": True},
    {"id": "sharpen", "label": "Sharpen", "category": "filter", "tool": "filter_apply",
     "arguments": {"layer_id": None, "operation": "gegl:unsharp-mask",
                   "parameters": {"std-dev": 1.5, "scale": 0.5, "threshold": 0.0}}, "mutating": True, "needs_layer": True},
    {"id": "add-text", "label": "Add text", "category": "content", "tool": "text_create",
     "arguments": {"text": "", "x": 0, "y": 0, "size": 48}, "mutating": True, "needs_layer": False},
    {"id": "add-shape", "label": "Add shape", "category": "content", "tool": "shape_create",
     "arguments": {"name": "Shape", "shape": "rectangle", "x": 0, "y": 0,
                   "width": 100, "height": 100, "color": "#ffffff"}, "mutating": True, "needs_layer": False},
    {"id": "preview", "label": "Preview", "category": "output", "tool": "preview_render",
     "arguments": {}, "mutating": False, "needs_layer": False},
)
QUICK_TOOL_IDS = {tool["id"] for tool in QUICK_TOOLS}


def quick_tools(category: str | None = None) -> list[dict[str, Any]]:
    """Return the quick-tool registry, optionally filtered by category."""
    tools = [dict(tool) for tool in QUICK_TOOLS]
    if category is not None:
        tools = [tool for tool in tools if tool["category"] == category]
    return tools


def is_loopback_host(host: str) -> bool:
    return host.strip().lower() in _LOOPBACK


def validate_bind(host: str, *, allow_remote: bool = False, token: str | None = None) -> str:
    """Localhost rule: loopback always, remote only with opt-in + token."""
    host = (host or "").strip()
    if not host:
        raise WrapperError("bind host must not be empty")
    if is_loopback_host(host):
        return host
    if not allow_remote:
        raise WrapperError(
            f"refusing non-loopback bind {host!r}: the wrapper MCP stays on "
            "localhost; remote AI commands go through an authenticated relay"
        )
    if not token:
        raise WrapperError("non-loopback bind requires a token")
    return host


def require_token(expected: str | None, provided: str | None) -> bool:
    """Constant-time token check; no expected token means loopback-only use."""
    if not expected:
        return True
    if not provided:
        return False
    return hmac.compare_digest(expected, provided)


@dataclass(slots=True)
class ArtworkVersion:
    version: int
    origin: str  # ai | manual | quick | import
    editable_path: str | None  # XCF, the editable state
    preview_path: str | None  # PNG/JPG/WebP shown in the app
    sha256: str  # hash of the editable file, else of the preview
    prompt: str = ""
    note: str = ""
    parent_version: int | None = None
    created_at: float = field(default_factory=time.time)


@dataclass(slots=True)
class Artwork:
    artwork_id: str
    title: str
    versions: list[ArtworkVersion] = field(default_factory=list)

    @property
    def current(self) -> ArtworkVersion | None:
        return self.versions[-1] if self.versions else None

    def as_dict(self) -> dict[str, Any]:
        return {
            "artwork_id": self.artwork_id,
            "title": self.title,
            "current_version": self.current.version if self.current else None,
            "versions": [asdict(v) for v in self.versions],
        }


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _checked_file(path: str | Path, extensions: set[str], kind: str) -> Path:
    candidate = Path(path).expanduser()
    if candidate.suffix.lower() not in extensions:
        raise WrapperError(f"{kind} file must be one of {sorted(extensions)}: {candidate.name}")
    if not candidate.is_file():
        raise WrapperError(f"{kind} file does not exist: {candidate}")
    if candidate.stat().st_size > MAX_FILE_BYTES:
        raise WrapperError(f"{kind} file exceeds {MAX_FILE_BYTES} bytes: {candidate.name}")
    return candidate.resolve()


def _has_image_magic(data: bytes, mime_type: str) -> bool:
    if mime_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if mime_type == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return False


class WrapperStore:
    """Version history per artwork, persisted as JSON under ``root``.

    Only metadata lives here; the XCF/preview files stay where the MCP
    PathPolicy put them. Paths are re-validated on every record.
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, artwork_id: str) -> Path:
        if not _SLUG.match(artwork_id or ""):
            raise WrapperError(f"invalid artwork_id slug: {artwork_id!r}")
        return self.root / f"{artwork_id}.json"

    def _save(self, artwork: Artwork) -> None:
        path = self._path(artwork.artwork_id)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(artwork.as_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    def create(self, artwork_id: str, title: str) -> Artwork:
        if self._path(artwork_id).exists():
            raise WrapperError(f"artwork already exists: {artwork_id}")
        title = (title or "").strip()
        if not title:
            raise WrapperError("title must not be empty")
        artwork = Artwork(artwork_id=artwork_id, title=title)
        self._save(artwork)
        return artwork

    def get(self, artwork_id: str) -> Artwork:
        path = self._path(artwork_id)
        if not path.is_file():
            raise WrapperError(f"unknown artwork: {artwork_id}")
        data = json.loads(path.read_text(encoding="utf-8"))
        return Artwork(
            artwork_id=data["artwork_id"],
            title=data["title"],
            versions=[ArtworkVersion(**v) for v in data.get("versions", [])],
        )

    def list(self) -> list[dict[str, Any]]:
        out = []
        for path in sorted(self.root.glob("*.json")):
            try:
                artwork = self.get(path.stem)
            except (WrapperError, KeyError, json.JSONDecodeError):
                continue
            current = artwork.current
            out.append({
                "artwork_id": artwork.artwork_id,
                "title": artwork.title,
                "current_version": current.version if current else None,
                "current_origin": current.origin if current else None,
            })
        return out

    def record_version(
        self,
        artwork_id: str,
        *,
        origin: str,
        editable_path: str | Path | None = None,
        preview_path: str | Path | None = None,
        prompt: str = "",
        note: str = "",
    ) -> ArtworkVersion:
        if origin not in ORIGINS:
            raise WrapperError(f"origin must be one of {sorted(ORIGINS)}")
        if editable_path is None and preview_path is None:
            raise WrapperError("a version needs an editable XCF and/or a preview image")
        editable = _checked_file(editable_path, EDITABLE_EXTENSIONS, "editable") if editable_path else None
        preview = _checked_file(preview_path, PREVIEW_EXTENSIONS, "preview") if preview_path else None
        artwork = self.get(artwork_id)
        parent = artwork.current
        version = ArtworkVersion(
            version=(parent.version + 1) if parent else 1,
            origin=origin,
            editable_path=str(editable) if editable else None,
            preview_path=str(preview) if preview else None,
            sha256=_hash_file(editable or preview),  # type: ignore[arg-type]
            prompt=(prompt or "")[:MAX_PROMPT_CHARS],
            note=(note or "")[:500],
            parent_version=parent.version if parent else None,
        )
        artwork.versions.append(version)
        self._save(artwork)
        return version

    def preview(self, artwork_id: str, version: int | None = None) -> dict[str, Any]:
        """Return one recorded preview image as bounded base64.

        Only the preview path already recorded for a version is read; the
        caller cannot name a file. The file is re-validated on every read
        (extension, size cap, image magic bytes), so a swapped or renamed
        file is refused instead of shipped to the phone.
        """
        artwork = self.get(artwork_id)
        if version is None:
            chosen = artwork.current
        else:
            if isinstance(version, bool) or not isinstance(version, int) or version < 1:
                raise WrapperError("version must be a positive integer")
            chosen = next((v for v in artwork.versions if v.version == version), None)
            if chosen is None:
                raise WrapperError(f"unknown version {version} for artwork: {artwork_id}")
        if chosen is None or not chosen.preview_path:
            raise WrapperError("artwork version has no preview image")
        preview = _checked_file(chosen.preview_path, PREVIEW_EXTENSIONS, "preview")
        size = preview.stat().st_size
        if size > MAX_PREVIEW_BYTES:
            raise WrapperError(
                f"preview exceeds {MAX_PREVIEW_BYTES} bytes ({size}); "
                "export a smaller preview first")
        data = preview.read_bytes()
        mime = PREVIEW_MIME_TYPES[preview.suffix.lower()]
        if not _has_image_magic(data, mime):
            raise WrapperError("preview file content does not match its image type")
        return {
            "artwork_id": artwork_id,
            "version": chosen.version,
            "origin": chosen.origin,
            "mime_type": mime,
            "size_bytes": size,
            "sha256": hashlib.sha256(data).hexdigest(),
            "data_base64": base64.b64encode(data).decode("ascii"),
        }

    def manual_reimport(self, artwork_id: str, *, note: str = "") -> dict[str, Any]:
        """Detect a manual GIMP save and continue from the changed file.

        The user opened the current XCF in GIMP, edited and saved. If the
        hash changed, that save becomes a new ``manual`` version the next
        AI prompt builds on; if nothing changed, this is an honest no-op.
        """
        artwork = self.get(artwork_id)
        current = artwork.current
        if current is None or not current.editable_path:
            raise WrapperError("artwork has no editable XCF version to reimport")
        editable = _checked_file(current.editable_path, EDITABLE_EXTENSIONS, "editable")
        digest = _hash_file(editable)
        if digest == current.sha256:
            return {"changed": False, "version": asdict(current)}
        version = self.record_version(
            artwork_id,
            origin="manual",
            editable_path=editable,
            preview_path=current.preview_path,
            note=note or "manual GIMP save reimported",
        )
        return {"changed": True, "version": asdict(version)}


def validate_prompt_request(request: dict[str, Any]) -> dict[str, Any]:
    """Validate one wrapper prompt request from any client platform."""
    if not isinstance(request, dict):
        raise WrapperError("request must be an object")
    allowed = {"prompt", "mode", "platform", "provider", "model", "artwork_id", "quick_tools"}
    unknown = set(request) - allowed
    if unknown:
        raise WrapperError(f"unknown request fields: {sorted(unknown)}")
    prompt = str(request.get("prompt") or "").strip()
    if not prompt:
        raise WrapperError("prompt must not be empty")
    if len(prompt) > MAX_PROMPT_CHARS:
        raise WrapperError(f"prompt exceeds {MAX_PROMPT_CHARS} characters")
    mode = str(request.get("mode") or "create")
    if mode not in MODES:
        raise WrapperError(f"mode must be one of {sorted(MODES)}")
    platform = str(request.get("platform") or "pc")
    if platform not in PLATFORMS:
        raise WrapperError(f"platform must be one of {sorted(PLATFORMS)}")
    artwork_id = request.get("artwork_id")
    if artwork_id is not None and not _SLUG.match(str(artwork_id)):
        raise WrapperError(f"invalid artwork_id slug: {artwork_id!r}")
    if mode == "edit" and not artwork_id:
        raise WrapperError("edit mode needs an artwork_id to continue from")
    quick = request.get("quick_tools") or []
    if not isinstance(quick, list) or any(not isinstance(q, str) for q in quick):
        raise WrapperError("quick_tools must be a list of quick-tool ids")
    bad = [q for q in quick if q not in QUICK_TOOL_IDS]
    if bad:
        raise WrapperError(f"unknown quick tools: {bad}")
    return {
        "prompt": prompt,
        "mode": mode,
        "platform": platform,
        "provider": str(request.get("provider") or "")[:64],
        "model": str(request.get("model") or "")[:128],
        "artwork_id": artwork_id,
        "quick_tools": list(dict.fromkeys(quick)),
    }


def build_wrapper_plan(request: dict[str, Any]) -> dict[str, Any]:
    """Bounded step list a wrapper client executes against localhost MCP.

    Rendering can take minutes, so the AI step is an async artwork job the
    client polls; the manual loop (open in GIMP -> save -> hash reimport ->
    next prompt) is a first-class step, not an afterthought.
    """
    req = validate_prompt_request(request)
    steps: list[dict[str, Any]] = [
        {"step": "connect_localhost_mcp", "detail": "MCP on 127.0.0.1 only; remote AI commands via authenticated relay"},
    ]
    if req["mode"] == "edit":
        steps.append({"step": "manual_reimport", "tool": "wrapper_manual_reimport",
                      "detail": "pick up a manual GIMP save by hash before the AI continues"})
        steps.append({"step": "open_session", "tool": "session_open",
                      "detail": "open the current XCF version as an isolated session copy"})
    else:
        steps.append({"step": "create_session", "tool": "session_create",
                      "detail": "new XCF artwork session"})
    for quick_id in req["quick_tools"]:
        tool = next(t for t in QUICK_TOOLS if t["id"] == quick_id)
        steps.append({"step": "quick_tool", "id": quick_id, "tool": tool["tool"],
                      "detail": f"basic media tool above the prompt: {tool['label']}"})
    steps += [
        {"step": "ai_job_create", "tool": "artwork_job_create",
         "detail": "persist the async job; model returns a validated semantic plan, never raw Python/shell"},
        {"step": "ai_job_start", "tool": "artwork_job_start",
         "detail": "queue on the bounded background worker and return immediately; duplicate starts are idempotent"},
        {"step": "poll_job", "tool": "artwork_job_status",
         "detail": "poll until terminal; renders can exceed a synchronous MCP timeout"},
        {"step": "job_result", "tool": "artwork_job_result",
         "detail": "fetch the terminal status/error/result summary without host paths"},
        {"step": "preview", "tool": "preview_render",
         "detail": "show the finished image in the app"},
        {"step": "record_version", "tool": "wrapper_version_record",
         "detail": "XCF + preview + prompt become the next artwork version"},
        {"step": "preview_download", "tool": "wrapper_preview_get",
         "detail": "bounded base64 preview of the recorded version for the app"},
        {"step": "continue_loop",
         "detail": "edit further by AI prompt, quick tools, or manually in GIMP; save is reimported by hash"},
    ]
    return {"request": req, "steps": steps, "quick_tools": quick_tools()}
