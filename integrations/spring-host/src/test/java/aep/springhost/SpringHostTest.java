package aep.springhost;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.delete;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.concurrent.atomic.AtomicReference;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.context.annotation.Bean;
import org.springframework.http.MediaType;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.authority.AuthorityUtils;
import org.springframework.security.core.userdetails.User;
import org.springframework.security.core.userdetails.UserDetailsService;
import org.springframework.security.provisioning.InMemoryUserDetailsManager;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.web.servlet.MockMvc;

@SpringBootTest
@AutoConfigureMockMvc
class SpringHostTest {
    private static final String PYTHON = System.getProperty("aep.test.python", "python");
    @TempDir
    static Path temp;

    @Autowired
    private MockMvc mvc;

    @DynamicPropertySource
    static void properties(DynamicPropertyRegistry registry) {
        registry.add("aep.host.database", () -> database().toString());
        registry.add("aep.host.python", () -> PYTHON);
        registry.add("aep.host.timeout", () -> "15s");
    }

    @TestConfiguration
    static class Users {
        @Bean
        UserDetailsService testAccounts() {
            return new InMemoryUserDetailsManager(
                    User.withUsername("alice").password("{noop}test").roles("RUN_READ", "RUN_SUBMIT", "RUN_CANCEL").build(),
                    User.withUsername("bob").password("{noop}test").roles("RUN_READ").build());
        }
    }

    @Test
    void submitPollAndReadResultThroughRealPythonWorker() throws Exception {
        mvc.perform(post("/v1/runs").header("Authorization", auth("alice"))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"run_id\":\"completed-run\",\"input\":\"hello\"}"))
                .andExpect(status().isAccepted()).andExpect(jsonPath("$.result.status").value("pending"));
        mvc.perform(get("/v1/runs/completed-run/result").header("Authorization", auth("alice")))
                .andExpect(status().isAccepted());
        drainWorker();
        mvc.perform(get("/v1/runs/completed-run").header("Authorization", auth("alice")))
                .andExpect(status().isOk()).andExpect(jsonPath("$.result.status").value("completed"));
        mvc.perform(get("/v1/runs/completed-run/result").header("Authorization", auth("alice")))
                .andExpect(status().isOk()).andExpect(jsonPath("$.result.output").value("reply: hello"));
        mvc.perform(get("/v1/runs/completed-run").header("Authorization", auth("bob")))
                .andExpect(status().isNotFound());
    }

    @Test
    void verifiesPermissionsAndCancelsPendingRun() throws Exception {
        mvc.perform(get("/v1/runs/missing"))
                .andExpect(status().isUnauthorized()).andExpect(jsonPath("$.error").value("unauthenticated"));
        mvc.perform(delete("/v1/runs/cancel-run").header("Authorization", auth("bob")))
                .andExpect(status().isForbidden()).andExpect(jsonPath("$.error").value("forbidden"));
        mvc.perform(post("/v1/runs").header("Authorization", auth("alice"))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"run_id\":\"cancel-run\",\"input\":\"hello\",\"actor\":\"bob\"}"))
                .andExpect(status().isBadRequest());
        mvc.perform(post("/v1/runs").header("Authorization", auth("alice"))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"run_id\":\"cancel-run\",\"input\":\"hello\"}"))
                .andExpect(status().isAccepted());
        mvc.perform(delete("/v1/runs/cancel-run").header("Authorization", auth("alice")))
                .andExpect(status().isOk()).andExpect(jsonPath("$.result.status").value("cancelled"));
        mvc.perform(get("/v1/runs/cancel-run/result").header("Authorization", auth("alice")))
                .andExpect(status().isConflict()).andExpect(jsonPath("$.error").value("conflict"));
    }

    @Test
    void rejectsOversizeAndDuplicateRequests() throws Exception {
        mvc.perform(post("/v1/runs").header("Authorization", auth("alice"))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("x".repeat(65537)))
                .andExpect(status().isPayloadTooLarge());
        mvc.perform(post("/v1/runs").header("Authorization", auth("alice"))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"run_id\":\"one\",\"run_id\":\"two\",\"input\":\"hello\"}"))
                .andExpect(status().isBadRequest());
    }

    @Test
    void timesOutAnUnresponsivePipe() throws Exception {
        ObjectMapper mapper = new ObjectMapper();
        PythonRunHost host = new PythonRunHost(
                mapper, new TenantDirectory(mapper, ""), PYTHON,
                database().toString(), Duration.ofMillis(1), 1);
        var authentication = UsernamePasswordAuthenticationToken.authenticated(
                "alice", null, AuthorityUtils.createAuthorityList("ROLE_RUN_READ"));
        var params = mapper.createObjectNode().put("run_id", "missing");
        assertThat(host.exchange("lookup", authentication, "cancel", params).path("error").asText())
                .isEqualTo("forbidden");
        var response = host.exchange("lookup", authentication, "status", params);
        assertThat(response.path("error").asText()).isEqualTo("host_timeout");
    }

    @Test
    void startsChildrenWithFreshKeysAndOnlyAllowedEnvironment() throws Exception {
        var host = new PythonRunHost(new ObjectMapper(), new TenantDirectory(new ObjectMapper(), ""),
                PYTHON, database().toString(), Duration.ofSeconds(15), 1);
        assertThat(System.getenv("AEP_TEST_PARENT_SECRET")).isEqualTo("sentinel");
        assertThat(System.getenv("PYTHONPATH")).isNotBlank();
        var observedKeys = new ArrayList<String>();
        var builders = new ArrayList<ProcessBuilder>();
        String probe = """
                import os, sys, tempfile
                assert 'AEP_TEST_PARENT_SECRET' not in os.environ
                assert 'PYTHONPATH' not in os.environ
                assert os.environ.get('PATH')
                assert tempfile.gettempdir()
                if os.name == 'nt':
                    assert os.environ.get('SystemRoot')
                assert os.environ.get('AEP_RUN_HOST_V2_KEY')
                sys.stdin.buffer.read()
                print('ready')
                """;
        for (int i = 0; i < 2; i++) {
            byte[] key = host.freshKey();
            byte[] response = host.authenticatedExchange(new byte[0], key, builder -> {
                String encoded = builder.environment().get("AEP_RUN_HOST_V2_KEY");
                assertThat(Base64.getUrlDecoder().decode(encoded)).containsExactly(key);
                assertThat(key).hasSize(32);
                observedKeys.add(encoded);
                builders.add(builder);
                builder.command(List.of(PYTHON, "-c", probe));
                return builder.start();
            });
            assertThat(new String(response, StandardCharsets.UTF_8).strip()).isEqualTo("ready");
            assertThat(key).containsOnly((byte) 0);
        }
        assertThat(observedKeys).doesNotHaveDuplicates();
        assertThat(builders).allSatisfy(builder ->
                assertThat(builder.environment()).doesNotContainKey("AEP_RUN_HOST_V2_KEY"));
    }

    @Test
    void clearsKeyWhenChildCannotStart() throws Exception {
        var host = new PythonRunHost(new ObjectMapper(), new TenantDirectory(new ObjectMapper(), ""),
                PYTHON, database().toString(), Duration.ofSeconds(15), 1);
        byte[] key = host.freshKey();
        var attempted = new AtomicReference<ProcessBuilder>();
        assertThatThrownBy(() -> host.authenticatedExchange(new byte[0], key, builder -> {
            attempted.set(builder);
            assertThat(builder.environment()).containsKey("AEP_RUN_HOST_V2_KEY");
            throw new IOException("simulated process launch failure");
        })).isInstanceOf(IOException.class);
        assertThat(attempted.get().environment()).doesNotContainKey("AEP_RUN_HOST_V2_KEY");
        assertThat(key).containsOnly((byte) 0);
    }

    private static Path database() {
        return temp.resolve("integration.db");
    }

    private static String auth(String username) {
        return "Basic " + Base64.getEncoder().encodeToString(
                (username + ":test").getBytes(StandardCharsets.UTF_8));
    }

    private static void drainWorker() throws Exception {
        String script = """
                import asyncio, sys
                import agent_engineering as ae
                class Provider:
                    async def complete(self, messages, tools=()):
                        return ae.Message("assistant", "reply: " + messages[-1].content)
                db = sys.argv[1]
                agent = ae.AsyncAgent(provider=Provider(), tools=ae.AsyncToolRegistry(),
                    checkpoint_store=ae.SQLiteFencedCheckpointStore(db))
                worker = ae.AsyncAgentWorker(agent, ae.SQLiteWorkerLeaseStore(db))
                dispatcher = ae.AsyncRunDispatcher(queue=ae.SQLiteRunQueue(db), agent=agent,
                    worker=worker, owner_id="integration", enable_interventions=True)
                result = asyncio.run(dispatcher.run_once())
                assert result is not None and result.agent_result is not None
                """;
        Path workerScript = Files.writeString(temp.resolve("worker.py"), script);
        Process worker = new ProcessBuilder(PYTHON, workerScript.toString(), database().toString())
                .redirectError(ProcessBuilder.Redirect.INHERIT)
                .start();
        try {
            assertThat(worker.waitFor(15, TimeUnit.SECONDS)).isTrue();
            assertThat(worker.exitValue()).isZero();
        } finally {
            worker.destroyForcibly();
        }
    }
}
