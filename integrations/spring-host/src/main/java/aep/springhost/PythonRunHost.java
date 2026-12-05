package aep.springhost;

import aep.pipe.CodingHostPipe;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.io.IOException;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeoutException;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

@Component
class PythonRunHost {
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
        this.command = List.of(python, "-m", "agent_engineering.run_host_json", "--db", database);
        this.timeout = timeout;
        this.capacity = new Semaphore(maxConcurrent);
    }

    JsonNode exchange(String id, String actor, String method, JsonNode params) {
        TenantDirectory.Tenant tenant = tenants.resolve(actor);
        if (tenants.enabled() && tenant == null) {
            return error(id, "forbidden");
        }
        if (!capacity.tryAcquire()) {
            return error(id, "busy");
        }
        try {
            ObjectNode frame = mapper.createObjectNode();
            ObjectNode principal = frame.putObject("principal").put("actor", actor);
            principal.putArray("permissions").add(method);
            if (tenant != null) {
                principal.putObject("tenant").put("id", tenant.id())
                        .put("max_outstanding", tenant.maxOutstanding());
            }
            frame.putObject("request").put("version", 1).put("id", id)
                    .put("method", method).set("params", params);
            byte[] request = mapper.writeValueAsBytes(frame);
            if (request.length > 64 * 1024) {
                return error(id, "request_too_large");
            }
            JsonNode response = mapper.readTree(CodingHostPipe.exchangeOnce(command, request, timeout));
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

    ObjectNode error(String id, String code) {
        return mapper.createObjectNode().put("version", 1).put("id", id).put("error", code);
    }
}
