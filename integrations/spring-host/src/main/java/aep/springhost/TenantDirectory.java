package aep.springhost;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.DeserializationFeature;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

/** Deployment-owned binding from authenticated account names to tenant quotas. */
@Component
class TenantDirectory {
    record Tenant(String id, int maxOutstanding, String principalId, String kind) {}

    private final boolean enabled;
    private final Map<String, Tenant> members;

    TenantDirectory(ObjectMapper mapper, @Value("${aep.host.tenancy-file:}") String file)
            throws IOException {
        enabled = !file.isBlank();
        if (!enabled) {
            members = Map.of();
            return;
        }
        JsonNode document;
        try (var input = Files.newInputStream(Path.of(file))) {
            byte[] encoded = input.readNBytes(256 * 1024 + 1);
            if (encoded.length > 256 * 1024) {
                throw invalid();
            }
            document = mapper.reader().with(DeserializationFeature.FAIL_ON_READING_DUP_TREE_KEY)
                    .with(DeserializationFeature.FAIL_ON_TRAILING_TOKENS).readTree(encoded);
        }
        if (document == null || !document.isObject() || document.size() != 2
                || !document.path("members").isObject() || !document.path("quotas").isObject()) {
            throw invalid();
        }
        Map<String, Integer> quotas = new HashMap<>();
        document.path("quotas").fields().forEachRemaining(entry -> {
            JsonNode count = entry.getValue();
            if (!entry.getKey().matches("[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
                    || !count.isIntegralNumber() || !count.canConvertToInt()
                    || count.intValue() < 1 || count.intValue() > 100_000) {
                throw invalid();
            }
            quotas.put(entry.getKey(), count.intValue());
        });
        Map<String, Tenant> configured = new HashMap<>();
        var principalIds = new HashSet<String>();
        document.path("members").fields().forEachRemaining(entry -> {
            String actor = entry.getKey();
            JsonNode member = entry.getValue();
            String tenant = member.textValue();
            String principal = actor;
            String kind = "human";
            if (member.isObject() && member.size() == 3) {
                tenant = member.path("tenant").textValue();
                principal = member.path("principal_id").textValue();
                kind = member.path("kind").textValue();
            }
            if (!validPrincipal(actor) || !validPrincipal(principal)
                    || !("human".equals(kind) || "service".equals(kind))
                    || tenant == null || !quotas.containsKey(tenant)
                    || !principalIds.add(principal)) {
                throw invalid();
            }
            configured.put(actor, new Tenant(tenant, quotas.get(tenant), principal, kind));
        });
        members = Map.copyOf(configured);
    }

    boolean enabled() {
        return enabled;
    }

    Tenant resolve(String actor) {
        return members.get(actor);
    }

    private static boolean validPrincipal(String principal) {
        return principal != null && !principal.isBlank() && principal.indexOf('\0') < 0
                && principal.getBytes(java.nio.charset.StandardCharsets.UTF_8).length <= 128;
    }

    private static IllegalArgumentException invalid() {
        return new IllegalArgumentException("Invalid tenant policy");
    }
}
