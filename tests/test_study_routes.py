from datetime import datetime, timedelta
from io import BytesIO
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app import create_app
from app.auth import ADMIN_SESSION_KEY, CSRF_SESSION_KEY
import app.routes as routes_module
from app.sqlite_store import SQLiteStore
from app.study_store import StudyStore, format_study_duration
from tests.test_study_epub import make_epub2_bytes, make_epub3_bytes


class StudyRoutesTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.db_path = self.root / "study_test.sqlite3"
        self.books_dir = self.root / "books"
        self.books_dir.mkdir(parents=True, exist_ok=True)

        self.sqlite_store = SQLiteStore(self.db_path)
        self.study_store = StudyStore(self.sqlite_store)

        self.app = create_app()
        self.app.config["TESTING"] = True
        self.app.config["BLOG_BOOKS_DIR"] = str(self.books_dir)
        self.app.config["BLOG_BOOK_MAX_BYTES"] = 5 * 1024 * 1024

        self.original_study_store = routes_module.study_store
        routes_module.study_store = self.study_store

    def tearDown(self):
        routes_module.study_store = self.original_study_store
        self.temp_dir.cleanup()

    def _login_client(self, csrf_token="study-csrf-token"):
        client = self.app.test_client()
        with client.session_transaction() as sess:
            sess[ADMIN_SESSION_KEY] = True
            sess[CSRF_SESSION_KEY] = csrf_token
        return client, csrf_token

    def _upload_sample_book(self, client, csrf_token, epub_bytes=None, filename="sample.epub", **extra_form):
        payload = epub_bytes if epub_bytes is not None else make_epub2_bytes()
        data = {"file": (BytesIO(payload), filename)}
        data.update(extra_form)
        return client.post(
            "/api/study/books",
            data=data,
            headers={"X-CSRF-Token": csrf_token},
            content_type="multipart/form-data",
        )

    def test_format_study_duration_labels(self):
        self.assertEqual(format_study_duration(0), "尚未翻阅")
        self.assertEqual(format_study_duration(45), "45秒")
        self.assertEqual(format_study_duration(300), "5分")
        self.assertEqual(format_study_duration(3600), "1小时")
        self.assertEqual(format_study_duration(5400), "1小时30分")

    def test_unauthenticated_requests_are_blocked(self):
        client = self.app.test_client()

        get_paths = [
            "/study",
            "/study/read/book123",
            "/api/study/books",
            "/study/books/book123/cover",
            "/study/books/book123/asset/OEBPS/Images/cover.jpg",
            "/api/study/books/book123/chapter/0",
            "/api/study/books/book123/bookmarks",
        ]
        for path in get_paths:
            resp = client.get(path)
            self.assertIn(resp.status_code, (302, 401), f"GET {path} 未被拦截")
            json_resp = client.get(path, headers={"Accept": "application/json"})
            self.assertEqual(json_resp.status_code, 401, f"JSON GET {path} 应返回 401")

        write_cases = [
            ("POST", "/api/study/books"),
            ("PATCH", "/api/study/books/book123"),
            ("DELETE", "/api/study/books/book123"),
            ("POST", "/api/study/books/book123/progress"),
            ("POST", "/api/study/books/book123/reading-time"),
            ("POST", "/api/study/books/book123/bookmarks"),
            ("DELETE", "/api/study/books/book123/bookmarks/bm123"),
        ]
        for method, path in write_cases:
            resp = client.open(path, method=method)
            self.assertEqual(resp.status_code, 401, f"{method} {path} 应返回 401")

    def test_csrf_is_enforced_on_all_write_endpoints(self):
        client, csrf_token = self._login_client()
        upload_resp = self._upload_sample_book(client, csrf_token)
        self.assertEqual(upload_resp.status_code, 201)
        book_id = upload_resp.get_json()["book"]["id"]

        write_cases = [
            ("POST", "/api/study/books", {}),
            ("PATCH", f"/api/study/books/{book_id}", {"json": {"title": "新名字"}}),
            ("POST", f"/api/study/books/{book_id}/progress", {"json": {"spine_index": 0}}),
            ("POST", f"/api/study/books/{book_id}/reading-time", {"json": {"delta_seconds": 30}}),
            ("POST", f"/api/study/books/{book_id}/bookmarks", {"json": {"spine_index": 0, "quote": "摘句"}}),
            ("DELETE", f"/api/study/books/{book_id}/bookmarks/nonexistent", {}),
            ("DELETE", f"/api/study/books/{book_id}", {}),
        ]
        for method, path, kwargs in write_cases:
            no_csrf = client.open(path, method=method, **kwargs)
            self.assertEqual(no_csrf.status_code, 403, f"缺少 CSRF 时 {method} {path} 应返回 403")
            bad_csrf = client.open(path, method=method, headers={"X-CSRF-Token": "wrong-token"}, **kwargs)
            self.assertEqual(bad_csrf.status_code, 403, f"错误 CSRF 时 {method} {path} 应返回 403")

    def test_upload_validation_limits_and_duplicate_detection(self):
        client, csrf_token = self._login_client()

        # 非 .epub 文件
        bad_ext = self._upload_sample_book(client, csrf_token, epub_bytes=b"hello", filename="notes.txt")
        self.assertEqual(bad_ext.status_code, 400)

        # 损坏的 .epub 文件
        corrupt = self._upload_sample_book(client, csrf_token, epub_bytes=b"not-a-zip", filename="broken.epub")
        self.assertEqual(corrupt.status_code, 400)

        # 超过大小限制返回 413
        self.app.config["BLOG_BOOK_MAX_BYTES"] = 512
        oversized = self._upload_sample_book(client, csrf_token, epub_bytes=make_epub2_bytes(), filename="big.epub")
        self.assertEqual(oversized.status_code, 413)

        # Content-Length 超限在校验 CSRF / 解析 multipart 之前直接前置拦截返回 413
        oversized_raw = b"x" * (512 + 1024 * 1024 + 16)
        with patch.object(routes_module, "validate_csrf_token", wraps=routes_module.validate_csrf_token) as csrf_spy:
            prechecked = client.post(
                "/api/study/books",
                data=oversized_raw,
                content_type="multipart/form-data; boundary=----studyboundary",
            )
            self.assertEqual(prechecked.status_code, 413)
            csrf_spy.assert_not_called()
        self.app.config["BLOG_BOOK_MAX_BYTES"] = 5 * 1024 * 1024

        # 正常上传 -> 201，重复上传 -> 409
        sample_epub = make_epub2_bytes()
        first = self._upload_sample_book(client, csrf_token, epub_bytes=sample_epub, filename="mountain.epub")
        self.assertEqual(first.status_code, 201)
        dup = self._upload_sample_book(client, csrf_token, epub_bytes=sample_epub, filename="mountain_copy.epub")
        self.assertEqual(dup.status_code, 409)

    def test_full_study_lifecycle_assets_progress_heatmap_bookmarks_and_delete(self):
        client, csrf_token = self._login_client()

        # 0. 空书房仪表盘
        empty_dash = client.get("/api/study/books")
        self.assertEqual(empty_dash.status_code, 200)
        empty_data = empty_dash.get_json()["dashboard"]
        self.assertEqual(empty_data["summary"]["total_books"], 0)
        self.assertIsNone(empty_data["desk_book"])
        self.assertEqual(len(empty_data["heatmap"]), 56)

        # 1. 上传 EPUB
        upload_resp = self._upload_sample_book(
            client,
            csrf_token,
            epub_bytes=make_epub2_bytes(),
            filename="山居笔记.epub",
            sync_paper="true",
        )
        self.assertEqual(upload_resp.status_code, 201)
        book = upload_resp.get_json()["book"]
        book_id = book["id"]
        self.assertEqual(book["title"], "山居笔记")
        self.assertTrue(book["sync_paper"])
        self.assertEqual(book["status"], "unread")
        self.assertTrue((self.books_dir / book["epub_filename"]).is_file())
        self.assertTrue((self.books_dir / book["cover_filename"]).is_file())

        # 2. 页面路由验证
        hall_resp = client.get("/study")
        self.assertEqual(hall_resp.status_code, 200)
        hall_html = hall_resp.get_data(as_text=True)
        self.assertIn("书房", hall_html)
        self.assertIn("案边木架", hall_html)

        reader_resp = client.get(f"/study/read/{book_id}")
        self.assertEqual(reader_resp.status_code, 200)
        reader_html = reader_resp.get_data(as_text=True)
        self.assertIn("山居笔记", reader_html)
        self.assertIn("归架", reader_html)

        # 3. 封面与章节及 SVG CSP 头
        cover_resp = client.get(f"/study/books/{book_id}/cover")
        self.assertEqual(cover_resp.status_code, 200)
        self.assertEqual(cover_resp.headers.get("Cache-Control"), "private, max-age=86400")
        cover_resp.close()

        svg_resp = client.get(f"/study/books/{book_id}/asset/OEBPS/Images/diagram.svg")
        self.assertEqual(svg_resp.status_code, 200)
        self.assertEqual(svg_resp.headers.get("Content-Security-Policy"), "sandbox")
        self.assertEqual(svg_resp.headers.get("X-Content-Type-Options"), "nosniff")

        traversal_resp = client.get(f"/study/books/{book_id}/asset/../OEBPS/Images/cover.jpg")
        self.assertEqual(traversal_resp.status_code, 404)

        ch_resp = client.get(f"/api/study/books/{book_id}/chapter/0")
        self.assertEqual(ch_resp.status_code, 200)
        chapter = ch_resp.get_json()["chapter"]
        self.assertEqual(chapter["spine_index"], 0)
        self.assertIn(f"/study/books/{book_id}/asset/OEBPS/Images/cover.jpg", chapter["html"])

        bad_ch = client.get(f"/api/study/books/{book_id}/chapter/999")
        self.assertEqual(bad_ch.status_code, 404)

        # 4. 更新书目元数据
        patch_resp = client.patch(
            f"/api/study/books/{book_id}",
            json={"title": "山居新注", "author": "新作者", "tone": "tone-indigo", "sync_paper": False},
            headers={"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(patch_resp.status_code, 200)
        patched = patch_resp.get_json()["book"]
        self.assertEqual(patched["title"], "山居新注")
        self.assertEqual(patched["author"], "新作者")
        self.assertEqual(patched["tone"], "tone-indigo")
        self.assertFalse(patched["sync_paper"])

        bad_patch = client.patch(
            f"/api/study/books/{book_id}",
            json={"title": "   "},
            headers={"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(bad_patch.status_code, 400)

        # 5. 保存阅读进度（不触发 snapshot_content_db）
        with patch("app.content_history.snapshot_content_db") as snapshot_mock:
            prog_resp = client.post(
                f"/api/study/books/{book_id}/progress",
                json={"spine_index": 1, "block_index": 2, "chapter_ratio": 0.5, "chapter_title": "第一节 小记"},
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(prog_resp.status_code, 200)
            prog_book = prog_resp.get_json()["book"]
            self.assertEqual(prog_book["status"], "reading")
            self.assertEqual(prog_book["current_spine_index"], 1)
            self.assertEqual(prog_book["current_block_index"], 2)
            self.assertGreater(prog_book["overall_percent"], 50)
            snapshot_mock.assert_not_called()

        # 6. 上报阅读时长心跳（含非法值拦截，不触发快照）
        for bad_delta in (0, -10, 121, True, "30"):
            bad_time = client.post(
                f"/api/study/books/{book_id}/reading-time",
                json={"delta_seconds": bad_delta},
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(bad_time.status_code, 400, f"非法 delta_seconds={bad_delta!r} 应被拦截")

        # 预先写入昨天的阅读记录，以测试连续阅读天数 streak=2
        today_date = datetime.now(ZoneInfo("Asia/Shanghai")).date()
        yesterday_str = (today_date - timedelta(days=1)).isoformat()
        self.sqlite_store.table("study_reading_daily").insert({
            "book_id": book_id,
            "date": yesterday_str,
            "seconds": 1000,
            "updated_at": f"{yesterday_str}T21:00:00+08:00",
        })

        with patch("app.content_history.snapshot_content_db") as snapshot_mock:
            t1 = client.post(
                f"/api/study/books/{book_id}/reading-time",
                json={"delta_seconds": 60},
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(t1.status_code, 200)
            self.assertEqual(t1.get_json()["total_reading_seconds"], 60)
            self.assertEqual(t1.get_json()["reading_time_label"], "1分")
            snapshot_mock.assert_not_called()

        # 7. 书签增查删
        bm_create = client.post(
            f"/api/study/books/{book_id}/bookmarks",
            json={
                "spine_index": 0,
                "block_index": 2,
                "chapter_title": "卷一·山中",
                "quote": "春山多胜事，赏玩夜忘归。",
                "note": "极佳",
            },
            headers={"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(bm_create.status_code, 201)
        bm_id = bm_create.get_json()["bookmark"]["id"]

        bm_list = client.get(f"/api/study/books/{book_id}/bookmarks")
        self.assertEqual(bm_list.status_code, 200)
        self.assertEqual(len(bm_list.get_json()["bookmarks"]), 1)

        # 验证仪表盘热力图、排行与连续天数
        dash_resp = client.get("/api/study/books")
        dash = dash_resp.get_json()["dashboard"]
        self.assertEqual(dash["desk_book"]["id"], book_id)
        self.assertEqual(dash["summary"]["total_books"], 1)
        self.assertEqual(dash["summary"]["total_bookmarks"], 1)
        self.assertEqual(dash["summary"]["current_streak_days"], 2)
        self.assertEqual(dash["summary"]["week_reading_seconds"], 1060)
        self.assertEqual(dash["heatmap"][-1]["date"], today_date.isoformat())
        self.assertEqual(dash["heatmap"][-1]["seconds"], 60)
        self.assertEqual(dash["heatmap"][-1]["level"], 1)
        self.assertEqual(dash["heatmap"][-1]["top_book_title"], "山居新注")
        self.assertEqual(dash["heatmap"][-2]["level"], 2)
        self.assertEqual(dash["time_ranking"][0]["book_id"], book_id)

        bm_del = client.delete(
            f"/api/study/books/{book_id}/bookmarks/{bm_id}",
            headers={"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(bm_del.status_code, 200)
        self.assertEqual(bm_del.get_json()["bookmarks"], [])

        bm_del_again = client.delete(
            f"/api/study/books/{book_id}/bookmarks/{bm_id}",
            headers={"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(bm_del_again.status_code, 404)

        # 8. 上传第二本无封面书或 EPUB3 校验 desk_book 优先级，随后删除第一本书验证磁盘与表清理
        upload2 = self._upload_sample_book(client, csrf_token, epub_bytes=make_epub3_bytes(), filename="b3.epub")
        self.assertEqual(upload2.status_code, 201)

        del_resp = client.delete(
            f"/api/study/books/{book_id}",
            headers={"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(del_resp.status_code, 200)
        self.assertFalse((self.books_dir / book["epub_filename"]).exists())
        self.assertFalse((self.books_dir / book["cover_filename"]).exists())
        self.assertIsNone(self.study_store.get_book(book_id))
        self.assertEqual(
            [row for row in self.sqlite_store.table("study_reading_daily").all() if row.get("book_id") == book_id],
            [],
        )

    def test_books_dir_config_resolution(self):
        from app import _get_books_dir

        with patch("app._is_development", return_value=False):
            self.app.config.pop("BLOG_BOOKS_DIR", None)
            self.app.config["BLOG_CONTENT_HISTORY_DIR"] = str(self.root / "history")
            resolved = _get_books_dir(self.app)
            self.assertEqual(os.path.abspath(resolved), os.path.abspath(str(self.root / "books")))

            self.app.config["BLOG_BOOKS_DIR"] = str(self.root / "custom_books")
            self.assertEqual(_get_books_dir(self.app), str(self.root / "custom_books"))

    def test_study_reader_concurrent_delete_returns_404(self):
        client, csrf_token = self._login_client()
        upload_resp = self._upload_sample_book(client, csrf_token)
        self.assertEqual(upload_resp.status_code, 201)
        book_id = upload_resp.get_json()["book"]["id"]

        from app.study_store import BookNotFoundError

        with patch.object(self.study_store, "list_bookmarks", side_effect=BookNotFoundError("gone")):
            resp = client.get(f"/study/read/{book_id}")
            self.assertEqual(resp.status_code, 404)

    def test_study_modal_overlay_overrides_global_opacity_and_toggles_visibility(self):
        import re

        client, _ = self._login_client()
        hall_resp = client.get("/study")
        self.assertEqual(hall_resp.status_code, 200)
        hall_html = hall_resp.get_data(as_text=True)

        style_pos = hall_html.find("/static/css/style.css")
        study_css_pos = hall_html.find("/static/css/study.css")
        self.assertGreater(style_pos, -1)
        self.assertGreater(study_css_pos, style_pos, "study.css 应在 style.css 之后加载")
        self.assertIn('class="study-page"', hall_html)
        self.assertIn('id="uploadModal"', hall_html)
        self.assertIn('id="editBookModal"', hall_html)

        repo_root = Path(__file__).resolve().parents[1]
        study_css = (repo_root / "static" / "css" / "study.css").read_text(encoding="utf-8")
        modal_rule = re.search(r"\.study-page\s+\.modal-overlay\s*\{([^}]*)\}", study_css)
        self.assertIsNotNone(modal_rule, "study.css 应定义 .study-page .modal-overlay 规则")
        modal_body = modal_rule.group(1)
        self.assertRegex(modal_body, r"display\s*:\s*grid\b", "书房弹窗遮罩必须显式覆写 display: grid")
        self.assertRegex(modal_body, r"opacity\s*:\s*1\b", "书房弹窗遮罩必须显式覆写 opacity: 1")
        self.assertIn(".modal-overlay[hidden]", study_css)

        shelf_js = (repo_root / "static" / "js" / "study_shelf.js").read_text(encoding="utf-8")
        for fn_name in ("openUploadModal", "openEditModal"):
            m = re.search(rf"function\s+{fn_name}\b[\s\S]*?\n  \}}", shelf_js)
            self.assertIsNotNone(m, f"缺少 {fn_name}")
            self.assertIn("modal.hidden = false;", m.group(0))
            self.assertIn('modal.classList.add("is-visible");', m.group(0))
        for fn_name in ("closeUploadModal", "closeEditModal"):
            m = re.search(rf"function\s+{fn_name}\b[\s\S]*?\n  \}}", shelf_js)
            self.assertIsNotNone(m, f"缺少 {fn_name}")
            self.assertIn("modal.hidden = true;", m.group(0))
            self.assertIn('modal.classList.remove("is-visible");', m.group(0))


if __name__ == "__main__":
    unittest.main()
