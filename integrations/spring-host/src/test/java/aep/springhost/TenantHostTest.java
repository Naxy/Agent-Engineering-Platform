package aep.springhost;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.fail;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.delete;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.Base64;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.context.annotation.Bean;
import org.springframework.http.MediaType;
import org.springframework.security.core.userdetails.User;
import org.springframework.security.core.userdetails.UserDetailsService;
import org.springframework.security.provisioning.InMemoryUserDetailsManager;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.ResultActions;

@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
@AutoConfigureMockMvc
class TenantHostTest {
    @TempDir
    static Path temp;

    @Autowired
    private MockMvc mvc;

    @LocalServerPort
    private int port;

    @DynamicPropertySource
    static void configure(DynamicPropertyRegistry registry) throws Exception {
        Path file = Files.writeString(temp.resolve("tenants.json"), """
                {"members":{"alice":"alpha","peer":"alpha","auditor":"alpha",
                 "bob":{"tenant":"beta","principal_id":"beta-alice","kind":"human"},
                 "beta-auditor":"beta",
                 "robot":{"tenant":"alpha","principal_id":"build-service","kind":"service"},
                 "observer":"alpha"},
                 "quotas":{"alpha":1,"beta":1}}
                """);
        provision("""
                from agent_engineering.queue import SQLiteRunQueue
                SQLiteRunQueue(database)
                store = SQLiteAuthorizationStore(database)
                for tenant in ('alpha', 'beta'):
                    store.add_tenant(tenant)
                for tenant, principal, kind in (
                    ('alpha', 'alice', 'human'), ('alpha', 'peer', 'human'),
                    ('alpha', 'observer', 'human'), ('alpha', 'auditor', 'human'),
                    ('beta', 'beta-alice', 'human'), ('beta', 'beta-auditor', 'human'),
                    ('alpha', 'build-service', 'service'),
                ):
                    store.set_principal(principal, kind)
                    store.set_membership(tenant, principal)
                """);
        registry.add("aep.host.tenancy-file", file::toString);
        registry.add("aep.host.database", () -> temp.resolve("tenant.db").toString());
        registry.add("aep.host.python", () -> System.getProperty("aep.test.python", "python"));
        registry.add("aep.host.timeout", () -> "15s");
        registry.add("server.address", () -> "127.0.0.1");
    }

    @TestConfiguration
    static class Users {
        @Bean
        UserDetailsService tenantTestAccounts() {
            return new InMemoryUserDetailsManager(
                    account("alice", "RUN_SUBMIT", "RUN_READ", "RUN_CANCEL"),
                    account("peer", "RUN_SUBMIT", "RUN_READ", "RUN_CANCEL"),
                    account("bob", "RUN_SUBMIT", "RUN_READ", "RUN_CANCEL"),
                    account("robot", "RUN_SUBMIT", "RUN_READ", "RUN_CANCEL"),
                    account("observer", "RUN_READ"),
                    account("auditor", "BUDGET_READ"),
                    account("beta-auditor", "BUDGET_READ"),
                    account("outsider", "RUN_SUBMIT", "RUN_READ", "RUN_CANCEL"));
        }

        private static org.springframework.security.core.userdetails.UserDetails account(
                String name, String... roles) {
            return User.withUsername(name).password("{noop}test").roles(roles).build();
        }
    }

    @Test
    void enforcesMembershipRolesAndSharedOutstandingQuota() throws Exception {
        submit("outsider", "run-1").andExpect(status().isForbidden());
        submit("alice", "run-1").andExpect(status().isAccepted());
        submit("alice", "run-1").andExpect(status().isAccepted());
        submit("alice", "run-2").andExpect(status().isTooManyRequests())
                .andExpect(jsonPath("$.error").value("tenant_quota_exceeded"));
        mvc.perform(get("/v1/runs/run-1").header("Authorization", auth("peer")))
                .andExpect(status().isNotFound());
        mvc.perform(get("/v1/runs/run-1/result").header("Authorization", auth("peer")))
                .andExpect(status().isNotFound());
        mvc.perform(delete("/v1/runs/run-1").header("Authorization", auth("peer")))
                .andExpect(status().isNotFound());
        submit("peer", "run-1").andExpect(status().isNotFound());
        assertEquals(404, readStatus("bob", "run-1").statusCode());
        submit("bob", "run-1").andExpect(status().isAccepted());
        submit("observer", "run-2").andExpect(status().isForbidden());
        mvc.perform(post("/v1/runs").header("Authorization", auth("robot"))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {"run_id":"fake","input":"demo","actor":"alice",
                                 "tenant":"beta","role":"RUN_SUBMIT","action":"status"}
                                """))
                .andExpect(status().isBadRequest());
        submit("robot", "robot-run").andExpect(status().isNotFound());
        provision("""
                store = SQLiteAuthorizationStore(database)
                import hashlib
                run = 'spring-tenant-owned-' + hashlib.sha256(b'alpha\\0run-1').hexdigest()
                for grantee, action in (
                    ('peer', 'result'), ('build-service', 'status'), ('observer', 'cancel'),
                ):
                    store.create_grant('alpha', grantor_id='alice', grantee_id=grantee,
                                       action=action, scope_kind='run', scope_run_id=run)
                store.create_grant('alpha', grantor_id='alice', grantee_id='build-service',
                                   action='submit', scope_kind='tenant')
                """);
        mvc.perform(get("/v1/runs/run-1/result").header("Authorization", auth("peer")))
                .andExpect(status().isAccepted());
        assertEquals(200, readStatus("robot", "run-1").statusCode());
        assertEquals(404, readStatus("peer", "run-1").statusCode());
        assertEquals(200, readStatus("bob", "run-1").statusCode());
        mvc.perform(get("/v1/runs/run-1").header("Authorization", auth("peer")))
                .andExpect(status().isNotFound());
        mvc.perform(delete("/v1/runs/run-1").header("Authorization", auth("observer")))
                .andExpect(status().isForbidden());
        mvc.perform(delete("/v1/runs/run-1").header("Authorization", auth("alice")))
                .andExpect(status().isOk());
        submit("robot", "robot-run").andExpect(status().isAccepted());
        mvc.perform(get("/v1/runs/robot-run").header("Authorization", auth("robot")))
                .andExpect(status().isNotFound());
        submit("robot", "robot-run").andExpect(status().isNotFound());
        mvc.perform(delete("/v1/runs/robot-run").header("Authorization", auth("robot")))
                .andExpect(status().isNotFound());
        provision("""
                store = SQLiteAuthorizationStore(database)
                import hashlib
                run = 'spring-tenant-owned-' + hashlib.sha256(b'alpha\\0robot-run').hexdigest()
                store.create_grant('alpha', grantor_id='alice', grantee_id='build-service',
                                   action='cancel', scope_kind='run', scope_run_id=run)
                store.set_membership('alpha', 'build-service', 'disabled')
                """);
        mvc.perform(delete("/v1/runs/robot-run").header("Authorization", auth("robot")))
                .andExpect(status().isNotFound());
        provision("""
                store = SQLiteAuthorizationStore(database)
                store.set_membership('alpha', 'build-service')
                store.set_principal('build-service', 'service', 'disabled')
                """);
        mvc.perform(delete("/v1/runs/robot-run").header("Authorization", auth("robot")))
                .andExpect(status().isNotFound());
        provision("""
                SQLiteAuthorizationStore(database).set_principal('build-service', 'service')
                """);
        mvc.perform(delete("/v1/runs/robot-run").header("Authorization", auth("robot")))
                .andExpect(status().isOk());
        submit("alice", "run-2").andExpect(status().isAccepted());
    }


    @Test
    void exposesReadOnlyBudgetInspectionOnlyWithinAuthorizedTenant() throws Exception {
        provision("""
                from datetime import UTC, datetime
                from agent_engineering.budget_host import budget_scope_for_tenant
                from agent_engineering.budget_models import (
                    BudgetAccount, BudgetAmounts, BudgetScopeKind, BudgetUsage,
                )
                from agent_engineering.budget_store import SQLiteBudgetStore
                store = SQLiteBudgetStore(database)
                for tenant in ('alpha', 'beta'):
                    scope = budget_scope_for_tenant(tenant)
                    now = datetime.now(UTC).isoformat()
                    root = BudgetAccount(
                        scope.tenant_account_id, scope.tenant_account_id,
                        BudgetScopeKind.TENANT, 'tenant-subject-' + tenant, None,
                        BudgetUsage(cost_units=1000), BudgetAmounts(), BudgetAmounts(), now, now,
                    )
                    store.create_account(scope, root, operation_id='configure-' + tenant)
                scope = budget_scope_for_tenant('alpha')
                store.reserve(
                    scope, 'alpha-reservation', scope.tenant_account_id,
                    BudgetAmounts(1, 10, 5, 20), provider_attempt_id='private-attempt',
                )
                store.begin_dispatch(scope, 'alpha-reservation', operation_id='alpha-dispatch')
                store.settle(
                    scope, 'alpha-reservation', BudgetUsage(1, 8, 4, 15),
                    operation_id='alpha-settlement',
                )
                """);

        mvc.perform(get("/v1/budgets").header("Authorization", auth("auditor")))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.result.configured").value(true))
                .andExpect(jsonPath("$.result.pending").isEmpty())
                .andExpect(jsonPath("$.result.account_verification.findings").isEmpty())
                .andExpect(jsonPath("$.result.reservation_verification.findings").isEmpty())
                .andExpect(jsonPath("$.result.events").isArray());
        mvc.perform(get("/v1/budgets/reservations/alpha-reservation")
                        .header("Authorization", auth("auditor")))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.result.reservation.state").value("settled"))
                .andExpect(jsonPath("$.result.settlements[0].actual.cost_units").value(15))
                .andExpect(jsonPath("$.result.reservation.fingerprint").doesNotExist())
                .andExpect(jsonPath("$.result.reservation.provider_attempt_id").doesNotExist());
        mvc.perform(get("/v1/budgets").header("Authorization", auth("alice")))
                .andExpect(status().isForbidden());
        mvc.perform(get("/v1/budgets").header("Authorization", auth("observer")))
                .andExpect(status().isForbidden());
        mvc.perform(get("/v1/budgets/reservations/alpha-reservation")
                        .header("Authorization", auth("beta-auditor")))
                .andExpect(status().isNotFound());
        mvc.perform(get("/v1/budgets?limit=101").header("Authorization", auth("auditor")))
                .andExpect(status().isBadRequest());
        provision("""
                SQLiteAuthorizationStore(database).set_membership('alpha', 'auditor', 'disabled')
                """);
        mvc.perform(get("/v1/budgets").header("Authorization", auth("auditor")))
                .andExpect(status().isNotFound());
    }

    private HttpResponse<String> readStatus(String actor, String id) throws Exception {
        HttpRequest request = HttpRequest.newBuilder(
                        URI.create("http://127.0.0.1:" + port + "/v1/runs/" + id))
                .timeout(Duration.ofSeconds(20)).header("Authorization", auth(actor)).GET().build();
        return HttpClient.newHttpClient().send(request, HttpResponse.BodyHandlers.ofString());
    }

    private static void provision(String script) throws Exception {
        String imports = """
                import sys
                from agent_engineering.authorization import SQLiteAuthorizationStore
                database = sys.argv[1]
                """;
        Path output = temp.resolve("provision.log");
        Process child = new ProcessBuilder(System.getProperty("aep.test.python", "python"),
                "-c", imports + script, temp.resolve("tenant.db").toString())
                .redirectErrorStream(true).redirectOutput(output.toFile()).start();
        if (!child.waitFor(20, TimeUnit.SECONDS)) {
            child.destroyForcibly();
            fail("provisioning timed out");
        }
        assertEquals(0, child.exitValue(), Files.readString(output));
    }

    private ResultActions submit(String actor, String runId) throws Exception {
        return mvc.perform(post("/v1/runs").header("Authorization", auth(actor))
                .contentType(MediaType.APPLICATION_JSON)
                .content("{\"run_id\":\"" + runId + "\",\"input\":\"demo\"}"));
    }

    private static String auth(String actor) {
        return "Basic " + Base64.getEncoder().encodeToString(
                (actor + ":test").getBytes(StandardCharsets.UTF_8));
    }
}
