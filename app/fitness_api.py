"""双 Token 分权的健身数据读写 REST API (`/api/fitness/*`)。

仅访问 workouts 与 body_metrics 两张健身表，不读取、不暴露体检档案
(`health_checkups.json`)、日记、书房或文章后台数据，不提供 DELETE 接口。
"""

import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

from flask import Blueprint, current_app, g, jsonify, request

from app.auth import fitness_api_auth_required
from app.database import BodyMetric
from app.diary_policy import diary_date
from app.fitness_activity import activity_summary as fitness_summary, month_summary
from app.fitness_model import (
    ANGLE_STEPS,
    ANGLED_MOVEMENTS,
    BODYWEIGHT_VARIANTS,
    DAY_TYPES,
    DUMBBELL_STEPS,
    MOVEMENTS,
    WEIGHTED_VARIANT,
    balance,
    exercise_totals,
    movement_kind,
    records,
    trend_points,
    volume_by_day,
    workout_totals,
)


fitness_api = Blueprint("fitness_api", __name__, url_prefix="/api/fitness")

_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_MONTH_RE = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
_POSITIVE_INT_RE = re.compile(r"[0-9]+")
_MIN_ENTRY_YEAR = 2000
_MAX_BODY_NOTE_LEN = 200
_MOVEMENT_KIND_MAP = {name: kind for name, kind, _ in MOVEMENTS}


@fitness_api.after_request
def _disable_cache(response):
    response.headers["Cache-Control"] = "no-store"
    return response


def _routes_module():
    from app import routes as routes_module

    return routes_module


def _db():
    return _routes_module().dbHelper


def _timezone():
    return ZoneInfo(current_app.config["BLOG_TIMEZONE"])


def _today_and_now():
    now_dt = datetime.now(_timezone())
    return diary_date(now_dt), now_dt.isoformat(timespec="seconds")


def _json_error(code, message, status):
    return jsonify({"status": "error", "code": code, "message": message}), status


def _parse_iso_date(value, label="日期", min_year=None):
    if not isinstance(value, str) or not _ISO_DATE_RE.fullmatch(value):
        raise ValueError("%s格式须为 YYYY-MM-DD。" % label)
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("%s不是有效的日期。" % label) from exc
    if min_year is not None and parsed.year < min_year:
        raise ValueError("%s年份需不早于 %d 年。" % (label, min_year))
    return parsed


def _parse_month_arg(value):
    if not isinstance(value, str) or not _MONTH_RE.fullmatch(value):
        raise ValueError("month 参数格式须为 YYYY-MM。")
    return int(value[:4]), int(value[5:])


def _parse_int_arg(name, default, minimum, maximum):
    raw = request.args.get(name)
    if raw is None or raw == "":
        return default
    if not _POSITIVE_INT_RE.fullmatch(raw):
        raise ValueError("%s 参数需要是整数。" % name)
    value = int(raw)
    if not minimum <= value <= maximum:
        raise ValueError("%s 参数超出范围（%d..%d）。" % (name, minimum, maximum))
    return value


def _parse_date_range_args():
    raw_start = request.args.get("start")
    raw_end = request.args.get("end")
    start_day = _parse_iso_date(raw_start, "start 参数") if raw_start else None
    end_day = _parse_iso_date(raw_end, "end 参数") if raw_end else None
    if start_day and end_day and start_day > end_day:
        raise ValueError("start 参数不能晚于 end 参数。")
    return start_day, end_day


def _serialize_workout(workout):
    weekday_labels = _routes_module().DIARY_WEEKDAY_LABELS
    try:
        weekday = weekday_labels[date.fromisoformat(workout.entry_date).weekday()]
    except (TypeError, ValueError):
        weekday = ""
    return {
        "entry_date": workout.entry_date,
        "weekday": weekday,
        "day_type": workout.day_type,
        "exercises": workout.exercises or [],
        "rpe": workout.rpe,
        "note": workout.note or "",
        "created_at": workout.created_at or "",
        "updated_at": workout.updated_at or "",
        "totals": workout_totals(workout),
        "exercise_summaries": [exercise_totals(ex) for ex in (workout.exercises or [])],
    }


def _serialize_latest_body(metrics, workouts):
    tiles = _routes_module()._body_metric_tiles(metrics, workouts)
    return {
        "weight": tiles["weight"].to_dict() if tiles["weight"] else None,
        "weight_first": tiles["weight_first"].to_dict() if tiles["weight_first"] else None,
        "waist": tiles["waist"].to_dict() if tiles["waist"] else None,
        "plank": (
            {"entry_date": tiles["plank"][0], "seconds": tiles["plank"][1]}
            if tiles["plank"]
            else None
        ),
        "plank_previous": (
            {"entry_date": tiles["plank_previous"][0], "seconds": tiles["plank_previous"][1]}
            if tiles["plank_previous"]
            else None
        ),
    }


def _parse_api_number(value, minimum, maximum, label, integer=False):
    if isinstance(value, bool):
        raise ValueError("%s 需要是数字。" % label)
    return _routes_module()._parse_number(value, minimum, maximum, label, integer=integer)


def _reject_bool_in_numeric_fields(entry, name):
    for key in ("weight", "left", "right", "reps", "seconds", "angle"):
        if isinstance(entry.get(key), bool):
            raise ValueError("「%s」的 %s 需要是数字。" % (name, key))


def _normalize_api_workout_payload(payload):
    """在不污染数据库 schema 的前提下，为双侧/自重动作提供 `reps` -> `left` 别名。"""
    normalized = dict(payload)
    if isinstance(payload.get("rpe"), bool):
        raise ValueError("RPE 需要是数字。")

    raw_exercises = payload.get("exercises")
    if raw_exercises is None or not isinstance(raw_exercises, list):
        return normalized

    routes_module = _routes_module()
    if len(raw_exercises) > routes_module._MAX_EXERCISES:
        return normalized

    normalized_exercises = []
    for raw in raw_exercises:
        if not isinstance(raw, dict):
            normalized_exercises.append(raw)
            continue
        name = raw.get("name")
        if name not in _MOVEMENT_KIND_MAP:
            normalized_exercises.append(raw)
            continue
        raw_sets = raw.get("sets")
        if not isinstance(raw_sets, list):
            normalized_exercises.append(raw)
            continue
        kind = movement_kind(name)
        normalized_sets = []
        for entry in raw_sets:
            if not isinstance(entry, dict):
                normalized_sets.append(entry)
                continue
            _reject_bool_in_numeric_fields(entry, name)
            item = dict(entry)
            has_left = item.get("left") not in (None, "")
            has_right = item.get("right") not in (None, "")
            has_reps = item.get("reps") not in (None, "")
            if kind in ("bilateral", "bodyweight"):
                if not has_left and has_reps:
                    item["left"] = item["reps"]
            elif kind == "unilateral":
                if not has_left and not has_right and has_reps:
                    raise ValueError(
                        "单侧动作「%s」需分别提供 left 与 right 次数，不能仅传 reps。" % name
                    )
            normalized_sets.append(item)
        normalized_exercises.append({**raw, "sets": normalized_sets})

    normalized["exercises"] = normalized_exercises
    return normalized


def _resolve_target_date(payload, path_date=None, allow_entry_date_alias=False):
    today, _ = _today_and_now()
    today_iso = today.isoformat()

    if path_date is not None:
        target_day = _parse_iso_date(path_date, "日期", min_year=_MIN_ENTRY_YEAR)
        target_iso = target_day.isoformat()
        body_date = payload.get("measured_date") if allow_entry_date_alias else payload.get("entry_date")
        if body_date not in (None, "") and body_date != target_iso:
            raise ValueError("请求体日期与路径日期不一致。")
        if allow_entry_date_alias:
            alias_date = payload.get("entry_date")
            if alias_date not in (None, "") and alias_date != target_iso:
                raise ValueError("请求体日期与路径日期不一致。")
    else:
        if allow_entry_date_alias:
            md = payload.get("measured_date")
            ed = payload.get("entry_date")
            if md not in (None, "") and ed not in (None, "") and md != ed:
                raise ValueError("measured_date 与 entry_date 不一致。")
            raw_date = md if md not in (None, "") else (ed if ed not in (None, "") else today_iso)
        else:
            raw_date = payload.get("entry_date")
            raw_date = raw_date if raw_date not in (None, "") else today_iso
        target_day = _parse_iso_date(raw_date, "日期", min_year=_MIN_ENTRY_YEAR)
        target_iso = target_day.isoformat()

    if target_day > today:
        raise ValueError("不能记录未来的日期。")
    return today_iso, target_iso


def _find_body_metric_by_date(measured_date):
    for metric in _db().get_body_metrics():
        if metric.measured_date == measured_date:
            return metric
    return None


@fitness_api.route("/ping", methods=["GET"])
@fitness_api_auth_required(require_write=False)
def api_ping():
    today, _ = _today_and_now()
    return jsonify(
        {
            "status": "ok",
            "scope": g.fitness_api_scope,
            "today": today.isoformat(),
            "timezone": current_app.config["BLOG_TIMEZONE"],
        }
    )


@fitness_api.route("/schema", methods=["GET"])
@fitness_api_auth_required(require_write=False)
def api_schema():
    routes_module = _routes_module()
    return jsonify(
        {
            "status": "ok",
            "movements": [
                {
                    "name": name,
                    "kind": kind,
                    "part": part,
                    "angled": name in ANGLED_MOVEMENTS,
                }
                for name, kind, part in MOVEMENTS
            ],
            "kinds": {
                "bilateral": {
                    "description": "双侧同时完成，记录总次数（可传 left 或 reps）。",
                    "required_fields": ["left"],
                    "optional_fields": ["weight", "note"],
                    "aliases": {"reps": "left"},
                },
                "unilateral": {
                    "description": "单侧轮流完成，左右各记一个次数（必须分别使用 left / right）。",
                    "required_fields": [],
                    "optional_fields": ["weight", "left", "right", "angle", "note"],
                },
                "bodyweight": {
                    "description": "自重动作，记录次数（可传 left 或 reps）；仅负重做法允许填 weight。",
                    "required_fields": ["left"],
                    "optional_fields": ["variant", "weight", "note"],
                    "aliases": {"reps": "left"},
                },
                "static": {
                    "description": "静力保持动作，仅记录秒数。",
                    "required_fields": ["seconds"],
                    "optional_fields": ["note"],
                },
            },
            "day_types": list(DAY_TYPES) + ["训练"],
            "bodyweight_variants": list(BODYWEIGHT_VARIANTS),
            "weighted_variant": WEIGHTED_VARIANT,
            "dumbbell_steps": list(DUMBBELL_STEPS),
            "angled_movements": list(ANGLED_MOVEMENTS),
            "angle_steps": list(ANGLE_STEPS),
            "limits": {
                "max_exercises": routes_module._MAX_EXERCISES,
                "max_sets_per_exercise": routes_module._MAX_SETS,
                "weight": [0, 200],
                "added_weight": [0.5, 200],
                "reps": [1, 500],
                "seconds": [1, 3600],
                "angle": [5, 85],
                "rpe": [1, 10],
                "weight_kg": [20, 300],
                "waist_cm": [30, 200],
                "workout_note_max_length": 2000,
                "set_note_max_length": 120,
                "body_note_max_length": _MAX_BODY_NOTE_LEN,
            },
        }
    )


@fitness_api.route("/summary", methods=["GET"])
@fitness_api_auth_required(require_write=False)
def api_summary():
    today, _ = _today_and_now()
    try:
        year = _parse_int_arg("year", today.year, 1, today.year)
        recent = _parse_int_arg("recent", 10, 1, 60)
        body_limit = _parse_int_arg("body_limit", 20, 1, 365)
    except ValueError as exc:
        return _json_error("invalid_parameter", str(exc), 400)

    db = _db()
    workouts = db.get_all_workouts()
    metrics = db.get_body_metrics()
    volumes = volume_by_day(workouts)
    today_workout = db.get_workout_by_date(today.isoformat())

    return jsonify(
        {
            "status": "ok",
            "today": today.isoformat(),
            "today_workout": _serialize_workout(today_workout) if today_workout else None,
            "activity": fitness_summary(volumes, year, today),
            "current_month": {
                "year": today.year,
                "month": today.month,
                **month_summary(workouts, today.year, today.month),
            },
            "records": [{"name": name, **best} for name, best in records(workouts)],
            "balance": balance(workouts),
            "trend": trend_points(workouts)[-30:],
            "latest_body": _serialize_latest_body(metrics, workouts),
            "recent_workouts": [_serialize_workout(w) for w in workouts[:recent]],
            "recent_body_metrics": [m.to_dict() for m in list(reversed(metrics))[:body_limit]],
        }
    )


@fitness_api.route("/workouts", methods=["GET"])
@fitness_api_auth_required(require_write=False)
def api_list_workouts():
    try:
        month_raw = request.args.get("month")
        month_prefix = None
        if month_raw:
            year, month = _parse_month_arg(month_raw)
            month_prefix = "%04d-%02d-" % (year, month)
        start_day, end_day = _parse_date_range_args()
        limit = _parse_int_arg("limit", 30, 1, 366)
    except ValueError as exc:
        return _json_error("invalid_parameter", str(exc), 400)

    day_type = request.args.get("day_type")
    items = []
    for workout in _db().get_all_workouts():
        entry_date = workout.entry_date
        if month_prefix and not entry_date.startswith(month_prefix):
            continue
        if day_type and workout.day_type != day_type:
            continue
        if start_day or end_day:
            try:
                entry_day = date.fromisoformat(entry_date)
            except (TypeError, ValueError):
                continue
            if start_day and entry_day < start_day:
                continue
            if end_day and entry_day > end_day:
                continue
        items.append(_serialize_workout(workout))
        if len(items) >= limit:
            break

    return jsonify({"status": "ok", "count": len(items), "workouts": items})


@fitness_api.route("/workouts/<string:entry_date>", methods=["GET"])
@fitness_api_auth_required(require_write=False)
def api_get_workout(entry_date):
    try:
        _parse_iso_date(entry_date, "entry_date")
    except ValueError as exc:
        return _json_error("invalid_parameter", str(exc), 400)

    workout = _db().get_workout_by_date(entry_date)
    if workout is None:
        return _json_error("not_found", "未找到该日期的训练记录。", 404)

    body_metric = _find_body_metric_by_date(entry_date)
    return jsonify(
        {
            "status": "ok",
            "workout": _serialize_workout(workout),
            "body_metric": body_metric.to_dict() if body_metric else None,
        }
    )


def _save_workout_impl(path_date=None):
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _json_error("invalid_payload", "提交格式不正确，需要 JSON 对象。", 400)

    try:
        today_iso, target_iso = _resolve_target_date(payload, path_date=path_date)
        normalized = _normalize_api_workout_payload(payload)
        workout = _routes_module()._parse_workout_payload(normalized, target_iso)
        body_weight = _parse_api_number(payload.get("weight_kg"), 20, 300, "体重")
        waist = _parse_api_number(payload.get("waist_cm"), 30, 200, "腰围")
    except ValueError as exc:
        return _json_error("invalid_payload", str(exc), 400)

    _, now_iso = _today_and_now()
    db = _db()
    existing = db.get_workout_by_date(target_iso)
    workout.created_at = existing.created_at if (existing and existing.created_at) else now_iso
    workout.updated_at = now_iso

    try:
        result = db.save_workout(workout, today_iso, allow_past=True)
    except ValueError as exc:
        return _json_error("invalid_payload", str(exc), 400)

    if body_weight is not None or waist is not None:
        db.save_body_metric(
            BodyMetric(measured_date=target_iso, weight_kg=body_weight, waist_cm=waist)
        )

    saved = db.get_workout_by_date(target_iso) or workout
    return jsonify(
        {
            "status": result.get("status", "success"),
            "operation": result.get("operation"),
            "message": result.get("message"),
            "workout": _serialize_workout(saved),
            "totals": workout_totals(saved),
        }
    )


@fitness_api.route("/workouts", methods=["POST"])
@fitness_api_auth_required(require_write=True)
def api_create_workout():
    return _save_workout_impl()


@fitness_api.route("/workouts/<string:entry_date>", methods=["PUT"])
@fitness_api_auth_required(require_write=True)
def api_put_workout(entry_date):
    return _save_workout_impl(path_date=entry_date)


@fitness_api.route("/body", methods=["GET"])
@fitness_api_auth_required(require_write=False)
def api_list_body():
    try:
        start_day, end_day = _parse_date_range_args()
        limit = _parse_int_arg("limit", 90, 1, 1000)
    except ValueError as exc:
        return _json_error("invalid_parameter", str(exc), 400)

    items = []
    for metric in reversed(_db().get_body_metrics()):
        if start_day or end_day:
            try:
                measured_day = date.fromisoformat(metric.measured_date)
            except (TypeError, ValueError):
                continue
            if start_day and measured_day < start_day:
                continue
            if end_day and measured_day > end_day:
                continue
        items.append(metric.to_dict())
        if len(items) >= limit:
            break

    return jsonify({"status": "ok", "count": len(items), "metrics": items})


def _save_body_impl(path_date=None):
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _json_error("invalid_payload", "提交格式不正确，需要 JSON 对象。", 400)

    try:
        _, target_iso = _resolve_target_date(
            payload, path_date=path_date, allow_entry_date_alias=True
        )
        weight = _parse_api_number(payload.get("weight_kg"), 20, 300, "体重")
        waist = _parse_api_number(payload.get("waist_cm"), 30, 200, "腰围")
        raw_note = payload.get("note")
        if raw_note is None:
            note = ""
        elif isinstance(raw_note, str):
            note = raw_note.strip()
            if len(note) > _MAX_BODY_NOTE_LEN:
                raise ValueError("备注长度不能超过 %d 个字符。" % _MAX_BODY_NOTE_LEN)
        else:
            raise ValueError("备注需要是字符串。")
    except ValueError as exc:
        return _json_error("invalid_payload", str(exc), 400)

    existing = _find_body_metric_by_date(target_iso)
    if weight is None and waist is None and not (existing and note):
        return _json_error("invalid_payload", "至少需要提供 weight_kg 或 waist_cm 之一。", 400)

    metric = BodyMetric(
        measured_date=target_iso,
        weight_kg=weight,
        waist_cm=waist,
        note=note,
    )
    operation = _db().save_body_metric(metric)
    saved = _find_body_metric_by_date(target_iso) or metric
    return jsonify(
        {
            "status": "success",
            "operation": operation,
            "metric": saved.to_dict(),
        }
    )


@fitness_api.route("/body", methods=["POST"])
@fitness_api_auth_required(require_write=True)
def api_create_body():
    return _save_body_impl()


@fitness_api.route("/body/<string:measured_date>", methods=["PUT"])
@fitness_api_auth_required(require_write=True)
def api_put_body(measured_date):
    return _save_body_impl(path_date=measured_date)
