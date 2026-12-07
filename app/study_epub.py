"""纯 Python 标准库实现的 EPUB 解析、安全消毒与按章渲染模块。"""

from html import escape, unescape
from html.parser import HTMLParser
import os
import posixpath
import re
import shutil
import tempfile
from urllib.parse import unquote, urldefrag, urlparse
import xml.etree.ElementTree as ET
import zipfile


MAX_ZIP_ENTRIES = 4000
MAX_ENTRY_UNCOMPRESSED_BYTES = 15 * 1024 * 1024
MAX_TOTAL_TEXT_BYTES = 80 * 1024 * 1024
MAX_COVER_BYTES = 10 * 1024 * 1024
MAX_ASSET_BYTES = 15 * 1024 * 1024

ALLOWED_ASSET_MIMETYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}

DROP_SUBTREE_TAGS = frozenset({
    "head",
    "script",
    "style",
    "iframe",
    "object",
    "embed",
    "applet",
    "form",
    "input",
    "button",
    "textarea",
    "select",
    "noscript",
    "template",
    "link",
    "meta",
    "base",
})

ALLOWED_TAGS = frozenset({
    "h1", "h2", "h3", "h4", "h5", "h6",
    "p", "div", "section", "article", "aside", "header", "footer", "blockquote",
    "ul", "ol", "li", "dl", "dt", "dd",
    "em", "strong", "b", "i", "u", "s", "del", "ins", "sup", "sub", "small", "mark",
    "br", "hr",
    "figure", "figcaption", "img",
    "table", "thead", "tbody", "tfoot", "tr", "th", "td", "caption",
    "pre", "code", "span", "a", "ruby", "rt", "rp", "q", "cite", "abbr",
})

VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr", "image",
})

BLOCK_INDEX_TAGS = frozenset({
    "p", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6",
    "figure", "pre", "table", "li",
})

_RE_REDUNDANT_TAIL = re.compile(
    r"\s*[\(（][^()（）]*(?:z-?lib(?:rary)?|1lib|anna'?s\s*archive|libgen)[^()（）]*[\)）]\s*$",
    re.IGNORECASE,
)
_RE_DROP_XML_HEAD = re.compile(
    r"<(head|script|style)\b[^>]*>.*?</\1>",
    re.IGNORECASE | re.DOTALL,
)
_RE_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_RE_TAG = re.compile(r"<[^>]+>")
_RE_WHITESPACE = re.compile(r"\s+")
_RE_ENTITY_DECL = re.compile(rb"<!ENTITY\b", re.IGNORECASE)
_RE_DOCTYPE = re.compile(r"<!DOCTYPE\b[^>]*>", re.IGNORECASE)
_RE_SAFE_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,120}$")


class EpubError(ValueError):
    """非法、损坏或不安全的 EPUB 文件异常。"""


def clean_filename_title(filename):
    """清理文件名后缀与常见下载站冗余括号尾巴，用于兜底书名。"""
    base = os.path.basename((filename or "").strip())
    if base.lower().endswith(".epub"):
        base = base[:-5]
    cleaned = base.strip()
    while cleaned:
        updated = _RE_REDUNDANT_TAIL.sub("", cleaned).strip()
        if updated == cleaned:
            break
        cleaned = updated
    return cleaned or base.strip() or "未命名书籍"


def _normalize_zip_path(raw_path):
    """规范化 ZIP 内部相对路径，严格拦截绝对路径与父目录穿越。"""
    if not isinstance(raw_path, str):
        raise EpubError("无效的压缩包路径。")
    path = raw_path.strip().replace("\\", "/")
    if not path or "\x00" in path or path.startswith("/"):
        raise EpubError("检测到非法的压缩包路径。")
    parts = [part for part in path.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise EpubError("检测到非法的路径穿越。")
    normalized = posixpath.normpath("/".join(parts))
    if not normalized or normalized in (".", "..") or normalized.startswith("/") or normalized.startswith("../"):
        raise EpubError("检测到非法的路径穿越。")
    return normalized


def _resolve_relative_zip_path(base_dir, raw_rel):
    """基于 ZIP 内目录规范化相对引用路径，允许合法的 ../ 回退但不允许逃出根目录。"""
    if not isinstance(raw_rel, str):
        raise EpubError("无效的相对路径。")
    clean_rel = unquote(raw_rel).strip().replace("\\", "/")
    if not clean_rel or "\x00" in clean_rel or clean_rel.startswith("/"):
        raise EpubError("检测到非法的相对路径。")
    combined = clean_rel if not base_dir or base_dir == "." else f"{base_dir}/{clean_rel}"
    normalized = posixpath.normpath(combined)
    if (
        not normalized
        or normalized in (".", "..")
        or normalized.startswith("/")
        or normalized.startswith("../")
    ):
        raise EpubError("检测到非法的路径穿越。")
    return _normalize_zip_path(normalized)


def _open_epub_zip(file_path):
    """打开并执行 ZIP 结构基础安全检查。"""
    if not file_path or not os.path.isfile(file_path):
        raise EpubError("EPUB 文件不存在。")
    try:
        if not zipfile.is_zipfile(file_path):
            raise EpubError("文件不是有效的 EPUB/ZIP 压缩包。")
        zf = zipfile.ZipFile(file_path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise EpubError("无法读取 EPUB 压缩包。") from exc

    try:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise EpubError("EPUB 内包含过多文件条目，已拒绝解析。")
        entry_map = {}
        for info in infos:
            if info.is_dir():
                continue
            raw_name = (info.filename or "").replace("\\", "/")
            if not raw_name or raw_name.startswith("/") or ".." in raw_name.split("/"):
                raise EpubError("EPUB 包含不安全的文件路径。")
            norm_name = _normalize_zip_path(raw_name)
            if norm_name not in entry_map:
                entry_map[norm_name] = info
        return zf, entry_map
    except Exception:
        zf.close()
        raise


def _read_zip_entry(
    zf,
    entry_map,
    path,
    max_bytes=MAX_ENTRY_UNCOMPRESSED_BYTES,
    text_tracker=None,
    total_limit=MAX_TOTAL_TEXT_BYTES,
):
    """按字节上限流式读取 ZIP 条目，防止伪造头部尺寸的 Zip Bomb。"""
    norm_path = _normalize_zip_path(path)
    info = entry_map.get(norm_path)
    if info is None:
        unquoted_path = _normalize_zip_path(unquote(norm_path))
        info = entry_map.get(unquoted_path)
    if info is None:
        raise EpubError(f"EPUB 缺少必需条目：{norm_path}")
    if info.file_size > max_bytes:
        raise EpubError("EPUB 单条目解压体积超出安全限制。")
    if text_tracker is not None and text_tracker[0] + info.file_size > total_limit:
        raise EpubError("EPUB 解压总体积超出安全限制。")

    chunks = []
    total = 0
    try:
        with zf.open(info, "r") as stream:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise EpubError("EPUB 单条目实际解压体积超出安全限制。")
                if text_tracker is not None:
                    text_tracker[0] += len(chunk)
                    if text_tracker[0] > total_limit:
                        raise EpubError("EPUB 解压总体积超出安全限制。")
                chunks.append(chunk)
    except EpubError:
        raise
    except (zipfile.BadZipFile, RuntimeError, OSError, ValueError) as exc:
        raise EpubError(f"读取 EPUB 条目失败：{norm_path}") from exc

    return b"".join(chunks)


def _decode_text(payload):
    """兼容 UTF-8-SIG / UTF-8 / GB18030 解码回退。"""
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return payload.decode(encoding)
        except UnicodeDecodeError:
            continue
    return payload.decode("utf-8", errors="replace")


def _parse_xml_bytes(payload):
    """安全解析 XML 字节，禁止 ENTITY 声明并兼容含 DOCTYPE 的文档。"""
    if _RE_ENTITY_DECL.search(payload):
        raise EpubError("EPUB XML 包含不安全的 ENTITY 声明。")
    text = _decode_text(payload).lstrip()
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        cleaned = _RE_DOCTYPE.sub("", text)
        try:
            return ET.fromstring(cleaned)
        except ET.ParseError as exc:
            raise EpubError("EPUB XML 结构损坏，无法解析。") from exc


def _local_tag(tag):
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    if ":" in tag:
        return tag.rsplit(":", 1)[1].lower()
    return tag.lower()


def _detect_cover_ext(payload):
    """校验图片文件头魔数，仅允许常见安全栅格封面格式。"""
    if not payload or len(payload) > MAX_COVER_BYTES:
        return ""
    if payload.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if payload.startswith(b"GIF87a") or payload.startswith(b"GIF89a"):
        return ".gif"
    if len(payload) >= 12 and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        return ".webp"
    return ""


def _parse_opf_and_spine(zf, entry_map, text_tracker):
    """解析 container.xml、OPF 元数据、manifest 和 spine 章节列表。"""
    container_bytes = _read_zip_entry(zf, entry_map, "META-INF/container.xml", text_tracker=text_tracker)
    container_root = _parse_xml_bytes(container_bytes)

    opf_path = None
    for elem in container_root.iter():
        if _local_tag(elem.tag) == "rootfile":
            candidate = elem.attrib.get("full-path") or elem.attrib.get("full_path")
            if candidate:
                opf_path = _normalize_zip_path(unquote(candidate))
                break
    if not opf_path:
        raise EpubError("META-INF/container.xml 缺少 rootfile 路径。")

    opf_dir = posixpath.dirname(opf_path)
    opf_bytes = _read_zip_entry(zf, entry_map, opf_path, text_tracker=text_tracker)
    opf_root = _parse_xml_bytes(opf_bytes)

    titles = []
    creators = []
    languages = []
    meta_cover_candidates = []

    manifest_by_id = {}
    manifest_items = []
    spine_refs = []
    spine_toc_id = ""

    for elem in opf_root.iter():
        tag = _local_tag(elem.tag)
        if tag == "title":
            val = _RE_WHITESPACE.sub(" ", "".join(elem.itertext())).strip()
            if val:
                titles.append(val)
        elif tag == "creator":
            val = _RE_WHITESPACE.sub(" ", "".join(elem.itertext())).strip()
            if val:
                creators.append(val)
        elif tag == "language":
            val = _RE_WHITESPACE.sub(" ", "".join(elem.itertext())).strip()
            if val:
                languages.append(val)
        elif tag == "meta":
            name_attr = (elem.attrib.get("name") or elem.attrib.get("property") or "").strip().lower()
            content_attr = (elem.attrib.get("content") or "".join(elem.itertext())).strip()
            if name_attr == "cover" and content_attr:
                meta_cover_candidates.append(content_attr)
        elif tag == "item":
            item_id = (elem.attrib.get("id") or "").strip()
            raw_href = (elem.attrib.get("href") or "").strip()
            media_type = (elem.attrib.get("media-type") or "").strip().lower()
            properties = (elem.attrib.get("properties") or "").strip().lower()
            if not raw_href:
                continue
            try:
                resolved_path = _resolve_relative_zip_path(opf_dir, raw_href)
            except EpubError:
                continue
            item_info = {
                "id": item_id,
                "raw_href": raw_href,
                "path": resolved_path,
                "media_type": media_type,
                "properties": properties.split(),
            }
            manifest_items.append(item_info)
            if item_id:
                manifest_by_id[item_id] = item_info
        elif tag == "spine":
            spine_toc_id = (elem.attrib.get("toc") or "").strip()
        elif tag == "itemref":
            idref = (elem.attrib.get("idref") or "").strip()
            linear = (elem.attrib.get("linear") or "yes").strip().lower()
            if idref:
                spine_refs.append((idref, linear))

    spine_paths = []
    for idref, _linear in spine_refs:
        item = manifest_by_id.get(idref)
        if item and item["path"] in entry_map:
            spine_paths.append(item["path"])
    if not spine_paths:
        raise EpubError("EPUB 未包含有效章节内容。")

    return {
        "opf_dir": opf_dir,
        "titles": titles,
        "creators": creators,
        "languages": languages,
        "meta_cover_candidates": meta_cover_candidates,
        "manifest_by_id": manifest_by_id,
        "manifest_items": manifest_items,
        "spine_toc_id": spine_toc_id,
        "spine_paths": spine_paths,
    }


def _is_image_manifest_item(item):
    if not item:
        return False
    if item["media_type"].startswith("image/"):
        return item["media_type"] != "image/svg+xml"
    _, ext = posixpath.splitext(item["path"].lower())
    return ext in (".jpg", ".jpeg", ".png", ".gif", ".webp")


def _extract_cover(zf, entry_map, parsed_opf):
    """按优先级提取 EPUB 封面图片并校验文件头魔数。"""
    candidates = []
    seen_paths = set()

    def add_candidate(item):
        if item and _is_image_manifest_item(item) and item["path"] not in seen_paths:
            seen_paths.add(item["path"])
            candidates.append(item["path"])

    # 1) EPUB 3 properties="cover-image"
    for item in parsed_opf["manifest_items"]:
        if "cover-image" in item["properties"]:
            add_candidate(item)

    # 2) OPF <meta name="cover" content="..."/> (兼容 id 和 href/basename)
    for target in parsed_opf["meta_cover_candidates"]:
        target_unquoted = unquote(target).strip()
        add_candidate(parsed_opf["manifest_by_id"].get(target))
        add_candidate(parsed_opf["manifest_by_id"].get(target_unquoted))
        target_lower = target_unquoted.lower()
        for item in parsed_opf["manifest_items"]:
            raw_lower = unquote(item["raw_href"]).lower()
            base_lower = posixpath.basename(item["path"]).lower()
            if raw_lower == target_lower or base_lower == target_lower or item["path"].lower() == target_lower:
                add_candidate(item)

    # 3) manifest id 或 href 含 cover 且为图片
    cover_named_items = []
    for item in parsed_opf["manifest_items"]:
        if _is_image_manifest_item(item):
            id_lower = item["id"].lower()
            base_lower = posixpath.basename(item["path"]).lower()
            if "cover" in id_lower or "cover" in base_lower:
                # 优先选择标准 cover.*，把 slim/thumb 等变体排后面
                penalty = 1 if any(word in base_lower for word in ("slim", "thumb", "small")) else 0
                cover_named_items.append((penalty, len(base_lower), item))
    cover_named_items.sort(key=lambda entry: (entry[0], entry[1]))
    for _, _, item in cover_named_items:
        add_candidate(item)

    cover_tracker = [0]
    for path in candidates[:3]:
        if path not in entry_map or cover_tracker[0] >= MAX_COVER_BYTES:
            continue
        try:
            payload = _read_zip_entry(
                zf,
                entry_map,
                path,
                max_bytes=MAX_COVER_BYTES,
                text_tracker=cover_tracker,
                total_limit=MAX_COVER_BYTES,
            )
        except EpubError:
            continue
        ext = _detect_cover_ext(payload)
        if ext:
            return payload, ext

    return None, ""


class _NavTocParser(HTMLParser):
    """解析 EPUB 3 nav 文档中的嵌套目录。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.toc_entries = []
        self.fallback_entries = []
        self._in_nav = False
        self._nav_depth = 0
        self._nav_is_toc = False
        self._ol_depth = 0
        self._in_anchor = False
        self._current_href = ""
        self._current_text = []

    def handle_starttag(self, tag, attrs):
        tag_lower = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag_lower == "nav":
            if not self._in_nav:
                self._in_nav = True
                self._nav_depth = 1
                epub_type = (
                    attr_map.get("epub:type")
                    or attr_map.get("type")
                    or attr_map.get("role")
                    or ""
                ).lower()
                self._nav_is_toc = "toc" in epub_type.split() or "doc-toc" in epub_type.split()
                self._ol_depth = 0
            else:
                self._nav_depth += 1
            return

        if not self._in_nav:
            return

        if tag_lower in ("ol", "ul"):
            self._ol_depth += 1
        elif tag_lower == "a" and not self._in_anchor:
            self._in_anchor = True
            self._current_href = attr_map.get("href", "").strip()
            self._current_text = []

    def handle_endtag(self, tag):
        tag_lower = tag.lower()
        if not self._in_nav:
            return
        if tag_lower == "nav":
            self._nav_depth -= 1
            if self._nav_depth <= 0:
                self._in_nav = False
                self._nav_is_toc = False
                self._ol_depth = 0
                self._in_anchor = False
        elif tag_lower in ("ol", "ul"):
            if self._ol_depth > 0:
                self._ol_depth -= 1
        elif tag_lower == "a" and self._in_anchor:
            title = _RE_WHITESPACE.sub(" ", "".join(self._current_text)).strip()
            if title and self._current_href:
                entry = {
                    "title": title,
                    "href": self._current_href,
                    "level": max(0, self._ol_depth - 1),
                }
                if self._nav_is_toc:
                    self.toc_entries.append(entry)
                elif not self.toc_entries:
                    self.fallback_entries.append(entry)
            self._in_anchor = False
            self._current_href = ""
            self._current_text = []

    def handle_data(self, data):
        if self._in_nav and self._in_anchor:
            self._current_text.append(data)


def _resolve_toc_target(base_dir, raw_href, spine_index_by_path):
    """解析 TOC 链接到 (spine_index, anchor)。"""
    clean_href = (raw_href or "").strip()
    if not clean_href or clean_href.startswith("#"):
        return None, clean_href.lstrip("#")
    path_part, anchor = urldefrag(clean_href)
    if not path_part:
        return None, anchor
    try:
        resolved = _resolve_relative_zip_path(base_dir, path_part)
    except EpubError:
        return None, ""
    spine_idx = spine_index_by_path.get(resolved)
    if spine_idx is None:
        return None, ""
    return spine_idx, anchor


def _parse_ncx_navpoints(parent_elem, level, base_dir, spine_index_by_path, out):
    for child in parent_elem:
        if _local_tag(child.tag) != "navpoint":
            continue
        title = ""
        src = ""
        for sub in child:
            sub_tag = _local_tag(sub.tag)
            if sub_tag == "navlabel":
                for text_node in sub:
                    if _local_tag(text_node.tag) == "text":
                        title = _RE_WHITESPACE.sub(" ", "".join(text_node.itertext())).strip()
                        if title:
                            break
            elif sub_tag == "content":
                src = (sub.attrib.get("src") or "").strip()
        if title and src:
            spine_idx, anchor = _resolve_toc_target(base_dir, src, spine_index_by_path)
            if spine_idx is not None:
                out.append({
                    "title": title,
                    "spine_index": spine_idx,
                    "anchor": anchor,
                    "level": level,
                })
        _parse_ncx_navpoints(child, level + 1, base_dir, spine_index_by_path, out)


def _extract_toc(zf, entry_map, parsed_opf, text_tracker):
    """解析 EPUB 3 nav 或 EPUB 2 ncx 目录，空目录时按 spine 兜底生成。"""
    spine_paths = parsed_opf["spine_paths"]
    spine_index_by_path = {path: idx for idx, path in enumerate(spine_paths)}
    toc = []

    # 1) 优先 EPUB 3 nav
    nav_item = next(
        (item for item in parsed_opf["manifest_items"] if "nav" in item["properties"]),
        None,
    )
    if nav_item and nav_item["path"] in entry_map:
        try:
            nav_bytes = _read_zip_entry(zf, entry_map, nav_item["path"], text_tracker=text_tracker)
            parser = _NavTocParser()
            parser.feed(_decode_text(nav_bytes))
            parser.close()
            raw_entries = parser.toc_entries or parser.fallback_entries
            nav_dir = posixpath.dirname(nav_item["path"])
            for entry in raw_entries:
                spine_idx, anchor = _resolve_toc_target(nav_dir, entry["href"], spine_index_by_path)
                if spine_idx is not None:
                    toc.append({
                        "title": entry["title"],
                        "spine_index": spine_idx,
                        "anchor": anchor,
                        "level": entry["level"],
                    })
        except EpubError:
            toc = []

    # 2) 回退 EPUB 2 ncx
    if not toc:
        ncx_item = None
        if parsed_opf["spine_toc_id"]:
            ncx_item = parsed_opf["manifest_by_id"].get(parsed_opf["spine_toc_id"])
        if ncx_item is None:
            ncx_item = next(
                (
                    item
                    for item in parsed_opf["manifest_items"]
                    if item["media_type"] == "application/x-dtbncx+xml"
                ),
                None,
            )
        if ncx_item and ncx_item["path"] in entry_map:
            try:
                ncx_bytes = _read_zip_entry(zf, entry_map, ncx_item["path"], text_tracker=text_tracker)
                ncx_root = _parse_xml_bytes(ncx_bytes)
                ncx_dir = posixpath.dirname(ncx_item["path"])
                for elem in ncx_root.iter():
                    if _local_tag(elem.tag) == "navmap":
                        _parse_ncx_navpoints(elem, 0, ncx_dir, spine_index_by_path, toc)
                        break
            except EpubError:
                toc = []

    # 3) 兜底目录
    if not toc:
        toc = [
            {
                "title": f"第 {idx + 1} 节",
                "spine_index": idx,
                "anchor": "",
                "level": 0,
            }
            for idx in range(len(spine_paths))
        ]

    return toc


def _count_visible_chars(html_text):
    """快速统计 XHTML/HTML 文本的可见非空白字符数。"""
    stripped = _RE_DROP_XML_HEAD.sub(" ", html_text)
    stripped = _RE_COMMENT.sub(" ", stripped)
    stripped = _RE_TAG.sub(" ", stripped)
    text = unescape(stripped)
    return len(_RE_WHITESPACE.sub("", text))


def validate_and_inspect_epub(file_path, fallback_filename=""):
    """校验 EPUB 安全性并提取元数据、封面、目录与各章字数统计。"""
    zf, entry_map = _open_epub_zip(file_path)
    text_tracker = [0]
    try:
        parsed_opf = _parse_opf_and_spine(zf, entry_map, text_tracker)
        cover_bytes, cover_ext = _extract_cover(zf, entry_map, parsed_opf)
        toc = _extract_toc(zf, entry_map, parsed_opf, text_tracker)

        spine_char_counts = []
        for chapter_path in parsed_opf["spine_paths"]:
            chapter_bytes = _read_zip_entry(zf, entry_map, chapter_path, text_tracker=text_tracker)
            spine_char_counts.append(_count_visible_chars(_decode_text(chapter_bytes)))

        title = parsed_opf["titles"][0] if parsed_opf["titles"] else clean_filename_title(fallback_filename)
        author = " / ".join(parsed_opf["creators"]) if parsed_opf["creators"] else ""
        language = parsed_opf["languages"][0] if parsed_opf["languages"] else ""

        return {
            "title": title,
            "author": author,
            "language": language,
            "chapter_count": len(parsed_opf["spine_paths"]),
            "total_chars": sum(spine_char_counts),
            "spine_char_counts": spine_char_counts,
            "spine_paths": parsed_opf["spine_paths"],
            "toc": toc,
            "cover_bytes": cover_bytes,
            "cover_ext": cover_ext,
        }
    finally:
        zf.close()


class _ChapterSanitizerParser(HTMLParser):
    """严格白名单 XHTML/HTML 纸墨语义消毒与块级索引注入器。"""

    def __init__(self, chapter_dir, spine_index, spine_index_by_path, entry_map, asset_url_builder):
        super().__init__(convert_charrefs=True)
        self.chapter_dir = chapter_dir
        self.spine_index = spine_index
        self.spine_index_by_path = spine_index_by_path
        self.entry_map = entry_map
        self.asset_url_builder = asset_url_builder

        self.parts = []
        self.text_parts = []
        self.block_count = 0
        self.first_heading = ""

        self._drop_depth = 0
        self._svg_depth = 0
        self._in_body = False
        self._has_body_tag = False
        self._open_stack = []  # list of (tag, is_block_counted)
        self._block_nesting = 0
        self._heading_capture_tag = None
        self._heading_buffer = []

    def _emit_visible_text(self, text):
        if text:
            self.parts.append(escape(text, quote=False))
            self.text_parts.append(text)
            if self._heading_capture_tag is not None:
                self._heading_buffer.append(text)

    def _resolve_asset_url(self, raw_src):
        src = (raw_src or "").strip()
        if not src:
            return None
        parsed = urlparse(src)
        if parsed.scheme or src.startswith("//"):
            return None
        clean_part, _ = urldefrag(src)
        if not clean_part:
            return None
        try:
            zip_rel = _resolve_relative_zip_path(self.chapter_dir, clean_part)
        except EpubError:
            return None
        _, ext = posixpath.splitext(zip_rel.lower())
        if ext not in ALLOWED_ASSET_MIMETYPES:
            return None
        if zip_rel not in self.entry_map:
            return None
        return self.asset_url_builder(zip_rel)

    def _rewrite_anchor_attrs(self, attr_map):
        result = []
        safe_id = attr_map.get("id", "").strip()
        if safe_id and _RE_SAFE_ID.match(safe_id):
            result.append(("id", safe_id))

        raw_href = (attr_map.get("href") or "").strip()
        if not raw_href or any(ord(ch) < 32 for ch in raw_href):
            return result

        parsed = urlparse(raw_href)
        scheme = parsed.scheme.lower()

        if scheme in ("http", "https"):
            result.append(("href", raw_href))
            result.append(("target", "_blank"))
            result.append(("rel", "noopener noreferrer"))
            return result

        if scheme:
            # 拦截 javascript: / vbscript: / data: 等危险协议
            return result

        if raw_href.startswith("#"):
            frag = unquote(raw_href[1:]).strip()
            result.append(("href", "#epub-link"))
            result.append(("data-epub-spine", str(self.spine_index)))
            if frag:
                result.append(("data-epub-anchor", frag))
            return result

        path_part, frag = urldefrag(raw_href)
        try:
            resolved = _resolve_relative_zip_path(self.chapter_dir, path_part)
        except EpubError:
            return result

        target_spine = self.spine_index_by_path.get(resolved)
        if target_spine is None:
            return result

        result.append(("href", "#epub-link"))
        result.append(("data-epub-spine", str(target_spine)))
        if frag:
            result.append(("data-epub-anchor", unquote(frag).strip()))
        return result

    def handle_startendtag(self, tag, attrs):
        tag_lower = tag.lower()
        self.handle_starttag(tag, attrs)
        if tag_lower not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_starttag(self, tag, attrs):
        tag_lower = tag.lower()
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}

        if tag_lower == "body":
            self._has_body_tag = True
            self._in_body = True
            return

        if tag_lower in DROP_SUBTREE_TAGS:
            if tag_lower not in VOID_TAGS:
                self._drop_depth += 1
            return

        if self._drop_depth > 0:
            return

        if tag_lower == "svg":
            self._svg_depth += 1
            return

        if self._svg_depth > 0:
            if tag_lower == "image":
                raw_href = attr_map.get("xlink:href") or attr_map.get("href") or ""
                if not raw_href:
                    for k, v in attr_map.items():
                        if k.endswith(":href") and v:
                            raw_href = v
                            break
                rewritten = self._resolve_asset_url(raw_href)
                if rewritten:
                    if self._block_nesting == 0:
                        idx_attr = f' data-block-idx="{self.block_count}"'
                        self.block_count += 1
                    else:
                        idx_attr = ""
                    self.parts.append(
                        f'<figure class="epub-cover-figure"{idx_attr}>'
                        f'<img src="{escape(rewritten, quote=True)}" alt="插图" loading="lazy">'
                        f"</figure>"
                    )
            return

        if tag_lower not in ALLOWED_TAGS:
            return

        if tag_lower == "img":
            rewritten = self._resolve_asset_url(attr_map.get("src", ""))
            if not rewritten:
                return
            img_attrs = [("src", rewritten)]
            alt = attr_map.get("alt", "").strip()
            title = attr_map.get("title", "").strip()
            safe_id = attr_map.get("id", "").strip()
            if safe_id and _RE_SAFE_ID.match(safe_id):
                img_attrs.append(("id", safe_id))
            img_attrs.append(("alt", alt))
            if title:
                img_attrs.append(("title", title))
            img_attrs.append(("loading", "lazy"))
            if self._block_nesting == 0:
                img_attrs.append(("data-block-idx", str(self.block_count)))
                self.block_count += 1
            attr_str = "".join(f' {k}="{escape(v, quote=True)}"' for k, v in img_attrs)
            self.parts.append(f"<img{attr_str}>")
            return

        out_attrs = []
        if tag_lower == "a":
            out_attrs = self._rewrite_anchor_attrs(attr_map)
        else:
            safe_id = attr_map.get("id", "").strip()
            if safe_id and _RE_SAFE_ID.match(safe_id):
                out_attrs.append(("id", safe_id))
            if tag_lower in ("th", "td"):
                for span_key in ("colspan", "rowspan"):
                    raw_val = attr_map.get(span_key, "").strip()
                    if raw_val.isdigit() and 1 <= int(raw_val) <= 100:
                        out_attrs.append((span_key, raw_val))

        is_counted_block = False
        if tag_lower in BLOCK_INDEX_TAGS:
            if self._block_nesting == 0:
                out_attrs.append(("data-block-idx", str(self.block_count)))
                self.block_count += 1
            self._block_nesting += 1
            is_counted_block = True

        attr_str = "".join(f' {k}="{escape(v, quote=True)}"' for k, v in out_attrs)
        self.parts.append(f"<{tag_lower}{attr_str}>")

        if tag_lower not in VOID_TAGS:
            self._open_stack.append((tag_lower, is_counted_block))
            if not self.first_heading and tag_lower in ("h1", "h2", "h3") and self._heading_capture_tag is None:
                self._heading_capture_tag = tag_lower
                self._heading_buffer = []

    def handle_endtag(self, tag):
        tag_lower = tag.lower()
        if tag_lower == "body":
            self._in_body = False
            return

        if tag_lower in DROP_SUBTREE_TAGS:
            if tag_lower not in VOID_TAGS and self._drop_depth > 0:
                self._drop_depth -= 1
            return

        if self._drop_depth > 0:
            return

        if tag_lower == "svg":
            if self._svg_depth > 0:
                self._svg_depth -= 1
            return

        if self._svg_depth > 0:
            return

        if tag_lower not in ALLOWED_TAGS or tag_lower in VOID_TAGS:
            return

        # 在堆栈中匹配关闭标签，容错非严格闭合 HTML
        match_idx = None
        for idx in range(len(self._open_stack) - 1, -1, -1):
            if self._open_stack[idx][0] == tag_lower:
                match_idx = idx
                break
        if match_idx is None:
            return

        while len(self._open_stack) > match_idx:
            open_tag, was_counted = self._open_stack.pop()
            if was_counted and self._block_nesting > 0:
                self._block_nesting -= 1
            if self._heading_capture_tag == open_tag:
                candidate = _RE_WHITESPACE.sub(" ", "".join(self._heading_buffer)).strip()
                if candidate and not self.first_heading:
                    self.first_heading = candidate
                self._heading_capture_tag = None
                self._heading_buffer = []
            self.parts.append(f"</{open_tag}>")

    def handle_data(self, data):
        if self._drop_depth > 0 or self._svg_depth > 0:
            return
        if self._has_body_tag and not self._in_body and not self._open_stack:
            return
        self._emit_visible_text(data)

    def close(self):
        super().close()
        while self._open_stack:
            open_tag, was_counted = self._open_stack.pop()
            if was_counted and self._block_nesting > 0:
                self._block_nesting -= 1
            self.parts.append(f"</{open_tag}>")

    def get_html(self):
        return "".join(self.parts).strip()

    def get_char_count(self):
        return len(_RE_WHITESPACE.sub("", "".join(self.text_parts)))


def render_epub_chapter(file_path, spine_index, asset_url_builder, toc=None):
    """按 spine 索引读取、白名单消毒并渲染指定 EPUB 章节。"""
    if isinstance(spine_index, bool) or not isinstance(spine_index, int):
        raise EpubError("章节索引必须为整数。")

    zf, entry_map = _open_epub_zip(file_path)
    text_tracker = [0]
    try:
        parsed_opf = _parse_opf_and_spine(zf, entry_map, text_tracker)
        spine_paths = parsed_opf["spine_paths"]
        total_chapters = len(spine_paths)
        if spine_index < 0 or spine_index >= total_chapters:
            raise EpubError("章节索引超出范围。")

        if toc is None:
            toc = _extract_toc(zf, entry_map, parsed_opf, text_tracker)

        chapter_path = spine_paths[spine_index]
        chapter_bytes = _read_zip_entry(zf, entry_map, chapter_path, text_tracker=text_tracker)
        chapter_html = _decode_text(chapter_bytes)

        spine_index_by_path = {path: idx for idx, path in enumerate(spine_paths)}
        parser = _ChapterSanitizerParser(
            chapter_dir=posixpath.dirname(chapter_path),
            spine_index=spine_index,
            spine_index_by_path=spine_index_by_path,
            entry_map=entry_map,
            asset_url_builder=asset_url_builder,
        )
        parser.feed(chapter_html)
        parser.close()

        toc_title = next(
            (entry["title"] for entry in toc if entry.get("spine_index") == spine_index and entry.get("title")),
            "",
        )
        chapter_title = toc_title or parser.first_heading or f"第 {spine_index + 1} 节"

        return {
            "spine_index": spine_index,
            "total_chapters": total_chapters,
            "title": chapter_title,
            "html": parser.get_html(),
            "char_count": parser.get_char_count(),
            "block_count": parser.block_count,
            "prev_index": spine_index - 1 if spine_index > 0 else None,
            "next_index": spine_index + 1 if spine_index + 1 < total_chapters else None,
        }
    finally:
        zf.close()


def read_epub_asset(file_path, asset_rel_path):
    """读取 EPUB 内安全图片资源，返回 (payload_bytes, mimetype, is_svg)。"""
    norm_path = _normalize_zip_path(unquote(asset_rel_path or ""))
    _, ext = posixpath.splitext(norm_path.lower())
    mimetype = ALLOWED_ASSET_MIMETYPES.get(ext)
    if not mimetype:
        raise EpubError("不支持的书籍图片资源格式。")

    zf, entry_map = _open_epub_zip(file_path)
    try:
        if norm_path not in entry_map:
            raise EpubError("指定的书籍资源不存在。")
        payload = _read_zip_entry(zf, entry_map, norm_path, max_bytes=MAX_ASSET_BYTES)
        return payload, mimetype, ext == ".svg"
    finally:
        zf.close()


_TEXT_BLOCK_TAGS = frozenset({
    "p", "h1", "h2", "h3", "h4", "h5", "h6",
    "blockquote", "pre", "figure", "figcaption",
    "li", "dt", "dd", "div", "section", "article",
    "aside", "header", "footer", "table",
})


class _PlainTextExtractor(HTMLParser):
    """从 EPUB 章节 XHTML/HTML 提取干净纯文本，忽略样式/脚本/SVG/媒体标签。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.first_heading = ""
        self._drop_depth = 0
        self._svg_depth = 0
        self._pre_depth = 0
        self._has_body_tag = False
        self._in_body = False
        self._open_stack = []
        self._heading_capture_tag = None
        self._heading_buffer = []

    def handle_startendtag(self, tag, attrs):
        tag_lower = tag.lower()
        self.handle_starttag(tag, attrs)
        if tag_lower not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_starttag(self, tag, attrs):
        tag_lower = tag.lower()
        if tag_lower == "body":
            self._has_body_tag = True
            self._in_body = True
            return

        if tag_lower in DROP_SUBTREE_TAGS:
            if tag_lower not in VOID_TAGS:
                self._drop_depth += 1
            return

        if self._drop_depth > 0:
            return

        if tag_lower == "svg":
            self._svg_depth += 1
            return

        if self._svg_depth > 0:
            return

        if tag_lower == "br":
            self.parts.append("\n")
            return
        if tag_lower == "hr":
            self.parts.append("\n\n")
            return
        if tag_lower == "tr":
            self.parts.append("\n")
        elif tag_lower in _TEXT_BLOCK_TAGS:
            self.parts.append("\n\n")

        if tag_lower == "pre":
            self._pre_depth += 1

        if tag_lower not in VOID_TAGS:
            self._open_stack.append(tag_lower)
            if not self.first_heading and tag_lower in ("h1", "h2", "h3") and self._heading_capture_tag is None:
                self._heading_capture_tag = tag_lower
                self._heading_buffer = []

    def handle_endtag(self, tag):
        tag_lower = tag.lower()
        if tag_lower == "body":
            self._in_body = False
            return

        if tag_lower in DROP_SUBTREE_TAGS:
            if tag_lower not in VOID_TAGS and self._drop_depth > 0:
                self._drop_depth -= 1
            return

        if self._drop_depth > 0:
            return

        if tag_lower == "svg":
            if self._svg_depth > 0:
                self._svg_depth -= 1
            return

        if self._svg_depth > 0:
            return

        if tag_lower in VOID_TAGS:
            return

        match_idx = None
        for idx in range(len(self._open_stack) - 1, -1, -1):
            if self._open_stack[idx] == tag_lower:
                match_idx = idx
                break
        if match_idx is None:
            return

        while len(self._open_stack) > match_idx:
            open_tag = self._open_stack.pop()
            if open_tag == "pre" and self._pre_depth > 0:
                self._pre_depth -= 1
            if self._heading_capture_tag == open_tag:
                candidate = _RE_WHITESPACE.sub(" ", "".join(self._heading_buffer)).strip()
                if candidate and not self.first_heading:
                    self.first_heading = candidate
                self._heading_capture_tag = None
                self._heading_buffer = []
            if open_tag in _TEXT_BLOCK_TAGS:
                self.parts.append("\n\n")
            elif open_tag == "tr":
                self.parts.append("\n")
            elif open_tag in ("td", "th"):
                self.parts.append(" ")

    def handle_data(self, data):
        if self._drop_depth > 0 or self._svg_depth > 0:
            return
        if self._has_body_tag and not self._in_body and not self._open_stack:
            return
        if not data:
            return
        if self._heading_capture_tag is not None:
            self._heading_buffer.append(data)
        if self._pre_depth > 0:
            self.parts.append(data.replace("\r\n", "\n").replace("\r", "\n"))
        else:
            self.parts.append(_RE_WHITESPACE.sub(" ", data))

    def get_text(self):
        raw = "".join(self.parts).replace("\r\n", "\n").replace("\r", "\n")
        paragraphs = []
        blank_pending = False
        for line in raw.split("\n"):
            cleaned = line.strip()
            if not cleaned:
                if paragraphs:
                    blank_pending = True
                continue
            if blank_pending and paragraphs:
                paragraphs.append("")
            paragraphs.append(cleaned)
            blank_pending = False
        return "\n".join(paragraphs).strip()


def build_toc_preview(index_text, max_lines=40, max_chars=2500):
    """截取 INDEX.md 前部摘要用于伴读首轮注入。"""
    if not index_text:
        return ""
    lines = str(index_text).replace("\r\n", "\n").split("\n")[:max_lines]
    preview = "\n".join(lines).strip()
    if len(preview) > max_chars:
        preview = preview[:max_chars].rstrip()
    return preview


def _atomic_replace_dir(tmp_dir, target_dir):
    """将临时目录原子替换至目标目录（兼容 Windows 已存在目标目录场景）。"""
    abs_target = os.path.abspath(target_dir)
    parent_dir = os.path.dirname(abs_target)
    backup_dir = None
    try:
        if os.path.exists(abs_target):
            backup_dir = tempfile.mkdtemp(prefix=".text_bundle_old_", dir=parent_dir)
            shutil.rmtree(backup_dir, ignore_errors=True)
            os.replace(abs_target, backup_dir)
        os.replace(tmp_dir, abs_target)
    except Exception:
        if backup_dir and os.path.exists(backup_dir) and not os.path.exists(abs_target):
            try:
                os.replace(backup_dir, abs_target)
            except OSError:
                pass
        raise
    finally:
        if backup_dir and os.path.exists(backup_dir):
            shutil.rmtree(backup_dir, ignore_errors=True)


def export_epub_text_bundle(epub_path, target_dir, book_title="", book_author="", toc=None):
    """仅提取 EPUB 各 spine 章节的纯文本与 INDEX.md 索引目录（不解压图片/字体/CSS）。"""
    abs_target = os.path.abspath(target_dir)
    parent_dir = os.path.dirname(abs_target)
    os.makedirs(parent_dir, exist_ok=True)

    zf, entry_map = _open_epub_zip(epub_path)
    text_tracker = [0]
    chapters_data = []
    try:
        parsed_opf = _parse_opf_and_spine(zf, entry_map, text_tracker)
        if toc is None:
            toc = _extract_toc(zf, entry_map, parsed_opf, text_tracker)

        final_title = (book_title or "").strip() or (
            parsed_opf["titles"][0] if parsed_opf["titles"] else clean_filename_title(epub_path)
        )
        final_author = (book_author or "").strip() or (
            " / ".join(parsed_opf["creators"]) if parsed_opf["creators"] else ""
        )

        spine_paths = parsed_opf["spine_paths"]
        for spine_index, chapter_path in enumerate(spine_paths):
            chapter_bytes = _read_zip_entry(zf, entry_map, chapter_path, text_tracker=text_tracker)
            chapter_html = _decode_text(chapter_bytes)

            extractor = _PlainTextExtractor()
            extractor.feed(chapter_html)
            extractor.close()

            body_text = extractor.get_text()
            toc_title = next(
                (entry["title"] for entry in toc if entry.get("spine_index") == spine_index and entry.get("title")),
                "",
            )
            chapter_title = (toc_title or extractor.first_heading or f"第 {spine_index + 1} 节").strip()
            char_count = len(_RE_WHITESPACE.sub("", body_text))
            rel_path = f"chapters/{spine_index + 1:03d}.txt"
            chapters_data.append({
                "index": spine_index + 1,
                "title": chapter_title,
                "rel_path": rel_path,
                "char_count": char_count,
                "body_text": body_text,
            })
    finally:
        zf.close()

    total_chars = sum(item["char_count"] for item in chapters_data)
    index_lines = [
        f"# 《{final_title}》文本目录索引",
        "",
        f"- 书名：{final_title}",
        f"- 作者：{final_author or '未知'}",
        f"- 总章数：{len(chapters_data)}",
        f"- 总字数：约 {total_chars} 字",
        "",
        "## 章节列表",
        "",
    ]
    for item in chapters_data:
        index_lines.append(
            f"- [{item['index']:03d}] {item['title']} ({item['rel_path']}, 约 {item['char_count']} 字)"
        )
    index_content = "\n".join(index_lines).rstrip() + "\n"
    toc_preview = build_toc_preview(index_content, max_lines=40, max_chars=2500)

    tmp_dir = tempfile.mkdtemp(prefix=".text_bundle_tmp_", dir=parent_dir)
    try:
        chapters_dir = os.path.join(tmp_dir, "chapters")
        os.makedirs(chapters_dir, exist_ok=True)
        for item in chapters_data:
            chapter_file = os.path.join(tmp_dir, item["rel_path"].replace("/", os.sep))
            header = f"# 第 {item['index']} 节 · {item['title']}\n\n"
            file_content = f"{header}{item['body_text']}\n" if item["body_text"] else header
            with open(chapter_file, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(file_content)

        index_file = os.path.join(tmp_dir, "INDEX.md")
        with open(index_file, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(index_content)

        _atomic_replace_dir(tmp_dir, abs_target)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    return {
        "text_dir": abs_target,
        "index_path": os.path.abspath(os.path.join(abs_target, "INDEX.md")),
        "chapter_count": len(chapters_data),
        "total_chars": total_chars,
        "toc_preview": toc_preview,
    }
