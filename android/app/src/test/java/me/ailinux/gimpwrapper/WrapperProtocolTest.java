package me.ailinux.gimpwrapper;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import java.util.Arrays;
import java.util.Collections;
import java.util.List;

import org.junit.Test;

/** Mirror-rule tests: same invariants as tests/unit/test_wrapper.py. */
public class WrapperProtocolTest {

    @Test
    public void quickToolRegistryMatchesWrapperCore() {
        List<WrapperProtocol.QuickTool> tools = WrapperProtocol.quickTools();
        assertEquals(12, tools.size());
        assertTrue(WrapperProtocol.isQuickToolId("crop"));
        assertTrue(WrapperProtocol.isQuickToolId("preview"));
        assertFalse(WrapperProtocol.isQuickToolId("raw-python"));
        assertFalse(WrapperProtocol.isQuickToolId("shell"));
        for (WrapperProtocol.QuickTool tool : tools) {
            assertFalse(tool.tool.isEmpty());
            assertFalse(tool.tool.contains("python"));
        }
    }

    @Test
    public void loopbackHttpEndpointAllowedWithoutToken() {
        assertEquals("http://127.0.0.1:8765/mcp",
                WrapperProtocol.validateEndpoint("http://127.0.0.1:8765/mcp", ""));
        assertEquals("http://localhost:8765/mcp",
                WrapperProtocol.validateEndpoint(" http://localhost:8765/mcp ", null));
    }

    @Test
    public void remoteEndpointNeedsHttpsAndToken() {
        expectInvalid(() -> WrapperProtocol.validateEndpoint("http://example.com/mcp", "secret"));
        expectInvalid(() -> WrapperProtocol.validateEndpoint("https://example.com/mcp", ""));
        expectInvalid(() -> WrapperProtocol.validateEndpoint("https://example.com/mcp", null));
        assertEquals("https://relay.example.com/mcp",
                WrapperProtocol.validateEndpoint("https://relay.example.com/mcp", "secret"));
    }

    @Test
    public void endpointRejectsCredentialsAndGarbage() {
        expectInvalid(() -> WrapperProtocol.validateEndpoint("", "x"));
        expectInvalid(() -> WrapperProtocol.validateEndpoint("not a url", "x"));
        expectInvalid(() -> WrapperProtocol.validateEndpoint("https://user:pass@example.com/mcp", "x"));
        expectInvalid(() -> WrapperProtocol.validateEndpoint("ftp://127.0.0.1/mcp", ""));
    }

    @Test
    public void promptValidationMirrorsHostRules() {
        WrapperProtocol.PromptRequest ok = WrapperProtocol.validatePrompt(
                "  a bear with honey  ", "create", null, Arrays.asList("crop", "crop", "blur"));
        assertEquals("a bear with honey", ok.prompt);
        assertEquals("create", ok.mode);
        assertEquals(Arrays.asList("crop", "blur"), ok.quickTools);

        expectInvalid(() -> WrapperProtocol.validatePrompt("", "create", null, null));
        expectInvalid(() -> WrapperProtocol.validatePrompt("x", "delete", null, null));
        expectInvalid(() -> WrapperProtocol.validatePrompt("x", "edit", null, null));
        expectInvalid(() -> WrapperProtocol.validatePrompt("x", "edit", "Bad Slug!", null));
        expectInvalid(() -> WrapperProtocol.validatePrompt(
                "x", "create", null, Collections.singletonList("raw-python")));
        char[] big = new char[WrapperProtocol.MAX_PROMPT_CHARS + 1];
        Arrays.fill(big, 'x');
        expectInvalid(() -> WrapperProtocol.validatePrompt(new String(big), "create", null, null));

        WrapperProtocol.PromptRequest edit = WrapperProtocol.validatePrompt(
                "make it cooler", "edit", "brumo-poster", null);
        assertEquals("brumo-poster", edit.artworkId);
    }

    @Test
    public void planCallEnvelopeNestsRequestAndEscapes() {
        WrapperProtocol.PromptRequest request = WrapperProtocol.validatePrompt(
                "bear \"Brumo\"\nwith honey", "edit", "brumo-poster",
                Collections.singletonList("preview"));
        String json = WrapperProtocol.buildWrapperPlanCall(7, request);
        assertTrue(json.contains("\"method\":\"tools/call\""));
        assertTrue(json.contains("\"name\":\"wrapper_plan\""));
        assertTrue(json.contains("\"request\":{"));
        assertTrue(json.contains("\"platform\":\"android\""));
        assertTrue(json.contains("\"artwork_id\":\"brumo-poster\""));
        assertTrue(json.contains("bear \\\"Brumo\\\"\\nwith honey"));
        assertFalse(json.contains("\nwith honey"));
    }

    @Test
    public void pollBackoffAndTerminalStates() {
        assertEquals(2000L, WrapperProtocol.pollDelayMillis(0));
        assertEquals(4000L, WrapperProtocol.pollDelayMillis(1));
        assertEquals(8000L, WrapperProtocol.pollDelayMillis(2));
        assertEquals(15000L, WrapperProtocol.pollDelayMillis(3));
        assertEquals(15000L, WrapperProtocol.pollDelayMillis(99));
        expectInvalid(() -> WrapperProtocol.pollDelayMillis(-1));

        assertTrue(WrapperProtocol.isTerminalJobState("completed"));
        assertTrue(WrapperProtocol.isTerminalJobState(" FAILED "));
        assertFalse(WrapperProtocol.isTerminalJobState("running"));
        assertFalse(WrapperProtocol.isTerminalJobState(null));
    }

    @Test
    public void previewPayloadParsingValidatesOnDevice() {
        String body = "{\"result\":{\"structuredContent\":{\"ok\":true,\"data\":{"
                + "\"artwork_id\":\"brumo-1\",\"version\":3,\"origin\":\"ai\","
                + "\"mime_type\":\"image/png\",\"size_bytes\":12,"
                + "\"data_base64\":\"iVBORw0KGgo=\"}}}}";
        WrapperProtocol.PreviewPayload payload =
                WrapperProtocol.parsePreviewPayload(body);
        assertEquals(3, payload.version);
        assertEquals("image/png", payload.mimeType);
        assertEquals(12, payload.sizeBytes);
        assertEquals("iVBORw0KGgo=", payload.dataBase64);

        // Unknown MIME type, oversize, missing data and non-base64 refused.
        expectInvalid(() -> WrapperProtocol.parsePreviewPayload(
                body.replace("image/png", "text/html")));
        expectInvalid(() -> WrapperProtocol.parsePreviewPayload(
                body.replace("\"size_bytes\":12", "\"size_bytes\":2097152")));
        expectInvalid(() -> WrapperProtocol.parsePreviewPayload(
                "{\"mime_type\":\"image/png\",\"size_bytes\":12,\"version\":1}"));
        expectInvalid(() -> WrapperProtocol.parsePreviewPayload(
                body.replace("iVBORw0KGgo=", "not base64!!")));
        expectInvalid(() -> WrapperProtocol.parsePreviewPayload(""));
        expectInvalid(() -> WrapperProtocol.parsePreviewPayload(null));
    }

    private static void expectInvalid(Runnable action) {
        try {
            action.run();
            fail("expected IllegalArgumentException");
        } catch (IllegalArgumentException expected) {
            // expected
        }
    }
}
