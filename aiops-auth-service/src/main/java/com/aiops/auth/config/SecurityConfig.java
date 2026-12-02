package com.aiops.auth.config;

import com.aiops.common.api.Result;
import com.aiops.common.api.ResultCode;
import com.aiops.common.constant.CommonConstants;
import com.aiops.common.security.JwtTokenProvider;
import com.aiops.common.security.LoginUser;
import com.aiops.common.util.JsonUtils;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import lombok.RequiredArgsConstructor;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.http.HttpMethod;
import org.springframework.http.MediaType;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.config.annotation.method.configuration.EnableMethodSecurity;
import org.springframework.security.config.annotation.web.builders.HttpSecurity;
import org.springframework.security.config.annotation.web.configurers.AbstractHttpConfigurer;
import org.springframework.security.config.http.SessionCreationPolicy;
import org.springframework.security.core.authority.SimpleGrantedAuthority;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.security.web.SecurityFilterChain;
import org.springframework.security.web.authentication.UsernamePasswordAuthenticationFilter;
import org.springframework.web.filter.OncePerRequestFilter;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.List;

/**
 * 安全配置。
 * <p>本项目由 Gateway 统一做 JWT 鉴权，业务服务内部只需把网关注入的
 * X-User-* 头还原成 SecurityContext，避免重复解析 Token 造成密钥扩散。
 */
@Configuration
@RequiredArgsConstructor
@EnableMethodSecurity
public class SecurityConfig {

    private final JwtTokenProvider jwtTokenProvider;

    @Bean
    public SecurityFilterChain filterChain(HttpSecurity http) throws Exception {
        http
                .csrf(AbstractHttpConfigurer::disable)
                .sessionManagement(s -> s.sessionCreationPolicy(SessionCreationPolicy.STATELESS))
                // 默认拒绝：除登录与接口文档外，一律要求已认证。
                // 认证来源是网关注入的 X-User-* 头（需带共享令牌），或直连时自带的有效 JWT。
                .authorizeHttpRequests(auth -> auth
                        .requestMatchers("/auth/login", "/actuator/**", "/v3/api-docs/**",
                                "/swagger-ui/**", "/error").permitAll()
                        .requestMatchers(HttpMethod.OPTIONS, "/**").permitAll()
                        .anyRequest().authenticated())
                // 统一 401 / 403 的 JSON 返回，避免 Spring Security 默认的空响应体
                .exceptionHandling(e -> e
                        .authenticationEntryPoint((req, res, ex) ->
                                writeJson(res, HttpServletResponse.SC_UNAUTHORIZED, ResultCode.UNAUTHORIZED))
                        .accessDeniedHandler((req, res, ex) ->
                                writeJson(res, HttpServletResponse.SC_FORBIDDEN, ResultCode.FORBIDDEN)))
                .addFilterBefore(new HeaderAuthFilter(jwtTokenProvider),
                        UsernamePasswordAuthenticationFilter.class);
        return http.build();
    }

    /** 以项目统一结构 {code,message,data} 输出 401/403。 */
    static void writeJson(HttpServletResponse response, int status, ResultCode code) throws IOException {
        response.setStatus(status);
        response.setContentType(MediaType.APPLICATION_JSON_VALUE);
        response.setCharacterEncoding(StandardCharsets.UTF_8.name());
        response.getWriter().write(JsonUtils.toJson(Result.fail(code)));
    }

    /**
     * 从网关透传的请求头还原登录态；若请求直接打到本服务并携带了 Token，则自行解析兜底。
     */
    static class HeaderAuthFilter extends OncePerRequestFilter {

        private final JwtTokenProvider jwtTokenProvider;

        HeaderAuthFilter(JwtTokenProvider jwtTokenProvider) {
            this.jwtTokenProvider = jwtTokenProvider;
        }

        @Override
        protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response,
                                        FilterChain chain) throws ServletException, IOException {
            String uid = request.getHeader(CommonConstants.HEADER_USER_ID);
            String username = request.getHeader(CommonConstants.HEADER_USERNAME);
            String rolesHeader = request.getHeader(CommonConstants.HEADER_ROLES);

            // 身份头只信任"带网关共享令牌"的请求；未配置 INTERNAL_TOKEN 时保持原行为。
            String expectedToken = System.getenv(CommonConstants.ENV_INTERNAL_TOKEN);
            boolean gatewayTrusted = expectedToken == null || expectedToken.isBlank()
                    || expectedToken.equals(request.getHeader(CommonConstants.HEADER_GATEWAY_TOKEN));

            LoginUser loginUser = null;
            if (uid != null && !uid.isBlank() && gatewayTrusted) {
                List<String> roles = rolesHeader == null || rolesHeader.isBlank()
                        ? List.of() : List.of(rolesHeader.split(","));
                loginUser = new LoginUser(Long.valueOf(uid), username, username, roles);
            } else {
                // 兜底：直连本服务且自带 Authorization 的场景（便于单服务调试）
                String token = jwtTokenProvider.resolveToken(request.getHeader("Authorization"));
                if (token != null) {
                    var claims = jwtTokenProvider.parseQuietly(token);
                    if (claims != null) {
                        Object uidClaim = claims.get("uid");
                        @SuppressWarnings("unchecked")
                        List<String> roles = (List<String>) claims.get("roles");
                        loginUser = new LoginUser(
                                uidClaim == null ? null : Long.valueOf(uidClaim.toString()),
                                (String) claims.get("username"),
                                (String) claims.get("nickname"),
                                roles == null ? List.of() : roles);
                    }
                }
            }

            if (loginUser != null && loginUser.getUserId() != null) {
                var authorities = loginUser.getRoles().stream()
                        .map(r -> new SimpleGrantedAuthority("ROLE_" + r))
                        .toList();
                var authentication = new UsernamePasswordAuthenticationToken(
                        loginUser, null, authorities);
                SecurityContextHolder.getContext().setAuthentication(authentication);
            }

            chain.doFilter(request, response);
        }
    }
}
