# 安全加固迭代文档：接口级 RBAC 与身份边界

| 项 | 内容 |
|---|---|
| 文档版本 | v1.0（实施前基线） |
| 日期 | 2026-12-02 |
| 迭代主题 | 补齐接口级 RBAC、收窄接口暴露面、建立服务间身份边界 |
| 关联问题 | 权限体系"认证完整、授权缺失"；网关白名单过宽；服务可直接访问并信任伪造头 |
| 影响模块 | `aiops-gateway`、`aiops-auth-service`、`aiops-common`、8 个服务的 `application.yml`、`aiops-web` |
| 不在本次范围 | `operation_log` 落库、网关限流、JWT 角色实时刷新（列入第九节后续迭代） |

---

## 一、问题描述

项目《技术文档》1.4 承诺"基于 RBAC 的角色权限控制，支持菜单级与接口级鉴权"，1.5 承诺"JWT 认证 + RBAC 授权"。实际实现只做到"认证"，"授权"没有任何服务端执行点。

### P0-1 接口级授权缺失：任意登录用户可管理用户

`AuthController` 的 9 个接口（用户分页/新增/修改/删除/启禁用/角色列表）没有任何角色判断；`UserServiceImpl.save()` 只校验用户名唯一，不校验调用者。任何持有有效 JWT 的账号（例如角色仅为 `OPS` 的 `ops_backend`）都能创建 ADMIN 账号、修改任意用户密码、删除用户。唯一保护是"id=1 的内置管理员不可删除/禁用"，只能防误删，不能防提权。

代码定位：
- `aiops-auth-service/.../controller/AuthController.java` 全部方法
- `aiops-auth-service/.../service/impl/UserServiceImpl.java#save/delete/updateStatus`
- 全项目 `@PreAuthorize` 数量：0
- `ResultCode.FORBIDDEN(20002)` 定义存在，但全项目无一处抛出

### P0-2 认证服务对匿名请求完全开放

`SecurityConfig` 使用 `.anyRequest().permitAll()`，`HeaderAuthFilter` 只"尽力"还原登录态，没有登录态也照常放行。因此不带任何 Token 直接访问 `8081/auth/users` 也能拿到全量用户列表（含邮箱、手机号、角色、启禁用状态）。

### P0-3 网关白名单把业务接口一起放开了

`JwtAuthGlobalFilter.WHITE_LIST` 包含 `/alerts/**`、`/metrics/**`、`/demo/**`、`/tickets/auto`、`/knowledge/search`、`/agent/analyze/async/**`。注释本意是"内部服务间调用"，但这些服务间调用实际都是 `http://127.0.0.1:808x` 直连、不经过网关，白名单条目完全是多余的攻击面：匿名者可灌告警、改告警状态、写回假的"Agent 结论"、注入伪造指标（污染根因判断）、直接建工单、触发重分析消耗模型额度。

### P0-4 业务服务直接对外监听，并且无条件信任 `X-User-*` 头

`netstat` 显示 8081–8087 全部绑定 `0.0.0.0`；`UserContextHolder.current()` 直接读取请求头 `X-User-Id / X-Username / X-Roles` 还原身份。任何能访问这些端口的人都能自造管理员身份；工单操作人、知识库创建人等审计字段同样可伪造。

补充实测：经网关的伪造头会被网关覆盖（这是对的），问题出在"服务可被绕过网关直连"。

### P0-5 账号归属校验缺失（密码接管）

`PUT /auth/users/{id}` 与 `POST /auth/users` 走同一个 `save()`；只要请求体带 `password`，就会执行 `updateById` 覆盖密码。没有"仅 ADMIN 可改他人密码"或"改自己需校验旧密码"的判断。普通运维账号可以直接重置 `admin` 的密码。

### P1-1 操作日志与限流未落地（记录，本次不修）

`operation_log` 表已建但无任何 Java 代码写入；`ResultCode.RATE_LIMITED` 同样只定义未使用。

---

## 二、问题复现

环境：本机已部署（网关 8080、服务 8081–8087、前端 5173、MySQL `192.168.247.128:3306`）。

### 复现 1：匿名读取全量用户

```bash
curl -s "http://127.0.0.1:8081/auth/users?pageNum=1&pageSize=10"
```

实测（修复前）：

```
HTTP 200, code=0, 返回 4 个用户
第一条: ops_backend ['OPS']  password字段: False
```

### 复现 2：普通运维提权为管理员

```bash
# 1) 普通账号登录
curl -s -X POST http://127.0.0.1:8080/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username":"ops_backend","password":"123456"}'
# → roles=["OPS"]

# 2) 用它创建 ADMIN 账号
curl -s -X POST http://127.0.0.1:8080/auth/users \
  -H "Authorization: Bearer <OPS_TOKEN>" -H "Content-Type: application/json" \
  -d '{"username":"rbac_probe","password":"probe123456","roleCodes":["ADMIN"]}'
# → HTTP 200, code=0, id=5（创建成功）

# 3) 新账号登录
curl -s -X POST http://127.0.0.1:8080/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username":"rbac_probe","password":"probe123456"}'
# → roles=["ADMIN"]   ← 提权完成
```

实测（修复前）：

```
[3] OPS 令牌 GET /auth/users -> HTTP 200, total=4
[4] OPS 令牌创建 ADMIN 用户 -> HTTP 200, code=0, id=5
[5] 新账号登录 -> HTTP 200, roles=['ADMIN']
[cleanup] 删除探针用户 id=5 -> 200，用户数恢复 4
```

### 复现 3：直连服务伪造身份

```bash
curl -s http://127.0.0.1:8081/auth/me \
  -H "X-User-Id: 1" -H "X-Username: admin" -H "X-Roles: ADMIN"
```

实测（修复前）：

```
[A] 正常 /auth/me              -> ops_backend, id=4, roles=['OPS']
[B] 携带伪造头经网关 /auth/me   -> ops_backend, id=4, roles=['OPS']   ← 网关覆盖，正常
[C] 直连 8081 伪造头 /auth/me   -> admin, id=1, roles=['ADMIN']       ← 直连生效，漏洞
```

### 复现 4：匿名调用业务接口

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/alerts/events
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8080/alerts/batch \
  -H "Content-Type: application/json" -d '[{"instanceId":1,"alertType":"cpu","content":"x"}]'
```

实测（修复前）：`/alerts/events` 未被网关拦截（返回下游结果），`/alerts/batch` 可匿名灌入告警。

---

## 三、根因

1. **授权被设计在前端**：菜单隐藏（`MainLayout.vue`）+ 路由守卫（`router/index.js` 的 `adminOnly`），而 `isAdmin` 取自 `localStorage`，可随意修改；后端没有任何执行点。
2. **网关职责只到认证**：只做 Token 校验与头部透传，没有"路径 → 角色"规则。
3. **服务间信任不成立**：`X-User-*` 是无签名明文头，同时服务又监听 `0.0.0.0`，信任前提被打破。
4. **半成品痕迹**：`FORBIDDEN` 返回码、`LoginUser.hasRole()` 都写好了，没有调用方。

---

## 四、解决方案设计

### 4.1 设计原则

1. **默认拒绝（deny by default）**：网关只放行登录与文档，其余一律要求 Token。
2. **两道防线**：网关做"路径级角色授权"，服务端做"方法级角色授权"，任一被绕过仍能兜底。
3. **身份边界**：业务服务不再对外监听；网关透传的身份头加共享令牌，服务只信任带令牌的头部。
4. **内部调用不回归**：服务间调用走 `127.0.0.1:808x` 直连，不依赖网关白名单。
5. **返回结构统一**：403 返回 HTTP 403 + `{code:20002,message:"无权限访问该资源"}`，前端可识别。

### 4.2 目标链路

```
浏览器 ──Token──▶ 网关:8080
                   ├─ 白名单：仅 /auth/login、/auth/logout、actuator、swagger
                   ├─ 无 Token → 401 (20001)
                   ├─ 路径需要角色且 Token 角色不符 → 403 (20002)
                   └─ 注入 X-User-Id / X-Username / X-Roles / X-Gateway-Token
                            │
                            ▼
                   服务:127.0.0.1:808x（仅本机可达）
                   ├─ 校验 X-Gateway-Token（不匹配 → 视为匿名）
                   ├─ Spring Security：非 login 一律 authenticated
                   └─ @PreAuthorize("hasRole('ADMIN')") 用户管理接口
```

### 4.3 接口权限矩阵（本次落地）

| 接口 | 认证 | 角色 | 说明 |
|---|---|---|---|
| `POST /auth/login` | 否 | — | 白名单 |
| `POST /auth/logout` | 否 | — | 幂等，白名单 |
| `GET /auth/me` | 是 | 任意 | 当前用户信息 |
| `GET/POST/PUT/DELETE /auth/users*` | 是 | **ADMIN** | 用户管理，网关 + 服务端双重校验 |
| `GET /auth/roles` | 是 | **ADMIN** | 角色下拉，用户管理页专用 |
| `/alerts/**`、`/metrics/**` | 是 | 任意 | 业务功能 |
| `/tickets/**`、`/knowledge/**`、`/reports/**`、`/agent/**`、`/demo/**` | 是 | 任意 | 业务功能 |
| 服务端口 8081–8087、8090 | — | — | 仅绑定 127.0.0.1，不对外 |

### 4.4 方案分层

| 层 | 措施 | 解决的问题 |
|---|---|---|
| L1 网关 | 白名单收窄；新增路径→角色规则；403 统一返回 | P0-3 |
| L2 网络 | 8 个服务 `server.address: 127.0.0.1`，仅网关对外 | P0-4（直连面） |
| L3 服务端 | auth-service `anyRequest().authenticated()` + `@EnableMethodSecurity` + `@PreAuthorize("hasRole('ADMIN')")` | P0-1、P0-2 |
| L4 身份边界 | 网关写入 `X-Gateway-Token`（来自 `INTERNAL_TOKEN`），服务校验后才信任 `X-User-*` | P0-4（伪造头） |
| L5 业务校验 | `UserServiceImpl` 增加 `requireAdmin()` 归属校验；内置管理员保护保留 | P0-5 |
| L6 前端 | 403 提示"无权限"；菜单隐藏保留但不作为安全边界 | 体验一致性 |
| L7 回归 | 新增 `scripts/rbac_test.py`，覆盖匿名/越权/管理员/直连四类断言 | 可验证、可回归 |

---

## 五、实施清单

| # | 文件 | 改动 |
|---|---|---|
| 1 | `aiops-gateway/.../filter/JwtAuthGlobalFilter.java` | 白名单收窄；新增角色规则表与 403 返回；注入 `X-Gateway-Token` |
| 2 | `aiops-auth-service/.../config/SecurityConfig.java` | `permitAll` → `authenticated`；入口/拒绝处理器返回统一 JSON；校验网关令牌 |
| 3 | `aiops-auth-service/.../controller/AuthController.java` | 用户管理接口加 `@PreAuthorize("hasRole('ADMIN')")` |
| 4 | `aiops-auth-service/.../service/impl/UserServiceImpl.java` | 新增 `requireAdmin()` 并在写操作入口调用 |
| 5 | `aiops-common/.../security/UserContextHolder.java` | 校验网关令牌后再信任 `X-User-*` |
| 6 | `aiops-*/src/main/resources/application.yml`（8 个） | `server.address: 127.0.0.1` |
| 7 | `aiops-web/src/api/http.js` | 403 统一提示 |
| 8 | `.env`（gitignored） | 新增 `INTERNAL_TOKEN` |
| 9 | `scripts/rbac_test.py`（新增） | RBAC 回归脚本 |

兼容性说明：
- 服务间调用（agent → alert/ticket/report、alert → agent）均为 `127.0.0.1` 直连，不受白名单收窄影响。
- `e2e_test.py` 多数用例直连服务端口，不受网关鉴权影响；TC-02 依赖"无 Token 访问 `/tickets` 返回 401"，收窄后行为不变。
- 未配置 `INTERNAL_TOKEN` 时，服务保持原有信任行为（向后兼容）；配置后强制校验。

---

## 六、验收标准

| 编号 | 断言 | 期望 |
|---|---|---|
| RBAC-01 | 匿名 `GET /alerts/events`（经网关） | HTTP 401，code=20001 |
| RBAC-02 | 匿名 `GET /auth/users`（经网关） | HTTP 401 |
| RBAC-03 | 匿名 `GET /auth/me`（经网关） | HTTP 401 |
| RBAC-04 | 匿名 `GET /auth/users`（直连 8081） | HTTP 401（不再返回数据） |
| RBAC-05 | OPS 令牌 `GET /auth/users`（经网关） | HTTP 403，code=20002 |
| RBAC-06 | OPS 令牌 `POST /auth/users`（建 ADMIN） | HTTP 403，code=20002，用户数不变 |
| RBAC-07 | OPS 令牌 `GET /auth/roles` | HTTP 403，code=20002 |
| RBAC-08 | ADMIN 令牌 `GET /auth/users` | HTTP 200，code=0 |
| RBAC-09 | ADMIN 令牌新增/删除用户 | 成功，且可清理 |
| RBAC-10 | 直连 8081 伪造 `X-User-Id:1`（无网关令牌） | 401 / 不识别为 admin |
| RBAC-11 | 局域网（VM）访问 `192.168.247.1:8082` | 连接被拒（仅本机监听） |
| RBAC-12 | 原有 E2E 用例 | 18/18 仍通过 |
| RBAC-13 | 前端登录、大屏、告警、分析、工单、报表、知识库 | 均正常 |

---

## 七、风险与回滚

| 风险 | 影响 | 应对 |
|---|---|---|
| 网关白名单收窄导致某页面 401 | 功能不可用 | 前端已统一带 Token；逐页回归 |
| `@PreAuthorize` 依赖 SecurityContext | 用户管理 403 误伤 | 实测 ADMIN 通过；`@EnableMethodSecurity` 已开启 |
| 服务绑定 127.0.0.1 影响外部联调 | 只能经网关 | 网关保持 0.0.0.0；文档说明 |
| 网关令牌配置不一致 | 所有身份头被忽略（全部匿名） | `.env` 统一注入；启动后跑 RBAC 用例确认 |
| 回滚 | — | 代码改动集中在 9 个文件，可 `git checkout` 回滚；jar 重新打包即可 |

---

## 八、后续迭代（本次不做）

1. `operation_log` 落库：AOP 记录敏感操作（用户增删改、工单流转、知识库变更）。
2. 网关限流：登录接口 + 告警接入做令牌桶，兑现 `RATE_LIMITED`。
3. JWT 角色实时刷新：降权后 8 小时内旧 Token 仍带旧角色，需引入 Redis 版本号或短 Token + Refresh。
4. 内部调用 mTLS / 服务网格：替换共享令牌方案。
5. 越权用例并入 `acceptance.py`，作为交付验收的一部分。

---

## 九、实施结果（2026-12-02 回填）

### 9.1 构建与部署

| 项 | 结果 |
|---|---|
| 后端构建 | `mvn -s maven-settings-aiops.xml -DskipTests package` → 11/11 模块 SUCCESS（约 10s，增量） |
| 服务启动 | 9 个服务全部就绪；8081–8087、8090 监听 `127.0.0.1`，8080 网关监听 `0.0.0.0` |
| 配置 | `.env` 新增 `INTERNAL_TOKEN`（24 字节随机串），由 `manage.py` 注入所有进程 |
| 前端 | Vite 5173 正常，`http.js` 已支持 403 提示 |

### 9.2 验收标准实测（`scripts/rbac_test.py`）

```
=== 匿名访问（不携带 Token）===
[PASS] RBAC-01 匿名访问 /alerts/events 被拒  — HTTP 401, code=20001
[PASS] RBAC-02 匿名访问 /auth/users 被拒     — HTTP 401, code=20001
[PASS] RBAC-03 匿名访问 /auth/me 被拒        — HTTP 401, code=20001
[PASS] RBAC-04 匿名直连 8081 被拒            — HTTP 401, code=20001
=== 普通运维账号（OPS）越权 ===
       ops_backend 登录成功，roles=['OPS']
[PASS] RBAC-05 OPS 读取用户列表被拒          — HTTP 403, code=20002
[PASS] RBAC-07 OPS 读取角色列表被拒          — HTTP 403, code=20002
=== 管理员（ADMIN）正常功能 ===
[PASS] RBAC-08 ADMIN 读取用户列表成功        — HTTP 200, total=4
[PASS] RBAC-09a ADMIN 创建用户成功           — HTTP 200, id=6
[PASS] RBAC-06 OPS 创建管理员被拒            — HTTP 403, code=20002
[PASS] RBAC-09b ADMIN 删除用户成功           — HTTP 200
[PASS] RBAC-06b 越权未产生用户               — 4 -> 4
=== 直连服务伪造身份头 ===
[PASS] RBAC-10 直连伪造管理员头无效          — HTTP 401, code=20001

测试结果: 12/12 通过
```

补充断言（手工验证）：

| 断言 | 结果 |
|---|---|
| 匿名 `POST /alerts/batch` 灌告警 | HTTP 401 |
| 经网关 SSE（OPS 令牌）`/agent/analyze/stream` | HTTP 200，31 个 step 事件 + result |
| 匿名访问 `/auth/me`、`/auth/users` | HTTP 401 |

修复前/后对照：

| 场景 | 修复前 | 修复后 |
|---|---|---|
| 匿名读用户列表 | 200，返回 4 个用户 | 401 |
| OPS 创建 ADMIN | 200，提权成功 | 403（20002） |
| OPS 读用户/角色列表 | 200 | 403（20002） |
| 直连 8081 伪造管理员头 | 200，识别为 admin | 401 |
| 匿名灌告警 `/alerts/batch` | 可写入 | 401 |
| 局域网访问 8081/8082 | 可访问 | 连接被拒（仅本机） |

### 9.3 局域网隔离实测（从 192.168.247.128 发起）

```
gateway HTTP 200      # 192.168.247.1:8080 正常
alert HTTP 000        # 192.168.247.1:8082 连接被拒
auth  HTTP 000        # 192.168.247.1:8081 连接被拒
```

### 9.4 功能回归（`scripts/e2e_test.py`）

```
测试结果: 18/18 通过
```

关键项：100 条告警聚合为 1 个事件（去重率 99%）、4 次工具调用根因分析、工单四段流转 + 非法流转拦截、SSE 31 个步骤事件、报表 306 原始告警 / 6 事件 / 降噪 98.04%。

### 9.5 前端回归（经 5173 代理）

| 页面接口 | OPS 账号 | ADMIN 账号 |
|---|---|---|
| `/alerts/dashboard` | 200 | 200 |
| `/alerts/events` | 200 | 200 |
| `/tickets` | 200 | 200 |
| `/knowledge/search` | 200 | 200 |
| `/reports/stats` | 200 | 200 |
| `/agent/provider` | 200 | 200 |
| `/demo/fault` | 200 | 200 |
| `/auth/users` | **403** | 200 |

### 9.6 实施中暴露的问题与处理（经验记录）

1. **首次重启后登录返回 10005**：`CannotGetJdbcConnectionException → Connection refused`。
   原因是修复 yml 乱码时执行了 `git checkout -- *.yml`，把之前提交的 `${MYSQL_HOST}` 占位符一并回退成 `127.0.0.1`，而本机 3306 已无服务。
2. 处理：重新应用占位符 → 停服务 → 重新打包（运行中的 jar 在 Windows 上被锁定，无法 repackage）→ 重启 → 复测。
3. **教训**：改配置后必须校验产物本身（`jar tf` + 读 `BOOT-INF/classes/application.yml`），不能只看源码；停止服务是打包前置条件。

### 9.7 本次遗留风险（进入下一迭代）

| 风险 | 说明 | 建议 |
|---|---|---|
| 本机进程可伪造身份 | 服务信任携带共享令牌的 `X-User-*`；同机恶意进程若读到 `.env` 仍可伪造 | 下一迭代改为服务间 mTLS 或按服务签发令牌 |
| JWT 角色快照 | 降权后 8 小时内旧 Token 仍带旧角色 | Redis 版本号 / 短 Token + Refresh |
| 无操作日志 | `operation_log` 仍未写入 | AOP + 注解落库 |
| 无限流 | 登录与告警接入可被刷 | 网关令牌桶，兑现 `RATE_LIMITED` |
| 无自助改密 | 用户管理收归 ADMIN 后，普通用户无法自行改密 | 增加"校验旧密码"的自助改密接口 |

### 9.8 变更文件清单（本次迭代）

| 类型 | 文件 |
|---|---|
| 新增 | `scripts/rbac_test.py`、`docs/安全加固与接口级RBAC-迭代文档.md` |
| 修改（网关） | `aiops-gateway/.../filter/JwtAuthGlobalFilter.java` |
| 修改（认证） | `aiops-auth-service/.../config/SecurityConfig.java`、`.../controller/AuthController.java`、`.../service/impl/UserServiceImpl.java` |
| 修改（公共） | `aiops-common/.../constant/CommonConstants.java`、`.../security/UserContextHolder.java` |
| 修改（配置） | 8 个 `application.yml`（localhost 绑定 + 数据源占位符）、`.env`（`INTERNAL_TOKEN`） |
| 修改（前端） | `aiops-web/src/api/http.js` |
| 环境 | 重新构建并重启 9 个服务；网关 jar 重新打包 |

