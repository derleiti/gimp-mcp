# GIMP Wrapper — Android prototype

Android-first slice of the wrapper idea (Markus, 2026-12-18): GIMP + MCP
in one wrapper, known AI models connect, images are created by prompting,
a finished image can be edited further by the AI *and* manually (open in
GIMP, edit, save, continue with the AI from the changed save), and basic
media tools sit **above** the AI prompt. The MCP server runs on localhost
on the PC host; AI commands from the network go through the complete
wrapper.

## What this slice is

- Native Android app (`me.ailinux.gimpwrapper`), Java, framework-only UI
  (no AndroidX), minSdk 26 / targetSdk 35.
- Quick-tool bar above the prompt, mirroring the 12-tool registry in
  `src/gimp_mcp/wrapper.py` (same ids, same semantic MCP tools, no raw
  Python/shell/PDB).
- Prompt validation on-device mirroring the host rules: bounded prompt,
  `create|edit`, edit needs an artwork slug, unknown quick tools rejected.
- Endpoint rule mirroring `validate_bind`: plain HTTP only to loopback
  (adb reverse / SSH tunnel), any other endpoint must be HTTPS **and**
  carry a token. The token goes in the `Authorization` header, never in
  a URL or a log. Cleartext is also blocked at OS level except loopback
  (`res/xml/network_security_config.xml`).
- Sends `wrapper_plan`, `wrapper_quick_tools` and
  `wrapper_manual_reimport` MCP `tools/call` requests and shows the host
  answer verbatim. **Load preview** downloads the recorded preview of an
  artwork version via `wrapper_preview_get` (bounded base64, max 1 MiB
  PNG/JPG/WebP, only the stored preview path is read on the host),
  re-validates MIME type/size/base64 on-device, checks decoded size and
  dimensions, and shows the bitmap.
- **Start async job** creates an artwork job with `start=true` and a
  client request id, then polls `job_status` with backoff and fetches
  `job_result` at a terminal state. Job ID, status, progress, step and
  queue position are shown; paused jobs stop polling and ask for an
  explicit host resume/start. Host renders can outlive a synchronous MCP
  timeout (~155 s/format measured for Poster Factory), so the phone never
  blocks on the render itself.
- UI fixes from the Pixel screenshot: status-bar/window insets, visible
  labels instead of truncated hints, quick tools in wrapping rows, and
  weighted full-width action rows (Load preview is no longer squeezed).

## What this slice is not (next slices, honestly)

- No rendering on the phone and no model key in the app. GIMP renders on
  the PC host (`zombie-pc`); the phone is remote control + preview.
- No touch editor, no model picker UI, no release signing yet. A plan
  answer is not a finished image and the UI says so; an async job still
  needs a reachable host/provider/GIMP path, and the preview shows the
  last recorded version, it does not render anything itself.

## Build & test

```sh
cd android
./gradlew :app:testDebugUnitTest :app:assembleDebug
# APK: app/build/outputs/apk/debug/app-debug.apk
```

Versions are pinned to the AILinux build host cache (Gradle 8.14.3,
AGP 8.7.3, JUnit 4.13.2) so it builds offline there; CI resolves the
same versions.
