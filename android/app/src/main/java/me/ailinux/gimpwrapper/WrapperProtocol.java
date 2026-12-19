package me.ailinux.gimpwrapper;

import java.net.URI;
import java.net.URISyntaxException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * Pure-Java mirror of the wrapper core rules in src/gimp_mcp/wrapper.py.
 *
 * The Android app is a remote control + preview: GIMP renders on the PC
 * host, the MCP server stays on localhost there, and AI commands from the
 * network reach it only through the wrapper (loopback tunnel or an
 * authenticated HTTPS relay). This class validates everything the phone
 * sends before a request is built, so a bad prompt, an unknown quick tool
 * or an unauthenticated network endpoint fails on the device with a clear
 * message instead of reaching the host.
 *
 * No Android imports on purpose: the rules are JVM-unit-testable.
 */
public final class WrapperProtocol {

    public static final int MAX_PROMPT_CHARS = 4000;
    /** Mirror of MAX_PREVIEW_BYTES in wrapper.py (1 MiB image cap). */
    public static final int MAX_PREVIEW_BYTES = 1024 * 1024;
    private static final Set<String> PREVIEW_MIME_TYPES =
            new LinkedHashSet<>(Arrays.asList("image/png", "image/jpeg", "image/webp"));
    public static final String PLATFORM = "android";

    private static final Pattern SLUG = Pattern.compile("^[a-z0-9][a-z0-9-]{0,63}$");
    private static final Set<String> MODES =
            new LinkedHashSet<>(Arrays.asList("create", "edit"));
    private static final Set<String> LOOPBACK_HOSTS =
            new LinkedHashSet<>(Arrays.asList("127.0.0.1", "localhost", "::1"));

    /** One basic media tool shown above the AI prompt. */
    public static final class QuickTool {
        public final String id;
        public final String label;
        public final String category;
        /** Existing semantic MCP tool on the host; never raw Python/shell. */
        public final String tool;
        public final boolean mutating;
        public final boolean needsLayer;

        QuickTool(String id, String label, String category, String tool,
                  boolean mutating, boolean needsLayer) {
            this.id = id;
            this.label = label;
            this.category = category;
            this.tool = tool;
            this.mutating = mutating;
            this.needsLayer = needsLayer;
        }
    }

    // Same registry as QUICK_TOOLS in wrapper.py; keep both in sync.
    private static final List<QuickTool> QUICK_TOOLS = Collections.unmodifiableList(Arrays.asList(
            new QuickTool("crop", "Crop", "canvas", "document_crop", true, false),
            new QuickTool("resize", "Resize image", "canvas", "document_scale", true, false),
            new QuickTool("autocrop", "Autocrop", "canvas", "document_autocrop", true, false),
            new QuickTool("flatten", "Flatten", "canvas", "document_flatten", true, false),
            new QuickTool("rotate-layer", "Rotate layer", "transform", "transform_layer", true, true),
            new QuickTool("move-layer", "Move layer", "transform", "transform_layer", true, true),
            new QuickTool("brightness-contrast", "Brightness / contrast", "color", "filter_apply", true, true),
            new QuickTool("blur", "Blur", "filter", "filter_apply", true, true),
            new QuickTool("sharpen", "Sharpen", "filter", "filter_apply", true, true),
            new QuickTool("add-text", "Add text", "content", "text_create", true, false),
            new QuickTool("add-shape", "Add shape", "content", "shape_create", true, false),
            new QuickTool("preview", "Preview", "output", "preview_render", false, false)
    ));

    private WrapperProtocol() {
    }

    public static List<QuickTool> quickTools() {
        return QUICK_TOOLS;
    }

    public static boolean isQuickToolId(String id) {
        for (QuickTool tool : QUICK_TOOLS) {
            if (tool.id.equals(id)) {
                return true;
            }
        }
        return false;
    }

    public static boolean isLoopbackHost(String host) {
        return host != null && LOOPBACK_HOSTS.contains(host.trim().toLowerCase());
    }

    /**
     * Endpoint rule, mirroring validate_bind on the host: loopback may be
     * plain HTTP (adb reverse / tunnel), anything else must be HTTPS and
     * carry a token. Returns the normalized endpoint or throws with a
     * user-readable reason.
     */
    public static String validateEndpoint(String endpoint, String token) {
        String value = endpoint == null ? "" : endpoint.trim();
        if (value.isEmpty()) {
            throw new IllegalArgumentException("endpoint must not be empty");
        }
        URI uri;
        try {
            uri = new URI(value);
        } catch (URISyntaxException e) {
            throw new IllegalArgumentException("endpoint is not a valid URL: " + value);
        }
        String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase();
        String host = uri.getHost();
        if (host == null || host.isEmpty()) {
            throw new IllegalArgumentException("endpoint needs a host: " + value);
        }
        if (uri.getUserInfo() != null) {
            throw new IllegalArgumentException("endpoint must not contain credentials; use the token field");
        }
        if (isLoopbackHost(host)) {
            if (!scheme.equals("http") && !scheme.equals("https")) {
                throw new IllegalArgumentException("loopback endpoint must be http or https");
            }
            return value;
        }
        if (!scheme.equals("https")) {
            throw new IllegalArgumentException(
                    "non-loopback endpoint must be HTTPS; plain HTTP is loopback-only");
        }
        if (token == null || token.trim().isEmpty()) {
            throw new IllegalArgumentException(
                    "non-loopback endpoint requires a token (authenticated relay)");
        }
        return value;
    }

    /** A validated prompt request, ready to serialize. */
    public static final class PromptRequest {
        public final String prompt;
        public final String mode;
        public final String artworkId; // null in create mode without target
        public final List<String> quickTools;

        PromptRequest(String prompt, String mode, String artworkId, List<String> quickTools) {
            this.prompt = prompt;
            this.mode = mode;
            this.artworkId = artworkId;
            this.quickTools = Collections.unmodifiableList(quickTools);
        }
    }

    /**
     * Mirror of validate_prompt_request for platform=android: prompt
     * required and bounded, mode create|edit, edit needs an artwork slug
     * to continue from, quick tools must come from the registry.
     */
    public static PromptRequest validatePrompt(String prompt, String mode,
                                               String artworkId, List<String> quickTools) {
        String text = prompt == null ? "" : prompt.trim();
        if (text.isEmpty()) {
            throw new IllegalArgumentException("prompt must not be empty");
        }
        if (text.length() > MAX_PROMPT_CHARS) {
            throw new IllegalArgumentException(
                    "prompt exceeds " + MAX_PROMPT_CHARS + " characters");
        }
        String normalizedMode = (mode == null || mode.trim().isEmpty())
                ? "create" : mode.trim().toLowerCase();
        if (!MODES.contains(normalizedMode)) {
            throw new IllegalArgumentException("mode must be one of " + MODES);
        }
        String slug = (artworkId == null || artworkId.trim().isEmpty())
                ? null : artworkId.trim();
        if (slug != null && !SLUG.matcher(slug).matches()) {
            throw new IllegalArgumentException("invalid artwork_id slug: " + slug);
        }
        if (normalizedMode.equals("edit") && slug == null) {
            throw new IllegalArgumentException("edit mode needs an artwork_id to continue from");
        }
        List<String> tools = new ArrayList<>();
        if (quickTools != null) {
            for (String id : quickTools) {
                if (id == null || !isQuickToolId(id)) {
                    throw new IllegalArgumentException("unknown quick tool: " + id);
                }
                if (!tools.contains(id)) {
                    tools.add(id);
                }
            }
        }
        return new PromptRequest(text, normalizedMode, slug, tools);
    }

    /** JSON string escaping (RFC 8259), enough for request building. */
    public static String jsonString(String value) {
        StringBuilder out = new StringBuilder(value.length() + 2);
        out.append('"');
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            switch (c) {
                case '"': out.append("\\\""); break;
                case '\\': out.append("\\\\"); break;
                case '\n': out.append("\\n"); break;
                case '\r': out.append("\\r"); break;
                case '\t': out.append("\\t"); break;
                case '\b': out.append("\\b"); break;
                case '\f': out.append("\\f"); break;
                default:
                    if (c < 0x20) {
                        out.append(String.format("\\u%04x", (int) c));
                    } else {
                        out.append(c);
                    }
            }
        }
        out.append('"');
        return out.toString();
    }

    /** MCP tools/call envelope for wrapper_plan from a validated request. */
    public static String buildWrapperPlanCall(long id, PromptRequest request) {
        StringBuilder args = new StringBuilder();
        args.append("{\"prompt\":").append(jsonString(request.prompt));
        args.append(",\"mode\":").append(jsonString(request.mode));
        args.append(",\"platform\":").append(jsonString(PLATFORM));
        if (request.artworkId != null) {
            args.append(",\"artwork_id\":").append(jsonString(request.artworkId));
        }
        if (!request.quickTools.isEmpty()) {
            args.append(",\"quick_tools\":[");
            for (int i = 0; i < request.quickTools.size(); i++) {
                if (i > 0) {
                    args.append(',');
                }
                args.append(jsonString(request.quickTools.get(i)));
            }
            args.append(']');
        }
        args.append('}');
        // wrapper_plan(request: dict) on the host: nest under "request".
        return buildToolCall(id, "wrapper_plan", "{\"request\":" + args + "}");
    }

    /** MCP tools/call envelope; argumentsJson must already be valid JSON. */
    public static String buildToolCall(long id, String toolName, String argumentsJson) {
        if (toolName == null || toolName.trim().isEmpty()) {
            throw new IllegalArgumentException("tool name must not be empty");
        }
        String args = (argumentsJson == null || argumentsJson.trim().isEmpty())
                ? "{}" : argumentsJson.trim();
        return "{\"jsonrpc\":\"2.0\",\"id\":" + id
                + ",\"method\":\"tools/call\",\"params\":{\"name\":"
                + jsonString(toolName.trim())
                + ",\"arguments\":" + args + "}}";
    }

    /** One bounded preview image downloaded from the host. */
    public static final class PreviewPayload {
        public final int version;
        public final String mimeType;
        public final int sizeBytes;
        public final String dataBase64;

        PreviewPayload(int version, String mimeType, int sizeBytes, String dataBase64) {
            this.version = version;
            this.mimeType = mimeType;
            this.sizeBytes = sizeBytes;
            this.dataBase64 = dataBase64;
        }
    }

    /**
     * Parse a wrapper_preview_get answer. Pure-Java field extraction (no
     * org.json, so it stays JVM-testable); every field is re-validated on
     * the device: known image MIME type, size within the 1 MiB cap, and
     * strict base64 characters only. Anything else is refused, never
     * handed to the bitmap decoder.
     */
    public static PreviewPayload parsePreviewPayload(String body) {
        if (body == null || body.isEmpty()) {
            throw new IllegalArgumentException("empty preview response");
        }
        String mime = extractJsonString(body, "mime_type");
        if (mime == null || !PREVIEW_MIME_TYPES.contains(mime)) {
            throw new IllegalArgumentException("unsupported preview mime type: " + mime);
        }
        long size = extractJsonNumber(body, "size_bytes");
        if (size <= 0 || size > MAX_PREVIEW_BYTES) {
            throw new IllegalArgumentException(
                    "preview size out of bounds: " + size);
        }
        long version = extractJsonNumber(body, "version");
        if (version < 1 || version > Integer.MAX_VALUE) {
            throw new IllegalArgumentException("invalid preview version: " + version);
        }
        String data = extractJsonString(body, "data_base64");
        if (data == null || data.isEmpty()) {
            throw new IllegalArgumentException("preview response carries no image data");
        }
        // Base64 of the capped image, plus padding slack.
        int maxChars = (MAX_PREVIEW_BYTES * 4 / 3) + 8;
        if (data.length() > maxChars) {
            throw new IllegalArgumentException("preview data exceeds the size cap");
        }
        for (int i = 0; i < data.length(); i++) {
            char c = data.charAt(i);
            boolean ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z')
                    || (c >= '0' && c <= '9') || c == '+' || c == '/' || c == '=';
            if (!ok) {
                throw new IllegalArgumentException("preview data is not base64");
            }
        }
        return new PreviewPayload((int) version, mime, (int) size, data);
    }

    private static String extractJsonString(String body, String key) {
        String needle = "\"" + key + "\"";
        int at = body.indexOf(needle);
        if (at < 0) {
            return null;
        }
        int colon = body.indexOf(':', at + needle.length());
        if (colon < 0) {
            return null;
        }
        int start = colon + 1;
        while (start < body.length() && Character.isWhitespace(body.charAt(start))) {
            start++;
        }
        if (start >= body.length() || body.charAt(start) != '"') {
            return null;
        }
        StringBuilder out = new StringBuilder();
        for (int i = start + 1; i < body.length(); i++) {
            char c = body.charAt(i);
            if (c == '\\' && i + 1 < body.length()) {
                out.append(body.charAt(++i));
            } else if (c == '"') {
                return out.toString();
            } else {
                out.append(c);
            }
        }
        return null;
    }

    private static long extractJsonNumber(String body, String key) {
        String needle = "\"" + key + "\"";
        int at = body.indexOf(needle);
        if (at < 0) {
            return -1;
        }
        int colon = body.indexOf(':', at + needle.length());
        if (colon < 0) {
            return -1;
        }
        int start = colon + 1;
        while (start < body.length() && Character.isWhitespace(body.charAt(start))) {
            start++;
        }
        int end = start;
        while (end < body.length() && Character.isDigit(body.charAt(end))) {
            end++;
        }
        if (end == start) {
            return -1;
        }
        try {
            return Long.parseLong(body.substring(start, end));
        } catch (NumberFormatException e) {
            return -1;
        }
    }

    /**
     * Render jobs on the host can outlive a synchronous MCP timeout
     * (Poster Factory measured ~155 s per format), so the client polls.
     * Delay before poll attempt n (0-based): 2 s doubling, capped at 15 s.
     */
    public static long pollDelayMillis(int attempt) {
        if (attempt < 0) {
            throw new IllegalArgumentException("attempt must not be negative");
        }
        long delay = 2000L << Math.min(attempt, 3);
        return Math.min(delay, 15000L);
    }

    /** Terminal job states the poller stops on; anything else keeps polling. */
    public static boolean isTerminalJobState(String state) {
        if (state == null) {
            return false;
        }
        switch (state.trim().toLowerCase()) {
            case "completed":
            case "succeeded":
            case "failed":
            case "error":
            case "cancelled":
            case "stalled":
                return true;
            default:
                return false;
        }
    }

    /** Paused work needs an explicit resume/start; do not poll it forever. */
    public static boolean isPausedJobState(String state) {
        return state != null && state.trim().equalsIgnoreCase("paused");
    }

    /** Sanitized async-job status shown by the Android remote. */
    public static final class JobSnapshot {
        public final String jobId;
        public final String status;
        public final double progress;
        public final long currentStep;
        public final long totalSteps;
        public final long queuePosition; // -1 when not queued/unknown
        public final String error;

        JobSnapshot(String jobId, String status, double progress,
                    long currentStep, long totalSteps, long queuePosition,
                    String error) {
            this.jobId = jobId;
            this.status = status;
            this.progress = progress;
            this.currentStep = currentStep;
            this.totalSteps = totalSteps;
            this.queuePosition = queuePosition;
            this.error = error;
        }

        public boolean terminal() {
            return isTerminalJobState(status);
        }

        public boolean paused() {
            return isPausedJobState(status);
        }
    }

    /**
     * Parse an artwork_job_create/start/status/result answer. The host
     * already strips paths/secrets; the phone still validates the fields
     * it displays and never treats a missing status as success.
     */
    public static JobSnapshot parseJobSnapshot(String body) {
        if (body == null || body.isEmpty()) {
            throw new IllegalArgumentException("empty job response");
        }
        String jobId = extractJsonString(body, "job_id");
        String status = extractJsonString(body, "status");
        if (jobId == null || jobId.trim().isEmpty()) {
            throw new IllegalArgumentException("job response carries no job_id");
        }
        if (status == null || status.trim().isEmpty()) {
            throw new IllegalArgumentException("job response carries no status");
        }
        double progress = extractJsonDouble(body, "progress");
        if (Double.isNaN(progress) || progress < 0.0 || progress > 100.0) {
            progress = 0.0;
        }
        long current = Math.max(0L, extractJsonNumber(body, "current_step"));
        long total = Math.max(0L, extractJsonNumber(body, "total_steps"));
        long queuePosition = extractJsonNumber(body, "queue_position");
        String error = extractJsonString(body, "error");
        return new JobSnapshot(jobId.trim(), status.trim().toLowerCase(),
                progress, current, total, queuePosition, error);
    }

    private static double extractJsonDouble(String body, String key) {
        String needle = "\"" + key + "\"";
        int at = body.indexOf(needle);
        if (at < 0) {
            return Double.NaN;
        }
        int colon = body.indexOf(':', at + needle.length());
        if (colon < 0) {
            return Double.NaN;
        }
        int start = colon + 1;
        while (start < body.length() && Character.isWhitespace(body.charAt(start))) {
            start++;
        }
        int end = start;
        while (end < body.length()) {
            char c = body.charAt(end);
            if (Character.isDigit(c) || c == '.' || c == '-' || c == '+'
                    || c == 'e' || c == 'E') {
                end++;
            } else {
                break;
            }
        }
        if (end == start) {
            return Double.NaN;
        }
        try {
            return Double.parseDouble(body.substring(start, end));
        } catch (NumberFormatException e) {
            return Double.NaN;
        }
    }
}
