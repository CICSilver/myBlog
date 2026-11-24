import os
import re
import unittest
from urllib.parse import parse_qs, urlencode, urlparse

from werkzeug.security import generate_password_hash

from app import create_app
from app.auth import (
    VISITOR_RATE_LIMIT_MAX_FAILURES,
    clear_visitor_rate_limits,
    verify_visitor_password,
)


MANAGED_ENV_KEYS = (
    "BLOG_VISITOR_PASSWORD",
    "BLOG_VISITOR_PASSWORD_HASH",
    "BLOG_VISITOR_LOGIN_PATH",
    "BLOG_ADMIN_PASSWORD",
    "BLOG_ADMIN_PASSWORD_HASH",
    "BLOG_ADMIN_LOGIN_PATH",
)


class VisitorAuthTest(unittest.TestCase):
    def setUp(self):
        self._saved_env = {key: os.environ.get(key) for key in MANAGED_ENV_KEYS}
        for key in MANAGED_ENV_KEYS:
            os.environ.pop(key, None)

        clear_visitor_rate_limits()
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.app.config["BLOG_VISITOR_PASSWORD"] = None
        self.app.config["BLOG_VISITOR_PASSWORD_HASH"] = None
        self.app.config["BLOG_VISITOR_GATE_IN_TESTING"] = False
        self.app.config["BLOG_ADMIN_PASSWORD"] = None
        self.app.config["BLOG_ADMIN_PASSWORD_HASH"] = None
        self.app.config["BLOG_TRUST_PROXY_HEADERS"] = False

    def tearDown(self):
        clear_visitor_rate_limits()
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _extract_csrf_token(self, html):
        match = re.search(r'name="csrf_token" value="([^"]+)"', html)
        self.assertIsNotNone(match)
        return match.group(1)

    def _login_visitor(self, client, password, next_url=None, headers=None, environ_base=None):
        login_path = self.app.config["VISITOR_LOGIN_PATH"]
        get_url = login_path if not next_url else f"{login_path}?{urlencode({'next': next_url})}"
        env = environ_base or {}
        response = client.get(get_url, headers=headers, environ_base=env)
        self.assertEqual(response.status_code, 200)
        token = self._extract_csrf_token(response.get_data(as_text=True))

        form_data = {
            "csrf_token": token,
            "password": password,
        }
        if next_url is not None:
            form_data["next"] = next_url

        return client.post(
            login_path,
            data=form_data,
            headers=headers,
            environ_base=env,
            follow_redirects=False,
        )

    def test_unconfigured_visitor_password_allows_root(self):
        with self.app.test_client() as client:
            response = client.get("/")

        self.assertEqual(response.status_code, 200)

    def test_testing_mode_bypasses_gate_without_opt_in_flag(self):
        self.app.config["BLOG_VISITOR_PASSWORD"] = "test-visitor-pass-000"
        self.app.config["TESTING"] = True
        self.app.config["BLOG_VISITOR_GATE_IN_TESTING"] = False

        with self.app.test_client() as client:
            response = client.get("/")

        self.assertEqual(response.status_code, 200)

    def test_gate_blocks_pages_and_allows_whitelist_in_production_and_opt_in_testing(self):
        modes = (
            {"TESTING": False, "BLOG_VISITOR_GATE_IN_TESTING": False},
            {"TESTING": True, "BLOG_VISITOR_GATE_IN_TESTING": True},
        )

        for mode in modes:
            with self.subTest(mode=mode):
                self.app.config["BLOG_VISITOR_PASSWORD"] = "test-visitor-pass-000"
                self.app.config.update(mode)

                with self.app.test_client() as client:
                    root_resp = client.get("/", follow_redirects=False)
                    self.assertEqual(root_resp.status_code, 302)
                    self.assertEqual(root_resp.headers["Location"], "/visitor-login")

                    post_resp = client.get("/2026/11/post?view=1", follow_redirects=False)
                    self.assertEqual(post_resp.status_code, 302)
                    parsed = urlparse(post_resp.headers["Location"])
                    self.assertEqual(parsed.path, "/visitor-login")
                    self.assertEqual(parse_qs(parsed.query)["next"], ["/2026/11/post?view=1"])

                    for path in ("/poetry", "/media/covers/test.jpg", "/nonexistent-404"):
                        resp = client.get(path, follow_redirects=False)
                        self.assertEqual(resp.status_code, 302, f"Expected 302 for {path}")

                    api_resp = client.get("/api/poetry/daily")
                    self.assertEqual(api_resp.status_code, 401)
                    self.assertEqual(api_resp.get_json()["status"], "error")

                    track_resp = client.post("/track/article-view", json={"slug": "post"})
                    self.assertEqual(track_resp.status_code, 401)
                    self.assertEqual(track_resp.get_json()["status"], "error")

                    json_accept_resp = client.get("/", headers={"Accept": "application/json"})
                    self.assertEqual(json_accept_resp.status_code, 401)
                    self.assertEqual(json_accept_resp.get_json()["status"], "error")

                    login_page = client.get("/visitor-login")
                    self.assertEqual(login_page.status_code, 200)
                    self.assertEqual(login_page.headers.get("Cache-Control"), "no-store")
                    login_html = login_page.get_data(as_text=True)
                    self._extract_csrf_token(login_html)
                    self.assertIn("苏ICP备2026065932号-1", login_html)

                    health_resp = client.get("/healthz")
                    self.assertEqual(health_resp.status_code, 200)
                    self.assertEqual(health_resp.get_json(), {"status": "ok"})

                    static_resp = client.get("/static/css/style.css")
                    self.assertEqual(static_resp.status_code, 200)
                    static_resp.close()

                    admin_resp = client.get(self.app.config["ADMIN_LOGIN_PATH"])
                    self.assertEqual(admin_resp.status_code, 200)

    def test_password_verification_variants(self):
        self.app.config["BLOG_VISITOR_PASSWORD"] = ' "test-visitor-pass-000" '
        with self.app.app_context():
            self.assertTrue(verify_visitor_password("test-visitor-pass-000"))
            self.assertFalse(verify_visitor_password(""))

        os.environ["BLOG_VISITOR_PASSWORD"] = " env-visitor-secret "
        with self.app.app_context():
            self.assertTrue(verify_visitor_password("env-visitor-secret"))
            self.assertFalse(verify_visitor_password("test-visitor-pass-000"))
        os.environ.pop("BLOG_VISITOR_PASSWORD", None)

        self.app.config["BLOG_VISITOR_PASSWORD_HASH"] = generate_password_hash("hashed-visitor")
        self.app.config["BLOG_VISITOR_PASSWORD"] = "test-visitor-pass-000"
        with self.app.app_context():
            self.assertTrue(verify_visitor_password("hashed-visitor"))
            self.assertTrue(verify_visitor_password("test-visitor-pass-000"))

        self.app.config["BLOG_VISITOR_PASSWORD_HASH"] = "not-a-valid-hash"
        self.app.config["BLOG_VISITOR_PASSWORD"] = "test-visitor-pass-000"
        with self.app.app_context():
            self.assertTrue(verify_visitor_password("test-visitor-pass-000"))

    def test_csrf_and_wrong_password_and_valid_login_flow(self):
        self.app.config["BLOG_VISITOR_PASSWORD"] = "test-visitor-pass-000"
        self.app.config["BLOG_VISITOR_GATE_IN_TESTING"] = True

        with self.app.test_client() as client:
            missing_csrf = client.post("/visitor-login", data={"password": "test-visitor-pass-000"})
            self.assertEqual(missing_csrf.status_code, 403)

            login_page = client.get("/visitor-login")
            token = self._extract_csrf_token(login_page.get_data(as_text=True))

            bad_csrf = client.post(
                "/visitor-login",
                data={"csrf_token": "wrong-token", "password": "test-visitor-pass-000"},
            )
            self.assertEqual(bad_csrf.status_code, 403)

            wrong_pw = client.post(
                "/visitor-login",
                data={"csrf_token": token, "password": "wrong-password"},
            )
            self.assertEqual(wrong_pw.status_code, 200)
            self.assertEqual(wrong_pw.headers.get("Cache-Control"), "no-store")
            self.assertIn("访客密码不正确，请重试。", wrong_pw.get_data(as_text=True))

            still_blocked = client.get("/", follow_redirects=False)
            self.assertEqual(still_blocked.status_code, 302)

            ok_resp = client.post(
                "/visitor-login",
                data={
                    "csrf_token": token,
                    "password": "test-visitor-pass-000",
                    "next": "/poetry?tab=all",
                },
                follow_redirects=False,
            )
            self.assertEqual(ok_resp.status_code, 302)
            self.assertEqual(ok_resp.headers["Location"], "/poetry?tab=all")

            with client.session_transaction() as sess:
                self.assertTrue(sess.permanent)

            allowed = client.get("/")
            self.assertEqual(allowed.status_code, 200)

    def test_open_redirect_protection(self):
        self.app.config["BLOG_VISITOR_PASSWORD"] = "test-visitor-pass-000"
        self.app.config["BLOG_VISITOR_GATE_IN_TESTING"] = True

        bad_targets = (
            "https://evil.com",
            "//evil.com",
            "/\\evil.com",
            "/\tevil.com",
            "/visitor-login",
            "/visitor-login?next=/",
        )

        for target in bad_targets:
            with self.subTest(target=target):
                with self.app.test_client() as client:
                    resp = self._login_visitor(client, "test-visitor-pass-000", next_url=target)
                    self.assertEqual(resp.status_code, 302)
                    self.assertEqual(resp.headers["Location"], "/")

    def test_password_rotation_invalidates_existing_visitor_session(self):
        self.app.config["BLOG_VISITOR_PASSWORD"] = "test-visitor-pass-000"
        self.app.config["BLOG_VISITOR_GATE_IN_TESTING"] = True

        with self.app.test_client() as client:
            login_resp = self._login_visitor(client, "test-visitor-pass-000")
            self.assertEqual(login_resp.status_code, 302)
            self.assertEqual(client.get("/").status_code, 200)

            self.app.config["BLOG_VISITOR_PASSWORD"] = "rotated-secret"

            blocked = client.get("/", follow_redirects=False)
            self.assertEqual(blocked.status_code, 302)
            self.assertEqual(blocked.headers["Location"], "/visitor-login")

    def test_admin_login_bypasses_visitor_password(self):
        self.app.config["BLOG_VISITOR_PASSWORD"] = "test-visitor-pass-000"
        self.app.config["BLOG_ADMIN_PASSWORD"] = "admin-secret"
        self.app.config["BLOG_VISITOR_GATE_IN_TESTING"] = True

        with self.app.test_client() as client:
            admin_page = client.get(self.app.config["ADMIN_LOGIN_PATH"])
            self.assertEqual(admin_page.status_code, 200)
            token = self._extract_csrf_token(admin_page.get_data(as_text=True))

            login_resp = client.post(
                self.app.config["ADMIN_LOGIN_PATH"],
                data={"csrf_token": token, "password": "admin-secret"},
                follow_redirects=False,
            )
            self.assertEqual(login_resp.status_code, 302)

            root_resp = client.get("/")
            self.assertEqual(root_resp.status_code, 200)

    def test_rate_limit_isolation_and_reset(self):
        self.app.config["BLOG_VISITOR_PASSWORD"] = "test-visitor-pass-000"
        self.app.config["BLOG_VISITOR_GATE_IN_TESTING"] = True

        with self.app.test_client() as client_a, self.app.test_client() as client_b:
            login_a = client_a.get("/visitor-login", environ_base={"REMOTE_ADDR": "198.51.100.1"})
            token_a = self._extract_csrf_token(login_a.get_data(as_text=True))

            for _ in range(VISITOR_RATE_LIMIT_MAX_FAILURES):
                fail_resp = client_a.post(
                    "/visitor-login",
                    data={"csrf_token": token_a, "password": "wrong"},
                    environ_base={"REMOTE_ADDR": "198.51.100.1"},
                )
                self.assertEqual(fail_resp.status_code, 200)

            blocked_resp = client_a.post(
                "/visitor-login",
                data={"csrf_token": token_a, "password": "test-visitor-pass-000"},
                environ_base={"REMOTE_ADDR": "198.51.100.1"},
            )
            self.assertEqual(blocked_resp.status_code, 429)
            self.assertEqual(blocked_resp.headers.get("Cache-Control"), "no-store")
            self.assertIn("尝试次数过多，请稍后再试。", blocked_resp.get_data(as_text=True))

            # Different client IP is unaffected
            ok_b = self._login_visitor(
                client_b,
                "test-visitor-pass-000",
                environ_base={"REMOTE_ADDR": "198.51.100.2"},
            )
            self.assertEqual(ok_b.status_code, 302)
            self.assertEqual(ok_b.headers["Location"], "/")

        # Successful login clears failure counter before reaching the limit
        with self.app.test_client() as client_c:
            login_c = client_c.get("/visitor-login", environ_base={"REMOTE_ADDR": "198.51.100.3"})
            token_c = self._extract_csrf_token(login_c.get_data(as_text=True))

            for _ in range(VISITOR_RATE_LIMIT_MAX_FAILURES - 1):
                resp = client_c.post(
                    "/visitor-login",
                    data={"csrf_token": token_c, "password": "wrong"},
                    environ_base={"REMOTE_ADDR": "198.51.100.3"},
                )
                self.assertEqual(resp.status_code, 200)

            success_resp = client_c.post(
                "/visitor-login",
                data={"csrf_token": token_c, "password": "test-visitor-pass-000"},
                environ_base={"REMOTE_ADDR": "198.51.100.3"},
                follow_redirects=False,
            )
            self.assertEqual(success_resp.status_code, 302)

        with self.app.test_client() as client_c2:
            login_c2 = client_c2.get("/visitor-login", environ_base={"REMOTE_ADDR": "198.51.100.3"})
            token_c2 = self._extract_csrf_token(login_c2.get_data(as_text=True))
            for _ in range(VISITOR_RATE_LIMIT_MAX_FAILURES):
                resp = client_c2.post(
                    "/visitor-login",
                    data={"csrf_token": token_c2, "password": "wrong"},
                    environ_base={"REMOTE_ADDR": "198.51.100.3"},
                )
                self.assertEqual(resp.status_code, 200)

        # Loopback proxy appends real client IP to X-Forwarded-For tail
        with self.app.test_client() as client_proxy_a, self.app.test_client() as client_proxy_b:
            proxy_headers_a = {"X-Forwarded-For": "1.1.1.1, 203.0.113.10"}
            proxy_headers_b = {"X-Forwarded-For": "1.1.1.1, 203.0.113.11"}

            page_pa = client_proxy_a.get(
                "/visitor-login",
                headers=proxy_headers_a,
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            token_pa = self._extract_csrf_token(page_pa.get_data(as_text=True))

            for _ in range(VISITOR_RATE_LIMIT_MAX_FAILURES):
                resp = client_proxy_a.post(
                    "/visitor-login",
                    data={"csrf_token": token_pa, "password": "wrong"},
                    headers=proxy_headers_a,
                    environ_base={"REMOTE_ADDR": "127.0.0.1"},
                )
                self.assertEqual(resp.status_code, 200)

            blocked_pa = client_proxy_a.post(
                "/visitor-login",
                data={"csrf_token": token_pa, "password": "test-visitor-pass-000"},
                headers=proxy_headers_a,
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            self.assertEqual(blocked_pa.status_code, 429)

            ok_pb = self._login_visitor(
                client_proxy_b,
                "test-visitor-pass-000",
                headers=proxy_headers_b,
                environ_base={"REMOTE_ADDR": "127.0.0.1"},
            )
            self.assertEqual(ok_pb.status_code, 302)
            self.assertEqual(ok_pb.headers["Location"], "/")

        # Trusted proxy headers take first X-Forwarded-For IP or X-Real-IP
        self.app.config["BLOG_TRUST_PROXY_HEADERS"] = True
        with self.app.test_client() as client_trusted, self.app.test_client() as client_real_ip:
            trusted_headers = {"X-Forwarded-For": "198.51.100.77, 10.0.0.1"}
            page_trusted = client_trusted.get(
                "/visitor-login",
                headers=trusted_headers,
                environ_base={"REMOTE_ADDR": "10.0.0.2"},
            )
            token_trusted = self._extract_csrf_token(page_trusted.get_data(as_text=True))

            for _ in range(VISITOR_RATE_LIMIT_MAX_FAILURES):
                resp = client_trusted.post(
                    "/visitor-login",
                    data={"csrf_token": token_trusted, "password": "wrong"},
                    headers=trusted_headers,
                    environ_base={"REMOTE_ADDR": "10.0.0.2"},
                )
                self.assertEqual(resp.status_code, 200)

            blocked_trusted = client_trusted.post(
                "/visitor-login",
                data={"csrf_token": token_trusted, "password": "test-visitor-pass-000"},
                headers=trusted_headers,
                environ_base={"REMOTE_ADDR": "10.0.0.2"},
            )
            self.assertEqual(blocked_trusted.status_code, 429)

            ok_real_ip = self._login_visitor(
                client_real_ip,
                "test-visitor-pass-000",
                headers={"X-Real-IP": "198.51.100.88"},
                environ_base={"REMOTE_ADDR": "10.0.0.2"},
            )
            self.assertEqual(ok_real_ip.status_code, 302)
            self.assertEqual(ok_real_ip.headers["Location"], "/")


if __name__ == "__main__":
    unittest.main()
