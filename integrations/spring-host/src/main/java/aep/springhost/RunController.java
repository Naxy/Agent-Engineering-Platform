package aep.springhost;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.servlet.http.HttpServletRequest;
import java.io.IOException;
import java.util.UUID;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
@RequestMapping("/v1/runs")
class RunController {
    private static final int MAX_BODY = 64 * 1024;
    private final ObjectMapper mapper;
    private final PythonRunHost host;

    RunController(ObjectMapper mapper, PythonRunHost host) {
        this.mapper = mapper;
        this.host = host;
    }

    @PostMapping(consumes = MediaType.APPLICATION_JSON_VALUE)
    ResponseEntity<JsonNode> submit(HttpServletRequest request, Authentication principal) throws IOException {
        String id = UUID.randomUUID().toString();
        byte[] body = request.getInputStream().readNBytes(MAX_BODY + 1);
        if (body.length > MAX_BODY) {
            return response(host.error(id, "request_too_large"), HttpStatus.ACCEPTED);
        }
        try {
            JsonNode params = mapper.readTree(body);
            if (params == null || !params.isObject()) {
                return response(host.error(id, "invalid_request"), HttpStatus.ACCEPTED);
            }
            return response(host.exchange(id, principal, "submit", params), HttpStatus.ACCEPTED);
        } catch (JsonProcessingException exception) {
            return response(host.error(id, "invalid_request"), HttpStatus.ACCEPTED);
        }
    }

    @GetMapping("/{runId}")
    ResponseEntity<JsonNode> status(@PathVariable String runId, Authentication principal) {
        return response(call("status", runId, principal), HttpStatus.OK);
    }

    @GetMapping("/{runId}/result")
    ResponseEntity<JsonNode> result(@PathVariable String runId, Authentication principal) {
        JsonNode response = call("result", runId, principal);
        HttpStatus status = response.path("result").isNull() ? HttpStatus.ACCEPTED : HttpStatus.OK;
        return response(response, status);
    }

    @DeleteMapping("/{runId}")
    ResponseEntity<JsonNode> cancel(@PathVariable String runId, Authentication principal) {
        JsonNode response = call("cancel", runId, principal);
        HttpStatus status = "cancelling".equals(response.path("result").path("status").asText())
                ? HttpStatus.ACCEPTED : HttpStatus.OK;
        return response(response, status);
    }

    private JsonNode call(String method, String runId, Authentication principal) {
        return host.exchange(UUID.randomUUID().toString(), principal, method,
                mapper.createObjectNode().put("run_id", runId));
    }

    static ResponseEntity<JsonNode> response(JsonNode body, HttpStatus success) {
        String error = body.path("error").asText("");
        HttpStatus status = switch (error) {
            case "" -> success;
            case "invalid_request", "invalid_params", "unsupported_version" -> HttpStatus.BAD_REQUEST;
            case "request_too_large" -> HttpStatus.PAYLOAD_TOO_LARGE;
            case "forbidden" -> HttpStatus.FORBIDDEN;
            case "not_found", "unknown_method" -> HttpStatus.NOT_FOUND;
            case "conflict" -> HttpStatus.CONFLICT;
            case "tenant_quota_exceeded" -> HttpStatus.TOO_MANY_REQUESTS;
            case "busy", "budget_unavailable" -> HttpStatus.SERVICE_UNAVAILABLE;
            case "host_timeout" -> HttpStatus.GATEWAY_TIMEOUT;
            case "host_unavailable" -> HttpStatus.BAD_GATEWAY;
            default -> HttpStatus.INTERNAL_SERVER_ERROR;
        };
        return ResponseEntity.status(status).body(body);
    }
}
