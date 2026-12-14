"""书房双书精读引擎 v5（Study Atlas Schema v5 + v2 兼容 + 苏格拉底伴读透传 + SSR 零侵入）单元测试。"""

import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import create_app
from app.auth import ADMIN_SESSION_KEY, CSRF_SESSION_KEY
import app.routes as routes_module
from app import study_atlas
from app.sqlite_store import SQLiteStore
from app.study_store import StudyStore
from tests.test_study_companion import _FakeHttpResponse, make_companion_epub_bytes


class StudyAtlasTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.books_dir = self.root / "books"
        self.books_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "atlas_test.sqlite3"

        self.sqlite_store = SQLiteStore(self.db_path)
        self.study_store = StudyStore(self.sqlite_store)

        self.app = create_app()
        self.app.config.update(
            TESTING=True,
            BLOG_BOOKS_DIR=str(self.books_dir),
            BLOG_BOOK_MAX_BYTES=5 * 1024 * 1024,
            STUDY_COMPANION_UPSTREAM="http://127.0.0.1:18906",
        )

        self.original_study_store = routes_module.study_store
        routes_module.study_store = self.study_store
        self.client = self.app.test_client()

    def tearDown(self):
        routes_module.study_store = self.original_study_store
        self.tmpdir.cleanup()

    def _login(self):
        with self.client.session_transaction() as sess:
            sess[ADMIN_SESSION_KEY] = True
            sess[CSRF_SESSION_KEY] = "atlas-test-csrf"

    def _create_sample_book(self):
        resp = self.client.post(
            "/api/study/books",
            data={"file": (io.BytesIO(make_companion_epub_bytes()), "kant_sample.epub")},
            headers={"X-CSRF-Token": "atlas-test-csrf"},
            content_type="multipart/form-data",
        )
        self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))
        return resp.get_json()["book"]

    def test_atlas_loader_absent_and_v2_backward_compatible(self):
        bdir = str(self.books_dir)
        self.assertFalse(study_atlas.has_book_atlas(bdir, "demo01"))
        self.assertIsNone(study_atlas.load_book_atlas_overview(bdir, "demo01"))
        self.assertIsNone(study_atlas.load_chapter_atlas(bdir, "demo01", 11))

        atlas_dir = os.path.join(bdir, "demo01.text", "atlas")
        chap_dir = os.path.join(atlas_dir, "chapters")
        os.makedirs(chap_dir, exist_ok=True)

        with open(os.path.join(atlas_dir, "book_overview.json"), "w", encoding="utf-8") as f:
            json.dump(
                {"schema_version": 2, "book_id": "demo01", "chapters": [{"spine_index": 11, "title": "第三章"}]},
                f,
                ensure_ascii=False,
            )
        with open(os.path.join(chap_dir, "11.json"), "w", encoding="utf-8") as f:
            json.dump(
                {"schema_version": 2, "spine_index": 11, "chapter_title": "第三章", "passage_groups": [], "concepts": []},
                f,
                ensure_ascii=False,
            )

        self.assertTrue(study_atlas.has_book_atlas(bdir, "demo01"))
        ov = study_atlas.load_book_atlas_overview(bdir, "demo01")
        self.assertIsNotNone(ov)
        self.assertEqual(ov["schema_version"], 2)
        self.assertEqual(ov["available_spines"], [11])
        ch = study_atlas.load_chapter_atlas(bdir, "demo01", 11)
        self.assertEqual(ch["chapter_title"], "第三章")
        self.assertEqual(ch["passage_groups"], [])
        self.assertIsNone(study_atlas.load_chapter_atlas(bdir, "demo01", -1))
        self.assertIsNone(study_atlas.load_chapter_atlas(bdir, "demo01", True))
        self.assertIsNone(study_atlas.load_chapter_atlas(bdir, "demo01", 99))

    def test_atlas_v5_dual_book_modes_slice_blocks_and_merge_spines(self):
        bdir = str(self.books_dir)

        # 1. 陈嘉映读本模式（slice_blocks）
        chen_atlas = os.path.join(bdir, "e731d70a48c1.text", "atlas")
        os.makedirs(os.path.join(chen_atlas, "chapters"), exist_ok=True)
        with open(os.path.join(chen_atlas, "book_overview.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "schema_version": 5,
                    "book_id": "e731d70a48c1",
                    "render_mode": "slice_blocks",
                    "chapters": [{"spine_index": 18, "title": "第三章 时间性", "unit_count": 2}],
                },
                f,
                ensure_ascii=False,
            )
        with open(os.path.join(chen_atlas, "chapters", "18.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "schema_version": 5,
                    "book_id": "e731d70a48c1",
                    "spine_index": 18,
                    "chapter_title": "第三章 时间性之为操心的存在论意义",
                    "section_range": "§61–§66",
                    "epub_duplicate_notice": {
                        "valid_block_end": 60,
                        "duplicate_block_start": 61,
                        "duplicate_block_end": 200,
                        "message": "合卷重印提示",
                        "redirect_spines": [{"spine_index": 19, "label": "前往第四章"}],
                    },
                    "logical_units": [
                        {"id": "u_18_1", "index": 1, "sec_range": "§61–§63", "block_start": 0, "block_end": 28, "core_question": "Q1?"},
                        {"id": "u_18_2", "index": 2, "sec_range": "§64–§66", "block_start": 29, "block_end": 60, "core_question": "Q2?"},
                    ],
                },
                f,
                ensure_ascii=False,
            )

        chen_ov = study_atlas.load_book_atlas_overview(bdir, "e731d70a48c1")
        self.assertEqual(chen_ov["schema_version"], 5)
        self.assertEqual(chen_ov["render_mode"], "slice_blocks")
        self.assertEqual(chen_ov["available_spines"], [18])

        chen_ch = study_atlas.load_chapter_atlas(bdir, "e731d70a48c1", 18)
        self.assertEqual(chen_ch["schema_version"], 5)
        self.assertEqual(chen_ch["render_mode"], "slice_blocks")
        self.assertEqual(chen_ch["unit_spines"], [18])
        self.assertEqual(chen_ch["primary_spine"], 18)
        self.assertEqual(len(chen_ch["logical_units"]), 2)
        self.assertEqual(chen_ch["epub_duplicate_notice"]["valid_block_end"], 60)

        # 2. 海德格尔原本模式（merge_spines，含三位数 spine 103 与双卷投影 [25, 26]）
        bt_atlas = os.path.join(bdir, "1bf3f19c9bf6.text", "atlas")
        os.makedirs(os.path.join(bt_atlas, "chapters"), exist_ok=True)
        with open(os.path.join(bt_atlas, "book_overview.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "schema_version": 5,
                    "book_id": "1bf3f19c9bf6",
                    "render_mode": "merge_spines",
                    "chapters": [{"spine_index": 23, "spine_range": [23, 34], "title": "第三章"}],
                },
                f,
                ensure_ascii=False,
            )
        for sp in (25, 26, 103):
            u_spines = [25, 26] if sp in (25, 26) else [102, 103]
            with open(os.path.join(bt_atlas, "chapters", f"{sp:02d}.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "schema_version": 5,
                        "book_id": "1bf3f19c9bf6",
                        "render_mode": "merge_spines",
                        "spine_index": sp,
                        "primary_spine": u_spines[0],
                        "unit_spines": u_spines,
                        "ext_bt_heading": "① 本单元原著金句精解",
                        "active_unit_id": "u_test",
                        "logical_units": [
                            {
                                "id": "u_test",
                                "index": 1,
                                "sec_range": "§15–§16",
                                "title": "从一把锤子开始",
                                "original_spines": u_spines,
                                "core_question": "锤子之问？",
                            }
                        ],
                    },
                    f,
                    ensure_ascii=False,
                )

        bt_ov = study_atlas.load_book_atlas_overview(bdir, "1bf3f19c9bf6")
        self.assertEqual(bt_ov["render_mode"], "merge_spines")
        self.assertEqual(bt_ov["available_spines"], [25, 26, 103])

        bt_26 = study_atlas.load_chapter_atlas(bdir, "1bf3f19c9bf6", 26)
        self.assertEqual(bt_26["render_mode"], "merge_spines")
        self.assertEqual(bt_26["unit_spines"], [25, 26])
        self.assertEqual(bt_26["primary_spine"], 25)
        self.assertEqual(bt_26["ext_bt_heading"], "① 本单元原著金句精解")

        bt_103 = study_atlas.load_chapter_atlas(bdir, "1bf3f19c9bf6", 103)
        self.assertIsNotNone(bt_103)
        self.assertEqual(bt_103["primary_spine"], 102)
        self.assertEqual(bt_103["unit_spines"], [102, 103])

    def test_sanitize_atlas_unit_context(self):
        self.assertIsNone(study_atlas.sanitize_atlas_unit_context(None))
        self.assertIsNone(study_atlas.sanitize_atlas_unit_context({}))
        with self.assertRaises(ValueError):
            study_atlas.sanitize_atlas_unit_context("not-a-dict")
        with self.assertRaises(ValueError):
            study_atlas.sanitize_atlas_unit_context(["bad"])

        cleaned = study_atlas.sanitize_atlas_unit_context(
            {
                "mode": "DIRECT",
                "unit_id": "u_11_2",
                "unit_index": 2,
                "unit_total": 5,
                "chapter_title": "第三章 世界之为世界",
                "sec_range": "§15–§16",
                "unit_title": "从一把锤子开始",
                "prev_answer": "世界不是杂物清单。",
                "core_question": "不用锤子能懂锤子吗？",
                "socratic_guide": {
                    "focus_angle": "动手先于静观",
                    "common_intuitions": ["物理参数就够了", "", "   "],
                    "nudge_questions": ["钉钉子时你盯着锤子吗？", "锤头松了呢？"],
                    "do_not_spoil": "别提前剧透意蕴和笛卡尔",
                },
            }
        )
        self.assertEqual(cleaned["mode"], "direct")
        self.assertEqual(cleaned["unit_index"], 2)
        self.assertEqual(cleaned["unit_total"], 5)
        self.assertEqual(cleaned["socratic_guide"]["common_intuitions"], ["物理参数就够了"])
        self.assertEqual(len(cleaned["socratic_guide"]["nudge_questions"]), 2)

    def test_atlas_api_requires_login(self):
        r1 = self.client.get("/api/study/books/e731d70a48c1/atlas")
        self.assertIn(r1.status_code, (302, 401))
        r2 = self.client.get("/api/study/books/e731d70a48c1/atlas/11")
        self.assertIn(r2.status_code, (302, 401))

    def test_atlas_api_companion_context_passthrough_and_ssr_v5(self):
        self._login()

        r404 = self.client.get("/api/study/books/nonexistent_book_xyz/atlas")
        self.assertEqual(r404.status_code, 404)

        book = self._create_sample_book()
        bid = book["id"]

        # 无 Atlas 资产时零侵入返回 available=False
        r_none = self.client.get(f"/api/study/books/{bid}/atlas")
        self.assertEqual(r_none.status_code, 200)
        self.assertEqual(r_none.get_json()["available"], False)

        r_ch_none = self.client.get(f"/api/study/books/{bid}/atlas/1")
        self.assertEqual(r_ch_none.status_code, 200)
        self.assertEqual(r_ch_none.get_json()["available"], False)

        # 写入 v5 atlas 资产，立即秒返 available=True
        chap_dir = os.path.join(str(self.books_dir), f"{bid}.text", "atlas", "chapters")
        os.makedirs(chap_dir, exist_ok=True)
        with open(os.path.join(str(self.books_dir), f"{bid}.text", "atlas", "book_overview.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "schema_version": 5,
                    "book_id": bid,
                    "render_mode": "slice_blocks",
                    "chapters": [{"spine_index": 1, "title": "先验感性论", "unit_count": 1}],
                },
                f,
                ensure_ascii=False,
            )
        with open(os.path.join(chap_dir, "01.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "schema_version": 5,
                    "book_id": bid,
                    "render_mode": "slice_blocks",
                    "spine_index": 1,
                    "chapter_title": "先验感性论",
                    "logical_units": [
                        {
                            "id": "u_01_1",
                            "index": 1,
                            "sec_range": "§1",
                            "title": "空间与直观",
                            "block_start": 0,
                            "block_end": 2,
                            "core_question": "空间是经验概念吗？",
                        }
                    ],
                },
                f,
                ensure_ascii=False,
            )

        r_ok = self.client.get(f"/api/study/books/{bid}/atlas")
        self.assertEqual(r_ok.status_code, 200)
        self.assertEqual(r_ok.headers.get("Cache-Control"), "private, no-store")
        self.assertTrue(r_ok.get_json()["available"])
        self.assertEqual(r_ok.get_json()["overview"]["schema_version"], 5)
        self.assertEqual(r_ok.get_json()["overview"]["available_spines"], [1])

        r_ch = self.client.get(f"/api/study/books/{bid}/atlas/1")
        self.assertEqual(r_ch.status_code, 200)
        self.assertTrue(r_ch.get_json()["available"])
        self.assertEqual(r_ch.get_json()["chapter"]["render_mode"], "slice_blocks")
        self.assertEqual(len(r_ch.get_json()["chapter"]["logical_units"]), 1)

        # 验证 /companion/chat 的 atlas_unit_context 校验、透传与零污染
        bad_ctx = self.client.post(
            f"/api/study/books/{bid}/companion/chat",
            json={"message": "你好", "atlas_unit_context": "invalid-string"},
            headers={"X-CSRF-Token": "atlas-test-csrf"},
        )
        self.assertEqual(bad_ctx.status_code, 400)

        captured_bodies = []

        def _fake_urlopen(req, timeout=120):
            captured_bodies.append(json.loads(req.data.decode("utf-8")))
            return _FakeHttpResponse({"status": "accepted", "job_id": "j-v5", "stream_token": "t-v5", "pending": True})

        with patch("app.routes.urllib.request.urlopen", side_effect=_fake_urlopen):
            # 1) 不传 atlas_unit_context 时（如《呼啸山庄》），上游请求体完全不含该键
            r_plain = self.client.post(
                f"/api/study/books/{bid}/companion/chat",
                json={"message": "普通提问"},
                headers={"X-CSRF-Token": "atlas-test-csrf"},
            )
            self.assertEqual(r_plain.status_code, 200)
            self.assertNotIn("atlas_unit_context", captured_bodies[-1])
            self.assertEqual(captured_bodies[-1]["message"], "普通提问")

            # 2) 传入 atlas_unit_context 时清洗后静默透传，且绝不篡改用户 message 原文
            r_soc = self.client.post(
                f"/api/study/books/{bid}/companion/chat",
                json={
                    "message": "我觉得物理博士不算真懂锤子",
                    "atlas_unit_context": {
                        "mode": "socratic",
                        "unit_id": "u_11_2",
                        "unit_index": 2,
                        "unit_total": 5,
                        "chapter_title": "第三章 世界之为世界",
                        "sec_range": "§15–§16",
                        "unit_title": "从一把锤子开始",
                        "prev_answer": "世界不是杂物清单",
                        "core_question": "不用锤子算懂锤子吗？",
                        "socratic_guide": {
                            "focus_angle": "顺手隐身与故障现形",
                            "nudge_questions": ["抡锤子时你盯着锤子看吗？"],
                            "do_not_spoil": "不剧透意蕴",
                        },
                    },
                },
                headers={"X-CSRF-Token": "atlas-test-csrf"},
            )
            self.assertEqual(r_soc.status_code, 200)
            fwd = captured_bodies[-1]
            self.assertEqual(fwd["message"], "我觉得物理博士不算真懂锤子")
            self.assertIn("atlas_unit_context", fwd)
            self.assertEqual(fwd["atlas_unit_context"]["mode"], "socratic")
            self.assertEqual(fwd["atlas_unit_context"]["sec_range"], "§15–§16")
            self.assertEqual(fwd["atlas_unit_context"]["socratic_guide"]["do_not_spoil"], "不剧透意蕴")

        # SSR v5 渲染锚点与默认 hidden 零侵入校验
        r_ssr = self.client.get(f"/study/read/{bid}")
        self.assertEqual(r_ssr.status_code, 200)
        html = r_ssr.get_data(as_text=True)
        for v5_anchor in (
            'id="earAtlasBtn"',
            'id="drawerTabAtlas"',
            'id="atlasStickyQuestionBar"',
            'id="atlasPreludeGate"',
            'id="atlasRecapGate"',
            'id="atlasDuplicateNotice"',
            'id="atlasUnitPager"',
            'id="atlasCompanionBar"',
            'id="atlasModalBackdrop"',
            "study_atlas.js?v=20261214-atlas6",
        ):
            self.assertIn(v5_anchor, html)
        for removed_v1 in ('id="atlasSkimBtn"', 'id="atlasAsidePanel"'):
            self.assertNotIn(removed_v1, html)


if __name__ == "__main__":
    unittest.main()
