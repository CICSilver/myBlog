"""私密健康舱：三年体检档案加载、原生 SVG 血脂趋势几何计算与居家训练库实时联动。"""

from datetime import date, datetime
import json
from pathlib import Path

from app.fitness_activity import WEEKDAYS, activity_summary, build_body_chart
from app.fitness_model import (
    exercise_totals,
    movement_kind,
    records,
    volume_by_day,
    workout_totals,
)

HEALTH_DATA_PATH = Path(__file__).resolve().parent / "data" / "health_checkups.json"

# 单项指标微图画布（独立量纲）
MINI_WIDTH, MINI_HEIGHT = 280, 118
MINI_LEFT, MINI_RIGHT = 38.0, 244.0
MINI_TOP, MINI_BASE = 22.0, 92.0

# 四项血脂同屏分簇柱状全景对比图画布
OVERVIEW_WIDTH, OVERVIEW_HEIGHT = 960, 216
OVERVIEW_TOP, OVERVIEW_BASE = 34.0, 168.0


def _fmt_num(value):
    if value is None:
        return "—"
    if float(value).is_integer():
        return str(int(value))
    return ("%g" % value)


def load_health_checkups(path=None):
    target = Path(path) if path else HEALTH_DATA_PATH
    with target.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    data["lipid_charts"] = build_lipid_charts(data.get("lipid_reversal", {}).get("series", []))
    data["lipid_overview_svg"] = build_lipid_overview_svg(data.get("lipid_reversal", {}).get("series", []))
    return data


def _rounded_top_bar(x, y, width, height, radius=4.0):
    height = max(height, 2.0)
    r = min(radius, width / 2.0, height)
    return (
        "M%.1f %.1f V%.1f Q%.1f %.1f %.1f %.1f H%.1f Q%.1f %.1f %.1f %.1f V%.1f Z"
        % (
            x, y + height,
            y + r, x, y, x + r, y,
            x + width - r, x + width, y, x + width, y + r,
            y + height,
        )
    )


def build_lipid_charts(series_list):
    """为每项血脂生成独立纵轴的原生 SVG 趋势线与参考阈值虚线。"""
    enriched = []
    xs = [MINI_LEFT, (MINI_LEFT + MINI_RIGHT) / 2.0, MINI_RIGHT]

    for item in series_list:
        points = item.get("points", [])
        numeric_vals = [p["value"] for p in points if p.get("value") is not None]
        ref_line = item.get("ref_line")
        all_vals = list(numeric_vals) + ([ref_line] if ref_line is not None else [])
        low = min(all_vals) if all_vals else 0.0
        high = max(all_vals) if all_vals else 1.0
        span = max(high - low, 0.4)
        domain_min = max(0.0, low - span * 0.28)
        domain_max = high + span * 0.26

        def y_of(val):
            ratio = (val - domain_min) / (domain_max - domain_min)
            return round(MINI_BASE - ratio * (MINI_BASE - MINI_TOP), 1)

        ref_y = y_of(ref_line) if ref_line is not None else None
        direction = item.get("ref_direction", "max")
        if ref_y is not None:
            if direction == "max":
                safe_y = ref_y
                safe_h = round(MINI_BASE - ref_y, 1)
            else:
                safe_y = MINI_TOP
                safe_h = round(ref_y - MINI_TOP, 1)
        else:
            safe_y, safe_h = MINI_TOP, round(MINI_BASE - MINI_TOP, 1)

        marks = []
        valid_coords = []
        for idx, pt in enumerate(points[:3]):
            cx = round(xs[idx], 1)
            val = pt.get("value")
            if val is None:
                marks.append({
                    "cx": cx,
                    "cy": None,
                    "period": pt.get("period", ""),
                    "display": "未测",
                    "flag": "missing",
                })
                continue
            cy = y_of(val)
            valid_coords.append((cx, cy))
            display = pt.get("display") or ("%.2f" % val)
            marks.append({
                "cx": cx,
                "cy": cy,
                "label_y": round(cy - 9.0, 1),
                "period": pt.get("period", ""),
                "display": display,
                "flag": pt.get("flag", "normal"),
            })

        if len(valid_coords) >= 2:
            line_path = "M%.1f %.1f " % valid_coords[0] + " ".join(
                "L%.1f %.1f" % coord for coord in valid_coords[1:]
            )
            area_path = "%s L%.1f %.1f L%.1f %.1f Z" % (
                line_path,
                valid_coords[-1][0],
                MINI_BASE,
                valid_coords[0][0],
                MINI_BASE,
            )
        else:
            line_path = area_path = None

        latest = next((m for m in reversed(marks) if m["cy"] is not None), None)
        enriched.append({
            **item,
            "viewbox": "0 0 %d %d" % (MINI_WIDTH, MINI_HEIGHT),
            "base_y": MINI_BASE,
            "left_x": MINI_LEFT - 14,
            "right_x": MINI_RIGHT + 18,
            "ref_y": ref_y,
            "safe_y": safe_y,
            "safe_h": max(0.0, safe_h),
            "marks": marks,
            "line_path": line_path,
            "area_path": area_path,
            "latest_display": latest["display"] if latest else "—",
        })
    return enriched


def build_lipid_overview_svg(series_list):
    """生成四项血脂三年同屏分簇对比 SVG（每簇按自身参考阈值独立归一化，不混量纲）。"""
    clusters = []
    count = max(len(series_list), 1)
    band = (OVERVIEW_WIDTH - 48.0) / count
    bar_w = 34.0
    gap = 14.0

    for idx, item in enumerate(series_list):
        centre_x = 24.0 + (idx + 0.5) * band
        points = item.get("points", [])
        vals = [p["value"] for p in points if p.get("value") is not None]
        ref_line = item.get("ref_line") or 1.0
        ceiling = max(vals + [ref_line]) * 1.18

        def y_of(val):
            ratio = min(max(val / ceiling, 0.0), 1.0)
            return round(OVERVIEW_BASE - ratio * (OVERVIEW_BASE - OVERVIEW_TOP), 1)

        ref_y = y_of(ref_line)
        total_bars_w = 3 * bar_w + 2 * gap
        start_x = centre_x - total_bars_w / 2.0
        bars = []
        trend_coords = []
        for p_idx, pt in enumerate(points[:3]):
            bx = round(start_x + p_idx * (bar_w + gap), 1)
            val = pt.get("value")
            short_year = pt.get("period", "")[:4]
            if val is None:
                bars.append({
                    "x": bx,
                    "centre_x": round(bx + bar_w / 2.0, 1),
                    "width": bar_w,
                    "path": None,
                    "year": short_year,
                    "display": "—",
                    "flag": "missing",
                })
                continue
            by = y_of(val)
            bh = round(OVERVIEW_BASE - by, 1)
            cx = round(bx + bar_w / 2.0, 1)
            trend_coords.append((cx, by))
            bars.append({
                "x": bx,
                "centre_x": cx,
                "y": by,
                "label_y": round(by - 7.0, 1),
                "width": bar_w,
                "path": _rounded_top_bar(bx, by, bar_w, bh, radius=4.0),
                "year": short_year,
                "display": pt.get("display") or ("%.2f" % val),
                "flag": pt.get("flag", "normal"),
            })

        trend_line = None
        if len(trend_coords) >= 2:
            trend_line = "M%.1f %.1f " % trend_coords[0] + " ".join(
                "L%.1f %.1f" % c for c in trend_coords[1:]
            )

        clusters.append({
            "code": item.get("code"),
            "name": item.get("name"),
            "ref_text": item.get("ref_text"),
            "unit": item.get("unit"),
            "badge": item.get("badge"),
            "centre_x": round(centre_x, 1),
            "left_x": round(start_x - 8.0, 1),
            "right_x": round(start_x + total_bars_w + 8.0, 1),
            "ref_y": ref_y,
            "bars": bars,
            "trend_line": trend_line,
        })

    return {
        "viewbox": "0 0 %d %d" % (OVERVIEW_WIDTH, OVERVIEW_HEIGHT),
        "base_y": OVERVIEW_BASE,
        "clusters": clusters,
    }


def _summarize_exercise_brief(exercise):
    totals = exercise_totals(exercise)
    name = totals["name"]
    display_name = "地板卧推" if name == "卧推" else name
    kind = totals["kind"]
    sets = exercise.get("sets") or []
    n_sets = len(sets)
    if kind == "static":
        best_sec = max((s.get("seconds") or 0 for s in sets), default=0)
        return "%s %d秒" % (display_name, best_sec) if n_sets == 1 else "%s %d组（最长 %d秒）" % (display_name, n_sets, best_sec)

    angles = []
    for s in sets:
        ang = s.get("angle")
        if ang is not None and ang not in angles:
            angles.append(ang)
    name_label = display_name + ((" " + "/".join("%s°" % _fmt_num(a) for a in angles)) if angles else "")

    weights = [s.get("weight") for s in sets if s.get("weight") is not None and s.get("weight") > 0]
    top_weight = max(weights) if weights else None

    if kind == "unilateral":
        rep_mins = [
            min(v for v in (s.get("left"), s.get("right")) if v is not None)
            for s in sets
            if s.get("left") is not None or s.get("right") is not None
        ]
        if top_weight and rep_mins and len(set(rep_mins)) == 1 and len(rep_mins) == n_sets:
            return "%s %skg %d×%d" % (name_label, _fmt_num(top_weight), n_sets, rep_mins[0])
        if top_weight:
            return "%s %skg × %d组" % (name_label, _fmt_num(top_weight), n_sets)
        return "%s 自重 × %d组" % (name_label, n_sets)

    reps_list = [s.get("left") for s in sets if s.get("left") is not None]
    if top_weight and reps_list and len(set(reps_list)) == 1 and len(reps_list) == n_sets:
        return "%s %skg %d×%d" % (name_label, _fmt_num(top_weight), n_sets, reps_list[0])
    if top_weight and reps_list:
        return "%s %skg（最高 %d次）" % (name_label, _fmt_num(top_weight), max(reps_list))
    if top_weight:
        return "%s %skg × %d组" % (name_label, _fmt_num(top_weight), n_sets)
    if reps_list:
        return "%s %d组（共 %d次）" % (name_label, n_sets, sum(reps_list))
    return "%s %d组" % (name_label, n_sets)


def _find_full_set_milestones(workouts):
    """扫描真实训练记录，找出核心动作最具代表性的满组里程碑（如地板卧推 13.5kg 3×12）。"""
    best_full = {}
    for workout in sorted(workouts, key=lambda w: w.entry_date):
        for exercise in workout.exercises or []:
            name = exercise.get("name")
            sets = exercise.get("sets") or []
            if len(sets) < 3:
                continue
            kind = movement_kind(name)
            if kind not in ("unilateral", "bilateral"):
                continue
            weights = [s.get("weight") for s in sets]
            if any(w is None or w <= 0 for w in weights) or len(set(weights)) != 1:
                continue
            w_val = weights[0]
            if kind == "unilateral":
                if any(s.get("left") is None or s.get("right") is None or s.get("left") != s.get("right") for s in sets):
                    continue
                reps_per_set = [s.get("left") for s in sets]
            else:
                reps_per_set = [s.get("left") for s in sets if s.get("left") is not None]
            if len(reps_per_set) != len(sets) or len(set(reps_per_set)) != 1:
                continue
            angles = {s.get("angle") for s in sets}
            if len(angles) != 1:
                continue
            angle = next(iter(angles))
            min_rep = reps_per_set[0]
            score = (w_val, min_rep, len(sets))
            if name not in best_full or score >= best_full[name]["score"]:
                milestone = {
                    "score": score,
                    "weight": w_val,
                    "sets": len(sets),
                    "reps": min_rep,
                    "date": workout.entry_date,
                }
                if angle is not None:
                    milestone["angle"] = angle
                best_full[name] = milestone
    return best_full


def fs_weight_top(fs_entry, pr_entry):
    if not pr_entry or not pr_entry.get("weight"):
        return True
    return fs_entry["weight"] >= pr_entry["weight"]


def build_recomp_dashboard(workouts, metrics, today, anthropometrics=None):
    """将 SQLite 里的 workouts 与 body_metrics 实时聚合成健康舱的运动重塑实证面板。"""
    anthropometrics = anthropometrics or {}
    waist_cfg = anthropometrics.get("waist_milestone") or {
        "baseline_cm": 80.0,
        "current_cm": 80.0,
        "delta_cm": 0.0,
    }

    sorted_workouts = sorted(workouts, key=lambda item: item.entry_date, reverse=True)
    active_workouts = [
        w for w in sorted_workouts
        if w.day_type != "休息" and (w.exercises or [])
    ]
    volumes = volume_by_day(sorted_workouts)
    summary = activity_summary(volumes, today.year, today)

    total_sets = 0
    total_tonnage = 0.0
    for w in active_workouts:
        wt = workout_totals(w)
        total_sets += wt["sets"]
        if wt["volume"]:
            total_tonnage += wt["volume"]

    start_date = sorted_workouts[-1].entry_date if sorted_workouts else None
    days_span = None
    if start_date:
        try:
            days_span = (today - date.fromisoformat(start_date)).days + 1
        except ValueError:
            days_span = None

    recent_sessions = []
    for w in active_workouts[:5]:
        try:
            weekday = WEEKDAYS[datetime.strptime(w.entry_date, "%Y-%m-%d").weekday()]
        except ValueError:
            weekday = ""
        wt = workout_totals(w)
        briefs = [_summarize_exercise_brief(ex) for ex in (w.exercises or [])]
        recent_sessions.append({
            "entry_date": w.entry_date,
            "short_date": "%d月%d日" % (int(w.entry_date[5:7]), int(w.entry_date[8:10])) if len(w.entry_date) >= 10 else w.entry_date,
            "weekday": weekday,
            "day_type": w.day_type or "训练",
            "sets": wt["sets"],
            "volume": round(wt["volume"]) if wt["volume"] else None,
            "rpe": w.rpe,
            "briefs": briefs,
            "note": w.note or "",
        })

    pr_list = records(sorted_workouts)
    pr_map = dict(pr_list)
    full_sets = _find_full_set_milestones(sorted_workouts)

    # 构造核心力量里程碑徽章（优先呈现地板卧推满组突破及实时动作库 PR）
    strength_milestones = []
    if "卧推" in full_sets:
        fs = full_sets["卧推"]
        pr_bench = pr_map.get("卧推")
        sub = "峰值负重 %skg × %d次" % (_fmt_num(pr_bench["weight"]), pr_bench["reps"]) if pr_bench else fs["date"]
        strength_milestones.append({
            "name": "地板卧推 Floor Press",
            "highlight": "%skg %d×%d" % (_fmt_num(fs["weight"]), fs["sets"], fs["reps"]),
            "meta": "%s 达成 · %s" % (fs["date"][5:], sub),
        })
    elif "卧推" in pr_map:
        b = pr_map["卧推"]
        strength_milestones.append({
            "name": "地板卧推 Floor Press",
            "highlight": "%skg × %d%s" % (_fmt_num(b["weight"]), b["reps"], b["unit"]),
            "meta": "%s 个人最佳" % b["date"][5:],
        })

    priority_names = ("划船", "侧平举", "上斜卧推", "弯举", "深蹲", "哑铃摇摆", "分腿蹲", "单腿深蹲", "平板支撑")
    label_alias = {
        "划船": "单臂哑铃划船",
        "侧平举": "单侧哑铃侧平举",
        "弯举": "坐姿集中弯举",
        "深蹲": "高脚杯哑铃深蹲",
        "哑铃摇摆": "双手哑铃摇摆",
        "分腿蹲": "保加利亚分腿蹲",
        "单腿深蹲": "单腿手枪蹲控制",
        "平板支撑": "核心平板支撑",
    }
    for move_name in priority_names:
        if len(strength_milestones) >= 6:
            break
        if (
            move_name in full_sets
            and move_name in ("侧平举", "划船", "上斜卧推")
            and fs_weight_top(full_sets[move_name], pr_map.get(move_name))
        ):
            fs = full_sets[move_name]
            angle_prefix = ("%s° · " % _fmt_num(fs["angle"])) if fs.get("angle") is not None else ""
            strength_milestones.append({
                "name": label_alias.get(move_name, move_name),
                "highlight": "%skg %d×%d" % (_fmt_num(fs["weight"]), fs["sets"], fs["reps"]),
                "meta": "%s%s 满组突破" % (angle_prefix, fs["date"][5:]),
            })
        elif move_name in pr_map:
            best = pr_map[move_name]
            if best["weight"]:
                hl = "%skg × %d%s" % (_fmt_num(best["weight"]), best["reps"], best["unit"])
            else:
                hl = "自重 × %d%s" % (best["reps"], best["unit"]) if best["unit"] == "次" else "%d %s" % (best["reps"], best["unit"])
            angle_prefix = ("%s° · " % _fmt_num(best["angle"])) if best.get("angle") is not None else ""
            strength_milestones.append({
                "name": label_alias.get(move_name, move_name),
                "highlight": hl,
                "meta": "%s%s 最佳记录" % (angle_prefix, best["date"][5:]),
            })

    # 若测试集里只有不在上述优先列表中的动作，也照常补齐展示
    existing_titles = {m["name"] for m in strength_milestones}
    for move_name, best in pr_list:
        if len(strength_milestones) >= 6:
            break
        mapped = label_alias.get(move_name, "地板卧推 Floor Press" if move_name == "卧推" else move_name)
        if mapped in existing_titles:
            continue
        hl = (
            "%skg × %d%s" % (_fmt_num(best["weight"]), best["reps"], best["unit"])
            if best["weight"]
            else "%d %s" % (best["reps"], best["unit"])
        )
        angle_prefix = ("%s° · " % _fmt_num(best["angle"])) if best.get("angle") is not None else ""
        strength_milestones.append({
            "name": mapped,
            "highlight": hl,
            "meta": "%s%s 最佳记录" % (angle_prefix, best["date"][5:]),
        })

    weights = [m for m in metrics if getattr(m, "weight_kg", None)]
    waists = [m for m in metrics if getattr(m, "waist_cm", None)]
    latest_weight = weights[-1] if weights else None
    first_weight = weights[0] if weights else None
    latest_waist = waists[-1] if waists else None
    first_waist = waists[0] if waists else None

    waist_current_val = latest_waist.waist_cm if latest_waist else waist_cfg.get("current_cm", 80.0)
    waist_base_val = waist_cfg.get("baseline_cm", 80.0)
    waist_delta = round(waist_current_val - waist_base_val, 1)

    weight_delta = None
    if latest_weight and first_weight and latest_weight.measured_date != first_weight.measured_date:
        weight_delta = round(latest_weight.weight_kg - first_weight.weight_kg, 2)

    return {
        "total_logs": len(sorted_workouts),
        "training_count": len(active_workouts),
        "total_sets": total_sets,
        "total_tonnage_kg": round(total_tonnage),
        "week_streak": summary["week_streak"],
        "start_date": start_date,
        "days_span": days_span,
        "latest_session": recent_sessions[0] if recent_sessions else None,
        "recent_sessions": recent_sessions,
        "strength_milestones": strength_milestones,
        "pr_rows": pr_list,
        "body_chart": build_body_chart(metrics, today),
        "weight_latest": latest_weight,
        "weight_first": first_weight,
        "weight_delta": weight_delta,
        "waist_latest": latest_waist,
        "waist_first": first_waist,
        "waist_baseline_cm": waist_base_val,
        "waist_current_cm": waist_current_val,
        "waist_delta_cm": waist_delta,
    }
