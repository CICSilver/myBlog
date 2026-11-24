"""
阿拉德自律点卡发卡模块 (只读 myBlog SQLite 数据库，零侵入现有业务表)
用于将真实健身打卡、日记、博客与体测记录确定性签发为 HMAC-SHA256 防伪点卡卡密。
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
from datetime import date, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB_PATH = os.environ.get("BLOG_DB_PATH") or str(PROJECT_ROOT / "db" / "blog_db.sqlite3")
DEFAULT_SECRET_PATH = os.environ.get("DNF_CARD_SECRET_PATH") or str(PROJECT_ROOT / "instance" / "dnf_card_secret.txt")
DEFAULT_START_DATE = "2026-11-13"

CARD_PREFIX = "ARAD"

TYPE_META = {
    "FIT": {
        "label": "健身打卡",
        "en": "FITNESS",
        "accent": "#c84b31",
        "badge_bg": "#fdecea",
    },
    "DRY": {
        "label": "日常日记",
        "en": "DIARY",
        "accent": "#2d6a4f",
        "badge_bg": "#e8f5ee",
    },
    "BLG": {
        "label": "博客文章",
        "en": "BLOG",
        "accent": "#1d4ed8",
        "badge_bg": "#e8f0fe",
    },
    "BDY": {
        "label": "每周体测",
        "en": "BODY",
        "accent": "#7c3aed",
        "badge_bg": "#f3e8ff",
    },
}


def load_or_create_secret(secret_path=DEFAULT_SECRET_PATH):
    if os.path.exists(secret_path):
        with open(secret_path, "r", encoding="utf-8") as f:
            s = f.read().strip()
            if s:
                return s
    os.makedirs(os.path.dirname(secret_path), exist_ok=True)
    s = secrets.token_hex(32)
    fd = os.open(secret_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(s + "\n")
    return s


def sign_card(secret, card_type, tag, amount):
    payload = f"ARAD1|{card_type}|{tag}|{int(amount)}"
    mac = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).digest()
    sig8 = base64.b32encode(mac[:5]).decode("ascii")[:8]
    return f"{CARD_PREFIX}-{card_type}-{tag}-{int(amount):04d}-{sig8}"


def verify_card(secret, code):
    if not code:
        return None
    norm = re.sub(r"\s+", "", str(code)).upper()
    parts = norm.split("-")
    if len(parts) != 5 or parts[0] != CARD_PREFIX:
        return None
    _, card_type, tag, amt_str, sig = parts
    if card_type not in TYPE_META:
        return None
    if not re.fullmatch(r"[A-Z0-9]{4,14}", tag):
        return None
    if not re.fullmatch(r"\d{2,5}", amt_str):
        return None
    amount = int(amt_str)
    if amount <= 0 or amount > 50000:
        return None
    expected = sign_card(secret, card_type, tag, amount)
    if not hmac.compare_digest(norm, expected):
        return None
    return {
        "code": norm,
        "type": card_type,
        "type_label": TYPE_META[card_type]["label"],
        "tag": tag,
        "amount": amount,
    }


def _to_int(val, default=0):
    try:
        return int(float(val))
    except Exception:
        return default


def _to_float(val, default=0.0):
    try:
        return float(val)
    except Exception:
        return default


def _clean_text_len(text):
    if not text:
        return 0
    s = re.sub(r"\s+", "", str(text))
    return len(s)


def _date_to_yymmdd(d_str):
    s = str(d_str or "").strip()[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return None
    return s[2:4] + s[5:7] + s[8:10]


def _date_to_iso_week(d_str):
    s = str(d_str or "").strip()[:10]
    try:
        dt = date.fromisoformat(s)
        iso = dt.isocalendar()
        return f"{str(iso[0])[2:]}W{iso[1]:02d}"
    except Exception:
        return None


def _resolve_runtime_paths(db_path, secret_path):
    resolved_db = db_path
    resolved_secret = secret_path

    if resolved_db == DEFAULT_DB_PATH:
        env_db = os.environ.get("BLOG_DB_PATH")
        if env_db:
            resolved_db = env_db
        else:
            try:
                from flask import current_app, has_app_context
                if has_app_context():
                    cfg_db = current_app.config.get("BLOG_DB_PATH") or current_app.config.get("SQLITE_DB_PATH")
                    if cfg_db:
                        resolved_db = str(cfg_db)
            except Exception:
                pass

    if resolved_secret == DEFAULT_SECRET_PATH:
        env_secret = os.environ.get("DNF_CARD_SECRET_PATH")
        if env_secret:
            resolved_secret = env_secret
        else:
            try:
                from flask import current_app, has_app_context
                if has_app_context():
                    cfg_secret = current_app.config.get("DNF_CARD_SECRET_PATH")
                    if cfg_secret:
                        resolved_secret = str(cfg_secret)
            except Exception:
                pass

    return resolved_db, resolved_secret


def collect_dnf_cards(
    db_path=DEFAULT_DB_PATH,
    secret_path=DEFAULT_SECRET_PATH,
    start_date=DEFAULT_START_DATE,
):
    db_path, secret_path = _resolve_runtime_paths(db_path, secret_path)
    secret = load_or_create_secret(secret_path)
    if not os.path.exists(db_path):
        return []

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    cur = conn.cursor()

    def load_table(tname):
        rows = cur.execute(
            "SELECT doc_id, body FROM documents WHERE table_name = ?", (tname,)
        ).fetchall()
        out = []
        for doc_id, body in rows:
            try:
                obj = json.loads(body)
                if isinstance(obj, dict):
                    out.append((doc_id, obj))
            except Exception:
                continue
        return out

    cards = []

    # 1. Workouts: max 1 card per calendar day (best entry of the day)
    fit_by_day = {}
    for doc_id, obj in load_table("workouts"):
        d = str(obj.get("entry_date") or "")[:10]
        if not d or d < start_date:
            continue
        dur = _to_int(obj.get("duration_min"), 0)
        rpe = _to_float(obj.get("rpe"), 0.0)
        ex_cnt = len(obj.get("exercises") or []) if isinstance(obj.get("exercises"), list) else 0
        day_type = str(obj.get("day_type") or "训练").strip() or "训练"
        is_gold = (dur >= 45) or (rpe >= 8.0) or (ex_cnt >= 5)
        amount = 1000 if is_gold else 800
        tier = "黄金体能卡" if is_gold else "标准训练卡"
        detail_parts = [day_type]
        if dur > 0:
            detail_parts.append(f"{dur}分钟")
        if rpe > 0:
            detail_parts.append(f"RPE {rpe:g}")
        if ex_cnt > 0:
            detail_parts.append(f"{ex_cnt}个动作")
        prev = fit_by_day.get(d)
        if prev is None or amount > prev["amount"]:
            fit_by_day[d] = {
                "type": "FIT",
                "date": d,
                "tag": _date_to_yymmdd(d),
                "amount": amount,
                "tier": tier,
                "summary": " · ".join(detail_parts),
                "doc_id": str(doc_id),
            }
    for d, item in fit_by_day.items():
        if item["tag"]:
            cards.append(item)

    # 2. Diaries: max 1 card per calendar day
    dry_by_day = {}
    for doc_id, obj in load_table("diaries"):
        d = str(obj.get("entry_date") or "")[:10]
        if not d or d < start_date:
            continue
        chars = _clean_text_len(obj.get("content"))
        is_long = chars >= 300
        amount = 400 if is_long else 300
        tier = "精写日记卡" if is_long else "日常日记卡"
        weather = str(obj.get("weather") or "").strip()
        summary = f"日记 {chars} 字" + (f" · {weather}" if weather else "")
        prev = dry_by_day.get(d)
        if prev is None or amount > prev["amount"]:
            dry_by_day[d] = {
                "type": "DRY",
                "date": d,
                "tag": _date_to_yymmdd(d),
                "amount": amount,
                "tier": tier,
                "summary": summary,
                "doc_id": str(doc_id),
            }
    for d, item in dry_by_day.items():
        if item["tag"]:
            cards.append(item)

    # 3. Blogs: 1 card per published blog post
    for doc_id, obj in load_table("blogs"):
        d = str(obj.get("date") or "")[:10]
        if not d or d < start_date:
            continue
        yymmdd = _date_to_yymmdd(d)
        if not yymmdd:
            continue
        chars = _clean_text_len(obj.get("content"))
        title = str(obj.get("title") or "未命名文章").strip()
        is_long = chars >= 1500
        amount = 2000 if is_long else 1200
        tier = "深渊长文卡" if is_long else "博客创作卡"
        tag = f"{yymmdd}B{doc_id}"
        cards.append(
            {
                "type": "BLG",
                "date": d,
                "tag": tag,
                "amount": amount,
                "tier": tier,
                "summary": f"《{title[:22]}》({chars} 字)",
                "doc_id": str(doc_id),
            }
        )

    # 4. Body metrics: max 1 card per ISO week
    bdy_by_week = {}
    for doc_id, obj in load_table("body_metrics"):
        d = str(obj.get("measured_date") or "")[:10]
        if not d or d < start_date:
            continue
        wk = _date_to_iso_week(d)
        if not wk:
            continue
        w = obj.get("weight_kg")
        waist = obj.get("waist_cm")
        parts = []
        if w not in (None, ""):
            parts.append(f"体重 {w}kg")
        if waist not in (None, ""):
            parts.append(f"腰围 {waist}cm")
        summary = " · ".join(parts) if parts else "体测记录"
        if wk not in bdy_by_week or d > bdy_by_week[wk]["date"]:
            bdy_by_week[wk] = {
                "type": "BDY",
                "date": d,
                "tag": wk,
                "amount": 150,
                "tier": "每周体测卡",
                "summary": f"{wk} · {summary}",
                "doc_id": str(doc_id),
            }
    for wk, item in bdy_by_week.items():
        cards.append(item)

    conn.close()

    # Sign and sort newest first
    for c in cards:
        meta = TYPE_META[c["type"]]
        c["type_label"] = meta["label"]
        c["type_en"] = meta["en"]
        c["accent"] = meta["accent"]
        c["badge_bg"] = meta["badge_bg"]
        c["rmb"] = round(c["amount"] / 100.0, 2)
        c["code"] = sign_card(secret, c["type"], c["tag"], c["amount"])

    cards.sort(key=lambda x: (x["date"], x["type"], x["tag"]), reverse=True)
    return cards


def get_cards_dashboard(
    db_path=DEFAULT_DB_PATH,
    secret_path=DEFAULT_SECRET_PATH,
    start_date=DEFAULT_START_DATE,
):
    cards = collect_dnf_cards(db_path=db_path, secret_path=secret_path, start_date=start_date)
    total_cera = sum(c["amount"] for c in cards)
    by_type = {}
    for t in ("FIT", "DRY", "BLG", "BDY"):
        sub = [c for c in cards if c["type"] == t]
        by_type[t] = {
            "label": TYPE_META[t]["label"],
            "count": len(sub),
            "cera": sum(c["amount"] for c in sub),
        }
    return {
        "start_date": start_date,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "total_cards": len(cards),
        "total_cera": total_cera,
        "total_rmb": round(total_cera / 100.0, 2),
        "by_type": by_type,
        "cards": cards,
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Export Arad DNF point cards from myBlog SQLite")
    parser.add_argument("--json", action="store_true", help="Output JSON dashboard")
    parser.add_argument("--start-date", default=DEFAULT_START_DATE)
    args = parser.parse_args()
    dash = get_cards_dashboard(start_date=args.start_date)
    if args.json:
        print(json.dumps(dash, ensure_ascii=False))
    else:
        print(f"Start: {dash['start_date']} | Cards: {dash['total_cards']} | Total Cera: {dash['total_cera']}")
        for c in dash["cards"]:
            print(f"  {c['date']} [{c['type_label']}] +{c['amount']:4d} | {c['code']} | {c['summary']}")
