from app.diary_policy import better_location
from app import blog_db
from app.content_history import snapshot_content_db
from app.ip_location import resolve_ip_location, with_ip_location_defaults
from app.view_filter import (
    ARTICLE_VIEW_MERGE_SECONDS,
    DEFAULT_EXCLUDED_ARTICLE_VIEW_IPS,
    is_ip_in_set,
    is_loopback_ip,
    is_verified_crawler_ip,
    normalize_ip_address,
    normalize_reading_seconds,
)
from flask import current_app, has_app_context
from tinydb import Query
from tinydb.table import Document
from datetime import date, datetime
from pypinyin import lazy_pinyin
from urllib.parse import urlparse
import re
import secrets


_ARTICLE_VIEW_INSERT_ATTEMPTS = 8
_DIARY_INSERT_ATTEMPTS = 8
_EXCLUDED_ARTICLE_VIEW_IPS_SEEDED_KEY = "article_view_excluded_ips_seeded_v1"
_DEFAULT_EXCLUDED_IP_LABEL = "手动排除"


def _new_article_view_doc_id():
    return secrets.randbits(63) or 1


def normalize_html_title(value, fallback="post"):
    slug = _slugify_html_title(value)
    if slug:
        return slug

    slug = _slugify_html_title(fallback)
    return slug or "post"


def _slugify_html_title(value):
    if value is None:
        return ""

    slug = "_".join(lazy_pinyin(str(value)))
    slug = slug.strip().lower()
    slug = re.sub(r"\s+", "_", slug)
    slug = re.sub(r"[^a-z0-9_-]+", "_", slug)
    slug = re.sub(r"_+", "_", slug)
    return slug.strip("_-")


def normalize_cover_url(value):
    if value is None:
        return ""

    cover_url = str(value).strip()
    if not cover_url:
        return ""

    if any(char.isspace() for char in cover_url):
        raise ValueError("封面地址不能包含空白字符。")

    if cover_url.startswith("/static/") or cover_url.startswith("/media/covers/"):
        return cover_url

    parsed = urlparse(cover_url)
    if parsed.scheme == "https" and parsed.netloc:
        return cover_url

    raise ValueError("封面地址仅支持 /static/...、/media/covers/... 或 https://...。")


def _snapshot_history(reason, store=None):
    try:
        history_dir = None
        if has_app_context():
            history_dir = current_app.config.get("BLOG_CONTENT_HISTORY_DIR")
        snapshot_content_db((store or blog_db).path, reason, history_dir=history_dir, source=store or blog_db)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Content history snapshot failed")


def format_reading_seconds(seconds):
    seconds = normalize_reading_seconds(seconds)
    if seconds <= 0:
        return "未记录"

    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)

    if hours:
        if minutes:
            return "{0}小时{1}分".format(hours, minutes)
        return "{0}小时".format(hours)

    if minutes:
        if seconds:
            return "{0}分{1}秒".format(minutes, seconds)
        return "{0}分".format(minutes)

    return "{0}秒".format(seconds)


def _with_article_view_defaults(view):
    view_with_defaults = with_ip_location_defaults(view)
    reading_seconds = normalize_reading_seconds(
        view_with_defaults.get("reading_seconds")
    )
    view_with_defaults["reading_seconds"] = reading_seconds
    view_with_defaults["reading_time_label"] = (
        view_with_defaults.get("reading_time_label")
        or format_reading_seconds(reading_seconds)
    )
    return view_with_defaults


def _parse_article_view_time(value):
    if not value:
        return None

    if isinstance(value, datetime):
        return value

    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _latest_article_view_time(view):
    parsed_times = [
        parsed_time
        for parsed_time in (
            _parse_article_view_time(view.get("viewed_at")),
            _parse_article_view_time(view.get("last_seen_at")),
        )
        if parsed_time is not None
    ]

    if not parsed_times:
        return None

    return max(parsed_times)


def _latest_article_view_time_value(*values):
    latest_time = None
    latest_value = ""

    for value in values:
        parsed_time = _parse_article_view_time(value)
        if parsed_time is None:
            if not latest_value and value:
                latest_value = value
            continue

        if latest_time is None or parsed_time > latest_time:
            latest_time = parsed_time
            latest_value = value

    return latest_value


def _article_view_merge_key(view):
    ip = view.get("ip") or ""
    path = view.get("path") or ""
    if ip and path:
        return (ip, path)

    return (
        ip,
        view.get("year") or "",
        view.get("month") or "",
        view.get("html_title") or "",
    )


def _article_views_are_mergeable(base_view, incoming_view):
    if _article_view_merge_key(base_view) != _article_view_merge_key(incoming_view):
        return False

    base_time = _latest_article_view_time(base_view)
    incoming_time = _parse_article_view_time(
        incoming_view.get("last_seen_at") or incoming_view.get("viewed_at")
    )
    if base_time is None or incoming_time is None:
        return False

    return abs((incoming_time - base_time).total_seconds()) <= ARTICLE_VIEW_MERGE_SECONDS


def _merge_article_view_data(base_view, incoming_view):
    merged_view = dict(base_view)
    reading_seconds = max(
        normalize_reading_seconds(merged_view.get("reading_seconds")),
        normalize_reading_seconds(incoming_view.get("reading_seconds")),
    )
    merged_view["reading_seconds"] = reading_seconds
    merged_view["reading_time_label"] = format_reading_seconds(reading_seconds)
    merged_view["last_seen_at"] = _latest_article_view_time_value(
        merged_view.get("last_seen_at") or merged_view.get("viewed_at"),
        incoming_view.get("last_seen_at") or incoming_view.get("viewed_at"),
    )

    for key in (
        "year",
        "month",
        "html_title",
        "blog_title",
        "path",
        "ip",
        "ip_location",
        "ip_country",
        "ip_region",
        "ip_city",
        "ip_isp",
        "ip_country_code",
    ):
        if not merged_view.get(key) and incoming_view.get(key):
            merged_view[key] = incoming_view.get(key)

    if not merged_view.get("view_session_id") and incoming_view.get("view_session_id"):
        merged_view["view_session_id"] = incoming_view.get("view_session_id")

    return merged_view


def _effective_article_views(views, excluded_ip_set=None):
    effective_views = []

    for view in views:
        if is_ignored_article_view_ip(view.get("ip"), excluded_ip_set):
            continue

        for index, existing_view in enumerate(effective_views):
            if _article_views_are_mergeable(existing_view, view):
                effective_views[index] = _merge_article_view_data(existing_view, view)
                break
        else:
            effective_views.append(view)

    return effective_views


def is_ignored_article_view_ip(ip, excluded_ip_set=None):
    return (
        is_ip_in_set(ip, excluded_ip_set or set())
        or is_loopback_ip(ip)
        or is_verified_crawler_ip(ip)
    )


def _article_view_compaction_stats(original_views, compacted_views, excluded_ip_set=None):
    excluded_ip_set = excluded_ip_set or set()
    excluded_ip_records = sum(
        1 for view in original_views if is_ip_in_set(view.get("ip"), excluded_ip_set)
    )
    loopback_records = sum(
        1
        for view in original_views
        if (
            not is_ip_in_set(view.get("ip"), excluded_ip_set)
            and is_loopback_ip(view.get("ip"))
        )
    )
    crawler_ip_records = sum(
        1
        for view in original_views
        if (
            not is_ip_in_set(view.get("ip"), excluded_ip_set)
            and not is_loopback_ip(view.get("ip"))
            and is_verified_crawler_ip(view.get("ip"))
        )
    )
    filter_removed_records = excluded_ip_records + loopback_records + crawler_ip_records
    merge_candidate_records = len(original_views) - filter_removed_records

    return {
        "total_records": len(original_views),
        "excluded_ip_records": excluded_ip_records,
        "loopback_records": loopback_records,
        "crawler_ip_records": crawler_ip_records,
        "non_loopback_records": len(original_views) - loopback_records,
        "compacted_records": len(compacted_views),
        "merged_duplicate_records": max(
            merge_candidate_records - len(compacted_views),
            0,
        ),
        "removed_records": len(original_views) - len(compacted_views),
    }


class Comment:
    def __init__(self, name=None, html_title=None, content=None, date=None, time=None):
        self.name = name
        self.html_title = html_title
        self.content = content
        self.date = date
        self.time = time

    def to_dict(self):
        return {
            'name': self.name,
            'html_title': self.html_title,
            'content': self.content,
            'date': self.date,
            'time': self.time
        }
    
    def from_dict(self, data: dict):
        self.name = data.get('name')
        self.html_title = data.get('html_title')
        self.content = data.get('content')
        self.date = data.get('date')
        self.time = data.get('time')

class Category:
    def __init__(self, html_title=None, name=None, num=0, init_dict=[]):
        if isinstance(init_dict, dict) and len(init_dict) > 0:
            self.html_title = init_dict.get('html_title')
            self.name = init_dict.get('name')
            self.num = init_dict.get('num')
        else:
            self.html_title = html_title
            self.name = name
            self.num = num

    def to_dict(self):
        return {
            'html_title': self.html_title,
            'name': self.name,
            'num': self.num
        }
    def from_dict(self, data):
        self.html_title = data.get('html_title')
        self.name = data.get('name')
        self.num = data.get('num')
    
    def generate_html_title(self):
        """
        根据分类名称生成html标题，无返回值，直接修改自身属性
        """
        if not self.name:
            raise ValueError("分类名称不能为空")
        # 中文名称转为拼音
        self.html_title = "_".join(lazy_pinyin(self.name))


class Blog:
    def __init__(self, html_title=None, title=None, content=None, category=None, cover_url=None):
        now = datetime.now()
        self.html_title = html_title
        self.title = title
        self.content = content
        self.category = category
        self.cover_url = cover_url or ""
        self.year = str(now.year)   # 默认当前年份
        self.month = str(now.month)
        self.date = now.strftime('%Y-%m-%d')
        self.time = now.strftime('%H:%M:%S')
    
    def to_dict(self):
        """
        将博客对象转换为字典
        """
        return {
            'html_title': self.html_title,
            'title': self.title,
            'content': self.content,
            'category': self.category,
            'cover_url': self.cover_url or "",
            'year': self.year,
            'month': self.month,
            'date': self.date,
            'time': self.time
        }
    
    def from_dict(self, data):
        """
        从字典中加载博客数据
        """
        self.html_title = data.get('html_title')
        self.title = data.get('title')
        self.content = data.get('content')
        self.category = data.get('category')
        self.cover_url = data.get('cover_url') or ""
        self.year = data.get('year')
        self.month = data.get('month')
        self.date = data.get('date')
        self.time = data.get('time')

    def __getitem__(self, key):
        if hasattr(self, key):
            return getattr(self, key)
        raise KeyError(key)

    def get(self, key, default=None):
        return getattr(self, key, default)


class Workout:
    """一天的训练。动作与组直接存成文档，不拆关系表——一天的记录总是整存整取。

    每组的形状由动作决定（见 fitness_model）：双侧只用 left 当总次数，
    单侧左右各记一个，静力只有 seconds。缺失的数字存 None 而不是 0，
    “那天没记重量”和“那天举了 0 公斤”不是一回事。
    """

    def __init__(
        self,
        entry_date="",
        day_type="",
        exercises=None,
        duration_min=None,
        rpe=None,
        note="",
        image_url="",
        created_at="",
        updated_at="",
    ):
        self.entry_date = entry_date or ""
        self.day_type = day_type or ""
        self.exercises = exercises or []
        self.duration_min = duration_min
        self.rpe = rpe
        self.note = note or ""
        self.image_url = image_url or ""
        self.created_at = created_at or ""
        self.updated_at = updated_at or ""

    def to_dict(self):
        return {
            'entry_date': self.entry_date,
            'day_type': self.day_type,
            'exercises': self.exercises or [],
            'duration_min': self.duration_min,
            'rpe': self.rpe,
            'note': self.note,
            'image_url': self.image_url,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
        }

    def from_dict(self, data):
        self.entry_date = data.get('entry_date') or ""
        self.day_type = data.get('day_type') or ""
        self.exercises = data.get('exercises') or []
        self.duration_min = data.get('duration_min')
        self.rpe = data.get('rpe')
        self.note = data.get('note') or ""
        self.image_url = data.get('image_url') or ""
        self.created_at = data.get('created_at') or ""
        self.updated_at = data.get('updated_at') or ""
        return self


class BodyMetric:
    """某天量到的身体数据。两三个读数不画趋势线，界面上是数字卡片。"""

    def __init__(self, measured_date="", weight_kg=None, waist_cm=None, note=""):
        self.measured_date = measured_date or ""
        self.weight_kg = weight_kg
        self.waist_cm = waist_cm
        self.note = note or ""

    def to_dict(self):
        return {
            'measured_date': self.measured_date,
            'weight_kg': self.weight_kg,
            'waist_cm': self.waist_cm,
            'note': self.note,
        }

    def from_dict(self, data):
        self.measured_date = data.get('measured_date') or ""
        self.weight_kg = data.get('weight_kg')
        self.waist_cm = data.get('waist_cm')
        self.note = data.get('note') or ""
        return self


class Diary:
    def __init__(
        self,
        entry_date="",
        content="",
        image_url="",
        created_at="",
        updated_at="",
        location=None,
        weather=None,
    ):
        self.entry_date = entry_date or ""
        self.content = content or ""
        self.image_url = image_url or ""
        self.created_at = created_at or ""
        self.updated_at = updated_at or ""
        self.location = location or {}
        self.weather = weather or {}

    def to_dict(self):
        return {
            'entry_date': self.entry_date,
            'content': self.content,
            'image_url': self.image_url,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
            'location': self.location or {},
            'weather': self.weather or {}
        }

    def from_dict(self, data):
        self.entry_date = data.get('entry_date') or ""
        self.content = data.get('content') or ""
        self.image_url = data.get('image_url') or ""
        self.created_at = data.get('created_at') or ""
        self.updated_at = data.get('updated_at') or ""
        self.location = data.get('location') or {}
        self.weather = data.get('weather') or {}

class DatabaseHelper:
    """
    数据库模板：
    {
        # 年月表
        "date": {
            "1": {
                "year":"2025",
                "month": "3"
            },
            ...
        },
        # 分类表
        "categories": {
            "1": {
                "name": "分类1"
            },
            ....
        },
        # 博客表, html_title作为当年月都相同时的区分元素
        "blogs": {
            "1": {
                "html_title": "...",
                "title": "...",
                "content": "...",
                "year": "2025",
                "month": "3",
                "date": "2025-03-24",
                "time": "13:20:18"
            },
            ....
        }
    }
    """
    def __init__(self, store=None):
        self.db = store or blog_db
        # 年表，存储全部有博客的年份+月份
        self.date_table = self.db.table('date')
        # 分类表，存储分类
        self.category_table = self.db.table('categories')
        # 博客表，存储全部博客
        self.blog_table = self.db.table('blogs')
        # 日记表，按日期存储每日一条日记
        self.diary_table = self.db.table('diaries')
        # 训练表，按日期存储每日一次训练
        self.workout_table = self.db.table('workouts')
        # 身体数据表，按日期存储体重/腰围
        self.body_metric_table = self.db.table('body_metrics')
        # 文章访问记录表，存储每一次文章详情页访问
        self.article_view_table = self.db.table('article_views')
        # 浏览量排除 IP 表，存储后台手动维护的测试机/异常 IP
        self.excluded_article_view_ip_table = self.db.table('article_view_excluded_ips')
        # 设置表，存储一次性迁移标记
        self.settings_table = self.db.table('settings')

    def get_excluded_article_view_ips(self):
        """
        获取后台维护的浏览量排除 IP 列表。
        """
        self._ensure_default_excluded_article_view_ips()
        excluded_ips = []

        for record in self.excluded_article_view_ip_table.all():
            ip = normalize_ip_address(record.get("ip"))
            if not ip:
                continue

            excluded_ips.append(
                {
                    "ip": ip,
                    "label": self._normalize_excluded_article_view_ip_label(
                        record.get("label")
                    ),
                }
            )

        excluded_ips.sort(key=lambda record: (record["ip"], record["label"]))
        return excluded_ips

    def is_excluded_article_view_ip(self, ip):
        """
        判断 IP 是否在后台维护的浏览量排除列表中。
        """
        return is_ip_in_set(ip, self._excluded_article_view_ip_set())

    def add_excluded_article_view_ip(self, ip, label):
        """
        新增排除 IP；如果 IP 已存在，则更新说明。
        """
        ip = self._validate_excluded_article_view_ip(ip)
        label = self._normalize_excluded_article_view_ip_label(label)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        query = Query()

        with self.db.transaction():
            self._ensure_default_excluded_article_view_ips_locked()
            existing = self.excluded_article_view_ip_table.get(query.ip == ip)
            if existing:
                updated_record = dict(existing)
                updated_record["label"] = label
                updated_record["updated_at"] = now
                self.excluded_article_view_ip_table.update(
                    updated_record,
                    doc_ids=[existing.doc_id],
                )
                return updated_record

            record = {
                "ip": ip,
                "label": label,
                "created_at": now,
                "updated_at": now,
            }
            self.excluded_article_view_ip_table.insert(record)
            return record

    def update_excluded_article_view_ip(self, original_ip, ip, label):
        """
        修改排除 IP 及说明。
        """
        original_ip = self._validate_excluded_article_view_ip(original_ip)
        ip = self._validate_excluded_article_view_ip(ip)
        label = self._normalize_excluded_article_view_ip_label(label)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        query = Query()

        with self.db.transaction():
            self._ensure_default_excluded_article_view_ips_locked()
            existing = self.excluded_article_view_ip_table.get(query.ip == original_ip)
            if not existing:
                raise ValueError("要修改的排除 IP 不存在。")

            duplicate = self.excluded_article_view_ip_table.get(query.ip == ip)
            if duplicate and duplicate.doc_id != existing.doc_id:
                raise ValueError("排除 IP 已存在。")

            updated_record = dict(existing)
            updated_record["ip"] = ip
            updated_record["label"] = label
            updated_record["updated_at"] = now
            self.excluded_article_view_ip_table.update(
                updated_record,
                doc_ids=[existing.doc_id],
            )
            return updated_record

    def delete_excluded_article_view_ip(self, ip):
        """
        删除排除 IP。不存在时视为已删除。
        """
        ip = self._validate_excluded_article_view_ip(ip)
        query = Query()

        with self.db.transaction():
            self._ensure_default_excluded_article_view_ips_locked()
            return self.excluded_article_view_ip_table.remove(query.ip == ip)

    def _excluded_article_view_ip_set(self):
        return {
            excluded_ip["ip"]
            for excluded_ip in self.get_excluded_article_view_ips()
        }

    def _ensure_default_excluded_article_view_ips(self):
        with self.db.transaction():
            self._ensure_default_excluded_article_view_ips_locked()

    def _ensure_default_excluded_article_view_ips_locked(self):
        query = Query()
        if self.settings_table.get(query.key == _EXCLUDED_ARTICLE_VIEW_IPS_SEEDED_KEY):
            return

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for ip, label in DEFAULT_EXCLUDED_ARTICLE_VIEW_IPS:
            ip = normalize_ip_address(ip)
            if not ip:
                continue

            if self.excluded_article_view_ip_table.get(query.ip == ip):
                continue

            self.excluded_article_view_ip_table.insert(
                {
                    "ip": ip,
                    "label": self._normalize_excluded_article_view_ip_label(label),
                    "created_at": now,
                    "updated_at": now,
                }
            )

        self.settings_table.insert(
            {
                "key": _EXCLUDED_ARTICLE_VIEW_IPS_SEEDED_KEY,
                "value": True,
                "updated_at": now,
            }
        )

    def _validate_excluded_article_view_ip(self, ip):
        ip = normalize_ip_address(ip)
        if not ip:
            raise ValueError("请输入有效的 IP 地址。")
        return ip

    def _normalize_excluded_article_view_ip_label(self, label):
        label = str(label or "").strip()
        return label or _DEFAULT_EXCLUDED_IP_LABEL

    def get_all_categories(self):
        """
        获取所有分类列表
        """
        categories = self.category_table.all()
        blogs = self.blog_table.all()
        for category in categories:
            category['num'] = sum(blog.get('category') == category.get('name') for blog in blogs)
        return categories
    
    def get_all_date(self):
        """
        获取所有日期列表
        """
        dates = self.date_table.all()
        blogs = self.blog_table.all()
        for date in dates:
            date['num'] = sum((blog.get('year'), blog.get('month')) == (date.get('year'), date.get('month')) for blog in blogs)
        dates.reverse()  # 反转列表，最新的在前面
        return dates

    def clear_empty_categories(self):
        """
        清空无用分类
        """
        categories = self.category_table.all()
        for category in categories:
            if category['num'] == 0:
                self.category_table.remove(Query().name == category['name'])

    def __insert_category(self, categoryName: str):
        """
        插入分类到数据库
        若分类已经存在则不插入
        """
        if categoryName is None:
            raise ValueError("Category cannot be None")
        
        # 检查是否已存在
        existing_category = self.category_table.search(Query().name == categoryName)
        if len(existing_category) > 0:
            category_data = existing_category[0]
            category_data['num'] += 1
            # 更新分类数量
            self.category_table.update(category_data, Query().name == categoryName)
            return {"status": "duplicate", "message": "分类已存在，增加分类所属博客数量。"}
        
        category = Category()
        category.name = categoryName
        category.num = 1
        category.generate_html_title()
        self.category_table.insert(category.to_dict())
        return {"status": "success", "message": "分类插入成功。"}
    
    def __update_category(self, category: Category):
        """
        更新分类到数据库
        无返回
        """
        if category is None:
            raise ValueError("Category cannot be None")
        
        if category.num <= 0:
            # 删除分类
            self.category_table.remove(Query().name == category.name)
        else:
            self.category_table.update(category.to_dict(), Query().name == category.name)


    def __insert_date(self, blog: Blog):
        """
        插入博客日期到数据库
        无返回
        """
        date = {
            "year": blog.year,
            "month": blog.month,
            "num": 1
        }
        # 检查日期是否已存在
        res = self.date_table.search((Query().year == blog.year) & (Query().month == blog.month))
        if len(res) == 0:
            # 插入新的日期数据
            self.date_table.insert(date)

    def __update_blog_num_in_date(self, year, month):
        """
        更新日期表中的博客数量
        """
        if year is None:
            raise ValueError("year cannot be None")
        if month is None:
            raise ValueError("month cannot be None")
        
        # 确保date中有num字段
        res = self.date_table.search((Query().year == year) & (Query().month == month))
        date_dict = res[0]
        if "num" not in date_dict:
            date_dict["num"] = 0
        
        blogs = self.blog_table.search((Query().year == year) & (Query().month == month))
        date_dict["num"] = len(blogs)
        self.date_table.update(date_dict, (Query().year == year) & (Query().month == month))
        
        
    def get_all_blogs(self):
        """
        获取所有博客列表
        """
        return self.blog_table.all()

    def get_diary_by_date(self, entry_date):
        """
        根据日期获取日记。
        """
        if entry_date is None:
            raise ValueError("entry_date cannot be None")

        diary_data = self.diary_table.get(Query().entry_date == entry_date)
        if diary_data is None:
            return None

        diary = Diary()
        diary.from_dict(diary_data)
        return diary

    def get_all_diaries(self):
        """
        获取全部日记，日期最新的在前面。
        """
        diaries = []
        for diary_data in self.diary_table.all():
            diary = Diary()
            diary.from_dict(diary_data)
            diaries.append(diary)

        diaries.sort(key=lambda diary: diary.entry_date, reverse=True)
        return diaries

    def get_diaries_by_month(self, year, month):
        """
        根据年月获取日记，日期最新的在前面。
        """
        if year is None:
            raise ValueError("year cannot be None")
        if month is None:
            raise ValueError("month cannot be None")

        month_prefix = "{0}-{1:02d}-".format(year, int(month))
        return [
            diary
            for diary in self.get_all_diaries()
            if diary.entry_date.startswith(month_prefix)
        ]

    def save_today_diary(self, diary: Diary, today):
        """
        保存当天日记；同一天已有记录时更新该记录。
        """
        with self.db.transaction():
            if diary is None:
                raise ValueError("Diary cannot be None")
            if not isinstance(diary, Diary):
                raise TypeError("Expected a Diary instance")
            if diary.entry_date != today:
                raise ValueError("只能保存当天日记。")
            if not diary.content or not diary.content.strip():
                raise ValueError("日记正文不能为空。")

            existing = self.diary_table.get(Query().entry_date == diary.entry_date)
            if existing:
                updated_data = diary.to_dict()
                updated_data["created_at"] = existing.get("created_at")
                for field in ("location", "weather"):
                    if field == "location" and better_location(existing.get(field) or {}, updated_data[field]):
                        continue
                    merged_data = dict(existing.get(field) or {})
                    for key, value in updated_data[field].items():
                        if (
                            key not in merged_data
                            or merged_data[key] is None
                            or merged_data[key] == ""
                        ) and value is not None and value != "":
                            merged_data[key] = value
                    updated_data[field] = merged_data

                _snapshot_history("pre-update-diary", store=self.db)
                self.diary_table.update(updated_data, doc_ids=[existing.doc_id])
                _snapshot_history("post-update-diary", store=self.db)
                return {
                    "status": "success",
                    "operation": "updated",
                    "message": "今日日记更新成功。",
                }

            _snapshot_history("pre-insert-diary", store=self.db)
            last_error = None
            for _ in range(_DIARY_INSERT_ATTEMPTS):
                try:
                    self.diary_table.insert(
                        Document(
                            diary.to_dict(),
                            doc_id=secrets.randbits(63) or 1,
                        )
                    )
                    break
                except ValueError as exc:
                    if "Document with ID" not in str(exc):
                        raise
                    last_error = exc
            else:
                raise last_error

            _snapshot_history("post-insert-diary", store=self.db)
            return {
                "status": "success",
                "operation": "inserted",
                "message": "今日日记保存成功。",
            }

    # --------------------------- 训练记录 ---------------------------
    def get_workout_by_date(self, entry_date):
        if entry_date is None:
            raise ValueError("entry_date cannot be None")
        data = self.workout_table.get(Query().entry_date == entry_date)
        return None if data is None else Workout().from_dict(data)

    def get_all_workouts(self):
        """全部训练，日期最新的在前面。"""
        workouts = [Workout().from_dict(data) for data in self.workout_table.all()]
        workouts.sort(key=lambda workout: workout.entry_date, reverse=True)
        return workouts

    def get_workouts_by_month(self, year, month):
        prefix = "{0:04d}-{1:02d}-".format(int(year), int(month))
        return [
            workout for workout in self.get_all_workouts()
            if workout.entry_date.startswith(prefix)
        ]

    def save_workout(self, workout: Workout, today, allow_past=False):
        """保存训练记录；同一天已有记录时整条替换。

        默认只允许写当天（网页端保持既有约束）；API 调用传入 allow_past=True 时
        允许补录或更新过去日期（>= 2000-01-01 且 <= today），禁止写入未来日期。
        """
        with self.db.transaction():
            if not isinstance(workout, Workout):
                raise TypeError("Expected a Workout instance")
            if allow_past:
                if (
                    not isinstance(workout.entry_date, str)
                    or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", workout.entry_date)
                ):
                    raise ValueError("训练日期格式不正确。")
                target_day = date.fromisoformat(workout.entry_date)
                if target_day.year < 2000:
                    raise ValueError("训练日期年份需不早于 2000 年。")
                today_day = date.fromisoformat(today)
                if target_day > today_day:
                    raise ValueError("不能记录未来的训练日期。")
            elif workout.entry_date != today:
                raise ValueError("只能保存当天的训练。")

            is_today = workout.entry_date == today
            existing = self.workout_table.get(Query().entry_date == workout.entry_date)
            if existing:
                data = workout.to_dict()
                data["created_at"] = existing.get("created_at")
                _snapshot_history("pre-update-workout", store=self.db)
                self.workout_table.update(data, doc_ids=[existing.doc_id])
                _snapshot_history("post-update-workout", store=self.db)
                return {
                    "status": "success",
                    "operation": "updated",
                    "message": "今日训练更新成功。" if is_today else "训练记录更新成功。",
                }

            _snapshot_history("pre-insert-workout", store=self.db)
            self._insert_with_random_id(self.workout_table, workout.to_dict())
            _snapshot_history("post-insert-workout", store=self.db)
            return {
                "status": "success",
                "operation": "inserted",
                "message": "今日训练保存成功。" if is_today else "训练记录保存成功。",
            }

    def get_body_metrics(self):
        """全部身体数据，日期从早到晚。"""
        metrics = [BodyMetric().from_dict(data) for data in self.body_metric_table.all()]
        metrics.sort(key=lambda metric: metric.measured_date)
        return metrics

    def get_all_body_metrics(self):
        """get_body_metrics 的语义别名，供健康舱等模块统一调用。"""
        return self.get_body_metrics()

    def save_body_metric(self, metric: BodyMetric):
        """写入某天的身体数据；只覆盖本次给出的字段，没给的保持原样。"""
        with self.db.transaction():
            if not metric.measured_date:
                raise ValueError("身体数据需要日期。")
            existing = self.body_metric_table.get(Query().measured_date == metric.measured_date)
            data = metric.to_dict()
            if existing:
                merged = dict(existing)
                for key, value in data.items():
                    if value is not None and value != "":
                        merged[key] = value
                _snapshot_history("pre-update-body-metric", store=self.db)
                self.body_metric_table.update(merged, doc_ids=[existing.doc_id])
                _snapshot_history("post-update-body-metric", store=self.db)
                return "updated"
            _snapshot_history("pre-insert-body-metric", store=self.db)
            self._insert_with_random_id(self.body_metric_table, data)
            _snapshot_history("post-insert-body-metric", store=self.db)
            return "inserted"

    def _insert_with_random_id(self, table, data):
        """文档 ID 随机取，避免并发插入撞上同一个自增号。"""
        last_error = None
        for _ in range(_DIARY_INSERT_ATTEMPTS):
            try:
                return table.insert(Document(data, doc_id=secrets.randbits(63) or 1))
            except ValueError as exc:
                if "Document with ID" not in str(exc):
                    raise
                last_error = exc
        raise last_error

    def record_article_view(self, blog: Blog, ip, path, viewed_at=None):
        """
        记录一次文章详情页访问。访问统计不参与内容历史快照。
        """
        view_record = self._build_article_view_record(blog, ip, path, viewed_at)

        with self.db.transaction():
            return self._merge_or_insert_article_view_record(view_record)

    def record_or_update_article_view_session(
        self,
        blog: Blog,
        ip,
        path,
        view_session_id,
        reading_seconds,
        viewed_at=None,
    ):
        """
        记录一次有效阅读会话。相同 view_session_id 后续心跳只更新阅读时长。
        """
        if not view_session_id:
            raise ValueError("view_session_id cannot be empty")

        reading_seconds = normalize_reading_seconds(reading_seconds)
        viewed_at = viewed_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        self._validate_article_view_blog(blog)

        with self.db.transaction():
            query = Query()
            existing = self.article_view_table.get(
                (query.view_session_id == view_session_id)
                & (query.path == (path or ""))
            )

            if existing:
                incoming_record = self._build_article_view_record(
                    blog,
                    ip,
                    path,
                    viewed_at,
                    reading_seconds=reading_seconds,
                    view_session_id=view_session_id,
                    last_seen_at=viewed_at,
                )
                updated_record = _merge_article_view_data(existing, incoming_record)
                updated_record["last_seen_at"] = viewed_at
                self.article_view_table.update(updated_record, doc_ids=[existing.doc_id])
                return updated_record

            view_record = self._build_article_view_record(
                blog,
                ip,
                path,
                viewed_at,
                reading_seconds=reading_seconds,
                view_session_id=view_session_id,
                last_seen_at=viewed_at,
            )
            return self._merge_or_insert_article_view_record(view_record)

    def _merge_or_insert_article_view_record(self, view_record):
        existing = self._find_recent_article_view_record(view_record)
        if existing:
            updated_record = _merge_article_view_data(existing, view_record)
            self.article_view_table.update(updated_record, doc_ids=[existing.doc_id])
            return updated_record

        self._insert_article_view_record(view_record)
        return view_record

    def _find_recent_article_view_record(self, view_record):
        latest_match = None
        latest_match_time = None

        for existing in self.article_view_table.all():
            if not _article_views_are_mergeable(existing, view_record):
                continue

            existing_time = _latest_article_view_time(existing)
            if existing_time is None:
                continue

            if latest_match_time is None or existing_time > latest_match_time:
                latest_match = existing
                latest_match_time = existing_time

        return latest_match

    def _insert_article_view_record(self, view_record):
        """
        TinyDB caches the next sequential doc_id per process. Gunicorn workers can
        otherwise race and reuse the same ID, so view rows use random explicit IDs.
        """
        last_error = None

        for _ in range(_ARTICLE_VIEW_INSERT_ATTEMPTS):
            try:
                return self.article_view_table.insert(
                    Document(view_record, doc_id=_new_article_view_doc_id())
                )
            except ValueError as exc:
                if "Document with ID" not in str(exc):
                    raise
                last_error = exc

        if last_error:
            raise last_error

        raise RuntimeError("article view insert failed")

    def get_article_view_dashboard(self, recent_limit=100):
        """
        获取后台浏览量统计所需的汇总数据。
        """
        excluded_ips = self.get_excluded_article_view_ips()
        excluded_ip_set = {
            excluded_ip["ip"]
            for excluded_ip in excluded_ips
        }
        views = _effective_article_views(self.article_view_table.all(), excluded_ip_set)

        return {
            "total_views": len(views),
            "unique_ip_count": len({view.get("ip") for view in views if view.get("ip")}),
            "article_summaries": self._summarize_article_views(views),
            "recent_views": self._recent_article_views(views, recent_limit),
            "excluded_ips": excluded_ips,
        }

    def compact_article_views(self, apply_changes=False):
        """
        按当前统计规则预览或重写历史访问记录。
        """
        with self.db.transaction():
            excluded_ip_set = self._excluded_article_view_ip_set()
            original_views = self.article_view_table.all()
            compacted_views = _effective_article_views(original_views, excluded_ip_set)
            stats = _article_view_compaction_stats(
                original_views,
                compacted_views,
                excluded_ip_set,
            )

            if not apply_changes:
                stats["applied"] = False
                return stats

            self.article_view_table.truncate()
            for view_record in compacted_views:
                self._insert_article_view_record(view_record)

            stats["applied"] = True
            return stats

    def _summarize_article_views(self, views):
        summaries = {}

        for view in views:
            key = (
                view.get("year"),
                view.get("month"),
                view.get("html_title"),
            )
            summary = summaries.setdefault(
                key,
                {
                    "year": view.get("year"),
                    "month": view.get("month"),
                    "html_title": view.get("html_title"),
                    "blog_title": view.get("blog_title") or "Untitled",
                    "path": view.get("path") or "",
                    "views": 0,
                    "last_viewed_at": "",
                    "total_reading_seconds": 0,
                    "reading_time_label": "未记录",
                    "average_reading_seconds": 0,
                    "average_reading_time_label": "未记录",
                },
            )

            summary["views"] += 1
            summary["total_reading_seconds"] += normalize_reading_seconds(
                view.get("reading_seconds")
            )

            if view.get("blog_title"):
                summary["blog_title"] = view.get("blog_title")
            if view.get("path"):
                summary["path"] = view.get("path")
            view_seen_at = _latest_article_view_time_value(
                view.get("viewed_at"),
                view.get("last_seen_at"),
            )
            if view_seen_at and view_seen_at > summary["last_viewed_at"]:
                summary["last_viewed_at"] = view_seen_at

        article_summaries = list(summaries.values())
        for summary in article_summaries:
            summary["reading_time_label"] = format_reading_seconds(
                summary["total_reading_seconds"]
            )
            if summary["views"]:
                summary["average_reading_seconds"] = (
                    summary["total_reading_seconds"] // summary["views"]
                )
                summary["average_reading_time_label"] = format_reading_seconds(
                    summary["average_reading_seconds"]
                )

        article_summaries.sort(
            key=lambda summary: (summary["views"], summary.get("last_viewed_at") or ""),
            reverse=True,
        )
        return article_summaries

    def _recent_article_views(self, views, limit):
        if limit is None:
            limit = 100

        limit = max(int(limit), 0)
        if limit == 0:
            return []

        return [
            _with_article_view_defaults(view)
            for view in reversed(views[-limit:])
        ]

    def _validate_article_view_blog(self, blog):
        if blog is None:
            raise ValueError("Blog cannot be None")
        if not isinstance(blog, Blog):
            raise TypeError("Expected a Blog instance")

    def _build_article_view_record(
        self,
        blog,
        ip,
        path,
        viewed_at=None,
        reading_seconds=0,
        view_session_id="",
        last_seen_at="",
    ):
        self._validate_article_view_blog(blog)

        reading_seconds = normalize_reading_seconds(reading_seconds)
        view_record = {
            "year": blog.year,
            "month": blog.month,
            "html_title": blog.html_title,
            "blog_title": blog.title,
            "ip": ip or "",
            "viewed_at": viewed_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "path": path or "",
            "reading_seconds": reading_seconds,
            "reading_time_label": format_reading_seconds(reading_seconds),
        }
        if view_session_id:
            view_record["view_session_id"] = view_session_id
        if last_seen_at:
            view_record["last_seen_at"] = last_seen_at

        view_record.update(resolve_ip_location(ip))
        return view_record

    def get_recent_blogs(self, default_days=10):
        """
        获取最近的博客

        :param rule: default_days: 默认天数
        :return: 最近的博客列表
        """
        recent_blogs = self.blog_table.all()[-default_days:]
        recent_blogs.reverse()  # 反转列表，最新的在前面
        return recent_blogs
    
    def get_blogs_by_category(self, category_name: str):
        """
        根据分类名称获取博客列表
        """
        if category_name is None:
            raise ValueError("category_name cannot be None")
        
        blogs = self.blog_table.search(Query().category == category_name)
        return blogs
    
    def get_blogs_by_date(self, year: str, month: str):
        """
        根据年月获取博客列表
        """
        if year is None:
            raise ValueError("year cannot be None")
        if month is None:
            raise ValueError("month cannot be None")
        
        blogs = self.blog_table.search((Query().year == year) & (Query().month == month))
        return blogs
    
    def insert_blog(self, blog: Blog):
        """
        插入博客到数据库
        """
        with self.db.transaction():
            if blog is None:
                raise ValueError("Blog cannot be None")
            if not isinstance(blog, Blog):
                raise TypeError("Expected a Blog instance")

            self.__ensure_unique_html_title(blog)

            _snapshot_history("pre-insert-blog", store=self.db)
            self.__insert_category(blog.category)  # 确保分类存在
            # 更新月份数据
            self.__insert_date(blog)
            # 插入博客数据
            self.blog_table.insert(blog.to_dict())
            self.__update_blog_num_in_date(blog.year, blog.month)
            _snapshot_history("post-insert-blog", store=self.db)
            return {"status": "success", "message": "博客数据插入成功。", "html_title": blog.html_title}

    def __ensure_unique_html_title(self, blog: Blog, exclude_key=None):
        base_title = normalize_html_title(blog.html_title, blog.title)
        candidate = base_title
        suffix = 1

        while self.__blog_html_title_exists(blog.year, blog.month, candidate, exclude_key):
            candidate = "{0}_{1}".format(base_title, suffix)
            suffix += 1

        blog.html_title = candidate

    def __blog_html_title_exists(self, year, month, html_title, exclude_key=None):
        blogs = self.blog_table.search(
            (Query().html_title == html_title)
            & (Query().year == year)
            & (Query().month == month)
        )

        if exclude_key is None:
            return len(blogs) > 0

        exclude_year, exclude_month, exclude_html_title = exclude_key
        for blog in blogs:
            if (
                blog.get("year") == exclude_year
                and blog.get("month") == exclude_month
                and blog.get("html_title") == exclude_html_title
            ):
                continue
            return True

        return False
    
    def __process_blog(self, blog: Blog, operation):
        """
        私有函数，修改/删除博客的通用逻辑

        :param blog: Blog对象
        :param operation: 操作类型，insert/update/delete
        """
        if blog is None:
            raise ValueError("Blog cannot be None")
        if not isinstance(blog, Blog):
            raise TypeError("Expected a Blog instance")

        # 更新博客数据
        operation(blog)
        return {"status": "success", "message": "博客数据更新成功。"}

    def update_blog(self, blog: Blog, original_key=None):
        """
        更新博客数据
        """
        with self.db.transaction():
            original_key = original_key or (blog.year, blog.month, blog.html_title)
            original_year, original_month, original_html_title = original_key

            def update_opera(blog):
                self.blog_table.update(
                    blog.to_dict(),
                    (Query().year == original_year)
                    & (Query().month == original_month)
                    & (Query().html_title == original_html_title),
                )
                self.__insert_date(blog)
                self.__update_blog_num_in_date(original_year, original_month)
                if (original_year, original_month) != (blog.year, blog.month):
                    self.__update_blog_num_in_date(blog.year, blog.month)

            # 更新分类信息
            old_blog_data = self.get_specify_blog(original_year, original_month, original_html_title)
            if old_blog_data is None:
                return {"status": "error", "message": "指定的博客不存在。"}

            self.__ensure_unique_html_title(blog, exclude_key=original_key)

            _snapshot_history("pre-update-blog", store=self.db)
            if old_blog_data.category != blog.category:
                # 分类发生变化，更新分类数量
                res = self.category_table.search(Query().name == old_blog_data.category)
                old_category_data = res[0]
                old_category_data['num'] -= 1
                self.__update_category(Category(init_dict=old_category_data))
                # 更新新分类数量
                res = self.category_table.search(Query().name == blog.category)
                if len(res) == 0:
                    self.__insert_category(blog.category)
                else:
                    new_category_data = res[0]
                    new_category_data['num'] += 1
                    self.__update_category(Category(init_dict=new_category_data))

            response = self.__process_blog(blog, update_opera)
            _snapshot_history("post-update-blog", store=self.db)
            response["html_title"] = blog.html_title
            return response



    def delete_blog(self, blog: Blog):
        """
        删除博客数据

        :param blog: 指定博客
        :return response: {"status": "error", "message": "指定的博客不存在。"}

        {"status": "success", "message": "博客数据删除成功。"}
        """
        with self.db.transaction():
            def del_opear(blog):
                self.blog_table.remove((Query().year == blog.year) & (Query().month == blog.month) & (Query().html_title == blog.html_title))
                # 删除博客后，更新日期信息
                self.__update_blog_num_in_date(blog.year, blog.month)

            _snapshot_history("pre-delete-blog", store=self.db)
            # 更新分类信息
            res = self.category_table.search(Query().name == blog.category)
            if len(res) == 0:
                raise ValueError("分类不存在")
            category_data = res[0]
            category_data['num'] -= 1
            if category_data['num'] <= 0:
                self.category_table.remove(Query().name == blog.category)
            else:
                self.category_table.update(category_data, Query().name == blog.category)

            response = self.__process_blog(blog, del_opear)
            _snapshot_history("post-delete-blog", store=self.db)
            return response
    
    def get_specify_blog(self, year, month, html_title) -> Blog | None:
        """
        根据年月和标题获取博客内容，返回应为唯一值
        """
        if html_title is None:
            raise ValueError("html_title cannot be None")
        if year is None:
            raise ValueError("year cannot be None")
        if month is None:
            raise ValueError("month cannot be None")
        
        blog_data = self.blog_table.search((Query().html_title == html_title) & (Query().year == year) & (Query().month == month))

        if len(blog_data) == 1:
            blog = Blog()
            blog.from_dict(blog_data[0])
            return blog
        else:
            return None
    
    def get_specify_blog_o(self, blog:Blog):
        if blog is None:
            raise ValueError("blog cannot be None")
        if not isinstance(blog, Blog):
            raise TypeError("Expected a Blog instance")
        
        return self.get_specify_blog(blog.year, blog.month, blog.html_title)
        
