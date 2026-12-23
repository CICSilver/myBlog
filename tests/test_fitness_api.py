import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app import create_app
from app.auth import (
    ADMIN_SESSION_KEY,
    CSRF_SESSION_KEY,
    FITNESS_API_READ_TOKEN_KEY,
    FITNESS_API_WRITE_TOKEN_KEY,
)
from app.content_history import list_history
import app.database as database_module
from app.database import BodyMetric, DatabaseHelper, Workout
from app.diary_policy import diary_date
import app.routes as routes_module
from app.sqlite_store import SQLiteStore


MANAGED_ENV_KEYS = (
    FITNESS_API_READ_TOKEN_KEY,
    FITNESS_API_WRITE_TOKEN_KEY,
    "BLOG_VISITOR_PASSWORD",
    "BLOG_VISITOR_PASSWORD_HASH",
    "BLOG_ADMIN_PASSWORD",
    "BLOG_ADMIN_PASSWORD_HASH",
)

READ_TOKEN = "fit-read-secret-token-001"
WRITE_TOKEN = "fit-write-secret-token-002"


class FitnessApiTest(unittest.TestCase):
    def setUp(self):
        self._saved_env = {key: os.environ.get(key) for key in MANAGED_ENV_KEYS}
        for key in MANAGED_ENV_KEYS:
            os.environ.pop(key, None)

        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "fitness_api_test.sqlite3"
        self.history_dir = Path(self.temp_dir.name) / "history"
        self.store = SQLiteStore(str(self.db_path), create=True)
        self.db_helper = DatabaseHelper(store=self.store)

        self.app = create_app()
        self.app.config["TESTING"] = True
        self.app.config["BLOG_CONTENT_HISTORY_DIR"] = str(self.history_dir)
        self.app.config["BLOG_VISITOR_PASSWORD"] = None
        self.app.config["BLOG_VISITOR_PASSWORD_HASH"] = None
        self.app.config["BLOG_VISITOR_GATE_IN_TESTING"] = False
        self.app.config[FITNESS_API_READ_TOKEN_KEY] = None
        self.app.config[FITNESS_API_WRITE_TOKEN_KEY] = None

        self.original_db_helper = routes_module.dbHelper
        routes_module.dbHelper = self.db_helper
        self.client = self.app.test_client()

    def tearDown(self):
        routes_module.dbHelper = self.original_db_helper
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.temp_dir.cleanup()

    def _today(self):
        return diary_date(datetime.now(ZoneInfo(self.app.config["BLOG_TIMEZONE"])))

    def _bearer(self, token):
        return {"Authorization": f"Bearer {token}"}

    def _enable_both_tokens(self):
        self.app.config[FITNESS_API_READ_TOKEN_KEY] = READ_TOKEN
        self.app.config[FITNESS_API_WRITE_TOKEN_KEY] = WRITE_TOKEN

    def _assert_no_store(self, response):
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")

    def test_disabled_when_no_tokens_configured(self):
        for method, path in (
            ("GET", "/api/fitness/ping"),
            ("GET", "/api/fitness/workouts"),
            ("POST", "/api/fitness/workouts"),
            ("POST", "/api/fitness/body"),
        ):
            with self.subTest(method=method, path=path):
                resp = self.client.open(path, method=method, headers=self._bearer("anything"))
                self.assertEqual(resp.status_code, 503)
                self._assert_no_store(resp)
                self.assertEqual(resp.get_json()["code"], "fitness_api_disabled")

    def test_auth_rejects_missing_wrong_query_and_admin_cookie(self):
        self._enable_both_tokens()

        # 无 Token
        resp = self.client.get("/api/fitness/ping")
        self.assertEqual(resp.status_code, 401)
        self._assert_no_store(resp)
        self.assertEqual(resp.headers.get("WWW-Authenticate"), 'Bearer realm="fitness-api"')
        self.assertEqual(resp.get_json()["code"], "unauthorized")

        # 错 Token
        resp = self.client.get("/api/fitness/ping", headers=self._bearer("wrong-token"))
        self.assertEqual(resp.status_code, 401)
        self._assert_no_store(resp)

        # URL query ?token= 不生效
        resp = self.client.get(f"/api/fitness/ping?token={READ_TOKEN}")
        self.assertEqual(resp.status_code, 401)
        resp = self.client.post(
            f"/api/fitness/body?token={WRITE_TOKEN}",
            json={"weight_kg": 64.0},
        )
        self.assertEqual(resp.status_code, 401)

        # 管理员 Cookie 不带 Bearer Token 仍被拒
        with self.client.session_transaction() as sess:
            sess[ADMIN_SESSION_KEY] = True
            sess[CSRF_SESSION_KEY] = "csrf-admin"
        self.assertEqual(self.client.get("/api/fitness/ping").status_code, 401)
        self.assertEqual(
            self.client.post(
                "/api/fitness/body",
                json={"weight_kg": 64.0},
                headers={"X-CSRF-Token": "csrf-admin"},
            ).status_code,
            401,
        )

        # 错误 Authorization 优先于正确的 X-Fitness-Token
        resp = self.client.get(
            "/api/fitness/ping",
            headers={
                "Authorization": "Bearer wrong-token",
                "X-Fitness-Token": READ_TOKEN,
            },
        )
        self.assertEqual(resp.status_code, 401)

        # 大小写不敏感 Bearer + 兼容 X-Fitness-Token
        ok_lower = self.client.get(
            "/api/fitness/ping",
            headers={"Authorization": f"  bearer   {READ_TOKEN}  "},
        )
        self.assertEqual(ok_lower.status_code, 200)
        self.assertEqual(ok_lower.get_json()["scope"], "read")

        ok_header = self.client.get(
            "/api/fitness/ping",
            headers={"X-Fitness-Token": WRITE_TOKEN},
        )
        self.assertEqual(ok_header.status_code, 200)
        self.assertEqual(ok_header.get_json()["scope"], "write")

        # HEAD 请求可用
        head_resp = self.client.head("/api/fitness/ping", headers=self._bearer(READ_TOKEN))
        self.assertEqual(head_resp.status_code, 200)
        self._assert_no_store(head_resp)

    def test_env_token_precedence_and_quote_stripping(self):
        self.app.config[FITNESS_API_READ_TOKEN_KEY] = ' "config-read" '
        os.environ[FITNESS_API_READ_TOKEN_KEY] = " 'env-read' "

        self.assertEqual(
            self.client.get("/api/fitness/ping", headers=self._bearer("config-read")).status_code,
            401,
        )
        resp = self.client.get("/api/fitness/ping", headers=self._bearer("env-read"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["scope"], "read")

    def test_only_read_or_only_write_token_modes(self):
        # 仅配置 READ_TOKEN：读可用，写对任何人都 403
        self.app.config[FITNESS_API_READ_TOKEN_KEY] = READ_TOKEN
        self.assertEqual(
            self.client.get("/api/fitness/ping", headers=self._bearer(READ_TOKEN)).status_code,
            200,
        )
        resp = self.client.post(
            "/api/fitness/body",
            json={"weight_kg": 64.0},
            headers=self._bearer(READ_TOKEN),
        )
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.get_json()["code"], "insufficient_scope")

        # 仅配置 WRITE_TOKEN：持该 Token 可读写
        self.app.config[FITNESS_API_READ_TOKEN_KEY] = None
        self.app.config[FITNESS_API_WRITE_TOKEN_KEY] = WRITE_TOKEN
        ping = self.client.get("/api/fitness/ping", headers=self._bearer(WRITE_TOKEN))
        self.assertEqual(ping.status_code, 200)
        self.assertEqual(ping.get_json()["scope"], "write")
        write_resp = self.client.post(
            "/api/fitness/body",
            json={"weight_kg": 64.5},
            headers=self._bearer(WRITE_TOKEN),
        )
        self.assertEqual(write_resp.status_code, 200)

    def test_visitor_gate_exempts_fitness_api_but_blocks_other_apis(self):
        self._enable_both_tokens()
        self.app.config["BLOG_VISITOR_PASSWORD"] = "visitor-secret-123"
        self.app.config["BLOG_VISITOR_GATE_IN_TESTING"] = True

        # 其他 API 仍被访客门禁拦下
        poetry_resp = self.client.get("/api/poetry/daily")
        self.assertEqual(poetry_resp.status_code, 401)
        self.assertIn("访客密码", poetry_resp.get_json()["message"])

        # 健身 API 豁免访客门禁，持 READ / WRITE Token 可直接调通
        for token, expected_scope in ((READ_TOKEN, "read"), (WRITE_TOKEN, "write")):
            resp = self.client.get("/api/fitness/ping", headers=self._bearer(token))
            self.assertEqual(resp.status_code, 200)
            self._assert_no_store(resp)
            self.assertEqual(resp.get_json()["scope"], expected_scope)

        # 不带 Token 访问健身 API 走健身 API 自己的 401，而不是访客密码提示
        unauth = self.client.get("/api/fitness/ping")
        self.assertEqual(unauth.status_code, 401)
        self.assertEqual(unauth.get_json()["code"], "unauthorized")

    def test_namespace_before_request_guards_unknown_paths_and_methods_with_json(self):
        # 未配置 Token：未注册路径和不支持方法均返回 503 JSON
        for method, path in (
            ("GET", "/api/fitness"),
            ("GET", "/api/fitness/unknown"),
            ("DELETE", "/api/fitness/workouts/2026-01-01"),
        ):
            with self.subTest(phase="disabled", method=method, path=path):
                resp = self.client.open(path, method=method)
                self.assertEqual(resp.status_code, 503)
                self.assertEqual(resp.mimetype, "application/json")
                self._assert_no_store(resp)
                self.assertEqual(resp.get_json()["code"], "fitness_api_disabled")

        # 开启访客门禁并配置双 Token：无 Token 访问未知子路径/DELETE 均返 401 JSON，不落入 HTML 404
        self._enable_both_tokens()
        self.app.config["BLOG_VISITOR_PASSWORD"] = "visitor-secret-123"
        self.app.config["BLOG_VISITOR_GATE_IN_TESTING"] = True

        for method, path in (
            ("GET", "/api/fitness"),
            ("GET", "/api/fitness/unknown"),
            ("DELETE", "/api/fitness/workouts/2026-01-01"),
        ):
            with self.subTest(phase="unauth", method=method, path=path):
                resp = self.client.open(path, method=method)
                self.assertEqual(resp.status_code, 401)
                self.assertEqual(resp.mimetype, "application/json")
                self._assert_no_store(resp)
                self.assertEqual(resp.headers.get("WWW-Authenticate"), 'Bearer realm="fitness-api"')
                self.assertEqual(resp.get_json()["code"], "unauthorized")

        # 携带有效 Token 访问未知子路径返 JSON 404 + no-store
        for token in (READ_TOKEN, WRITE_TOKEN):
            for path in ("/api/fitness", "/api/fitness/unknown"):
                with self.subTest(phase="not_found", token=token, path=path):
                    resp = self.client.get(path, headers=self._bearer(token))
                    self.assertEqual(resp.status_code, 404)
                    self.assertEqual(resp.mimetype, "application/json")
                    self._assert_no_store(resp)
                    self.assertEqual(resp.get_json()["code"], "not_found")
                    self.assertEqual(resp.get_json()["message"], "未找到该健身 API 接口。")

        # 携带有效 Token 使用 DELETE 返 JSON 405 + no-store
        for token in (READ_TOKEN, WRITE_TOKEN):
            for path in ("/api/fitness/workouts/2026-01-01", "/api/fitness/body/2026-01-01"):
                with self.subTest(phase="method_not_allowed", token=token, path=path):
                    resp = self.client.delete(path, headers=self._bearer(token))
                    self.assertEqual(resp.status_code, 405)
                    self.assertEqual(resp.mimetype, "application/json")
                    self._assert_no_store(resp)
                    self.assertEqual(resp.get_json()["code"], "method_not_allowed")
                    self.assertEqual(
                        resp.get_json()["message"], "该健身 API 接口不支持当前请求方法。"
                    )

    def test_read_token_can_read_all_get_endpoints_but_cannot_write(self):
        self._enable_both_tokens()
        today_iso = self._today().isoformat()
        past_iso = (self._today() - timedelta(days=5)).isoformat()

        with self.app.app_context():
            self.db_helper.save_workout(
                Workout(
                    entry_date=past_iso,
                    day_type="下肢",
                    exercises=[
                        {"name": "深蹲", "sets": [{"weight": 10.0, "left": 12, "right": None, "note": ""}]},
                    ],
                    rpe=7,
                    note="过去一次腿",
                    created_at="2026-01-01T10:00:00+08:00",
                    updated_at="2026-01-01T10:00:00+08:00",
                ),
                past_iso,
            )
            self.db_helper.save_body_metric(
                BodyMetric(measured_date=past_iso, weight_kg=64.2, waist_cm=82.5, note="晨起")
            )

        headers = self._bearer(READ_TOKEN)

        ping = self.client.get("/api/fitness/ping", headers=headers)
        self.assertEqual(ping.status_code, 200)
        self._assert_no_store(ping)
        self.assertEqual(ping.get_json()["scope"], "read")
        self.assertEqual(ping.get_json()["today"], today_iso)
        self.assertEqual(ping.get_json()["timezone"], self.app.config["BLOG_TIMEZONE"])

        schema = self.client.get("/api/fitness/schema", headers=headers)
        self.assertEqual(schema.status_code, 200)
        self._assert_no_store(schema)
        schema_data = schema.get_json()
        self.assertIn("limits", schema_data)
        self.assertIn("上斜卧推", schema_data["angled_movements"])
        self.assertIn("训练", schema_data["day_types"])
        self.assertIn("bilateral", schema_data["kinds"])
        self.assertIn("unilateral", schema_data["kinds"])
        self.assertIn("bodyweight", schema_data["kinds"])
        self.assertIn("static", schema_data["kinds"])

        summary = self.client.get("/api/fitness/summary?recent=5&body_limit=5", headers=headers)
        self.assertEqual(summary.status_code, 200)
        self._assert_no_store(summary)
        summary_data = summary.get_json()
        self.assertEqual(summary_data["status"], "ok")
        self.assertIsNone(summary_data["today_workout"])
        self.assertEqual(len(summary_data["recent_workouts"]), 1)
        self.assertEqual(summary_data["latest_body"]["weight"]["weight_kg"], 64.2)
        self.assertEqual(summary_data["latest_body"]["waist"]["waist_cm"], 82.5)
        self.assertIsNone(summary_data["latest_body"]["plank"])

        workouts_resp = self.client.get("/api/fitness/workouts", headers=headers)
        self.assertEqual(workouts_resp.status_code, 200)
        self._assert_no_store(workouts_resp)
        self.assertEqual(workouts_resp.get_json()["count"], 1)
        self.assertEqual(workouts_resp.get_json()["workouts"][0]["entry_date"], past_iso)
        self.assertEqual(workouts_resp.get_json()["workouts"][0]["totals"]["volume"], 120.0)

        detail = self.client.get(f"/api/fitness/workouts/{past_iso}", headers=headers)
        self.assertEqual(detail.status_code, 200)
        self._assert_no_store(detail)
        self.assertEqual(detail.get_json()["workout"]["note"], "过去一次腿")
        self.assertEqual(detail.get_json()["body_metric"]["weight_kg"], 64.2)

        missing = self.client.get("/api/fitness/workouts/2020-01-01", headers=headers)
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.get_json()["code"], "not_found")

        body_resp = self.client.get("/api/fitness/body", headers=headers)
        self.assertEqual(body_resp.status_code, 200)
        self._assert_no_store(body_resp)
        self.assertEqual(body_resp.get_json()["count"], 1)

        # 全部写接口均返回 403 insufficient_scope
        for method, path, payload in (
            ("POST", "/api/fitness/workouts", {"day_type": "休息", "exercises": []}),
            ("PUT", f"/api/fitness/workouts/{past_iso}", {"day_type": "休息", "exercises": []}),
            ("POST", "/api/fitness/body", {"weight_kg": 63.0}),
            ("PUT", f"/api/fitness/body/{past_iso}", {"waist_cm": 81.0}),
        ):
            with self.subTest(method=method, path=path):
                resp = self.client.open(path, method=method, json=payload, headers=headers)
                self.assertEqual(resp.status_code, 403)
                self._assert_no_store(resp)
                self.assertEqual(resp.get_json()["code"], "insufficient_scope")

        # 不提供 DELETE 接口
        self.assertEqual(
            self.client.delete(
                f"/api/fitness/workouts/{past_iso}", headers=self._bearer(WRITE_TOKEN)
            ).status_code,
            405,
        )
        self.assertEqual(
            self.client.delete(
                f"/api/fitness/body/{past_iso}", headers=self._bearer(WRITE_TOKEN)
            ).status_code,
            405,
        )

    def test_write_token_workout_lifecycle_aliases_angles_and_snapshots(self):
        self._enable_both_tokens()
        headers = self._bearer(WRITE_TOKEN)
        today = self._today()
        today_iso = today.isoformat()
        past_iso = (today - timedelta(days=3)).isoformat()
        future_iso = (today + timedelta(days=1)).isoformat()

        # 1. 写入当天训练（含 bilateral/bodyweight reps 别名 + 上斜卧推 angle + 联动体重）
        create_today = self.client.post(
            "/api/fitness/workouts",
            headers=headers,
            json={
                "day_type": "训练",
                "rpe": 8,
                "note": "API 录入",
                "weight_kg": 63.8,
                "exercises": [
                    {"name": "深蹲", "sets": [{"weight": 10, "reps": 12}]},
                    {"name": "俯卧撑", "sets": [{"reps": 15, "variant": "标准"}]},
                    {"name": "上斜卧推", "sets": [{"weight": 11.5, "left": 8, "right": 8, "angle": 30}]},
                    {"name": "平板支撑", "sets": [{"seconds": 60}]},
                ],
            },
        )
        self.assertEqual(create_today.status_code, 200)
        self._assert_no_store(create_today)
        body = create_today.get_json()
        self.assertEqual(body["operation"], "inserted")
        self.assertEqual(body["workout"]["entry_date"], today_iso)
        # 落库字段仍为原生 left/right，不出现 reps 字段
        squat_set = body["workout"]["exercises"][0]["sets"][0]
        self.assertEqual(squat_set["left"], 12)
        self.assertIsNone(squat_set["right"])
        self.assertNotIn("reps", squat_set)
        pushup_set = body["workout"]["exercises"][1]["sets"][0]
        self.assertEqual(pushup_set["left"], 15)
        self.assertIsNone(pushup_set["right"])
        incline_set = body["workout"]["exercises"][2]["sets"][0]
        self.assertEqual(incline_set["angle"], 30)
        self.assertEqual(body["totals"]["volume"], 10 * 12 + 11.5 * 16)

        # 2. 补录过去日期训练
        create_past = self.client.post(
            "/api/fitness/workouts",
            headers=headers,
            json={
                "entry_date": past_iso,
                "day_type": "上肢",
                "exercises": [{"name": "弯举", "sets": [{"weight": 8, "left": 10, "right": 10}]}],
                "note": "补录记录",
            },
        )
        self.assertEqual(create_past.status_code, 200)
        self.assertEqual(create_past.get_json()["operation"], "inserted")
        original_created_at = create_past.get_json()["workout"]["created_at"]
        self.assertTrue(original_created_at)
        self.assertEqual(create_past.get_json()["message"], "训练记录保存成功。")

        # 3. 更新已有历史训练：保留 created_at 且成对触发 pre/post 快照（content_history 按内容哈希去重）
        before_entries = list_history(str(self.history_dir), limit=100)
        before_count = len(before_entries)
        captured_reasons = []
        orig_snapshot = database_module._snapshot_history

        def _spy_snapshot(reason, store=None):
            captured_reasons.append(reason)
            return orig_snapshot(reason, store=store)

        with patch("app.database._snapshot_history", side_effect=_spy_snapshot):
            update_past = self.client.put(
                f"/api/fitness/workouts/{past_iso}",
                headers=headers,
                json={
                    "day_type": "上肢",
                    "exercises": [{"name": "弯举", "sets": [{"weight": 8, "left": 12, "right": 11}]}],
                    "note": "修正次数",
                },
            )
        self.assertEqual(update_past.status_code, 200)
        updated = update_past.get_json()
        self.assertEqual(updated["operation"], "updated")
        self.assertEqual(updated["workout"]["created_at"], original_created_at)
        self.assertEqual(updated["workout"]["note"], "修正次数")
        self.assertEqual(updated["message"], "训练记录更新成功。")
        self.assertEqual(captured_reasons, ["pre-update-workout", "post-update-workout"])

        entries = list_history(str(self.history_dir), limit=100)
        self.assertGreaterEqual(len(entries), before_count + 1)
        self.assertEqual(entries[0]["reason"], "post-update-workout")

        # 4. 拒绝未来日期与早于 2000 年
        self.assertEqual(
            self.client.post(
                "/api/fitness/workouts",
                headers=headers,
                json={"entry_date": future_iso, "day_type": "休息", "exercises": []},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.put(
                f"/api/fitness/workouts/{future_iso}",
                headers=headers,
                json={"day_type": "休息", "exercises": []},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.put(
                "/api/fitness/workouts/1999-12-31",
                headers=headers,
                json={"day_type": "休息", "exercises": []},
            ).status_code,
            400,
        )

        # 5. PUT 路径与 body 日期不一致 -> 400
        self.assertEqual(
            self.client.put(
                f"/api/fitness/workouts/{past_iso}",
                headers=headers,
                json={"entry_date": today_iso, "day_type": "休息", "exercises": []},
            ).status_code,
            400,
        )

        # 6. 拒绝单侧动作仅传 reps
        uni_reps = self.client.post(
            "/api/fitness/workouts",
            headers=headers,
            json={
                "entry_date": (today - timedelta(days=4)).isoformat(),
                "day_type": "上肢",
                "exercises": [{"name": "弯举", "sets": [{"weight": 8, "reps": 10}]}],
            },
        )
        self.assertEqual(uni_reps.status_code, 400)
        self.assertIn("left", uni_reps.get_json()["message"])

        # 7. 拒绝未知动作、越界数值、bool 值
        bad_cases = (
            {"day_type": "上肢", "exercises": [{"name": "未知动作", "sets": [{"weight": 8, "left": 10}]}]},
            {"day_type": "下肢", "exercises": [{"name": "深蹲", "sets": [{"weight": 500, "left": 10}]}]},
            {"day_type": "下肢", "exercises": [{"name": "深蹲", "sets": [{"weight": 10, "left": True}]}]},
            {"day_type": "休息", "exercises": [], "rpe": True},
        )
        for bad in bad_cases:
            with self.subTest(bad=bad):
                resp = self.client.post("/api/fitness/workouts", headers=headers, json=bad)
                self.assertEqual(resp.status_code, 400)

        # 8. 联动身体数据越界时训练也不应落库（无半成功）
        atomic_date = (today - timedelta(days=10)).isoformat()
        bad_body = self.client.post(
            "/api/fitness/workouts",
            headers=headers,
            json={
                "entry_date": atomic_date,
                "day_type": "休息",
                "exercises": [],
                "weight_kg": 999,
            },
        )
        self.assertEqual(bad_body.status_code, 400)
        self.assertIsNone(self.db_helper.get_workout_by_date(atomic_date))

    def test_write_token_body_metric_merge_and_snapshots(self):
        self._enable_both_tokens()
        headers = self._bearer(WRITE_TOKEN)
        today = self._today()
        past_iso = (today - timedelta(days=2)).isoformat()
        future_iso = (today + timedelta(days=1)).isoformat()

        captured_reasons = []
        orig_snapshot = database_module._snapshot_history

        def _spy_snapshot(reason, store=None):
            captured_reasons.append(reason)
            return orig_snapshot(reason, store=store)

        with patch("app.database._snapshot_history", side_effect=_spy_snapshot):
            # 早上记录体重
            r1 = self.client.post(
                "/api/fitness/body",
                headers=headers,
                json={"measured_date": past_iso, "weight_kg": 64.5, "note": "空腹"},
            )
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r1.get_json()["operation"], "inserted")
            self.assertEqual(r1.get_json()["metric"]["weight_kg"], 64.5)
            self.assertIsNone(r1.get_json()["metric"]["waist_cm"])
            self.assertEqual(r1.get_json()["metric"]["note"], "空腹")

            # 晚上补充同日腰围，不覆盖体重与备注
            r2 = self.client.put(
                f"/api/fitness/body/{past_iso}",
                headers=headers,
                json={"waist_cm": 82.0},
            )
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.get_json()["operation"], "updated")
            merged = r2.get_json()["metric"]
            self.assertEqual(merged["weight_kg"], 64.5)
            self.assertEqual(merged["waist_cm"], 82.0)
            self.assertEqual(merged["note"], "空腹")

            # 已有记录时允许仅更新 note
            r3 = self.client.put(
                f"/api/fitness/body/{past_iso}",
                headers=headers,
                json={"note": "晨起空腹复核"},
            )
            self.assertEqual(r3.status_code, 200)
            self.assertEqual(r3.get_json()["metric"]["note"], "晨起空腹复核")
            self.assertEqual(r3.get_json()["metric"]["weight_kg"], 64.5)
            self.assertEqual(r3.get_json()["metric"]["waist_cm"], 82.0)

        # 检查身体数据快照已成对触发并真实落盘（相同哈希由 content_history 自动去重）
        self.assertEqual(
            captured_reasons,
            [
                "pre-insert-body-metric",
                "post-insert-body-metric",
                "pre-update-body-metric",
                "post-update-body-metric",
                "pre-update-body-metric",
                "post-update-body-metric",
            ],
        )
        reasons = {entry["reason"] for entry in list_history(str(self.history_dir), limit=100)}
        self.assertIn("pre-insert-body-metric", reasons)
        self.assertIn("post-insert-body-metric", reasons)
        self.assertIn("post-update-body-metric", reasons)

        # 拒绝未来日期、空载荷与日期冲突
        self.assertEqual(
            self.client.post(
                "/api/fitness/body",
                headers=headers,
                json={"measured_date": future_iso, "weight_kg": 64.0},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post("/api/fitness/body", headers=headers, json={}).status_code,
            400,
        )
        self.assertEqual(
            self.client.put(
                f"/api/fitness/body/{past_iso}",
                headers=headers,
                json={"measured_date": today.isoformat(), "weight_kg": 64.0},
            ).status_code,
            400,
        )

        # 列表按日期倒序
        older_iso = (today - timedelta(days=5)).isoformat()
        self.client.post(
            "/api/fitness/body",
            headers=headers,
            json={"entry_date": older_iso, "weight_kg": 65.0},
        )
        listing = self.client.get("/api/fitness/body", headers=self._bearer(READ_TOKEN))
        self.assertEqual(listing.status_code, 200)
        dates = [item["measured_date"] for item in listing.get_json()["metrics"]]
        self.assertEqual(dates, [past_iso, older_iso])

    def test_query_filters_and_invalid_parameters(self):
        self._enable_both_tokens()
        r_headers = self._bearer(READ_TOKEN)
        w_headers = self._bearer(WRITE_TOKEN)

        for d, dt in (
            ("2025-11-10", "上肢"),
            ("2025-11-20", "下肢"),
            ("2025-12-05", "休息"),
        ):
            resp = self.client.post(
                "/api/fitness/workouts",
                headers=w_headers,
                json={
                    "entry_date": d,
                    "day_type": dt,
                    "exercises": []
                    if dt == "休息"
                    else [{"name": "深蹲" if dt == "下肢" else "弯举", "sets": [{"weight": 8, "left": 10, "right": 10}]}],
                },
            )
            self.assertEqual(resp.status_code, 200)

        # month 过滤
        nov = self.client.get("/api/fitness/workouts?month=2025-11", headers=r_headers).get_json()
        self.assertEqual([w["entry_date"] for w in nov["workouts"]], ["2025-11-20", "2025-11-10"])

        # start / end + month 交集过滤
        inter = self.client.get(
            "/api/fitness/workouts?month=2025-11&start=2025-11-15", headers=r_headers
        ).get_json()
        self.assertEqual([w["entry_date"] for w in inter["workouts"]], ["2025-11-20"])

        # day_type 过滤
        rest = self.client.get("/api/fitness/workouts?day_type=休息", headers=r_headers).get_json()
        self.assertEqual([w["entry_date"] for w in rest["workouts"]], ["2025-12-05"])

        # 非法查询参数返回 400
        for bad_url in (
            "/api/fitness/workouts?month=2025-13",
            "/api/fitness/workouts?start=2025-12-01&end=2025-11-01",
            "/api/fitness/workouts?limit=0",
            "/api/fitness/workouts?limit=999",
            "/api/fitness/workouts/not-a-date",
            "/api/fitness/summary?year=9999",
            "/api/fitness/summary?recent=0",
            "/api/fitness/summary?body_limit=500",
            "/api/fitness/body?start=2025-12-01&end=2025-11-01",
            "/api/fitness/body?limit=0",
        ):
            with self.subTest(url=bad_url):
                self.assertEqual(self.client.get(bad_url, headers=r_headers).status_code, 400)

    def test_database_save_workout_default_still_rejects_past_date(self):
        today_iso = self._today().isoformat()
        past_iso = (self._today() - timedelta(days=1)).isoformat()
        w = Workout(entry_date=past_iso, day_type="休息", exercises=[])
        with self.app.app_context():
            with self.assertRaises(ValueError):
                self.db_helper.save_workout(w, today_iso)


if __name__ == "__main__":
    unittest.main()
