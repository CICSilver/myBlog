import io
from pathlib import Path
import tempfile
import time
import unittest
import zipfile

from app.study_epub import (
    EpubError,
    clean_filename_title,
    read_epub_asset,
    render_epub_chapter,
    validate_and_inspect_epub,
)


PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
JPG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 24
SVG_BYTES = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><circle cx="5" cy="5" r="4"/></svg>'


def build_epub_bytes(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            if isinstance(content, str):
                zf.writestr(name, content.encode("utf-8"))
            else:
                zf.writestr(name, content)
    return buf.getvalue()


def make_epub2_bytes():
    container_xml = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>"""

    opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="BookId">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>山居笔记</dc:title>
    <dc:creator>甲作者</dc:creator>
    <dc:creator>乙作者</dc:creator>
    <dc:language>zh-CN</dc:language>
    <meta name="cover" content="cover.jpg"/>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="cover-img" href="Images/cover.jpg" media-type="image/jpeg"/>
    <item id="fig-svg" href="Images/diagram.svg" media-type="image/svg+xml"/>
    <item id="chap1" href="Text/%E7%AC%AC%E4%B8%80%E7%AB%A0%20%E5%BA%8F.xhtml" media-type="application/xhtml+xml"/>
    <item id="chap2" href="Text/chap2.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx">
    <itemref idref="chap1"/>
    <itemref idref="chap2"/>
  </spine>
</package>"""

    ncx = """<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <navMap>
    <navPoint id="n1" playOrder="1">
      <navLabel><text>卷一·山中</text></navLabel>
      <content src="Text/%E7%AC%AC%E4%B8%80%E7%AB%A0%20%E5%BA%8F.xhtml"/>
      <navPoint id="n2" playOrder="2">
        <navLabel><text>第一节 小记</text></navLabel>
        <content src="Text/chap2.xhtml#sec1"/>
      </navPoint>
    </navPoint>
  </navMap>
</ncx>"""

    chap1 = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:xlink="http://www.w3.org/1999/xlink">
<head>
  <title>序</title>
  <link rel="stylesheet" href="../Styles/main.css"/>
  <style>body { color: red; }</style>
  <script>window.evil = 1;</script>
</head>
<body>
  <svg viewBox="0 0 100 100"><path d="M0 0"/><image xlink:href="../Images/cover.jpg"/></svg>
  <h1 id="top-title" style="color:black" onclick="alert(1)">卷一开篇</h1>
  <p style="font-size:20px" onmouseover="evil()">春山多胜事，赏玩夜忘归。<a href="chap2.xhtml#sec1">前往下节</a></p>
  <blockquote><p>嵌套引文只计一次块索引</p></blockquote>
  <ul><li>列表项一</li><li><p>列表嵌套段落</p></li></ul>
  <p><a href="https://example.com/ref">外部注释</a> <a href="javascript:alert(1)">危险脚本链接</a> <a href="#top-title">回顶部</a></p>
  <p><img src="../Images/diagram.svg" alt="示意图"/></p>
  <iframe src="https://evil.invalid"></iframe>
  <form><input type="text"/></form>
  <script>alert("xss")</script>
</body>
</html>"""

    chap2 = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>第二章</title></head>
<body>
  <h2 id="sec1">第一节 小记</h2>
  <table><tr><th colspan="2">表头</th></tr><tr><td>甲</td><td rowspan="1">乙</td></tr></table>
</body>
</html>"""

    return build_epub_bytes({
        "mimetype": "application/epub+zip",
        "META-INF/container.xml": container_xml,
        "OEBPS/content.opf": opf,
        "OEBPS/toc.ncx": ncx,
        "OEBPS/Images/cover.jpg": JPG_BYTES,
        "OEBPS/Images/diagram.svg": SVG_BYTES,
        "OEBPS/Text/第一章 序.xhtml": chap1,
        "OEBPS/Text/chap2.xhtml": chap2,
    })


def make_epub3_bytes(omit_title=False, omit_toc=False):
    container_xml = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="package.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>"""

    title_xml = "" if omit_title else "<dc:title>数字书斋</dc:title>"
    nav_manifest = "" if omit_toc else '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    {title_xml}
    <dc:creator>测试作者</dc:creator>
    <dc:language>zh</dc:language>
  </metadata>
  <manifest>
    {nav_manifest}
    <item id="cov" href="cover.png" media-type="image/png" properties="cover-image"/>
    <item id="preface" href="preface.xhtml" media-type="application/xhtml+xml"/>
    <item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>
    <item id="notes" href="notes.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine>
    <itemref idref="preface" linear="no"/>
    <itemref idref="c1"/>
    <itemref idref="notes" linear="no"/>
  </spine>
</package>"""

    nav = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<body>
  <nav epub:type="toc">
    <ol>
      <li><a href="c1.xhtml">第一章 正文</a>
        <ol><li><a href="c1.xhtml#p2">二级小节</a></li></ol>
      </li>
    </ol>
  </nav>
</body>
</html>"""

    c1 = """<html xmlns="http://www.w3.org/1999/xhtml"><body><h1>第一章 正文</h1><p id="p2">正文内容<a href="notes.xhtml#fn1">[1]</a>。</p></body></html>"""
    preface = """<html xmlns="http://www.w3.org/1999/xhtml"><body><svg viewBox="0 0 100 100"><image xlink:href="cover.png"/></svg></body></html>"""
    notes = """<html xmlns="http://www.w3.org/1999/xhtml"><body><h2>尾注</h2><p id="fn1">第一条尾注内容。</p></body></html>"""

    entries = {
        "META-INF/container.xml": container_xml,
        "package.opf": opf,
        "cover.png": PNG_BYTES,
        "preface.xhtml": preface,
        "c1.xhtml": c1,
        "notes.xhtml": notes,
    }
    if not omit_toc:
        entries["nav.xhtml"] = nav
    return build_epub_bytes(entries)


class StudyEpubTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_clean_filename_title_strips_extension_and_library_tails(self):
        self.assertEqual(
            clean_filename_title("人间草木 (汪曾祺著) (Z-Library).epub"),
            "人间草木 (汪曾祺著)",
        )
        self.assertEqual(
            clean_filename_title("存在与时间 ([德] 马丁·海德格尔) (z-library.sk, 1lib.sk, z-lib.sk).epub"),
            "存在与时间 ([德] 马丁·海德格尔)",
        )

    def test_epub2_inspection_sanitization_and_rewrites(self):
        epub_path = self.root / "book2.epub"
        epub_path.write_bytes(make_epub2_bytes())

        info = validate_and_inspect_epub(str(epub_path), fallback_filename="fallback.epub")
        self.assertEqual(info["title"], "山居笔记")
        self.assertEqual(info["author"], "甲作者 / 乙作者")
        self.assertEqual(info["language"], "zh-CN")
        self.assertEqual(info["chapter_count"], 2)
        self.assertGreater(info["total_chars"], 20)
        self.assertEqual(info["cover_ext"], ".jpg")
        self.assertEqual(info["cover_bytes"], JPG_BYTES)
        self.assertEqual(len(info["toc"]), 2)
        self.assertEqual(info["toc"][0], {"title": "卷一·山中", "spine_index": 0, "anchor": "", "level": 0})
        self.assertEqual(info["toc"][1], {"title": "第一节 小记", "spine_index": 1, "anchor": "sec1", "level": 1})

        ch0 = render_epub_chapter(str(epub_path), 0, lambda rel: f"/study/books/b1/asset/{rel}", toc=info["toc"])
        html = ch0["html"]
        self.assertEqual(ch0["title"], "卷一·山中")
        self.assertIsNone(ch0["prev_index"])
        self.assertEqual(ch0["next_index"], 1)

        # SVG image 被提取并转换为安全插图容器
        self.assertIn('<figure class="epub-cover-figure" data-block-idx="0"><img src="/study/books/b1/asset/OEBPS/Images/cover.jpg" alt="插图" loading="lazy"></figure>', html)
        self.assertNotIn("<svg", html)
        # 危险标签与内联样式/事件剥离
        self.assertNotIn("<script", html)
        self.assertNotIn("evil", html)
        self.assertNotIn("onclick", html)
        self.assertNotIn("onmouseover", html)
        self.assertNotIn("color:black", html)
        self.assertNotIn("font-size", html)
        self.assertNotIn("<iframe", html)
        self.assertNotIn("<form", html)
        # 保留安全 id，重写图片与链接
        self.assertIn('id="top-title"', html)
        self.assertIn('src="/study/books/b1/asset/OEBPS/Images/diagram.svg"', html)
        self.assertIn('href="#epub-link" data-epub-spine="1" data-epub-anchor="sec1"', html)
        self.assertIn('href="#epub-link" data-epub-spine="0" data-epub-anchor="top-title"', html)
        self.assertIn('href="https://example.com/ref" target="_blank" rel="noopener noreferrer"', html)
        self.assertNotIn("javascript:", html)
        # 块级索引连续且嵌套不重复
        self.assertEqual(ch0["block_count"], 8)
        for idx in range(8):
            self.assertIn(f'data-block-idx="{idx}"', html)
        self.assertNotIn('data-block-idx="8"', html)

        # 表格 colspan / rowspan 保留
        ch1 = render_epub_chapter(str(epub_path), 1, lambda rel: f"/study/books/b1/asset/{rel}", toc=info["toc"])
        self.assertIn('colspan="2"', ch1["html"])
        self.assertIn('rowspan="1"', ch1["html"])

    def test_epub3_nav_cover_nonlinear_endnotes_and_cover_block_index(self):
        epub_path = self.root / "book3.epub"
        epub_path.write_bytes(make_epub3_bytes())
        info = validate_and_inspect_epub(str(epub_path))
        self.assertEqual(info["title"], "数字书斋")
        self.assertEqual(info["cover_ext"], ".png")
        self.assertEqual(info["cover_bytes"], PNG_BYTES)
        # 保留 linear="no" 章节以便脚注/尾注跳转
        self.assertEqual(info["chapter_count"], 3)
        self.assertEqual(len(info["toc"]), 2)
        self.assertEqual(info["toc"][0]["level"], 0)
        self.assertEqual(info["toc"][1]["level"], 1)
        self.assertEqual(info["toc"][1]["anchor"], "p2")

        # 封面 <svg><image> 生成的 figure 拥有 block_count >= 1 与 data-block-idx="0"
        cover_ch = render_epub_chapter(str(epub_path), 0, lambda rel: f"/asset/{rel}", toc=info["toc"])
        self.assertGreaterEqual(cover_ch["block_count"], 1)
        self.assertIn('<figure class="epub-cover-figure" data-block-idx="0">', cover_ch["html"])

        # 正文中指向 nonlinear 尾注章节的脚注链接可正确解析到 spine_index=2
        main_ch = render_epub_chapter(str(epub_path), 1, lambda rel: f"/asset/{rel}", toc=info["toc"])
        self.assertIn('data-epub-spine="2"', main_ch["html"])
        self.assertIn('data-epub-anchor="fn1"', main_ch["html"])

        fallback_path = self.root / "fallback.epub"
        fallback_path.write_bytes(make_epub3_bytes(omit_title=True, omit_toc=True))
        fb_info = validate_and_inspect_epub(str(fallback_path), fallback_filename="测试书目 (Z-Library).epub")
        self.assertEqual(fb_info["title"], "测试书目")
        self.assertEqual(fb_info["toc"][0], {"title": "第 1 节", "spine_index": 0, "anchor": "", "level": 0})
        self.assertEqual(len(fb_info["toc"]), 3)

    def test_top_level_img_block_index_and_cover_candidate_limit(self):
        container_xml = """<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="content.opf"/></rootfiles></container>"""
        opf = """<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>顶层插图</dc:title></metadata>
<manifest>
  <item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>
  <item id="cover1" href="cover1.jpg" media-type="image/jpeg"/>
  <item id="cover2" href="cover2.jpg" media-type="image/jpeg"/>
  <item id="cover3" href="cover3.jpg" media-type="image/jpeg"/>
  <item id="cover4" href="cover4.jpg" media-type="image/jpeg"/>
</manifest>
<spine><itemref idref="c1"/></spine>
</package>"""
        c1 = """<html><body><div class="cover"><img src="cover4.jpg" alt="cover"/></div></body></html>"""
        epub_path = self.root / "top_img.epub"
        epub_path.write_bytes(build_epub_bytes({
            "META-INF/container.xml": container_xml,
            "content.opf": opf,
            "c1.xhtml": c1,
            # 前 3 个候选均无效，第 4 个虽有效但超过最多尝试前 3 个候选的限制
            "cover1.jpg": b"bad1",
            "cover2.jpg": b"bad2",
            "cover3.jpg": b"bad3",
            "cover4.jpg": JPG_BYTES,
        }))
        info = validate_and_inspect_epub(str(epub_path))
        self.assertIsNone(info["cover_bytes"])
        ch0 = render_epub_chapter(str(epub_path), 0, lambda rel: f"/asset/{rel}", toc=info["toc"])
        self.assertEqual(ch0["block_count"], 1)
        self.assertIn('data-block-idx="0"', ch0["html"])

    def test_gb18030_chapter_decode_fallback(self):
        container_xml = """<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="content.opf"/></rootfiles></container>"""
        opf = """<package xmlns="http://www.idpf.org/2007/opf" version="2.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>旧编码</dc:title></metadata><manifest><item id="c1" href="c1.html" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="c1"/></spine></package>"""
        gb_html = "<html><body><h1>中文编码测试</h1><p>秋风吹渭水，落叶满长安。</p></body></html>".encode("gb18030")
        epub_path = self.root / "gb.epub"
        epub_path.write_bytes(build_epub_bytes({
            "META-INF/container.xml": container_xml,
            "content.opf": opf,
            "c1.html": gb_html,
        }))
        ch = render_epub_chapter(str(epub_path), 0, lambda rel: rel)
        self.assertIn("秋风吹渭水", ch["html"])

    def test_security_rejections_and_asset_guards(self):
        # 非 ZIP
        bad_file = self.root / "not_zip.epub"
        bad_file.write_bytes(b"not a zip at all")
        with self.assertRaises(EpubError):
            validate_and_inspect_epub(str(bad_file))

        # 路径穿越条目
        traversal_epub = self.root / "traversal.epub"
        traversal_epub.write_bytes(build_epub_bytes({
            "META-INF/container.xml": "<container/>",
            "../../etc/passwd": b"root:x:0:0",
        }))
        with self.assertRaises(EpubError):
            validate_and_inspect_epub(str(traversal_epub))

        # 超过 4000 条目
        many_path = self.root / "many.epub"
        with zipfile.ZipFile(many_path, "w") as zf:
            for idx in range(4005):
                zf.writestr(f"f/{idx}.txt", b"x")
        with self.assertRaises(EpubError):
            validate_and_inspect_epub(str(many_path))

        # 资源读取穿越与白名单校验
        epub_path = self.root / "book2.epub"
        epub_path.write_bytes(make_epub2_bytes())
        payload, mime, is_svg = read_epub_asset(str(epub_path), "OEBPS/Images/diagram.svg")
        self.assertEqual(payload, SVG_BYTES)
        self.assertEqual(mime, "image/svg+xml")
        self.assertTrue(is_svg)

        with self.assertRaises(EpubError):
            read_epub_asset(str(epub_path), "../OEBPS/Images/cover.jpg")
        with self.assertRaises(EpubError):
            read_epub_asset(str(epub_path), "OEBPS/Text/chap2.xhtml")

        # 越界章节索引
        with self.assertRaises(EpubError):
            render_epub_chapter(str(epub_path), 99, lambda rel: rel)

    def test_real_local_epubs_if_present(self):
        books_dir = Path(r"D:\docs\书")
        if not books_dir.is_dir():
            self.skipTest("Local sample EPUB directory D:\\docs\\书 does not exist")
        epub_files = sorted(books_dir.glob("*.epub"))
        if not epub_files:
            self.skipTest("No sample EPUB files found under D:\\docs\\书")

        for epub_file in epub_files:
            t0 = time.perf_counter()
            info = validate_and_inspect_epub(str(epub_file), fallback_filename=epub_file.name)
            elapsed = time.perf_counter() - t0
            self.assertLess(elapsed, 2.5, f"{epub_file.name} 解析耗时过长: {elapsed:.2f}s")
            self.assertTrue(info["title"])
            self.assertGreater(info["chapter_count"], 0)
            self.assertTrue(info["toc"])
            self.assertIsNotNone(info["cover_bytes"], f"{epub_file.name} 应提取到封面")

            sample_indices = sorted({0, info["chapter_count"] // 2, info["chapter_count"] - 1})
            for idx in sample_indices:
                chapter = render_epub_chapter(
                    str(epub_file),
                    idx,
                    lambda rel, name=epub_file.name: f"/study/books/sample/asset/{rel}",
                    toc=info["toc"],
                )
                self.assertEqual(chapter["spine_index"], idx)
                self.assertNotIn("<script", chapter["html"].lower())


if __name__ == "__main__":
    unittest.main()
