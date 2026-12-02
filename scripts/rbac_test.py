# -*- coding: utf-8 -*-
"""接口级 RBAC 与身份边界回归测试。

覆盖 docs/安全加固与接口级RBAC-迭代文档.md 第六节的验收标准：
  RBAC-01 匿名访问业务接口            -> 401
  RBAC-02 匿名访问用户管理            -> 401
  RBAC-03 匿名访问 /auth/me           -> 401
  RBAC-04 匿名直连认证服务            -> 401
  RBAC-05 普通运维(OPS)访问用户管理   -> 403 / code=20002
  RBAC-06 OPS 创建管理员              -> 403，且用户数不变
  RBAC-07 OPS 读角色列表              -> 403
  RBAC-08 ADMIN 访问用户管理          -> 200
  RBAC-09 ADMIN 建删用户              -> 成功且可清理
  RBAC-10 直连服务伪造 X-User-* 头    -> 401（不识别为管理员）

用法：python scripts/rbac_test.py
前置：9 个服务已启动，.env 已配置 INTERNAL_TOKEN。
"""
import json
import sys
import urllib.error
import urllib.request

GW = "http://127.0.0.1:8080"
AUTH_DIRECT = "http://127.0.0.1:8081"

results = []


def call(method, url, body=None, token=None, headers=None, timeout=20):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"raw": raw[:200]}


def check(name, ok, detail=""):
    results.append((name, ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  — {detail}" if detail else ""))


def login(username, password):
    st, r = call("POST", f"{GW}/auth/login", {"username": username, "password": password})
    if st == 200 and r.get("code") == 0:
        return r["data"]["token"], r["data"].get("roles")
    return None, None


def main():
    print("=" * 60)
    print(" 接口级 RBAC / 身份边界回归测试")
    print("=" * 60)

    # ---------- 匿名访问 ----------
    print("\n=== 匿名访问（不携带 Token）===")
    st, r = call("GET", f"{GW}/alerts/events")
    check("RBAC-01 匿名访问 /alerts/events 被拒", st == 401,
          f"HTTP {st}, code={r.get('code')}")

    st, r = call("GET", f"{GW}/auth/users")
    check("RBAC-02 匿名访问 /auth/users 被拒", st == 401,
          f"HTTP {st}, code={r.get('code')}")

    st, r = call("GET", f"{GW}/auth/me")
    check("RBAC-03 匿名访问 /auth/me 被拒", st == 401,
          f"HTTP {st}, code={r.get('code')}")

    st, r = call("GET", f"{AUTH_DIRECT}/auth/users")
    check("RBAC-04 匿名直连 8081 被拒", st == 401,
          f"HTTP {st}, code={r.get('code')}")

    # ---------- 普通运维越权 ----------
    print("\n=== 普通运维账号（OPS）越权 ===")
    ops_token, ops_roles = login("ops_backend", "123456")
    if not ops_token:
        check("OPS 登录", False, "无法登录，后续用例跳过")
        return summarize()
    print(f"       ops_backend 登录成功，roles={ops_roles}")

    st, r = call("GET", f"{GW}/auth/users", token=ops_token)
    check("RBAC-05 OPS 读取用户列表被拒", st == 403 and r.get("code") == 20002,
          f"HTTP {st}, code={r.get('code')}, msg={r.get('message')}")

    st, r = call("GET", f"{GW}/auth/roles", token=ops_token)
    check("RBAC-07 OPS 读取角色列表被拒", st == 403 and r.get("code") == 20002,
          f"HTTP {st}, code={r.get('code')}")

    # ---------- 管理员正常功能 ----------
    print("\n=== 管理员（ADMIN）正常功能 ===")
    admin_token, admin_roles = login("admin", "admin123")
    if not admin_token:
        check("ADMIN 登录", False, "无法登录")
        return summarize()

    st, r = call("GET", f"{GW}/auth/users?pageNum=1&pageSize=10", token=admin_token)
    total_before = (r.get("data") or {}).get("total")
    check("RBAC-08 ADMIN 读取用户列表成功", st == 200 and r.get("code") == 0,
          f"HTTP {st}, total={total_before}")

    probe = "rbac_iter_probe"
    st, r = call("POST", f"{GW}/auth/users",
                 {"username": probe, "password": "probe123456",
                  "nickname": "RBAC迭代探针", "roleCodes": ["OPS"]},
                 token=admin_token)
    created_id = r.get("data") if isinstance(r, dict) else None
    check("RBAC-09a ADMIN 创建用户成功", st == 200 and r.get("code") == 0,
          f"HTTP {st}, id={created_id}")

    # OPS 在建号后依然不能越权（确认失败路径没有副作用）
    st, r = call("POST", f"{GW}/auth/users",
                 {"username": "rbac_iter_denied", "password": "probe123456",
                  "roleCodes": ["ADMIN"]},
                 token=ops_token)
    check("RBAC-06 OPS 创建管理员被拒", st == 403 and r.get("code") == 20002,
          f"HTTP {st}, code={r.get('code')}")

    if created_id:
        st, r = call("DELETE", f"{GW}/auth/users/{created_id}", token=admin_token)
        check("RBAC-09b ADMIN 删除用户成功", st == 200 and r.get("code") == 0,
              f"HTTP {st}")

    st, r = call("GET", f"{GW}/auth/users?pageNum=1&pageSize=10", token=admin_token)
    total_after = (r.get("data") or {}).get("total")
    check("RBAC-06b 越权未产生用户", total_after == total_before,
          f"{total_before} -> {total_after}")

    # ---------- 直连伪造身份 ----------
    print("\n=== 直连服务伪造身份头 ===")
    st, r = call("GET", f"{AUTH_DIRECT}/auth/me",
                 headers={"X-User-Id": "1", "X-Username": "admin", "X-Roles": "ADMIN"})
    check("RBAC-10 直连伪造管理员头无效", st == 401,
          f"HTTP {st}, code={r.get('code')}")

    return summarize()


def summarize():
    print("\n" + "=" * 60)
    passed = sum(1 for _, ok in results if ok)
    total = len(results)
    print(f" 测试结果: {passed}/{total} 通过")
    failed = [n for n, ok in results if not ok]
    if failed:
        print(" 失败项:")
        for n in failed:
            print("   -", n)
    print("=" * 60)
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
