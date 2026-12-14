import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

from app import create_app
from app.auth import ADMIN_SESSION_KEY, CSRF_SESSION_KEY
import app.routes as routes_module
from app.sqlite_store import SQLiteStore
from app.study_epub import export_epub_text_bundle
from app.study_store import (
    BookNotFoundError,
    DuplicateBookError,
    StudyStore,
    book_text_dir,
)
from tests.test_study_epub import JPG_BYTES, build_epub_bytes, make_epub2_bytes


def make_companion_epub_bytes():
    """构造含封面空章、实体转义、脚本标签与多章节的测试 EPUB。"""
    container_xml = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>"""

    opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="BookId">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>纯粹理性批判</dc:title>
    <dc:creator>伊曼努尔·康德</dc:creator>
    <dc:language>zh-CN</dc:language>
    <meta name="cover" content="cover-img"/>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="cover-img" href="Images/cover.jpg" media-type="image/jpeg"/>
    <item id="css" href="Styles/book.css" media-type="text/css"/>
    <item id="cover-page" href="Text/cover.xhtml" media-type="application/xhtml+xml"/>
    <item id="chap1" href="Text/chap1.xhtml" media-type="application/xhtml+xml"/>
    <item id="chap2" href="Text/chap2.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx">
    <itemref idref="cover-page"/>
    <itemref idref="chap1"/>
    <itemref idref="chap2"/>
  </spine>
</package>"""

    ncx = """<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap>
    <navPoint id="n1" playOrder="1">
      <navLabel><text>扉页</text></navLabel>
      <content src="Text/cover.xhtml"/>
    </navPoint>
    <navPoint id="n2" playOrder="2">
      <navLabel><text>先验感性论</text></navLabel>
      <content src="Text/chap1.xhtml"/>
    </navPoint>
    <navPoint id="n3" playOrder="3">
      <navLabel><text>先验逻辑</text></navLabel>
      <content src="Text/chap2.xhtml"/>
    </navPoint>
  </navMap>
</ncx>"""

    cover_page = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>扉页</title><link rel="stylesheet" href="../Styles/book.css"/></head>
<body><img src="../Images/cover.jpg" alt="封面"/></body>
</html>"""

    chap1 = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head>
  <title>先验感性论</title>
  <style>.hidden { display:none; }</style>
  <script>alert("xss");</script>
</head>
<body>
  <h1 onclick="alert(1)">第一节 &amp; 空间</h1>
  <p>直观只是在对象被给予我们时才发生&mdash;&mdash;感性提供直观。</p>
  <blockquote><p>空间不是经验性概念。</p></blockquote>
</body>
</html>"""

    chap2 = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>先验逻辑</title></head>
<body>
  <h2>知性与概念</h2>
  <p>思维无内容则空，直观无概念则盲。</p>
</body>
</html>"""

    return build_epub_bytes({
        "mimetype": "application/epub+zip",
        "META-INF/container.xml": container_xml,
        "OEBPS/content.opf": opf,
        "OEBPS/toc.ncx": ncx,
        "OEBPS/Images/cover.jpg": JPG_BYTES,
        "OEBPS/Styles/book.css": "body { color: #222; }",
        "OEBPS/Text/cover.xhtml": cover_page,
        "OEBPS/Text/chap1.xhtml": chap1,
        "OEBPS/Text/chap2.xhtml": chap2,
    })


class _FakeHttpResponse:
    def __init__(self, payload, status=200):
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.status = status

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class StudyCompanionTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.db_path = self.root / "companion_test.sqlite3"
        self.books_dir = self.root / "books"
        self.books_dir.mkdir(parents=True, exist_ok=True)

        self.sqlite_store = SQLiteStore(self.db_path)
        self.study_store = StudyStore(self.sqlite_store)

        self.app = create_app()
        self.app.config["TESTING"] = True
        self.app.config["BLOG_BOOKS_DIR"] = str(self.books_dir)
        self.app.config["BLOG_BOOK_MAX_BYTES"] = 5 * 1024 * 1024
        self.app.config["STUDY_COMPANION_UPSTREAM"] = "http://127.0.0.1:18906"

        self.original_study_store = routes_module.study_store
        routes_module.study_store = self.study_store

    def tearDown(self):
        routes_module.study_store = self.original_study_store
        self.temp_dir.cleanup()

    def _login_client(self, csrf_token="companion-csrf-token"):
        client = self.app.test_client()
        with client.session_transaction() as sess:
            sess[ADMIN_SESSION_KEY] = True
            sess[CSRF_SESSION_KEY] = csrf_token
        return client, csrf_token

    def _upload_sample(self, client, csrf_token, payload=None, filename="cpr.epub"):
        data = {"file": (io.BytesIO(payload or make_companion_epub_bytes()), filename)}
        return client.post(
            "/api/study/books",
            data=data,
            headers={"X-CSRF-Token": csrf_token},
            content_type="multipart/form-data",
        )

    def test_export_epub_text_bundle_extracts_clean_text_without_assets(self):
        epub_path = self.root / "sample.epub"
        epub_path.write_bytes(make_companion_epub_bytes())
        target_dir = self.root / "out_text"

        result = export_epub_text_bundle(str(epub_path), str(target_dir))
        self.assertEqual(result["text_dir"], os.path.abspath(str(target_dir)))
        self.assertEqual(result["index_path"], os.path.abspath(str(target_dir / "INDEX.md")))
        self.assertEqual(result["chapter_count"], 3)
        self.assertGreater(result["total_chars"], 20)
        self.assertLessEqual(len(result["toc_preview"]), 2500)
        self.assertLessEqual(len(result["toc_preview"].splitlines()), 40)

        index_text = (target_dir / "INDEX.md").read_text(encoding="utf-8")
        self.assertIn("纯粹理性批判", index_text)
        self.assertIn("伊曼努尔·康德", index_text)
        self.assertIn("- [001] 扉页 (chapters/001.txt", index_text)
        self.assertIn("- [002] 先验感性论 (chapters/002.txt", index_text)
        self.assertIn("- [003] 先验逻辑 (chapters/003.txt", index_text)

        ch1 = (target_dir / "chapters" / "001.txt").read_text(encoding="utf-8")
        self.assertTrue(ch1.startswith("# 第 1 节 · 扉页"))

        ch2 = (target_dir / "chapters" / "002.txt").read_text(encoding="utf-8")
        self.assertTrue(ch2.startswith("# 第 2 节 · 先验感性论\n\n"))
        self.assertIn("第一节 & 空间", ch2)
        self.assertIn("直观只是在对象被给予我们时才发生——感性提供直观。", ch2)
        self.assertIn("空间不是经验性概念。", ch2)
        for forbidden in ("<script", "<style", "<p>", "<head", "alert(", "onclick", "book.css"):
            self.assertNotIn(forbidden, ch2)

        ch3 = (target_dir / "chapters" / "003.txt").read_text(encoding="utf-8")
        self.assertIn("思维无内容则空，直观无概念则盲。", ch3)

        # 验证绝不解压任何图片、CSS 或字体
        extracted_files = sorted(
            p.relative_to(target_dir).as_posix()
            for p in target_dir.rglob("*")
            if p.is_file()
        )
        self.assertEqual(
            extracted_files,
            ["INDEX.md", "chapters/001.txt", "chapters/002.txt", "chapters/003.txt"],
        )

    def test_store_lifecycle_creates_cleans_and_lazy_ensures_text_bundle(self):
        epub_bytes = make_epub2_bytes()
        created = self.study_store.create_book(
            str(self.books_dir),
            epub_bytes,
            "山居笔记.epub",
        )
        book_id = created["id"]
        text_dir = Path(book_text_dir(str(self.books_dir), book_id))
        self.assertTrue((text_dir / "INDEX.md").is_file())
        self.assertTrue((text_dir / "chapters" / "001.txt").is_file())
        self.assertTrue((text_dir / "chapters" / "002.txt").is_file())

        # 删除 .text 后模拟历史旧书，ensure_book_text_bundle 应自动懒生成一次
        shutil.rmtree(text_dir)
        self.assertFalse(text_dir.exists())

        ensured = self.study_store.ensure_book_text_bundle(str(self.books_dir), book_id)
        self.assertTrue((text_dir / "INDEX.md").is_file())
        self.assertEqual(ensured["text_dir"], os.path.abspath(str(text_dir)))
        self.assertEqual(ensured["index_path"], os.path.abspath(str(text_dir / "INDEX.md")))
        self.assertIn("山居笔记", ensured["toc_preview"])

        # 第二次调用直接读取已存在 INDEX.md
        ensured2 = self.study_store.ensure_book_text_bundle(str(self.books_dir), book_id)
        self.assertEqual(ensured2["index_path"], ensured["index_path"])

        # 不存在的书籍抛 BookNotFoundError
        with self.assertRaises(BookNotFoundError):
            self.study_store.ensure_book_text_bundle(str(self.books_dir), "missing-book")

        # 事务失败回滚时同步清理 .text 目录
        with patch.object(self.sqlite_store, "table") as table_mock:
            books_table_real = self.sqlite_store.table("study_books")
            # 构造并发重复冲突：只在 create_book 检查 sha 时返回空，入库前返回已有行
            call_count = {"n": 0}

            class _ConflictTable:
                def all(self):
                    call_count["n"] += 1
                    if call_count["n"] == 1:
                        return []
                    return [{"id": "existing", "file_sha256": created["file_sha256"], "title": "山居笔记"}]

            def _table_router(name):
                if name == "study_books":
                    return _ConflictTable()
                return books_table_real

            table_mock.side_effect = _table_router
            with self.assertRaises(DuplicateBookError):
                self.study_store.create_book(str(self.books_dir), epub_bytes, "dup.epub")
            # 目录中除第一个 book_id 外不应有残留的 .text 目录
            remaining_text_dirs = [p.name for p in self.books_dir.glob("*.text")]
            self.assertEqual(remaining_text_dirs, [f"{book_id}.text"])

        # 删除书籍同步清理 .text 目录
        self.study_store.delete_book(str(self.books_dir), book_id)
        self.assertFalse(text_dir.exists())

    def test_companion_routes_auth_csrf_validation_upstream_and_offline(self):
        anon_client = self.app.test_client()
        self.assertEqual(anon_client.get("/api/study/books/abc/companion/thread").status_code, 302)
        self.assertEqual(
            anon_client.get("/api/study/books/abc/companion/thread", headers={"Accept": "application/json"}).status_code,
            401,
        )
        self.assertEqual(anon_client.post("/api/study/books/abc/companion/chat", json={"message": "hi"}).status_code, 401)
        self.assertEqual(anon_client.post("/api/study/books/abc/companion/reset", json={}).status_code, 401)

        client, csrf_token = self._login_client()

        # CSRF 校验
        for path in ("/api/study/books/abc/companion/chat", "/api/study/books/abc/companion/reset"):
            self.assertEqual(client.post(path, json={"message": "hi"}).status_code, 403)
            self.assertEqual(
                client.post(path, json={"message": "hi"}, headers={"X-CSRF-Token": "wrong"}).status_code,
                403,
            )

        # 不存在书籍 404
        self.assertEqual(client.get("/api/study/books/missing/companion/thread").status_code, 404)
        self.assertEqual(
            client.post("/api/study/books/missing/companion/chat", json={"message": "hi"}, headers={"X-CSRF-Token": csrf_token}).status_code,
            404,
        )
        self.assertEqual(
            client.post("/api/study/books/missing/companion/reset", json={}, headers={"X-CSRF-Token": csrf_token}).status_code,
            404,
        )

        # 上传测试书并删掉 .text 验证路由懒生成
        up = self._upload_sample(client, csrf_token)
        self.assertEqual(up.status_code, 201)
        book = up.get_json()["book"]
        book_id = book["id"]
        text_dir = Path(book_text_dir(str(self.books_dir), book_id))
        shutil.rmtree(text_dir)

        # 参数校验
        bad_empty = client.post(
            f"/api/study/books/{book_id}/companion/chat",
            json={"message": "   ", "quotes": []},
            headers={"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(bad_empty.status_code, 400)

        bad_len = client.post(
            f"/api/study/books/{book_id}/companion/chat",
            json={"message": "x" * 4001},
            headers={"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(bad_len.status_code, 400)

        # 正常透传 GET /companion/thread（含 warmup=1 与 job_id，且触发老书 .text 懒生成）
        captured_requests = []

        def _fake_urlopen(req, timeout=10):
            captured_requests.append({
                "url": req.full_url,
                "method": req.get_method(),
                "body": json.loads(req.data.decode("utf-8")) if req.data else None,
                "timeout": timeout,
            })
            if "/companion/thread" in req.full_url:
                return _FakeHttpResponse({
                    "status": "success",
                    "book_id": book_id,
                    "messages": [{"role": "assistant", "content": "已就绪"}],
                    "session_id": "sess-1",
                    "session_active": True,
                })
            if "/companion/chat" in req.full_url:
                return _FakeHttpResponse({
                    "status": "accepted",
                    "job_id": "job-42",
                    "stream_token": "tok-42",
                    "session_id": "sess-1",
                    "pending": True,
                })
            if "/companion/reset" in req.full_url:
                return _FakeHttpResponse({"status": "success", "reset": True})
            raise AssertionError(f"Unexpected URL: {req.full_url}")

        with patch("app.routes.urllib.request.urlopen", side_effect=_fake_urlopen):
            thread_resp = client.get(f"/api/study/books/{book_id}/companion/thread?warmup=1&job_id=j9")
            self.assertEqual(thread_resp.status_code, 200)
            self.assertEqual(thread_resp.headers.get("Cache-Control"), "private, no-store")
            thread_json = thread_resp.get_json()
            self.assertTrue(thread_json["text_ready"])
            self.assertTrue(thread_json["session_active"])
            self.assertTrue((text_dir / "INDEX.md").is_file())
            self.assertIn("warmup=1", captured_requests[-1]["url"])
            self.assertIn("job_id=j9", captured_requests[-1]["url"])

            # POST /companion/chat 校验透传 payload（含 book.text_dir, quotes<=6, current_chapter, async:true）
            quotes = [
                {"text": f"摘句 {i}", "chapter_title": "先验感性论", "spine_index": 1, "block_index": i}
                for i in range(8)
            ]
            chat_resp = client.post(
                f"/api/study/books/{book_id}/companion/chat",
                json={
                    "message": "空间为何是先天直观形式？",
                    "quotes": quotes,
                    "current_chapter": {"spine_index": 1, "chapter_title": "先验感性论"},
                },
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(chat_resp.status_code, 200)
            self.assertEqual(chat_resp.get_json()["job_id"], "job-42")
            forwarded = captured_requests[-1]["body"]
            self.assertTrue(forwarded["async"])
            self.assertEqual(forwarded["book"]["id"], book_id)
            self.assertEqual(forwarded["book"]["text_dir"], os.path.abspath(str(text_dir)))
            self.assertEqual(forwarded["book"]["index_path"], os.path.abspath(str(text_dir / "INDEX.md")))
            self.assertIn("先验感性论", forwarded["book"]["toc_preview"])
            self.assertEqual(len(forwarded["quotes"]), 6)
            self.assertEqual(forwarded["current_chapter"], {"spine_index": 1, "chapter_title": "先验感性论"})

            # POST /companion/reset
            reset_resp = client.post(
                f"/api/study/books/{book_id}/companion/reset",
                json={},
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(reset_resp.status_code, 200)
            self.assertTrue(reset_resp.get_json()["reset"])
            self.assertEqual(captured_requests[-1]["body"], {"book_id": book_id})

        # 上游离线优雅降级
        with patch("app.routes.urllib.request.urlopen", side_effect=urllib.error.URLError("connection refused")):
            off_thread = client.get(f"/api/study/books/{book_id}/companion/thread")
            self.assertEqual(off_thread.status_code, 200)
            off_json = off_thread.get_json()
            self.assertTrue(off_json["upstream_offline"])
            self.assertTrue(off_json["text_ready"])
            self.assertEqual(off_json["messages"], [])
            self.assertFalse(off_json["session_active"])

            off_chat = client.post(
                f"/api/study/books/{book_id}/companion/chat",
                json={"message": "测试离线"},
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(off_chat.status_code, 502)

            off_reset = client.post(
                f"/api/study/books/{book_id}/companion/reset",
                json={},
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(off_reset.status_code, 502)

    def test_study_reader_ssr_contains_companion_b_and_no_quick_prompt_buttons(self):
        client, csrf_token = self._login_client()
        up = self._upload_sample(client, csrf_token)
        self.assertEqual(up.status_code, 201)
        book_id = up.get_json()["book"]["id"]

        resp = client.get(f"/study/read/{book_id}")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)

        for marker in (
            'id="zhipiToggleBtn"',
            'id="companionToggleBtn"',
            'id="companionAside"',
            'id="companionResizeHandle"',
            'id="companionInput"',
            'id="readerSelectionPop"',
            'id="zhipiSvgLayer"',
            'id="zhipiHitLayer"',
            'id="zhipiPopoverHost"',
            'id="drawerTabZhipi"',
            'study.css?v=20261212-atlas5',
            'study_sketch.js?v=20261212-atlas5',
            'study_atlas.js?v=20261212-atlas5',
            'study_reader.js?v=20261212-atlas5',
            'id="epubContent"',
            'id="sheetBookmarkBtn"',
            'id="earTocBtn"',
            'id="earBmBtn"',
            'id="earRefBtn"',
            '参考索引',
            '"shelf_books"',
            'id="readerDeskTools"',
            'id="deskToolsToggleBtn"',
            'id="typeblockBtn"',
            'id="hourglassPill"',
        ):
            self.assertIn(marker, html)

        # 确认右下案几工具组默认处于收起态，避免常驻遮挡书页
        self.assertIn('class="reader-desk-tools is-collapsed"', html)

        # 确认「朱批」与「对谈」按钮位于吸顶的顶部书眉栏内
        topbar_start = html.find('<header class="reader-topbar">')
        topbar_end = html.find("</header>", topbar_start)
        topbar_html = html[topbar_start:topbar_end]
        self.assertIn('id="zhipiToggleBtn"', topbar_html)
        self.assertIn('id="companionToggleBtn"', topbar_html)

        # 确认书架页包含参考书字段、直白文案与最新缓存版本号
        shelf_resp = client.get("/study")
        self.assertEqual(shelf_resp.status_code, 200)
        shelf_html = shelf_resp.get_data(as_text=True)
        self.assertIn('id="editBookRefList"', shelf_html)
        self.assertIn('参考书（选填，最多 2 本）', shelf_html)
        self.assertIn('编辑书籍信息', shelf_html)
        self.assertIn('保存修改', shelf_html)
        self.assertNotIn('保存修润', shelf_html)
        self.assertIn('study.css?v=20261209-zhipi6', shelf_html)
        self.assertIn('study_shelf.js?v=20261209-zhipi6', shelf_html)

        # 确认无书签/无参考书时耳签角标默认隐藏，且抽屉标签与耳签已替换为直白文案
        self.assertIn('id="earBmCount" hidden', html)
        self.assertIn('id="earRefCount" hidden', html)
        self.assertIn('id="drawerTabToc" type="button">目录</button>', html)
        self.assertIn('id="drawerTabBm" type="button">书签</button>', html)
        self.assertIn('id="drawerTabZhipi" type="button">参考索引</button>', html)
        for obsolete in ("夹签", "卷目目录", "朱批词库", ">本书书签</button>"):
            self.assertNotIn(obsolete, html)

        # 确认不包含任何预设快捷提问模板按钮，且已清理多余的头部标识与按钮
        aside_start = html.find('id="companionAside"')
        aside_end = html.find("</aside>", aside_start)
        aside_html = html[aside_start:aside_end]
        for forbidden in (
            "quick-prompt",
            "帮我总结",
            "解释这段",
            "核心观点",
            "提炼主旨",
            "neon-high",
            'id="companionResetBtn"',
            'id="companionCloseBtn"',
        ):
            self.assertNotIn(forbidden, aside_html)

        # 确认 CSS 与 JS 包含逻辑页分隔尺与折叠屏双栏适配关键特征
        static_root = Path(__file__).resolve().parents[1] / "static"
        study_css = (static_root / "css" / "study.css").read_text(encoding="utf-8")
        self.assertIn(".zhipi-page-divider", study_css)
        self.assertIn("(min-width: 641px) and (max-width: 1040px)", study_css)
        self.assertIn("horizontal-viewport-segments: 2", study_css)
        self.assertIn("--companion-vp-height", study_css)

        study_reader_js = (static_root / "js" / "study_reader.js").read_text(encoding="utf-8")
        self.assertIn("renderLogicalPageDividers", study_reader_js)
        self.assertIn("updateLogicalPageDividerStates", study_reader_js)
        self.assertIn("isFoldSplitViewport", study_reader_js)
        self.assertIn("syncCompanionVisualViewport", study_reader_js)
        self.assertIn("positionSelectionPop", study_reader_js)
        self.assertIn("saveReferenceBookIds", study_reader_js)
        self.assertIn("updateRefEarBadge", study_reader_js)

    def test_study_reader_reference_index_boot_and_patch(self):
        client, csrf_token = self._login_client()
        up1 = self._upload_sample(client, csrf_token)
        self.assertEqual(up1.status_code, 201)
        book_id = up1.get_json()["book"]["id"]

        up2 = self._upload_sample(client, csrf_token, payload=make_epub2_bytes(), filename="ref.epub")
        self.assertEqual(up2.status_code, 201)
        ref_book = up2.get_json()["book"]
        ref_id = ref_book["id"]

        # 阅读页 boot JSON 中的 shelf_books 应仅包含其他书，不含当前书
        resp = client.get(f"/study/read/{book_id}")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        boot_marker = '<script id="study-reader-boot" type="application/json">'
        start = html.find(boot_marker) + len(boot_marker)
        end = html.find("</script>", start)
        boot_data = json.loads(html[start:end])
        self.assertEqual(
            boot_data["shelf_books"],
            [{"id": ref_id, "title": ref_book["title"], "author": ref_book.get("author") or ""}],
        )

        # 仅局部更新 reference_book_ids 并验证 SSR 角标更新
        patch_resp = client.patch(
            f"/api/study/books/{book_id}",
            json={"reference_book_ids": [ref_id]},
            headers={"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(patch_resp.status_code, 200)
        updated = patch_resp.get_json()["book"]
        self.assertEqual(updated["reference_book_ids"], [ref_id])
        self.assertEqual(len(updated["reference_books"]), 1)
        self.assertEqual(updated["reference_books"][0]["id"], ref_id)

        resp2 = client.get(f"/study/read/{book_id}")
        self.assertEqual(resp2.status_code, 200)
        html2 = resp2.get_data(as_text=True)
        self.assertIn('<span class="ear-count-dot" id="earRefCount">1</span>', html2)


if __name__ == "__main__":
    unittest.main()
