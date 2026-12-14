package aep.springhost;

import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.http.HttpMethod;
import org.springframework.security.config.annotation.web.builders.HttpSecurity;
import org.springframework.security.config.annotation.web.configurers.AbstractHttpConfigurer;
import org.springframework.security.config.http.SessionCreationPolicy;
import org.springframework.security.web.AuthenticationEntryPoint;
import org.springframework.security.web.SecurityFilterChain;

@Configuration
class HostSecurity {
    @Bean
    SecurityFilterChain hostSecurityFilterChain(HttpSecurity http) throws Exception {
        AuthenticationEntryPoint unauthorized = (request, response, failure) -> {
            response.setHeader("WWW-Authenticate", "Basic realm=\"agent-host\"");
            response.setStatus(401);
            response.setContentType("application/json");
            response.getWriter().write("{\"version\":1,\"id\":null,\"error\":\"unauthenticated\"}");
        };
        return http
                .csrf(AbstractHttpConfigurer::disable)
                .requestCache(AbstractHttpConfigurer::disable)
                .sessionManagement(session -> session.sessionCreationPolicy(SessionCreationPolicy.STATELESS))
                .httpBasic(basic -> basic.authenticationEntryPoint(unauthorized))
                .exceptionHandling(errors -> errors.authenticationEntryPoint(unauthorized)
                        .accessDeniedHandler((request, response, failure) -> {
                            response.setStatus(403);
                            response.setContentType("application/json");
                            response.getWriter().write("{\"version\":1,\"id\":null,\"error\":\"forbidden\"}");
                        }))
                .authorizeHttpRequests(routes -> routes
                        .requestMatchers(HttpMethod.POST, "/v1/runs").hasRole("RUN_SUBMIT")
                        .requestMatchers(HttpMethod.GET, "/v1/runs/*", "/v1/runs/*/result").hasRole("RUN_READ")
                        .requestMatchers(HttpMethod.DELETE, "/v1/runs/*").hasRole("RUN_CANCEL")
                        .requestMatchers(HttpMethod.GET, "/v1/budgets", "/v1/budgets/**")
                        .hasRole("BUDGET_READ")
                        .anyRequest().denyAll())
                .build();
    }
}
