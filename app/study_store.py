"""私人「书房」SQLite 存储与阅读统计模块。"""

from datetime import datetime, timedelta
import hashlib
import logging
import os
import secrets
import shutil
import tempfile
from zoneinfo import ZoneInfo

import app as app_package
from app.study_annotations import normalize_term_key
from app.study_epub import (
    EpubError,
    build_toc_preview,
    export_epub_text_bundle,
    validate_and_inspect_epub,
)


logger = logging.getLogger(__name__)


BOOKS_TABLE = "study_books"
BOOKMARKS_TABLE = "study_bookmarks"
DAILY_TABLE = "study_reading_daily"

MAX_KNOWN_TERMS_PER_BOOK = 300
MAX_KNOWN_TERM_LEN = 40
MAX_REFERENCE_BOOKS = 2

BOOK_TONES = (
    "tone-pine",
    "tone-slate",
    "tone-umber",
    "tone-claret",
    "tone-indigo",
    "tone-ochre",
)
BOOK_STATUSES = ("unread", "reading", "finished")
DEFAULT_MAX_BOOK_BYTES = 60 * 1024 * 1024


class DuplicateBookError(ValueError):
    """重复上传相同 SHA-256 电子书异常。"""

    def __init__(self, existing_title):
        self.existing_title = existing_title
        super().__init__(f"书房中已存在相同电子书《{existing_title}》。")


class BookTooLargeError(ValueError):
    """上传电子书体积超出限制异常。"""


class BookNotFoundError(LookupError):
    """指定电子书不存在异常。"""


class BookmarkNotFoundError(LookupError):
    """指定书签不存在异常。"""


def format_study_duration(seconds):
    """格式化阅读时长为中文可读标签。"""
    try:
        total = max(0, int(seconds or 0))
    except (TypeError, ValueError):
        total = 0

    if total <= 0:
        return "尚未翻阅"
    if total < 60:
        return f"{total}秒"

    total_minutes = total // 60
    if total < 3600:
        return f"{total_minutes}分"

    hours, minutes = divmod(total_minutes, 60)
    if minutes == 0:
        return f"{hours}小时"
    return f"{hours}小时{minutes}分"


def _now_in_tz(tz_name="Asia/Shanghai"):
    return datetime.now(ZoneInfo(tz_name or "Asia/Shanghai"))


def _parse_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _heatmap_level(seconds):
    if seconds <= 0:
        return 0
    if seconds <= 15 * 60:
        return 1
    if seconds <= 35 * 60:
        return 2
    if seconds <= 60 * 60:
        return 3
    return 4


def _atomic_write_bytes(target_path, payload):
    parent = os.path.dirname(os.path.abspath(target_path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".study_tmp_", dir=parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def book_text_dir(books_dir, book_id):
    """返回指定书籍的纯文本伴读目录路径 (<book_id>.text)。"""
    return os.path.join(books_dir, f"{book_id}.text")


def _clean_known_terms(raw_terms):
    """清洗并去重保序返回本书已掌握词条列表。"""
    if not isinstance(raw_terms, (list, tuple)):
        return []
    cleaned_list = []
    seen_keys = set()
    for item in raw_terms:
        if not isinstance(item, str):
            continue
        term = item.strip()
        if not term or len(term) > MAX_KNOWN_TERM_LEN:
            continue
        key = normalize_term_key(term)
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)
        cleaned_list.append(term)
        if len(cleaned_list) >= MAX_KNOWN_TERMS_PER_BOOK:
            break
    return cleaned_list


def _resolve_reference_books(book_id, raw_ref_ids, all_books_by_id):
    """过滤失效/自身/重复的关联对照原著 ID，并构建摘要信息列表。"""
    if not isinstance(raw_ref_ids, (list, tuple)):
        return [], []
    valid_ids = []
    ref_books = []
    seen = set()
    for item in raw_ref_ids:
        if not isinstance(item, str):
            continue
        ref_id = item.strip()
        if not ref_id or ref_id == book_id or ref_id in seen:
            continue
        ref_row = (all_books_by_id or {}).get(ref_id)
        if not ref_row:
            continue
        seen.add(ref_id)
        valid_ids.append(ref_id)
        ref_books.append({
            "id": ref_id,
            "title": ref_row.get("title") or "未命名书籍",
            "author": ref_row.get("author") or "",
        })
        if len(valid_ids) >= MAX_REFERENCE_BOOKS:
            break
    return valid_ids, ref_books


def _remove_file_quietly(path):
    if not path:
        return
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("Failed to remove study file %s: %s", path, exc)


class StudyStore:
    """基于 SQLiteStore 文档表的书房业务存储层。"""

    def __init__(self, store=None):
        self._store = store

    @property
    def store(self):
        return self._store if self._store is not None else app_package.blog_db

    def _books_table(self):
        return self.store.table(BOOKS_TABLE)

    def _bookmarks_table(self):
        return self.store.table(BOOKMARKS_TABLE)

    def _daily_table(self):
        return self.store.table(DAILY_TABLE)

    def _find_book_row(self, book_id):
        if not book_id:
            return None
        return self._books_table().get(lambda row: row.get("id") == book_id)

    def _decorate_book(self, row, bookmarks, include_toc=True, all_books_by_id=None):
        book_id = row["id"]
        book_bookmarks = sorted(
            (dict(item) for item in bookmarks if item.get("book_id") == book_id),
            key=lambda item: (item.get("created_at") or "", item.get("id") or ""),
            reverse=True,
        )
        total_seconds = int(row.get("total_reading_seconds") or 0)
        cover_filename = row.get("cover_filename") or ""
        raw_ref_ids = row.get("reference_book_ids") or []
        if all_books_by_id is None and raw_ref_ids:
            all_books_by_id = {
                item.get("id"): item
                for item in self._books_table().all()
                if item.get("id")
            }
        valid_ref_ids, ref_books = _resolve_reference_books(
            book_id,
            raw_ref_ids,
            all_books_by_id or {},
        )

        result = dict(row)
        result["cover_url"] = f"/study/books/{book_id}/cover" if cover_filename else ""
        result["reading_time_label"] = format_study_duration(total_seconds)
        result["bookmark_count"] = len(book_bookmarks)
        result["latest_bookmark"] = book_bookmarks[0] if book_bookmarks else None
        result["known_terms"] = _clean_known_terms(row.get("known_terms"))
        result["reference_book_ids"] = valid_ref_ids
        result["reference_books"] = ref_books
        if not include_toc:
            result.pop("toc", None)
            result.pop("spine_char_counts", None)
        return result

    def create_book(
        self,
        books_dir,
        file_bytes,
        original_filename,
        title=None,
        author=None,
        tone=None,
        sync_paper=False,
        max_bytes=DEFAULT_MAX_BOOK_BYTES,
        tz_name="Asia/Shanghai",
    ):
        if not file_bytes:
            raise EpubError("上传的 EPUB 文件不能为空。")
        if max_bytes and len(file_bytes) > max_bytes:
            max_mb = max(1, max_bytes // (1024 * 1024))
            raise BookTooLargeError(f"EPUB 文件不能超过 {max_mb}MB。")

        file_sha256 = hashlib.sha256(file_bytes).hexdigest()
        existing_rows = self._books_table().all()
        for existing in existing_rows:
            if existing.get("file_sha256") == file_sha256:
                raise DuplicateBookError(existing.get("title") or "未命名书籍")

        os.makedirs(books_dir, exist_ok=True)
        fd, tmp_epub_path = tempfile.mkstemp(prefix=".epub_inspect_", suffix=".epub", dir=books_dir)
        epub_target_path = None
        cover_target_path = None
        text_target_dir = None
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(file_bytes)

            inspected = validate_and_inspect_epub(tmp_epub_path, fallback_filename=original_filename)

            existing_ids = {row.get("id") for row in existing_rows}
            book_id = secrets.token_hex(6)
            while book_id in existing_ids:
                book_id = secrets.token_hex(6)

            clean_title = (title or "").strip() if title is not None else ""
            final_title = (clean_title or inspected["title"] or "未命名书籍").strip()[:120]
            if not final_title:
                final_title = "未命名书籍"

            if author is not None:
                final_author = str(author).strip()[:120]
            else:
                final_author = (inspected.get("author") or "").strip()[:120]

            final_tone = tone if tone in BOOK_TONES else BOOK_TONES[len(existing_rows) % len(BOOK_TONES)]
            now_iso = _now_in_tz(tz_name).isoformat(timespec="seconds")

            epub_filename = f"{book_id}.epub"
            epub_target_path = os.path.join(books_dir, epub_filename)
            os.replace(tmp_epub_path, epub_target_path)
            tmp_epub_path = None

            cover_filename = ""
            if inspected.get("cover_bytes") and inspected.get("cover_ext"):
                cover_filename = f"{book_id}.cover{inspected['cover_ext']}"
                cover_target_path = os.path.join(books_dir, cover_filename)
                _atomic_write_bytes(cover_target_path, inspected["cover_bytes"])

            toc = inspected["toc"]
            first_chapter_title = toc[0]["title"] if toc else "第 1 节"

            text_target_dir = book_text_dir(books_dir, book_id)
            export_epub_text_bundle(
                epub_target_path,
                text_target_dir,
                book_title=final_title,
                book_author=final_author,
                toc=toc,
            )

            record = {
                "id": book_id,
                "title": final_title,
                "author": final_author,
                "language": (inspected.get("language") or "").strip()[:32],
                "tone": final_tone,
                "status": "unread",
                "sync_paper": _parse_bool(sync_paper),
                "file_sha256": file_sha256,
                "original_filename": os.path.basename(original_filename or epub_filename),
                "epub_filename": epub_filename,
                "cover_filename": cover_filename,
                "chapter_count": int(inspected["chapter_count"]),
                "total_chars": int(inspected["total_chars"]),
                "spine_char_counts": list(inspected["spine_char_counts"]),
                "toc": toc,
                "current_spine_index": 0,
                "current_block_index": 0,
                "current_chapter_ratio": 0.0,
                "current_chapter_title": first_chapter_title,
                "overall_percent": 0,
                "total_reading_seconds": 0,
                "last_read_at": "",
                "known_terms": [],
                "reference_book_ids": [],
                "created_at": now_iso,
                "updated_at": now_iso,
            }

            with self.store.transaction():
                for existing in self._books_table().all():
                    if existing.get("file_sha256") == file_sha256:
                        raise DuplicateBookError(existing.get("title") or "未命名书籍")
                self._books_table().insert(record)

            return self._decorate_book(record, [], include_toc=True)
        except Exception:
            _remove_file_quietly(tmp_epub_path)
            _remove_file_quietly(epub_target_path)
            _remove_file_quietly(cover_target_path)
            if text_target_dir:
                shutil.rmtree(text_target_dir, ignore_errors=True)
            raise

    def get_book(self, book_id, include_toc=True):
        row = self._find_book_row(book_id)
        if row is None:
            return None
        bookmarks = [
            item
            for item in self._bookmarks_table().all()
            if item.get("book_id") == book_id
        ]
        return self._decorate_book(row, bookmarks, include_toc=include_toc)

    def update_book(self, book_id, payload, tz_name="Asia/Shanghai"):
        if not isinstance(payload, dict):
            raise ValueError("请求数据格式无效。")

        updates = {}
        if "title" in payload:
            raw_title = payload["title"]
            clean_title = ("" if raw_title is None else str(raw_title)).strip()
            if not clean_title:
                raise ValueError("书名不能为空。")
            if len(clean_title) > 120:
                raise ValueError("书名长度不能超过 120 个字符。")
            updates["title"] = clean_title

        if "author" in payload:
            raw_author = payload["author"]
            clean_author = ("" if raw_author is None else str(raw_author)).strip()
            if len(clean_author) > 120:
                raise ValueError("作者长度不能超过 120 个字符。")
            updates["author"] = clean_author

        if "tone" in payload:
            tone = payload["tone"]
            if tone not in BOOK_TONES:
                raise ValueError("不支持的封皮色系。")
            updates["tone"] = tone

        if "sync_paper" in payload:
            updates["sync_paper"] = _parse_bool(payload["sync_paper"])

        if "status" in payload:
            status = payload["status"]
            if status not in BOOK_STATUSES:
                raise ValueError("不支持的阅读状态。")
            updates["status"] = status

        pending_ref_ids = None
        if "reference_book_ids" in payload:
            raw_refs = payload["reference_book_ids"]
            if raw_refs is None:
                pending_ref_ids = []
            else:
                if not isinstance(raw_refs, list):
                    raise ValueError("关联对照原著参数格式无效。")
                clean_refs = []
                seen_refs = set()
                for item in raw_refs:
                    if not isinstance(item, str):
                        raise ValueError("关联对照原著 ID 必须为字符串。")
                    ref_id = item.strip()
                    if not ref_id:
                        continue
                    if ref_id == book_id:
                        raise ValueError("不能将本书关联为自身的对照原著。")
                    if ref_id not in seen_refs:
                        seen_refs.add(ref_id)
                        clean_refs.append(ref_id)
                if len(clean_refs) > MAX_REFERENCE_BOOKS:
                    raise ValueError("最多只能关联 2 本对照原著。")
                pending_ref_ids = clean_refs

        now_iso = _now_in_tz(tz_name).isoformat(timespec="seconds")
        with self.store.transaction():
            row = self._find_book_row(book_id)
            if row is None:
                raise BookNotFoundError("指定的电子书不存在。")

            all_books_by_id = None
            if pending_ref_ids is not None:
                all_books_by_id = {
                    item.get("id"): item
                    for item in self._books_table().all()
                    if item.get("id")
                }
                for ref_id in pending_ref_ids:
                    if ref_id not in all_books_by_id:
                        raise ValueError("指定的关联对照原著不存在。")
                updates["reference_book_ids"] = pending_ref_ids

            if updates:
                updates["updated_at"] = now_iso
                self._books_table().update(updates, doc_ids=[row.doc_id])
            updated_row = self._find_book_row(book_id)
            if all_books_by_id is None and updated_row.get("reference_book_ids"):
                all_books_by_id = {
                    item.get("id"): item
                    for item in self._books_table().all()
                    if item.get("id")
                }
            bookmarks = [
                item
                for item in self._bookmarks_table().all()
                if item.get("book_id") == book_id
            ]
        return self._decorate_book(
            updated_row,
            bookmarks,
            include_toc=True,
            all_books_by_id=all_books_by_id,
        )

    def add_known_term(self, book_id, term, tz_name="Asia/Shanghai"):
        """向指定书籍的已掌握词库追加词条（去重、限长、事务安全）。"""
        if not isinstance(term, str):
            raise ValueError("已掌握词条格式无效。")
        cleaned = term.strip()
        if not cleaned or len(cleaned) > MAX_KNOWN_TERM_LEN:
            raise ValueError("已掌握词条长度需在 1 至 40 个字符之间。")
        target_key = normalize_term_key(cleaned)
        if not target_key:
            raise ValueError("已掌握词条不能为空。")

        now_iso = _now_in_tz(tz_name).isoformat(timespec="seconds")
        with self.store.transaction():
            row = self._find_book_row(book_id)
            if row is None:
                raise BookNotFoundError("指定的电子书不存在。")
            terms = _clean_known_terms(row.get("known_terms"))
            if any(normalize_term_key(item) == target_key for item in terms):
                return list(terms)
            if len(terms) >= MAX_KNOWN_TERMS_PER_BOOK:
                raise ValueError("本书已掌握词库已达上限（300 条）。")
            terms.append(cleaned)
            self._books_table().update(
                {"known_terms": terms, "updated_at": now_iso},
                doc_ids=[row.doc_id],
            )
            return list(terms)

    def remove_known_term(self, book_id, term, tz_name="Asia/Shanghai"):
        """从指定书籍的已掌握词库移除指定词条（事务安全）。"""
        if not isinstance(term, str):
            raise ValueError("词条格式无效。")
        cleaned = term.strip()
        if not cleaned:
            raise ValueError("词条不能为空。")
        target_key = normalize_term_key(cleaned)

        now_iso = _now_in_tz(tz_name).isoformat(timespec="seconds")
        with self.store.transaction():
            row = self._find_book_row(book_id)
            if row is None:
                raise BookNotFoundError("指定的电子书不存在。")
            terms = _clean_known_terms(row.get("known_terms"))
            new_terms = [
                item
                for item in terms
                if item != cleaned and not (target_key and normalize_term_key(item) == target_key)
            ]
            if len(new_terms) != len(terms):
                self._books_table().update(
                    {"known_terms": new_terms, "updated_at": now_iso},
                    doc_ids=[row.doc_id],
                )
            return list(new_terms)

    def delete_book(self, books_dir, book_id):
        with self.store.transaction():
            row = self._find_book_row(book_id)
            if row is None:
                raise BookNotFoundError("指定的电子书不存在。")
            epub_filename = row.get("epub_filename") or f"{book_id}.epub"
            cover_filename = row.get("cover_filename") or ""
            self._books_table().remove(doc_ids=[row.doc_id])
            self._bookmarks_table().remove(condition=lambda item: item.get("book_id") == book_id)
            self._daily_table().remove(condition=lambda item: item.get("book_id") == book_id)

        if books_dir:
            _remove_file_quietly(os.path.join(books_dir, epub_filename))
            if cover_filename:
                _remove_file_quietly(os.path.join(books_dir, cover_filename))
            shutil.rmtree(book_text_dir(books_dir, book_id), ignore_errors=True)

    def ensure_book_text_bundle(self, books_dir, book_id):
        """确保书籍纯文本分章目录存在（对历史旧书自动懒生成一次），并返回索引摘要。"""
        row = self._find_book_row(book_id)
        if row is None:
            raise BookNotFoundError("指定的电子书不存在。")

        target_dir = book_text_dir(books_dir, book_id)
        index_path = os.path.join(target_dir, "INDEX.md")
        if not os.path.isfile(index_path):
            epub_filename = row.get("epub_filename") or f"{book_id}.epub"
            epub_path = os.path.join(books_dir, epub_filename)
            return export_epub_text_bundle(
                epub_path,
                target_dir,
                book_title=row.get("title") or "",
                book_author=row.get("author") or "",
                toc=row.get("toc"),
            )

        with open(index_path, "r", encoding="utf-8") as handle:
            index_content = handle.read()
        return {
            "text_dir": os.path.abspath(target_dir),
            "index_path": os.path.abspath(index_path),
            "toc_preview": build_toc_preview(index_content, max_lines=40, max_chars=2500),
        }

    def save_progress(
        self,
        book_id,
        spine_index,
        block_index=0,
        chapter_ratio=0.0,
        chapter_title="",
        tz_name="Asia/Shanghai",
    ):
        if isinstance(spine_index, bool) or not isinstance(spine_index, int):
            raise ValueError("章节索引必须为整数。")
        try:
            parsed_block = int(block_index or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError("段落索引必须为整数。") from exc
        if parsed_block < 0:
            raise ValueError("段落索引不能小于 0。")
        try:
            ratio = float(chapter_ratio or 0.0)
        except (TypeError, ValueError) as exc:
            raise ValueError("章节进度比例格式无效。") from exc
        ratio = min(1.0, max(0.0, ratio))

        now_iso = _now_in_tz(tz_name).isoformat(timespec="seconds")

        with self.store.transaction():
            row = self._find_book_row(book_id)
            if row is None:
                raise BookNotFoundError("指定的电子书不存在。")

            chapter_count = max(1, int(row.get("chapter_count") or 1))
            if spine_index < 0 or spine_index >= chapter_count:
                raise ValueError("章节索引超出有效范围。")

            spine_counts = row.get("spine_char_counts") or []
            total_chars = int(row.get("total_chars") or 0)
            if total_chars > 0 and len(spine_counts) == chapter_count:
                completed_chars = sum(spine_counts[:spine_index]) + spine_counts[spine_index] * ratio
                overall_percent = int(round((completed_chars / total_chars) * 100))
            else:
                overall_percent = int(round(((spine_index + ratio) / chapter_count) * 100))
            overall_percent = min(100, max(0, overall_percent))

            next_status = row.get("status") or "unread"
            if next_status == "unread" and (spine_index > 0 or parsed_block > 0 or ratio > 0.0):
                next_status = "reading"

            resolved_title = (chapter_title or "").strip()[:200]
            if not resolved_title:
                toc_match = next(
                    (
                        item.get("title", "")
                        for item in (row.get("toc") or [])
                        if item.get("spine_index") == spine_index
                    ),
                    "",
                )
                resolved_title = toc_match or row.get("current_chapter_title") or f"第 {spine_index + 1} 节"

            updates = {
                "current_spine_index": spine_index,
                "current_block_index": parsed_block,
                "current_chapter_ratio": round(ratio, 4),
                "current_chapter_title": resolved_title,
                "overall_percent": overall_percent,
                "status": next_status,
                "last_read_at": now_iso,
                "updated_at": now_iso,
            }
            self._books_table().update(updates, doc_ids=[row.doc_id])
            updated_row = self._find_book_row(book_id)
            bookmarks = [
                item
                for item in self._bookmarks_table().all()
                if item.get("book_id") == book_id
            ]
        return self._decorate_book(updated_row, bookmarks, include_toc=False)

    def record_reading_time(self, book_id, delta_seconds, tz_name="Asia/Shanghai"):
        if isinstance(delta_seconds, bool) or not isinstance(delta_seconds, int):
            raise ValueError("阅读时长增量必须为整数。")
        if delta_seconds < 1 or delta_seconds > 120:
            raise ValueError("单次阅读时长增量必须在 1 至 120 秒之间。")

        now = _now_in_tz(tz_name)
        now_iso = now.isoformat(timespec="seconds")
        today_str = now.date().isoformat()

        with self.store.transaction():
            row = self._find_book_row(book_id)
            if row is None:
                raise BookNotFoundError("指定的电子书不存在。")

            new_total = int(row.get("total_reading_seconds") or 0) + delta_seconds
            self._books_table().update(
                {
                    "total_reading_seconds": new_total,
                    "last_read_at": now_iso,
                    "updated_at": now_iso,
                },
                doc_ids=[row.doc_id],
            )

            daily_row = self._daily_table().get(
                lambda item: item.get("book_id") == book_id and item.get("date") == today_str
            )
            if daily_row is None:
                new_today_seconds = delta_seconds
                self._daily_table().insert(
                    {
                        "book_id": book_id,
                        "date": today_str,
                        "seconds": new_today_seconds,
                        "updated_at": now_iso,
                    }
                )
            else:
                new_today_seconds = int(daily_row.get("seconds") or 0) + delta_seconds
                self._daily_table().update(
                    {
                        "seconds": new_today_seconds,
                        "updated_at": now_iso,
                    },
                    doc_ids=[daily_row.doc_id],
                )

        return {
            "total_reading_seconds": new_total,
            "reading_time_label": format_study_duration(new_total),
            "today_seconds": new_today_seconds,
        }

    def list_bookmarks(self, book_id):
        if self._find_book_row(book_id) is None:
            raise BookNotFoundError("指定的电子书不存在。")
        rows = [
            dict(item)
            for item in self._bookmarks_table().all()
            if item.get("book_id") == book_id
        ]
        rows.sort(
            key=lambda item: (item.get("created_at") or "", item.get("id") or ""),
            reverse=True,
        )
        return rows

    def add_bookmark(
        self,
        book_id,
        spine_index,
        block_index,
        chapter_title,
        quote,
        note="",
        tz_name="Asia/Shanghai",
    ):
        if isinstance(spine_index, bool) or not isinstance(spine_index, int):
            raise ValueError("章节索引必须为整数。")
        try:
            parsed_block = int(block_index or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError("段落索引必须为整数。") from exc
        if parsed_block < 0:
            raise ValueError("段落索引不能小于 0。")

        clean_quote = ("" if quote is None else str(quote)).strip()
        if not clean_quote:
            raise ValueError("书签摘句不能为空。")
        clean_quote = clean_quote[:1000]
        clean_chapter_title = ("" if chapter_title is None else str(chapter_title)).strip()[:200]
        clean_note = ("" if note is None else str(note)).strip()[:2000]
        now_iso = _now_in_tz(tz_name).isoformat(timespec="seconds")

        with self.store.transaction():
            row = self._find_book_row(book_id)
            if row is None:
                raise BookNotFoundError("指定的电子书不存在。")
            chapter_count = max(1, int(row.get("chapter_count") or 1))
            if spine_index < 0 or spine_index >= chapter_count:
                raise ValueError("章节索引超出有效范围。")

            existing_ids = {
                item.get("id")
                for item in self._bookmarks_table().all()
                if item.get("book_id") == book_id
            }
            bookmark_id = secrets.token_hex(6)
            while bookmark_id in existing_ids:
                bookmark_id = secrets.token_hex(6)

            bookmark = {
                "id": bookmark_id,
                "book_id": book_id,
                "spine_index": spine_index,
                "block_index": parsed_block,
                "chapter_title": clean_chapter_title or f"第 {spine_index + 1} 节",
                "quote": clean_quote,
                "note": clean_note,
                "created_at": now_iso,
            }
            self._bookmarks_table().insert(bookmark)
        return dict(bookmark)

    def delete_bookmark(self, book_id, bookmark_id):
        with self.store.transaction():
            if self._find_book_row(book_id) is None:
                raise BookNotFoundError("指定的电子书不存在。")
            target = self._bookmarks_table().get(
                lambda item: item.get("book_id") == book_id and item.get("id") == bookmark_id
            )
            if target is None:
                raise BookmarkNotFoundError("指定的书签不存在。")
            self._bookmarks_table().remove(doc_ids=[target.doc_id])

    def get_dashboard(self, tz_name="Asia/Shanghai"):
        today = _now_in_tz(tz_name).date()
        book_rows = self._books_table().all()
        bookmark_rows = self._bookmarks_table().all()
        daily_rows = self._daily_table().all()

        bookmarks_by_book = {}
        for bm in bookmark_rows:
            bookmarks_by_book.setdefault(bm.get("book_id"), []).append(bm)

        all_books_by_id = {
            row.get("id"): row
            for row in book_rows
            if row.get("id")
        }
        decorated_books = [
            self._decorate_book(
                row,
                bookmarks_by_book.get(row.get("id"), []),
                include_toc=False,
                all_books_by_id=all_books_by_id,
            )
            for row in book_rows
        ]
        decorated_books.sort(
            key=lambda item: (
                bool(item.get("last_read_at")),
                item.get("last_read_at") or "",
                item.get("created_at") or "",
            ),
            reverse=True,
        )

        desk_book = next(
            (item for item in decorated_books if item.get("status") == "reading"),
            None,
        )
        if desk_book is None:
            desk_book = next(
                (item for item in decorated_books if item.get("last_read_at")),
                None,
            )
        if desk_book is None and decorated_books:
            desk_book = decorated_books[0]

        book_titles = {item["id"]: item.get("title") or "未命名书籍" for item in decorated_books}
        daily_by_date = {}
        for entry in daily_rows:
            date_key = entry.get("date")
            sec = int(entry.get("seconds") or 0)
            if not date_key or sec <= 0:
                continue
            day_bucket = daily_by_date.setdefault(date_key, {})
            b_id = entry.get("book_id")
            day_bucket[b_id] = day_bucket.get(b_id, 0) + sec

        heatmap = []
        for offset in range(55, -1, -1):
            day_date = (today - timedelta(days=offset)).isoformat()
            per_book = daily_by_date.get(day_date, {})
            day_seconds = sum(per_book.values())
            top_book_title = ""
            if per_book:
                top_book_id = max(per_book, key=lambda key: per_book[key])
                top_book_title = book_titles.get(top_book_id, "")
            heatmap.append(
                {
                    "date": day_date,
                    "seconds": day_seconds,
                    "minutes": round(day_seconds / 60, 1) if day_seconds > 0 else 0,
                    "level": _heatmap_level(day_seconds),
                    "top_book_title": top_book_title,
                }
            )

        week_dates = {(today - timedelta(days=offset)).isoformat() for offset in range(7)}
        week_reading_seconds = sum(
            sum(daily_by_date.get(day_str, {}).values()) for day_str in week_dates
        )

        streak_days = 0
        today_str = today.isoformat()
        yesterday_str = (today - timedelta(days=1)).isoformat()
        if sum(daily_by_date.get(today_str, {}).values()) > 0:
            cursor = today
        elif sum(daily_by_date.get(yesterday_str, {}).values()) > 0:
            cursor = today - timedelta(days=1)
        else:
            cursor = None

        while cursor is not None:
            if sum(daily_by_date.get(cursor.isoformat(), {}).values()) > 0:
                streak_days += 1
                cursor -= timedelta(days=1)
            else:
                break

        total_reading_seconds = sum(
            int(item.get("total_reading_seconds") or 0) for item in decorated_books
        )

        time_ranking = [
            {
                "book_id": item["id"],
                "title": item["title"],
                "reading_seconds": int(item.get("total_reading_seconds") or 0),
                "reading_label": item["reading_time_label"],
                "overall_percent": int(item.get("overall_percent") or 0),
            }
            for item in sorted(
                decorated_books,
                key=lambda b: (
                    int(b.get("total_reading_seconds") or 0),
                    b.get("last_read_at") or "",
                    b.get("created_at") or "",
                ),
                reverse=True,
            )
        ]

        return {
            "books": decorated_books,
            "desk_book": desk_book,
            "summary": {
                "total_books": len(decorated_books),
                "total_reading_seconds": total_reading_seconds,
                "total_reading_hours": round(total_reading_seconds / 3600, 1),
                "total_bookmarks": len(bookmark_rows),
                "week_reading_seconds": week_reading_seconds,
                "week_reading_label": format_study_duration(week_reading_seconds),
                "current_streak_days": streak_days,
            },
            "time_ranking": time_ranking,
            "heatmap": heatmap,
        }


default_study_store = StudyStore()


def create_book(*args, store=None, **kwargs):
    return (StudyStore(store) if store is not None else default_study_store).create_book(*args, **kwargs)


def get_book(*args, store=None, **kwargs):
    return (StudyStore(store) if store is not None else default_study_store).get_book(*args, **kwargs)


def update_book(*args, store=None, **kwargs):
    return (StudyStore(store) if store is not None else default_study_store).update_book(*args, **kwargs)


def delete_book(*args, store=None, **kwargs):
    return (StudyStore(store) if store is not None else default_study_store).delete_book(*args, **kwargs)


def save_progress(*args, store=None, **kwargs):
    return (StudyStore(store) if store is not None else default_study_store).save_progress(*args, **kwargs)


def record_reading_time(*args, store=None, **kwargs):
    return (StudyStore(store) if store is not None else default_study_store).record_reading_time(*args, **kwargs)


def list_bookmarks(*args, store=None, **kwargs):
    return (StudyStore(store) if store is not None else default_study_store).list_bookmarks(*args, **kwargs)


def add_bookmark(*args, store=None, **kwargs):
    return (StudyStore(store) if store is not None else default_study_store).add_bookmark(*args, **kwargs)


def delete_bookmark(*args, store=None, **kwargs):
    return (StudyStore(store) if store is not None else default_study_store).delete_bookmark(*args, **kwargs)


def get_dashboard(*args, store=None, **kwargs):
    return (StudyStore(store) if store is not None else default_study_store).get_dashboard(*args, **kwargs)


def ensure_book_text_bundle(*args, store=None, **kwargs):
    return (StudyStore(store) if store is not None else default_study_store).ensure_book_text_bundle(*args, **kwargs)


def add_known_term(*args, store=None, **kwargs):
    return (StudyStore(store) if store is not None else default_study_store).add_known_term(*args, **kwargs)


def remove_known_term(*args, store=None, **kwargs):
    return (StudyStore(store) if store is not None else default_study_store).remove_known_term(*args, **kwargs)
