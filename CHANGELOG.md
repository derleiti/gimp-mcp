# Changelog

## Unreleased

### Async jobs + Android UI fixes (Slice 1)
- Added a bounded single-worker background job runner: `artwork_job_start`
  / `job_start` queue artwork and Poster Factory jobs and return
  immediately; `artwork_job_status` / `job_status` poll persistent state,
  queue position and progress; `artwork_job_result` / `job_result` return
  the terminal sanitized result. Duplicate starts and
  `client_request_id` create retries are idempotent, queue-full is a
  structured recoverable error, queued cancellation never executes, and
  restart recovery parks non-terminal work as paused instead of silently
  rerunning it.
- Added `poster_factory_job_create`: recipe validation and the
  existing-output refusal happen before queueing; the render then runs as
  a persistent poster job with filename/hash/size result evidence.
  Synchronous `artwork_job_run` / `poster_factory_create` remain as
  explicitly labelled legacy tools. Public job views strip host paths,
  payloads and secrets.
- Android: **Start async job** + **Poll job** with backoff, job ID/status/
  progress/queue display and lifecycle cancellation; fixed the Pixel UI
  defects from 2026-12-19 (status-bar inset, visible field labels,
  quick tools in wrapping rows, weighted action buttons so Load preview
  is no longer squeezed vertically).

### Wrapper preview download (Android + host)
- Added `wrapper_preview_get` MCP tool: returns the recorded preview
  (PNG/JPG/WebP, max 1 MiB) of an artwork version as base64. Only the
  preview path stored for that version is read, re-validated by
  extension, size cap and image magic bytes; no caller-named paths and
  no host path in the answer.
- Android prototype: **Load preview** button downloads that preview,
  re-validates MIME type/size/base64 on-device, checks decoded size and
  dimensions (sampled decode above 2048 px), and shows the bitmap above
  the quick-tool bar. Base64 is never dumped into the status text.
- Unit tests on both sides (Python store + JVM protocol parser).


### Android wrapper prototype (Android first)
- Added native Android prototype under `android/` (`me.ailinux.gimpwrapper`,
  Java, framework-only UI): quick-tool bar above the AI prompt mirroring the
  wrapper-core registry, on-device prompt/endpoint validation (loopback HTTP
  only via tunnel, otherwise HTTPS + token), and `wrapper_plan` /
  `wrapper_quick_tools` / `wrapper_manual_reimport` requests to the PC host.
  Phone is remote control + preview; GIMP renders on the host, no model key
  in the app, preview download and touch editor are follow-up slices.
- JVM unit tests for the mirrored protocol rules and an Android CI workflow
  (unit tests + debug APK artifact).

### Wrapper prototype (AI + manual editing loop)
- Added platform-neutral wrapper core (`wrapper.py`): quick-tool registry
  above the AI prompt (existing semantic tools only), artwork version
  history with content hashes, manual GIMP save reimport by hash, prompt
  request validation and bounded client plan for Android/PC/Horizon.
- Localhost rule encoded: non-loopback binds are refused without explicit
  opt-in and token; remote AI commands go through an authenticated relay.
- New MCP tools: `wrapper_quick_tools`, `wrapper_plan`,
  `wrapper_artwork_create/status/list`, `wrapper_version_record`,
  `wrapper_manual_reimport`.


### Brumo Poster Factory
- Added `poster_factory_plan` and `poster_factory_create` MCP tools: one
  validated recipe deterministically builds feed (1080x1080), story
  (1080x1920) and link (1200x630) posters, each exported as XCF+PNG+JPG
  through the existing semantic tools only.
- Recipe validation rejects unknown/executable fields, unsafe slugs, bad
  colors and low contrast; plans enforce a 64px safe margin, wrapped-text
  fit, preview + vision capture before export, PathPolicy output roots and
  no-overwrite-by-default.
- Fixed README version drift (0.4 -> 0.5, matching package/Changelog).

## 0.5.0 - 2026-09-27

### Complete semantic editing core
- Added canvas resize, full-image scale, crop, autocrop and flatten operations.
- Added layer duplicate, boundary resize, resize-to-canvas, alpha, merge-down and merge-visible operations.
- Expanded layer updates with absolute position, blend mode and alpha-lock controls.
- Expanded selections with ellipse plus replace/add/subtract/intersect and feather/grow/shrink/border/translate operations.
- Added image guides, safe image-as-layer import, text color and editable text updates.
- Kept the semantic MCP surface compact while retaining `pdb_search`, `pdb_describe` and typed `pdb_call` as the expert fallback for the broader installed GIMP PDB.

### Runtime and transport health
- Fixed Studio using a hard-coded `127.0.0.1` MCP URL when the service is bound to a WireGuard/LAN address. Persisted bind/auth settings are now applied before Studio starts jobs.
- Added bind-all endpoint normalization so `0.0.0.0`/`::` resolve to loopback for local Studio clients.
- Repaired the development editable environment so workspace tests import `/home/zombie/workspace/gimp-mcp` rather than the deployed `/home/zombie/gimp-mcp` checkout.
- Synchronized package, MCP server and provider client version metadata.

### Verification
- Added real GIMP 3.2.2 integration coverage for the extended command set and typed enum PDB calls.
- Added endpoint regression tests for WireGuard, bind-all and IPv6 configurations.

## 0.4.1 - 2026-09-11

- Consolidate the current iterative Studio orchestration, live-preview, validation and recovery work for the stack release.
- Keep local desktop integration and lockfile state untouched by the version-only release bump.


## 0.4.0 - 2026-09-11

### Natural-language Studio workflow
- Made natural-language prompting the primary Studio workflow; JSON plans remain an internal execution detail.
- Added strict per-tool argument validation and safe GEGL filter validation before execution.
- Added per-step runtime status (`pending`, `running`, `ok`, `failed`) and visible step errors in Studio.
- Added semantic `shape_create` for filled ellipse/rectangle layers so subjects can be composed from real shapes instead of full rectangular fills.
- Planner now prefers shapes for object parts and explicitly avoids pretending flat fills are photorealistic.
- Verified an end-to-end Brumo bear prompt through Claude -> validated plan -> GIMP shapes -> preview.


### Autonomous runtime debugging and model-tolerance hardening
- Added `scripts/auto-debug` with persistent JSONL diagnostics for tests, providers, previews, exports, live bridge and MCP transport.
- Added rotating GUI exception/runtime logging under `~/.local/state/gimp-mcp/gui.log`.
- Fixed headless GIMP spawning the persistent live plug-in and leaving stale Unix sockets after batch operations.
- Added stale live-socket cleanup for refused connections.
- Expanded `layer_create` to safely accept common model-produced opacity, visibility and blend-mode arguments.
- Normalized transform values supplied as semantic objects (`{x,y}`, `{dx,dy}`, rotate/scale objects) as well as arrays.
- Added regression coverage for batch/live isolation and transform normalization.


### Live preview and export completion
- Live preview rendering is now atomic (`preview.tmp.png` -> `preview.png`) to prevent partial-frame reads.
- Qt preview loading now reads image bytes, validates them, keeps the last complete frame on transient errors, and rescales on window resize.
- Added XCF, PNG and JPG export from the canonical session document in both Studio and Live views.
- Added `export_artwork` MCP tool for explicit XCF/PNG/JPG output.
- Added `ExportService` with suffix normalization and overwrite handling.
- Hardened Qt helper-process shutdown to avoid QProcess teardown races.


### Provider routing hardening
- Reject cross-provider account model IDs before invoking any official CLI.
- Prevent stale asynchronous model catalogues from overwriting the currently selected provider.
- Clear editable model text immediately on provider changes.
- Disable user-configured Codex MCP servers per subprocess while preserving ChatGPT account/model configuration.
- Run Claude planning with an explicit empty strict MCP configuration.

### Native provider independence
- Removed the runtime dependency on AICoder for ChatGPT, Claude, Gemini and Mistral account access.
- Added native official-client status/login/chat routing via Codex CLI, Claude Code, Antigravity and Mistral Vibe.
- ChatGPT model selection now uses Codex app-server `model/list`, so the picker reflects the signed-in account catalog.
- Added a dedicated `gimp_mcp.provider_cli` for robust GUI subprocess calls without generated `python -c` snippets.
- Studio model picker is editable and refreshes per provider.
- TriForce can be configured independently through `GIMP_MCP_TRIFORCE_TOKEN`.

### Runtime hardening follow-up
- Fixed project-Python/uv path inconsistencies in the Control Center launcher and server startup.
- Provider status checks no longer block the GUI event loop.
- Added stale live-socket detection and safer PID validation.
- Enforced Auto/Live/Batch execution mode in Studio jobs.
- Undo/redo now resynchronizes the visible GIMP document; stale redo snapshots are removed after new edits.
- Fixed JSON boolean/null handling in filter parameters.
- Added safe `layer_fill` and runtime layer references (`$background_layer_id`, `$last_layer_id`).
- Prevented automatic replay of already-started plans after a tool failure.
- Added regression tests and a real ChatGPT -> plan -> GIMP -> preview smoke test.


### Added
- GIMP MCP Studio main workflow with prompt, provider/model, mode, run/pause/stop, undo/redo, follow-up and Make it Cooler controls.
- Persistent ArtworkJob / JobManager state with recovery after application restart.
- Safe PromptRunner translating model output into a strict semantic GIMP allowlist; no model Python or shell execution.
- Bounded repair attempts for malformed plans and failed semantic tool calls.
- Automatic preview checkpoints during artwork jobs.
- MCP artwork job lifecycle, follow-up and Make it Cooler tools.
- Direct persistent GIMP operations for layer rename/visibility/opacity and translation, with XCF synchronization and batch fallback.
- PyQt6 as an explicit project dependency.

### Security
- Model plans are rejected when they request unknown tools or executable code/shell fields.
- Persistent bridge remains a local Unix socket and accepts only structured whitelisted commands.
- Batch isolation remains the fallback whenever direct live editing is unavailable or fails.

### Known limitation
- The updated persistent GIMP plug-in is loaded by GIMP only after the application is restarted. Existing open work is therefore not force-restarted by setup/update logic.
