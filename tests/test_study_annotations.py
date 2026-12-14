import io
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

from app import create_app
from app.auth import ADMIN_SESSION_KEY, CSRF_SESSION_KEY
import app.routes as routes_module
from app.sqlite_store import SQLiteStore
from app.study_annotations import (
    build_logical_pages_from_html,
    chunk_chapter_blocks,
    extract_chapter_blocks,
    load_chapter_annotations_cache,
    normalize_term_key,
    parse_annotator_json,
    retrieve_reference_excerpts,
    sanitize_annotation_marks,
    save_chapter_annotations_cache,
)
from app.study_epub import render_epub_chapter
from app.study_store import (
    BookNotFoundError,
    StudyStore,
    book_text_dir,
)
from tests.test_study_epub import JPG_BYTES, build_epub_bytes


def _make_reader_epub_bytes():
    """构造陈嘉映读本风格测试 EPUB（含图片空块、嵌套 blockquote、哲学术语与长句）。"""
    container_xml = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>"""

    opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="BookId">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>存在与时间读本</dc:title>
    <dc:creator>陈嘉映</dc:creator>
    <dc:language>zh-CN</dc:language>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="cover-img" href="Images/cover.jpg" media-type="image/jpeg"/>
    <item id="cover" href="Text/cover.xhtml" media-type="application/xhtml+xml"/>
    <item id="ch1" href="Text/ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="ch2" href="Text/ch2.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx">
    <itemref idref="cover"/>
    <itemref idref="ch1"/>
    <itemref idref="ch2"/>
  </spine>
</package>"""

    ncx = """<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap>
    <navPoint id="n1" playOrder="1"><navLabel><text>扉页</text></navLabel><content src="Text/cover.xhtml"/></navPoint>
    <navPoint id="n2" playOrder="2"><navLabel><text>第十四节 世界之为世界</text></navLabel><content src="Text/ch1.xhtml"/></navPoint>
    <navPoint id="n3" playOrder="3"><navLabel><text>第十五节 用具与上手状态</text></navLabel><content src="Text/ch2.xhtml"/></navPoint>
  </navMap>
</ncx>"""

    cover_xhtml = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>扉页</title></head>
<body><img src="../Images/cover.jpg" alt="封面"/></body></html>"""

    ch1_xhtml = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>第十四节</title></head>
<body>
  <img src="../Images/cover.jpg" alt="题图"/>
  <h1>第十四节 &amp; 世界之为世界</h1>
  <p>在日常谈论中，“世界”常常被理解成存在者层次上的全部现成事物的总和。</p>
  <blockquote><p>海德格尔区分了存在者层次与存在论生存论上的先验结构。</p></blockquote>
  <p>此在总是已经在其世界之中寓于上手事物而活动着。</p>
  <p>先于存在论的实际生存上的含义决定了一切范畴式追问的起点。</p>
</body></html>"""

    ch2_xhtml = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>第十五节</title></head>
<body>
  <h2>用具与上手状态</h2>
  <p>锤子在敲打中揭示出自身的上手状态，而非单纯的现成物属性。</p>
</body></html>"""

    return build_epub_bytes({
        "mimetype": "application/epub+zip",
        "META-INF/container.xml": container_xml,
        "OEBPS/content.opf": opf,
        "OEBPS/toc.ncx": ncx,
        "OEBPS/Images/cover.jpg": JPG_BYTES,
        "OEBPS/Text/cover.xhtml": cover_xhtml,
        "OEBPS/Text/ch1.xhtml": ch1_xhtml,
        "OEBPS/Text/ch2.xhtml": ch2_xhtml,
    })


def _make_original_epub_bytes(title="存在与时间", author="海德格尔", extra_tag=""):
    """构造对照原著 EPUB（供关联原著检索与引用路径测试）。"""
    container_xml = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>"""

    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="OrigBook">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>{title}</dc:title>
    <dc:creator>{author}</dc:creator>
    <dc:language>zh-CN</dc:language>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="sec1" href="Text/sec1.xhtml" media-type="application/xhtml+xml"/>
    <item id="sec2" href="Text/sec2.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx">
    <itemref idref="sec1"/>
    <itemref idref="sec2"/>
  </spine>
</package>"""

    ncx = """<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap>
    <navPoint id="s1" playOrder="1"><navLabel><text>导论 存在问题的重提</text></navLabel><content src="Text/sec1.xhtml"/></navPoint>
    <navPoint id="s2" playOrder="2"><navLabel><text>第十四节 一般世界之为世界的观念</text></navLabel><content src="Text/sec2.xhtml"/></navPoint>
  </navMap>
</ncx>"""

    sec1_xhtml = f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>导论</title></head>
<body>
  <h1>导论 存在问题的重提 {extra_tag}</h1>
  <p>人们早已把存在问题遗忘在习以为常的成见之中。</p>
</body></html>"""

    sec2_xhtml = f"""<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>第十四节</title></head>
<body>
  <h1>第十四节 一般世界之为世界的观念</h1>
  <p>世界作为存在者层次上的概念，指能够现成存在于世界之内的存在者的总体。</p>
  <p>世界性本身乃是一个存在论生存论上的概念，属于此在的在世结构之中。{extra_tag}</p>
</body></html>"""

    return build_epub_bytes({
        "mimetype": "application/epub+zip",
        "META-INF/container.xml": container_xml,
        "OEBPS/content.opf": opf,
        "OEBPS/toc.ncx": ncx,
        "OEBPS/Text/sec1.xhtml": sec1_xhtml,
        "OEBPS/Text/sec2.xhtml": sec2_xhtml,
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


class StudyAnnotationsTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.db_path = self.root / "annotations_test.sqlite3"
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

    def _login_client(self, csrf_token="zhipi-csrf-token"):
        client = self.app.test_client()
        with client.session_transaction() as sess:
            sess[ADMIN_SESSION_KEY] = True
            sess[CSRF_SESSION_KEY] = csrf_token
        return client, csrf_token

    def _upload_book(self, client, csrf_token, epub_bytes, filename):
        return client.post(
            "/api/study/books",
            data={"file": (io.BytesIO(epub_bytes), filename)},
            headers={"X-CSRF-Token": csrf_token},
            content_type="multipart/form-data",
        )

    def test_known_terms_add_dedup_limit_remove_and_delete_cleanup(self):
        book = self.study_store.create_book(
            str(self.books_dir),
            _make_reader_epub_bytes(),
            "读本.epub",
        )
        book_id = book["id"]
        self.assertEqual(book["known_terms"], [])
        self.assertEqual(book["reference_book_ids"], [])
        self.assertEqual(book["reference_books"], [])

        # 兼容历史旧记录（缺失新字段）
        row = self.sqlite_store.table("study_books").get(lambda r: r.get("id") == book_id)
        self.sqlite_store.table("study_books").update(
            {"known_terms": None, "reference_book_ids": None},
            doc_ids=[row.doc_id],
        )
        legacy = self.study_store.get_book(book_id)
        self.assertEqual(legacy["known_terms"], [])
        self.assertEqual(legacy["reference_book_ids"], [])
        self.assertEqual(legacy["reference_books"], [])

        # 新增与规范化去重
        terms = self.study_store.add_known_term(book_id, "  存在者层次 ")
        self.assertEqual(terms, ["存在者层次"])
        terms = self.study_store.add_known_term(book_id, "“存在 者层次”")
        self.assertEqual(terms, ["存在者层次"])
        terms = self.study_store.add_known_term(book_id, "此在")
        self.assertEqual(terms, ["存在者层次", "此在"])

        # 非法输入拦截
        with self.assertRaises(ValueError):
            self.study_store.add_known_term(book_id, "   ")
        with self.assertRaises(ValueError):
            self.study_store.add_known_term(book_id, "“”")
        with self.assertRaises(ValueError):
            self.study_store.add_known_term(book_id, "字" * 41)
        with self.assertRaises(BookNotFoundError):
            self.study_store.add_known_term("missing-id", "此在")

        # 移除（精确与规范化）
        terms = self.study_store.remove_known_term(book_id, "「存在者层次」")
        self.assertEqual(terms, ["此在"])
        with self.assertRaises(BookNotFoundError):
            self.study_store.remove_known_term("missing-id", "此在")

        # 上限 300 条校验
        with self.sqlite_store.transaction():
            r = self.sqlite_store.table("study_books").get(lambda item: item.get("id") == book_id)
            self.sqlite_store.table("study_books").update(
                {"known_terms": [f"术语{i}" for i in range(300)]},
                doc_ids=[r.doc_id],
            )
        with self.assertRaises(ValueError) as ctx:
            self.study_store.add_known_term(book_id, "第301条")
        self.assertIn("300", str(ctx.exception))

        # 写入缓存文件并校验删书一并清理
        save_chapter_annotations_cache(
            str(self.books_dir),
            book_id,
            1,
            {"version": 1, "book_id": book_id, "spine_index": 1, "marks": []},
        )
        text_dir = Path(book_text_dir(str(self.books_dir), book_id))
        self.assertTrue((text_dir / "annotations" / "1.json").is_file())
        self.study_store.delete_book(str(self.books_dir), book_id)
        self.assertFalse(text_dir.exists())

    def test_reference_book_ids_validation_and_deleted_ref_cleanup(self):
        main_book = self.study_store.create_book(
            str(self.books_dir),
            _make_reader_epub_bytes(),
            "读本.epub",
        )
        ref1 = self.study_store.create_book(
            str(self.books_dir),
            _make_original_epub_bytes(title="存在与时间", author="海德格尔", extra_tag="ref1"),
            "ref1.epub",
        )
        ref2 = self.study_store.create_book(
            str(self.books_dir),
            _make_original_epub_bytes(title="形而上学导论", author="海德格尔", extra_tag="ref2"),
            "ref2.epub",
        )
        ref3 = self.study_store.create_book(
            str(self.books_dir),
            _make_original_epub_bytes(title="林中路", author="海德格尔", extra_tag="ref3"),
            "ref3.epub",
        )

        main_id = main_book["id"]

        # 禁止自关联
        with self.assertRaises(ValueError) as self_err:
            self.study_store.update_book(main_id, {"reference_book_ids": [main_id]})
        self.assertIn("自身", str(self_err.exception))

        # 超过 2 本报错
        with self.assertRaises(ValueError):
            self.study_store.update_book(
                main_id,
                {"reference_book_ids": [ref1["id"], ref2["id"], ref3["id"]]},
            )

        # 不存在 ID 报错
        with self.assertRaises(ValueError):
            self.study_store.update_book(main_id, {"reference_book_ids": ["nonexistent-book"]})

        # 非列表报错
        with self.assertRaises(ValueError):
            self.study_store.update_book(main_id, {"reference_book_ids": "bad-type"})

        # 合法设置（含重复项自动去重）
        updated = self.study_store.update_book(
            main_id,
            {"reference_book_ids": [ref1["id"], ref1["id"], ref2["id"]]},
        )
        self.assertEqual(updated["reference_book_ids"], [ref1["id"], ref2["id"]])
        self.assertEqual(
            updated["reference_books"],
            [
                {"id": ref1["id"], "title": "存在与时间", "author": "海德格尔"},
                {"id": ref2["id"], "title": "形而上学导论", "author": "海德格尔"},
            ],
        )

        # 删除其中一本关联原著后，get_book 和 get_dashboard 均优雅忽略失效 ID
        self.study_store.delete_book(str(self.books_dir), ref1["id"])
        fetched = self.study_store.get_book(main_id)
        self.assertEqual(fetched["reference_book_ids"], [ref2["id"]])
        self.assertEqual(
            fetched["reference_books"],
            [{"id": ref2["id"], "title": "形而上学导论", "author": "海德格尔"}],
        )

        dash = self.study_store.get_dashboard()
        dash_main = next(item for item in dash["books"] if item["id"] == main_id)
        self.assertEqual(dash_main["reference_book_ids"], [ref2["id"]])

        # 支持传入 None 清空
        cleared = self.study_store.update_book(main_id, {"reference_book_ids": None})
        self.assertEqual(cleared["reference_book_ids"], [])
        self.assertEqual(cleared["reference_books"], [])

    def test_extract_chapter_blocks_matches_dom_block_idx_and_chunking(self):
        epub_path = self.root / "reader.epub"
        epub_path.write_bytes(_make_reader_epub_bytes())

        rendered = render_epub_chapter(str(epub_path), 1, asset_url_builder=lambda p: p)
        dom_indices = [int(m.group(1)) for m in re.finditer(r'data-block-idx="(\d+)"', rendered["html"])]

        extracted = extract_chapter_blocks(str(epub_path), 1)
        self.assertEqual(extracted["spine_index"], 1)
        self.assertIn("世界之为世界", extracted["title"])

        # block_index 必须是 DOM data-block-idx 的精确子集（跳过了仅有 <img> 的 block 0）
        extracted_indices = [b["block_index"] for b in extracted["blocks"]]
        self.assertEqual(dom_indices[0], 0)
        self.assertEqual(extracted_indices, dom_indices[1:])
        self.assertEqual(extracted["blocks"][0]["text"], "第十四节 & 世界之为世界")
        self.assertIn("存在者层次与存在论生存论上的先验结构", extracted["blocks"][2]["text"])
        self.assertEqual(
            extracted["total_chars"],
            sum(len(b["text"]) for b in extracted["blocks"]),
        )

        # 空章节（纯图片封面页）返回空 blocks
        cover_extracted = extract_chapter_blocks(str(epub_path), 0)
        self.assertEqual(cover_extracted["blocks"], [])
        self.assertEqual(cover_extracted["total_chars"], 0)

        # 分块逻辑校验
        self.assertEqual(chunk_chapter_blocks([]), [])
        small_blocks = [{"block_index": 0, "text": "短段落" * 10}]
        self.assertEqual(chunk_chapter_blocks(small_blocks), [small_blocks])

        long_blocks = [
            {"block_index": 0, "text": "甲" * 1200},
            {"block_index": 1, "text": "乙" * 1200},
            {"block_index": 2, "text": "丙" * 2800},
            {"block_index": 3, "text": "丁" * 500},
        ]
        chunks = chunk_chapter_blocks(long_blocks, max_chars=2100, split_threshold=2600)
        self.assertEqual([ [b["block_index"] for b in c] for c in chunks ], [[0], [1], [2], [3]])

    def test_retrieve_reference_excerpts_finds_authentic_chapter_passages(self):
        ref_book = self.study_store.create_book(
            str(self.books_dir),
            _make_original_epub_bytes(title="存在与时间", author="海德格尔"),
            "orig.epub",
        )
        ref_text_dir = book_text_dir(str(self.books_dir), ref_book["id"])
        ref_books = [
            {
                "id": ref_book["id"],
                "title": "存在与时间",
                "author": "海德格尔",
                "text_dir": ref_text_dir,
            }
        ]
        blocks = [
            {"block_index": 1, "text": "世界作为存在者层次上的概念，常指现成事物的总和。"},
            {"block_index": 2, "text": "存在论生存论与世界性本身关系到“此在”的在世结构。"},
        ]

        excerpts = retrieve_reference_excerpts(
            str(self.books_dir),
            ref_books,
            "第十四节 世界之为世界",
            blocks,
            max_excerpts=2,
            max_total_chars=1800,
        )
        self.assertEqual(len(excerpts), 1)
        self.assertEqual(excerpts[0]["book_id"], ref_book["id"])
        self.assertEqual(excerpts[0]["book_title"], "存在与时间")
        self.assertIn("第十四节", excerpts[0]["chapter_title"])
        self.assertIn("世界作为存在者层次上的概念", excerpts[0]["text"])

        # 无关主题返回空列表
        unrelated = retrieve_reference_excerpts(
            str(self.books_dir),
            ref_books,
            "第三章 量子色动力学",
            [{"block_index": 0, "text": "规范玻色子与夸克禁闭效应。"}],
        )
        self.assertEqual(unrelated, [])

    def test_parse_and_sanitize_annotation_marks_anti_hallucination_and_filters(self):
        self.assertEqual(normalize_term_key("  “存在 者层次”  "), "存在者层次")

        fenced = '```json\n{"marks": [{"block_index": 1, "quote": "此在", "note": "说明"}]}\n```'
        self.assertEqual(len(parse_annotator_json(fenced)), 1)
        self.assertEqual(parse_annotator_json("not json at all"), [])

        blocks = [
            {"block_index": 0, "text": "在日常谈论中，世界常常被理解成存在者层次上的全部现成事物的总和。"},
            {"block_index": 1, "text": "海德格尔区分了存在者层次与存在论生存论上的先验结构。"},
            {"block_index": 2, "text": "此在总是已经在其世界之中寓于上手事物而活动着。"},
            {"block_index": 3, "text": "存在者层次上的追问不同于存在论层面。"},
            {"block_index": 4, "text": "最后还要辨析存在者层次与先验统觉的差异。"},
        ]
        ref_excerpts = [
            {
                "book_id": "ref1",
                "book_title": "存在与时间",
                "chapter_title": "第十四节 一般世界之为世界的观念",
                "text": "世界作为存在者层次上的概念，指能够现成存在于世界之内的存在者的总体。",
            }
        ]

        raw_marks = [
            # 1) 真实存在且命中真实原著摘句 -> 保留，修正错乱的 block_index(从 99 -> 0)
            {
                "block_index": 99,
                "quote": "存在者层次",
                "type": "circle",
                "term": "存在者层次（ontisch）",
                "kind": "核心圈点",
                "note": "指经验事实层面。",
                "source_ref": {
                    "book_title": "存在与时间",
                    "chapter_title": "第十四节 一般世界之为世界的观念",
                    "excerpt": "世界作为存在者层次上的概念，指能够现成存在于世界之内的存在者的总体。",
                },
            },
            # 2) 连续 3 块内重复 quote ("存在者层次" 在 block 0 已出现，block 1 不应重复)
            {
                "block_index": 1,
                "quote": "存在者层次",
                "type": "circle",
                "note": "重复出现应被连续3块去重过滤。",
            },
            # 3) 黑名单命中（known_terms 含 "此在"，term 带英文括号也能命中）
            {
                "block_index": 2,
                "quote": "此在",
                "type": "circle",
                "term": "此在（Dasein）",
                "note": "应被黑名单过滤。",
            },
            # 4) 幻觉 quote（正文完全不存在）-> 丢弃
            {
                "block_index": 1,
                "quote": "不存在的编造原文片段",
                "type": "wavy",
                "note": "幻觉句。",
            },
            # 5) 真实正文但伪造 source_ref -> 保留 mark 但 source_ref 强制置为 None
            {
                "block_index": 2,
                "quote": "寓于上手事物而活动着",
                "type": "bad_type",
                "note": "伪造引文测试。",
                "source_ref": {
                    "book_title": "存在与时间",
                    "chapter_title": "编造章节",
                    "excerpt": "这段原著摘句完全是模型凭记忆编造出来的幻觉。",
                },
            },
            # 6) 隔了 3 个块以上（block 4 与 block 0 隔开）允许再次注解，且验证空 source_ref
            {
                "block_index": 4,
                "quote": "存在者层次",
                "type": "circle",
                "note": "隔开足够远后允许再次点校。",
            },
        ]

        cleaned = sanitize_annotation_marks(
            raw_marks,
            blocks,
            known_terms=["此在"],
            reference_excerpts=ref_excerpts,
        )
        self.assertEqual(len(cleaned), 3)

        # 第一条：block 0，真实 source_ref 保留
        m0 = cleaned[0]
        self.assertEqual(m0["block_index"], 0)
        self.assertEqual(m0["quote"], "存在者层次")
        self.assertEqual(m0["type"], "circle")
        self.assertRegex(m0["id"], r"^zp_[0-9a-f]{10}$")
        self.assertIsNotNone(m0["source_ref"])
        self.assertEqual(m0["source_ref"]["book_title"], "存在与时间")

        # 第二条：block 2，非法 type 按长度兜底为 wavy，伪造 source_ref 清空为 None
        m1 = cleaned[1]
        self.assertEqual(m1["block_index"], 2)
        self.assertEqual(m1["type"], "wavy")
        self.assertEqual(m1["kind"], "难点句注")
        self.assertIsNone(m1["source_ref"])

        # 第三条：block 4，允许再次出现
        m2 = cleaned[2]
        self.assertEqual(m2["block_index"], 4)

    def test_annotation_and_known_terms_routes_and_companion_reference_books(self):
        anon = self.app.test_client()
        self.assertEqual(
            anon.get("/api/study/books/b1/annotations/0", headers={"Accept": "application/json"}).status_code,
            401,
        )
        self.assertEqual(anon.post("/api/study/books/b1/annotations/0", json={}).status_code, 401)
        self.assertEqual(anon.post("/api/study/books/b1/known-terms", json={"term": "此在"}).status_code, 401)
        self.assertEqual(anon.delete("/api/study/books/b1/known-terms", json={"term": "此在"}).status_code, 401)

        client, csrf_token = self._login_client()

        # 上传读本与原著
        up_main = self._upload_book(client, csrf_token, _make_reader_epub_bytes(), "reader.epub")
        self.assertEqual(up_main.status_code, 201)
        book_id = up_main.get_json()["book"]["id"]

        up_ref = self._upload_book(
            client,
            csrf_token,
            _make_original_epub_bytes(title="存在与时间", author="海德格尔"),
            "orig.epub",
        )
        self.assertEqual(up_ref.status_code, 201)
        ref_id = up_ref.get_json()["book"]["id"]

        # CSRF 拦截
        for method, path, body in (
            ("POST", f"/api/study/books/{book_id}/annotations/1", {}),
            ("POST", f"/api/study/books/{book_id}/known-terms", {"term": "此在"}),
            ("DELETE", f"/api/study/books/{book_id}/known-terms", {"term": "此在"}),
        ):
            self.assertEqual(client.open(path, method=method, json=body).status_code, 403)
            self.assertEqual(
                client.open(path, method=method, json=body, headers={"X-CSRF-Token": "wrong"}).status_code,
                403,
            )

        # 不存在书籍 & 越界章节
        self.assertEqual(client.get("/api/study/books/missing/annotations/0").status_code, 404)
        self.assertEqual(client.get(f"/api/study/books/{book_id}/annotations/99").status_code, 404)

        # GET 未缓存初始态
        get_init = client.get(f"/api/study/books/{book_id}/annotations/1")
        self.assertEqual(get_init.status_code, 200)
        self.assertEqual(get_init.headers.get("Cache-Control"), "private, no-store")
        init_json = get_init.get_json()
        self.assertFalse(init_json["cached"])
        self.assertEqual(init_json["marks"], [])
        self.assertFalse(init_json["stale_refs"])

        # 先通过 PATCH 关联原著，并通过 API 添加已掌握词条
        patch_ref = client.patch(
            f"/api/study/books/{book_id}",
            json={"reference_book_ids": [ref_id]},
            headers={"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(patch_ref.status_code, 200)
        self.assertEqual(patch_ref.get_json()["book"]["reference_book_ids"], [ref_id])

        add_term_resp = client.post(
            f"/api/study/books/{book_id}/known-terms",
            json={"term": "此在"},
            headers={"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(add_term_resp.status_code, 200)
        self.assertEqual(add_term_resp.get_json()["known_terms"], ["此在"])

        # 模拟上游生成朱批（校验传给上游的 reference_excerpts、known_terms 与幻觉过滤）
        annotate_requests = []

        def _fake_urlopen(req, timeout=90):
            body = json.loads(req.data.decode("utf-8")) if req.data else None
            annotate_requests.append({"url": req.full_url, "timeout": timeout, "body": body})
            if "/companion/annotate" in req.full_url:
                return _FakeHttpResponse({
                    "status": "ok",
                    "model": "gemini-4-neon-low",
                    "marks": [
                        {
                            "block_index": 2,
                            "quote": "存在者层次",
                            "type": "circle",
                            "term": "存在者层次（ontisch）",
                            "kind": "核心圈点",
                            "note": "指经验存在者层面的陈述。",
                            "source_ref": {
                                "book_title": "存在与时间",
                                "chapter_title": "第十四节 一般世界之为世界的观念",
                                "excerpt": "世界作为存在者层次上的概念，指能够现成存在于世界之内的存在者的总体。",
                            },
                        },
                        {
                            "block_index": 3,
                            "quote": "此在",
                            "type": "circle",
                            "note": "在黑名单里应被过滤。",
                        },
                    ],
                })
            if "/companion/chat" in req.full_url:
                return _FakeHttpResponse({"status": "accepted", "job_id": "job-ref-1"})
            raise AssertionError(f"Unexpected URL: {req.full_url}")

        with patch("app.routes.urllib.request.urlopen", side_effect=_fake_urlopen):
            gen_resp = client.post(
                f"/api/study/books/{book_id}/annotations/1",
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(gen_resp.status_code, 200)
            gen_json = gen_resp.get_json()
            self.assertFalse(gen_json["cached"])
            self.assertTrue(gen_json["generated"])
            self.assertEqual(gen_json["model"], "gemini-4-neon-low")
            self.assertEqual(len(gen_json["marks"]), 1)
            self.assertEqual(gen_json["marks"][0]["quote"], "存在者层次")
            self.assertIsNotNone(gen_json["marks"][0]["source_ref"])
            self.assertEqual(gen_json["known_terms"], ["此在"])
            self.assertEqual(len(gen_json["reference_books"]), 1)
            self.assertFalse(gen_json["stale_refs"])

            # 校验发给上游的请求体包含了关联原著真原文片段
            up_body = annotate_requests[-1]["body"]
            self.assertEqual(up_body["known_terms"], ["此在"])
            self.assertGreaterEqual(len(up_body["reference_excerpts"]), 1)
            self.assertLessEqual(len(up_body["reference_excerpts"]), 2)
            self.assertIn("世界作为存在者层次上的概念", up_body["reference_excerpts"][0]["text"])

            # 再次 POST（非 force）直接命中缓存，不调用上游
            before_calls = len(annotate_requests)
            hit_resp = client.post(
                f"/api/study/books/{book_id}/annotations/1",
                json={"force": False},
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(hit_resp.status_code, 200)
            self.assertTrue(hit_resp.get_json()["cached"])
            self.assertEqual(len(annotate_requests), before_calls)

            # GET 也命中缓存
            get_cached = client.get(f"/api/study/books/{book_id}/annotations/1")
            self.assertEqual(get_cached.status_code, 200)
            self.assertTrue(get_cached.get_json()["cached"])
            self.assertFalse(get_cached.get_json()["stale_refs"])

            # 删掉关联原著文本目录后测试 /companion/chat 懒生成与 reference_books 路径透传
            ref_text_dir = Path(book_text_dir(str(self.books_dir), ref_id))
            shutil.rmtree(ref_text_dir)
            chat_resp = client.post(
                f"/api/study/books/{book_id}/companion/chat",
                json={"message": "请结合原著第十四节解释世界性"},
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(chat_resp.status_code, 200)
            chat_payload = annotate_requests[-1]["body"]
            self.assertEqual(len(chat_payload["book"]["reference_books"]), 1)
            self.assertEqual(
                chat_payload["book"]["reference_books"][0]["text_dir"],
                os.path.abspath(str(ref_text_dir)),
            )
            self.assertTrue((ref_text_dir / "INDEX.md").is_file())

        # 上游离线时 force=True 返回 502，且不毁坏已有缓存！
        with patch("app.routes.urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
            fail_force = client.post(
                f"/api/study/books/{book_id}/annotations/1",
                json={"force": True},
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(fail_force.status_code, 502)

        still_cached = load_chapter_annotations_cache(str(self.books_dir), book_id, 1)
        self.assertIsNotNone(still_cached)
        self.assertEqual(len(still_cached["marks"]), 1)

        # 变更关联书目后，GET 提示 stale_refs=True
        client.patch(
            f"/api/study/books/{book_id}",
            json={"reference_book_ids": []},
            headers={"X-CSRF-Token": csrf_token},
        )
        stale_resp = client.get(f"/api/study/books/{book_id}/annotations/1")
        self.assertEqual(stale_resp.status_code, 200)
        self.assertTrue(stale_resp.get_json()["stale_refs"])

        # 删除 known_term 路由
        del_term = client.delete(
            f"/api/study/books/{book_id}/known-terms",
            json={"term": "此在"},
            headers={"X-CSRF-Token": csrf_token},
        )
        self.assertEqual(del_term.status_code, 200)
        self.assertEqual(del_term.get_json()["known_terms"], [])

        # 空文本章节（spine 0 仅封面图）不调上游直接生成并缓存空 marks
        with patch("app.routes.urllib.request.urlopen") as upstream_spy:
            empty_ch = client.post(
                f"/api/study/books/{book_id}/annotations/0",
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(empty_ch.status_code, 200)
            self.assertEqual(empty_ch.get_json()["marks"], [])
            upstream_spy.assert_not_called()

    def test_prefetch_targets_scheduler_and_short_chapter_skip(self):
        import threading
        from app.study_annotations import (
            ChapterAnnotationPrefetcher,
            save_chapter_annotations_cache,
            select_prefetch_targets,
        )
        from app.routes import _generate_and_cache_chapter_annotations

        client, csrf_token = self._login_client()
        up = self._upload_book(client, csrf_token, _make_reader_epub_bytes(), "reader_pf.epub")
        self.assertEqual(up.status_code, 201)
        book_id = up.get_json()["book"]["id"]

        # 1) select_prefetch_targets 正确取后 2 节并跳过已缓存/越界
        self.assertEqual(select_prefetch_targets(str(self.books_dir), book_id, 0, 5, ahead=2), [1, 2])
        save_chapter_annotations_cache(str(self.books_dir), book_id, 1, {"version": 1, "marks": []})
        self.assertEqual(select_prefetch_targets(str(self.books_dir), book_id, 0, 5, ahead=2), [2])
        self.assertEqual(select_prefetch_targets(str(self.books_dir), book_id, 4, 5, ahead=2), [])

        # 2) ChapterAnnotationPrefetcher 顺序消费且跳章可覆盖旧队列
        pf = ChapterAnnotationPrefetcher()
        done_evt = threading.Event()
        visited = []

        def fake_worker(bid, spine):
            visited.append((bid, spine))
            save_chapter_annotations_cache(str(self.books_dir), bid, spine, {"version": 1, "marks": []})
            if len(visited) >= 2:
                done_evt.set()

        scheduled = pf.schedule(str(self.books_dir), book_id, 2, 6, fake_worker, ahead=2)
        self.assertEqual(scheduled, [3, 4])
        self.assertTrue(done_evt.wait(timeout=3.0))
        self.assertEqual(visited, [(book_id, 3), (book_id, 4)])

        # 3) 预取模式下遇到不足 80 字的极短章节（spine 0 仅图片/短文本）直接写空缓存，0 次调上游
        with patch("app.routes.urllib.request.urlopen") as upstream_spy:
            with self.app.app_context():
                _, cache_payload, generated = _generate_and_cache_chapter_annotations(
                    str(self.books_dir),
                    book_id,
                    0,
                    "http://127.0.0.1:8906",
                    "Asia/Shanghai",
                    force=True,
                    skip_if_too_short=True,
                )
            self.assertTrue(generated)
            self.assertEqual(cache_payload["marks"], [])
            upstream_spy.assert_not_called()

    def test_async_annotation_202_reentry_dedup_and_in_progress_probe(self):
        import threading
        import time as _time

        client, csrf_token = self._login_client()
        up = self._upload_book(client, csrf_token, _make_reader_epub_bytes(), "reader_async.epub")
        self.assertEqual(up.status_code, 201)
        book_id = up.get_json()["book"]["id"]

        started_upstream = threading.Event()
        release_upstream = threading.Event()
        call_count = {"n": 0}

        def _blocking_urlopen(req, timeout=180):
            call_count["n"] += 1
            started_upstream.set()
            release_upstream.wait(timeout=5.0)
            return _FakeHttpResponse({
                "status": "ok",
                "model": "gemini-4-neon-high",
                "marks": [
                    {
                        "block_index": 2,
                        "quote": "存在者层次",
                        "type": "circle",
                        "term": "存在者层次",
                        "kind": "核心圈点",
                        "note": "指经验存在者层面的事实陈述。",
                    }
                ],
            })

        with patch("app.routes.urllib.request.urlopen", side_effect=_blocking_urlopen):
            # 1) 首次异步 POST 秒返 202
            resp1 = client.post(
                f"/api/study/books/{book_id}/annotations/1",
                json={"async": True, "anchor_block_index": 1},
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(resp1.status_code, 202)
            j1 = resp1.get_json()
            self.assertEqual(j1["status"], "accepted")
            self.assertTrue(j1["in_progress"])
            self.assertTrue(started_upstream.wait(timeout=3.0))

            # 2) 运行期间 GET 准确探测到 in_progress=True
            probe = client.get(f"/api/study/books/{book_id}/annotations/1")
            self.assertEqual(probe.status_code, 200)
            self.assertTrue(probe.get_json()["in_progress"])

            # 3) 模拟用户退出几秒后再点进来触发第二次 POST：直接 202 衔接，绝不重复调上游
            resp2 = client.post(
                f"/api/study/books/{book_id}/annotations/1",
                json={"async": True, "anchor_block_index": 1},
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(resp2.status_code, 202)
            self.assertTrue(resp2.get_json()["in_progress"])
            self.assertEqual(call_count["n"], 1)

            # 4) 放行上游后等待后台线程落盘并释放锁
            release_upstream.set()
            deadline = _time.time() + 5.0
            final_json = None
            while _time.time() < deadline:
                g = client.get(f"/api/study/books/{book_id}/annotations/1").get_json()
                if not g["in_progress"] and g["complete"]:
                    final_json = g
                    break
                _time.sleep(0.05)

            self.assertIsNotNone(final_json)
            self.assertEqual(call_count["n"], 1)
            self.assertTrue(final_json["cached"])
            self.assertTrue(final_json["complete"])
            self.assertFalse(final_json["in_progress"])
            self.assertEqual(len(final_json["marks"]), 1)
            self.assertEqual(final_json["marks"][0]["quote"], "存在者层次")

    def test_long_chapter_incremental_chunk_save_and_resume_with_anchor(self):
        # 构造超长单章（5 段 × ~2000 字 = ~10000 字，跨 DEFAULT_CHUNK_MAX_CHARS 切为多块）
        container_xml = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>"""
        opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="LongBook">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>长章测试集</dc:title>
    <dc:creator>测试作者</dc:creator>
    <dc:language>zh-CN</dc:language>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="longch" href="Text/longch.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx"><itemref idref="longch"/></spine>
</package>"""
        ncx = """<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap><navPoint id="n1" playOrder="1"><navLabel><text>第三章 世界之为世界</text></navLabel><content src="Text/longch.xhtml"/></navPoint></navMap>
</ncx>"""
        para_keywords = ["先验统觉", "存在者层次", "上手状态", "世界之为世界", "生存论结构"]
        paras_html = "\n".join(
            f"<p>第{idx}段核心术语{kw}在哲学讨论中占据重要位置。" + ("哲学思辨文本内容" * 240) + "</p>"
            for idx, kw in enumerate(para_keywords)
        )
        long_xhtml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>长章</title></head>'
            f"<body>{paras_html}</body></html>"
        )
        long_epub = build_epub_bytes({
            "mimetype": "application/epub+zip",
            "META-INF/container.xml": container_xml,
            "OEBPS/content.opf": opf,
            "OEBPS/toc.ncx": ncx,
            "OEBPS/Text/longch.xhtml": long_xhtml,
        })

        client, csrf_token = self._login_client()
        up = self._upload_book(client, csrf_token, long_epub, "long.epub")
        self.assertEqual(up.status_code, 201)
        book_id = up.get_json()["book"]["id"]

        seen_block_batches = []

        def _chunk_urlopen(req, timeout=180):
            body = json.loads(req.data.decode("utf-8"))
            blocks = body["blocks"]
            seen_block_batches.append([b["block_index"] for b in blocks])
            marks = []
            for b in blocks:
                idx = b["block_index"]
                if 0 <= idx < len(para_keywords):
                    kw = para_keywords[idx]
                    marks.append({
                        "block_index": idx,
                        "quote": kw,
                        "type": "circle",
                        "term": kw,
                        "kind": "核心圈点",
                        "note": f"解释{kw}的核心含义。",
                    })
            return _FakeHttpResponse({"status": "ok", "model": "gemini-4-neon-high", "marks": marks})

        with patch("app.routes.urllib.request.urlopen", side_effect=_chunk_urlopen):
            # 1) 首批从视口 anchor_block_index=3 优先跑 2 块
            r1 = client.post(
                f"/api/study/books/{book_id}/annotations/0",
                json={"async": False, "anchor_block_index": 3, "max_chunks": 2},
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(r1.status_code, 200)
            j1 = r1.get_json()
            self.assertFalse(j1["complete"])
            self.assertEqual(j1["done_chunks"], 2)
            self.assertGreater(j1["total_chunks"], 2)
            self.assertEqual(len(seen_block_batches), 2)
            # 确认优先处理了 anchor=3 所在的块
            self.assertIn(3, seen_block_batches[0])
            quotes_r1 = {m["quote"] for m in j1["marks"]}
            self.assertIn("世界之为世界", quotes_r1)

            # 2) 第二批续标剩余所有块，不重跑已完成的块
            prev_calls = len(seen_block_batches)
            remaining = j1["total_chunks"] - j1["done_chunks"]
            r2 = client.post(
                f"/api/study/books/{book_id}/annotations/0",
                json={"async": False, "anchor_block_index": 0, "max_chunks": remaining + 1},
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(r2.status_code, 200)
            j2 = r2.get_json()
            self.assertTrue(j2["complete"])
            self.assertEqual(j2["done_chunks"], j2["total_chunks"])
            self.assertEqual(len(seen_block_batches) - prev_calls, remaining)
            quotes_r2 = {m["quote"] for m in j2["marks"]}
            self.assertEqual(quotes_r2, set(para_keywords))

            # 3) 第三次直接命中完整缓存（0 次上游调用）
            total_calls = len(seen_block_batches)
            r3 = client.post(
                f"/api/study/books/{book_id}/annotations/0",
                json={"async": False},
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(r3.status_code, 200)
            self.assertTrue(r3.get_json()["cached"])
            self.assertEqual(len(seen_block_batches), total_calls)

    def test_logical_page_chunking_tail_merge_context_and_filter(self):
        from app.study_annotations import (
            DEFAULT_CHUNKS_PER_RUN,
            DEFAULT_PAGE_MAX_CHARS,
            DEFAULT_PAGE_SPLIT_THRESHOLD,
            MAX_LONG_CHAPTER_MARKS,
            filter_marks_for_chunk,
            get_chunk_context_blocks,
            locate_chunk_index,
            remove_marks_in_chunk,
        )

        self.assertEqual(DEFAULT_PAGE_MAX_CHARS, 1150)
        self.assertEqual(DEFAULT_PAGE_SPLIT_THRESHOLD, 1350)
        self.assertEqual(DEFAULT_CHUNKS_PER_RUN, 1)
        self.assertEqual(MAX_LONG_CHAPTER_MARKS, 120)

        # 超短尾页(<320且合并后 <= max_chars + 400)自动吸收到倒数第二页
        blocks_merge = [
            {"block_index": 0, "text": "甲" * 700},
            {"block_index": 1, "text": "乙" * 600},
            {"block_index": 2, "text": "丙" * 500},
            {"block_index": 3, "text": "丁" * 200},
        ]
        merged_chunks = chunk_chapter_blocks(blocks_merge)
        self.assertEqual([[b["block_index"] for b in c] for c in merged_chunks], [[0], [1, 2, 3]])

        # 合并后超过 max_chars + 400 时保留独立尾页
        blocks_no_merge = [
            {"block_index": 0, "text": "甲" * 1300},
            {"block_index": 1, "text": "乙" * 1300},
            {"block_index": 2, "text": "丙" * 310},
        ]
        kept_chunks = chunk_chapter_blocks(blocks_no_merge)
        self.assertEqual([[b["block_index"] for b in c] for c in kept_chunks], [[0], [1], [2]])

        # locate_chunk_index 定位与边界夹紧
        self.assertEqual(locate_chunk_index(merged_chunks, None), 0)
        self.assertEqual(locate_chunk_index(merged_chunks, 0), 0)
        self.assertEqual(locate_chunk_index(merged_chunks, 2), 1)
        self.assertEqual(locate_chunk_index(merged_chunks, 99), 1)

        # get_chunk_context_blocks 提取上一页末尾最多 2 段且总字数 <= max_chars，保序返回
        sample_chunks = [
            [
                {"block_index": 0, "text": "第一段背景" * 30},
                {"block_index": 1, "text": "第二段衔接上文甲" * 10},
                {"block_index": 2, "text": "第三段衔接上文乙" * 10},
            ],
            [
                {"block_index": 3, "text": "当前页核心段落，论此在的生存论结构。"},
            ],
        ]
        self.assertEqual(get_chunk_context_blocks(sample_chunks, 0), [])
        ctx = get_chunk_context_blocks(sample_chunks, 1, max_blocks=2, max_chars=480)
        self.assertEqual([b["block_index"] for b in ctx], [1, 2])
        ctx_tight = get_chunk_context_blocks(sample_chunks, 1, max_blocks=2, max_chars=120)
        self.assertEqual([b["block_index"] for b in ctx_tight], [2])

        # 过滤模型误标到只读 context_blocks 段落的批注（含指定 block_index 和缺失 block_index）
        raw_marks = [
            {"block_index": 2, "quote": "第三段衔接上文乙", "note": "误标上文带索引"},
            {"quote": "第二段衔接上文甲", "note": "误标上文缺失索引"},
            {"block_index": 3, "quote": "生存论结构", "note": "当前页有效批注"},
        ]
        filtered = filter_marks_for_chunk(raw_marks, sample_chunks[1])
        self.assertEqual(len(filtered), 2)
        cleaned = sanitize_annotation_marks(filtered, sample_chunks[1])
        self.assertEqual(len(cleaned), 1)
        self.assertEqual(cleaned[0]["block_index"], 3)
        self.assertEqual(cleaned[0]["quote"], "生存论结构")

        # remove_marks_in_chunk 精准移除当前页旧批注，保留其他页批注
        all_marks = [
            {"id": "zp_1", "block_index": 1, "quote": "上文甲", "note": "保留1"},
            {"id": "zp_2", "block_index": 3, "quote": "生存论结构", "note": "移除"},
        ]
        remained = remove_marks_in_chunk(all_marks, sample_chunks[1])
        self.assertEqual([m["id"] for m in remained], ["zp_1"])

    def test_v2_partial_cache_migration_to_v3_logical_pages(self):
        from app.study_annotations import map_covered_ranges_to_chunks

        container_xml = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""
        opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/opf" version="2.0" unique-identifier="MigBook">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>迁移测试集</dc:title><dc:creator>测试作者</dc:creator><dc:language>zh-CN</dc:language>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="ch" href="Text/ch.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx"><itemref idref="ch"/></spine>
</package>"""
        ncx = """<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap><navPoint id="n1" playOrder="1"><navLabel><text>第一章</text></navLabel><content src="Text/ch.xhtml"/></navPoint></navMap>
</ncx>"""
        kws = ["先验统觉", "存在者层次", "上手状态", "世界之为世界"]
        paras = "\n".join(f"<p>第{i}段核心术语{kw}：" + ("思辨论证内容" * 160) + "</p>" for i, kw in enumerate(kws))
        xhtml = f'<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>第一章</title></head><body>{paras}</body></html>'
        epub_bytes = build_epub_bytes({
            "mimetype": "application/epub+zip",
            "META-INF/container.xml": container_xml,
            "OEBPS/content.opf": opf,
            "OEBPS/toc.ncx": ncx,
            "OEBPS/Text/ch.xhtml": xhtml,
        })

        client, csrf_token = self._login_client()
        up = self._upload_book(client, csrf_token, epub_bytes, "mig.epub")
        self.assertEqual(up.status_code, 201)
        book_id = up.get_json()["book"]["id"]
        epub_path = str(self.books_dir / up.get_json()["book"]["epub_filename"])

        blocks = extract_chapter_blocks(epub_path, 0)["blocks"]
        chunks = chunk_chapter_blocks(blocks)
        self.assertEqual(len(chunks), 4)
        self.assertEqual(map_covered_ranges_to_chunks(chunks, [[0, 1]]), [0, 1])

        # 写入旧版 v2 3200 字切分未完成缓存（2 chunks 完成了 chunk 0，覆盖 block 0~1）
        save_chapter_annotations_cache(
            str(self.books_dir),
            book_id,
            0,
            {
                "version": 2,
                "book_id": book_id,
                "spine_index": 0,
                "model": "gemini-4-neon-high",
                "reference_fingerprint": "",
                "known_terms_snapshot": [],
                "created_at": "2026-12-09T08:00:00+08:00",
                "total_chunks": 2,
                "completed_chunks": [0],
                "covered_ranges": [[0, 1]],
                "complete": False,
                "marks": [
                    {"id": "zp_old0", "block_index": 0, "quote": "先验统觉", "type": "circle", "term": "先验统觉", "kind": "核心圈点", "note": "旧缓存0"},
                    {"id": "zp_old1", "block_index": 1, "quote": "存在者层次", "type": "circle", "term": "存在者层次", "kind": "核心圈点", "note": "旧缓存1"},
                ],
            },
        )

        # GET 检查旧缓存映射到新 4 个逻辑页，前 2 页已覆盖
        g = client.get(f"/api/study/books/{book_id}/annotations/0?anchor_block_index=1")
        self.assertEqual(g.status_code, 200)
        gj = g.get_json()
        self.assertEqual(gj["total_pages"], 4)
        self.assertEqual(gj["done_pages"], 2)
        self.assertTrue(gj["current_page_covered"])

        # 续跑未完成逻辑页（anchor=2）不重跑 0、1 页，且完整保留旧批注
        called_blocks = []

        def _fake_urlopen(req, timeout=180):
            body = json.loads(req.data.decode("utf-8"))
            called_blocks.append([b["block_index"] for b in body["blocks"]])
            b_idx = body["blocks"][0]["block_index"]
            kw = kws[b_idx]
            return _FakeHttpResponse({
                "status": "ok",
                "model": "gemini-4-neon-high",
                "marks": [{"block_index": b_idx, "quote": kw, "type": "circle", "term": kw, "kind": "核心圈点", "note": f"新注{kw}"}],
            })

        with patch("app.routes.urllib.request.urlopen", side_effect=_fake_urlopen):
            r_next = client.post(
                f"/api/study/books/{book_id}/annotations/0",
                json={"async": False, "anchor_block_index": 2, "max_chunks": 1},
                headers={"X-CSRF-Token": csrf_token},
            )
            self.assertEqual(r_next.status_code, 200)
            rj = r_next.get_json()
            self.assertEqual(called_blocks, [[2]])
            self.assertEqual(rj["done_pages"], 3)
            self.assertEqual({m["quote"] for m in rj["marks"]}, {"先验统觉", "存在者层次", "上手状态"})

    def test_plan_next_logical_pages_and_prefetcher_window_override(self):
        import threading
        from app.study_annotations import ChapterAnnotationPrefetcher, plan_next_logical_pages

        container_xml = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""
        opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/opf" version="2.0" unique-identifier="PlanBook">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>滑窗规划测试</dc:title><dc:creator>测试</dc:creator><dc:language>zh-CN</dc:language>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="c0" href="Text/c0.xhtml" media-type="application/xhtml+xml"/>
    <item id="c1" href="Text/c1.xhtml" media-type="application/xhtml+xml"/>
    <item id="c2" href="Text/c2.xhtml" media-type="application/xhtml+xml"/>
    <item id="c3" href="Text/c3.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx">
    <itemref idref="c0"/><itemref idref="c1"/><itemref idref="c2"/><itemref idref="c3"/>
  </spine>
</package>"""
        ncx = """<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap>
    <navPoint id="n0" playOrder="1"><navLabel><text>第0章</text></navLabel><content src="Text/c0.xhtml"/></navPoint>
    <navPoint id="n1" playOrder="2"><navLabel><text>扉页短章</text></navLabel><content src="Text/c1.xhtml"/></navPoint>
    <navPoint id="n2" playOrder="3"><navLabel><text>第2章</text></navLabel><content src="Text/c2.xhtml"/></navPoint>
    <navPoint id="n3" playOrder="4"><navLabel><text>第3章</text></navLabel><content src="Text/c3.xhtml"/></navPoint>
  </navMap>
</ncx>"""
        c0_html = "<body>" + "".join(f"<p>零章第{i}段：" + ("论述甲" * 300) + "</p>" for i in range(3)) + "</body>"
        c1_html = "<body><p>插页扉页</p></body>"
        c2_html = "<body>" + "".join(f"<p>二章第{i}段：" + ("论述乙" * 300) + "</p>" for i in range(2)) + "</body>"
        c3_html = "<body>" + "".join(f"<p>三章第{i}段：" + ("论述丙" * 300) + "</p>" for i in range(2)) + "</body>"
        wrap = lambda b: f'<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>x</title></head>{b}</html>'
        epub_bytes = build_epub_bytes({
            "mimetype": "application/epub+zip",
            "META-INF/container.xml": container_xml,
            "OEBPS/content.opf": opf,
            "OEBPS/toc.ncx": ncx,
            "OEBPS/Text/c0.xhtml": wrap(c0_html),
            "OEBPS/Text/c1.xhtml": wrap(c1_html),
            "OEBPS/Text/c2.xhtml": wrap(c2_html),
            "OEBPS/Text/c3.xhtml": wrap(c3_html),
        })

        book = self.study_store.create_book(str(self.books_dir), epub_bytes, "plan.epub")
        book_id = book["id"]
        epub_path = str(self.books_dir / book["epub_filename"])

        # 1) 在第 0 章第 0 页，后 2 页为同章第 1、2 页
        p0 = plan_next_logical_pages(str(self.books_dir), book_id, epub_path, book.get("toc"), 0, 0, 4, ahead=2)
        self.assertEqual(p0["window_size"], 2)
        self.assertEqual(p0["ready_count"], 0)
        self.assertEqual([(t["spine_index"], t["chunk_index"]) for t in p0["pending"]], [(0, 1), (0, 2)])

        # 2) 缓存 (0, 2) 后站在 (0, 1)：跳过第 1 章短章，窗口是 (0, 2) 与 (2, 0)，绝不穿透到 (2, 1)
        save_chapter_annotations_cache(
            str(self.books_dir), book_id, 0,
            {"version": 3, "total_chunks": 3, "completed_chunks": [2], "covered_ranges": [[2, 2]], "complete": False, "marks": []},
        )
        p1 = plan_next_logical_pages(str(self.books_dir), book_id, epub_path, book.get("toc"), 0, 1, 4, ahead=2)
        self.assertEqual(p1["window_size"], 2)
        self.assertEqual(p1["ready_count"], 1)
        self.assertEqual([(t["spine_index"], t["chunk_index"]) for t in p1["pending"]], [(2, 0)])

        # 3) 缓存 (2, 0) 和 (2, 1) 后站在 (0, 2)：ready_count=2，pending=[]，绝不穿透到第 3 章
        save_chapter_annotations_cache(
            str(self.books_dir), book_id, 2,
            {"version": 3, "total_chunks": 2, "completed_chunks": [0, 1], "covered_ranges": [[0, 1]], "complete": True, "marks": []},
        )
        p2 = plan_next_logical_pages(str(self.books_dir), book_id, epub_path, book.get("toc"), 0, 2, 4, ahead=2)
        self.assertEqual(p2["window_size"], 2)
        self.assertEqual(p2["ready_count"], 2)
        self.assertEqual(p2["pending"], [])

        # 4) ChapterAnnotationPrefetcher.schedule_pages 覆盖式丢弃旧队列未跑任务
        pf = ChapterAnnotationPrefetcher()
        first_started = threading.Event()
        release_first = threading.Event()
        all_done = threading.Event()
        visited = []

        def _page_worker(bid, s_idx, a_idx):
            visited.append((s_idx, a_idx))
            save_chapter_annotations_cache(
                str(self.books_dir), bid, s_idx,
                {"version": 3, "total_chunks": 3, "completed_chunks": [a_idx], "covered_ranges": [[a_idx, a_idx]], "complete": False, "marks": []},
            )
            if len(visited) == 1:
                first_started.set()
                release_first.wait(timeout=3.0)
            if len(visited) >= 3:
                all_done.set()

        # 先清空第 0、2 章缓存用于测试队列
        for sp in (0, 2):
            p = Path(book_text_dir(str(self.books_dir), book_id)) / "annotations" / f"{sp}.json"
            if p.exists():
                p.unlink()

        pf.schedule_pages(str(self.books_dir), book_id, [{"spine_index": 0, "anchor_block_index": 1}, {"spine_index": 0, "anchor_block_index": 2}], _page_worker)
        self.assertTrue(first_started.wait(timeout=3.0))
        # 旧窗口第 2 项 (0, 2) 尚未开始，此时新窗口覆盖调度 (3, 0), (3, 1)
        pf.schedule_pages(str(self.books_dir), book_id, [{"spine_index": 3, "anchor_block_index": 0}, {"spine_index": 3, "anchor_block_index": 1}], _page_worker)
        release_first.set()
        self.assertTrue(all_done.wait(timeout=3.0))
        self.assertEqual(visited, [(0, 1), (3, 0), (3, 1)])

    def test_logical_page_routes_browsing_get_async_prefetch_and_single_page_reannotate(self):
        import threading
        import time as _time

        container_xml = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""
        opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/opf" version="2.0" unique-identifier="RoutePageBook">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>逻辑页路由测试</dc:title><dc:creator>测试</dc:creator><dc:language>zh-CN</dc:language>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="ch0" href="Text/ch0.xhtml" media-type="application/xhtml+xml"/>
    <item id="ch1" href="Text/ch1.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx"><itemref idref="ch0"/><itemref idref="ch1"/></spine>
</package>"""
        ncx = """<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap>
    <navPoint id="n0" playOrder="1"><navLabel><text>第一章</text></navLabel><content src="Text/ch0.xhtml"/></navPoint>
    <navPoint id="n1" playOrder="2"><navLabel><text>第二章</text></navLabel><content src="Text/ch1.xhtml"/></navPoint>
  </navMap>
</ncx>"""
        ch0_kws = ["先验统觉", "存在者层次", "上手状态", "世界之为世界"]
        ch0_paras = "".join(f"<p>第{i}段术语{kw}：" + ("正文思辨" * 240) + "</p>" for i, kw in enumerate(ch0_kws))
        ch1_paras = "".join(f"<p>二章第{i}段术语二章词{i}：" + ("后章思辨" * 240) + "</p>" for i in range(2))
        wrap = lambda b: f'<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>x</title></head><body>{b}</body></html>'
        epub_bytes = build_epub_bytes({
            "mimetype": "application/epub+zip",
            "META-INF/container.xml": container_xml,
            "OEBPS/content.opf": opf,
            "OEBPS/toc.ncx": ncx,
            "OEBPS/Text/ch0.xhtml": wrap(ch0_paras),
            "OEBPS/Text/ch1.xhtml": wrap(ch1_paras),
        })

        client, csrf_token = self._login_client()
        up = self._upload_book(client, csrf_token, epub_bytes, "routepage.epub")
        self.assertEqual(up.status_code, 201)
        book_id = up.get_json()["book"]["id"]

        requests_log = []
        prefetch_done = threading.Event()

        def _fake_urlopen(req, timeout=180):
            body = json.loads(req.data.decode("utf-8"))
            requests_log.append(body)
            b_idx = body["blocks"][0]["block_index"]
            text_sample = body["blocks"][0]["text"]
            if text_sample.startswith("二章"):
                kw = f"二章词{b_idx}"
            else:
                kw = ch0_kws[b_idx]
            resp_obj = _FakeHttpResponse({
                "status": "ok",
                "model": "gemini-4-neon-high",
                "marks": [{"block_index": b_idx, "quote": kw, "type": "circle", "term": kw, "kind": "核心圈点", "note": f"释义{kw}#{len(requests_log)}"}],
            })
            if len([r for r in requests_log if r.get("priority") == "prefetch"]) >= 2:
                prefetch_done.set()
            return resp_obj

        with patch.dict(self.app.config, {"STUDY_ANNOTATE_PREFETCH_ENABLED": True}):
            with patch("app.routes.urllib.request.urlopen", side_effect=_fake_urlopen):
                # 1) POST async 触发第 0 逻辑页：仅跑 1 页 + foreground，完成后自动预取后 2 页 (page 1, 2) 带 priority="prefetch"
                r_post = client.post(
                    f"/api/study/books/{book_id}/annotations/0",
                    json={"async": True, "anchor_block_index": 0, "prefetch": True},
                    headers={"X-CSRF-Token": csrf_token},
                )
                self.assertEqual(r_post.status_code, 202)
                self.assertTrue(prefetch_done.wait(timeout=5.0))
                # 等待第 2 个 prefetch 落盘写完
                deadline = _time.time() + 3.0
                while _time.time() < deadline:
                    g_chk = client.get(f"/api/study/books/{book_id}/annotations/0?anchor_block_index=0&prefetch=0").get_json()
                    if g_chk["ahead_ready_count"] == 2 and not g_chk["in_progress"]:
                        break
                    _time.sleep(0.05)

                fg_reqs = [r for r in requests_log if r.get("priority") == "foreground"]
                pf_reqs = [r for r in requests_log if r.get("priority") == "prefetch"]
                self.assertEqual(len(fg_reqs), 1)
                self.assertEqual(fg_reqs[0]["context_blocks"], [])
                self.assertEqual(len(pf_reqs), 2)
                self.assertEqual([r["blocks"][0]["block_index"] for r in pf_reqs], [1, 2])
                # 校验第 1、2 页的 context_blocks 正确传递
                self.assertEqual([b["block_index"] for b in pf_reqs[0]["context_blocks"]], [0])
                self.assertEqual([b["block_index"] for b in pf_reqs[1]["context_blocks"]], [1])

                # 2) GET ?prefetch=0（翻查模式）绝不触发第 3 页预取，但照常返回已有缓存和页面状态
                before_n = len(requests_log)
                g_browse = client.get(f"/api/study/books/{book_id}/annotations/0?anchor_block_index=1&prefetch=0")
                self.assertEqual(g_browse.status_code, 200)
                gb = g_browse.get_json()
                self.assertEqual(gb["page_index"], 1)
                self.assertEqual(gb["total_pages"], 4)
                self.assertTrue(gb["current_page_covered"])
                self.assertEqual(gb["ahead_ready_count"], 1)  # page 2 已就绪，page 3 未点校
                _time.sleep(0.15)
                self.assertEqual(len(requests_log), before_n)

                # 3) POST { async: true, force: true, scope: "page", anchor_block_index: 1 } 仅重校第 1 页，保留第 0、2 页批注
                r_re = client.post(
                    f"/api/study/books/{book_id}/annotations/0",
                    json={"async": True, "force": True, "scope": "page", "anchor_block_index": 1, "prefetch": False},
                    headers={"X-CSRF-Token": csrf_token},
                )
                self.assertEqual(r_re.status_code, 202)
                deadline2 = _time.time() + 3.0
                after_re = None
                while _time.time() < deadline2:
                    g_re = client.get(f"/api/study/books/{book_id}/annotations/0?anchor_block_index=1&prefetch=0").get_json()
                    if not g_re["in_progress"] and any("#4" in m["note"] for m in g_re["marks"]):
                        after_re = g_re
                        break
                    _time.sleep(0.05)
                self.assertIsNotNone(after_re)
                self.assertEqual(len(requests_log), before_n + 1)
                self.assertEqual(requests_log[-1]["blocks"][0]["block_index"], 1)
                # 第 0 页 (#1) 和第 2 页 (#3) 的批注均完好保留，仅第 1 页更新为 #4
                notes_by_block = {m["block_index"]: m["note"] for m in after_re["marks"]}
                self.assertIn("#1", notes_by_block[0])
                self.assertIn("#4", notes_by_block[1])
                self.assertIn("#3", notes_by_block[2])

    def test_logical_pages_chapter_and_annotations_meta(self):
        container_xml = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""
        opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/opf" version="2.0" unique-identifier="LogicalPageBook">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>逻辑页分隔尺测试</dc:title><dc:creator>测试</dc:creator><dc:language>zh-CN</dc:language>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="ch0" href="Text/ch0.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx"><itemref idref="ch0"/></spine>
</package>"""
        ncx = """<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap>
    <navPoint id="n0" playOrder="1"><navLabel><text>长卷第一章</text></navLabel><content src="Text/ch0.xhtml"/></navPoint>
  </navMap>
</ncx>"""
        paras = "".join(f"<p>第{i}段：" + ("康德哲学论述" * 160) + "</p>" for i in range(6))
        ch0_xhtml = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>长卷第一章</title></head>'
            f'<body><img src="missing.jpg" alt="skip"/>{paras}</body></html>'
        )
        epub_bytes = build_epub_bytes({
            "mimetype": "application/epub+zip",
            "META-INF/container.xml": container_xml,
            "OEBPS/content.opf": opf,
            "OEBPS/toc.ncx": ncx,
            "OEBPS/Text/ch0.xhtml": ch0_xhtml,
        })

        client, csrf_token = self._login_client()
        up = self._upload_book(client, csrf_token, epub_bytes, "logical_pages.epub")
        self.assertEqual(up.status_code, 201)
        book_id = up.get_json()["book"]["id"]
        book = self.study_store.get_book(book_id, include_toc=True)
        epub_path = os.path.join(str(self.books_dir), book["epub_filename"])

        # 1) 验证 build_logical_pages_from_html 与 extract_chapter_blocks + chunk_chapter_blocks 100% 一致
        rendered = render_epub_chapter(epub_path, 0, asset_url_builder=lambda p: p, toc=book.get("toc"))
        extracted = extract_chapter_blocks(epub_path, 0, toc=book.get("toc"))
        expected_chunks = chunk_chapter_blocks(extracted["blocks"])
        expected_pages = [
            {
                "page_index": idx,
                "start_block": int(ch[0]["block_index"]),
                "end_block": int(ch[-1]["block_index"]),
                "chars": sum(len(b["text"]) for b in ch),
            }
            for idx, ch in enumerate(expected_chunks)
            if ch
        ]
        built_pages = build_logical_pages_from_html(rendered["html"])
        self.assertGreater(len(built_pages), 1)
        self.assertEqual(built_pages, expected_pages)

        # 2) GET /api/study/books/<book_id>/chapter/0 下发 logical_pages
        chap_resp = client.get(f"/api/study/books/{book_id}/chapter/0")
        self.assertEqual(chap_resp.status_code, 200)
        chap_json = chap_resp.get_json()["chapter"]
        self.assertEqual(chap_json["logical_pages"], expected_pages)

        expected_ranges = [[p["start_block"], p["end_block"]] for p in expected_pages]

        # 3) 未生成缓存时 GET /annotations/0 返回 page_ranges 与空 completed_pages
        ann_empty = client.get(f"/api/study/books/{book_id}/annotations/0?anchor_block_index=0&prefetch=0")
        self.assertEqual(ann_empty.status_code, 200)
        empty_data = ann_empty.get_json()
        self.assertEqual(empty_data["page_ranges"], expected_ranges)
        self.assertEqual(empty_data["completed_pages"], [])

        # 4) 部分逻辑页完成（v3 completed_chunks）
        save_chapter_annotations_cache(
            str(self.books_dir),
            book_id,
            0,
            {
                "version": 3,
                "total_chunks": len(expected_chunks),
                "completed_chunks": [2, 0],
                "covered_ranges": [expected_ranges[0], expected_ranges[2]],
                "complete": False,
                "marks": [],
            },
        )
        ann_partial = client.get(f"/api/study/books/{book_id}/annotations/0?anchor_block_index=0&prefetch=0").get_json()
        self.assertEqual(ann_partial["page_ranges"], expected_ranges)
        self.assertEqual(ann_partial["completed_pages"], [0, 2])

        # 5) 跨规格 covered_ranges 映射兼容
        save_chapter_annotations_cache(
            str(self.books_dir),
            book_id,
            0,
            {
                "version": 3,
                "total_chunks": 99,
                "completed_chunks": [0],
                "covered_ranges": [expected_ranges[1]],
                "complete": False,
                "marks": [],
            },
        )
        ann_mapped = client.get(f"/api/study/books/{book_id}/annotations/0?anchor_block_index=0&prefetch=0").get_json()
        self.assertEqual(ann_mapped["completed_pages"], [1])

        # 6) 兼容旧 v2 完整缓存（无 complete / completed_chunks 字段）
        save_chapter_annotations_cache(
            str(self.books_dir),
            book_id,
            0,
            {
                "version": 2,
                "marks": [],
            },
        )
        ann_legacy = client.get(f"/api/study/books/{book_id}/annotations/0?anchor_block_index=0&prefetch=0").get_json()
        self.assertEqual(ann_legacy["page_ranges"], expected_ranges)
        self.assertEqual(ann_legacy["completed_pages"], list(range(len(expected_chunks))))


if __name__ == "__main__":
    unittest.main()
