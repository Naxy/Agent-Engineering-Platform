package aep.springhost;

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.delete;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Base64;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.context.annotation.Bean;
import org.springframework.http.MediaType;
import org.springframework.security.core.userdetails.User;
import org.springframework.security.core.userdetails.UserDetailsService;
import org.springframework.security.provisioning.InMemoryUserDetailsManager;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.ResultActions;

@SpringBootTest
@AutoConfigureMockMvc
class TenantHostTest {
    @TempDir
    static Path temp;

    @Autowired
    private MockMvc mvc;

    @DynamicPropertySource
    static void configure(DynamicPropertyRegistry registry) throws Exception {
        Path file = Files.writeString(temp.resolve("tenants.json"), """
                {"members":{"alice":"alpha","peer":"alpha","bob":"beta"},
                 "quotas":{"alpha":1,"beta":1}}
                """);
        registry.add("aep.host.tenancy-file", file::toString);
        registry.add("aep.host.database", () -> temp.resolve("tenant.db").toString());
        registry.add("aep.host.python", () -> System.getProperty("aep.test.python", "python"));
        registry.add("aep.host.timeout", () -> "15s");
    }

    @TestConfiguration
    static class Users {
        @Bean
        UserDetailsService tenantTestAccounts() {
            return new InMemoryUserDetailsManager(
                    account("alice", "RUN_SUBMIT", "RUN_READ", "RUN_CANCEL"),
                    account("peer", "RUN_SUBMIT", "RUN_READ", "RUN_CANCEL"),
                    account("bob", "RUN_SUBMIT", "RUN_READ", "RUN_CANCEL"),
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
        mvc.perform(get("/v1/runs/run-1").header("Authorization", auth("bob")))
                .andExpect(status().isNotFound());
        submit("bob", "run-1").andExpect(status().isAccepted());
        mvc.perform(delete("/v1/runs/run-1").header("Authorization", auth("alice")))
                .andExpect(status().isOk());
        submit("alice", "run-2").andExpect(status().isAccepted());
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
