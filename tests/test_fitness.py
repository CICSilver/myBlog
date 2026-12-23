import importlib.util
import re
import unittest
from datetime import date
from pathlib import Path

from app import create_app
from app.auth import ADMIN_SESSION_KEY, CSRF_SESSION_KEY
from app.database import BodyMetric, Workout
from app.fitness_activity import activity_summary, build_body_chart, build_chart
from app.fitness_model import (
    ANGLE_STEPS,
    ANGLED_MOVEMENTS,
    MOVEMENT_KIND,
    MOVEMENT_PART,
    balance,
    exercise_totals,
    movement_kind,
    records,
    set_runs,
    trend_points,
    workout_totals,
)
import app.routes as routes_module


def workout(entry_date, day_type, exercises, **extra):
    return Workout(entry_date=entry_date, day_type=day_type, exercises=exercises, **extra)


def bilateral(name, *pairs):
    return {"name": name, "sets": [{"weight": w, "left": r, "right": None} for w, r in pairs]}


def unilateral(name, *triples):
    return {"name": name, "sets": [{"weight": w, "left": l, "right": r} for w, l, r in triples]}


def bodyweight(name, *reps):
    return {"name": name, "sets": [{"weight": None, "left": count, "right": None} for count in reps]}


class FitnessModelTest(unittest.TestCase):
    def test_bilateral_reps_are_the_whole_set(self):
        totals = exercise_totals(bilateral("深蹲", (10, 15), (10, 12)))
        self.assertEqual(totals["volume"], 10 * 15 + 10 * 12)
        self.assertEqual(totals["reps"], 27)

    def test_unilateral_reps_are_counted_per_side(self):
        totals = exercise_totals(unilateral("弯举", (8, 11, 11), (8, 5, 6)))
        self.assertEqual(totals["volume"], 8 * 22 + 8 * 11)
        self.assertEqual((totals["left"], totals["right"]), (16, 17))

    def test_static_holds_have_seconds_and_no_volume(self):
        totals = exercise_totals({"name": "平板支撑", "sets": [{"seconds": 43}, {"seconds": 57}]})
        self.assertEqual(totals["seconds"], 100)
        self.assertIsNone(totals["volume"])

    def test_a_missing_weight_makes_the_volume_unknown_not_zero(self):
        totals = exercise_totals(unilateral("划船", (None, 8, 8), (10, 8, 8)))
        self.assertIsNone(totals["volume"])
        # 次数照样算得出来，缺的只是重量。
        self.assertEqual((totals["left"], totals["right"]), (16, 16))

    def test_one_sided_set_only_counts_the_side_that_trained(self):
        totals = exercise_totals(unilateral("抬腕", (6.5, None, 15), (6.5, 15, None)))
        self.assertEqual((totals["left"], totals["right"]), (15, 15))
        self.assertEqual(totals["volume"], 6.5 * 15 * 2)

    def test_workout_volume_is_unknown_when_any_exercise_is(self):
        session = workout("2026-09-06", "上肢", [
            unilateral("弯举", (8, 10, 10)),
            unilateral("划船", (None, 8, 8)),
        ])
        self.assertIsNone(workout_totals(session)["volume"])
        self.assertTrue(workout_totals(session)["partial"])
        self.assertEqual(workout_totals(session)["sets"], 2)

    def test_balance_reports_the_side_that_is_ahead(self):
        rows = balance([workout("2026-09-18", "上肢", [unilateral("弯举", (8, 90, 110))])])
        self.assertEqual(rows[0]["name"], "弯举")
        self.assertEqual((rows[0]["left"], rows[0]["right"]), (90, 110))
        self.assertEqual(rows[0]["bias"], 20)   # 右侧领先 20 个百分点
        self.assertTrue(rows[0]["off"])

    def test_flye_is_logged_one_side_at_a_time(self):
        totals = exercise_totals(unilateral("飞鸟", (5.5, 12, 12)))
        self.assertEqual(movement_kind("飞鸟"), "unilateral")
        self.assertEqual(movement_kind("反向飞鸟"), "unilateral")
        self.assertEqual(movement_kind("侧平举"), "unilateral")
        self.assertEqual(movement_kind("肩外旋"), "unilateral")
        self.assertEqual(totals["reps"], 24)          # 左右各 12
        self.assertEqual(totals["volume"], 5.5 * 24)

    def test_bodyweight_reps_count_but_carry_no_volume(self):
        # 俯卧撑没有重量可填，所以容量是 None——这跟"忘了记重量"不是一回事。
        totals = exercise_totals(bodyweight("俯卧撑", 20, 18))
        self.assertEqual(movement_kind("俯卧撑"), "bodyweight")
        self.assertEqual(totals["reps"], 38)
        self.assertIsNone(totals["volume"])
        self.assertEqual([run["weight"] for run in totals["runs"]], [None])

    def test_runs_keep_the_order_the_sets_were_done_in(self):
        # 先 10 kg 再降到 8 kg 的递减组：按重量排序的话就看不出是先重后轻了。
        runs = set_runs(unilateral("弯举", (10, 8, 8), (8, 8, 8), (8, 6, 10)))
        self.assertEqual([run["weight"] for run in runs], [10, 8])
        self.assertEqual([len(run["sets"]) for run in runs], [1, 2])
        self.assertEqual((runs[1]["sets"][1]["left"], runs[1]["sets"][1]["right"]), (6, 10))

    def test_only_adjacent_sets_share_a_run(self):
        runs = set_runs(bilateral("深蹲", (8, 12), (10, 10), (8, 12)))
        self.assertEqual([run["weight"] for run in runs], [8, 10, 8])

    def test_a_set_without_a_weight_is_its_own_run(self):
        runs = set_runs(unilateral("划船", (None, 8, 8), (10, 8, 8), (10, 8, 7)))
        self.assertEqual([run["weight"] for run in runs], [None, 10])

    def test_bodyweight_runs_split_on_the_variant_and_the_added_load(self):
        runs = set_runs({"name": "俯卧撑", "sets": [
            {"weight": None, "left": 15, "variant": "标准"},
            {"weight": None, "left": 12},                     # 没写做法就是标准
            {"weight": None, "left": 10, "variant": "窄距"},
            {"weight": 5, "left": 8, "variant": "负重"},
            {"weight": 10, "left": 5, "variant": "负重"},
        ]})
        self.assertEqual([(run["variant"], run["weight"], len(run["sets"])) for run in runs],
                         [("标准", None, 2), ("窄距", None, 1), ("负重", 5, 1), ("负重", 10, 1)])

    def test_static_holds_are_one_run(self):
        runs = set_runs({"name": "平板支撑", "sets": [{"seconds": 43}, {"seconds": 57}]})
        self.assertEqual(len(runs), 1)
        self.assertEqual([entry["seconds"] for entry in runs[0]["sets"]], [43, 57])

    def test_bodyweight_does_not_drag_the_day_into_unknown(self):
        # 关键的一条：哑铃动作算得出容量的那天，不能因为顺手做了几组
        # 俯卧撑就整天变成"容量未记录"。静力动作本来就是这么处理的。
        session = workout("2026-09-21", "上肢", [
            bilateral("深蹲", (10, 15)),
            bodyweight("俯卧撑", 20),
        ])
        totals = workout_totals(session)
        self.assertEqual(totals["volume"], 150)
        self.assertFalse(totals["partial"])
        self.assertEqual(totals["sets"], 2)

    def test_the_bodyweight_record_is_the_biggest_set(self):
        best = dict(records([workout("2026-09-21", "上肢", [bodyweight("俯卧撑", 15, 22, 18)])]))
        self.assertEqual(best["俯卧撑"]["reps"], 22)
        self.assertIsNone(best["俯卧撑"]["weight"])
        self.assertEqual(best["俯卧撑"]["unit"], "次")

    def test_a_unilateral_record_needs_both_sides(self):
        best = dict(records([workout("2026-09-18", "上肢", [unilateral("卧推", (10, 14, 8))])]))
        # 强侧做到 14 次也不算数，纪录停在弱侧的 8 次。
        self.assertEqual(best["卧推"]["reps"], 8)
        self.assertEqual(best["卧推"]["weight"], 10)

    def test_trend_skips_sessions_whose_volume_is_unknown(self):
        sessions = [
            workout("2026-09-01", "下肢", [bilateral("深蹲", (10, 10))]),          # 100
            workout("2026-09-03", "下肢", [bilateral("深蹲", (None, 10))]),        # 未知
            workout("2026-09-05", "下肢", [bilateral("深蹲", (10, 20))]),          # 200
            workout("2026-09-07", "下肢", [bilateral("深蹲", (10, 30))]),          # 300
        ]
        points = trend_points(sessions, window=3)
        self.assertEqual([point["date"] for point in points], ["2026-09-07"])
        self.assertEqual(points[0]["value"], 200.0)

    def test_straight_arm_pullover_is_registered_and_synced_with_frontend(self):
        self.assertEqual(MOVEMENT_KIND.get("直臂上拉"), "bilateral")
        self.assertEqual(MOVEMENT_PART.get("直臂上拉"), "上肢")
        totals = exercise_totals(bilateral("直臂上拉", (11.5, 10), (10.0, 10)))
        self.assertEqual(totals["kind"], "bilateral")
        self.assertEqual(totals["reps"], 20)
        self.assertEqual(totals["volume"], 215.0)

        javascript = (Path(__file__).resolve().parents[1]
                      / "static" / "js" / "fitness.js").read_text(encoding="utf-8")
        block = re.search(r"const KINDS = \{(.*?)\};", javascript, re.S)
        self.assertIsNotNone(block)
        js_kinds = dict(re.findall(r'([^\s:,]+)\s*:\s*"([^"]+)"', block.group(1)))
        self.assertEqual(js_kinds, MOVEMENT_KIND)

    def test_rdl_and_crunch_are_registered_and_mix_cleanly_with_bodyweight_split_squat(self):
        self.assertEqual(MOVEMENT_KIND.get("罗马尼亚硬拉"), "unilateral")
        self.assertEqual(MOVEMENT_PART.get("罗马尼亚硬拉"), "下肢")
        self.assertEqual(MOVEMENT_KIND.get("卷腹"), "bodyweight")
        self.assertEqual(MOVEMENT_PART.get("卷腹"), "核心")

        session = workout("2026-12-12", "下肢", [
            unilateral("分腿蹲", (0, 10, 10), (0, 10, 10), (0, 10, 10)),
            unilateral("罗马尼亚硬拉", (10.0, 10, 10), (10.0, 10, 10)),
            {"name": "卷腹", "sets": [
                {"weight": None, "left": 12, "right": None, "variant": "标准", "note": "平凳摸膝短程卷腹"},
                {"weight": None, "left": 10, "right": None, "variant": "标准", "note": ""},
            ]},
        ])
        split_totals = exercise_totals(session.exercises[0])
        rdl_totals = exercise_totals(session.exercises[1])
        crunch_totals = exercise_totals(session.exercises[2])
        self.assertEqual(split_totals["volume"], 0)
        self.assertEqual((split_totals["left"], split_totals["right"]), (30, 30))
        self.assertEqual(rdl_totals["volume"], 400.0)
        self.assertEqual((rdl_totals["left"], rdl_totals["right"]), (20, 20))
        self.assertIsNone(crunch_totals["volume"])
        self.assertEqual(crunch_totals["reps"], 22)
        day_totals = workout_totals(session)
        self.assertEqual(day_totals, {"volume": 400.0, "sets": 7, "partial": False})

    def test_incline_bench_is_registered_and_splits_runs_by_angle(self):
        self.assertEqual(MOVEMENT_KIND.get("上斜卧推"), "unilateral")
        self.assertEqual(MOVEMENT_PART.get("上斜卧推"), "上肢")
        self.assertIn("上斜卧推", ANGLED_MOVEMENTS)
        self.assertEqual(ANGLE_STEPS, (15, 30, 45, 60))

        ex = {
            "name": "上斜卧推",
            "sets": [
                {"weight": 11.5, "left": 7, "right": 7, "angle": 30, "note": "饭后"},
                {"weight": 11.5, "left": 11, "right": 11, "angle": 15, "note": ""},
                {"weight": 11.5, "left": 10, "right": 10, "angle": 15, "note": ""},
            ],
        }
        runs = set_runs(ex)
        self.assertEqual(
            [(r["angle"], r["weight"], len(r["sets"])) for r in runs],
            [(30, 11.5, 1), (15, 11.5, 2)],
        )
        totals = exercise_totals(ex)
        self.assertEqual(totals["kind"], "unilateral")
        self.assertEqual((totals["left"], totals["right"]), (28, 28))
        self.assertEqual(totals["volume"], 11.5 * 56)

        best = dict(records([workout("2026-12-10", "上肢", [ex])]))
        self.assertEqual(best["上斜卧推"]["weight"], 11.5)
        self.assertEqual(best["上斜卧推"]["reps"], 11)
        self.assertEqual(best["上斜卧推"]["angle"], 15)


class FitnessChartTest(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 9, 18)
        self.sessions = [
            workout("2026-09-16", "下肢", [bilateral("深蹲", (10, 15))]),
            workout("2026-09-17", "上肢", [unilateral("弯举", (None, 10, 10))]),
        ]

    def test_a_day_without_a_weight_gets_a_stub_not_a_full_bar(self):
        chart = build_chart(self.sessions, 5, self.today)
        bars = {bar["date"]: bar for bar in chart["bars"]}
        self.assertTrue(bars["2026-09-17"]["partial"])
        self.assertIsNotNone(bars["2026-09-17"]["path"])
        self.assertIsNone(bars["2026-09-18"]["path"])   # 那天没练，不画柱子
        self.assertFalse(bars["2026-09-18"]["recorded"])

    def test_streak_counts_weeks_because_nobody_trains_daily(self):
        summary = activity_summary(
            {date(2026, 9, 16): 500, date(2026, 9, 9): 500, date(2026, 9, 2): 500},
            2026, self.today)
        self.assertEqual(summary["week_streak"], 3)


class FitnessBodyChartTest(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 9, 20)
        self.metrics = [
            BodyMetric(measured_date="2026-09-06", waist_cm=88),
            BodyMetric(measured_date="2026-09-09", weight_kg=65),
            BodyMetric(measured_date="2026-09-19", weight_kg=63.4, waist_cm=84),
            BodyMetric(measured_date="2026-09-20", weight_kg=63.5),
        ]

    def test_each_quantity_gets_its_own_scale(self):
        # 公斤和厘米共用一根纵轴的话，谁高谁低是排版凑出来的，不是数据里的。
        # 所以两格各自铺满自己的值域：各自的最低点都落在同一个相对位置。
        chart = build_body_chart(self.metrics, self.today)
        weight, waist = chart["panels"]
        self.assertEqual((weight["key"], waist["key"]), ("weight", "waist"))
        # 刻度标各自的最高最低，不是一根共用的轴。
        self.assertEqual([line["label"] for line in weight["grid"]], ["63.4", "65"])
        self.assertEqual([line["label"] for line in waist["grid"]], ["84", "88"])
        # 两格上下分开，画布上不重叠——否则又成了两条线挤一根轴。
        self.assertLess(weight["base"], waist["top"])
        for panel in (weight, waist):
            highest = min(panel["marks"], key=lambda mark: mark["y"])
            lowest = max(panel["marks"], key=lambda mark: mark["y"])
            self.assertGreater(highest["value"], lowest["value"])
            self.assertGreaterEqual(highest["y"], panel["top"])
            self.assertLessEqual(lowest["y"], panel["base"])

    def test_the_two_panels_share_one_timeline(self):
        chart = build_body_chart(self.metrics, self.today)
        weight, waist = chart["panels"]
        same_day = [mark for mark in weight["marks"] if mark["label"] == "9月19日"][0]
        self.assertEqual(same_day["x"], waist["marks"][-1]["x"])
        # 起点是最早的那次读数（腰围 9/6），终点是今天。
        self.assertEqual(waist["marks"][0]["x"], 44.0)
        self.assertEqual(weight["marks"][-1]["x"], 1006.0)

    def test_a_single_reading_still_draws(self):
        chart = build_body_chart([BodyMetric(measured_date="2026-09-20", weight_kg=63.4)], self.today)
        panel = chart["panels"][0]
        self.assertIsNone(panel["path"])       # 一个点连不成线
        self.assertEqual(len(panel["marks"]), 1)
        self.assertEqual(panel["latest"]["text"], "63.4")

    def test_readings_on_consecutive_days_do_not_stack_their_labels(self):
        chart = build_body_chart(self.metrics, self.today)
        positions = [tick["x"] for tick in chart["ticks"]]
        self.assertEqual(positions, sorted(positions))
        self.assertTrue(all(second - first >= 72
                            for first, second in zip(positions, positions[1:])))
        self.assertEqual(positions[-1], 1006.0)   # 最后一次读数一定标出来

    def test_no_readings_means_no_chart(self):
        self.assertIsNone(build_body_chart([], self.today))
        self.assertIsNone(build_body_chart([BodyMetric(measured_date="2026-09-20")], self.today))


class FitnessRouteDatabase:
    def __init__(self, workouts=()):
        self.workouts = {item.entry_date: item for item in workouts}
        self.saved = []
        self.metrics = []

    def get_all_workouts(self):
        return sorted(self.workouts.values(), key=lambda item: item.entry_date, reverse=True)

    def get_workouts_by_month(self, year, month):
        prefix = "{0:04d}-{1:02d}-".format(int(year), int(month))
        return [item for item in self.get_all_workouts() if item.entry_date.startswith(prefix)]

    def get_workout_by_date(self, entry_date):
        return self.workouts.get(entry_date)

    def save_workout(self, item, today):
        self.saved.append(item)
        self.workouts[item.entry_date] = item
        return {"status": "success", "operation": "inserted", "message": "今日训练保存成功。"}

    def get_body_metrics(self):
        return list(self.metrics)

    def save_body_metric(self, metric):
        self.metrics.append(metric)
        return "inserted"


class FitnessRouteTest(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.original = routes_module.dbHelper
        self.database = FitnessRouteDatabase([
            workout("2026-09-16", "下肢", [bilateral("深蹲", (10, 15), (10, 12))]),
        ])
        routes_module.dbHelper = self.database
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session[ADMIN_SESSION_KEY] = True
            session[CSRF_SESSION_KEY] = "token"

    def tearDown(self):
        routes_module.dbHelper = self.original

    def post(self, payload):
        return self.client.post("/fitness", json=payload, headers={"X-CSRF-Token": "token"})

    def today(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from app.diary_policy import diary_date
        return diary_date(datetime.now(ZoneInfo(self.app.config["BLOG_TIMEZONE"]))).isoformat()

    def test_page_requires_an_admin_session(self):
        anonymous = self.app.test_client()
        self.assertEqual(anonymous.get("/fitness").status_code, 302)

    def test_page_renders_the_month(self):
        response = self.client.get("/fitness?month=2026-09")
        self.assertEqual(response.status_code, 200)
        self.assertIn("深蹲", response.get_data(as_text=True))

    def test_the_archive_shows_every_set_and_the_total(self):
        # 只报“左 22 · 右 26”和“8.0–10.0 kg”的话，下次练之前查不到
        # 上次 10 kg 那组到底做了几个。
        self.database.workouts["2026-09-10"] = workout("2026-09-10", "上肢", [
            unilateral("弯举", (10, 8, 8), (8, 8, 8), (8, 6, 10)),
        ])
        html = self.client.get("/fitness?month=2026-09").get_data(as_text=True)
        card = html[html.index('datetime="2026-09-10"'):]
        card = card[:card.index("</article>")]
        flat = lambda text: re.sub(r"\s+", " ", text).strip()
        loads = [flat(item) for item in re.findall(r'<span class="fit-run-load[^"]*">(.*?)</span>', card, re.S)]
        reps = [flat(item) for item in re.findall(r'<span class="fit-rep">(.*?)</span>', card, re.S)]
        self.assertEqual(loads, ["10 kg", "8 kg"])
        self.assertEqual(reps, ["各 8", "各 8", "左 6 · 右 10"])
        self.assertIn("左 8 · 右 8", flat(card))
        self.assertIn("左 14 · 右 18", flat(card))
        self.assertIn("1 组", flat(card))
        self.assertIn("2 组", flat(card))

        bilateral_card = html[html.index('datetime="2026-09-16"'):]
        bilateral_card = bilateral_card[:bilateral_card.index("</article>")]
        self.assertEqual([flat(item) for item in re.findall(r'<span class="fit-rep">(.*?)</span>', bilateral_card, re.S)],
                         ["15 次", "12 次"])
        self.assertIn("27 次", flat(bilateral_card))

    def test_movements_already_logged_today_leave_the_picker(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from app.diary_policy import diary_date
        today = diary_date(datetime.now(ZoneInfo(self.app.config["BLOG_TIMEZONE"]))).isoformat()
        self.database.workouts[today] = workout(today, "上肢", [unilateral("弯举", (8, 11, 11))])
        html = self.client.get("/fitness").get_data(as_text=True)
        self.assertIn('data-move="弯举" data-kind="unilateral" hidden', html)
        self.assertIn('data-move="划船" data-kind="unilateral">', html)

    def test_a_saved_set_carries_no_completion_state(self):
        # 组是做完之后补录的，不存在“未完成的组”，勾去掉了；表头的占位
        # 也要跟着少一列，不然表头和组行会错开。
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from app.diary_policy import diary_date
        today = diary_date(datetime.now(ZoneInfo(self.app.config["BLOG_TIMEZONE"]))).isoformat()
        self.database.workouts[today] = workout(today, "上肢", [unilateral("飞鸟", (5.5, 12, 12))])
        html = self.client.get("/fitness").get_data(as_text=True)
        self.assertIn('data-move="飞鸟" data-kind="unilateral" hidden', html)
        self.assertNotIn("data-set-check", html)
        self.assertNotIn("is-done", html)

    def test_the_log_no_longer_asks_how_long_it_took(self):
        html = self.client.get("/fitness").get_data(as_text=True)
        self.assertNotIn("duration_min", html)
        self.assertNotIn("训练时长", html)

    def test_saving_clears_the_draft_instead_of_leaving_it_behind(self):
        # 存完不删草稿的话，下次进来页面顶上会一直挂着"有一份未保存草稿"。
        # 而且"丢弃"和"保存"都是点按钮，按钮一律排一次草稿写入——不把那个
        # 定时器掐掉，600ms 后它又把刚删掉的写回来，点多少次都没用。
        javascript = (Path(__file__).resolve().parents[1]
                      / "static" / "js" / "fitness.js").read_text(encoding="utf-8")
        drop = javascript[javascript.index("function dropDraft()"):]
        drop = drop[:drop.index("}")]
        self.assertIn("window.clearTimeout(draftTimer)", drop)
        self.assertIn("removeItem(DRAFT_KEY)", drop)
        # 存成功那条路径上也得删一次，不然记录已经更新了草稿还挂着。
        saved = javascript[javascript.index("submit.addEventListener"):]
        self.assertIn("dropDraft();", saved)
        # 提示条自己那两个按钮不该再排一次写入。
        self.assertIn('if (event.target.closest(".fit-draft-bar")) return;', javascript)

    def test_the_session_note_is_not_the_first_set_note(self):
        # 组备注和整场备注共用 data-field="note"，按属性取会先撞上第一条
        # 组备注，把它当成这一场的总结存下去。
        javascript = (Path(__file__).resolve().parents[1]
                      / "static" / "js" / "fitness.js").read_text(encoding="utf-8")
        self.assertNotIn("""const note = form.querySelector('[data-field="note"]')""", javascript)
        self.assertEqual(javascript.count('form.querySelector("#fit-note")'), 2)

    def test_the_body_chart_only_appears_once_something_was_measured(self):
        self.database.workouts[self.today()] = workout(self.today(), "下肢", [bilateral("深蹲", (10, 15))])
        self.database.metrics = []
        html = self.client.get("/fitness").get_data(as_text=True)
        self.assertNotIn('data-chart-view="body"', html)
        self.assertNotIn("data-chart-switch", html)   # 只有一张图就不给切换

        self.database.metrics = [
            BodyMetric(measured_date="2026-09-16", weight_kg=63.4, waist_cm=84),
        ]
        html = self.client.get("/fitness").get_data(as_text=True)
        self.assertIn('data-chart-view="body"', html)
        self.assertIn("data-chart-switch", html)
        self.assertIn("体重与腰围", html)

    def test_the_volume_chart_is_the_one_showing_first(self):
        self.database.workouts[self.today()] = workout(self.today(), "下肢", [bilateral("深蹲", (10, 15))])
        self.database.metrics = [BodyMetric(measured_date="2026-09-16", weight_kg=63.4)]
        html = self.client.get("/fitness").get_data(as_text=True)
        volume = html.index('data-chart-view="volume"')
        body = html.index('data-chart-view="body"')
        self.assertNotIn("hidden", html[volume:volume + 120])
        self.assertIn("hidden", html[body:body + 120])

    def test_the_chart_is_called_the_training_volume_not_the_capacity(self):
        self.database.workouts[self.today()] = workout(self.today(), "下肢", [bilateral("深蹲", (10, 15))])
        html = self.client.get("/fitness").get_data(as_text=True)
        self.assertIn("每日训练量", html)
        self.assertNotIn("每日训练容量", html)

    def test_sidebar_keeps_the_wrapper_the_sticky_logic_needs(self):
        # 外层撑满整行、内层位移——少了这层包裹，方向感知吸附就没有位移
        # 空间，会安静地失效而不报错。
        html = self.client.get("/fitness").get_data(as_text=True)
        self.assertIn('class="fit-side"', html)
        self.assertIn('class="fit-side-inner"', html)

    def test_body_metric_can_be_saved_on_its_own(self):
        # 早上称完就能存，不用先凑出一次完整的训练。
        response = self.client.post("/fitness/body", json={"weight_kg": 64.6},
                                    headers={"X-CSRF-Token": "token"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.database.metrics[-1].weight_kg, 64.6)

    def test_waist_can_be_saved_on_its_own(self):
        response = self.client.post("/fitness/body", json={"waist_cm": 86.5},
                                    headers={"X-CSRF-Token": "token"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.database.metrics[-1].waist_cm, 86.5)
        self.assertIsNone(self.database.metrics[-1].weight_kg)

    def test_waist_field_does_not_prefill_a_stale_reading(self):
        # 填着上次的数字会看着像今天量过；旧值只作为标签旁的提示出现。
        self.database.metrics.append(BodyMetric(measured_date="2026-09-06", waist_cm=88))
        html = self.client.get("/fitness").get_data(as_text=True)
        self.assertIn('data-body-field="waist_cm" value=""', html)
        self.assertIn("上次 88", html)

    def test_body_metric_rejects_an_empty_payload(self):
        response = self.client.post("/fitness/body", json={},
                                    headers={"X-CSRF-Token": "token"})
        self.assertEqual(response.status_code, 400)

    def test_body_metric_rejects_an_absurd_weight(self):
        response = self.client.post("/fitness/body", json={"weight_kg": 900},
                                    headers={"X-CSRF-Token": "token"})
        self.assertEqual(response.status_code, 400)

    def test_body_metric_needs_the_csrf_token(self):
        self.assertEqual(self.client.post("/fitness/body", json={"weight_kg": 65}).status_code, 403)

    def test_body_metric_needs_a_login(self):
        anonymous = self.app.test_client()
        self.assertEqual(anonymous.post("/fitness/body", json={"weight_kg": 65}).status_code, 401)

    def test_page_tells_the_draft_whether_today_is_already_saved(self):
        # 前端据此决定草稿是静默恢复还是先问一句——服务端已有记录时
        # 直接覆盖，等于偷偷回滚了一次保存。
        self.assertIn('data-saved="0"', self.client.get("/fitness").get_data(as_text=True))
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from app.diary_policy import diary_date
        today = diary_date(datetime.now(ZoneInfo(self.app.config["BLOG_TIMEZONE"]))).isoformat()
        self.database.workouts[today] = workout(today, "上肢", [unilateral("弯举", (8, 11, 11))])
        self.assertIn('data-saved="1"', self.client.get("/fitness").get_data(as_text=True))

    def test_future_month_is_rejected(self):
        self.assertEqual(self.client.get("/fitness?month=2999-01").status_code, 400)

    def test_saving_rejects_a_movement_outside_the_library(self):
        response = self.post({"day_type": "上肢",
                              "exercises": [{"name": "引体向上", "sets": [{"weight": 10, "left": 5}]}]})
        self.assertEqual(response.status_code, 400)
        self.assertIn("引体向上", response.get_json()["message"])

    def test_saving_rejects_an_absurd_weight(self):
        response = self.post({"day_type": "下肢",
                              "exercises": [{"name": "深蹲", "sets": [{"weight": 900, "left": 5}]}]})
        self.assertEqual(response.status_code, 400)

    def test_a_rest_day_cannot_carry_exercises(self):
        response = self.post({"day_type": "休息",
                              "exercises": [{"name": "深蹲", "sets": [{"weight": 10, "left": 5}]}]})
        self.assertEqual(response.status_code, 400)

    def test_a_completely_empty_set_is_refused(self):
        response = self.post({"day_type": "上肢",
                              "exercises": [{"name": "弯举", "sets": [{}]}]})
        self.assertEqual(response.status_code, 400)
        self.assertIn("空组", response.get_json()["message"])

    def test_a_weight_without_reps_is_kept_and_leaves_the_volume_unknown(self):
        # 真实记录里就有这种：练了、重量记了，次数当时忘了。
        response = self.post({"entry_date": self.today(), "day_type": "上肢",
                              "exercises": [{"name": "弯举", "sets": [{"weight": 8}]}]})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.get_json()["totals"]["volume"])
        self.assertTrue(response.get_json()["totals"]["partial"])

    def test_set_notes_survive_a_save(self):
        # 回归：前端收集数据时漏了 note，而保存是整条替换文档，
        # 结果编辑一次当天记录就会把导入进来的备注全部抹掉。
        response = self.post({
            "entry_date": self.today(), "day_type": "上肢",
            "exercises": [{"name": "划船", "sets": [
                {"weight": 10, "left": 12, "right": 15, "note": "首次上10kg；站姿微屈膝"},
                {"weight": 10, "left": 8, "right": 14},
            ]}],
        })
        self.assertEqual(response.status_code, 200)
        saved = self.database.saved[-1].exercises[0]["sets"]
        self.assertEqual(saved[0]["note"], "首次上10kg；站姿微屈膝")
        self.assertEqual(saved[1]["note"], "")

    def test_saving_stores_the_session_and_the_body_weight(self):
        response = self.post({
            "entry_date": self.today(),
            "day_type": "上肢",
            "exercises": [{"name": "弯举", "sets": [{"weight": 8, "left": 11, "right": 10}]}],
            "rpe": 7, "weight_kg": 64.6, "note": "自测",
        })
        self.assertEqual(response.status_code, 200)
        saved = self.database.saved[0]
        self.assertEqual(saved.rpe, 7)
        self.assertEqual(saved.exercises[0]["sets"][0]["right"], 10)
        self.assertEqual(self.database.metrics[0].weight_kg, 64.6)

    def test_a_bodyweight_set_is_stored_with_reps_and_no_weight(self):
        response = self.post({
            "entry_date": self.today(),
            "day_type": "上肢",
            "exercises": [{"name": "俯卧撑", "sets": [{"left": 20}, {"left": 18}]}],
        })
        self.assertEqual(response.status_code, 200)
        sets = self.database.saved[0].exercises[0]["sets"]
        self.assertEqual([entry["left"] for entry in sets], [20, 18])
        self.assertEqual([entry["weight"] for entry in sets], [None, None])

    def test_a_bodyweight_set_without_reps_is_refused(self):
        response = self.post({
            "entry_date": self.today(),
            "day_type": "上肢",
            "exercises": [{"name": "俯卧撑", "sets": [{"note": "忘了数"}]}],
        })
        self.assertEqual(response.status_code, 400)

    def test_a_weight_sent_for_a_bodyweight_movement_is_dropped(self):
        # 界面上没有重量框，真送上来也不存——不然容量会被它算进去。
        response = self.post({
            "entry_date": self.today(),
            "day_type": "上肢",
            "exercises": [{"name": "俯卧撑", "sets": [{"weight": 63.4, "left": 20}]}],
        })
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(self.database.saved[0].exercises[0]["sets"][0]["weight"])

    def test_each_bodyweight_set_remembers_how_it_was_done(self):
        response = self.post({
            "entry_date": self.today(),
            "day_type": "上肢",
            "exercises": [{"name": "俯卧撑", "sets": [
                {"left": 20, "variant": "标准"},
                {"left": 12, "variant": "钻石"},
                {"left": 8, "variant": "负重", "weight": 10},
            ]}],
        })
        self.assertEqual(response.status_code, 200)
        sets = self.database.saved[0].exercises[0]["sets"]
        self.assertEqual([entry["variant"] for entry in sets], ["标准", "钻石", "负重"])
        self.assertEqual([entry["weight"] for entry in sets], [None, None, 10])

    def test_a_set_without_a_stated_variant_is_the_plain_one(self):
        self.post({"entry_date": self.today(), "day_type": "上肢",
                   "exercises": [{"name": "俯卧撑", "sets": [{"left": 20}]}]})
        self.assertEqual(self.database.saved[0].exercises[0]["sets"][0]["variant"], "标准")

    def test_choosing_weighted_without_a_weight_is_refused(self):
        response = self.post({
            "entry_date": self.today(), "day_type": "上肢",
            "exercises": [{"name": "俯卧撑", "sets": [{"left": 8, "variant": "负重"}]}],
        })
        self.assertEqual(response.status_code, 400)

    def test_an_invented_variant_is_refused(self):
        response = self.post({
            "entry_date": self.today(), "day_type": "上肢",
            "exercises": [{"name": "俯卧撑", "sets": [{"left": 8, "variant": "倒立"}]}],
        })
        self.assertEqual(response.status_code, 400)

    def test_saving_another_day_is_refused(self):
        self.assertEqual(self.post({"entry_date": "2020-01-01", "day_type": "休息",
                                    "exercises": []}).status_code, 409)

    def test_saving_requires_the_csrf_token(self):
        self.assertEqual(self.client.post("/fitness", json={"day_type": "休息"}).status_code, 403)

    def test_straight_arm_pullover_renders_and_saves_as_bilateral(self):
        html = self.client.get("/fitness").get_data(as_text=True)
        self.assertIn('data-move="直臂上拉" data-kind="bilateral">', html)
        response = self.post({
            "entry_date": self.today(),
            "exercises": [{"name": "直臂上拉", "sets": [
                {"weight": 11.5, "left": 10, "right": None, "note": "平凳仰卧首秀"},
                {"weight": 10.0, "left": 10, "right": None, "note": ""},
            ]}],
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["totals"]["volume"], 215.0)
        saved = self.database.saved[-1]
        self.assertEqual(saved.day_type, "上肢")
        self.assertEqual(saved.exercises[0]["sets"][0]["right"], None)

    def test_rdl_and_crunch_render_and_save_properly(self):
        html = self.client.get("/fitness").get_data(as_text=True)
        self.assertIn('data-move="罗马尼亚硬拉" data-kind="unilateral">', html)
        self.assertIn('data-move="卷腹" data-kind="bodyweight">', html)
        response = self.post({
            "entry_date": self.today(),
            "day_type": "下肢",
            "exercises": [
                {"name": "分腿蹲", "sets": [
                    {"weight": 0, "left": 10, "right": 10, "note": "研博平凳垫脚"},
                    {"weight": 0, "left": 10, "right": 10, "note": ""},
                    {"weight": 0, "left": 10, "right": 10, "note": ""},
                ]},
                {"name": "罗马尼亚硬拉", "sets": [
                    {"weight": 10.0, "left": 10, "right": 10, "note": "双持开荒首秀"},
                    {"weight": 10.0, "left": 10, "right": 10, "note": ""},
                ]},
                {"name": "卷腹", "sets": [
                    {"weight": None, "left": 12, "right": None, "variant": "标准", "note": "平凳摸膝短程卷腹"},
                    {"weight": None, "left": 10, "right": None, "variant": "标准", "note": ""},
                ]},
            ],
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["totals"], {"volume": 400.0, "sets": 7, "partial": False})
        rendered = self.client.get("/fitness").get_data(as_text=True)
        self.assertIn('data-exercise="分腿蹲" data-kind="unilateral"', rendered)
        self.assertIn('data-exercise="罗马尼亚硬拉" data-kind="unilateral"', rendered)
        self.assertIn('data-exercise="卷腹" data-kind="bodyweight"', rendered)
        self.assertIn("400 kg", rendered)
        self.assertIn("自重", rendered)

        # 验证作为历史记录在月份归档卡片中的渲染效果
        saved = self.database.saved[-1]
        self.database.workouts["2026-09-18"] = workout("2026-09-18", saved.day_type, saved.exercises, note="腿腹破冰")
        archive_html = self.client.get("/fitness?month=2026-09").get_data(as_text=True)
        card = archive_html[archive_html.index('datetime="2026-09-18"'):]
        card = card[:card.index("</article>")]
        self.assertIn("7 组", card)
        self.assertIn("400 kg", card)
        self.assertIn("10 kg", card)
        self.assertIn("自重", card)
        self.assertIn("标准", card)

    def test_incline_bench_renders_saves_repeats_and_displays_angle_runs(self):
        html = self.client.get("/fitness").get_data(as_text=True)
        self.assertIn('data-move="上斜卧推" data-kind="unilateral" data-angled="1">', html)
        self.assertIn('data-angled="上斜卧推"', html)
        self.assertIn('data-angles="15,30,45,60"', html)

        # 非法角度与带角度空组应被拒绝
        bad_angle = self.post({
            "entry_date": self.today(),
            "day_type": "上肢",
            "exercises": [{"name": "上斜卧推", "sets": [
                {"weight": 11.5, "left": 10, "right": 10, "angle": 90}
            ]}],
        })
        self.assertEqual(bad_angle.status_code, 400)
        self.assertIn("角度", bad_angle.get_json()["message"])

        empty_angled = self.post({
            "entry_date": self.today(),
            "day_type": "上肢",
            "exercises": [{"name": "上斜卧推", "sets": [{"angle": 15}]}],
        })
        self.assertEqual(empty_angled.status_code, 400)
        self.assertIn("空组", empty_angled.get_json()["message"])

        # 正常保存不同角度的上斜卧推 + 普通平板卧推（不塞多余 angle 字段）
        response = self.post({
            "entry_date": self.today(),
            "exercises": [
                {"name": "卧推", "sets": [
                    {"weight": 13.5, "left": 11, "right": 11, "note": ""}
                ]},
                {"name": "上斜卧推", "sets": [
                    {"weight": 11.5, "left": 7, "right": 7, "angle": 30, "note": "饭后"},
                    {"weight": 11.5, "left": 11, "right": 11, "angle": 15, "note": ""},
                    {"weight": None, "left": 8, "right": 8, "note": ""},
                ]},
            ],
        })
        self.assertEqual(response.status_code, 200)
        saved = self.database.saved[-1]
        self.assertEqual(saved.day_type, "上肢")
        self.assertNotIn("angle", saved.exercises[0]["sets"][0])
        self.assertEqual(saved.exercises[1]["sets"][0]["angle"], 30)
        self.assertEqual(saved.exercises[1]["sets"][1]["angle"], 15)
        self.assertIsNone(saved.exercises[1]["sets"][2]["angle"])

        # 当日回显应渲染角度控件与选中状态
        rendered = self.client.get("/fitness").get_data(as_text=True)
        self.assertIn('data-exercise="上斜卧推" data-kind="unilateral" data-angled="1"', rendered)
        self.assertIn('<option value="30" selected>30°</option>', rendered)
        self.assertIn('<option value="15" selected>15°</option>', rendered)

        # 归档卡片与个人记录、套用上次模板应正确渲染角度
        self.database.workouts["2026-09-18"] = workout(
            "2026-09-18", saved.day_type, saved.exercises
        )
        del self.database.workouts[self.today()]
        archive_html = self.client.get("/fitness?month=2026-09").get_data(as_text=True)
        card = archive_html[archive_html.index('datetime="2026-09-18"'):]
        card = card[:card.index("</article>")]
        self.assertIn("30° · 11.5 kg", card)
        self.assertIn("15° · 11.5 kg", card)
        self.assertIn("未记重量", card)
        self.assertIn("15°", archive_html)

        today_html = self.client.get("/fitness").get_data(as_text=True)
        self.assertIn('"angle": 30', today_html)
        self.assertIn('"angle": 15', today_html)


class FitnessImportTest(unittest.TestCase):
    """导入脚本不是包的一部分，按路径加载。"""

    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "scripts" / "import_fitness_log.py"
        spec = importlib.util.spec_from_file_location("import_fitness_log", path)
        cls.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.module)

    def normalize(self, sessions):
        return self.module.normalize({"sessions": sessions})

    def test_a_bare_reps_on_a_unilateral_movement_means_per_side(self):
        result = self.normalize([{"date": "2026-09-02", "day_type": "上肢", "exercises": [
            {"name": "弯举", "sets": [{"weight_kg": 6.5, "reps": 8}]}]}])
        entry = result[0].exercises[0]["sets"][0]
        self.assertEqual((entry["left"], entry["right"]), (8, 8))

    def test_a_bare_reps_on_a_bilateral_movement_is_the_total(self):
        result = self.normalize([{"date": "2026-09-03", "day_type": "腿", "exercises": [
            {"name": "哑铃深蹲", "sets": [{"weight_kg": 6.5, "reps": 15}]}]}])
        entry = result[0].exercises[0]["sets"][0]
        self.assertEqual((entry["left"], entry["right"]), (15, None))
        self.assertEqual(result[0].day_type, "下肢")

    def test_variants_merge_into_the_main_movement(self):
        result = self.normalize([{"date": "2026-09-13", "day_type": "上肢", "exercises": [
            {"name": "卧推", "sets": [{"weight_kg": 6.5, "reps": 15}]},
            {"name": "卧推加练", "sets": [{"weight_kg": 10, "reps_left": 8, "reps_right": 12}]}]}])
        exercises = result[0].exercises
        self.assertEqual([item["name"] for item in exercises], ["卧推"])
        self.assertEqual(len(exercises[0]["sets"]), 2)
        self.assertEqual(exercises[0]["sets"][1]["note"], "加练")

    def test_a_side_only_variant_does_not_credit_the_other_side(self):
        # 回归：带伤病备注时，「仅左侧」标记曾被拼进长备注里而失效，
        # 结果只练了左手的那一组被当成两侧都练。
        result = self.normalize([{"date": "2026-09-09", "day_type": "休息日", "exercises": [
            {"name": "腕弯举（右）", "sets": [{"weight_kg": 6.5, "reps": 15}]},
            {"name": "腕弯举（左）", "sets": [{"weight_kg": 6.5, "reps": 15}],
             "note": "左腕小指侧正握卷腕即痛，当即停练左侧"}]}])
        sets = result[0].exercises[0]["sets"]
        self.assertEqual([(entry["left"], entry["right"]) for entry in sets],
                         [(None, 15), (15, None)])

    def test_static_holds_survive_the_import(self):
        result = self.normalize([{"date": "2026-09-02", "day_type": "上肢", "exercises": [
            {"name": "平板支撑", "sets": [{"duration_sec": 43}]}]}])
        self.assertEqual(result[0].exercises[0]["sets"][0], {"seconds": 43, "note": ""})

    def test_an_undated_reading_is_skipped_rather_than_guessed(self):
        metrics = self.module.body_metrics({"body_metrics": {
            "weight_kg": [{"date": None, "value": 63}, {"date": "2026-09-09", "value": 65}]}})
        self.assertEqual([(item.measured_date, item.weight_kg) for item in metrics],
                         [("2026-09-09", 65)])



class FitnessAutoSaveFrontendTest(unittest.TestCase):
    def _find_node(self):
        import shutil
        return shutil.which("node") or (
            "/usr/local/node24/bin/node"
            if Path("/usr/local/node24/bin/node").exists()
            else None
        )

    def test_fitness_js_autosave_behavior(self):
        node = self._find_node()
        if not node:
            self.skipTest("node runtime unavailable")

        import subprocess
        js_file = Path(__file__).resolve().parents[1] / "static" / "js" / "fitness.js"
        harness = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const scriptCode = fs.readFileSync(process.argv[1], "utf8");

function makeElement(tag, attrs = {}) {
  const listeners = {};
  const el = {
    tagName: tag.toUpperCase(),
    id: attrs.id || "",
    className: attrs.className || "",
    dataset: Object.assign({}, attrs.dataset || {}),
    value: attrs.value !== undefined ? String(attrs.value) : "",
    textContent: attrs.textContent || "",
    innerHTML: "",
    disabled: false,
    hidden: false,
    style: {},
    scrollHeight: 24,
    children: [],
    parentNode: null,
    attributes: {},
    classList: {
      set: new Set((attrs.className || "").split(/\s+/).filter(Boolean)),
      add(c) { this.set.add(c); el.className = Array.from(this.set).join(" "); },
      remove(c) { this.set.delete(c); el.className = Array.from(this.set).join(" "); },
      toggle(c, force) {
        const on = force === undefined ? !this.set.has(c) : Boolean(force);
        if (on) this.set.add(c); else this.set.delete(c);
        el.className = Array.from(this.set).join(" ");
        return on;
      },
      contains(c) { return this.set.has(c); }
    },
    setAttribute(k, v) { this.attributes[k] = String(v); },
    getAttribute(k) { return this.attributes[k] || null; },
    addEventListener(type, fn) {
      listeners[type] = listeners[type] || [];
      listeners[type].push(fn);
    },
    dispatchEvent(evt) {
      evt.target = evt.target || this;
      evt.preventDefault = evt.preventDefault || (() => {});
      let cur = this;
      while (cur) {
        const list = (cur._listeners && cur._listeners[evt.type]) || [];
        for (const fn of list) fn.call(cur, evt);
        cur = cur.parentNode;
      }
    },
    _listeners: listeners,
    appendChild(child) {
      child.parentNode = this;
      this.children.push(child);
      return child;
    },
    insertBefore(child, ref) {
      child.parentNode = this;
      const idx = this.children.indexOf(ref);
      if (idx === -1) this.children.push(child);
      else this.children.splice(idx, 0, child);
      return child;
    },
    remove() {
      if (!this.parentNode) return;
      const i = this.parentNode.children.indexOf(this);
      if (i !== -1) this.parentNode.children.splice(i, 1);
      this.parentNode = null;
    },
    replaceChildren() {
      for (const c of this.children) c.parentNode = null;
      this.children = [];
    },
    contains(node) {
      let cur = node;
      while (cur) {
        if (cur === this) return true;
        cur = cur.parentNode;
      }
      return false;
    },
    focus() {},
    scrollIntoView() {},
    matches(sel) {
      return sel.split(",").map(s => s.trim()).some(part => {
        if (part === "input" || part === "textarea" || part === "select" || part === "button") {
          return this.tagName.toLowerCase() === part;
        }
        if (part.startsWith(".")) return this.classList.contains(part.slice(1)) || String(this.className || "").split(/\s+/).includes(part.slice(1));
        if (part.startsWith("#")) return this.id === part.slice(1);
        const mAttr = part.match(/^\[([a-zA-Z0-9_-]+)(?:="([^"]*)")?\]$/);
        if (mAttr) {
          const [, name, val] = mAttr;
          if (name.startsWith("data-")) {
            const camel = name.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
            if (!(camel in this.dataset)) return false;
            return val === undefined ? true : String(this.dataset[camel]) === val;
          }
          if (!(name in this.attributes)) return false;
          return val === undefined ? true : this.attributes[name] === val;
        }
        const mTagAttr = part.match(/^([a-z]+)\[([a-zA-Z0-9_-]+)(?:="([^"]*)")?\]$/);
        if (mTagAttr) {
          return this.tagName.toLowerCase() === mTagAttr[1] && this.matches("[" + mTagAttr[2] + (mTagAttr[3] !== undefined ? '="' + mTagAttr[3] + '"' : "") + "]");
        }
        return false;
      });
    },
    closest(sel) {
      let cur = this;
      while (cur) {
        if (cur.matches && cur.matches(sel)) return cur;
        cur = cur.parentNode;
      }
      return null;
    },
    querySelectorAll(sel) {
      const out = [];
      const walk = (node) => {
        for (const ch of node.children) {
          if (ch.matches && ch.matches(sel)) out.push(ch);
          walk(ch);
        }
      };
      walk(this);
      return out;
    },
    querySelector(sel) {
      return this.querySelectorAll(sel)[0] || null;
    },
    get firstElementChild() { return this.children[0] || null; },
    get nextSibling() {
      if (!this.parentNode) return null;
      const i = this.parentNode.children.indexOf(this);
      return this.parentNode.children[i + 1] || null;
    }
  };
  return el;
}

function createHarness(opts = {}) {
  const storage = Object.assign({}, opts.initialStorage || {});
  const localStorage = {
    getItem: (k) => (k in storage ? storage[k] : null),
    setItem: (k, v) => { storage[k] = String(v); },
    removeItem: (k) => { delete storage[k]; },
    _store: storage,
  };

  let nextTimerId = 1;
  const timers = new Map();
  let nowMs = opts.nowMs || Date.parse("2026-11-24T18:30:00+08:00");

  const form = makeElement("section", {
    dataset: {
      fitnessForm: "",
      endpoint: "/fitness",
      entryDate: opts.entryDate || "2026-11-24",
      saved: opts.saved ? "1" : "0",
      weights: "9,13.5",
    }
  });
  const head = makeElement("div", { className: "fit-composer-head" });
  const saveState = makeElement("span", { dataset: { saveState: "" }, textContent: opts.saved ? "已保存" : "未保存" });
  head.appendChild(saveState);
  form.appendChild(head);

  const stack = makeElement("div", { dataset: { exerciseStack: "" } });
  form.appendChild(stack);

  const exName = opts.exerciseName || "弯举";
  const isAngled = Boolean(opts.isAngled);
  const card = makeElement("article", {
    className: "fit-exercise is-unilateral" + (isAngled ? " is-angled" : ""),
    dataset: Object.assign({ exercise: exName, kind: "unilateral" }, isAngled ? { angled: "1" } : {})
  });
  const cardVol = makeElement("span", { dataset: { exerciseVolume: "" }, textContent: "—" });
  const cardIdx = makeElement("span", { className: "fit-exercise-index" });
  const cardSides = makeElement("span", { className: "fit-exercise-sides" });
  card.appendChild(cardIdx);
  card.appendChild(cardSides);
  card.appendChild(cardVol);
  const setRow = makeElement("div", { className: "fit-set", dataset: { set: "" } });
  let angleSelect = null;
  if (isAngled) {
    angleSelect = makeElement("select", { dataset: { field: "angle" }, value: opts.initialAngle || "15" });
    setRow.appendChild(angleSelect);
  }
  const wInput = makeElement("input", { dataset: { field: "weight" }, value: opts.initialWeight || "" });
  const lInput = makeElement("input", { dataset: { field: "left" }, value: opts.initialLeft || "" });
  const rInput = makeElement("input", { dataset: { field: "right" }, value: opts.initialRight || "" });
  setRow.appendChild(wInput);
  setRow.appendChild(lInput);
  setRow.appendChild(rInput);
  card.appendChild(setRow);
  stack.appendChild(card);

  const addRow = makeElement("div", { dataset: { addRow: "" } });
  form.appendChild(addRow);

  const weightBodyInput = makeElement("input", { dataset: { field: "weight_kg", bodyField: "weight_kg" }, value: "" });
  form.appendChild(weightBodyInput);

  const rpeHint = makeElement("em", { dataset: { rpeHint: "" } });
  form.appendChild(rpeHint);

  const noteInput = makeElement("textarea", { id: "fit-note", dataset: { field: "note" }, value: "" });
  form.appendChild(noteInput);

  const repeatBtn = makeElement("button", { dataset: { repeatLast: "" } });
  const statusEl = makeElement("p", { dataset: { fitnessStatus: "" } });
  const submitBtn = makeElement("button", { dataset: { fitnessSubmit: "" }, textContent: "存入训练" });
  form.appendChild(repeatBtn);
  form.appendChild(statusEl);
  form.appendChild(submitBtn);

  const docListeners = {};
  const winListeners = {};
  const document = {
    visibilityState: "visible",
    querySelector(sel) {
      if (sel === "[data-fitness-form]") return form;
      return null;
    },
    createElement(tag) {
      const el = makeElement(tag);
      Object.defineProperty(el, "innerHTML", {
        get() { return this._html || ""; },
        set(val) {
          this._html = String(val);
          this.replaceChildren();
          if (this._html.includes("data-draft-restore")) {
            this.appendChild(makeElement("button", { dataset: { draftRestore: "" } }));
          }
          if (this._html.includes("data-draft-copy")) {
            this.appendChild(makeElement("button", { dataset: { draftCopy: "" } }));
          }
          if (this._html.includes("data-draft-discard")) {
            this.appendChild(makeElement("button", { dataset: { draftDiscard: "" } }));
          }
        }
      });
      return el;
    },
    addEventListener(t, fn) { (docListeners[t] = docListeners[t] || []).push(fn); },
    dispatch(t) { (docListeners[t] || []).forEach(fn => fn({ type: t })); }
  };

  const calls = [];
  let fetchResponder = async () => ({
    ok: true,
    json: async () => ({ status: "success", message: "今日训练保存成功。", totals: { volume: 198, sets: 1, partial: false } }),
  });

  const fetch = (url, init) => {
    calls.push({ url, init, body: JSON.parse(init.body) });
    return fetchResponder(url, init);
  };

  const windowObj = {
    BLOG_CSRF_TOKEN: "csrf-test",
    localStorage,
    setTimeout(fn, ms) {
      const id = nextTimerId++;
      timers.set(id, { fn, at: nowMs + (ms || 0) });
      return id;
    },
    clearTimeout(id) { timers.delete(id); },
    addEventListener(t, fn) { (winListeners[t] = winListeners[t] || []).push(fn); },
    dispatch(t) { (winListeners[t] || []).forEach(fn => fn({ type: t })); },
    matchMedia: () => ({ matches: true }),
    requestAnimationFrame: (fn) => fn(),
    scrollY: 0,
  };

  const sandbox = {
    window: windowObj,
    document,
    localStorage,
    fetch,
    navigator: { clipboard: { writeText: async () => {} } },
    Date,
    Number,
    String,
    Array,
    Object,
    JSON,
    Boolean,
    Math,
    Error,
    setTimeout: windowObj.setTimeout,
    clearTimeout: windowObj.clearTimeout,
  };
  vm.runInNewContext(scriptCode, sandbox);

  async function advance(ms) {
    nowMs += ms;
    while (true) {
      let picked = null;
      for (const [id, item] of timers.entries()) {
        if (item.at <= nowMs && (!picked || item.at < picked.at)) {
          picked = { id, fn: item.fn, at: item.at };
        }
      }
      if (!picked) break;
      timers.delete(picked.id);
      picked.fn();
      await new Promise(r => setImmediate(r));
    }
    await new Promise(r => setImmediate(r));
  }

  return {
    form, saveState, statusEl, submitBtn, repeatBtn, angleSelect, wInput, lInput, rInput,
    weightBodyInput, localStorage, document, windowObj, calls, advance,
    setFetchResponder(fn) { fetchResponder = fn; }
  };
}

(async () => {
  // 1. Input triggers debounced auto-save, clears draft, updates state & button
  {
    const h = createHarness();
    h.wInput.value = "9";
    h.wInput.dispatchEvent({ type: "input" });
    h.lInput.value = "11";
    h.lInput.dispatchEvent({ type: "input" });
    h.rInput.value = "11";
    h.rInput.dispatchEvent({ type: "input" });

    await h.advance(500);
    assert.strictEqual(h.calls.length, 0, "should wait for debounce");
    await h.advance(500);
    assert.strictEqual(h.calls.length, 1, "should auto-save after debounce");
    assert.strictEqual(h.calls[0].url, "/fitness");
    assert.strictEqual(h.calls[0].init.headers["X-CSRF-Token"], "csrf-test");
    assert.strictEqual(h.calls[0].body.exercises[0].sets[0].left, 11);
    assert.strictEqual(h.localStorage.getItem("fitness-draft"), null, "draft cleared after auto-save");
    assert(h.saveState.textContent.startsWith("已自动保存 "), "saveState should confirm auto-save");
    assert.strictEqual(h.submitBtn.textContent, "更新训练");

    // Dedup: identical change should not send another POST
    h.rInput.dispatchEvent({ type: "change" });
    await h.advance(1000);
    assert.strictEqual(h.calls.length, 1, "unchanged payload must not re-POST");
  }

  // 2. Body metric change does NOT trigger workout auto-save when no exercises
  {
    const h = createHarness();
    h.weightBodyInput.value = "62.5";
    h.weightBodyInput.dispatchEvent({ type: "input" });
    h.weightBodyInput.dispatchEvent({ type: "change" });
    await h.advance(1200);
    assert.strictEqual(h.calls.length, 1);
    assert.strictEqual(h.calls[0].url, "/fitness/body");
  }

  // 3. In-flight serialization: edit during pending save triggers follow-up save with latest value
  {
    const h = createHarness();
    let resolveFirst;
    let count = 0;
    h.setFetchResponder(() => {
      count += 1;
      if (count === 1) {
        return new Promise((resolve) => {
          resolveFirst = () => resolve({
            ok: true,
            json: async () => ({ status: "success", totals: { volume: 198, sets: 1, partial: false } })
          });
        });
      }
      return Promise.resolve({
        ok: true,
        json: async () => ({ status: "success", totals: { volume: 216, sets: 1, partial: false } })
      });
    });

    h.wInput.value = "9"; h.lInput.value = "10"; h.rInput.value = "10";
    h.rInput.dispatchEvent({ type: "input" });
    await h.advance(1000);
    assert.strictEqual(h.calls.length, 1);

    h.lInput.value = "12"; h.rInput.value = "12";
    h.rInput.dispatchEvent({ type: "input" });
    await h.advance(1000);
    assert.strictEqual(h.calls.length, 1, "must not send concurrent POST while in-flight");

    resolveFirst();
    await new Promise(r => setImmediate(r));
    await h.advance(400);
    assert.strictEqual(h.calls.length, 2, "must flush latest edit after first completes");
    assert.strictEqual(h.calls[1].body.exercises[0].sets[0].left, 12);
    assert.strictEqual(h.localStorage.getItem("fitness-draft"), null);
  }

  // 4. Network failure preserves localStorage draft and shows explicit failure state
  {
    const h = createHarness();
    h.setFetchResponder(async () => ({
      ok: false,
      json: async () => ({ message: "服务暂时不可用" })
    }));
    h.wInput.value = "9"; h.lInput.value = "8"; h.rInput.value = "8";
    h.rInput.dispatchEvent({ type: "input" });
    await h.advance(1000);
    assert.strictEqual(h.calls.length, 1);
    assert(h.localStorage.getItem("fitness-draft") !== null, "draft must stay on failure");
    assert(h.saveState.textContent.includes("失败"), "saveState must show failure");
  }

  // 5. visibilitychange hidden flushes unsaved edit immediately with keepalive: true
  {
    const h = createHarness();
    h.wInput.value = "13.5"; h.lInput.value = "10"; h.rInput.value = "10";
    h.rInput.dispatchEvent({ type: "input" });
    await h.advance(200);
    assert.strictEqual(h.calls.length, 0);
    h.document.visibilityState = "hidden";
    h.document.dispatch("visibilitychange");
    await new Promise(r => setImmediate(r));
    assert.strictEqual(h.calls.length, 1, "hidden must flush immediately");
    assert.strictEqual(h.calls[0].init.keepalive, true);
  }

  // 6. Stale cross-day draft surfaces a visible warning bar instead of vanishing silently
  {
    const staleDraft = JSON.stringify({
      entry_date: "2026-11-23",
      exercises: [{ name: "弯举", sets: [{ weight: 9, left: 11, right: 11, note: "" }] }],
      saved_at: Date.parse("2026-11-23T18:26:17+08:00")
    });
    const h = createHarness({
      entryDate: "2026-11-24",
      initialStorage: { "fitness-draft": staleDraft }
    });
    const bar = h.form.querySelector(".fit-draft-bar");
    assert(bar !== null, "stale cross-day draft must show a warning bar");
    assert(bar._html.includes("2026-11-23"), "bar must mention stale draft date");
    assert(bar._html.includes("弯举"), "bar must mention stale exercise name");
  }

  // 7. Clicking repeat-last writes draft but does not auto-POST empty reps before user edits
  {
    const h = createHarness();
    h.repeatBtn.dispatchEvent({ type: "click" });
    await h.advance(1500);
    assert.strictEqual(h.calls.length, 0, "repeat-last alone must not auto-POST");
  }

  // 8. Angled movement (上斜卧推) includes angle in payload and auto-saves on angle change
  {
    const h = createHarness({
      exerciseName: "上斜卧推",
      isAngled: true,
      initialAngle: "15",
      initialWeight: "11.5",
      initialLeft: "10",
      initialRight: "10",
      saved: true
    });
    h.angleSelect.value = "30";
    h.angleSelect.dispatchEvent({ type: "change" });
    await h.advance(500);
    assert.strictEqual(h.calls.length, 1, "angle change should trigger auto-save");
    assert.strictEqual(h.calls[0].body.exercises[0].name, "上斜卧推");
    assert.strictEqual(h.calls[0].body.exercises[0].sets[0].angle, 30);
  }

  console.log("ALL_FITNESS_AUTOSAVE_BEHAVIOR_TESTS_PASSED");
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
        result = subprocess.run(
            [node, "-e", harness, str(js_file)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(
            result.returncode,
            0,
            msg="Node autosave test failed:\nSTDOUT:\n{}\nSTDERR:\n{}".format(
                result.stdout, result.stderr
            ),
        )
        self.assertIn("ALL_FITNESS_AUTOSAVE_BEHAVIOR_TESTS_PASSED", result.stdout)


if __name__ == "__main__":
    unittest.main()
