package aep.pipe;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.ByteArrayOutputStream;
import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

/** Bounded JSON Lines transport shared by the relay and the Spring host. */
public final class CodingHostPipe {
    private static final int REQUEST_LIMIT = 64 * 1024;
    private static final int RESPONSE_LIMIT = 16 * 1024 * 1024;
    private static final int REQUEST_TIMEOUT_SECONDS = 30;
    private static final int SHUTDOWN_TIMEOUT_SECONDS = 10;

    private CodingHostPipe() {}

    private static byte[] readLine(InputStream input, int limit) throws IOException {
        ByteArrayOutputStream line = new ByteArrayOutputStream();
        int value;
        while ((value = input.read()) != -1 && value != '\n') {
            if (line.size() == limit) {
                throw new IOException("JSON line exceeds the byte limit");
            }
            line.write(value);
        }
        return value == -1 && line.size() == 0 ? null : line.toByteArray();
    }

    private static void writeLine(OutputStream output, byte[] line) throws IOException {
        output.write(line);
        output.write('\n');
        output.flush();
    }

    /** Run one bounded request against a short-lived host process. */
    public static byte[] exchangeOnce(List<String> command, byte[] request, Duration timeout)
            throws IOException, InterruptedException, TimeoutException {
        if (request.length > REQUEST_LIMIT) {
            throw new IllegalArgumentException("JSON request exceeds the byte limit");
        }
        Process child = new ProcessBuilder(command)
                .redirectError(ProcessBuilder.Redirect.INHERIT)
                .start();
        return exchangeOnce(child, request, timeout);
    }

    /** Exchange a single frame with a child already started by an authenticated transport. */
    public static byte[] exchangeOnce(Process child, byte[] request, Duration timeout)
            throws IOException, InterruptedException, TimeoutException {
        ExecutorService pipe = Executors.newSingleThreadExecutor();
        try {
            Future<byte[]> exchange = pipe.submit(() -> {
                try (OutputStream output = new BufferedOutputStream(child.getOutputStream())) {
                    writeLine(output, request);
                }
                try (InputStream input = new BufferedInputStream(child.getInputStream())) {
                    byte[] response = readLine(input, RESPONSE_LIMIT);
                    if (response == null) {
                        throw new EOFException("Host closed its response stream");
                    }
                    return response;
                }
            });
            return exchange.get(timeout.toMillis(), TimeUnit.MILLISECONDS);
        } catch (ExecutionException exception) {
            throw new IOException("Host pipe exchange failed", exception.getCause());
        } finally {
            child.destroyForcibly();
            pipe.shutdownNow();
        }
    }

    public static void main(String[] command) throws Exception {
        if (command.length == 0) {
            throw new IllegalArgumentException("Provide the Python executable and its arguments");
        }
        Process child = new ProcessBuilder(command)
                .redirectError(ProcessBuilder.Redirect.INHERIT)
                .start();
        ExecutorService pipe = Executors.newSingleThreadExecutor();
        try {
            InputStream input = new BufferedInputStream(System.in);
            InputStream responses = new BufferedInputStream(child.getInputStream());
            OutputStream requests = new BufferedOutputStream(child.getOutputStream());
            byte[] line;
            while ((line = readLine(input, REQUEST_LIMIT)) != null) {
                byte[] request = line;
                Future<byte[]> exchange = pipe.submit(() -> {
                    writeLine(requests, request);
                    return readLine(responses, RESPONSE_LIMIT);
                });
                byte[] response = exchange.get(REQUEST_TIMEOUT_SECONDS, TimeUnit.SECONDS);
                if (response == null) {
                    throw new EOFException("Python host closed its response stream");
                }
                writeLine(System.out, response);
            }
            requests.close();
            if (!child.waitFor(SHUTDOWN_TIMEOUT_SECONDS, TimeUnit.SECONDS)) {
                throw new IOException("Python host did not exit after request EOF");
            }
            if (child.exitValue() != 0) {
                throw new IOException("Python host exited with status " + child.exitValue());
            }
        } finally {
            if (child.isAlive()) {
                child.destroyForcibly();
            }
            pipe.shutdownNow();
        }
    }
}
