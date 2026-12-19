from __future__ import annotations

import hashlib, hmac, logging, os, shutil, threading, time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal
from mcp.server import MCPServer
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from .bridge import GimpBridge
from .config import Settings
from .errors import GimpMcpError
from .export_service import ExportService
from .events import EventBus
from .provider_manager import ProviderManager, ProviderError
from .operations import GimpOperations
from .security import PathPolicy
from .sessions import SessionManager
from .live_bridge import LiveBridge
from .jobs import BackgroundJobRunner, FINAL_STATES, JobManager, JobQueueFull, public_job_view
from .prompt_runner import PromptRunner
from .poster_factory import PosterRecipeError, build_poster_plan, run_poster_factory
from .wrapper import WrapperError, WrapperStore, build_wrapper_plan, quick_tools
from .studio_mcp_client import StudioMcpClient
from .vision import VisionRenderer
from .control_settings import ControlSettings
from .public_exports import PublicExportManager

settings = Settings()
policy = PathPolicy(settings.allowed_roots)
bridge = GimpBridge(settings.gimp_executable, settings.timeout)
sessions = SessionManager(settings.session_root)
ops = GimpOperations(bridge, sessions)
exports = ExportService(ops)
public_exports = PublicExportManager(settings.state_dir / "public-exports", exports, base_url=os.getenv("GIMP_MCP_PUBLIC_EXPORT_BASE_URL", "https://ailinux.me/gimp-mcp/download"), ttl=int(os.getenv("GIMP_MCP_PUBLIC_EXPORT_TTL", "86400")))
live_bridge = LiveBridge()
wrapper_store = WrapperStore(settings.state_dir / "wrapper")
events = EventBus(settings.state_dir / "events.jsonl")
providers = ProviderManager()
jobs = JobManager(settings.state_dir / "jobs")
job_runner = BackgroundJobRunner(jobs, max_queue=8)
_job_submit_lock = threading.Lock()
vision = VisionRenderer(
    default_grid=int(os.getenv("GIMP_MCP_VISION_GRID", "64")),
    max_frames=int(os.getenv("GIMP_MCP_VISION_FRAMES", "10")),
    frame_delay_ms=int(os.getenv("GIMP_MCP_VISION_DELAY_MS", "450")),
)

class _StaticTokenVerifier:
    def __init__(self, expected: str) -> None:
        self.expected = expected

    async def verify_token(self, token: str) -> AccessToken | None:
        if self.expected and hmac.compare_digest(token, self.expected):
            return AccessToken(token=token, client_id="gimp-mcp-network", scopes=["gimp:control"])
        return None


def _build_mcp() -> MCPServer:
    kwargs: dict[str, Any] = {}
    auth_token = os.getenv("GIMP_MCP_AUTH_TOKEN", "").strip()
    if auth_token:
        public_url = os.getenv("GIMP_MCP_RESOURCE_URL", "http://127.0.0.1:8000/mcp").strip()
        kwargs["token_verifier"] = _StaticTokenVerifier(auth_token)
        kwargs["auth"] = AuthSettings(
            issuer_url="https://api.ailinux.me",
            resource_server_url=public_url,
            required_scopes=["gimp:control"],
            validate_token_resource=False,
        )
    return MCPServer(
        "GIMP MCP", version="0.5.0",
        instructions="Structured GIMP 3 artwork editing. Prefer the connected live GIMP workspace; batch sessions are a fallback for tests and recovery. For visual reasoning call vision_capture periodically, then read gimp-vision://SESSION and optionally gimp-timeline://SESSION plus gimp-vision-meta://SESSION. Coordinates are GIMP canvas pixels with origin top-left, +x right, +y down.",
        **kwargs,
    )


mcp = _build_mcp()


def _ok(data: Any) -> dict[str, Any]:
    return {'ok': True, 'data': data}

def _call(fn, *args, **kwargs):
    session_id = None
    if args and hasattr(args[0], "session_id"):
        session_id = getattr(args[0], "session_id", None)
    operation = getattr(fn, "__name__", str(fn))
    started = time.monotonic()
    events.emit("operation.started", session_id=session_id, operation=operation, status="running")
    try:
        result = _ok(fn(*args, **kwargs))
        events.emit("operation.completed", session_id=session_id, operation=operation, status="ok", duration_ms=round((time.monotonic()-started)*1000, 2))
        return result
    except GimpMcpError as exc:
        events.emit("operation.failed", session_id=session_id, operation=operation, status="error", duration_ms=round((time.monotonic()-started)*1000, 2), details={"code": exc.code, "message": str(exc)})
        return exc.as_dict()
    except Exception as exc:
        events.emit("operation.failed", session_id=session_id, operation=operation, status="error", duration_ms=round((time.monotonic()-started)*1000, 2), details={"code":"INTERNAL_ERROR","message":str(exc)})
        return {'ok': False, 'error': {'code': 'INTERNAL_ERROR', 'message': str(exc), 'recoverable': True}}

@mcp.tool()
def gimp_status() -> dict[str, Any]:
    '''Verify the real GIMP binary, Python GI bridge and PDB availability. Read-only. Use this first when diagnosing setup problems.'''
    return _call(bridge.probe)

@mcp.tool()
def live_bridge_status() -> dict[str, Any]:
    '''Return whether the persistent visible GIMP bridge is connected. When connected, successful edits are mirrored into an open GIMP display.'''
    return _ok(live_bridge.status())

@mcp.tool()
def session_list() -> dict[str, Any]:
    """List active and recovered artwork sessions, including preview paths and undo depth."""
    return _ok(sessions.list())

@mcp.tool()
def events_recent(limit: int = 100, session_id: str | None = None) -> dict[str, Any]:
    """Return recent live operation events for observers and control UIs."""
    return _ok(events.recent(limit, session_id=session_id))

@mcp.tool()
def provider_status() -> dict[str, Any]:
    """Report native official-provider account status. No credentials are returned."""
    try:
        return _ok(providers.providers())
    except ProviderError as exc:
        return {'ok': False, 'error': {'code': 'PROVIDER_UNAVAILABLE', 'message': str(exc), 'recoverable': True}}

@mcp.tool()
def provider_models(provider: str) -> dict[str, Any]:
    """List models exposed by an already-linked ChatGPT, Claude, Gemini or Mistral account."""
    try:
        return _ok(providers.models(provider))
    except Exception as exc:
        return {'ok': False, 'error': {'code': 'PROVIDER_ERROR', 'message': str(exc), 'recoverable': True}}

@mcp.tool()
def triforce_status() -> dict[str, Any]:
    """Report independently configured AILinux/TriForce status without exposing its bearer token."""
    return _ok(providers.triforce_status())

@mcp.tool()
def triforce_models() -> dict[str, Any]:
    """List models available to the currently logged-in AILinux/TriForce account."""
    try:
        return _ok(providers.triforce_models())
    except Exception as exc:
        return {'ok': False, 'error': {'code': 'TRIFORCE_ERROR', 'message': str(exc), 'recoverable': True}}

@mcp.tool()
def session_create(width: int = 1024, height: int = 768, background_name: str = 'Background', background_color: str | None = None) -> dict[str, Any]:
    '''Create a new isolated artwork session and XCF working document. Returns a session_id used by all editing tools.'''
    s = sessions.create()
    result = _call(ops.document_create, s, width, height, background_name, background_color)
    if result.get('ok'): result['data']['session_id'] = s.session_id
    return result

@mcp.tool()
def session_open(path: str) -> dict[str, Any]:
    '''Open an existing image/XCF into an isolated session copy so source files are never edited in-place.'''
    try:
        src = policy.resolve(path, must_exist=True); s = sessions.create(src)
        bridge.run_json(f"src={src.as_posix()!r};dst={s.document.as_posix()!r}\nimg=Gimp.file_load(Gimp.RunMode.NONINTERACTIVE,Gio.File.new_for_path(src))\nGimp.file_save(Gimp.RunMode.NONINTERACTIVE,img,Gio.File.new_for_path(dst),None)\nresult={{'copied':dst}}\nimg.delete()\n")
        info = ops.document_info(s); info['session_id'] = s.session_id; info['source'] = str(src)
        return _ok(info)
    except GimpMcpError as exc: return exc.as_dict()
    except Exception as exc: return {'ok':False,'error':{'code':'GIMP_START_FAILED','message':str(exc),'recoverable':True}}

@mcp.tool()
def session_info(session_id: str) -> dict[str, Any]:
    '''Return dimensions, layers and current XCF state for an artwork session without modifying it.'''
    return _call(ops.document_info, sessions.get(session_id))

@mcp.tool()
def session_undo(session_id: str) -> dict[str, Any]:
    '''Undo the last successful mutating MCP operation using the session snapshot journal.'''
    try:
        s=sessions.get(session_id)
        with s.lock: changed=sessions.undo(s)
        if changed: ops.sync_visible(s)
        return _ok({'undone':changed})
    except GimpMcpError as exc: return exc.as_dict()

@mcp.tool()
def session_redo(session_id: str) -> dict[str, Any]:
    '''Redo the last snapshot-level undo in this session.'''
    try:
        s=sessions.get(session_id)
        with s.lock: changed=sessions.redo(s)
        if changed: ops.sync_visible(s)
        return _ok({'redone':changed})
    except GimpMcpError as exc: return exc.as_dict()

@mcp.tool()
def session_close(session_id: str, discard: bool = False) -> dict[str, Any]:
    '''Close a session. Set discard=true to delete its temporary XCF and history.'''
    return _call(sessions.close, session_id, discard=discard)

@mcp.tool()
def document_save_as(session_id: str, output_xcf: str, overwrite: bool = False) -> dict[str, Any]:
    '''Commit the current session document to an allowed XCF path. Refuses overwrites unless explicitly enabled.'''
    try:
        s=sessions.get(session_id); dst=policy.ensure_parent(output_xcf)
        if dst.exists() and not overwrite: raise GimpMcpError('INVALID_PATH',f'Output exists: {dst}',True)
        shutil.copy2(s.document,dst); return _ok({'saved':str(dst)})
    except GimpMcpError as exc: return exc.as_dict()

@mcp.tool()
def document_resize(session_id: str, width: int, height: int, offset_x: int = 0, offset_y: int = 0) -> dict[str, Any]:
    """Resize the canvas without scaling pixels. offset_x/y position the old image within the new canvas."""
    return _call(ops.document_resize, sessions.get(session_id), width, height, offset_x, offset_y)

@mcp.tool()
def document_scale(session_id: str, width: int, height: int) -> dict[str, Any]:
    """Scale the full image and all layers to width x height."""
    return _call(ops.document_scale, sessions.get(session_id), width, height)

@mcp.tool()
def document_crop(session_id: str, width: int, height: int, x: int = 0, y: int = 0) -> dict[str, Any]:
    """Crop the image to a bounded rectangle in canvas pixels."""
    return _call(ops.document_crop, sessions.get(session_id), width, height, x, y)

@mcp.tool()
def document_autocrop(session_id: str, layer_id: int | None = None) -> dict[str, Any]:
    """Autocrop the image to non-empty content, optionally using a specific layer as the reference drawable."""
    return _call(ops.document_autocrop, sessions.get(session_id), layer_id)

@mcp.tool()
def document_flatten(session_id: str) -> dict[str, Any]:
    """Flatten all visible image content to one layer. Snapshot-undoable."""
    return _call(ops.document_flatten, sessions.get(session_id))

@mcp.tool()
def shape_create(session_id: str, name: str, shape: Literal['ellipse','rectangle'], x: float, y: float, width: float, height: float, color: str) -> dict[str, Any]:
    """Create a filled ellipse or rectangle on its own transparent full-canvas layer."""
    return _call(ops.shape_create, sessions.get(session_id), name, shape, x, y, width, height, color)

@mcp.tool()
def layer_create(session_id: str, name: str = 'Layer', width: int | None = None, height: int | None = None, opacity: float = 100.0, visible: bool = True, blend_mode: str = 'normal') -> dict[str, Any]:
    '''Create a transparent layer. Width/height default to canvas dimensions. opacity is 0..100; blend_mode accepts normal/multiply/screen/overlay and other valid GIMP LayerMode names. Returns a persistent layer_id.'''
    return _call(ops.layer_create, sessions.get(session_id), name, width, height, opacity=opacity, visible=visible, blend_mode=blend_mode)

@mcp.tool()
def layer_delete(session_id: str, layer_id: int) -> dict[str, Any]:
    '''Delete one layer identified by layer_id. The operation is snapshot-undoable.'''
    return _call(ops.layer_delete, sessions.get(session_id), layer_id)

@mcp.tool()
def layer_duplicate(session_id: str, layer_id: int, name: str | None = None) -> dict[str, Any]:
    """Duplicate a layer and return a new persistent layer_id."""
    return _call(ops.layer_duplicate, sessions.get(session_id), layer_id, name)

@mcp.tool()
def layer_resize(session_id: str, layer_id: int, width: int, height: int, offset_x: int = 0, offset_y: int = 0) -> dict[str, Any]:
    """Resize a layer boundary without scaling its pixels."""
    return _call(ops.layer_resize, sessions.get(session_id), layer_id, width, height, offset_x, offset_y)

@mcp.tool()
def layer_resize_to_image(session_id: str, layer_id: int) -> dict[str, Any]:
    """Resize a layer boundary to the current image canvas."""
    return _call(ops.layer_resize_to_image, sessions.get(session_id), layer_id)

@mcp.tool()
def layer_add_alpha(session_id: str, layer_id: int) -> dict[str, Any]:
    """Ensure a layer has an alpha channel."""
    return _call(ops.layer_add_alpha, sessions.get(session_id), layer_id)

@mcp.tool()
def layer_merge_down(session_id: str, layer_id: int, merge_type: Literal['expand','clip-image','clip-bottom'] = 'expand') -> dict[str, Any]:
    """Merge one layer into the next layer below and return the resulting layer_id."""
    return _call(ops.layer_merge_down, sessions.get(session_id), layer_id, merge_type)

@mcp.tool()
def layers_merge_visible(session_id: str, merge_type: Literal['expand','clip-image','clip-bottom'] = 'expand') -> dict[str, Any]:
    """Merge all visible layers while preserving hidden layers."""
    return _call(ops.layers_merge_visible, sessions.get(session_id), merge_type)

@mcp.tool()
def layer_update(session_id: str, layer_id: int, name: str | None = None, visible: bool | None = None, opacity: float | None = None, x: int | None = None, y: int | None = None, blend_mode: str | None = None, lock_alpha: bool | None = None) -> dict[str, Any]:
    """Update layer name, visibility, opacity, absolute offsets, blend mode and/or alpha lock."""
    return _call(ops.layer_set, sessions.get(session_id), layer_id, name=name, visible=visible, opacity=opacity, x=x, y=y, blend_mode=blend_mode, lock_alpha=lock_alpha)

@mcp.tool()
def layer_fill(session_id: str, layer_id: int, color: str = "black") -> dict[str, Any]:
    """Fill the selected area of a layer with a CSS/Gegl color; with no selection this fills the layer. Snapshot-undoable."""
    return _call(ops.layer_fill, sessions.get(session_id), layer_id, color)

@mcp.tool()
def layer_reorder(session_id: str, layer_id: int, position: int) -> dict[str, Any]:
    '''Move a layer to a zero-based stack position; 0 is the top of the layer stack.'''
    return _call(ops.layer_reorder, sessions.get(session_id), layer_id, position)

@mcp.tool()
def selection_set(session_id: str, action: Literal['none','all','invert','rectangle','ellipse','polygon','feather','grow','shrink','border','translate'], x: float = 0, y: float = 0, width: float = 0, height: float = 0, operation: Literal['replace','add','subtract','intersect'] = 'replace', radius: float = 0, steps: int = 0, dx: int = 0, dy: int = 0, points: list[float] | None = None) -> dict[str, Any]:
    """Create/combine geometry selections or modify the current selection. Polygon points are a flat x/y list."""
    return _call(ops.selection, sessions.get(session_id), action, x=x, y=y, width=width, height=height, operation=operation, radius=radius, steps=steps, dx=dx, dy=dy, points=points)

@mcp.tool()
def guide_add(session_id: str, orientation: Literal['horizontal','vertical'], position: int) -> dict[str, Any]:
    """Add a horizontal or vertical image guide."""
    return _call(ops.guide_add, sessions.get(session_id), orientation, position)

@mcp.tool()
def guide_list(session_id: str) -> dict[str, Any]:
    """List image guides and positions."""
    return _call(ops.guide_list, sessions.get(session_id))

@mcp.tool()
def guide_delete(session_id: str, guide_id: int) -> dict[str, Any]:
    """Delete one image guide by guide_id."""
    return _call(ops.guide_delete, sessions.get(session_id), guide_id)

@mcp.tool()
def import_layer(session_id: str, path: str, name: str | None = None) -> dict[str, Any]:
    """Import an allowed image file as a new layer in the current artwork session."""
    try:
        src=policy.resolve(path, must_exist=True)
        return _call(ops.import_layer, sessions.get(session_id), src, name)
    except GimpMcpError as exc:
        return exc.as_dict()

@mcp.tool()
def text_create(session_id: str, text: str, x: float, y: float, size: float = 64, font_name: str = 'Sans', color: str | None = None) -> dict[str, Any]:
    '''Create an editable GIMP text layer at pixel position x/y. Optional color accepts CSS/Gegl syntax.'''
    return _call(ops.text_create, sessions.get(session_id), text, x, y, size, font_name, color)

@mcp.tool()
def text_update(session_id: str, layer_id: int, text: str | None = None, size: float | None = None, font_name: str | None = None, color: str | None = None) -> dict[str, Any]:
    '''Update an existing editable GIMP text layer.'''
    return _call(ops.text_update, sessions.get(session_id), layer_id, text=text, size=size, font_name=font_name, color=color)

@mcp.tool()
def transform_layer(session_id: str, layer_id: int, action: Literal['translate','rotate','scale'], values: Any) -> dict[str, Any]:
    '''Transform one layer. values may be arrays or semantic objects: translate=[dx,dy] or {x,y}/{dx,dy}; rotate=[degrees] or {degrees,cx,cy}; scale=[x0,y0,x1,y1] or {x,y,width,height}.'''
    return _call(ops.transform, sessions.get(session_id), layer_id, action, values)

@mcp.tool()
def filter_list(query: str = '', limit: int = 100) -> dict[str, Any]:
    '''Discover available GEGL operations. Use this before filter_describe/filter_apply when the exact operation name is unknown.'''
    return _call(ops.filter_list, query, limit)

@mcp.tool()
def filter_describe(operation: str) -> dict[str, Any]:
    '''Describe a GEGL operation's configurable properties so an AI can construct a valid filter_apply call.'''
    return _call(ops.filter_describe, operation)

@mcp.tool()
def filter_apply(session_id: str, layer_id: int, operation: str, parameters: dict[str, Any], name: str | None = None) -> dict[str, Any]:
    '''Apply a GEGL operation as a non-destructive GIMP DrawableFilter to a layer. Discover parameters first if uncertain.'''
    return _call(ops.filter_apply, sessions.get(session_id), layer_id, operation, parameters, name)

@mcp.tool()
def export_image(session_id: str, output_path: str, overwrite: bool = False) -> dict[str, Any]:
    '''Export the session to PNG/JPEG/WebP or another GIMP-supported format inferred from the extension.'''
    try:
        s=sessions.get(session_id); dst=policy.ensure_parent(output_path)
        if dst.exists() and not overwrite: raise GimpMcpError('INVALID_PATH',f'Output exists: {dst}',True)
        return _ok(ops.export(s,dst))
    except GimpMcpError as exc: return exc.as_dict()

@mcp.tool()
def export_artwork(session_id: str, output_path: str, format: Literal['xcf','png','jpg'] = 'png', overwrite: bool = False) -> dict[str, Any]:
    """Export the current artwork as an editable XCF project, PNG, or JPEG."""
    try:
        s=sessions.get(session_id)
        dst=policy.ensure_parent(str(ExportService.normalize_target(output_path, format)))
        return _ok(exports.export(s,dst,format,overwrite=overwrite))
    except GimpMcpError as exc:
        return exc.as_dict()
@mcp.tool()
def publish_artwork_downloads(session_id: str, ttl_seconds: int = 86400) -> dict[str, Any]:
    """Export the final artwork to XCF, JPEG and PNG and return three expiring HTTPS download links for external/autonomous clients."""
    try:
        s=sessions.get(session_id)
        return _ok(public_exports.publish(s, ttl=max(300,min(int(ttl_seconds),604800))))
    except GimpMcpError as exc:
        return exc.as_dict()
    except Exception as exc:
        return {'ok':False,'error':{'code':'PUBLIC_EXPORT_FAILED','message':str(exc),'recoverable':True}}

def _capture_vision_artifacts(s, *, grid_px: int = 64, show_layer_bounds: bool = True, show_labels: bool = True, show_centers: bool = True, update_timeline: bool = True) -> dict[str, Any]:
    preview=s.workdir/'preview.png'; live_path=s.workdir/'vision-live.png'; source='session-xcf'; live_info=None
    live=live_bridge.status()
    if live.get('ok'):
        try:
            snap=live_bridge.vision_snapshot(live_path, s.document)
            if snap.get('ok') and live_path.exists():
                preview=live_path; source='live-gimp'; live_info=snap.get('document_info') if isinstance(snap.get('document_info'),dict) else None
        except Exception:
            pass
    if not preview.exists(): raise FileNotFoundError('Run preview_render first')
    info=live_info or ops.document_info(s); overlay=s.workdir/'vision-overlay.png'
    data=vision.render_overlay(preview,overlay,info,grid_px=max(16,min(int(grid_px),1024)),show_layer_bounds=bool(show_layer_bounds),show_labels=bool(show_labels),show_centers=bool(show_centers))
    data['source']=source; data['overlay_resource_uri']=f'gimp-vision://{s.session_id}'; data['metadata_resource_uri']=f'gimp-vision-meta://{s.session_id}'
    frames=[]
    if update_timeline:
        frames=vision.append_timeline_frame(s.workdir,overlay); data['timeline']=vision.render_timeline(s.workdir,frames); data['timeline_resource_uri']=f'gimp-timeline://{s.session_id}'
    data['metadata_path']=str(vision.write_metadata(s.workdir,data))
    events.emit('vision.ready',session_id=s.session_id,operation='vision_capture',status='ok',details={'source':source,'grid_px':data.get('grid_px'),'frames':len(frames)})
    return data

@mcp.tool()
def preview_render(session_id: str, max_width: int = 1200, max_height: int = 1200) -> dict[str, Any]:
    """Render a bounded PNG preview. A successful preview also refreshes the coordinate-overlay and rolling GIF vision resources without modifying the artwork."""
    try:
        s=sessions.get(session_id); max_width=max(1,min(max_width,settings.preview_max)); max_height=max(1,min(max_height,settings.preview_max)); out=s.workdir/'preview.png'; tmp=s.workdir/'preview.tmp.png'
        started=time.monotonic(); events.emit('preview.started', session_id=session_id, operation='preview_render', status='running')
        try:
            data=ops.export(s,tmp,max_width,max_height); tmp.replace(out)
        finally:
            tmp.unlink(missing_ok=True)
        data['output']=str(out); data['resource_uri']=f'gimp-preview://{session_id}'
        try:
            vision_data=_capture_vision_artifacts(s)
            data['vision_resource_uri']=vision_data.get('overlay_resource_uri'); data['timeline_resource_uri']=vision_data.get('timeline_resource_uri'); data['vision_source']=vision_data.get('source')
        except Exception as vision_exc:
            events.emit('vision.failed',session_id=session_id,operation='vision_capture',status='error',details={'message':str(vision_exc)})
            data['vision_warning']=str(vision_exc)
        events.emit('preview.ready', session_id=session_id, operation='preview_render', status='ok', duration_ms=round((time.monotonic()-started)*1000,2), details={'path':str(out),'width':data.get('width'),'height':data.get('height')}); return _ok(data)
    except GimpMcpError as exc: return exc.as_dict()

@mcp.resource('gimp-preview://{session_id}', mime_type='image/png', name='Artwork preview')
def preview_resource(session_id: str) -> bytes:
    '''Binary PNG preview generated by preview_render.'''
    s=sessions.get(session_id); path=s.workdir/'preview.png'
    if not path.exists(): raise FileNotFoundError('Run preview_render first')
    return path.read_bytes()


@mcp.tool()
def vision_capture(session_id: str, grid_px: int = 64, show_layer_bounds: bool = True, show_labels: bool = True, show_centers: bool = True, update_timeline: bool = True) -> dict[str, Any]:
    """Force a fresh AI vision frame using GIMP canvas pixels. Prefer the visible live GIMP image; fall back to the current session preview. Re-read returned MCP resources whenever the AI wants to visually review progress."""
    try:
        s=sessions.get(session_id)
        if not (s.workdir/'preview.png').exists():
            rendered=preview_render(session_id,settings.preview_max,settings.preview_max)
            if not rendered.get('ok'): return rendered
        return _ok(_capture_vision_artifacts(s,grid_px=grid_px,show_layer_bounds=show_layer_bounds,show_labels=show_labels,show_centers=show_centers,update_timeline=update_timeline))
    except GimpMcpError as exc: return exc.as_dict()
    except Exception as exc: return {'ok':False,'error':{'code':'VISION_CAPTURE_FAILED','message':str(exc),'recoverable':True}}

@mcp.resource('gimp-vision://{session_id}', mime_type='image/png', name='GIMP coordinate vision overlay')
def vision_resource(session_id: str) -> bytes:
    '''Latest AI vision overlay. Coordinates are canvas pixels: origin top-left, +x right, +y down.'''
    s=sessions.get(session_id); path=s.workdir/'vision-overlay.png'
    if not path.exists(): raise FileNotFoundError('Run vision_capture first')
    return path.read_bytes()

@mcp.resource('gimp-timeline://{session_id}', mime_type='image/gif', name='Rolling GIMP vision timeline')
def vision_timeline_resource(session_id: str) -> bytes:
    '''Animated GIF containing the most recent AI vision frames. Re-read this resource to obtain the latest rolling timeline.'''
    s=sessions.get(session_id); path=s.workdir/'vision-timeline.gif'
    if not path.exists(): raise FileNotFoundError('Run vision_capture with update_timeline=true first')
    return path.read_bytes()

@mcp.resource('gimp-vision-meta://{session_id}', mime_type='application/json', name='GIMP vision geometry metadata')
def vision_metadata_resource(session_id: str) -> bytes:
    '''Structured canvas/layer geometry matching the latest vision overlay.'''
    s=sessions.get(session_id); path=s.workdir/'vision.json'
    if not path.exists(): raise FileNotFoundError('Run vision_capture first')
    return path.read_bytes()

@mcp.tool()
def pdb_search(query: str = '', limit: int = 100) -> dict[str, Any]:
    '''Expert discovery: search GIMP PDB procedure names without exporting thousands of procedures as MCP tools.'''
    return _call(ops.pdb_search, query, limit)

@mcp.tool()
def pdb_call(session_id: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Expert GIMP 3 PDB bridge. Calls a discovered official PDB procedure against a session. Use pdb_describe first. GimpImage args accept any value and bind to the session; Drawable/Layer/Item args accept layer_id; GFile accepts a path; RunMode accepts NONINTERACTIVE/INTERACTIVE/WITH_LAST_VALS."""
    return _call(ops.pdb_call, sessions.get(session_id), name, arguments)

@mcp.tool()
def headless_workspace_status() -> dict[str, Any]:
    """Report visible/headless workspace state and configured headless GIMP worker pool without exposing credentials."""
    status=live_bridge.status()
    if live_bridge.headless is not None: status['headless_pool']=live_bridge.headless.status()
    return _ok(status)

@mcp.tool()
def pdb_describe(name: str) -> dict[str, Any]:
    '''Expert discovery: inspect the arguments and returns of one GIMP PDB procedure. This tool is read-only.'''
    return _call(ops.pdb_describe, name)



def _studio_tool_call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    allowed = {
        "session_create": session_create,
        "session_info": session_info,
        "document_resize": document_resize,
        "document_scale": document_scale,
        "document_crop": document_crop,
        "document_autocrop": document_autocrop,
        "document_flatten": document_flatten,
        "layer_create": layer_create,
        "shape_create": shape_create,
        "layer_delete": layer_delete,
        "layer_duplicate": layer_duplicate,
        "layer_resize": layer_resize,
        "layer_resize_to_image": layer_resize_to_image,
        "layer_add_alpha": layer_add_alpha,
        "layer_merge_down": layer_merge_down,
        "layers_merge_visible": layers_merge_visible,
        "layer_update": layer_update,
        "layer_reorder": layer_reorder,
        "layer_fill": layer_fill,
        "selection_set": selection_set,
        "guide_add": guide_add,
        "guide_list": guide_list,
        "guide_delete": guide_delete,
        "import_layer": import_layer,
        "text_create": text_create,
        "text_update": text_update,
        "transform_layer": transform_layer,
        "filter_apply": filter_apply,
        "filter_list": filter_list,
        "filter_describe": filter_describe,
        "pdb_search": pdb_search,
        "pdb_describe": pdb_describe,
        "pdb_call": pdb_call,
        "preview_render": preview_render,
        "vision_capture": vision_capture,
        "export_artwork": export_artwork,
    }
    fn = allowed.get(name)
    if fn is None:
        return {"ok": False, "error": {"code": "UNKNOWN_TOOL", "message": f"Studio tool not allowed: {name}", "recoverable": False}}
    mode = str(arguments.pop("__job_mode", "auto"))
    if name in {"filter_list", "filter_describe", "pdb_search", "pdb_describe"}: arguments.pop("session_id", None)
    if mode == "live" and not live_bridge.status().get("ok") and name != "session_create":
        return {"ok": False, "error": {"code": "LIVE_BRIDGE_UNAVAILABLE", "message": "Live mode requested but the persistent GIMP bridge is not connected", "recoverable": True}}
    with ops.execution_mode(mode):
        return fn(**arguments)


def _runner_options() -> dict[str, Any]:
    c=ControlSettings(settings.state_dir / "control.json").load()
    return {
        "creative_budget": c.get("creative_budget","effectively_unlimited"),
        "max_steps_per_batch": c.get("max_steps_per_batch",20),
        "provider_planning_timeout": c.get("provider_planning_timeout",600),
        "provider_review_timeout": c.get("provider_review_timeout",300),
        "gimp_operation_timeout": c.get("gimp_operation_timeout",90),
        "preview_render_timeout": c.get("preview_render_timeout",120),
        "export_timeout": c.get("export_timeout",180),
        "vision_timeout": c.get("vision_timeout",120),
        "idle_watchdog_timeout": c.get("idle_watchdog_timeout",300),
        "preview_every": c.get("preview_cadence_mutations",4),
        "vision_review_every_batches": c.get("vision_review_every_batches",2),
    }

def _prompt_runner() -> PromptRunner:
    return PromptRunner(jobs, providers.chat, _studio_tool_call, **_runner_options())

def _mcp_prompt_runner(endpoint: str | None = None) -> PromptRunner:
    if not endpoint:
        endpoint = os.getenv("GIMP_MCP_ENDPOINT", "").strip()
    if not endpoint:
        saved = ControlSettings(settings.state_dir / "control.json").load()
        host = str(saved.get("mcp_bind_host", "127.0.0.1") or "127.0.0.1").strip()
        if host in {"0.0.0.0", "::", "[::]", "*"}:
            host = "127.0.0.1"
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        endpoint = f"http://{host}:{int(saved.get('mcp_port', 8000))}/mcp"
    opts=_runner_options()
    client = StudioMcpClient(endpoint, timeout=float(opts["gimp_operation_timeout"]), bearer_token=os.getenv("GIMP_MCP_AUTH_TOKEN", ""))
    return PromptRunner(jobs, providers.chat, client.call_tool, **opts)


def _job_view(job: Any, *, include_result: bool = False) -> dict[str, Any]:
    view = public_job_view(job, include_result=include_result)
    view["queue"] = job_runner.snapshot(job.job_id)
    view["terminal"] = job.status in FINAL_STATES or job.status == "stalled"
    view["ready"] = view["terminal"]
    return view


def _job_not_found(job_id: str) -> dict[str, Any]:
    return {"ok": False, "error": {"code": "JOB_NOT_FOUND", "message": f"Unknown job: {job_id}", "recoverable": False}}


def _artwork_result_summary(job: Any) -> dict[str, Any]:
    return {
        "kind": "artwork",
        "session_id": job.session_id,
        "output_xcf": Path(job.output_xcf).name if job.output_xcf else None,
        "output_image": Path(job.output_image).name if job.output_image else None,
        "successful_mutations": job.successful_mutations,
        "total_steps": job.total_steps,
        "progress": job.progress,
    }


def _enrich_poster_result(result: dict[str, Any]) -> dict[str, Any]:
    """Add filename/hash/size evidence for poster exports that exist."""
    for completed in result.get("completed", []):
        if not isinstance(completed, dict):
            continue
        for export in completed.get("exports", []):
            if not isinstance(export, dict):
                continue
            raw_path = export.get("output") or export.get("output_path") or export.get("path")
            if not raw_path:
                continue
            export["filename"] = Path(str(raw_path)).name
            try:
                path = policy.resolve(str(raw_path), must_exist=True)
                if path.is_file():
                    digest = hashlib.sha256()
                    with path.open("rb") as handle:
                        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                            digest.update(chunk)
                    export["sha256"] = digest.hexdigest()
                    export["size_bytes"] = path.stat().st_size
            except Exception:
                # The render result remains authoritative; missing hash
                # evidence must not turn a completed render into a failure.
                pass
    return result


def _execute_poster_job(job_id: str) -> None:
    job = jobs.get(job_id)
    recipe = dict((job.payload or {}).get("recipe") or {})
    planned = poster_factory_plan(recipe)
    if not planned.get("ok"):
        error = planned.get("error") or {}
        jobs.update(
            job,
            status="failed",
            finished_at=time.time(),
            error=str(error.get("message") or "invalid poster recipe"),
            error_code=str(error.get("code") or "INVALID_POSTER_RECIPE"),
            result={"kind": "poster", "ok": False, "completed": []},
        )
        return
    plan = planned["data"]
    recipe = plan["recipe"]
    total_steps = sum(len(fmt.get("steps", [])) for fmt in plan.get("formats", []))
    jobs.start(job)
    jobs.update(job, status="running", current_step=0, total_steps=total_steps, progress=0.0)

    def dispatch(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        jobs.checkpoint(job_id)
        result = _studio_tool_call(name, arguments)
        current = min(total_steps, job.current_step + 1)
        jobs.update(
            job,
            current_step=current,
            progress=(100.0 * current / total_steps if total_steps else 0.0),
            last_activity_at=time.time(),
        )
        return result

    result = _enrich_poster_result(run_poster_factory(recipe, dispatch))
    result = {"kind": "poster", **result}
    if result.get("ok"):
        jobs.update(
            job,
            status="completed",
            progress=100.0,
            finished_at=time.time(),
            error=None,
            error_code=None,
            result=result,
        )
    else:
        failed = result.get("failed") if isinstance(result.get("failed"), dict) else {}
        error = failed.get("error") if isinstance(failed.get("error"), dict) else {}
        jobs.update(
            job,
            status="failed",
            finished_at=time.time(),
            error=str(error.get("message") or failed or "poster factory failed")[:2000],
            error_code=str(error.get("code") or "POSTER_FACTORY_FAILED"),
            result=result,
        )


def _execute_job(job_id: str) -> None:
    job = jobs.get(job_id)
    if job.kind == "poster":
        _execute_poster_job(job_id)
        return
    result = _mcp_prompt_runner().run(job)
    if result.status == "completed":
        jobs.update(result, result=_artwork_result_summary(result), error_code=None)
    elif result.status in {"failed", "stalled"} and not result.error_code:
        jobs.update(
            result,
            error_code="JOB_STALLED" if result.status == "stalled" else "JOB_FAILED",
            result=_artwork_result_summary(result),
        )


def _submit_job(job: Any) -> dict[str, Any]:
    """Queue one job exactly once and return immediately."""
    if job.status in FINAL_STATES:
        return {
            "ok": False,
            "data": _job_view(job, include_result=True),
            "error": {
                "code": "JOB_ALREADY_FINISHED",
                "message": f"Job {job.job_id} is already {job.status}",
                "recoverable": False,
            },
        }
    with _job_submit_lock:
        snapshot = job_runner.snapshot(job.job_id)
        if snapshot["state"] in {"queued", "running"}:
            view = _job_view(job)
            view["submission"] = {
                "accepted": True,
                "duplicate": True,
                "state": snapshot["state"],
                "queue_position": snapshot["queue_position"],
            }
            return _ok(view)
        jobs.queue(job)
        try:
            submission = job_runner.submit(job.job_id, lambda: _execute_job(job.job_id))
        except JobQueueFull as exc:
            jobs.update(job, status="paused", error=str(exc), error_code="JOB_QUEUE_FULL")
            return {
                "ok": False,
                "data": _job_view(job),
                "error": {"code": "JOB_QUEUE_FULL", "message": str(exc), "recoverable": True},
            }
        view = _job_view(job)
        view["submission"] = submission
        return _ok(view)


@mcp.tool()
def artwork_job_create(
    prompt: str,
    provider: str = "triforce",
    model: str = "",
    mode: Literal["auto", "live", "batch"] = "auto",
    session_id: str | None = None,
    client_request_id: str | None = None,
    start: bool = False,
) -> dict[str, Any]:
    """Create and persist an AI-to-GIMP artwork job. With start=true it is queued on the bounded background worker and returns immediately; otherwise call artwork_job_start. client_request_id makes create retries idempotent."""
    try:
        job = jobs.create(
            prompt,
            provider,
            model,
            mode,
            session_id,
            client_request_id=client_request_id,
        )
        if start and job.status not in FINAL_STATES:
            return _submit_job(job)
        return _ok(_job_view(job))
    except Exception as exc:
        return {"ok": False, "error": {"code": "JOB_CREATE_FAILED", "message": str(exc), "recoverable": True}}


@mcp.tool()
def artwork_job_start(job_id: str) -> dict[str, Any]:
    """Queue an artwork or poster job on the single bounded background worker and return immediately. Duplicate starts are idempotent; poll artwork_job_status and fetch artwork_job_result when terminal."""
    try:
        return _submit_job(jobs.get(job_id))
    except KeyError:
        return _job_not_found(job_id)


@mcp.tool()
def job_start(job_id: str) -> dict[str, Any]:
    """Generic alias for artwork_job_start; works for artwork and poster jobs."""
    return artwork_job_start(job_id)


@mcp.tool()
def artwork_job_status(job_id: str) -> dict[str, Any]:
    """Return persistent job state, progress and queue position without host paths or secrets."""
    try:
        return _ok(_job_view(jobs.get(job_id)))
    except KeyError:
        return _job_not_found(job_id)


@mcp.tool()
def job_status(job_id: str) -> dict[str, Any]:
    """Generic alias for artwork_job_status; works for artwork and poster jobs."""
    return artwork_job_status(job_id)


@mcp.tool()
def artwork_job_result(job_id: str) -> dict[str, Any]:
    """Return ready=false while a job is queued/running/paused, otherwise the terminal status, error and sanitized result summary."""
    try:
        job = jobs.get(job_id)
        return _ok(_job_view(job, include_result=True))
    except KeyError:
        return _job_not_found(job_id)


@mcp.tool()
def job_result(job_id: str) -> dict[str, Any]:
    """Generic alias for artwork_job_result; works for artwork and poster jobs."""
    return artwork_job_result(job_id)


@mcp.tool()
def artwork_job_list() -> dict[str, Any]:
    """List persisted artwork and poster jobs, newest first, without host paths or secrets."""
    return _ok([_job_view(job) for job in jobs.list()])


def _sync_job_guard(job: Any) -> dict[str, Any] | None:
    if job.kind != "artwork":
        return {
            "ok": False,
            "data": _job_view(job),
            "error": {
                "code": "JOB_KIND_MISMATCH",
                "message": "Poster jobs run through artwork_job_start/job_start, not the synchronous artwork runner",
                "recoverable": True,
            },
        }
    snapshot = job_runner.snapshot(job.job_id)
    if snapshot["state"] in {"queued", "running"}:
        return {
            "ok": False,
            "data": _job_view(job),
            "error": {
                "code": "JOB_ALREADY_RUNNING",
                "message": "Job is already queued/running in the background; poll artwork_job_status",
                "recoverable": True,
            },
        }
    return None


@mcp.tool()
def artwork_job_run(job_id: str) -> dict[str, Any]:
    """Synchronous legacy runner: blocks until the artwork job finishes and can exceed an MCP timeout. Prefer artwork_job_start + status/result polling."""
    try:
        job = jobs.get(job_id)
        guard = _sync_job_guard(job)
        if guard is not None:
            return guard
        result = _mcp_prompt_runner().run(job)
        if result.status == "completed":
            jobs.update(result, result=_artwork_result_summary(result), error_code=None)
            return _ok(_job_view(result, include_result=True))
        return {
            "ok": False,
            "data": _job_view(result, include_result=True),
            "error": {
                "code": result.error_code or "JOB_FAILED",
                "message": result.error or result.status,
                "recoverable": result.status != "cancelled",
            },
        }
    except KeyError:
        return _job_not_found(job_id)


@mcp.tool()
def artwork_job_pause(job_id: str) -> dict[str, Any]:
    """Cooperatively pause a job. Queued work will not start; running work pauses at the next safe checkpoint."""
    try:
        return _ok(_job_view(jobs.pause(job_id)))
    except KeyError:
        return _job_not_found(job_id)


@mcp.tool()
def artwork_job_resume(job_id: str) -> dict[str, Any]:
    """Resume a paused/recovered job by queueing it on the background worker; returns immediately."""
    try:
        job = jobs.get(job_id)
        if job.status == "paused":
            jobs.resume(job_id)
        return _submit_job(job)
    except KeyError:
        return _job_not_found(job_id)


@mcp.tool()
def artwork_job_cancel(job_id: str) -> dict[str, Any]:
    """Cancel a job. Queued work never starts; running work stops cooperatively at the next checkpoint."""
    try:
        return _ok(_job_view(jobs.cancel(job_id), include_result=True))
    except KeyError:
        return _job_not_found(job_id)


@mcp.tool()
def artwork_followup(job_id: str, prompt: str) -> dict[str, Any]:
    """Synchronous legacy follow-up on an existing artwork session. It blocks; background follow-up jobs are a later slice."""
    try:
        job = jobs.get(job_id)
        guard = _sync_job_guard(job)
        if guard is not None:
            return guard
        result = _mcp_prompt_runner().followup(job, prompt)
        return _ok(_job_view(result, include_result=True)) if result.status == "completed" else {
            "ok": False,
            "data": _job_view(result, include_result=True),
            "error": {"code": result.error_code or "JOB_FAILED", "message": result.error or result.status, "recoverable": True},
        }
    except KeyError:
        return _job_not_found(job_id)


@mcp.tool()
def artwork_make_it_cooler(job_id: str, preset: str = "Make it cooler") -> dict[str, Any]:
    """Synchronous legacy improvement pass on an existing artwork session. It blocks; prefer background jobs for long work."""
    try:
        job = jobs.get(job_id)
        guard = _sync_job_guard(job)
        if guard is not None:
            return guard
        result = _mcp_prompt_runner().make_it_cooler(job, preset)
        return _ok(_job_view(result, include_result=True)) if result.status == "completed" else {
            "ok": False,
            "data": _job_view(result, include_result=True),
            "error": {"code": result.error_code or "JOB_FAILED", "message": result.error or result.status, "recoverable": True},
        }
    except KeyError:
        return _job_not_found(job_id)


@mcp.tool()
def poster_factory_plan(recipe: dict[str, Any]) -> dict[str, Any]:
    """Validate a Brumo Poster Factory recipe and return its deterministic feed/story/link plans without touching GIMP. Recipe fields: title, optional subtitle/footer/slug/colors/formats/output_dir/overwrite/cooler. Output paths must stay under the allowed roots."""
    try:
        plan = build_poster_plan(recipe)
        output_dir = policy.resolve(plan["recipe"]["output_dir"])
        plan["recipe"]["output_dir"] = str(output_dir)
        for fmt in plan["formats"]:
            fmt["exports"] = [str(output_dir / Path(path).name) for path in fmt["exports"]]
            for step in fmt["steps"]:
                if step["tool"] == "export_artwork":
                    step["arguments"]["output_path"] = str(output_dir / Path(step["arguments"]["output_path"]).name)
        return _ok(plan)
    except PosterRecipeError as exc:
        return {'ok': False, 'error': {'code': 'INVALID_POSTER_RECIPE', 'message': str(exc), 'recoverable': True}}
    except GimpMcpError as exc:
        return exc.as_dict()

@mcp.tool()
def poster_factory_create(recipe: dict[str, Any]) -> dict[str, Any]:
    """Synchronous legacy Poster Factory: blocks for the whole render and can exceed an MCP timeout. Prefer poster_factory_job_create. Create Brumo posters (1080x1080 feed, 1080x1920 story, 1200x630 link) from one validated recipe, exporting XCF+PNG+JPG per format. Existing outputs are refused before any GIMP work unless recipe overwrite=true. Stops at the first failed step and reports completed formats."""
    planned = poster_factory_plan(recipe)
    if not planned.get('ok'):
        return planned
    plan = planned['data']
    if not plan['recipe']['overwrite']:
        existing = [path for fmt in plan['formats'] for path in fmt['exports'] if Path(path).exists()]
        if existing:
            return {'ok': False, 'error': {'code': 'INVALID_PATH', 'message': f"Output exists: {existing[0]}", 'recoverable': True}}
    result = run_poster_factory(plan['recipe'], _studio_tool_call)
    if result.get('ok'):
        return _ok(result)
    return {'ok': False, 'data': result, 'error': {'code': 'POSTER_FACTORY_FAILED', 'message': str(result.get('failed', {})), 'recoverable': True}}

def _poster_existing_output(plan: dict[str, Any]) -> str | None:
    if plan["recipe"].get("overwrite"):
        return None
    existing = [path for fmt in plan["formats"] for path in fmt["exports"] if Path(path).exists()]
    return existing[0] if existing else None


@mcp.tool()
def poster_factory_job_create(
    recipe: dict[str, Any],
    client_request_id: str | None = None,
    start: bool = True,
) -> dict[str, Any]:
    """Validate a Poster Factory recipe, refuse existing outputs before queueing, persist it as a poster job and (by default) start it on the bounded background worker. Returns immediately; poll artwork_job_status/job_status and fetch artwork_job_result/job_result. client_request_id makes create retries idempotent."""
    planned = poster_factory_plan(recipe)
    if not planned.get("ok"):
        return planned
    plan = planned["data"]
    existing = _poster_existing_output(plan)
    if existing:
        return {
            "ok": False,
            "error": {
                "code": "INVALID_PATH",
                "message": f"Output exists: {Path(existing).name}",
                "recoverable": True,
            },
        }
    try:
        job = jobs.create_poster(plan["recipe"], client_request_id=client_request_id)
    except Exception as exc:
        return {"ok": False, "error": {"code": "JOB_CREATE_FAILED", "message": str(exc), "recoverable": True}}
    if start and job.status not in FINAL_STATES:
        return _submit_job(job)
    return _ok(_job_view(job))



@mcp.tool()
def wrapper_quick_tools(category: str | None = None) -> dict[str, Any]:
    """Basic media tools shown above the AI prompt in the wrapper app (Android/PC/Horizon). Each maps to an existing semantic MCP tool; no raw Python/shell/PDB in the quick bar."""
    return _ok(quick_tools(category))


@mcp.tool()
def wrapper_plan(request: dict[str, Any]) -> dict[str, Any]:
    """Validate a wrapper prompt request (prompt, mode create/edit, platform android/pc/horizon, provider/model, artwork_id, quick_tools) and return the bounded step list against the localhost MCP: manual-save reimport, async AI job, preview, version record, continue loop. Does not touch GIMP."""
    try:
        return _ok(build_wrapper_plan(request))
    except WrapperError as exc:
        return {'ok': False, 'error': {'code': 'INVALID_WRAPPER_REQUEST', 'message': str(exc), 'recoverable': True}}


@mcp.tool()
def wrapper_artwork_create(artwork_id: str, title: str) -> dict[str, Any]:
    """Create a wrapper artwork (slug id) whose AI/manual/quick versions are tracked with content hashes."""
    try:
        return _ok(wrapper_store.create(artwork_id, title).as_dict())
    except WrapperError as exc:
        return {'ok': False, 'error': {'code': 'INVALID_WRAPPER_REQUEST', 'message': str(exc), 'recoverable': True}}


@mcp.tool()
def wrapper_artwork_status(artwork_id: str) -> dict[str, Any]:
    """Return a wrapper artwork with its full AI/manual/quick version history and current version."""
    try:
        return _ok(wrapper_store.get(artwork_id).as_dict())
    except WrapperError as exc:
        return {'ok': False, 'error': {'code': 'WRAPPER_NOT_FOUND', 'message': str(exc), 'recoverable': True}}


@mcp.tool()
def wrapper_artwork_list() -> dict[str, Any]:
    """List wrapper artworks with current version and origin."""
    return _ok(wrapper_store.list())


@mcp.tool()
def wrapper_version_record(artwork_id: str, origin: str, editable_path: str | None = None, preview_path: str | None = None, prompt: str = "", note: str = "") -> dict[str, Any]:
    """Record a new artwork version (origin ai/manual/quick/import) from an XCF and/or preview under the allowed roots, hashed for later manual-save detection."""
    try:
        editable = str(policy.resolve(editable_path, must_exist=True)) if editable_path else None
        preview = str(policy.resolve(preview_path, must_exist=True)) if preview_path else None
        version = wrapper_store.record_version(artwork_id, origin=origin, editable_path=editable, preview_path=preview, prompt=prompt, note=note)
        return _ok(asdict(version))
    except WrapperError as exc:
        return {'ok': False, 'error': {'code': 'INVALID_WRAPPER_REQUEST', 'message': str(exc), 'recoverable': True}}
    except GimpMcpError as exc:
        return exc.as_dict()


@mcp.tool()
def wrapper_preview_get(artwork_id: str, version: int | None = None) -> dict[str, Any]:
    """Download the recorded preview (PNG/JPG/WebP, max 1 MiB) of an artwork version as base64 for the wrapper app. Only the preview path stored for that version is read, re-validated by extension, size and image magic bytes; no caller-named file paths."""
    try:
        return _ok(wrapper_store.preview(artwork_id, version))
    except WrapperError as exc:
        return {'ok': False, 'error': {'code': 'INVALID_WRAPPER_REQUEST', 'message': str(exc), 'recoverable': True}}


@mcp.tool()
def wrapper_manual_reimport(artwork_id: str, note: str = "") -> dict[str, Any]:
    """Pick up a manual GIMP save: if the current XCF hash changed, it becomes a new manual version the next AI prompt continues from; unchanged is an honest no-op."""
    try:
        return _ok(wrapper_store.manual_reimport(artwork_id, note=note))
    except WrapperError as exc:
        return {'ok': False, 'error': {'code': 'INVALID_WRAPPER_REQUEST', 'message': str(exc), 'recoverable': True}}


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    from . import __version__
    from .bug_reporter import install as install_bug_reporter
    install_bug_reporter(app="GIMP MCP Server", repo="gimp-mcp", version=__version__, channel="service")
    mcp.run()

if __name__ == '__main__': main()
