package aep.springhost;

import aep.pipe.CodingHostPipe;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.InvalidKeyException;
import java.security.NoSuchAlgorithmException;
import java.security.SecureRandom;
import java.time.Duration;
import java.util.Arrays;
import java.util.Base64;
import java.util.List;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeoutException;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.security.authentication.AnonymousAuthenticationToken;
import org.springframework.security.core.Authentication;
import org.springframework.stereotype.Component;

@Component
class PythonRunHost {
    private static final String KEY_ENV = "AEP_RUN_HOST_V2_KEY";
    private static final byte[] DOMAIN = "aep.run-host.request.v2\0".getBytes(StandardCharsets.US_ASCII);
    private static final Base64.Encoder BASE64URL = Base64.getUrlEncoder().withoutPadding();
    private final SecureRandom random = new SecureRandom();
    private final ObjectMapper mapper;
    private final List<String> command;
    private final Duration timeout;
    private final Semaphore capacity;
    private final TenantDirectory tenants;

    PythonRunHost(
            ObjectMapper mapper,
            TenantDirectory tenants,
            @Value("${aep.host.python:python}") String python,
            @Value("${aep.host.database:data/agent-runtime.db}") String database,
            @Value("${aep.host.timeout:5s}") Duration timeout,
            @Value("${aep.host.max-concurrent:8}") int maxConcurrent) {
        if (timeout.toMillis() < 1 || maxConcurrent < 1) {
            throw new IllegalArgumentException("Host timeout and concurrency must be positive");
        }
        this.mapper = mapper;
        this.tenants = tenants;
        this.command = List.of(python, "-m", "agent_engineering.run_host_json",
                "--mode", "trusted-v2", "--db", database);
        this.timeout = timeout;
        this.capacity = new Semaphore(maxConcurrent);
    }

    JsonNode exchange(String id, Authentication authentication, String method, JsonNode params) {
        if (!allows(authentication, method)) {
            return error(id, "forbidden");
        }
        String actor = authentication.getName();
        TenantDirectory.Tenant tenant = tenants.resolve(actor);
        if (tenants.enabled() && tenant == null) {
            return error(id, "forbidden");
        }
        if (!capacity.tryAcquire()) {
            return error(id, "busy");
        }
        try {
            ObjectNode request = mapper.createObjectNode().put("id", id).put("method", method);
            request.set("params", params);
            ObjectNode principal = request.putObject("principal").put("actor", actor)
                    .put("kind", "human").put("action", method).put("policy_version", 0)
                    .put("scope", tenant == null ? "owner" : "tenant");
            if (tenant == null) {
                principal.putNull("tenant");
            } else {
                principal.putObject("tenant").put("id", tenant.id())
                        .put("max_outstanding", tenant.maxOutstanding());
            }
            byte[] payload = mapper.writeValueAsBytes(request);
            if (payload.length > 64 * 1024) {
                return error(id, "request_too_large");
            }
            JsonNode response = mapper.readTree(authenticatedExchange(payload));
            if (response == null || !response.isObject()
                    || !response.path("version").isIntegralNumber()
                    || response.path("version").intValue() != 1
                    || !id.equals(response.path("id").textValue())
                    || response.has("result") == response.has("error")
                    || (response.has("error") && !response.path("error").isTextual())) {
                return error(id, "host_unavailable");
            }
            return response;
        } catch (TimeoutException exception) {
            return error(id, "host_timeout");
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
            return error(id, "host_unavailable");
        } catch (IOException exception) {
            return error(id, "host_unavailable");
        } finally {
            capacity.release();
        }
    }

    private byte[] authenticatedExchange(byte[] payload)
            throws IOException, InterruptedException, TimeoutException {
        byte[] key = new byte[32];
        random.nextBytes(key);
        ProcessBuilder builder = new ProcessBuilder(command).redirectError(ProcessBuilder.Redirect.DISCARD);
        Process child;
        byte[] frame;
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(key, "HmacSHA256"));
            mac.update(DOMAIN);
            frame = mapper.writeValueAsBytes(mapper.createObjectNode().put("version", 2)
                    .put("payload", BASE64URL.encodeToString(payload))
                    .put("mac", BASE64URL.encodeToString(mac.doFinal(payload))));
            builder.environment().put(KEY_ENV, BASE64URL.encodeToString(key));
            child = builder.start();
        } catch (NoSuchAlgorithmException | InvalidKeyException exception) {
            throw new IOException("Run host authentication unavailable", exception);
        } finally {
            builder.environment().remove(KEY_ENV);
            Arrays.fill(key, (byte) 0);
        }
        return CodingHostPipe.exchangeOnce(child, frame, timeout);
    }

    private static boolean allows(Authentication authentication, String method) {
        String authority = switch (method) {
            case "submit" -> "ROLE_RUN_SUBMIT";
            case "status", "result" -> "ROLE_RUN_READ";
            case "cancel" -> "ROLE_RUN_CANCEL";
            default -> "";
        };
        return authentication != null && authentication.isAuthenticated()
                && !(authentication instanceof AnonymousAuthenticationToken)
                && !authority.isEmpty()
                && authentication.getAuthorities().stream()
                        .anyMatch(granted -> authority.equals(granted.getAuthority()));
    }

    ObjectNode error(String id, String code) {
        return mapper.createObjectNode().put("version", 1).put("id", id).put("error", code);
    }
}
