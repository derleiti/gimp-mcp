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
import android.widget.HorizontalScrollView;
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
 * It does not render, does not hold a model key, and does not pretend a
 * plan is a finished image: the async render job is the next slice.
 */
public class MainActivity extends Activity {

    private static final String PREFS = "gimp-wrapper";
    private static final String KEY_ENDPOINT = "endpoint";
    private static final String KEY_TOKEN = "token";
    private static final String KEY_ARTWORK = "artwork_id";
    // Loopback default: adb reverse / SSH tunnel to the PC host.
    private static final String DEFAULT_ENDPOINT = "http://127.0.0.1:8765/mcp";

    private final WrapperClient client = new WrapperClient();
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final Set<String> selectedQuickTools = new LinkedHashSet<>();

    private EditText endpointField;
    private EditText tokenField;
    private EditText artworkField;
    private EditText promptField;
    private TextView statusView;
    private TextView previewView;
    private ImageView previewImage;
    private Button modeButton;
    private boolean editMode = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(16);
        root.setPadding(pad, pad, pad, pad);

        TextView title = new TextView(this);
        title.setText("GIMP Wrapper — Android prototype");
        title.setTextSize(20);
        root.addView(title);

        TextView subtitle = new TextView(this);
        subtitle.setText("Phone = remote + preview. GIMP renders on the PC host; "
                + "MCP stays on localhost there, AI commands go through the wrapper.");
        root.addView(subtitle);

        endpointField = field("Wrapper endpoint (loopback tunnel or HTTPS relay)",
                prefs.getString(KEY_ENDPOINT, DEFAULT_ENDPOINT), false);
        root.addView(endpointField);
        tokenField = field("Token (required for non-loopback, never logged)",
                prefs.getString(KEY_TOKEN, ""), true);
        root.addView(tokenField);
        artworkField = field("Artwork slug (needed for edit mode)",
                prefs.getString(KEY_ARTWORK, ""), false);
        root.addView(artworkField);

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
        HorizontalScrollView quickScroll = new HorizontalScrollView(this);
        LinearLayout quickBar = new LinearLayout(this);
        quickBar.setOrientation(LinearLayout.HORIZONTAL);
        for (WrapperProtocol.QuickTool tool : WrapperProtocol.quickTools()) {
            Button button = new Button(this);
            button.setText(tool.label);
            button.setOnClickListener(v -> toggleQuickTool(tool, button));
            quickBar.addView(button);
        }
        quickScroll.addView(quickBar);
        root.addView(quickScroll);

        promptField = field("AI prompt — create or edit the artwork", "", false);
        promptField.setMinLines(3);
        root.addView(promptField);

        LinearLayout actions = new LinearLayout(this);
        actions.setOrientation(LinearLayout.HORIZONTAL);
        modeButton = new Button(this);
        modeButton.setText("Mode: create");
        modeButton.setOnClickListener(v -> {
            editMode = !editMode;
            modeButton.setText(editMode ? "Mode: edit" : "Mode: create");
        });
        actions.addView(modeButton);

        Button send = new Button(this);
        send.setText("Send plan request");
        send.setOnClickListener(v -> sendPlan());
        actions.addView(send);
        root.addView(actions);

        LinearLayout secondary = new LinearLayout(this);
        secondary.setOrientation(LinearLayout.HORIZONTAL);
        Button quickTools = new Button(this);
        quickTools.setText("Host quick tools");
        quickTools.setOnClickListener(v -> callSimple("wrapper_quick_tools", "{}"));
        secondary.addView(quickTools);

        Button reimport = new Button(this);
        reimport.setText("Manual save reimport");
        reimport.setOnClickListener(v -> manualReimport());
        secondary.addView(reimport);

        Button loadPreview = new Button(this);
        loadPreview.setText("Load preview");
        loadPreview.setOnClickListener(v -> loadPreview());
        secondary.addView(loadPreview);
        root.addView(secondary);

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
