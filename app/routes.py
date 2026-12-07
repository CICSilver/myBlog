from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    render_template_string,
    send_from_directory,
    session,
    url_for,
)
import hmac
from jinja2.exceptions import TemplateNotFound
from app.database import BodyMetric, DatabaseHelper, Blog, Diary, Workout, normalize_cover_url
from app.fitness_activity import (
    build_activity_calendar as build_fitness_calendar,
    build_body_chart,
    build_chart,
    build_month_calendar as build_fitness_month,
    build_year_overview as build_fitness_year,
    activity_summary as fitness_summary,
    month_summary,
)
from app.fitness_model import (
    BODYWEIGHT_VARIANTS,
    DAY_TYPES,
    MOVEMENT_PART,
    MOVEMENTS,
    WEIGHTED_VARIANT,
    balance,
    exercise_totals,
    movement_kind,
    records,
    volume_by_day,
    weight_options,
    workout_totals,
)
from app.auth import (
    CSRF_SESSION_KEY,
    admin_logout,
    current_admin_authenticated,
    login_required,
    validate_csrf_token,
)
from app.poetry import get_poetry_manager
from app.health_archive import build_recomp_dashboard, load_health_checkups
from app.study_epub import EpubError, read_epub_asset, render_epub_chapter
from app.study_store import (
    BookNotFoundError,
    BookTooLargeError,
    BookmarkNotFoundError,
    DuplicateBookError,
    default_study_store,
)
from app.excerpt import blog_sort_key, enrich_blog_entry, enrich_blog_list, format_blog_dates
from app.diary_policy import diary_date, location_needs_retry, better_location
from app.diary_metadata import fetch_diary_metadata
from app.diary_activity import (
    activity_summary,
    build_activity_calendar,
    build_month_calendar,
    build_year_overview,
    diary_activity_counts,
    word_milestone,
    year_char_total,
)
from app.view_filter import (
    EFFECTIVE_VIEW_SECONDS,
    READING_HEARTBEAT_SECONDS,
    is_crawler_user_agent,
    is_effective_reading_seconds,
    is_loopback_ip,
    is_verified_crawler_ip,
    normalize_reading_seconds,
)
from datetime import date, datetime, timedelta
import json
import math
import os
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

main = Blueprint('main', __name__)
dbHelper = DatabaseHelper()
study_store = default_study_store
SITE_NAME = "Silver's Blog"
PERSONAL_INTRO = "人事匆匆，或许有些可以留在这里。"
SUPPORTED_IMAGE_EXTENSIONS = {
    ".jpg": "jpg",
    ".jpeg": "jpg",
    ".png": "png",
    ".webp": "webp",
}
DIARY_WEEKDAY_LABELS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
# ========================= 辅助函数 =========================
def get_site_context():
    return {
        "site_name": SITE_NAME,
        "personal_intro": PERSONAL_INTRO,
    }

def init_index_with_blogs(_blogs, archive_filter=None):
    categories = dbHelper.get_all_categories() or []
    raw_dates = dbHelper.get_all_date() or []
    dateList = [item for item in raw_dates if (item.get("num") or 0) > 0]

    category_total = sum(int(category.get("num") or 0) for category in categories)
    all_blogs = dbHelper.get_all_blogs() if hasattr(dbHelper, "get_all_blogs") else []
    total_blog_count = len(all_blogs) if all_blogs else category_total

    enriched_blogs = enrich_blog_list(_blogs)

    poem_today = None
    is_today_liked = False
    try:
        from app.poetry import get_poetry_manager
        manager = get_poetry_manager()
        poem_today = manager.get_daily_poem()
        can_read_server_prefs = bool(
            current_admin_authenticated()
            or current_app.config.get("POETRY_ALLOW_ANONYMOUS_WRITE") is True
        )
        if can_read_server_prefs:
            user_prefs = manager.get_user_preferences()
            is_today_liked = bool(poem_today and poem_today.get("id") in user_prefs.get("liked_poem_ids", []))
    except Exception:
        poem_today = None
        is_today_liked = False

    return render_template(
        'index.html',
        blogs=enriched_blogs,
        categories=categories,
        dateList=dateList,
        total_blog_count=total_blog_count,
        archive_filter=archive_filter,
        poem_today=poem_today,
        is_today_liked=is_today_liked,
        **get_site_context(),
    )

def _image_upload_error(message, status_code=400):
    return jsonify({"status": "error", "message": message}), status_code


def _detect_image_type(payload):
    if payload.startswith(b"\xff\xd8\xff"):
        return "jpg"

    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"

    if len(payload) >= 12 and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        return "webp"

    return None


def _allowed_image_extension(filename):
    _, extension = os.path.splitext(filename or "")
    return SUPPORTED_IMAGE_EXTENSIONS.get(extension.lower())


def _image_size_message(image_label, max_bytes):
    return "{0}不能超过 {1}MB。".format(image_label, max_bytes // (1024 * 1024))


def _store_uploaded_image(uploaded_file, upload_dir, max_bytes, image_label):
    if uploaded_file is None:
        return None, _image_upload_error("请选择要上传的{0}。".format(image_label))

    expected_type = _allowed_image_extension(uploaded_file.filename)
    if expected_type is None:
        return None, _image_upload_error("{0}仅支持 JPG、PNG 或 WebP。".format(image_label))

    payload = uploaded_file.stream.read(max_bytes + 1)
    if len(payload) > max_bytes:
        return None, _image_upload_error(_image_size_message(image_label, max_bytes), 413)

    if not payload:
        return None, _image_upload_error("{0}不能为空。".format(image_label))

    detected_type = _detect_image_type(payload)
    if detected_type is None:
        return None, _image_upload_error("{0}格式无法识别。".format(image_label))

    if detected_type != expected_type:
        return None, _image_upload_error("{0}扩展名与实际格式不一致。".format(image_label))

    now = datetime.now()
    year = now.strftime("%Y")
    month = now.strftime("%m")
    filename = "{0}.{1}".format(secrets.token_urlsafe(16), detected_type)
    relative_path = os.path.join(year, month, filename)
    target_path = os.path.join(upload_dir, relative_path)
    os.makedirs(os.path.dirname(target_path), exist_ok=True)

    with open(target_path, "wb") as image_file:
        image_file.write(payload)

    return "/".join((year, month, filename)), None


def _parse_diary_coordinates(latitude, longitude, accuracy):
    latitude = "" if latitude is None else str(latitude).strip()
    longitude = "" if longitude is None else str(longitude).strip()
    accuracy = "" if accuracy is None else str(accuracy).strip()

    if not latitude and not longitude and not accuracy:
        return None

    if not latitude or not longitude:
        raise ValueError("定位坐标不完整。")

    try:
        latitude_value = float(latitude)
        longitude_value = float(longitude)
        accuracy_value = float(accuracy) if accuracy else None
    except ValueError:
        raise ValueError("定位坐标格式无效。")

    numeric_values = [latitude_value, longitude_value]
    if accuracy_value is not None:
        numeric_values.append(accuracy_value)
    if not all(math.isfinite(value) for value in numeric_values):
        raise ValueError("定位坐标必须是有限数字。")
    if not -90 <= latitude_value <= 90 or not -180 <= longitude_value <= 180:
        raise ValueError("定位坐标超出有效范围。")
    if accuracy_value is not None and accuracy_value < 0:
        raise ValueError("定位精度不能小于零。")

    return latitude_value, longitude_value, accuracy_value


# =========================== 路由 ===========================
@main.route('/')
def index():
    return init_index_with_blogs(dbHelper.get_recent_blogs())

@main.route('/media/covers/<path:filename>')
def media_cover(filename):
    return send_from_directory(current_app.config["BLOG_COVER_UPLOAD_DIR"], filename)


@main.route('/media/articles/<path:filename>')
def media_article_image(filename):
    return send_from_directory(current_app.config["BLOG_ARTICLE_IMAGE_UPLOAD_DIR"], filename)


@main.route('/media/diaries/<path:filename>')
@login_required
def media_diary_image(filename):
    return send_from_directory(current_app.config["BLOG_DIARY_IMAGE_UPLOAD_DIR"], filename)


@main.route('/diary', methods=['GET'])
@login_required
def diary():
    timezone = ZoneInfo(current_app.config["BLOG_TIMEZONE"])
    now = datetime.now(timezone)
    today = diary_date(now)
    today_date = today.isoformat()

    month_value = request.args.get("month", today.strftime("%Y-%m"))
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month_value):
        abort(400)

    archive_year = int(month_value[:4])
    archive_month = int(month_value[5:])
    try:
        datetime(archive_year, archive_month, 1)
    except ValueError:
        abort(400)
    if (archive_year, archive_month) > (today.year, today.month):
        abort(400)

    diaries = dbHelper.get_diaries_by_month(str(archive_year), archive_month)
    for diary_entry in diaries:
        diary_entry.weekday_label = DIARY_WEEKDAY_LABELS[
            datetime.strptime(diary_entry.entry_date, "%Y-%m-%d").weekday()
        ]

    is_current_month = (archive_year, archive_month) == (today.year, today.month)
    today_diary = dbHelper.get_diary_by_date(today_date) if is_current_month else None
    activity_counts = diary_activity_counts(dbHelper.get_all_diaries(), today)
    month_calendar = build_month_calendar(activity_counts, archive_year, archive_month, today)
    for week in month_calendar["weeks"]:
        for day in week["days"]:
            if day and day["count"]:
                day["url"] = _diary_detail_url(day["date"])
    first_of_month = date(archive_year, archive_month, 1)
    previous_month = first_of_month - timedelta(days=1) if first_of_month > date.min else None
    next_month = (first_of_month + timedelta(days=32)).replace(day=1)

    return render_template(
        'diary.html',
        diaries=diaries,
        today_diary=today_diary,
        retry_location=location_needs_retry(today_diary.location if today_diary else {}),
        today_date=today_date,
        today_weekday=DIARY_WEEKDAY_LABELS[today.weekday()],
        is_current_month=is_current_month,
        archive_year=archive_year,
        archive_month=archive_month,
        archive_count=len(diaries),
        month_value=month_value,
        activity=activity_summary(activity_counts, archive_year, today),
        month_calendar=month_calendar,
        year_overview=build_year_overview(activity_counts, archive_year, today),
        milestone=word_milestone(year_char_total(activity_counts, archive_year)),
        previous_month_value=previous_month.strftime("%Y-%m") if previous_month else None,
        next_month_value=None if is_current_month else next_month.strftime("%Y-%m"),
        today_month=today.strftime("%Y-%m"),
        **get_site_context(),
    )


def _diary_detail_url(entry_date):
    year, month, day = map(int, entry_date.split("-"))
    return url_for("main.diary_detail", year=year, month=month, day=day)


@main.route('/diary/activity', methods=['GET'])
@login_required
def diary_activity():
    today = diary_date(datetime.now(ZoneInfo(current_app.config["BLOG_TIMEZONE"])))
    year_value = request.args.get("year", str(today.year))
    if not re.fullmatch(r"[0-9]{1,4}", year_value) or not 1 <= int(year_value) <= today.year:
        return jsonify({"message": "请选择有效年份。"}), 400
    counts = diary_activity_counts(dbHelper.get_all_diaries(), today)
    calendar = build_activity_calendar(counts, int(year_value), today)
    for day in calendar["days"]:
        if day is not None:
            day["url"] = _diary_detail_url(day["date"]) if day["count"] else None
    response = jsonify(calendar)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@main.route('/diary', methods=['POST'])
@login_required
def save_diary():
    validate_csrf_token()

    content = request.form.get("content", "")
    if not content.strip():
        return jsonify({"status": "error", "message": "日记正文不能为空。"}), 400

    uploaded_files = [
        uploaded_file
        for uploaded_file in request.files.getlist("diary-image")
        if uploaded_file is not None and uploaded_file.filename
    ]
    if len(uploaded_files) > 1:
        return _image_upload_error("日记仅支持上传一张图片。")

    timezone = ZoneInfo(current_app.config["BLOG_TIMEZONE"])
    now = datetime.now(timezone)
    today = diary_date(now)
    today_date = today.isoformat()
    if request.form.get("entry_date") not in (None, "", today_date):
        return jsonify({"status": "error", "message": "已超过这篇日记的可编辑时间，请刷新页面后记录新一天。"}), 409
    existing_diary = dbHelper.get_diary_by_date(today_date)
    old_location = existing_diary.location if existing_diary else {}
    old_weather = existing_diary.weather if existing_diary else {}

    try:
        submitted_coordinates = _parse_diary_coordinates(
            request.form.get("latitude"),
            request.form.get("longitude"),
            request.form.get("accuracy"),
        )

        stored_coordinates = None
        if (
            old_location.get("latitude") not in (None, "")
            and old_location.get("longitude") not in (None, "")
        ):
            stored_coordinates = _parse_diary_coordinates(
                old_location.get("latitude"),
                old_location.get("longitude"),
                old_location.get("accuracy_m"),
            )
    except ValueError as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400

    location_needs_metadata = (
        not old_location
        or old_location.get("formatted_address") in (None, "")
    )
    weather_needs_metadata = (
        not old_weather
        or old_weather.get("condition") in (None, "")
        or old_weather.get("temperature_c") in (None, "")
    )
    location = old_location
    weather = old_weather
    warnings = []
    retry_location = location_needs_retry(old_location) and submitted_coordinates is not None
    if location_needs_metadata or weather_needs_metadata or retry_location:
        coordinates = submitted_coordinates if retry_location else (stored_coordinates or submitted_coordinates)
        if coordinates is None:
            warnings.append("当前连接未提供定位，天气和位置未记录。")
        else:
            latitude, longitude, accuracy = coordinates
            metadata = fetch_diary_metadata(
                latitude,
                longitude,
                accuracy,
                current_app.config["BLOG_AMAP_WEB_SERVICE_KEY"],
            )
            if better_location(old_location, metadata["location"]) or not stored_coordinates:
                location = metadata["location"]
            elif not retry_location:
                location = metadata["location"]
            if weather_needs_metadata:
                weather = metadata["weather"]
            warnings.extend(metadata["warnings"])

    new_image_path = None
    new_image_disk_path = None
    if uploaded_files:
        new_image_path, error_response = _store_uploaded_image(
            uploaded_files[0],
            current_app.config["BLOG_DIARY_IMAGE_UPLOAD_DIR"],
            int(current_app.config["BLOG_DIARY_IMAGE_MAX_BYTES"]),
            "日记图片",
        )
        if error_response:
            return error_response
        new_image_disk_path = os.path.join(
            current_app.config["BLOG_DIARY_IMAGE_UPLOAD_DIR"],
            *new_image_path.split("/"),
        )

    if new_image_path:
        image_url = new_image_path
    elif request.form.get("remove-image") == "1":
        image_url = ""
    elif existing_diary:
        image_url = existing_diary.image_url
    else:
        image_url = ""

    timestamp = now.isoformat(timespec="seconds")
    diary_entry = Diary(
        entry_date=today_date,
        content=content,
        image_url=image_url,
        created_at=(
            existing_diary.created_at
            if existing_diary and existing_diary.created_at
            else timestamp
        ),
        updated_at=timestamp,
        location=location,
        weather=weather,
    )

    try:
        result = dbHelper.save_today_diary(diary_entry, today_date)
    except ValueError as exc:
        if new_image_disk_path:
            try:
                os.remove(new_image_disk_path)
            except FileNotFoundError:
                pass
        return jsonify({"status": "error", "message": str(exc)}), 400
    except Exception:
        if new_image_disk_path:
            try:
                os.remove(new_image_disk_path)
            except OSError:
                pass
        raise

    return jsonify(
        {
            "status": "success",
            "operation": result["operation"],
            "message": result["message"],
            "detail_url": url_for(
                "main.diary_detail",
                year=today.year,
                month=today.month,
                day=today.day,
            ),
            "warnings": warnings,
        }
    )


@main.route('/diary/<int:year>/<int:month>/<int:day>')
@login_required
def diary_detail(year, month, day):
    try:
        entry_date = datetime(year, month, day).date()
    except ValueError:
        return render_template('404.html', **get_site_context()), 404

    diary_entry = dbHelper.get_diary_by_date(entry_date.isoformat())
    if diary_entry is None:
        return render_template('404.html', **get_site_context()), 404

    diary_entry.weekday_label = DIARY_WEEKDAY_LABELS[entry_date.weekday()]
    all_diaries = dbHelper.get_all_diaries()
    all_diaries.sort(key=lambda item: item.entry_date)
    for item in all_diaries:
        item.weekday_label = DIARY_WEEKDAY_LABELS[
            datetime.strptime(item.entry_date, "%Y-%m-%d").weekday()
        ]

    entry_dates = [item.entry_date for item in all_diaries]
    diary_index = entry_dates.index(diary_entry.entry_date)
    previous_diary = all_diaries[diary_index - 1] if diary_index > 0 else None
    next_diary = (
        all_diaries[diary_index + 1]
        if diary_index + 1 < len(all_diaries)
        else None
    )
    today = diary_date(datetime.now(ZoneInfo(current_app.config["BLOG_TIMEZONE"])))

    return render_template(
        'diary_detail.html',
        diary=diary_entry,
        is_today=entry_date == today,
        previous_diary=previous_diary,
        next_diary=next_diary,
        **get_site_context(),
    )

# ========================= 健身 =========================
FITNESS_CHART_DAYS = 30
_MAX_EXERCISES = 12
_MAX_SETS = 20


@main.route('/fitness', methods=['GET'])
@login_required
def fitness():
    timezone = ZoneInfo(current_app.config["BLOG_TIMEZONE"])
    today = diary_date(datetime.now(timezone))

    month_value = request.args.get("month", today.strftime("%Y-%m"))
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month_value):
        abort(400)
    archive_year, archive_month = int(month_value[:4]), int(month_value[5:])
    if (archive_year, archive_month) > (today.year, today.month):
        abort(400)

    workouts = dbHelper.get_all_workouts()
    volumes = volume_by_day(workouts)
    month_workouts = dbHelper.get_workouts_by_month(archive_year, archive_month)
    is_current_month = (archive_year, archive_month) == (today.year, today.month)
    today_workout = dbHelper.get_workout_by_date(today.isoformat()) if is_current_month else None

    first_of_month = date(archive_year, archive_month, 1)
    previous_month = first_of_month - timedelta(days=1) if first_of_month > date.min else None
    next_month = (first_of_month + timedelta(days=32)).replace(day=1)

    metrics = dbHelper.get_body_metrics()
    return render_template(
        'fitness.html',
        workouts=[_decorate_workout(workout) for workout in month_workouts
                  if workout.entry_date != today.isoformat()],
        today_workout=_decorate_workout(today_workout) if today_workout else None,
        today_date=today.isoformat(),
        today_weekday=DIARY_WEEKDAY_LABELS[today.weekday()],
        is_current_month=is_current_month,
        archive_year=archive_year,
        archive_month=archive_month,
        month_stats=month_summary(workouts, archive_year, archive_month),
        activity=fitness_summary(volumes, archive_year, today),
        month_calendar=build_fitness_month(volumes, archive_year, archive_month, today),
        year_overview=build_fitness_year(volumes, archive_year, today),
        chart=build_chart(workouts, FITNESS_CHART_DAYS, today),
        body_chart=build_body_chart(metrics, today),
        balance_rows=balance(workouts),
        record_rows=records(workouts),
        body_metrics=_body_metric_tiles(metrics, workouts),
        movements=MOVEMENTS,
        bodyweight_variants=BODYWEIGHT_VARIANTS,
        weighted_variant=WEIGHTED_VARIANT,
        day_types=DAY_TYPES,
        weight_steps=weight_options(workouts),
        previous_month_value=previous_month.strftime("%Y-%m") if previous_month else None,
        next_month_value=None if is_current_month else next_month.strftime("%Y-%m"),
        today_month=today.strftime("%Y-%m"),
        last_session=_previous_session_label(workouts, today),
        repeat_template=_repeat_template(workouts, today),
        **get_site_context(),
    )


@main.route('/fitness/activity', methods=['GET'])
@login_required
def fitness_activity():
    today = diary_date(datetime.now(ZoneInfo(current_app.config["BLOG_TIMEZONE"])))
    year_value = request.args.get("year", str(today.year))
    if not re.fullmatch(r"[0-9]{1,4}", year_value) or not 1 <= int(year_value) <= today.year:
        return jsonify({"message": "请选择有效年份。"}), 400
    calendar_data = build_fitness_calendar(dbHelper.get_all_workouts(), int(year_value), today)
    response = jsonify(calendar_data)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@main.route('/fitness', methods=['POST'])
@login_required
def save_fitness():
    validate_csrf_token()
    today = diary_date(datetime.now(ZoneInfo(current_app.config["BLOG_TIMEZONE"])))
    today_date = today.isoformat()

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"status": "error", "message": "提交格式不正确。"}), 400
    if payload.get("entry_date") not in (None, "", today_date):
        return jsonify({"status": "error", "message": "只能保存当天的训练，请刷新页面。"}), 409

    try:
        workout = _parse_workout_payload(payload, today_date)
    except ValueError as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400

    now = datetime.now(ZoneInfo(current_app.config["BLOG_TIMEZONE"])).isoformat(timespec="seconds")
    workout.created_at = workout.created_at or now
    workout.updated_at = now
    result = dbHelper.save_workout(workout, today_date)

    # 这两个平时由 /fitness/body 在改动时就存掉了；这里再收一次，
    # 是为了那次请求失败（离线之类）时不至于把数字丢了。
    body_weight = _parse_number(payload.get("weight_kg"), 20, 300, "体重")
    waist = _parse_number(payload.get("waist_cm"), 30, 200, "腰围")
    if body_weight is not None or waist is not None:
        dbHelper.save_body_metric(BodyMetric(
            measured_date=today_date, weight_kg=body_weight, waist_cm=waist))

    return jsonify({**result, "totals": workout_totals(workout)})


@main.route('/fitness/body', methods=['POST'])
@login_required
def save_body_metric():
    """单独记一次身体数据。

    体重是早上称的，训练是晚上练的——两件事不该绑在一起。称完就能存，
    不用先凑出一次完整的训练，换台设备打开也还在。
    """
    validate_csrf_token()
    today = diary_date(datetime.now(ZoneInfo(current_app.config["BLOG_TIMEZONE"])))
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"status": "error", "message": "提交格式不正确。"}), 400

    try:
        weight = _parse_number(payload.get("weight_kg"), 20, 300, "体重")
        waist = _parse_number(payload.get("waist_cm"), 30, 200, "腰围")
    except ValueError as exc:
        return jsonify({"status": "error", "message": str(exc)}), 400
    if weight is None and waist is None:
        return jsonify({"status": "error", "message": "没有要记的数字。"}), 400

    dbHelper.save_body_metric(BodyMetric(
        measured_date=today.isoformat(), weight_kg=weight, waist_cm=waist))
    return jsonify({"status": "success", "message": "已记下。"})


def _parse_workout_payload(payload, today_date):
    raw_exercises = payload.get("exercises") or []
    if not isinstance(raw_exercises, list) or len(raw_exercises) > _MAX_EXERCISES:
        raise ValueError("动作数量超出范围。")

    exercises = []
    for raw in raw_exercises:
        if not isinstance(raw, dict):
            raise ValueError("动作格式不正确。")
        name = raw.get("name")
        if name not in dict((item[0], item[1]) for item in MOVEMENTS):
            raise ValueError("不认识的动作：%s" % name)
        kind = movement_kind(name)
        raw_sets = raw.get("sets") or []
        if not isinstance(raw_sets, list) or not raw_sets or len(raw_sets) > _MAX_SETS:
            raise ValueError("「%s」的组数超出范围。" % name)
        exercises.append({"name": name, "sets": [_parse_set(entry, kind, name) for entry in raw_sets]})

    day_type = payload.get("day_type")
    if not day_type:
        if not exercises:
            day_type = "休息"
        else:
            parts = {MOVEMENT_PART.get(ex["name"]) for ex in exercises}
            if parts == {"下肢"}:
                day_type = "下肢"
            elif parts == {"上肢"}:
                day_type = "上肢"
            else:
                day_type = "训练"
    elif day_type not in DAY_TYPES and day_type != "训练":
        raise ValueError("请选择训练类型。")

    if day_type == "休息" and exercises:
        raise ValueError("休息日不该有动作。")
    if day_type != "休息" and not exercises:
        raise ValueError("至少记一个动作。")

    return Workout(
        entry_date=today_date,
        day_type=day_type,
        exercises=exercises,
        rpe=_parse_number(payload.get("rpe"), 1, 10, "RPE", integer=True),
        note=str(payload.get("note") or "")[:2000],
    )


def _parse_set(entry, kind, name):
    if not isinstance(entry, dict):
        raise ValueError("「%s」的组格式不正确。" % name)
    note = str(entry.get("note") or "")[:120]
    if kind == "static":
        seconds = _parse_number(entry.get("seconds"), 1, 3600, "「%s」的时长" % name, integer=True)
        if seconds is None:
            raise ValueError("「%s」需要填时长。" % name)
        return {"seconds": seconds, "note": note}

    if kind == "bodyweight":
        reps = _parse_number(entry.get("left"), 1, 500, "「%s」的次数" % name, integer=True)
        if reps is None:
            raise ValueError("「%s」需要填次数。" % name)
        variant = str(entry.get("variant") or BODYWEIGHT_VARIANTS[0])
        if variant not in BODYWEIGHT_VARIANTS:
            raise ValueError("「%s」没有「%s」这种做法。" % (name, variant))
        # 只有负重那档有重量可填；别的做法就算送了重量也不收，
        # 不然同一个动作有时候算得出容量有时候算不出。
        added = None
        if variant == WEIGHTED_VARIANT:
            added = _parse_number(entry.get("weight"), 0.5, 200, "「%s」加的重量" % name)
            if added is None:
                raise ValueError("「%s」选了负重，要填加了多少公斤。" % name)
        return {"weight": added, "left": reps, "right": None,
                "variant": variant, "note": note}

    weight = _parse_number(entry.get("weight"), 0, 200, "「%s」的重量" % name)
    if weight == 0:
        weight = 0
    left = _parse_number(entry.get("left"), 1, 500, "「%s」的次数" % name, integer=True)
    right = _parse_number(entry.get("right"), 1, 500, "「%s」的次数" % name, integer=True)
    if weight is None and left is None and right is None and not note:
        raise ValueError("「%s」有空组，删掉它或者填上数字。" % name)
    if kind == "bilateral":
        # 双侧只有一个次数，存在 left 上；right 留空，别让它看起来像漏了一侧。
        return {"weight": weight, "left": left, "right": None, "note": note}
    # 只记了重量、次数没记下来是真实会发生的（历史记录里就有），照存，
    # 容量那天会标成“未记录”而不是零——路由不该比模型更严。
    return {"weight": weight, "left": left, "right": right, "note": note}


def _parse_number(value, minimum, maximum, label, integer=False):
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError("%s 需要是数字。" % label)
    if not minimum <= number <= maximum:
        raise ValueError("%s 超出合理范围。" % label)
    if integer:
        if number != int(number):
            raise ValueError("%s 需要是整数。" % label)
        return int(number)
    return round(number, 2)


def _decorate_workout(workout):
    """把模板要用的小计挂上去，模板里不再算数。"""
    workout.weekday_label = DIARY_WEEKDAY_LABELS[
        datetime.strptime(workout.entry_date, "%Y-%m-%d").weekday()
    ]
    workout.totals = workout_totals(workout)
    workout.exercise_rows = [exercise_totals(exercise) for exercise in workout.exercises]
    for row in workout.exercise_rows:
        for run in row["runs"]:
            run["summary"] = exercise_totals({"name": row["name"], "sets": run["sets"]})
    return workout


def _previous_session_label(workouts, today):
    for workout in workouts:
        if workout.entry_date < today.isoformat():
            day = date.fromisoformat(workout.entry_date)
            return "上次是 %d 月 %d 日" % (day.month, day.day)
    return "还没有训练记录"


def _repeat_template(workouts, today):
    """上一次训练的动作与重量，供「套用上次」。次数不带——那要当场练出来。"""
    for workout in workouts:
        if workout.entry_date < today.isoformat() and workout.exercises:
            return [
                {
                    "name": exercise.get("name"),
                    "sets": [{"weight": entry.get("weight")} for entry in exercise.get("sets") or []],
                }
                for exercise in workout.exercises
            ]
    return []


def _body_metric_tiles(metrics, workouts):
    """体重、腰围各取最新一条，平板支撑直接从训练记录里取，不重复记。"""
    weights = [metric for metric in metrics if metric.weight_kg]
    waists = [metric for metric in metrics if metric.waist_cm]
    planks = sorted(
        (
            (workout.entry_date, max(entry.get("seconds") or 0 for entry in exercise["sets"]))
            for workout in workouts
            for exercise in workout.exercises
            if movement_kind(exercise.get("name")) == "static" and exercise.get("sets")
        ),
        key=lambda item: item[0],
    )
    return {
        "weight": weights[-1] if weights else None,
        "weight_first": weights[0] if weights else None,
        "waist": waists[-1] if waists else None,
        "plank": planks[-1] if planks else None,
        "plank_previous": planks[-2] if len(planks) > 1 else None,
    }


# ========================= 私密体检与健康舱 =========================
@main.route('/health', methods=['GET'])
@login_required
def health():
    from flask import make_response
    timezone = ZoneInfo(current_app.config["BLOG_TIMEZONE"])
    today = diary_date(datetime.now(timezone))
    checkup_data = load_health_checkups()
    workouts = dbHelper.get_all_workouts()
    get_metrics = getattr(dbHelper, "get_all_body_metrics", None) or getattr(dbHelper, "get_body_metrics", None)
    metrics = get_metrics() if callable(get_metrics) else []
    recomp = build_recomp_dashboard(
        workouts,
        metrics,
        today,
        anthropometrics=checkup_data.get("meta", {}).get("anthropometrics"),
    )
    response = make_response(render_template(
        'health.html',
        checkup=checkup_data,
        recomp=recomp,
        today_date=today.isoformat(),
        today_weekday=DIARY_WEEKDAY_LABELS[today.weekday()],
        **get_site_context(),
    ))
    response.headers["Cache-Control"] = "private, no-store"
    return response


# ========================= 私人「书房」 =========================
def _study_books_dir():
    return os.path.abspath(current_app.config["BLOG_BOOKS_DIR"])


def _study_timezone():
    return current_app.config.get("BLOG_TIMEZONE", "Asia/Shanghai")


def _study_max_bytes():
    return int(current_app.config.get("BLOG_BOOK_MAX_BYTES", 60 * 1024 * 1024))


STUDY_COMPANION_UPSTREAM = "http://127.0.0.1:8906"


def _get_study_companion_upstream():
    return str(current_app.config.get("STUDY_COMPANION_UPSTREAM", STUDY_COMPANION_UPSTREAM)).rstrip("/")


def _study_error(message, status_code=400):
    return jsonify({"status": "error", "message": message}), status_code


@main.route('/study', methods=['GET'])
@login_required
def study_hall():
    tz = _study_timezone()
    max_bytes = _study_max_bytes()
    dashboard = study_store.get_dashboard(tz_name=tz)
    response = make_response(
        render_template(
            'study.html',
            dashboard=dashboard,
            dash=dashboard,
            max_book_mb=max(1, max_bytes // (1024 * 1024)),
            **get_site_context(),
        )
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response


@main.route('/study/read/<string:book_id>', methods=['GET'])
@login_required
def study_reader(book_id):
    book = study_store.get_book(book_id, include_toc=True)
    if book is None:
        abort(404)
    try:
        bookmarks = study_store.list_bookmarks(book_id)
    except BookNotFoundError:
        abort(404)
    response = make_response(
        render_template(
            'study_reader.html',
            book=book,
            bookmarks=bookmarks,
            **get_site_context(),
        )
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response


@main.route('/api/study/books', methods=['GET'])
@login_required
def api_study_books():
    dashboard = study_store.get_dashboard(tz_name=_study_timezone())
    response = jsonify({"status": "success", "dashboard": dashboard})
    response.headers["Cache-Control"] = "private, no-store"
    return response


@main.route('/api/study/books', methods=['POST'])
@login_required
def api_study_upload_book():
    max_bytes = _study_max_bytes()
    if request.content_length is not None and request.content_length > max_bytes + 1024 * 1024:
        max_mb = max(1, max_bytes // (1024 * 1024))
        return _study_error(f"EPUB 文件不能超过 {max_mb}MB。", 413)

    validate_csrf_token()
    uploaded_file = request.files.get("file")
    if uploaded_file is None or not (uploaded_file.filename or "").strip():
        return _study_error("请选择要上传的 EPUB 文件。", 400)

    filename = uploaded_file.filename.strip()
    if not filename.lower().endswith(".epub"):
        return _study_error("仅支持上传 .epub 格式电子书。", 400)

    file_bytes = uploaded_file.stream.read(max_bytes + 1)
    if len(file_bytes) > max_bytes:
        max_mb = max(1, max_bytes // (1024 * 1024))
        return _study_error(f"EPUB 文件不能超过 {max_mb}MB。", 413)

    raw_title = request.form.get("title")
    title = raw_title.strip() if isinstance(raw_title, str) and raw_title.strip() else None
    raw_author = request.form.get("author")
    author = raw_author.strip() if isinstance(raw_author, str) and raw_author.strip() else None
    raw_tone = request.form.get("tone")
    tone = raw_tone.strip() if isinstance(raw_tone, str) and raw_tone.strip() else None
    raw_sync = request.form.get("sync_paper", "")
    sync_paper = str(raw_sync).strip().lower() in ("1", "true", "yes", "on")

    tz = _study_timezone()
    try:
        book = study_store.create_book(
            _study_books_dir(),
            file_bytes,
            filename,
            title=title,
            author=author,
            tone=tone,
            sync_paper=sync_paper,
            max_bytes=max_bytes,
            tz_name=tz,
        )
    except DuplicateBookError as exc:
        return _study_error(str(exc), 409)
    except BookTooLargeError as exc:
        return _study_error(str(exc), 413)
    except (EpubError, ValueError) as exc:
        return _study_error(str(exc), 400)

    dashboard = study_store.get_dashboard(tz_name=tz)
    return jsonify({"status": "success", "book": book, "dashboard": dashboard}), 201


@main.route('/api/study/books/<string:book_id>', methods=['PATCH'])
@login_required
def api_study_update_book(book_id):
    validate_csrf_token()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _study_error("请求数据必须是 JSON 对象。", 400)

    tz = _study_timezone()
    try:
        book = study_store.update_book(book_id, payload, tz_name=tz)
    except BookNotFoundError as exc:
        return _study_error(str(exc), 404)
    except ValueError as exc:
        return _study_error(str(exc), 400)

    dashboard = study_store.get_dashboard(tz_name=tz)
    return jsonify({"status": "success", "book": book, "dashboard": dashboard}), 200


@main.route('/api/study/books/<string:book_id>', methods=['DELETE'])
@login_required
def api_study_delete_book(book_id):
    validate_csrf_token()
    try:
        study_store.delete_book(_study_books_dir(), book_id)
    except BookNotFoundError as exc:
        return _study_error(str(exc), 404)

    dashboard = study_store.get_dashboard(tz_name=_study_timezone())
    return jsonify({"status": "success", "dashboard": dashboard}), 200


@main.route('/study/books/<string:book_id>/cover', methods=['GET'])
@login_required
def study_book_cover(book_id):
    book = study_store.get_book(book_id, include_toc=False)
    if book is None or not book.get("cover_filename"):
        abort(404)
    books_dir = _study_books_dir()
    cover_filename = book["cover_filename"]
    if not os.path.isfile(os.path.join(books_dir, cover_filename)):
        abort(404)
    response = make_response(send_from_directory(books_dir, cover_filename))
    response.headers["Cache-Control"] = "private, max-age=86400"
    return response


@main.route('/study/books/<string:book_id>/asset/<path:asset_path>', methods=['GET'])
@login_required
def study_book_asset(book_id, asset_path):
    book = study_store.get_book(book_id, include_toc=False)
    if book is None:
        abort(404)
    epub_path = os.path.join(_study_books_dir(), book["epub_filename"])
    if not os.path.isfile(epub_path):
        abort(404)
    try:
        payload, mimetype, is_svg = read_epub_asset(epub_path, asset_path)
    except EpubError:
        abort(404)

    response = make_response(current_app.response_class(payload, mimetype=mimetype))
    response.headers["Cache-Control"] = "private, max-age=86400"
    if is_svg:
        response.headers["Content-Security-Policy"] = "sandbox"
        response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@main.route('/api/study/books/<string:book_id>/chapter/<int:spine_index>', methods=['GET'])
@login_required
def api_study_chapter(book_id, spine_index):
    book = study_store.get_book(book_id, include_toc=True)
    if book is None:
        return _study_error("指定的电子书不存在。", 404)
    epub_path = os.path.join(_study_books_dir(), book["epub_filename"])
    if not os.path.isfile(epub_path):
        return _study_error("电子书文件已丢失。", 404)

    def asset_url_builder(rel_path):
        return url_for("main.study_book_asset", book_id=book_id, asset_path=rel_path)

    try:
        chapter = render_epub_chapter(
            epub_path,
            spine_index,
            asset_url_builder,
            toc=book.get("toc"),
        )
    except EpubError as exc:
        return _study_error(str(exc), 404)

    response = jsonify({"status": "success", "chapter": chapter})
    response.headers["Cache-Control"] = "private, no-store"
    return response, 200


@main.route('/api/study/books/<string:book_id>/progress', methods=['POST'])
@login_required
def api_study_save_progress(book_id):
    validate_csrf_token()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or "spine_index" not in payload:
        return _study_error("缺少章节索引参数。", 400)

    try:
        book = study_store.save_progress(
            book_id,
            spine_index=payload.get("spine_index"),
            block_index=payload.get("block_index", 0),
            chapter_ratio=payload.get("chapter_ratio", 0.0),
            chapter_title=payload.get("chapter_title", ""),
            tz_name=_study_timezone(),
        )
    except BookNotFoundError as exc:
        return _study_error(str(exc), 404)
    except ValueError as exc:
        return _study_error(str(exc), 400)

    return jsonify({"status": "success", "book": book}), 200


@main.route('/api/study/books/<string:book_id>/reading-time', methods=['POST'])
@login_required
def api_study_record_reading_time(book_id):
    validate_csrf_token()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or "delta_seconds" not in payload:
        return _study_error("缺少阅读时长增量参数。", 400)

    try:
        result = study_store.record_reading_time(
            book_id,
            payload.get("delta_seconds"),
            tz_name=_study_timezone(),
        )
    except BookNotFoundError as exc:
        return _study_error(str(exc), 404)
    except ValueError as exc:
        return _study_error(str(exc), 400)

    return jsonify({"status": "success", **result}), 200


@main.route('/api/study/books/<string:book_id>/bookmarks', methods=['GET'])
@login_required
def api_study_list_bookmarks(book_id):
    try:
        bookmarks = study_store.list_bookmarks(book_id)
    except BookNotFoundError as exc:
        return _study_error(str(exc), 404)
    response = jsonify({"status": "success", "bookmarks": bookmarks})
    response.headers["Cache-Control"] = "private, no-store"
    return response, 200


@main.route('/api/study/books/<string:book_id>/bookmarks', methods=['POST'])
@login_required
def api_study_add_bookmark(book_id):
    validate_csrf_token()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _study_error("请求数据必须是 JSON 对象。", 400)
    if "spine_index" not in payload:
        return _study_error("缺少章节索引参数。", 400)

    try:
        bookmark = study_store.add_bookmark(
            book_id,
            spine_index=payload.get("spine_index"),
            block_index=payload.get("block_index", 0),
            chapter_title=payload.get("chapter_title", ""),
            quote=payload.get("quote", ""),
            note=payload.get("note", ""),
            tz_name=_study_timezone(),
        )
        bookmarks = study_store.list_bookmarks(book_id)
    except BookNotFoundError as exc:
        return _study_error(str(exc), 404)
    except ValueError as exc:
        return _study_error(str(exc), 400)

    return jsonify({"status": "success", "bookmark": bookmark, "bookmarks": bookmarks}), 201


@main.route('/api/study/books/<string:book_id>/bookmarks/<string:bookmark_id>', methods=['DELETE'])
@login_required
def api_study_delete_bookmark(book_id, bookmark_id):
    validate_csrf_token()
    try:
        study_store.delete_bookmark(book_id, bookmark_id)
        bookmarks = study_store.list_bookmarks(book_id)
    except (BookNotFoundError, BookmarkNotFoundError) as exc:
        return _study_error(str(exc), 404)

    return jsonify({"status": "success", "bookmarks": bookmarks}), 200


def _ensure_companion_text_bundle(book_id):
    try:
        return study_store.ensure_book_text_bundle(_study_books_dir(), book_id)
    except BookNotFoundError:
        raise
    except (EpubError, OSError):
        return None


def _sanitize_companion_quotes(raw_quotes):
    if raw_quotes is None:
        return []
    if not isinstance(raw_quotes, list):
        raise ValueError("quotes 参数必须为列表。")
    cleaned = []
    for item in raw_quotes[:6]:
        if not isinstance(item, dict):
            continue
        raw_text = item.get("text")
        if not isinstance(raw_text, str):
            continue
        text = raw_text.strip()
        if not text:
            continue
        text = text[:1500]
        raw_chap = item.get("chapter_title")
        chapter_title = str(raw_chap).strip()[:120] if isinstance(raw_chap, str) else ""
        try:
            spine_index = int(item.get("spine_index", 0) or 0)
        except (TypeError, ValueError):
            spine_index = 0
        try:
            block_index = int(item.get("block_index", 0) or 0)
        except (TypeError, ValueError):
            block_index = 0
        cleaned.append({
            "text": text,
            "chapter_title": chapter_title,
            "spine_index": max(0, spine_index),
            "block_index": max(0, block_index),
        })
    return cleaned


def _sanitize_current_chapter(raw_chapter, book):
    if raw_chapter is None:
        return None
    if not isinstance(raw_chapter, dict):
        raise ValueError("current_chapter 参数必须为 JSON 对象。")
    try:
        spine_index = int(
            raw_chapter.get("spine_index", book.get("current_spine_index", 0)) or 0
        )
    except (TypeError, ValueError):
        spine_index = max(0, int(book.get("current_spine_index") or 0))
    raw_title = raw_chapter.get("chapter_title")
    chapter_title = (
        str(raw_title).strip()[:120]
        if isinstance(raw_title, str)
        else str(book.get("current_chapter_title") or "").strip()[:120]
    )
    return {
        "spine_index": max(0, spine_index),
        "chapter_title": chapter_title,
    }


@main.route('/api/study/books/<string:book_id>/companion/thread', methods=['GET'])
@login_required
def api_study_companion_thread(book_id):
    book = study_store.get_book(book_id, include_toc=False)
    if book is None:
        return _study_error("指定的电子书不存在。", 404)

    try:
        bundle = _ensure_companion_text_bundle(book_id)
    except BookNotFoundError:
        return _study_error("指定的电子书不存在。", 404)

    params = {"book_id": book_id}
    job_id = str(request.args.get("job_id") or "").strip()
    if job_id:
        params["job_id"] = job_id
    warmup = str(request.args.get("warmup") or "").strip()
    if warmup:
        params["warmup"] = warmup

    upstream = _get_study_companion_upstream()
    target_url = f"{upstream}/companion/thread?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(
        target_url,
        headers={"Accept": "application/json"},
        method="GET",
    )

    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw_body = resp.read().decode("utf-8")
            data = json.loads(raw_body)
            if not isinstance(data, dict):
                raise ValueError("invalid upstream json")
            data["text_ready"] = bool(bundle)
            response = jsonify(data)
            response.headers["Cache-Control"] = "private, no-store"
            return response, 200
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError, TypeError):
        response = jsonify({
            "status": "success",
            "book_id": book_id,
            "messages": [],
            "session_id": "",
            "session_active": False,
            "text_ready": bool(bundle),
            "upstream_offline": True,
        })
        response.headers["Cache-Control"] = "private, no-store"
        return response, 200


@main.route('/api/study/books/<string:book_id>/companion/chat', methods=['POST'])
@login_required
def api_study_companion_chat(book_id):
    validate_csrf_token()
    book = study_store.get_book(book_id, include_toc=False)
    if book is None:
        return _study_error("指定的电子书不存在。", 404)

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _study_error("请求数据必须是 JSON 对象。", 400)

    raw_message = payload.get("message")
    if raw_message is not None and not isinstance(raw_message, str):
        return _study_error("提问内容格式无效。", 400)
    cleaned_message = (raw_message or "").strip()
    if len(cleaned_message) > 4000:
        return _study_error("单次提问内容不能超过 4000 字。", 400)

    try:
        clean_quotes = _sanitize_companion_quotes(payload.get("quotes"))
        clean_chapter = _sanitize_current_chapter(payload.get("current_chapter"), book)
    except ValueError as exc:
        return _study_error(str(exc), 400)

    if not cleaned_message and not clean_quotes:
        return _study_error("请先写下想法或引用正文片段。", 400)

    try:
        bundle = _ensure_companion_text_bundle(book_id)
    except BookNotFoundError:
        return _study_error("指定的电子书不存在。", 404)

    forward_payload = {
        "book": {
            "id": book_id,
            "title": book.get("title") or "",
            "author": book.get("author") or "",
            "chapter_count": int(book.get("chapter_count") or 0),
            "total_chars": int(book.get("total_chars") or 0),
            "text_dir": (bundle or {}).get("text_dir", ""),
            "index_path": (bundle or {}).get("index_path", ""),
            "toc_preview": (bundle or {}).get("toc_preview", ""),
        },
        "message": cleaned_message,
        "quotes": clean_quotes,
        "async": True,
    }
    if clean_chapter is not None:
        forward_payload["current_chapter"] = clean_chapter

    upstream = _get_study_companion_upstream()
    req = urllib.request.Request(
        f"{upstream}/companion/chat",
        data=json.dumps(forward_payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw_body = resp.read().decode("utf-8")
            data = json.loads(raw_body)
            return jsonify(data), 200
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError, TypeError):
        return _study_error("书房伴读服务暂未就绪，请稍后再试", 502)


@main.route('/api/study/books/<string:book_id>/companion/reset', methods=['POST'])
@login_required
def api_study_companion_reset(book_id):
    validate_csrf_token()
    book = study_store.get_book(book_id, include_toc=False)
    if book is None:
        return _study_error("指定的电子书不存在。", 404)

    upstream = _get_study_companion_upstream()
    req = urllib.request.Request(
        f"{upstream}/companion/reset",
        data=json.dumps({"book_id": book_id}, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw_body = resp.read().decode("utf-8")
            data = json.loads(raw_body)
            return jsonify(data), 200
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError, TypeError):
        return _study_error("书房伴读服务暂未就绪，请稍后再试", 502)


@main.route('/edit/cover', methods=['POST'])
@login_required
def upload_cover_image():
    validate_csrf_token()

    max_bytes = int(current_app.config.get("BLOG_COVER_MAX_BYTES", 5 * 1024 * 1024))
    relative_path, error_response = _store_uploaded_image(
        request.files.get("cover-image"),
        current_app.config["BLOG_COVER_UPLOAD_DIR"],
        max_bytes,
        "封面图片",
    )
    if error_response:
        return error_response

    cover_url = "/media/covers/{0}".format(relative_path)
    return jsonify({"status": "success", "cover_url": cover_url})


@main.route('/edit/article-image', methods=['POST'])
@login_required
def upload_article_image():
    validate_csrf_token()

    max_bytes = int(
        current_app.config.get("BLOG_ARTICLE_IMAGE_MAX_BYTES", 10 * 1024 * 1024)
    )
    relative_path, error_response = _store_uploaded_image(
        request.files.get("article-image"),
        current_app.config["BLOG_ARTICLE_IMAGE_UPLOAD_DIR"],
        max_bytes,
        "正文图片",
    )
    if error_response:
        return error_response

    image_url = "/media/articles/{0}".format(relative_path)
    return jsonify({"status": "success", "image_url": image_url})

@main.route('/edit', methods=['GET', 'POST'])
@login_required
def edit_blog():
    if request.method == 'POST':
        validate_csrf_token()
        blog = Blog()
        blog.html_title = request.form.get('html-title', '')
        blog.title = request.form['title']
        blog.content = request.form['content']
        blog.category = request.form['category']
        try:
            blog.cover_url = normalize_cover_url(request.form.get('cover-url', ''))
        except ValueError as exc:
            return jsonify({"status": "error", "message": str(exc)}), 400
        if request.form['month'] != '':
            blog.month = request.form['month']
        if request.form['year'] != '':
            blog.year = request.form['year']
        if request.form['date'] != '':
            blog.date = request.form['date']
        if request.form['time'] != '':
            blog.time = request.form['time']

        action = request.form.get('action')

        response = {"status":"default_failed", "message":"操作失败"}
        if action == "update":
            # 更新博客
            original_key = (
                request.form.get('original-year') or blog.year,
                request.form.get('original-month') or blog.month,
                request.form.get('original-html-title') or blog.html_title,
            )
            response = dbHelper.update_blog(blog, original_key=original_key)
        elif action == "insert":
            # 插入新博客
            response = dbHelper.insert_blog(blog)
        elif action == "insert_new":
            # 兼容旧前端动作，具体去重交给数据库层统一处理
            response = dbHelper.insert_blog(blog)

        return response
    
    categories = dbHelper.get_all_categories()
    return render_template(
        'edit.html',
        blog=None,
        blog_content=None,
        categories=categories,
        **get_site_context(),
    )

@main.route('/<int:year>/<int:month>/<string:html_title>')
def blog_detail(year, month, html_title):
    # 根据年月和标题获取博客内容
    blog = dbHelper.get_specify_blog(str(year), str(month), html_title)
    
    if not blog:
        return render_template('404.html', **get_site_context()), 404

    blog = enrich_blog_entry(blog)
    previous_blog, next_blog = _get_adjacent_blogs(str(year), str(month), html_title)
    article_view_tracking = _article_view_tracking_config(blog)
    return render_template(
        'blog_detail.html',
        blog=blog,
        article_view_tracking=article_view_tracking,
        previous_blog=previous_blog,
        next_blog=next_blog,
        **get_site_context(),
    )


@main.route('/track/article-view', methods=['POST'])
def track_article_view():
    validate_csrf_token()

    if current_admin_authenticated():
        return jsonify({"status": "ignored", "reason": "admin"})

    client_ip = _get_client_ip()
    if dbHelper.is_excluded_article_view_ip(client_ip):
        return jsonify({"status": "ignored", "reason": "excluded_ip"})

    if (
        is_crawler_user_agent(request.headers.get("User-Agent", ""))
        or is_verified_crawler_ip(client_ip)
    ):
        return jsonify({"status": "ignored", "reason": "crawler"})

    if is_loopback_ip(client_ip):
        return jsonify({"status": "ignored", "reason": "local_test"})

    payload = request.get_json(silent=True) or {}
    reading_seconds = normalize_reading_seconds(payload.get("reading_seconds"))
    if not is_effective_reading_seconds(reading_seconds):
        return jsonify({"status": "ignored", "reason": "short_view"})

    view_session_id = str(payload.get("view_session_id") or "").strip()
    if not view_session_id:
        return jsonify({"status": "error", "message": "missing view_session_id"}), 400

    year = str(payload.get("year") or "").strip()
    month = str(payload.get("month") or "").strip()
    html_title = str(payload.get("html_title") or "").strip()
    blog = dbHelper.get_specify_blog(year, month, html_title)
    if blog is None:
        return jsonify({"status": "error", "message": "article not found"}), 404

    path = url_for(
        "main.blog_detail",
        year=int(blog.year),
        month=int(blog.month),
        html_title=blog.html_title,
    )

    try:
        view_record = dbHelper.record_or_update_article_view_session(
            blog,
            client_ip,
            path,
            view_session_id,
            reading_seconds,
        )
    except Exception as exc:
        print("article view record failed: {0}".format(exc))
        return jsonify({"status": "error", "message": "record failed"}), 500

    return jsonify(
        {
            "status": "recorded",
            "reading_seconds": view_record.get("reading_seconds", 0),
            "reading_time_label": view_record.get("reading_time_label", "未记录"),
        }
    )

# =========================== 诗词翻卡与审美偏好沉淀 ===========================

POETRY_SALON_UPSTREAM = "http://127.0.0.1:8905"


def _get_poetry_salon_upstream():
    return str(current_app.config.get("POETRY_SALON_UPSTREAM", POETRY_SALON_UPSTREAM)).rstrip("/")


def _validate_poetry_csrf():
    expected = session.get(CSRF_SESSION_KEY) or session.get("_csrf_token")
    if expected:
        supplied = (
            request.headers.get("X-CSRF-Token")
            or request.headers.get("X-CSRFToken")
            or request.form.get("csrf_token")
        )
        if not supplied or not hmac.compare_digest(str(expected), str(supplied)):
            abort(403)
    return True


@main.route('/poetry')
@login_required
def poetry_hall():
    """独立诗斋沉浸页"""
    context = get_site_context()
    context["site_cover_section_title"] = "诗斋"
    is_admin = bool(current_admin_authenticated())

    try:
        from app.poetry import get_poetry_manager
        manager = get_poetry_manager()
        dataset = manager.get_dataset()
        can_read_server_prefs = is_admin or (current_app.config.get("POETRY_ALLOW_ANONYMOUS_WRITE") is True)
        user_prefs = manager.get_user_preferences() if can_read_server_prefs else {}
        poem_today = manager.get_daily_poem() or (dataset.get("poems", [])[0] if dataset.get("poems") else None)

        context.update({
            "poem_today": poem_today,
            "total_poems": dataset.get("total", len(dataset.get("poems", []))),
            "liked_poem_ids": user_prefs.get("liked_poem_ids", []),
            "liked_excerpts": user_prefs.get("liked_excerpts", []),
            "liked_meters": user_prefs.get("liked_meters", []),
            "tag_weights": user_prefs.get("tag_weights", {}),
            "is_admin": is_admin,
        })
    except Exception:
        context.update({
            "poem_today": None,
            "total_poems": 0,
            "liked_meters": [],
            "is_admin": is_admin,
        })

    try:
        return render_template("poetry.html", **context)
    except TemplateNotFound:
        return render_template_string(
            """{% extends "base.html" %}
{% block title %}诗斋 - {{ site_name }}{% endblock %}
{% block content %}
<main class="poetry-page">
  <div class="poetry-container">
    <header class="poetry-header">
      <h1 class="poetry-title">诗斋</h1>
      <p class="poetry-subtitle">每日一诗 · 审美沉淀</p>
    </header>
  </div>
</main>
{% endblock %}""",
            **context
        )


@main.route('/api/poetry/daily', methods=['GET'])
def get_poetry_daily():
    """公开轻量只读接口：返回当天每日一诗"""
    manager = get_poetry_manager()
    poem_today = manager.get_daily_poem()
    if poem_today is None:
        return jsonify({"status": "error", "message": "未能加载诗词数据集文件"}), 500
    return jsonify({
        "status": "success",
        "date": datetime.now().strftime("%Y-%m-%d"),
        "poem": poem_today,
    })


@main.route('/api/poetry/salon/thread', methods=['GET'])
@login_required
def get_poetry_salon_thread():
    """管理员专属：读取指定诗词的诗斋夜话线程记录（上游离线时优雅降级）"""
    manager = get_poetry_manager()
    poem_id = str(request.args.get("poem_id") or "").strip()
    if not poem_id:
        daily_poem = manager.get_daily_poem()
        poem_id = str((daily_poem or {}).get("id") or "").strip()

    poem = manager.get_poem_by_id(poem_id) if poem_id else None
    if poem is None:
        return jsonify({"status": "error", "message": "未找到指定的诗词"}), 404

    upstream = _get_poetry_salon_upstream()
    target_url = f"{upstream}/salon/thread?poem_id={urllib.parse.quote(poem_id)}"
    job_id = str(request.args.get("job_id") or "").strip()
    if job_id:
        target_url = f"{target_url}&job_id={urllib.parse.quote(job_id)}"
    req = urllib.request.Request(
        target_url,
        headers={"Accept": "application/json"},
        method="GET",
    )

    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw_body = resp.read().decode("utf-8")
            data = json.loads(raw_body)
            return jsonify(data), 200
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError, TypeError):
        return jsonify({
            "status": "success",
            "poem_id": poem_id,
            "messages": [],
            "memory_count": 0,
            "upstream_offline": True,
        }), 200


@main.route('/api/poetry/salon/chat', methods=['POST'])
@login_required
def post_poetry_salon_chat():
    """管理员专属：转发诗斋夜话开场品鉴或互动消息到上游服务"""
    _validate_poetry_csrf()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"status": "error", "message": "请求体必须为合法 JSON 格式"}), 400

    poem_id = str(payload.get("poem_id") or "").strip()
    manager = get_poetry_manager()
    poem = manager.get_poem_by_id(poem_id) if poem_id else None
    if poem is None:
        return jsonify({"status": "error", "message": "未找到指定的诗词"}), 404

    mode = str(payload.get("mode") or "chat").strip()
    if mode not in ("chat", "opening"):
        return jsonify({"status": "error", "message": "mode 参数必须为 'chat' 或 'opening'"}), 400

    prefs = manager.get_user_preferences()
    upstream = _get_poetry_salon_upstream()

    if mode == "opening":
        target_url = f"{upstream}/salon/evening_opening"
        forward_payload = {
            "poem": poem,
            "liked_poem_ids": prefs.get("liked_poem_ids", []),
            "liked_excerpts": prefs.get("liked_excerpts", []),
            "tag_weights": prefs.get("tag_weights", {}),
            "force": False,
            "is_scheduled_2030": False,
        }
    else:
        raw_message = payload.get("message")
        if not isinstance(raw_message, str) or not raw_message.strip():
            return jsonify({"status": "error", "message": "夜话内容不能为空"}), 400
        cleaned_message = raw_message.strip()
        if len(cleaned_message) > 2000:
            return jsonify({"status": "error", "message": "夜话内容不能超过 2000 字"}), 400
        target_url = f"{upstream}/salon/chat"
        forward_payload = {
            "poem": poem,
            "message": cleaned_message,
            "liked_poem_ids": prefs.get("liked_poem_ids", []),
            "liked_excerpts": prefs.get("liked_excerpts", []),
            "tag_weights": prefs.get("tag_weights", {}),
        }

    if payload.get("async") is True:
        forward_payload["async"] = True

    req = urllib.request.Request(
        target_url,
        data=json.dumps(forward_payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw_body = resp.read().decode("utf-8")
            data = json.loads(raw_body)
            return jsonify(data), 200
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError, TypeError):
        return jsonify({
            "status": "error",
            "message": "诗斋茶炉暂未生火，请稍后再试",
        }), 502


@main.route('/api/poetry/dataset', methods=['GET'])
def get_poetry_dataset():
    """获取精选诗词完整数据集及四维正交标签索引库（仅返回正向词池，绝不暴露 negative_anchors）"""
    manager = get_poetry_manager()
    dataset = manager.get_dataset()
    if not dataset or not dataset.get("poems"):
        return jsonify({"status": "error", "message": "未能加载诗词数据集文件"}), 500
    return jsonify({
        "status": "success",
        "total": dataset.get("total", len(dataset.get("poems", []))),
        "version": dataset.get("version", "2.0"),
        "poems": dataset.get("poems", []),
        "tags": dataset.get("tags", {})
    })


@main.route('/api/poetry/user_preferences', methods=['GET'])
@main.route('/api/poetry/preferences', methods=['GET'])
def get_poetry_user_preferences():
    """读取用户审美偏好、点赞列表、圈点词句明细及标签权重聚合"""
    manager = get_poetry_manager()
    prefs = manager.get_user_preferences()
    prefs["authenticated"] = bool(current_admin_authenticated())
    return jsonify(prefs)


@main.route('/api/poetry/like', methods=['POST'])
def post_poetry_like():
    """整首诗词点赞/取消点赞（双轨鉴权：访客仅本地暂存，管理员落盘）"""
    _validate_poetry_csrf()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"status": "error", "message": "请求体必须为合法 JSON 格式"}), 400

    poem_id = str(payload.get("poem_id") or "").strip()
    if not poem_id:
        return jsonify({"status": "error", "message": "必须提供诗词 ID (poem_id)"}), 400

    action = str(payload.get("action") or "").strip()
    if action not in ("like", "unlike"):
        return jsonify({"status": "error", "message": "操作类型 (action) 必须为 'like' 或 'unlike'"}), 400

    manager = get_poetry_manager()
    poem = manager.get_poem_by_id(poem_id)
    if poem is None:
        return jsonify({"status": "error", "message": "未找到指定的诗词"}), 404

    tags = payload.get("tags")
    if tags is not None and not isinstance(tags, dict):
        return jsonify({"status": "error", "message": "tags 字段格式不合法"}), 400

    is_admin = bool(current_admin_authenticated())
    allow_anonymous_write = current_app.config.get("POETRY_ALLOW_ANONYMOUS_WRITE") is True
    can_persist = is_admin or allow_anonymous_write

    if not can_persist:
        return jsonify({
            "status": "guest_local",
            "persisted": False,
            "authenticated": False,
            "poem_id": poem_id,
            "liked": (action == "like"),
            "message": "访客模式仅在本地浏览器暂存"
        }), 200

    try:
        result = manager.record_poem_like(poem_id=poem_id, action=action, tags=tags)
        result["persisted"] = True
        result["authenticated"] = is_admin
        return jsonify(result), 200
    except Exception as e:
        print(f"Error handling poetry like: {e}")
        return jsonify({"status": "error", "message": "持久化存储繁忙，请稍后重试"}), 500


@main.route('/api/poetry/excerpt_like', methods=['POST'])
def post_poetry_excerpt_like():
    """词句朱笔圈点（喜欢/取消喜欢，双轨鉴权：访客仅本地暂存，管理员落盘）"""
    _validate_poetry_csrf()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"status": "error", "message": "请求体必须为合法 JSON 格式"}), 400

    poem_id = str(payload.get("poem_id") or "").strip()
    if not poem_id:
        return jsonify({"status": "error", "message": "必须提供诗词 ID (poem_id)"}), 400

    text = str(payload.get("text") or "").strip()
    if not text:
        return jsonify({"status": "error", "message": "圈点词句内容 (text) 不能为空"}), 400

    action = str(payload.get("action") or "").strip()
    if action not in ("like", "unlike"):
        return jsonify({"status": "error", "message": "操作类型 (action) 必须为 'like' 或 'unlike'"}), 400

    manager = get_poetry_manager()
    poem = manager.get_poem_by_id(poem_id)
    if poem is None:
        return jsonify({"status": "error", "message": "未找到指定的诗词"}), 404

    tags = payload.get("tags")
    if tags is not None and not isinstance(tags, dict):
        return jsonify({"status": "error", "message": "tags 字段格式不合法"}), 400

    from app.poetry import POETRY_PUNCTUATION_PATTERN, _is_text_in_poem
    norm_text = POETRY_PUNCTUATION_PATTERN.sub("", text)
    if not norm_text:
        return jsonify({"status": "error", "message": "圈点词句不能仅包含标点符号或空白"}), 400

    if not _is_text_in_poem(text, poem):
        return jsonify({"status": "error", "message": f"圈点词句与所属诗词内容不匹配: '{text}'"}), 400

    is_admin = bool(current_admin_authenticated())
    allow_anonymous_write = current_app.config.get("POETRY_ALLOW_ANONYMOUS_WRITE") is True
    can_persist = is_admin or allow_anonymous_write

    if not can_persist:
        return jsonify({
            "status": "guest_local",
            "persisted": False,
            "authenticated": False,
            "poem_id": poem_id,
            "liked": (action == "like"),
            "excerpt": {
                "poem_id": poem_id,
                "poem_title": poem.get("title", ""),
                "poem_author": poem.get("author", ""),
                "text": text.strip(),
                "tags": tags or poem.get("tags", {})
            },
            "message": "访客模式仅在本地浏览器暂存"
        }), 200

    try:
        result = manager.record_excerpt_like(poem_id=poem_id, text=text, action=action, tags=tags)
        result["persisted"] = True
        result["authenticated"] = True
        return jsonify(result), 200
    except ValueError as ve:
        return jsonify({"status": "error", "message": str(ve)}), 400
    except Exception as e:
        print(f"Error handling excerpt like: {e}")
        return jsonify({"status": "error", "message": "持久化存储繁忙，请稍后重试"}), 500


@main.route('/api/poetry/interaction', methods=['POST'])
def post_poetry_interaction():
    """记录用户翻卡、有效停留及浏览行为流水（双轨鉴权：访客不落盘）"""
    _validate_poetry_csrf()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"status": "error", "message": "请求体必须为合法 JSON 格式"}), 400

    poem_id = str(payload.get("poem_id") or "").strip()
    if not poem_id:
        return jsonify({"status": "error", "message": "必须提供诗词 ID (poem_id)"}), 400

    action = str(payload.get("action") or "").strip()
    valid_actions = {
        "dwell", "view", "flip", "switch", "filter_tag",
        "like", "unlike", "excerpt_like", "excerpt_unlike"
    }
    if action not in valid_actions:
        return jsonify({"status": "error", "message": "不支持的交互动作类型"}), 400

    details = payload.get("details")
    if details is not None and not isinstance(details, dict):
        return jsonify({"status": "error", "message": "details 字段必须为对象类型"}), 400

    is_admin = bool(current_admin_authenticated())
    allow_anonymous_write = current_app.config.get("POETRY_ALLOW_ANONYMOUS_WRITE") is True
    can_persist = is_admin or allow_anonymous_write

    if not can_persist:
        return jsonify({
            "status": "guest_local",
            "recorded": False,
            "persisted": False
        }), 200

    manager = get_poetry_manager()
    tags = payload.get("tags")

    try:
        result = manager.record_interaction(poem_id=poem_id, action=action, tags=tags, details=details)
        result["persisted"] = True
        return jsonify(result), 200
    except Exception as e:
        print(f"Error handling poetry interaction: {e}")
        return jsonify({"status": "error", "message": "持久化存储繁忙，请稍后重试"}), 500


@main.route('/api/poetry/meter/<poem_id>', methods=['GET'])
def get_poetry_meter(poem_id):
    """读取单首诗词的平仄格律与押韵数据及关联定格模板"""
    manager = get_poetry_manager()
    info = manager.get_poem_meter(poem_id)
    if info is None:
        return jsonify({"status": "error", "message": "未找到该诗词的格律数据"}), 404
    return jsonify({
        "status": "success",
        "poem_id": info["poem_id"],
        "meter": info["meter"],
        "template": info["template"],
    }), 200


@main.route('/api/poetry/meter_templates', methods=['GET'])
def get_poetry_meter_templates():
    """读取全部词牌/近体定格摘要列表，或按 ?template_id= 查询单个定格详情"""
    manager = get_poetry_manager()
    template_id = str(request.args.get("template_id") or "").strip()
    if template_id:
        tpl = manager.get_meter_template(template_id)
        if tpl is None:
            return jsonify({"status": "error", "message": "未找到指定的词牌/诗律定格"}), 404
        return jsonify({
            "status": "success",
            "template": tpl,
        }), 200

    templates = manager.list_meter_templates()
    return jsonify({
        "status": "success",
        "total": len(templates),
        "templates": templates,
    }), 200


@main.route('/api/poetry/meter_like', methods=['POST'])
def post_poetry_meter_like():
    """私藏/移出词牌诗律定格（双轨鉴权：访客仅本地暂存，管理员落盘）"""
    _validate_poetry_csrf()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"status": "error", "message": "请求体必须为合法 JSON 格式"}), 400

    template_id = str(payload.get("template_id") or "").strip()
    if not template_id:
        return jsonify({"status": "error", "message": "必须提供词牌/诗律 ID (template_id)"}), 400

    action = str(payload.get("action") or "").strip()
    if action not in ("like", "unlike"):
        return jsonify({"status": "error", "message": "操作类型 (action) 必须为 'like' 或 'unlike'"}), 400

    manager = get_poetry_manager()
    tpl = manager.get_meter_template(template_id)
    if tpl is None:
        return jsonify({"status": "error", "message": "未找到指定的词牌/诗律定格"}), 404

    summary_dict = {
        "template_id": str(tpl.get("id") or template_id).strip(),
        "name": str(tpl.get("name") or template_id).strip(),
        "category": str(tpl.get("category") or "").strip(),
        "spec": str(tpl.get("spec") or "").strip(),
        "rhyme_desc": str(tpl.get("rhyme_desc") or "").strip(),
        "sample_poem_id": str(tpl.get("sample_poem_id") or "").strip(),
        "sample_label": str(tpl.get("sample_label") or "").strip(),
    }

    is_admin = bool(current_admin_authenticated())
    allow_anonymous_write = current_app.config.get("POETRY_ALLOW_ANONYMOUS_WRITE") is True
    can_persist = is_admin or allow_anonymous_write

    if not can_persist:
        return jsonify({
            "status": "guest_local",
            "persisted": False,
            "authenticated": False,
            "template_id": template_id,
            "liked": (action == "like"),
            "template": summary_dict,
            "message": "访客模式仅在本地浏览器暂存",
        }), 200

    try:
        result = manager.record_meter_like(template_id=template_id, action=action)
        result["persisted"] = True
        result["authenticated"] = is_admin
        result["template"] = summary_dict
        return jsonify(result), 200
    except ValueError as ve:
        return jsonify({"status": "error", "message": str(ve)}), 404
    except Exception as e:
        print(f"Error handling poetry meter like: {e}")
        return jsonify({"status": "error", "message": "持久化存储繁忙，请稍后重试"}), 500




@main.route('/manage')
@login_required
def blog_manage():
    """
    博客管理页面
    """
    blogs = dbHelper.get_all_blogs()
    return render_template('manage.html', blogs=blogs, **get_site_context())

@main.route('/manage/dnf-cards')
@login_required
def manage_dnf_cards():
    """
    阿拉德自律点卡中心（仅管理员可见，纯只读签发）
    """
    from app.dnf_cards import get_cards_dashboard
    dashboard = get_cards_dashboard()
    return render_template('dnf_cards.html', dashboard=dashboard, **get_site_context())


@main.route('/manage/dnf-cards.json')
@login_required
def manage_dnf_cards_json():
    from app.dnf_cards import get_cards_dashboard
    return jsonify(get_cards_dashboard())


@main.route('/manage/views')
@login_required
def article_view_manage():
    """
    文章浏览量统计页面
    """
    view_dashboard = dbHelper.get_article_view_dashboard(recent_limit=100)
    return render_template(
        'view_stats.html',
        view_dashboard=view_dashboard,
        excluded_ip_error=None,
        **get_site_context(),
    )


@main.route('/manage/views/excluded-ips', methods=['POST'])
@login_required
def add_excluded_article_view_ip():
    validate_csrf_token()
    try:
        dbHelper.add_excluded_article_view_ip(
            request.form.get("ip"),
            request.form.get("label"),
        )
    except ValueError as exc:
        return _render_article_view_manage(excluded_ip_error=str(exc), status_code=400)

    return redirect(url_for('main.article_view_manage'))


@main.route('/manage/views/excluded-ips/update', methods=['POST'])
@login_required
def update_excluded_article_view_ip():
    validate_csrf_token()
    try:
        dbHelper.update_excluded_article_view_ip(
            request.form.get("original_ip"),
            request.form.get("ip"),
            request.form.get("label"),
        )
    except ValueError as exc:
        return _render_article_view_manage(excluded_ip_error=str(exc), status_code=400)

    return redirect(url_for('main.article_view_manage'))


@main.route('/manage/views/excluded-ips/delete', methods=['POST'])
@login_required
def delete_excluded_article_view_ip():
    validate_csrf_token()
    try:
        dbHelper.delete_excluded_article_view_ip(request.form.get("original_ip"))
    except ValueError as exc:
        return _render_article_view_manage(excluded_ip_error=str(exc), status_code=400)

    return redirect(url_for('main.article_view_manage'))

@main.route('/edit/<string:year>/<string:month>/<string:html_title>')
@login_required
def manage_edit_blog(year, month, html_title):
    blog = dbHelper.get_specify_blog(year, month, html_title)
    if blog is None:
        return render_template('404.html', **get_site_context()), 404
    
    blog_content = json.dumps(blog.content)
    categories = dbHelper.get_all_categories()
    return render_template(
        'edit.html',
        blog=blog,
        blog_content=blog_content,
        categories=categories,
        **get_site_context(),
    )

@main.route('/delete/<string:year>/<string:month>/<string:html_title>', methods=['POST'])
@login_required
def manage_delete_blog(year, month, html_title):
    validate_csrf_token()
    blog = dbHelper.get_specify_blog(year, month, html_title)
    if blog is None:
        return jsonify({"status": "error", "message": "指定的博客不存在。"}), 404
    
    return dbHelper.delete_blog(blog)  # 删除博客

@main.route('/register')
def register():
    return redirect(url_for('main.index'))
    
@main.route('/logout', methods=['POST'])
@login_required
def logout():
    return admin_logout()

    

@main.route('/categorized_blogs/<string:categoryName>')
def categorized_blogs(categoryName):
    blogs = dbHelper.get_blogs_by_category(categoryName)
    # 按最新时间排序blogs
    blogs.reverse()
    archive_filter = {
        "kind": "category",
        "label": categoryName,
        "count": len(blogs),
    }
    return init_index_with_blogs(blogs, archive_filter=archive_filter)

@main.route('/date_blogs/<string:year>/<string:month>')
def archived_blogs(year, month):
    blogs = dbHelper.get_blogs_by_date(year, month)
    blogs.reverse()  # 按最新时间排序blogs
    try:
        month_int = int(month)
        month_str = str(month_int)
        label = f"{year} · {month_int:02d}"
    except (TypeError, ValueError):
        month_str = str(month)
        label = f"{year} · {month_str}"
    archive_filter = {
        "kind": "date",
        "label": label,
        "year": str(year),
        "month": month_str,
        "count": len(blogs),
    }
    return init_index_with_blogs(blogs, archive_filter=archive_filter)


def _neighbor_blog_summary(blog_item):
    if blog_item is None:
        return None
    getter = blog_item.get if isinstance(blog_item, dict) else (lambda k, d=None: getattr(blog_item, k, d))
    dates = format_blog_dates(blog_item)
    return {
        "title": getter("title", "") or "",
        "date": getter("date", "") or "",
        "display_date": dates["display_date"],
        "category": getter("category", "") or "",
        "year": str(getter("year", "") or ""),
        "month": str(getter("month", "") or ""),
        "html_title": getter("html_title", "") or "",
    }


def _get_adjacent_blogs(year, month, html_title):
    if not hasattr(dbHelper, "get_all_blogs"):
        return None, None

    all_blogs = dbHelper.get_all_blogs() or []
    if not all_blogs:
        return None, None

    indexed = list(enumerate(all_blogs))
    indexed.sort(key=lambda pair: blog_sort_key(pair[1], fallback_index=pair[0]))
    ordered = [pair[1] for pair in indexed]

    target_key = (str(year), str(month), html_title)
    current_idx = None
    for idx, item in enumerate(ordered):
        if isinstance(item, dict):
            item_key = (str(item.get("year") or ""), str(item.get("month") or ""), item.get("html_title"))
        else:
            item_key = (
                str(getattr(item, "year", "") or ""),
                str(getattr(item, "month", "") or ""),
                getattr(item, "html_title", None),
            )
        if item_key == target_key:
            current_idx = idx
            break

    if current_idx is None:
        return None, None

    previous_blog = _neighbor_blog_summary(ordered[current_idx - 1]) if current_idx > 0 else None
    next_blog = _neighbor_blog_summary(ordered[current_idx + 1]) if current_idx < len(ordered) - 1 else None
    return previous_blog, next_blog

# 添加评论
def add_comment(blog_id, comment):
    pass


def _article_view_tracking_config(blog):
    if current_admin_authenticated():
        return None

    client_ip = _get_client_ip()
    if is_crawler_user_agent(request.headers.get("User-Agent", "")):
        return None

    if (
        dbHelper.is_excluded_article_view_ip(client_ip)
        or is_loopback_ip(client_ip)
        or is_verified_crawler_ip(client_ip)
    ):
        return None

    year = blog.get("year") if isinstance(blog, dict) else blog.year
    month = blog.get("month") if isinstance(blog, dict) else blog.month
    html_title = blog.get("html_title") if isinstance(blog, dict) else blog.html_title
    return {
        "endpoint": url_for("main.track_article_view"),
        "year": year,
        "month": month,
        "html_title": html_title,
        "minimum_seconds": EFFECTIVE_VIEW_SECONDS,
        "heartbeat_seconds": READING_HEARTBEAT_SECONDS,
    }


def _get_client_ip():
    if current_app.config.get("BLOG_TRUST_PROXY_HEADERS"):
        forwarded_for = request.headers.get("X-Forwarded-For", "")
        forwarded_ip = forwarded_for.split(",", 1)[0].strip()
        if forwarded_ip:
            return forwarded_ip

        real_ip = request.headers.get("X-Real-IP", "").strip()
        if real_ip:
            return real_ip

    return request.remote_addr or ""


def _render_article_view_manage(excluded_ip_error=None, status_code=200):
    view_dashboard = dbHelper.get_article_view_dashboard(recent_limit=100)
    return (
        render_template(
            'view_stats.html',
            view_dashboard=view_dashboard,
            excluded_ip_error=excluded_ip_error,
            **get_site_context(),
        ),
        status_code,
    )
