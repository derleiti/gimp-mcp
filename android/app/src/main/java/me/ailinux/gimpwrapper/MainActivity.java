package me.ailinux.gimpwrapper;

import android.app.Activity;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.os.Bundle;
import android.util.Base64;
import android.text.InputType;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Android-first wrapper prototype (Markus, 2026-12-18).
 *
 * Layout follows the idea literally: basic media quick-tools sit above
 * the AI prompt. The phone is remote control + preview; GIMP renders on
 * the PC host and the MCP server stays on localhost there. This slice
 * validates and sends wrapper_plan / wrapper_quick_tools /
 * wrapper_manual_reimport requests, downloads the recorded preview of an
 * artwork version (wrapper_preview_get, bounded base64) and shows it.
 * Slice 1 adds async artwork jobs: start returns immediately, then the
 * phone polls job status/result with backoff instead of blocking on a
 * render that can outlive the MCP timeout. It does not render locally,
 * does not hold a model key, and does not pretend a plan is an image.
 */
public class MainActivity extends Activity {

    private static final String PREFS = "gimp-wrapper";
    private static final String KEY_ENDPOINT = "endpoint";
    private static final String KEY_TOKEN = "token";
    private static final String KEY_ARTWORK = "artwork_id";
    private static final String KEY_JOB = "job_id";
    // Loopback default: adb reverse / SSH tunnel to the PC host.
    private static final String DEFAULT_ENDPOINT = "http://127.0.0.1:8765/mcp";

    private final WrapperClient client = new WrapperClient();
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final Set<String> selectedQuickTools = new LinkedHashSet<>();

    private EditText endpointField;
    private EditText tokenField;
    private EditText artworkField;
    private EditText promptField;
    private EditText jobField;
    private TextView statusView;
    private TextView previewView;
    private ImageView previewImage;
    private Button modeButton;
    private boolean editMode = false;
    private volatile int pollGeneration = 0;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(16);
        root.setPadding(pad, pad, pad, pad);
        // Pixel screenshot 2026-12-19: title overlapped the status bar.
        root.setOnApplyWindowInsetsListener((view, insets) -> {
            view.setPadding(pad, pad + insets.getSystemWindowInsetTop(),
                    pad, pad + insets.getSystemWindowInsetBottom());
            return insets;
        });

        TextView title = new TextView(this);
        title.setText("GIMP Wrapper — Android prototype");
        title.setTextSize(20);
        root.addView(title);

        TextView subtitle = new TextView(this);
        subtitle.setText("Phone = remote + preview. GIMP renders on the PC host; "
                + "MCP stays on localhost there, AI commands go through the wrapper.");
        root.addView(subtitle);

        root.addView(label("Wrapper endpoint (loopback tunnel or HTTPS relay)"));
        endpointField = field("http://127.0.0.1:8765/mcp",
                prefs.getString(KEY_ENDPOINT, DEFAULT_ENDPOINT), false);
        root.addView(endpointField);
        root.addView(label("Token (required for non-loopback, never logged)"));
        tokenField = field("Token", prefs.getString(KEY_TOKEN, ""), true);
        root.addView(tokenField);
        root.addView(label("Artwork slug (needed for edit mode / preview)"));
        artworkField = field("artwork-slug",
                prefs.getString(KEY_ARTWORK, ""), false);
        root.addView(artworkField);
        root.addView(label("Async job ID (filled by Start async job)"));
        jobField = field("job id", prefs.getString(KEY_JOB, ""), false);
        root.addView(jobField);

        previewView = new TextView(this);
        previewView.setText("[ preview: no artwork loaded yet ]");
        previewView.setMinHeight(dp(160));
        previewView.setGravity(android.view.Gravity.CENTER);
        root.addView(previewView);
        previewImage = new ImageView(this);
        previewImage.setAdjustViewBounds(true);
        previewImage.setMaxHeight(dp(360));
        previewImage.setContentDescription("Artwork preview from the PC host");
        root.addView(previewImage);

        // Basic media tools above the AI prompt (the core of the idea).
        TextView quickLabel = new TextView(this);
        quickLabel.setText("Quick tools (tap to include in the next request):");
        root.addView(quickLabel);
        // Two wrapping rows instead of one row running off the right edge.
        List<WrapperProtocol.QuickTool> tools = WrapperProtocol.quickTools();
        for (int rowStart = 0; rowStart < tools.size(); rowStart += 3) {
            LinearLayout row = new LinearLayout(this);
            row.setOrientation(LinearLayout.HORIZONTAL);
            for (int i = rowStart; i < Math.min(rowStart + 3, tools.size()); i++) {
                WrapperProtocol.QuickTool tool = tools.get(i);
                Button button = weightedButton(tool.label);
                button.setTextSize(12);
                button.setOnClickListener(v -> toggleQuickTool(tool, button));
                row.addView(button);
            }
            root.addView(row);
        }

        root.addView(label("AI prompt — create or edit the artwork"));
        promptField = field("a bear with honey", "", false);
        promptField.setMinLines(3);
        root.addView(promptField);

        LinearLayout actions = new LinearLayout(this);
        actions.setOrientation(LinearLayout.HORIZONTAL);
        modeButton = weightedButton("Mode: create");
        modeButton.setOnClickListener(v -> {
            editMode = !editMode;
            modeButton.setText(editMode ? "Mode: edit" : "Mode: create");
        });
        actions.addView(modeButton);

        Button send = weightedButton("Send plan request");
        send.setOnClickListener(v -> sendPlan());
        actions.addView(send);
        root.addView(actions);

        LinearLayout jobActions = new LinearLayout(this);
        jobActions.setOrientation(LinearLayout.HORIZONTAL);
        Button startJob = weightedButton("Start async job");
        startJob.setOnClickListener(v -> startAsyncJob());
        jobActions.addView(startJob);
        Button pollJob = weightedButton("Poll job");
        pollJob.setOnClickListener(v -> pollJobFromField());
        jobActions.addView(pollJob);
        root.addView(jobActions);

        LinearLayout secondary = new LinearLayout(this);
        secondary.setOrientation(LinearLayout.HORIZONTAL);
        Button quickTools = weightedButton("Host quick tools");
        quickTools.setOnClickListener(v -> callSimple("wrapper_quick_tools", "{}"));
        secondary.addView(quickTools);

        Button reimport = weightedButton("Manual reimport");
        reimport.setOnClickListener(v -> manualReimport());
        secondary.addView(reimport);

        root.addView(secondary);
        LinearLayout previewRow = new LinearLayout(this);
        previewRow.setOrientation(LinearLayout.HORIZONTAL);
        Button loadPreview = weightedButton("Load preview");
        loadPreview.setOnClickListener(v -> loadPreview());
        previewRow.addView(loadPreview);
        root.addView(previewRow);

        statusView = new TextView(this);
        statusView.setText("Ready. Nothing sent yet.");
        statusView.setTextIsSelectable(true);
        root.addView(statusView);

        ScrollView scroll = new ScrollView(this);
        scroll.addView(root);
        setContentView(scroll);
    }

    @Override
    protected void onDestroy() {
        pollGeneration++;
        worker.shutdownNow();
        super.onDestroy();
    }

    private EditText field(String hint, String value, boolean password) {
        EditText edit = new EditText(this);
        edit.setHint(hint);
        edit.setText(value);
        if (password) {
            edit.setInputType(InputType.TYPE_CLASS_TEXT
                    | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        }
        return edit;
    }

    private TextView label(String text) {
        TextView view = new TextView(this);
        view.setText(text);
        view.setTextSize(13);
        view.setPadding(0, dp(10), 0, dp(2));
        return view;
    }

    private Button weightedButton(String text) {
        Button button = new Button(this);
        button.setText(text);
        button.setMinHeight(dp(48));
        button.setLayoutParams(new LinearLayout.LayoutParams(
                0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
        return button;
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private void toggleQuickTool(WrapperProtocol.QuickTool tool, Button button) {
        if (selectedQuickTools.contains(tool.id)) {
            selectedQuickTools.remove(tool.id);
            button.setText(tool.label);
        } else {
            selectedQuickTools.add(tool.id);
            button.setText("✓ " + tool.label);
        }
        setStatus("Selected quick tools: " + selectedQuickTools);
    }

    private void savePrefs() {
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                .putString(KEY_ENDPOINT, endpointField.getText().toString().trim())
                .putString(KEY_TOKEN, tokenField.getText().toString())
                .putString(KEY_ARTWORK, artworkField.getText().toString().trim())
                .putString(KEY_JOB, jobField.getText().toString().trim())
                .apply();
    }

    private void sendPlan() {
        final String endpoint = endpointField.getText().toString();
        final String token = tokenField.getText().toString();
        final WrapperProtocol.PromptRequest request;
        try {
            WrapperProtocol.validateEndpoint(endpoint, token);
            List<String> tools = new ArrayList<>(selectedQuickTools);
            request = WrapperProtocol.validatePrompt(
                    promptField.getText().toString(),
                    editMode ? "edit" : "create",
                    artworkField.getText().toString(),
                    tools);
        } catch (IllegalArgumentException e) {
            setStatus("Not sent: " + e.getMessage());
            return;
        }
        savePrefs();
        setStatus("Sending wrapper_plan (" + request.mode + ", platform=android)…");
        worker.execute(() -> {
            try {
                WrapperClient.Result result = client.wrapperPlan(endpoint, token, request);
                showResult("wrapper_plan", result);
            } catch (Exception e) {
                showError(e);
            }
        });
    }

    private void startAsyncJob() {
        final String endpoint = endpointField.getText().toString();
        final String token = tokenField.getText().toString();
        final WrapperProtocol.PromptRequest request;
        try {
            WrapperProtocol.validateEndpoint(endpoint, token);
            request = WrapperProtocol.validatePrompt(
                    promptField.getText().toString(), "create", null,
                    new ArrayList<>(selectedQuickTools));
        } catch (IllegalArgumentException e) {
            setStatus("Not sent: " + e.getMessage());
            return;
        }
        savePrefs();
        String requestId = "android-" + System.currentTimeMillis();
        String args = "{\"prompt\":" + WrapperProtocol.jsonString(request.prompt)
                + ",\"provider\":\"triforce\",\"model\":\"\",\"mode\":\"auto\""
                + ",\"client_request_id\":" + WrapperProtocol.jsonString(requestId)
                + ",\"start\":true}";
        setStatus("Starting async artwork job (returns immediately, then polling)…");
        worker.execute(() -> {
            try {
                WrapperClient.Result result =
                        client.callTool(endpoint, token, "artwork_job_create", args);
                if (!showJobSnapshot("artwork_job_create", result)) {
                    return;
                }
                WrapperProtocol.JobSnapshot snapshot =
                        WrapperProtocol.parseJobSnapshot(result.body);
                if (!snapshot.terminal() && !snapshot.paused()) {
                    pollJob(endpoint, token, snapshot.jobId, ++pollGeneration);
                }
            } catch (Exception e) {
                showError(e);
            }
        });
    }

    private void pollJobFromField() {
        String jobId = jobField.getText().toString().trim();
        if (jobId.isEmpty()) {
            setStatus("Not sent: polling needs a job ID.");
            return;
        }
        final String endpoint = endpointField.getText().toString();
        final String token = tokenField.getText().toString();
        try {
            WrapperProtocol.validateEndpoint(endpoint, token);
        } catch (IllegalArgumentException e) {
            setStatus("Not sent: " + e.getMessage());
            return;
        }
        savePrefs();
        int generation = ++pollGeneration;
        worker.execute(() -> pollJob(endpoint, token, jobId, generation));
    }

    private void pollJob(String endpoint, String token, String jobId,
                         int generation) {
        String args = "{\"job_id\":" + WrapperProtocol.jsonString(jobId) + "}";
        for (int attempt = 0; attempt < 120; attempt++) {
            if (generation != pollGeneration || Thread.currentThread().isInterrupted()) {
                return;
            }
            try {
                WrapperClient.Result result =
                        client.callTool(endpoint, token, "job_status", args);
                if (!showJobSnapshot("job_status", result)) {
                    return;
                }
                WrapperProtocol.JobSnapshot snapshot =
                        WrapperProtocol.parseJobSnapshot(result.body);
                if (snapshot.terminal()) {
                    WrapperClient.Result finalResult =
                            client.callTool(endpoint, token, "job_result", args);
                    showJobSnapshot("job_result", finalResult);
                    return;
                }
                if (snapshot.paused()) {
                    runOnUiThread(() -> setStatus("Job " + snapshot.jobId
                            + " is paused and needs an explicit resume/start on the host."));
                    return;
                }
                Thread.sleep(WrapperProtocol.pollDelayMillis(attempt));
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                return;
            } catch (Exception e) {
                showError(e);
                return;
            }
        }
        runOnUiThread(() -> setStatus("Polling stopped after the safety limit; "
                + "the host job may still run. Tap Poll job to continue."));
    }

    private boolean showJobSnapshot(String toolName, WrapperClient.Result result) {
        if (result.httpStatus < 200 || result.httpStatus >= 300
                || result.isToolError()) {
            showResult(toolName, result);
            return false;
        }
        try {
            WrapperProtocol.JobSnapshot snapshot =
                    WrapperProtocol.parseJobSnapshot(result.body);
            runOnUiThread(() -> {
                jobField.setText(snapshot.jobId);
                savePrefs();
                String queue = snapshot.queuePosition >= 0
                        ? " · queue " + snapshot.queuePosition : "";
                String steps = snapshot.totalSteps > 0
                        ? " · step " + snapshot.currentStep + "/" + snapshot.totalSteps : "";
                String error = snapshot.error == null || snapshot.error.isEmpty()
                        ? "" : "\nError: " + snapshot.error;
                setStatus(toolName + " → job " + snapshot.jobId + " · "
                        + snapshot.status + " · "
                        + String.format(java.util.Locale.US, "%.0f%%", snapshot.progress)
                        + steps + queue + error);
                previewView.setText(snapshot.terminal()
                        ? "[ job " + snapshot.status + " — Load preview when a version exists ]"
                        : "[ job " + snapshot.status + " — polling host status ]");
            });
            return true;
        } catch (IllegalArgumentException e) {
            runOnUiThread(() -> setStatus(toolName
                    + " answered, but the job status was refused: " + e.getMessage()));
            return false;
        }
    }

    private void manualReimport() {
        String artwork = artworkField.getText().toString().trim();
        if (artwork.isEmpty()) {
            setStatus("Not sent: manual reimport needs an artwork slug.");
            return;
        }
        String args = "{\"artwork_id\":" + WrapperProtocol.jsonString(artwork)
                + ",\"note\":\"manual GIMP save reimported from Android\"}";
        callSimple("wrapper_manual_reimport", args);
    }

    private void loadPreview() {
        String artwork = artworkField.getText().toString().trim();
        if (artwork.isEmpty()) {
            setStatus("Not sent: preview download needs an artwork slug.");
            return;
        }
        final String endpoint = endpointField.getText().toString();
        final String token = tokenField.getText().toString();
        try {
            WrapperProtocol.validateEndpoint(endpoint, token);
        } catch (IllegalArgumentException e) {
            setStatus("Not sent: " + e.getMessage());
            return;
        }
        savePrefs();
        setStatus("Downloading preview for " + artwork + "…");
        String args = "{\"artwork_id\":" + WrapperProtocol.jsonString(artwork) + "}";
        worker.execute(() -> {
            try {
                WrapperClient.Result result =
                        client.callTool(endpoint, token, "wrapper_preview_get", args);
                showPreview(result);
            } catch (Exception e) {
                showError(e);
            }
        });
    }

    private void showPreview(WrapperClient.Result result) {
        // Never dump base64 into the status text; parse, validate, decode.
        try {
            if (result.httpStatus < 200 || result.httpStatus >= 300
                    || result.isToolError()) {
                runOnUiThread(() -> setStatus("wrapper_preview_get → HTTP "
                        + result.httpStatus
                        + (result.isToolError() ? " (tool error)" : "")
                        + "\nNo preview loaded; check the artwork slug and "
                        + "that a version with a preview was recorded."));
                return;
            }
            WrapperProtocol.PreviewPayload payload =
                    WrapperProtocol.parsePreviewPayload(result.body);
            byte[] bytes = Base64.decode(payload.dataBase64, Base64.DEFAULT);
            if (bytes.length != payload.sizeBytes) {
                throw new IllegalArgumentException(
                        "preview size mismatch: host said " + payload.sizeBytes
                        + " bytes, decoded " + bytes.length);
            }
            BitmapFactory.Options bounds = new BitmapFactory.Options();
            bounds.inJustDecodeBounds = true;
            BitmapFactory.decodeByteArray(bytes, 0, bytes.length, bounds);
            if (bounds.outWidth <= 0 || bounds.outHeight <= 0
                    || bounds.outWidth > 8192 || bounds.outHeight > 8192) {
                throw new IllegalArgumentException(
                        "preview dimensions out of bounds: "
                        + bounds.outWidth + "x" + bounds.outHeight);
            }
            BitmapFactory.Options options = new BitmapFactory.Options();
            options.inSampleSize = 1;
            while (bounds.outWidth / options.inSampleSize > 2048
                    || bounds.outHeight / options.inSampleSize > 2048) {
                options.inSampleSize *= 2;
            }
            Bitmap bitmap = BitmapFactory.decodeByteArray(
                    bytes, 0, bytes.length, options);
            if (bitmap == null) {
                throw new IllegalArgumentException("preview image could not be decoded");
            }
            runOnUiThread(() -> {
                previewImage.setImageBitmap(bitmap);
                previewView.setText("[ preview v" + payload.version + " · "
                        + payload.mimeType + " · " + payload.sizeBytes
                        + " bytes · " + bounds.outWidth + "x" + bounds.outHeight + " ]");
                setStatus("Preview loaded from host (version " + payload.version
                        + "). Edit further by AI prompt, quick tools, or "
                        + "manually in GIMP on the PC host.");
            });
        } catch (IllegalArgumentException e) {
            runOnUiThread(() -> setStatus("Preview refused: " + e.getMessage()));
        }
    }

    private void callSimple(String toolName, String argumentsJson) {
        final String endpoint = endpointField.getText().toString();
        final String token = tokenField.getText().toString();
        try {
            WrapperProtocol.validateEndpoint(endpoint, token);
        } catch (IllegalArgumentException e) {
            setStatus("Not sent: " + e.getMessage());
            return;
        }
        savePrefs();
        setStatus("Calling " + toolName + "…");
        worker.execute(() -> {
            try {
                WrapperClient.Result result =
                        client.callTool(endpoint, token, toolName, argumentsJson);
                showResult(toolName, result);
            } catch (Exception e) {
                showError(e);
            }
        });
    }

    private void showResult(String toolName, WrapperClient.Result result) {
        runOnUiThread(() -> {
            String body = result.body.length() > 4000
                    ? result.body.substring(0, 4000) + "…" : result.body;
            setStatus(toolName + " → HTTP " + result.httpStatus
                    + (result.isToolError() ? " (tool error)" : "") + "\n" + body);
            if (result.httpStatus >= 200 && result.httpStatus < 300
                    && !result.isToolError()) {
                previewView.setText("[ host answered — Load preview shows the recorded image ]");
            }
        });
    }

    private void showError(Exception e) {
        runOnUiThread(() -> {
            setStatus("Failed: " + e.getClass().getSimpleName() + ": " + e.getMessage()
                    + "\nCheck the tunnel/relay and that the wrapper MCP runs on the PC host.");
            Toast.makeText(this, "Wrapper request failed", Toast.LENGTH_SHORT).show();
        });
    }

    private void setStatus(String text) {
        statusView.setText(text);
    }
}
