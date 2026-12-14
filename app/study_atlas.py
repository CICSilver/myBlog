"""私人「书房」精读图谱与横向拓展（Study Atlas）只读资产加载与 v5 协议模块。

资产存放位置：
    <books_dir>/<book_id>.text/atlas/book_overview.json
    <books_dir>/<book_id>.text/atlas/chapters/<spine_index:02d>.json (兼容 <spine_index>.json / <spine_index:03d>.json)

支持双协议：
    - Schema v5（双书逻辑单元模式）：`render_mode` ("slice_blocks" | "merge_spines"), `logical_units`, `unit_spines`, `primary_spine`
    - Schema v2（旧版向后兼容）：`passage_groups`, `concepts`

随删书自动清理（位于 <book_id>.text/ 下），对无 Atlas 资产的普通书籍零侵入。
"""

import json
import logging
import os

from app.study_store import book_text_dir

logger = logging.getLogger(__name__)

VALID_RENDER_MODES = ("slice_blocks", "merge_spines")
VALID_COMPANION_MODES = ("socratic", "direct")


def atlas_root_dir(books_dir, book_id):
    """返回指定书籍的 Atlas 精读资产目录。"""
    if not books_dir or not book_id:
        return ""
    return os.path.join(book_text_dir(books_dir, str(book_id)), "atlas")


def _safe_load_json(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, TypeError) as exc:
        logger.warning("Failed to load study atlas json %s: %s", path, exc)
        return None


def _clean_int_list(values):
    if not isinstance(values, list):
        return []
    out = []
    for item in values:
        if isinstance(item, bool):
            continue
        if isinstance(item, int) and item >= 0:
            out.append(item)
    return out


def is_v5_atlas_payload(data):
    """判断章节或总纲 JSON 是否为 Schema v5。"""
    if not isinstance(data, dict):
        return False
    if data.get("schema_version") == 5:
        return True
    if isinstance(data.get("logical_units"), list):
        return True
    if data.get("render_mode") in VALID_RENDER_MODES:
        return True
    return False


def normalize_chapter_atlas(data, book_id=None, spine_index=None):
    """规范化单章 Atlas 资产，同时兼容 Schema v5（logical_units/render_mode）与旧版 Schema v2。"""
    if not isinstance(data, dict):
        return None

    result = dict(data)
    if book_id and not result.get("book_id"):
        result["book_id"] = str(book_id)
    if isinstance(spine_index, int) and not isinstance(spine_index, bool) and "spine_index" not in result:
        result["spine_index"] = spine_index

    if is_v5_atlas_payload(result):
        result["schema_version"] = 5
        raw_mode = str(result.get("render_mode") or "").strip()
        render_mode = raw_mode if raw_mode in VALID_RENDER_MODES else "slice_blocks"
        result["render_mode"] = render_mode

        raw_units = result.get("logical_units")
        units = [dict(u) for u in raw_units if isinstance(u, dict)] if isinstance(raw_units, list) else []
        result["logical_units"] = units

        eff_spine = result.get("spine_index")
        if isinstance(eff_spine, bool) or not isinstance(eff_spine, int):
            eff_spine = spine_index if isinstance(spine_index, int) else 0

        top_unit_spines = _clean_int_list(result.get("unit_spines"))
        if not top_unit_spines:
            if render_mode == "merge_spines" and units:
                active_id = str(result.get("active_unit_id") or "")
                matched = next((u for u in units if str(u.get("id") or "") == active_id), units[0])
                top_unit_spines = _clean_int_list(matched.get("unit_spines") or matched.get("original_spines"))
            if not top_unit_spines:
                top_unit_spines = [max(0, int(eff_spine))]
        result["unit_spines"] = top_unit_spines

        raw_primary = result.get("primary_spine")
        if isinstance(raw_primary, bool) or not isinstance(raw_primary, int) or raw_primary < 0:
            raw_primary = top_unit_spines[0]
        result["primary_spine"] = raw_primary
        return result

    # Schema v2 向后兼容保底
    if "schema_version" not in result:
        result["schema_version"] = 2
    if not isinstance(result.get("passage_groups"), list):
        result["passage_groups"] = []
    if not isinstance(result.get("concepts"), list):
        result["concepts"] = []
    return result


def list_available_chapter_spines(books_dir, book_id):
    """列出本书已落盘的所有章节 Atlas 的 0-based spine_index 列表。"""
    chap_dir = os.path.join(atlas_root_dir(books_dir, book_id), "chapters")
    if not chap_dir or not os.path.isdir(chap_dir):
        return []
    spines = set()
    try:
        for name in os.listdir(chap_dir):
            if not name.endswith(".json"):
                continue
            stem = name[:-5]
            if stem.isdigit():
                spines.add(int(stem))
    except OSError:
        return []
    return sorted(spines)


def load_book_atlas_overview(books_dir, book_id):
    """加载全书总纲 JSON，并附带已可用章节列表；无资产时返回 None。"""
    root = atlas_root_dir(books_dir, book_id)
    if not root or not os.path.isdir(root):
        return None
    overview = _safe_load_json(os.path.join(root, "book_overview.json"))
    available_spines = list_available_chapter_spines(books_dir, book_id)
    if overview is None and not available_spines:
        return None

    if isinstance(overview, dict):
        result = dict(overview)
        if is_v5_atlas_payload(result):
            result["schema_version"] = 5
            raw_mode = str(result.get("render_mode") or "").strip()
            result["render_mode"] = raw_mode if raw_mode in VALID_RENDER_MODES else "slice_blocks"
        if not isinstance(result.get("chapters"), list):
            result["chapters"] = []
    else:
        first_chap = load_chapter_atlas(books_dir, book_id, available_spines[0]) if available_spines else None
        is_v5 = is_v5_atlas_payload(first_chap)
        result = {
            "schema_version": 5 if is_v5 else 2,
            "book_id": str(book_id),
            "chapters": [],
        }
        if is_v5:
            result["render_mode"] = str((first_chap or {}).get("render_mode") or "slice_blocks")

    result["available_spines"] = available_spines
    return result


def has_book_atlas(books_dir, book_id):
    """快速判断指定书籍是否具备 Atlas 精读图谱资产。"""
    root = atlas_root_dir(books_dir, book_id)
    if not root or not os.path.isdir(root):
        return False
    if os.path.isfile(os.path.join(root, "book_overview.json")):
        return True
    return bool(list_available_chapter_spines(books_dir, book_id))


def load_chapter_atlas(books_dir, book_id, spine_index):
    """按 0-based spine_index 加载单章 Atlas 资产；不存在返回 None。"""
    if isinstance(spine_index, bool) or not isinstance(spine_index, int) or spine_index < 0:
        return None
    chap_dir = os.path.join(atlas_root_dir(books_dir, book_id), "chapters")
    if not chap_dir or not os.path.isdir(chap_dir):
        return None
    seen_names = []
    for candidate in (f"{spine_index:02d}.json", f"{spine_index}.json", f"{spine_index:03d}.json"):
        if candidate not in seen_names:
            seen_names.append(candidate)
    for fname in seen_names:
        data = _safe_load_json(os.path.join(chap_dir, fname))
        if data is not None:
            return normalize_chapter_atlas(data, book_id=book_id, spine_index=spine_index)
    return None


def sanitize_atlas_unit_context(raw_ctx):
    """清洗并校验前端传来的可选苏格拉底伴读单元上下文；未传或为空对象时返回 None。"""
    if raw_ctx is None:
        return None
    if not isinstance(raw_ctx, dict):
        raise ValueError("atlas_unit_context 参数必须为 JSON 对象。")

    def _clean_str(val, max_len):
        if not isinstance(val, str):
            return ""
        return val.strip()[:max_len]

    def _clean_opt_pos_int(val, max_val=500):
        if isinstance(val, bool) or val is None:
            return None
        try:
            num = int(val)
        except (TypeError, ValueError):
            return None
        if num < 1:
            return None
        return min(max_val, num)

    raw_mode = _clean_str(raw_ctx.get("mode"), 24).lower()
    mode = raw_mode if raw_mode in VALID_COMPANION_MODES else "socratic"

    unit_id = _clean_str(raw_ctx.get("unit_id") or raw_ctx.get("id"), 64)
    unit_index = _clean_opt_pos_int(raw_ctx.get("unit_index") or raw_ctx.get("index"))
    unit_total = _clean_opt_pos_int(raw_ctx.get("unit_total"))
    chapter_title = _clean_str(raw_ctx.get("chapter_title"), 160)
    sec_range = _clean_str(raw_ctx.get("sec_range"), 80)
    unit_title = _clean_str(raw_ctx.get("unit_title") or raw_ctx.get("title"), 160)
    prev_answer = _clean_str(raw_ctx.get("prev_answer"), 600)
    core_question = _clean_str(raw_ctx.get("core_question"), 600)

    raw_sg = raw_ctx.get("socratic_guide")
    clean_sg = None
    if isinstance(raw_sg, dict):
        focus_angle = _clean_str(raw_sg.get("focus_angle"), 600)
        do_not_spoil = _clean_str(raw_sg.get("do_not_spoil"), 500)
        common_intuitions = []
        if isinstance(raw_sg.get("common_intuitions"), list):
            for item in raw_sg["common_intuitions"][:5]:
                s = _clean_str(item, 320)
                if s:
                    common_intuitions.append(s)
        nudge_questions = []
        if isinstance(raw_sg.get("nudge_questions"), list):
            for item in raw_sg["nudge_questions"][:5]:
                s = _clean_str(item, 320)
                if s:
                    nudge_questions.append(s)
        if focus_angle or do_not_spoil or common_intuitions or nudge_questions:
            clean_sg = {
                "focus_angle": focus_angle,
                "common_intuitions": common_intuitions,
                "nudge_questions": nudge_questions,
                "do_not_spoil": do_not_spoil,
            }

    if not any((core_question, unit_title, sec_range, prev_answer, clean_sg)):
        return None

    cleaned = {
        "mode": mode,
        "unit_id": unit_id,
        "chapter_title": chapter_title,
        "sec_range": sec_range,
        "unit_title": unit_title,
        "prev_answer": prev_answer,
        "core_question": core_question,
    }
    if unit_index is not None:
        cleaned["unit_index"] = unit_index
    if unit_total is not None:
        cleaned["unit_total"] = unit_total
    if clean_sg is not None:
        cleaned["socratic_guide"] = clean_sg
    return cleaned
