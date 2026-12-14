package aep.springhost;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.util.UUID;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

@RestController
@RequestMapping("/v1/budgets")
class BudgetController {
    private static final int MAX_PAGE = 100;
    private final ObjectMapper mapper;
    private final PythonRunHost host;

    BudgetController(ObjectMapper mapper, PythonRunHost host) {
        this.mapper = mapper;
        this.host = host;
    }

    @GetMapping
    ResponseEntity<JsonNode> summary(
            @RequestParam(defaultValue = "50") int limit, Authentication principal) {
        String id = UUID.randomUUID().toString();
        if (limit < 1 || limit > MAX_PAGE) {
            return RunController.response(host.error(id, "invalid_params"), HttpStatus.OK);
        }
        return RunController.response(
                host.exchange(
                        id, principal, "budget-summary",
                        mapper.createObjectNode().put("limit", limit)),
                HttpStatus.OK);
    }

    @GetMapping("/reservations/{reservationId}")
    ResponseEntity<JsonNode> reservation(
            @PathVariable String reservationId,
            @RequestParam(defaultValue = "50") int limit,
            Authentication principal) {
        String id = UUID.randomUUID().toString();
        if (limit < 1 || limit > MAX_PAGE) {
            return RunController.response(host.error(id, "invalid_params"), HttpStatus.OK);
        }
        var params = mapper.createObjectNode()
                .put("reservation_id", reservationId)
                .put("limit", limit);
        return RunController.response(
                host.exchange(id, principal, "budget-reservation", params), HttpStatus.OK);
    }
}
