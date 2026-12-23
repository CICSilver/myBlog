import json
import tempfile
import unittest
from pathlib import Path

from app import create_app
from app.auth import ADMIN_SESSION_KEY, CSRF_SESSION_KEY
from app.database import BodyMetric, DatabaseHelper, Workout
import app.health_archive as health_archive_module
from app.health_archive import load_health_checkups
from app.sqlite_store import SQLiteStore
import app.routes as routes_module


def _build_synthetic_checkup_fixture():
    """纯虚构脱敏体检测试夹具，严禁在公开仓库存放真实个人医疗数据。"""
    return {
        "meta": {
            "title": "示例三年体检档案",
            "latest_date": "2023-05-15",
            "institution": "示例综合体检中心",
            "compare_years": [
                {"date": "2021-05-10"},
                {"date": "2022-05-12"},
                {"date": "2023-05-15"},
            ],
            "anthropometrics": {
                "checkup_weight_kg": 68.0,
                "waist_milestone": {
                    "baseline_cm": 86.0,
                    "current_cm": 82.0,
                    "delta_cm": -4.0,
                },
            },
        },
        "lipid_reversal": {
            "eyebrow": "Three-Year Lipid Overview",
            "title": "示例代谢指标三年趋势",
            "lead": "通过规律运动与作息管理持续追踪四项血脂趋势。",
            "stress_test_tag": "饮食记录备注",
            "kfc_stress_test": "示例饮食测试记录：指标保持在参考范围内。",
            "series": [
                {
                    "code": "TG",
                    "name": "甘油三酯",
                    "subtitle": "甘油三酯",
                    "unit": "mmol/L",
                    "ref_line": 1.7,
                    "ref_text": "< 1.70",
                    "ref_direction": "max",
                    "badge": "下降达标",
                    "tone": "accent",
                    "note": "趋势持续改善并回到理想区间。",
                    "points": [
                        {"period": "2021.05", "value": 1.65, "display": "1.65", "flag": "normal"},
                        {"period": "2022.05", "value": 2.15, "display": "2.15 ↑", "flag": "high"},
                        {"period": "2023.05", "value": 1.12, "display": "1.12", "flag": "optimal"},
                    ],
                },
                {
                    "code": "LDL-C",
                    "name": "低密度脂蛋白",
                    "subtitle": "低密度脂蛋白",
                    "unit": "mmol/L",
                    "ref_line": 3.4,
                    "ref_text": "< 3.40",
                    "ref_direction": "max",
                    "badge": "回落达标",
                    "tone": "normal",
                    "note": "由临界高值回落至参考范围内。",
                    "points": [
                        {"period": "2021.05", "value": None, "display": "未测", "flag": "missing"},
                        {"period": "2022.05", "value": 3.65, "display": "3.65 ↑", "flag": "high"},
                        {"period": "2023.05", "value": 2.95, "display": "2.95", "flag": "optimal"},
                    ],
                },
                {
                    "code": "HDL-C",
                    "name": "高密度脂蛋白",
                    "subtitle": "高密度脂蛋白",
                    "unit": "mmol/L",
                    "ref_line": 1.0,
                    "ref_text": "> 1.00",
                    "ref_direction": "min",
                    "badge": "稳步提升",
                    "tone": "normal",
                    "note": "保护性指标保持良好。",
                    "points": [
                        {"period": "2021.05", "value": None, "display": "未测", "flag": "missing"},
                        {"period": "2022.05", "value": 1.18, "display": "1.18", "flag": "normal"},
                        {"period": "2023.05", "value": 1.42, "display": "1.42", "flag": "benign"},
                    ],
                },
                {
                    "code": "TC",
                    "name": "总胆固醇",
                    "subtitle": "总胆固醇",
                    "unit": "mmol/L",
                    "ref_line": 5.2,
                    "ref_text": "< 5.20",
                    "ref_direction": "max",
                    "badge": "全面达标",
                    "tone": "normal",
                    "note": "整体回落至安全参考区。",
                    "points": [
                        {"period": "2021.05", "value": 5.55, "display": "5.55 ↑", "flag": "high"},
                        {"period": "2022.05", "value": 5.30, "display": "5.30 ↑", "flag": "high"},
                        {"period": "2023.05", "value": 4.45, "display": "4.45", "flag": "optimal"},
                    ],
                },
            ],
            "vascular_proofs": [
                {"label": "心血管综合评估", "value": "低风险", "ref": "参考 正常", "detail": "影像检查未见明显异常"},
                {"label": "颈动脉超声", "value": "未见异常", "ref": "IMT 正常", "detail": "管壁光滑规则"},
            ],
        },
        "watch_list": {
            "eyebrow": "Watch List",
            "title": "日常随访与养护备忘",
            "renal_card": {
                "badge": "日常观察",
                "tag": "定期随访",
                "title": "示例饮水与常规复查项目",
                "urinalysis_badges": ["尿常规正常", "指标平稳", "定期随访"],
                "history_timeline": [
                    {"time": "2022-11-01", "event": "示例复查记录：状态平稳，维持年度随访"},
                ],
                "daily_rules": [
                    {"title": "规律补水", "desc": "每日保持充足饮水与均衡作息"},
                    {"title": "年度复查", "desc": "按体检计划完成年度常规超声复查"},
                ],
            },
            "benign_followups": [
                {
                    "badge": "年度随访",
                    "title": "常规随访观察项 A",
                    "finding": "示例影像描述：边界清晰，形态规则",
                    "plan": "年度超声常规复查",
                },
                {
                    "badge": "年度随访",
                    "title": "常规随访观察项 B",
                    "finding": "示例影像描述：大小稳定，无明显变化",
                    "plan": "按年度体检计划定期随访",
                },
            ],
        },
        "defense_matrix": {
            "eyebrow": "Defense Matrix",
            "title": "基础生化与代谢指标矩阵",
            "lead": "各项基础代谢与脏器生化指标概览。",
            "cards": [
                {
                    "category": "Glycemic",
                    "title": "糖代谢指标",
                    "status": "正常",
                    "metrics": [
                        {"name": "空腹血糖", "history": "", "value": "5.10", "unit": "mmol/L", "ref": "3.9-6.1"},
                        {"name": "糖化血红蛋白", "history": "", "value": "5.40%", "unit": "", "ref": "4.0-6.0%"},
                    ],
                    "footnote": "示例糖代谢参考备注",
                },
                {
                    "category": "Hepatic & Renal",
                    "title": "肝肾与血压",
                    "status": "正常",
                    "metrics": [
                        {"name": "ALT / AST", "history": "", "value": "18 / 21", "unit": "U/L", "ref": "0-40"},
                        {"name": "尿酸", "history": "", "value": "320", "unit": "μmol/L", "ref": "208-428"},
                        {"name": "肌酐", "history": "", "value": "74.0", "unit": "μmol/L", "ref": "57-97"},
                        {"name": "血压", "history": "", "value": "116/72", "unit": "mmHg", "ref": "<120/80"},
                    ],
                    "footnote": "示例肝肾基础备注",
                },
                {
                    "category": "Screening",
                    "title": "常规专项筛查",
                    "status": "阴性",
                    "metrics": [
                        {"name": "专项指标 A", "history": "", "value": "阴性", "unit": "", "ref": "正常"},
                        {"name": "常规超声筛查", "history": "", "value": "未见异常", "unit": "", "ref": "全项正常"},
                    ],
                    "footnote": "专项筛查均在正常范围",
                },
            ],
            "three_year_table": [
                {"item": "甘油三酯 (TG)", "y2021": "1.65", "y2024": "1.65", "y2025": "2.15 ↑", "y2026": "1.12", "unit": "mmol/L", "ref": "<1.70", "trend": "持续改善"},
                {"item": "高密度脂蛋白 (HDL-C)", "y2024": "未测", "y2025": "1.18", "y2026": "1.42", "unit": "mmol/L", "ref": ">1.00", "trend": "好脂垫高"},
            ],
        },
    }


def _unilateral(name, *triples):
    return {
        "name": name,
        "sets": [{"weight": w, "left": l, "right": r, "note": ""} for w, l, r in triples],
    }


class HealthCabinTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "health_test.sqlite3"
        self.store = SQLiteStore(str(self.db_path), create=True)
        self.db_helper = DatabaseHelper(store=self.store)

        # 始终使用隔离的纯虚构夹具，保证本地/线上测试一致且不依赖私人医疗文件
        self.original_health_data_path = health_archive_module.HEALTH_DATA_PATH
        fixture_path = Path(self.temp_dir.name) / "health_checkups.json"
        fixture_path.write_text(
            json.dumps(_build_synthetic_checkup_fixture(), ensure_ascii=False),
            encoding="utf-8",
        )
        health_archive_module.HEALTH_DATA_PATH = fixture_path

        self.app = create_app()
        self.app.config["TESTING"] = True
        self.original_db_helper = routes_module.dbHelper
        routes_module.dbHelper = self.db_helper

    def tearDown(self):
        routes_module.dbHelper = self.original_db_helper
        health_archive_module.HEALTH_DATA_PATH = self.original_health_data_path
        self.temp_dir.cleanup()

    def _login(self, client):
        with client.session_transaction() as sess:
            sess[ADMIN_SESSION_KEY] = True
            sess[CSRF_SESSION_KEY] = "health-csrf-token"

    def test_anonymous_access_redirects_to_login_without_leaking_medical_data(self):
        with self.app.test_client() as client:
            response = client.get("/health")
            body = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 302)
        self.assertIn(self.app.config["ADMIN_LOGIN_PATH"], response.headers.get("Location", ""))
        self.assertNotIn("1.12", body)
        self.assertNotIn("示例饮水与常规复查项目", body)
        self.assertNotIn("甘油三酯", body)

    def test_admin_session_renders_health_cabin_with_cover_and_private_cache(self):
        with self.app.test_client() as client:
            self._login(client)
            response = client.get("/health")
            html = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("Cache-Control"), "private, no-store")
        self.assertIn('class="home-cover"', html)
        self.assertIn('<span class="home-cover-section-title">体检</span>', html)
        self.assertIn("把流过的汗兑成血管里的清澈。", html)
        self.assertIn("css/health.css", html)
        self.assertNotIn("cdn.jsdelivr.net", html)
        self.assertNotIn("unpkg.com", html)
        self.assertNotIn("cdnjs.cloudflare.com", html)

    def test_three_year_lipid_reversal_and_native_svg_charts_rendered(self):
        with self.app.test_client() as client:
            self._login(client)
            html = client.get("/health").get_data(as_text=True)

        self.assertIn("示例代谢指标三年趋势", html)
        self.assertIn('class="health-overview-svg"', html)
        for code in ("TG", "LDL-C", "HDL-C", "TC"):
            self.assertIn(f'data-lipid-card="{code}"', html)

        for expected in (
            "1.65",
            "2.15 ↑",
            "1.12",
            "3.65 ↑",
            "2.95",
            "1.18",
            "1.42",
            "5.55 ↑",
            "4.45",
            "低风险",
            "管壁光滑规则",
        ):
            self.assertIn(expected, html)

    def test_glycemic_hepatic_renal_thyroid_and_oncology_matrix_rendered(self):
        with self.app.test_client() as client:
            self._login(client)
            html = client.get("/health").get_data(as_text=True)

        for expected in (
            "5.10",
            "5.40%",
            "18 / 21",
            "320",
            "74.0",
            "116/72",
            "常规超声筛查",
        ):
            self.assertIn(expected, html)

    def test_watch_list_and_benign_followups_rendered(self):
        with self.app.test_client() as client:
            self._login(client)
            html = client.get("/health").get_data(as_text=True)

        for expected in (
            "示例饮水与常规复查项目",
            "尿常规正常",
            "定期随访",
            "常规随访观察项 A",
            "常规随访观察项 B",
            "规律补水",
            "年度复查",
        ):
            self.assertIn(expected, html)

    def test_live_workouts_and_body_metrics_linkage(self):
        w1 = Workout(
            entry_date="2023-05-10",
            day_type="上肢",
            exercises=[
                _unilateral("卧推", (12.0, 10, 10), (12.0, 10, 10), (12.0, 10, 10)),
                _unilateral("侧平举", (5.0, 12, 12), (5.0, 12, 12), (5.0, 12, 12)),
            ],
            rpe=8,
            note="示例上肢训练记录",
        )
        w2 = Workout(
            entry_date="2023-05-11",
            day_type="下肢",
            exercises=[
                _unilateral("分腿蹲", (0, 8, 8), (0, 8, 8), (0, 8, 8)),
            ],
            note="示例下肢训练记录",
        )
        self.db_helper.save_workout(w1, "2023-05-10")
        self.db_helper.save_workout(w2, "2023-05-11")
        self.db_helper.save_body_metric(BodyMetric(measured_date="2023-04-01", weight_kg=69.5, waist_cm=86.0))
        self.db_helper.save_body_metric(BodyMetric(measured_date="2023-05-10", weight_kg=67.2, waist_cm=82.0))

        with self.app.test_client() as client:
            self._login(client)
            html = client.get("/health").get_data(as_text=True)

        self.assertIn("地板卧推 Floor Press", html)
        self.assertIn("12kg 3×10", html)
        self.assertIn("5kg 3×12", html)
        self.assertIn("示例上肢训练记录", html)
        self.assertIn("86 → 82", html)
        self.assertIn("67.2", html)
        self.assertIn("data-health-body-chart", html)

    def test_incline_bench_with_angles_renders_in_health_recomp(self):
        w = Workout(
            entry_date="2023-05-12",
            day_type="上肢",
            exercises=[{
                "name": "上斜卧推",
                "sets": [
                    {"weight": 11.5, "left": 7, "right": 7, "angle": 30, "note": "饭后"},
                    {"weight": 11.5, "left": 11, "right": 11, "angle": 15, "note": ""},
                ],
            }],
        )
        self.db_helper.save_workout(w, "2023-05-12")
        with self.app.test_client() as client:
            self._login(client)
            html = client.get("/health").get_data(as_text=True)

        self.assertIn("上斜卧推 30°/15° 11.5kg × 2组", html)
        self.assertIn("15° · 05-12 最佳记录", html)

    def test_empty_workouts_and_metrics_render_gracefully(self):
        with self.app.test_client() as client:
            self._login(client)
            response = client.get("/health")
            html = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        self.assertIn("当前还没有训练打卡记录。", html)
        self.assertNotIn("data-health-body-chart", html)

    def test_admin_bookmark_menu_and_scripts_js_have_health_navigation(self):
        js_path = Path(__file__).resolve().parents[1] / "static" / "js" / "scripts.js"
        js_text = js_path.read_text(encoding="utf-8")
        self.assertIn("function navigateToHealth()", js_text)
        self.assertIn("window.location.href = '/health';", js_text)

        with self.app.test_client() as client:
            anon_home = client.get("/").get_data(as_text=True)
            self.assertNotIn('onclick="navigateToHealth()">体检', anon_home)
            self.assertNotIn("data-admin-bookmark-menu", anon_home)

            self._login(client)
            admin_home = client.get("/").get_data(as_text=True)
            self.assertNotIn('onclick="navigateToHealth()">体检', admin_home)
            self.assertNotIn('onclick="navigateToViews()">浏览量', admin_home)
            self.assertNotIn("/manage/dnf-cards", admin_home)
            self.assertIn('onclick="navigateToFitness()">健身', admin_home)
            self.assertIn('onclick="navigateToManage()">管理', admin_home)

    def test_bidirectional_capsule_links_between_fitness_and_health(self):
        with self.app.test_client() as client:
            self._login(client)
            fitness_html = client.get("/fitness").get_data(as_text=True)
            health_html = client.get("/health").get_data(as_text=True)

        self.assertIn('class="body-archive-switch"', fitness_html)
        self.assertIn('href="/fitness"', fitness_html)
        self.assertIn('href="/health"', fitness_html)
        self.assertIn('aria-current="page">训练日志</a>', fitness_html)
        self.assertIn('>体检档案</a>', fitness_html)

        self.assertIn('class="body-archive-switch"', health_html)
        self.assertIn('href="/fitness"', health_html)
        self.assertIn('href="/health"', health_html)
        self.assertIn('>训练日志</a>', health_html)
        self.assertIn('aria-current="page">体检档案</a>', health_html)

    def test_health_checkups_json_data_integrity(self):
        data = load_health_checkups()
        years = [item["date"] for item in data["meta"]["compare_years"]]
        self.assertEqual(years, ["2021-05-10", "2022-05-12", "2023-05-15"])
        self.assertEqual(len(data["lipid_charts"]), 4)
        self.assertEqual(len(data["lipid_overview_svg"]["clusters"]), 4)
        tg_vals = [p["value"] for p in data["lipid_reversal"]["series"][0]["points"]]
        self.assertEqual(tg_vals, [1.65, 2.15, 1.12])

    def test_database_helper_get_all_body_metrics_alias(self):
        self.db_helper.save_body_metric(BodyMetric(measured_date="2023-05-01", weight_kg=67.5, waist_cm=82.0))
        all_metrics = self.db_helper.get_all_body_metrics()
        direct_metrics = self.db_helper.get_body_metrics()
        self.assertEqual(len(all_metrics), 1)
        self.assertEqual(all_metrics[0].to_dict(), direct_metrics[0].to_dict())


if __name__ == "__main__":
    unittest.main()
