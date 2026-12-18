package me.ailinux.gimpwrapper;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Minimal MCP-over-HTTP client for the wrapper endpoint.
 *
 * The endpoint is validated by WrapperProtocol before every call
 * (loopback HTTP only via tunnel, otherwise HTTPS + token). The token
 * travels in the Authorization header and is never logged or put in a
 * URL. Calls are blocking; MainActivity runs them on a worker thread.
 * A render job on the host is async (it can outlive a synchronous MCP
 * timeout), so callers poll with WrapperProtocol.pollDelayMillis.
 */
public final class WrapperClient {

    private static final int CONNECT_TIMEOUT_MS = 10_000;
    private static final int READ_TIMEOUT_MS = 30_000;
    private static final int MAX_RESPONSE_BYTES = 2 * 1024 * 1024;

    private final AtomicLong nextId = new AtomicLong(1);

    public static final class Result {
        public final int httpStatus;
        public final String body;

        Result(int httpStatus, String body) {
            this.httpStatus = httpStatus;
            this.body = body;
        }

        /** True when the MCP result itself reports an error. */
        public boolean isToolError() {
            return body.contains("\"isError\":true") || body.contains("\"isError\": true");
        }
    }

    public Result callTool(String endpoint, String token, String toolName,
                           String argumentsJson) throws IOException {
        String url = WrapperProtocol.validateEndpoint(endpoint, token);
        String payload = WrapperProtocol.buildToolCall(
                nextId.getAndIncrement(), toolName, argumentsJson);
        HttpURLConnection connection = (HttpURLConnection) new URL(url).openConnection();
        try {
            connection.setRequestMethod("POST");
            connection.setConnectTimeout(CONNECT_TIMEOUT_MS);
            connection.setReadTimeout(READ_TIMEOUT_MS);
            connection.setDoOutput(true);
            connection.setRequestProperty("Content-Type", "application/json");
            connection.setRequestProperty("Accept", "application/json");
            if (token != null && !token.trim().isEmpty()) {
                connection.setRequestProperty("Authorization", "Bearer " + token.trim());
            }
            byte[] bytes = payload.getBytes(StandardCharsets.UTF_8);
            try (OutputStream out = connection.getOutputStream()) {
                out.write(bytes);
            }
            int status = connection.getResponseCode();
            InputStream stream = status >= 400
                    ? connection.getErrorStream() : connection.getInputStream();
            return new Result(status, readBounded(stream));
        } finally {
            connection.disconnect();
        }
    }

    public Result wrapperPlan(String endpoint, String token,
                              WrapperProtocol.PromptRequest request) throws IOException {
        String url = WrapperProtocol.validateEndpoint(endpoint, token);
        String payload = WrapperProtocol.buildWrapperPlanCall(
                nextId.getAndIncrement(), request);
        HttpURLConnection connection = (HttpURLConnection) new URL(url).openConnection();
        try {
            connection.setRequestMethod("POST");
            connection.setConnectTimeout(CONNECT_TIMEOUT_MS);
            connection.setReadTimeout(READ_TIMEOUT_MS);
            connection.setDoOutput(true);
            connection.setRequestProperty("Content-Type", "application/json");
            connection.setRequestProperty("Accept", "application/json");
            if (token != null && !token.trim().isEmpty()) {
                connection.setRequestProperty("Authorization", "Bearer " + token.trim());
            }
            try (OutputStream out = connection.getOutputStream()) {
                out.write(payload.getBytes(StandardCharsets.UTF_8));
            }
            int status = connection.getResponseCode();
            InputStream stream = status >= 400
                    ? connection.getErrorStream() : connection.getInputStream();
            return new Result(status, readBounded(stream));
        } finally {
            connection.disconnect();
        }
    }

    private static String readBounded(InputStream stream) throws IOException {
        if (stream == null) {
            return "";
        }
        StringBuilder out = new StringBuilder();
        try (BufferedReader reader = new BufferedReader(
                new InputStreamReader(stream, StandardCharsets.UTF_8))) {
            char[] buffer = new char[8192];
            int total = 0;
            int read;
            while ((read = reader.read(buffer)) != -1) {
                total += read;
                if (total > MAX_RESPONSE_BYTES) {
                    throw new IOException("wrapper response exceeds "
                            + MAX_RESPONSE_BYTES + " bytes");
                }
                out.append(buffer, 0, read);
            }
        }
        return out.toString();
    }
}
