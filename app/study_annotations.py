"""书房阅读器「朱批圈点 · 已掌握词库 · 关联对照原著」核心纯 Python 算法与缓存模块。"""

from collections import Counter
import contextlib
import hashlib
from html.parser import HTMLParser
import json
import os
import re
import tempfile
import threading
import time

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

from app.study_epub import EpubError, VOID_TAGS, render_epub_chapter


MAX_ANNOTATION_MARKS = 28
MAX_LONG_CHAPTER_MARKS = 120
DEFAULT_CHUNKS_PER_RUN = 1
DEFAULT_PAGE_MAX_CHARS = 1150
DEFAULT_PAGE_SPLIT_THRESHOLD = 1350
DEFAULT_CHUNK_MAX_CHARS = DEFAULT_PAGE_MAX_CHARS
DEFAULT_CHUNK_SPLIT_THRESHOLD = DEFAULT_PAGE_SPLIT_THRESHOLD

_RE_WHITESPACE = re.compile(r"\s+")
_RE_PAREN_SEGMENT = re.compile(r"[\(（][^()（）]{1,40}[\)）]")
_RE_NORMALIZE_MATCH = re.compile(
    r"[\s，。、；：！？“”\"'‘’（）()《》〈〉「」『』\[\]【】—\-·…,.!?;:/\\]+"
)
_RE_QUOTED_PHRASE = re.compile(r"[“\"「『《]([^”\"」』》\n]{2,12})[”\"」』》]")
_RE_CHAPTER_PREFIX = re.compile(
    r"^(?:第\s*[零一二三四五六七八九十百千万0-9]+\s*[章节回卷节篇部]\s*[·:：\-\s]*|"
    r"(?:chapter|section)\s*\d+\s*[:.\-\s]*|"
    r"\d+(?:\.\d+)*\s*[.、:：\-\s]*)",
    re.IGNORECASE,
)
_RE_CJK_RUN = re.compile(r"[\u4e00-\u9fff]{2,}")
_RE_ASCII_WORD = re.compile(r"[A-Za-z][A-Za-z0-9\-]{2,24}")
_RE_CODE_FENCE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```\s*$", re.DOTALL | re.IGNORECASE)

_TERM_STRIP_QUOTES = "“”\"'‘’「」『』《》"

_ZH_STOPWORDS = frozenset({
    "我们", "你们", "他们", "她们", "它们", "自己", "什么", "怎么", "怎样", "为什么",
    "一个", "一种", "一些", "一样", "一直", "一般", "一切", "已经", "以后", "以前",
    "就是", "只是", "也是", "都是", "不是", "还是", "或者", "而且", "并且", "不仅",
    "因为", "所以", "如果", "虽然", "但是", "然而", "因此", "于是", "由于", "从而",
    "可以", "可能", "应该", "必须", "需要", "能够", "不会", "不能", "没有", "有着",
    "这个", "那个", "这些", "那些", "这样", "那样", "这里", "那里", "这种", "那种",
    "进行", "通过", "关于", "对于", "作为", "成为", "具有", "以及", "其中", "之间",
    "之后", "之前", "之中", "之上", "之下", "时候", "方面", "问题", "意思", "人们",
    "的话", "来说", "来看", "看来", "所谓", "也就是说", "换句话说", "事实上", "实际上",
})

_CHAPTER_LOCKS_GUARD = threading.Lock()
_CHAPTER_LOCKS = {}


def normalize_term_key(term):
    """统一去空白、去首尾引号，用于黑名单与术语去重比对。"""
    if term is None:
        return ""
    compact = _RE_WHITESPACE.sub("", str(term))
    return compact.strip(_TERM_STRIP_QUOTES)


def _strip_parens_for_key(term):
    if not term:
        return ""
    return _RE_PAREN_SEGMENT.sub("", str(term))


def _normalize_for_match(text):
    if not text:
        return ""
    return _RE_NORMALIZE_MATCH.sub("", str(text))


def _build_normalized_with_map(text):
    """返回去掉空白与常见标点后的字符串及每个字符对应的原字符串索引。"""
    norm_chars = []
    index_map = []
    for idx, ch in enumerate(text):
        if _RE_NORMALIZE_MATCH.match(ch):
            continue
        norm_chars.append(ch)
        index_map.append(idx)
    return "".join(norm_chars), index_map


class _BlockTextParser(HTMLParser):
    """提取带 data-block-idx 属性元素内的可见纯文本，对齐前端 DOM 块索引。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks = []
        self._current_block_idx = None
        self._block_tag_stack = []
        self._current_parts = []

    def _flush_block(self):
        if self._current_block_idx is None:
            return
        text = _RE_WHITESPACE.sub(" ", "".join(self._current_parts)).strip()
        if text:
            self.blocks.append({
                "block_index": self._current_block_idx,
                "text": text,
            })
        self._current_block_idx = None
        self._block_tag_stack = []
        self._current_parts = []

    def handle_startendtag(self, tag, attrs):
        tag_lower = tag.lower()
        self.handle_starttag(tag, attrs)
        if tag_lower not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_starttag(self, tag, attrs):
        tag_lower = tag.lower()
        if self._current_block_idx is None:
            if tag_lower in VOID_TAGS:
                return
            attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
            raw_idx = attr_map.get("data-block-idx", "").strip()
            if raw_idx.isdigit():
                self._current_block_idx = int(raw_idx)
                self._block_tag_stack = [tag_lower]
                self._current_parts = []
            return

        if tag_lower not in VOID_TAGS:
            self._block_tag_stack.append(tag_lower)

    def handle_endtag(self, tag):
        if self._current_block_idx is None:
            return
        tag_lower = tag.lower()
        if tag_lower in VOID_TAGS:
            return

        match_idx = None
        for idx in range(len(self._block_tag_stack) - 1, -1, -1):
            if self._block_tag_stack[idx] == tag_lower:
                match_idx = idx
                break
        if match_idx is None:
            return

        del self._block_tag_stack[match_idx:]
        if not self._block_tag_stack:
            self._flush_block()

    def handle_data(self, data):
        if self._current_block_idx is not None and data:
            self._current_parts.append(data)

    def close(self):
        super().close()
        self._flush_block()


def extract_blocks_from_html(chapter_html):
    """从 render_epub_chapter 消毒后的 HTML 提取与前端 [data-block-idx] 100% 对齐的正文块。"""
    parser = _BlockTextParser()
    parser.feed(chapter_html or "")
    parser.close()
    return parser.blocks


def extract_chapter_blocks(epub_path, spine_index, toc=None):
    """复用 render_epub_chapter 消毒结果，提取与前端 [data-block-idx] 100% 对齐的正文块。"""
    rendered = render_epub_chapter(
        epub_path,
        spine_index,
        asset_url_builder=lambda rel_path: rel_path,
        toc=toc,
    )
    blocks = extract_blocks_from_html(rendered.get("html") or "")
    return {
        "spine_index": int(spine_index),
        "title": rendered.get("title") or f"第 {int(spine_index) + 1} 节",
        "blocks": blocks,
        "total_chars": sum(len(item["text"]) for item in blocks),
    }


def build_logical_pages_from_html(chapter_html):
    """直接从消毒 HTML 提取块并按自然段切分为逻辑页摘要，零额外磁盘 IO。"""
    blocks = extract_blocks_from_html(chapter_html)
    chunks = chunk_chapter_blocks(blocks)
    return [
        {
            "page_index": idx,
            "start_block": int(chunk[0]["block_index"]),
            "end_block": int(chunk[-1]["block_index"]),
            "chars": sum(len(b.get("text") or "") for b in chunk),
        }
        for idx, chunk in enumerate(chunks)
        if chunk
    ]


def chunk_chapter_blocks(blocks, max_chars=DEFAULT_CHUNK_MAX_CHARS, split_threshold=DEFAULT_CHUNK_SPLIT_THRESHOLD):
    """对长章节按自然段边界切分为逻辑页，未超阈值则整体返回单页，并吸收章尾超短碎片页。"""
    if not blocks:
        return []
    total_chars = sum(len(item.get("text") or "") for item in blocks)
    if total_chars <= split_threshold:
        return [list(blocks)]

    chunks = []
    current_chunk = []
    current_chars = 0
    for block in blocks:
        block_len = len(block.get("text") or "")
        if current_chunk and current_chars + block_len > max_chars:
            chunks.append(current_chunk)
            current_chunk = []
            current_chars = 0
        current_chunk.append(block)
        current_chars += block_len

    if current_chunk:
        chunks.append(current_chunk)

    if len(chunks) >= 2:
        last_chars = sum(len(b.get("text") or "") for b in chunks[-1])
        prev_chars = sum(len(b.get("text") or "") for b in chunks[-2])
        if last_chars < 320 and prev_chars + last_chars <= max_chars + 400:
            chunks[-2].extend(chunks[-1])
            chunks.pop()
    return chunks


def locate_chunk_index(chunks, anchor_block_index):
    """返回 anchor_block_index 所属的逻辑页下标（0 <= idx < len(chunks)；越界夹紧到最近逻辑页）。"""
    total = len(chunks) if chunks else 0
    if total == 0 or anchor_block_index is None or isinstance(anchor_block_index, bool):
        return 0
    try:
        anchor = int(anchor_block_index)
    except (TypeError, ValueError):
        return 0

    prev_max = None
    for idx, ch in enumerate(chunks):
        if not ch:
            continue
        b_min = int(ch[0].get("block_index") or 0)
        b_max = int(ch[-1].get("block_index") or b_min)
        if b_min <= anchor <= b_max:
            return idx
        if anchor < b_min:
            if idx > 0 and prev_max is not None and abs(anchor - prev_max) < abs(b_min - anchor):
                return idx - 1
            return idx
        prev_max = b_max
    return total - 1


def get_chunk_context_blocks(chunks, chunk_idx, max_blocks=2, max_chars=480):
    """取上一逻辑页末尾最多 max_blocks 段（总字数 <= max_chars）作为只读衔接上文。"""
    if not chunks or chunk_idx <= 0 or chunk_idx >= len(chunks):
        return []
    if max_blocks <= 0 or max_chars <= 0:
        return []
    prev_chunk = chunks[chunk_idx - 1]
    if not prev_chunk:
        return []

    picked_rev = []
    used_chars = 0
    for blk in reversed(prev_chunk):
        if len(picked_rev) >= max_blocks:
            break
        if not isinstance(blk, dict):
            continue
        text = str(blk.get("text") or "").strip()
        if not text:
            continue
        b_idx = int(blk.get("block_index") or 0)
        if used_chars + len(text) > max_chars:
            if not picked_rev:
                picked_rev.append({"block_index": b_idx, "text": text[-max_chars:]})
            break
        picked_rev.append({"block_index": b_idx, "text": text})
        used_chars += len(text)

    picked_rev.reverse()
    return picked_rev


def map_covered_ranges_to_chunks(chunks, covered_ranges):
    """将旧分块规格的 covered_ranges 映射到新逻辑页下标列表（完全覆盖才视为已完成）。"""
    if not chunks or not isinstance(covered_ranges, list):
        return []
    norm_ranges = []
    for item in covered_ranges:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        try:
            r0 = int(item[0])
            r1 = int(item[1])
        except (TypeError, ValueError):
            continue
        norm_ranges.append((min(r0, r1), max(r0, r1)))
    if not norm_ranges:
        return []

    covered_indices = []
    for idx, ch in enumerate(chunks):
        if not ch:
            continue
        b_min = int(ch[0].get("block_index") or 0)
        b_max = int(ch[-1].get("block_index") or b_min)
        if any(r0 <= b_min and b_max <= r1 for r0, r1 in norm_ranges):
            covered_indices.append(idx)
    return covered_indices


def _chunk_block_index_set(chunk):
    indices = set()
    for blk in chunk or []:
        if not isinstance(blk, dict):
            continue
        raw_idx = blk.get("block_index")
        if raw_idx is None or isinstance(raw_idx, bool):
            continue
        try:
            indices.add(int(raw_idx))
        except (TypeError, ValueError):
            continue
    return indices


def filter_marks_for_chunk(raw_marks, chunk):
    """过滤仅属于当前逻辑页的批注；缺失 block_index 的条目交由后续 sanitize 按当前逻辑页匹配。"""
    if not isinstance(raw_marks, list) or not chunk:
        return []
    chunk_indices = _chunk_block_index_set(chunk)
    if not chunk_indices:
        return []

    filtered = []
    for item in raw_marks:
        if not isinstance(item, dict):
            continue
        raw_bidx = item.get("block_index")
        if raw_bidx is None or (isinstance(raw_bidx, str) and not raw_bidx.strip()):
            filtered.append(item)
            continue
        if isinstance(raw_bidx, bool):
            continue
        try:
            b_idx = int(raw_bidx)
        except (TypeError, ValueError):
            filtered.append(item)
            continue
        if b_idx in chunk_indices:
            filtered.append(item)
    return filtered


def remove_marks_in_chunk(marks, chunk):
    """移除落在当前逻辑页段落索引集合内的旧批注，保留同章其他逻辑页的批注。"""
    if not isinstance(marks, list):
        return []
    chunk_indices = _chunk_block_index_set(chunk)
    if not chunk_indices:
        return list(marks)

    kept = []
    for item in marks:
        if not isinstance(item, dict):
            continue
        raw_bidx = item.get("block_index")
        if isinstance(raw_bidx, bool) or raw_bidx is None:
            kept.append(item)
            continue
        try:
            b_idx = int(raw_bidx)
        except (TypeError, ValueError):
            kept.append(item)
            continue
        if b_idx not in chunk_indices:
            kept.append(item)
    return kept


def _is_meaningful_zh_term(term):
    if not term or len(term) < 2 or len(term) > 12:
        return False
    if term in _ZH_STOPWORDS:
        return False
    if len(set(term)) == 1:
        return False
    return True


def _extract_search_keywords(chapter_title, blocks):
    """从章节标题、引号短语与正文高频词提取检索关键词及权重。"""
    title_terms = []
    phrase_terms = []
    body_term_weights = {}

    clean_title = _RE_CHAPTER_PREFIX.sub("", str(chapter_title or "").strip()).strip()
    if clean_title and len(clean_title) >= 2:
        if len(clean_title) <= 16 and clean_title not in _ZH_STOPWORDS:
            title_terms.append(clean_title)
        for run in _RE_CJK_RUN.findall(clean_title):
            if 2 <= len(run) <= 8 and run not in _ZH_STOPWORDS:
                title_terms.append(run)
            elif len(run) > 8:
                for size in (4, 3, 2):
                    for pos in range(0, len(run) - size + 1):
                        sub = run[pos : pos + size]
                        if _is_meaningful_zh_term(sub):
                            title_terms.append(sub)
        for word in _RE_ASCII_WORD.findall(clean_title):
            title_terms.append(word)

    all_texts = [str(chapter_title or "")]
    all_texts.extend(str(item.get("text") or "") for item in (blocks or []))
    joined_text = "\n".join(all_texts)

    quoted_counter = Counter()
    for match in _RE_QUOTED_PHRASE.findall(joined_text):
        cleaned = _RE_WHITESPACE.sub(" ", match).strip()
        if 2 <= len(cleaned) <= 12 and cleaned not in _ZH_STOPWORDS:
            quoted_counter[cleaned] += 1
    for term, _cnt in quoted_counter.most_common(10):
        phrase_terms.append(term)

    ngram_counter = Counter()
    for block in blocks or []:
        text = str(block.get("text") or "")
        for run in _RE_CJK_RUN.findall(text):
            run_len = len(run)
            if 2 <= run_len <= 6 and _is_meaningful_zh_term(run):
                ngram_counter[run] += 1
            for size in range(2, min(6, run_len) + 1):
                for pos in range(0, run_len - size + 1):
                    sub = run[pos : pos + size]
                    if _is_meaningful_zh_term(sub):
                        ngram_counter[sub] += 1

    min_freq = 2 if sum(len(b.get("text") or "") for b in (blocks or [])) >= 120 else 1
    body_candidates = [
        (term, cnt)
        for term, cnt in ngram_counter.items()
        if cnt >= min_freq
    ]
    body_candidates.sort(key=lambda item: (item[1] * (1.0 + 0.35 * (len(item[0]) - 2)), len(item[0])), reverse=True)

    for term, cnt in body_candidates[:24]:
        body_term_weights[term] = min(5.0, 1.5 + 0.4 * len(term) + 0.3 * min(cnt, 6))

    keyword_weights = {}
    title_term_set = set()
    for term in title_terms:
        if term not in keyword_weights:
            keyword_weights[term] = 5.0
        else:
            keyword_weights[term] = max(keyword_weights[term], 5.0)
        title_term_set.add(term)

    for term in phrase_terms:
        keyword_weights[term] = max(keyword_weights.get(term, 0.0), 4.0)

    for term, weight in body_term_weights.items():
        keyword_weights[term] = max(keyword_weights.get(term, 0.0), weight)

    return keyword_weights, title_term_set


def _parse_reference_chapter_file(file_path):
    with open(file_path, "r", encoding="utf-8", errors="replace") as handle:
        content = handle.read()
    lines = content.replace("\r\n", "\n").split("\n")
    chapter_title = ""
    body_start = 0
    if lines and lines[0].lstrip().startswith("#"):
        raw_head = lines[0].lstrip("#").strip()
        if "·" in raw_head:
            chapter_title = raw_head.split("·", 1)[1].strip()
        else:
            chapter_title = raw_head
        body_start = 1
    body = "\n".join(lines[body_start:]).strip()
    return chapter_title, body


def _build_sliding_windows(body, min_chars=600, max_chars=850):
    """按段落与字符边界切分不漏段的滑动窗口，返回 [(start, end, text), ...]。"""
    if not body:
        return []
    if len(body) <= max_chars:
        return [(0, len(body), body)]

    segments = []
    cursor = 0
    for match in re.finditer(r"\n+", body):
        seg_end = match.start()
        if seg_end > cursor:
            seg_text = body[cursor:seg_end].strip()
            if seg_text:
                segments.append((cursor, seg_end, seg_text))
        cursor = match.end()
    if cursor < len(body):
        seg_text = body[cursor:].strip()
        if seg_text:
            segments.append((cursor, len(body), seg_text))

    # 对单个超长段按句号/字符边界细切
    fine_segments = []
    for seg_start, _seg_end, seg_text in segments:
        if len(seg_text) <= max_chars:
            fine_segments.append((seg_start, seg_start + len(seg_text), seg_text))
            continue
        offset = 0
        while offset < len(seg_text):
            limit = min(len(seg_text), offset + max_chars)
            if limit < len(seg_text):
                cut = -1
                for sep in ("。", "！", "？", "；", "\n", " "):
                    pos = seg_text.rfind(sep, offset + min_chars // 2, limit)
                    if pos > cut:
                        cut = pos + 1
                if cut > offset:
                    limit = cut
            piece = seg_text[offset:limit].strip()
            if piece:
                fine_segments.append((seg_start + offset, seg_start + limit, piece))
            offset = limit

    if not fine_segments:
        return []

    windows = []
    idx = 0
    n = len(fine_segments)
    while idx < n:
        w_start = fine_segments[idx][0]
        parts = []
        total_len = 0
        end_idx = idx
        while end_idx < n:
            piece = fine_segments[end_idx][2]
            sep_len = 1 if parts else 0
            if parts and total_len + sep_len + len(piece) > max_chars:
                break
            parts.append(piece)
            total_len += sep_len + len(piece)
            w_end = fine_segments[end_idx][1]
            end_idx += 1
            if total_len >= min_chars:
                break
        windows.append((w_start, w_end, "\n".join(parts)))
        if end_idx >= n:
            break
        # 向前推进（步长略小于窗口以保证覆盖跨段衔接）
        next_idx = idx + max(1, (end_idx - idx) // 2)
        if next_idx <= idx:
            next_idx = idx + 1
        idx = next_idx
    return windows


def _score_text_with_keywords(text, keyword_weights):
    if not text or not keyword_weights:
        return 0.0
    score = 0.0
    matched_kinds = 0
    for term, weight in keyword_weights.items():
        cnt = text.count(term)
        if cnt > 0:
            matched_kinds += 1
            score += weight * min(cnt, 6)
    if matched_kinds > 1:
        score += matched_kinds * 3.0
    return score


def retrieve_reference_excerpts(
    books_dir,
    ref_books,
    chapter_title,
    blocks,
    max_excerpts=2,
    max_total_chars=1800,
):
    """纯 Python 在关联原著 .text/chapters/*.txt 中检索相关真原文片段。"""
    if not ref_books or max_excerpts <= 0 or max_total_chars <= 0:
        return []

    keyword_weights, title_term_set = _extract_search_keywords(chapter_title, blocks)
    if not keyword_weights:
        return []

    chapter_candidates = []
    for ref in ref_books:
        if not isinstance(ref, dict):
            continue
        ref_id = str(ref.get("id") or "").strip()
        ref_title = str(ref.get("title") or "").strip() or "对照原著"
        text_dir = str(ref.get("text_dir") or "").strip()
        if not text_dir and books_dir and ref_id:
            text_dir = os.path.join(books_dir, f"{ref_id}.text")
        chapters_dir = os.path.join(text_dir, "chapters") if text_dir else ""
        if not chapters_dir or not os.path.isdir(chapters_dir):
            continue

        for filename in sorted(os.listdir(chapters_dir)):
            if not filename.endswith(".txt"):
                continue
            file_path = os.path.join(chapters_dir, filename)
            if not os.path.isfile(file_path):
                continue
            ref_ch_title, body = _parse_reference_chapter_file(file_path)
            if not body:
                continue

            title_score = 0.0
            for term, weight in keyword_weights.items():
                if term in ref_ch_title:
                    title_score += 12.0 if term in title_term_set else weight * 2.0

            body_score = _score_text_with_keywords(body, keyword_weights)
            total_score = title_score + body_score
            if total_score > 0:
                chapter_candidates.append({
                    "book_id": ref_id,
                    "book_title": ref_title,
                    "chapter_title": ref_ch_title or filename[:-4],
                    "file_path": file_path,
                    "body": body,
                    "title_score": title_score,
                    "total_score": total_score,
                })

    if not chapter_candidates:
        return []

    chapter_candidates.sort(key=lambda item: item["total_score"], reverse=True)
    top_chapters = chapter_candidates[:2]

    window_candidates = []
    for ch in top_chapters:
        for w_start, w_end, w_text in _build_sliding_windows(ch["body"]):
            w_body_score = _score_text_with_keywords(w_text, keyword_weights)
            if w_body_score <= 0:
                continue
            window_candidates.append({
                "book_id": ch["book_id"],
                "book_title": ch["book_title"],
                "chapter_title": ch["chapter_title"],
                "file_path": ch["file_path"],
                "start": w_start,
                "end": w_end,
                "text": w_text,
                "score": w_body_score + ch["title_score"] * 0.5,
            })

    if not window_candidates:
        return []

    window_candidates.sort(key=lambda item: item["score"], reverse=True)

    selected = []
    used_ranges_by_file = {}
    remaining_chars = max_total_chars

    for cand in window_candidates:
        if len(selected) >= max_excerpts or remaining_chars <= 0:
            break
        existing_ranges = used_ranges_by_file.get(cand["file_path"], [])
        if any(not (cand["end"] <= s or cand["start"] >= e) for s, e in existing_ranges):
            continue

        excerpt_text = cand["text"]
        if len(excerpt_text) > remaining_chars:
            if remaining_chars < 120 and selected:
                continue
            excerpt_text = excerpt_text[:remaining_chars].rstrip()
        if not excerpt_text:
            continue

        used_ranges_by_file.setdefault(cand["file_path"], []).append((cand["start"], cand["end"]))
        remaining_chars -= len(excerpt_text)
        selected.append({
            "book_id": cand["book_id"],
            "book_title": cand["book_title"],
            "chapter_title": cand["chapter_title"],
            "text": excerpt_text,
        })

    return selected


def parse_annotator_json(raw_text):
    """容错解析模型返回的朱批 JSON（自动剥离 Markdown 代码围栏）。"""
    if not isinstance(raw_text, str):
        return []
    cleaned = raw_text.strip()
    if not cleaned:
        return []

    fence_match = _RE_CODE_FENCE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    parsed = None
    try:
        parsed = json.loads(cleaned)
    except (ValueError, TypeError):
        # 容错提取首尾括号内 JSON
        for open_ch, close_ch in (("{", "}"), ("[", "]")):
            start = cleaned.find(open_ch)
            end = cleaned.rfind(close_ch)
            if start != -1 and end > start:
                try:
                    parsed = json.loads(cleaned[start : end + 1])
                    break
                except (ValueError, TypeError):
                    continue

    if isinstance(parsed, dict):
        marks = parsed.get("marks")
        if isinstance(marks, list):
            return [item for item in marks if isinstance(item, dict)]
        return []
    if isinstance(parsed, list):
        return [item for item in parsed if isinstance(item, dict)]
    return []


def _locate_quote_in_block(quote, block_entry):
    """在指定正文块中定位 quote，先精确匹配，失败则按去空白/标点归一化反查真实原文片段。"""
    text = block_entry["text"]
    pos = text.find(quote)
    if pos != -1:
        return pos, quote

    norm_quote = _normalize_for_match(quote)
    if len(norm_quote) < 2:
        return None
    norm_text = block_entry["norm_text"]
    norm_pos = norm_text.find(norm_quote)
    if norm_pos == -1:
        return None

    index_map = block_entry["index_map"]
    orig_start = index_map[norm_pos]
    orig_end = index_map[norm_pos + len(norm_quote) - 1] + 1
    matched_quote = text[orig_start:orig_end].strip()
    if len(matched_quote) < 2 or len(matched_quote) > 60:
        return None
    return orig_start, matched_quote


def _verify_source_ref(raw_ref, normalized_refs):
    """防幻觉校验：仅当 excerpt 真实出自 reference_excerpts 时保留 source_ref。"""
    if not isinstance(raw_ref, dict) or not normalized_refs:
        return None

    raw_excerpt = str(raw_ref.get("excerpt") or "").strip()
    if not raw_excerpt:
        return None
    norm_excerpt = _normalize_for_match(raw_excerpt)
    if len(norm_excerpt) < 4:
        return None

    probe = norm_excerpt if len(norm_excerpt) <= 12 else norm_excerpt[:12]
    matched_ref = None
    for ref_item in normalized_refs:
        norm_body = ref_item["norm_text"]
        if norm_excerpt in norm_body or (len(norm_excerpt) >= 12 and probe in norm_body):
            matched_ref = ref_item["raw"]
            break

    if matched_ref is None:
        return None

    book_title = str(matched_ref.get("book_title") or raw_ref.get("book_title") or "").strip()[:120]
    chapter_title = str(matched_ref.get("chapter_title") or raw_ref.get("chapter_title") or "").strip()[:160]
    return {
        "book_title": book_title,
        "chapter_title": chapter_title,
        "excerpt": raw_excerpt[:120],
    }


def _collect_known_keys(known_terms):
    keys = set()
    for item in known_terms or []:
        if not isinstance(item, str):
            continue
        full_key = normalize_term_key(item)
        if full_key:
            keys.add(full_key)
        stripped_key = normalize_term_key(_strip_parens_for_key(item))
        if stripped_key:
            keys.add(stripped_key)
    return keys


def sanitize_annotation_marks(
    raw_marks,
    blocks,
    known_terms=None,
    reference_excerpts=None,
    max_marks=MAX_ANNOTATION_MARKS,
):
    """严格校验清洗 AI 返回的朱批圈点（防定位幻觉、防原著引文幻觉、黑名单过滤与去重）。"""
    if not isinstance(raw_marks, list) or not blocks:
        return []

    block_entries = []
    block_by_idx = {}
    for blk in blocks:
        if not isinstance(blk, dict):
            continue
        try:
            b_idx = int(blk.get("block_index"))
        except (TypeError, ValueError):
            continue
        b_text = str(blk.get("text") or "")
        if not b_text:
            continue
        norm_text, index_map = _build_normalized_with_map(b_text)
        entry = {
            "block_index": b_idx,
            "text": b_text,
            "norm_text": norm_text,
            "index_map": index_map,
        }
        block_entries.append(entry)
        block_by_idx[b_idx] = entry

    if not block_entries:
        return []

    known_keys = _collect_known_keys(known_terms)
    normalized_refs = []
    for ref in reference_excerpts or []:
        if not isinstance(ref, dict):
            continue
        ref_text = str(ref.get("text") or "")
        norm_ref = _normalize_for_match(ref_text)
        if norm_ref:
            normalized_refs.append({"raw": ref, "norm_text": norm_ref})

    accepted = []
    seen_block_quotes = set()
    blocks_by_quote_key = {}

    for item in raw_marks:
        if not isinstance(item, dict):
            continue
        raw_quote = str(item.get("quote") or "").strip()
        if len(raw_quote) < 2 or len(raw_quote) > 60:
            continue

        note = str(item.get("note") or "").strip()[:240]
        if not note:
            continue

        target_block_idx = None
        try:
            if item.get("block_index") is not None and not isinstance(item.get("block_index"), bool):
                target_block_idx = int(item.get("block_index"))
        except (TypeError, ValueError):
            target_block_idx = None

        located = None
        resolved_block_idx = None
        if target_block_idx is not None and target_block_idx in block_by_idx:
            hit = _locate_quote_in_block(raw_quote, block_by_idx[target_block_idx])
            if hit is not None:
                located = hit
                resolved_block_idx = target_block_idx

        if located is None:
            for entry in block_entries:
                hit = _locate_quote_in_block(raw_quote, entry)
                if hit is not None:
                    located = hit
                    resolved_block_idx = entry["block_index"]
                    break

        if located is None:
            continue

        pos_in_block, matched_quote = located
        mark_type = str(item.get("type") or "").strip().lower()
        if mark_type not in ("circle", "wavy"):
            mark_type = "circle" if len(matched_quote) <= 7 else "wavy"

        term = str(item.get("term") or "").strip()[:48] or matched_quote[:48]
        default_kind = "核心圈点" if mark_type == "circle" else "难点句注"
        kind = (str(item.get("kind") or "").strip() or default_kind)[:16]

        # 黑名单过滤
        term_full_key = normalize_term_key(term)
        term_base_key = normalize_term_key(_strip_parens_for_key(term))
        quote_key = normalize_term_key(matched_quote) or matched_quote
        if (
            (term_full_key and term_full_key in known_keys)
            or (term_base_key and term_base_key in known_keys)
            or (quote_key and quote_key in known_keys)
        ):
            continue

        # 单章去重：同块同词去重 + 连续 3 个块内不重复
        if (resolved_block_idx, quote_key) in seen_block_quotes:
            continue
        prev_blocks = blocks_by_quote_key.get(quote_key, [])
        if any(abs(resolved_block_idx - prev_b) <= 2 for prev_b in prev_blocks):
            continue

        seen_block_quotes.add((resolved_block_idx, quote_key))
        blocks_by_quote_key.setdefault(quote_key, []).append(resolved_block_idx)

        clean_source_ref = _verify_source_ref(item.get("source_ref"), normalized_refs)

        accepted.append((
            resolved_block_idx,
            pos_in_block,
            {
                "block_index": resolved_block_idx,
                "quote": matched_quote,
                "type": mark_type,
                "term": term,
                "kind": kind,
                "note": note,
                "source_ref": clean_source_ref,
            },
        ))

    accepted.sort(key=lambda entry: (entry[0], entry[1]))
    results = []
    used_ids = set()
    for b_idx, pos, mark in accepted[:max_marks]:
        digest = hashlib.sha1(f"{b_idx}:{pos}:{mark['quote']}".encode("utf-8")).hexdigest()[:10]
        base_id = f"zp_{digest}"
        mark_id = base_id
        suffix = 2
        while mark_id in used_ids:
            mark_id = f"{base_id}_{suffix}"
            suffix += 1
        used_ids.add(mark_id)
        mark["id"] = mark_id
        results.append(mark)
    return results


def annotation_cache_path(books_dir, book_id, spine_index):
    """返回指定章节朱批缓存文件路径 (<book_id>.text/annotations/<spine_index>.json)。"""
    from app.study_store import book_text_dir

    return os.path.join(
        book_text_dir(books_dir, book_id),
        "annotations",
        f"{int(spine_index)}.json",
    )


def annotation_lock_path(books_dir, book_id, spine_index):
    """返回指定章节跨进程文件锁路径 (<book_id>.text/annotations/<spine_index>.lock)。"""
    from app.study_store import book_text_dir

    return os.path.join(
        book_text_dir(books_dir, book_id),
        "annotations",
        f"{int(spine_index)}.lock",
    )


def annotation_state_path(books_dir, book_id, spine_index):
    """返回指定章节运行态文件路径 (<book_id>.text/annotations/<spine_index>.state.json)。"""
    from app.study_store import book_text_dir

    return os.path.join(
        book_text_dir(books_dir, book_id),
        "annotations",
        f"{int(spine_index)}.state.json",
    )


def build_reference_fingerprint(reference_book_ids):
    """构建关联原著 ID 指纹，用于判断既有朱批缓存是否过期。"""
    cleaned = sorted({str(item).strip() for item in (reference_book_ids or []) if str(item).strip()})
    return ",".join(cleaned)


def _atomic_write_json_file(target_path, payload):
    parent = os.path.dirname(os.path.abspath(target_path))
    os.makedirs(parent, exist_ok=True)
    raw_bytes = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    fd, tmp_path = tempfile.mkstemp(prefix=".zhipi_tmp_", dir=parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw_bytes)
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def load_chapter_annotations_cache(books_dir, book_id, spine_index):
    """读取章节朱批缓存文件，不存在或损坏时返回 None。"""
    path = annotation_cache_path(books_dir, book_id, spine_index)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            return None
        return data
    except (OSError, ValueError, TypeError):
        return None


def save_chapter_annotations_cache(books_dir, book_id, spine_index, payload):
    """原子写入章节朱批缓存 JSON 文件。"""
    _atomic_write_json_file(annotation_cache_path(books_dir, book_id, spine_index), payload)


def load_chapter_annotation_state(books_dir, book_id, spine_index):
    path = annotation_state_path(books_dir, book_id, spine_index)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def save_chapter_annotation_state(books_dir, book_id, spine_index, state_payload):
    try:
        _atomic_write_json_file(annotation_state_path(books_dir, book_id, spine_index), state_payload)
    except OSError:
        pass


def clear_chapter_annotation_state(books_dir, book_id, spine_index):
    path = annotation_state_path(books_dir, book_id, spine_index)
    try:
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


def get_chapter_annotation_lock(book_id, spine_index):
    """返回章节级进程内并发锁，避免同章重复触发多次模型标注。"""
    key = (str(book_id), int(spine_index))
    with _CHAPTER_LOCKS_GUARD:
        lock = _CHAPTER_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _CHAPTER_LOCKS[key] = lock
        return lock


@contextlib.contextmanager
def chapter_annotation_lock(books_dir, book_id, spine_index, blocking=True):
    """进程内线程锁 + Linux 跨进程 fcntl 文件锁组合上下文管理器，yield True 表示成功拿锁。"""
    t_lock = get_chapter_annotation_lock(book_id, spine_index)
    acquired_thread = t_lock.acquire(blocking=blocking)
    if not acquired_thread:
        yield False
        return

    fp = None
    locked_file = False
    try:
        if fcntl is not None and books_dir:
            lock_file = annotation_lock_path(books_dir, book_id, spine_index)
            os.makedirs(os.path.dirname(os.path.abspath(lock_file)), exist_ok=True)
            fp = open(lock_file, "a+", encoding="utf-8")
            flags = fcntl.LOCK_EX if blocking else (fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                fcntl.flock(fp.fileno(), flags)
                locked_file = True
            except BlockingIOError:
                yield False
                return
        yield True
    finally:
        if fp is not None:
            if locked_file and fcntl is not None:
                try:
                    fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                fp.close()
            except OSError:
                pass
        t_lock.release()


def is_chapter_annotation_in_progress(books_dir, book_id, spine_index):
    """非阻塞跨进程探测该章当前是否正在点校中。"""
    t_lock = get_chapter_annotation_lock(book_id, spine_index)
    if not t_lock.acquire(blocking=False):
        return True
    try:
        if fcntl is not None and books_dir:
            lock_file = annotation_lock_path(books_dir, book_id, spine_index)
            if not os.path.isfile(lock_file):
                return False
            try:
                with open(lock_file, "a+", encoding="utf-8") as fp:
                    try:
                        fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        return True
                    else:
                        fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
                        return False
            except OSError:
                return False
        return False
    finally:
        t_lock.release()


def is_cache_complete(cache):
    """判断章节缓存是否已全部分块标注完毕（兼容旧版无 complete 字段缓存）。"""
    if not isinstance(cache, dict):
        return False
    if "complete" in cache:
        return bool(cache.get("complete"))
    return True


def select_chunks_for_run(chunks, completed_indices=None, anchor_block_index=None, max_chunks=None):
    """按视口 anchor_block_index 优先顺序选出本轮待标注的分块下标列表。"""
    total = len(chunks)
    if total == 0:
        return []
    done_set = {int(i) for i in (completed_indices or []) if isinstance(i, int) and 0 <= i < total}
    pending = [i for i in range(total) if i not in done_set]
    if not pending:
        return []

    start_chunk = locate_chunk_index(chunks, anchor_block_index)
    forward = [i for i in pending if i >= start_chunk]
    backward = [i for i in reversed(pending) if i < start_chunk]
    ordered = forward + backward
    if max_chunks is not None and max_chunks > 0:
        return ordered[: int(max_chunks)]
    return ordered


def compute_covered_ranges(chunks, completed_indices):
    """计算已完成分块覆盖的 [min_block, max_block] 区间列表，便于前端滚动自动续标。"""
    total = len(chunks)
    done_sorted = sorted({int(i) for i in (completed_indices or []) if isinstance(i, int) and 0 <= i < total})
    ranges = []
    for idx in done_sorted:
        ch = chunks[idx]
        if not ch:
            continue
        b_min = int(ch[0].get("block_index") or 0)
        b_max = int(ch[-1].get("block_index") or b_min)
        if ranges and b_min <= ranges[-1][1] + 2:
            ranges[-1][1] = max(ranges[-1][1], b_max)
        else:
            ranges.append([b_min, b_max])
    return ranges


MIN_PREFETCH_CHAPTER_CHARS = 80
DEFAULT_PREFETCH_PAGES_AHEAD = 2
DEFAULT_PREFETCH_AHEAD = DEFAULT_PREFETCH_PAGES_AHEAD


def is_chunk_covered_by_cache(cache, chunk, chunk_idx, total_chunks):
    """判断指定逻辑页是否已被章节磁盘缓存（完整缓存、同规格分块或旧分块覆盖区间）覆盖。"""
    if not isinstance(cache, dict):
        return False
    if is_cache_complete(cache):
        return True
    try:
        cache_total = int(cache.get("total_chunks") or 0)
    except (TypeError, ValueError):
        cache_total = 0
    if cache_total == total_chunks and isinstance(cache.get("completed_chunks"), list):
        done_set = {
            int(i) for i in cache["completed_chunks"]
            if isinstance(i, int) and not isinstance(i, bool)
        }
        if chunk_idx in done_set:
            return True
    if chunk and map_covered_ranges_to_chunks([chunk], cache.get("covered_ranges")):
        return True
    return False


def is_anchor_covered_in_cache(cache, anchor_block_index):
    """基于磁盘缓存区间判断 anchor_block_index 是否已被覆盖（供轻量预取去重使用）。"""
    if not isinstance(cache, dict):
        return False
    if is_cache_complete(cache):
        return True
    if anchor_block_index is None or isinstance(anchor_block_index, bool):
        return False
    try:
        anchor = int(anchor_block_index)
    except (TypeError, ValueError):
        return False
    for item in cache.get("covered_ranges") or []:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        try:
            r0 = int(item[0])
            r1 = int(item[1])
        except (TypeError, ValueError):
            continue
        if min(r0, r1) <= anchor <= max(r0, r1):
            return True
    return False


def plan_next_logical_pages(
    books_dir,
    book_id,
    epub_path,
    toc,
    current_spine,
    current_chunk_idx,
    total_chapters,
    ahead=DEFAULT_PREFETCH_PAGES_AHEAD,
    *,
    current_chunks=None,
):
    """
    规划紧随 (current_spine, current_chunk_idx) 之后的物理后继逻辑页窗口（最多 ahead 页）：
    - 先取本章后续逻辑页，不足时自动跨向后面最多 3 章（跳过短于 MIN_PREFETCH_CHAPTER_CHARS 的空白/封面章）；
    - 对这最多 ahead 个物理后继位置逐一查缓存，已覆盖计入 ready_count，未覆盖加入 pending；
    - 绝不因为某页已覆盖而向后穿透凑数。
    """
    ahead_count = max(0, int(ahead))
    chap_count = int(total_chapters or 0)
    cur_spine = int(current_spine)
    cur_chunk = int(current_chunk_idx)
    if ahead_count == 0 or chap_count <= 0 or cur_spine < 0 or cur_spine >= chap_count:
        return {"pending": [], "ready_count": 0, "window_size": 0}

    candidates = []  # [(spine_idx, chunk_idx, chunk_blocks, total_chunks_in_chap)]
    if current_chunks is None:
        if epub_path and os.path.isfile(epub_path):
            try:
                cur_extracted = extract_chapter_blocks(epub_path, cur_spine, toc=toc)
                cur_chunks = chunk_chapter_blocks(cur_extracted.get("blocks") or [])
            except (EpubError, OSError, ValueError):
                cur_chunks = []
        else:
            cur_chunks = []
    else:
        cur_chunks = list(current_chunks)

    if cur_chunks:
        start_ci = max(0, cur_chunk + 1)
        for ci in range(start_ci, len(cur_chunks)):
            candidates.append((cur_spine, ci, cur_chunks[ci], len(cur_chunks)))
            if len(candidates) >= ahead_count:
                break

    if len(candidates) < ahead_count and epub_path and os.path.isfile(epub_path):
        probe_limit = min(chap_count, cur_spine + 1 + 3)
        for next_spine in range(cur_spine + 1, probe_limit):
            if len(candidates) >= ahead_count:
                break
            try:
                extracted = extract_chapter_blocks(epub_path, next_spine, toc=toc)
            except (EpubError, OSError, ValueError):
                continue
            blocks = extracted.get("blocks") or []
            total_chars = int(extracted.get("total_chars") or 0)
            if not blocks or total_chars < MIN_PREFETCH_CHAPTER_CHARS:
                continue
            next_chunks = chunk_chapter_blocks(blocks)
            for ci, ch in enumerate(next_chunks):
                candidates.append((next_spine, ci, ch, len(next_chunks)))
                if len(candidates) >= ahead_count:
                    break

    if not candidates:
        return {"pending": [], "ready_count": 0, "window_size": 0}

    cache_by_spine = {}
    pending_targets = []
    ready_count = 0
    for spine_idx, chunk_idx, chunk_blocks, total_in_chap in candidates:
        if spine_idx not in cache_by_spine:
            cache_by_spine[spine_idx] = load_chapter_annotations_cache(books_dir, book_id, spine_idx)
        cache = cache_by_spine[spine_idx]
        if is_chunk_covered_by_cache(cache, chunk_blocks, chunk_idx, total_in_chap):
            ready_count += 1
        else:
            first_block_idx = int(chunk_blocks[0].get("block_index") or 0) if chunk_blocks else 0
            pending_targets.append({
                "spine_index": spine_idx,
                "chunk_index": chunk_idx,
                "anchor_block_index": first_block_idx,
            })

    return {
        "pending": pending_targets,
        "ready_count": ready_count,
        "window_size": len(candidates),
    }


def select_prefetch_targets(books_dir, book_id, current_spine, total_chapters, ahead=DEFAULT_PREFETCH_AHEAD):
    """筛选当前章节之后最多 `ahead` 节中尚未完整缓存的章节索引列表。"""
    targets = []
    start = int(current_spine) + 1
    limit = min(int(total_chapters), start + max(0, int(ahead)))
    for idx in range(start, limit):
        if idx < 0:
            continue
        cache = load_chapter_annotations_cache(books_dir, book_id, idx)
        if not is_cache_complete(cache):
            targets.append(idx)
    return targets


class ChapterAnnotationPrefetcher:
    """单线程低优先级朱批预取器：支持逻辑页滑窗与章节级预取，新窗口覆盖丢弃旧排队任务。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._pending_by_book = {}  # book_id -> (seq, books_dir, [task_dict...], worker_fn)
        self._seq = 0
        self._thread = None

    def _ensure_worker_locked(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run_loop, name="study-zhipi-prefetch", daemon=True)
        self._thread.start()

    def schedule(self, books_dir, book_id, current_spine, total_chapters, worker_fn, ahead=DEFAULT_PREFETCH_AHEAD):
        targets = select_prefetch_targets(books_dir, book_id, current_spine, total_chapters, ahead=ahead)
        tasks = [{"mode": "chapter", "spine_index": idx} for idx in targets]
        with self._lock:
            self._seq += 1
            if not tasks:
                self._pending_by_book.pop(str(book_id), None)
                return []
            self._pending_by_book[str(book_id)] = (self._seq, books_dir, tasks, worker_fn)
            self._ensure_worker_locked()
            self._cond.notify()
            return list(targets)

    def schedule_pages(self, books_dir, book_id, page_targets, worker_fn):
        """覆盖式调度紧随当前逻辑页的后继待预取逻辑页（最多 DEFAULT_PREFETCH_PAGES_AHEAD 页）。"""
        normalized = []
        seen = set()
        for item in page_targets or []:
            if isinstance(item, dict):
                raw_s = item.get("spine_index")
                raw_a = item.get("anchor_block_index", 0)
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                raw_s, raw_a = item[0], item[1]
            else:
                continue
            try:
                s_idx = int(raw_s)
                a_idx = int(raw_a if raw_a is not None else 0)
            except (TypeError, ValueError):
                continue
            if s_idx < 0 or a_idx < 0:
                continue
            key = (s_idx, a_idx)
            if key in seen:
                continue
            seen.add(key)
            normalized.append({"mode": "page", "spine_index": s_idx, "anchor_block_index": a_idx})
            if len(normalized) >= DEFAULT_PREFETCH_PAGES_AHEAD:
                break

        with self._lock:
            self._seq += 1
            if not normalized:
                self._pending_by_book.pop(str(book_id), None)
                return []
            self._pending_by_book[str(book_id)] = (self._seq, books_dir, list(normalized), worker_fn)
            self._ensure_worker_locked()
            self._cond.notify()
            return [
                {"spine_index": t["spine_index"], "anchor_block_index": t["anchor_block_index"]}
                for t in normalized
            ]

    def _pop_next_locked(self):
        if not self._pending_by_book:
            return None
        # 优先服务最近一次活跃阅读的那本书
        latest_bid = max(self._pending_by_book.keys(), key=lambda bid: self._pending_by_book[bid][0])
        seq, books_dir, tasks, worker_fn = self._pending_by_book[latest_bid]
        next_task = tasks.pop(0)
        if not tasks:
            self._pending_by_book.pop(latest_bid, None)
        else:
            self._pending_by_book[latest_bid] = (seq, books_dir, tasks, worker_fn)
        return latest_bid, books_dir, next_task, worker_fn

    def _run_loop(self):
        while True:
            with self._lock:
                while not self._pending_by_book:
                    self._cond.wait(timeout=30.0)
                item = self._pop_next_locked()
            if item is None:
                continue
            book_id, books_dir, task, worker_fn = item
            mode = task.get("mode")
            spine_index = int(task.get("spine_index") or 0)
            try:
                existing_cache = load_chapter_annotations_cache(books_dir, book_id, spine_index)
                if mode == "page":
                    anchor_idx = int(task.get("anchor_block_index") or 0)
                    if is_anchor_covered_in_cache(existing_cache, anchor_idx):
                        continue
                    if is_chapter_annotation_in_progress(books_dir, book_id, spine_index):
                        continue
                    worker_fn(book_id, spine_index, anchor_idx)
                else:
                    if is_cache_complete(existing_cache):
                        continue
                    if is_chapter_annotation_in_progress(books_dir, book_id, spine_index):
                        continue
                    worker_fn(book_id, spine_index)
            except Exception:
                # 预取属于后台静默加速，单次失败不中断工作线程
                continue


DEFAULT_ANNOTATION_PREFETCHER = ChapterAnnotationPrefetcher()
