# tests/test_poetry_meter.py
# -*- coding: utf-8 -*-
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import create_app
from app.auth import ADMIN_SESSION_KEY, CSRF_SESSION_KEY
from app.poetry import (
    PoetryManager,
    _normalize_liked_meters,
    get_empty_user_data,
    load_poetry_meters,
    load_user_data,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REAL_POEMS_PATH = PROJECT_ROOT / "app" / "data" / "poems.json"
REAL_METERS_PATH = PROJECT_ROOT / "app" / "data" / "poetry_meters.json"
BRUSH_IMAGES_DIR = PROJECT_ROOT / "static" / "images" / "poetry"


class TestPoetryMeterDataAndAssets(unittest.TestCase):
    """格律数据完整性、无损对齐与静态资源校验"""

    def test_meters_json_covers_all_365_poems_and_matches_content_losslessly(self):
        self.assertTrue(REAL_POEMS_PATH.exists())
        self.assertTrue(REAL_METERS_PATH.exists())

        with open(REAL_POEMS_PATH, "r", encoding="utf-8") as f:
            poems_data = json.load(f)
        meters_data = load_poetry_meters(str(REAL_METERS_PATH))

        poems = poems_data.get("poems", [])
        meter_poems = meters_data.get("poems", {})
        templates = meters_data.get("cipai_templates", {})

        self.assertEqual(len(poems), 365)
        self.assertEqual(len(meter_poems), 365)
        self.assertEqual(len(templates), 99)

        for tid, tpl in templates.items():
            self.assertIsInstance(tpl, dict)
            self.assertTrue(tpl.get("name"), f"模板 {tid} 缺少 name")
            self.assertTrue(tpl.get("stanzas"), f"模板 {tid} 的 stanzas 为空")

        for poem in poems:
            pid = poem["id"]
            self.assertIn(pid, meter_poems, f"格律表缺少诗词 {pid}")
            m = meter_poems[pid]
            self.assertIn(m["mode"], ("full_meter", "ancient_rhyme", "qu_rhyme"))
            if m["mode"] == "full_meter":
                self.assertTrue(m.get("template_id"), f"{pid} 为 full_meter 但 template_id 为空")
                self.assertIn(m["template_id"], templates, f"{pid} 引用的模板不存在: {m['template_id']}")
            else:
                self.assertEqual(m.get("template_id", ""), "", f"{pid} 为 {m['mode']} 时 template_id 应为空")

            content_lines = poem["content"]
            meter_lines = m["lines"]
            self.assertEqual(len(meter_lines), len(content_lines), f"{pid} 行数不一致")
            for idx, (orig_line, m_line) in enumerate(zip(content_lines, meter_lines)):
                rebuilt = "".join(item.get("p") or item.get("c") or "" for item in m_line)
                self.assertEqual(rebuilt, orig_line, f"{pid} 第 {idx} 行逐字对齐失败")

    def test_six_brush_ring_png_assets_exist(self):
        expected = [
            "ring_v1.png",
            "ring_v2.png",
            "ring_v3.png",
            "ring_v4.png",
            "half_v2.png",
            "half_v3.png",
        ]
        for fname in expected:
            fpath = BRUSH_IMAGES_DIR / fname
            self.assertTrue(fpath.is_file(), f"缺少毛笔飞白圈资源: {fpath}")
            self.assertGreater(fpath.stat().st_size, 0, f"毛笔飞白圈资源为空文件: {fpath}")


class TestPoetryMeterBackendAndRoutes(unittest.TestCase):
    """后端格律 API、私藏词谱双轨持久化及 SSR 渲染测试"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.user_data_path = Path(self.temp_dir.name) / "poetry_user_data.json"
        self.lock_path = Path(self.temp_dir.name) / "poetry_user_data.lock"

        self.app = create_app()
        self.app.config.update(
            TESTING=True,
            POETRY_USER_DATA_PATH=str(self.user_data_path),
            POETRY_DATASET_PATH=str(REAL_POEMS_PATH),
            POETRY_METERS_PATH=str(REAL_METERS_PATH),
            POETRY_ALLOW_ANONYMOUS_WRITE=False,
        )

        self.manager = PoetryManager(
            poems_path=str(REAL_POEMS_PATH),
            user_data_path=str(self.user_data_path),
            lock_path=str(self.lock_path),
            meters_path=str(REAL_METERS_PATH),
        )

        self.patcher_route = patch("app.routes.get_poetry_manager", return_value=self.manager)
        self.patcher_mod = patch("app.poetry.get_poetry_manager", return_value=self.manager)
        self.patcher_route.start()
        self.patcher_mod.start()

    def tearDown(self):
        self.patcher_route.stop()
        self.patcher_mod.stop()
        self.temp_dir.cleanup()

    @staticmethod
    def _login_admin(client):
        with client.session_transaction() as sess:
            sess[ADMIN_SESSION_KEY] = True

    def _get_csrf_token(self, client) -> str:
        self._login_admin(client)
        res = client.get("/poetry")
        self.assertEqual(res.status_code, 200)
        with client.session_transaction() as sess:
            token = sess.get(CSRF_SESSION_KEY) or sess.get("_csrf_token")
        self.assertIsNotNone(token)
        return token

    def test_backward_compatibility_for_old_user_data_without_liked_meters(self):
        legacy_payload = {
            "version": 1,
            "liked_poem_ids": ["poem_01"],
            "liked_excerpts": [],
            "tag_weights": {},
            "interaction_history": [],
        }
        with open(self.user_data_path, "w", encoding="utf-8") as f:
            json.dump(legacy_payload, f, ensure_ascii=False)

        loaded = load_user_data(str(self.user_data_path))
        self.assertEqual(loaded["liked_poem_ids"], ["poem_01"])
        self.assertEqual(loaded["liked_meters"], [])
        self.assertEqual(get_empty_user_data()["liked_meters"], [])
        self.assertEqual(
            _normalize_liked_meters(["bad", {"template_id": ""}, {"template_id": "临江仙", "name": "临江仙"}, {"template_id": "临江仙"}]),
            [{
                "template_id": "临江仙",
                "name": "临江仙",
                "category": "",
                "spec": "",
                "rhyme_desc": "",
                "sample_poem_id": "",
                "sample_label": "",
                "saved_at": "",
            }],
        )

    def test_get_poetry_meter_for_ci_excerpt_shift_shi_ancient_qu_and_404(self):
        with self.app.test_client() as client:
            # 1. 节选词 poem_01 (临江仙)
            res01 = client.get("/api/poetry/meter/poem_01")
            self.assertEqual(res01.status_code, 200)
            d01 = res01.get_json()
            self.assertEqual(d01["status"], "success")
            self.assertEqual(d01["poem_id"], "poem_01")
            self.assertEqual(d01["meter"]["mode"], "full_meter")
            self.assertEqual(d01["meter"]["template_id"], "临江仙")
            self.assertIn("excerpt_note", d01["meter"])
            self.assertIsNotNone(d01["template"])

            # 2. 换韵词《清平乐》poem_06
            res06 = client.get("/api/poetry/meter/poem_06")
            self.assertEqual(res06.status_code, 200)
            d06 = res06.get_json()
            self.assertEqual(d06["meter"]["template_id"], "清平乐")
            self.assertEqual(d06["meter"]["stanza_breaks"], [2])
            self.assertTrue(
                any(c.get("shift") is True and c.get("rc") == "ink" for line in d06["meter"]["lines"] for c in line)
            )

            # 3. 近体诗 poem_17
            res17 = client.get("/api/poetry/meter/poem_17")
            self.assertEqual(res17.status_code, 200)
            d17 = res17.get_json()
            self.assertEqual(d17["meter"]["mode"], "full_meter")
            self.assertEqual(d17["template"]["category"], "近体诗律")

            # 4. 古体诗 poem_53
            res53 = client.get("/api/poetry/meter/poem_53")
            self.assertEqual(res53.status_code, 200)
            d53 = res53.get_json()
            self.assertEqual(d53["meter"]["mode"], "ancient_rhyme")
            self.assertEqual(d53["meter"]["template_id"], "")
            self.assertIsNone(d53["template"])

            # 5. 元曲 poem_29
            res29 = client.get("/api/poetry/meter/poem_29")
            self.assertEqual(res29.status_code, 200)
            d29 = res29.get_json()
            self.assertEqual(d29["meter"]["mode"], "qu_rhyme")
            self.assertEqual(d29["meter"]["template_id"], "")
            self.assertIsNone(d29["template"])

            # 6. 不存在的 poem_id -> 404
            res404 = client.get("/api/poetry/meter/poem_not_exists_999")
            self.assertEqual(res404.status_code, 404)

    def test_get_poetry_meter_templates_list_single_and_404(self):
        with self.app.test_client() as client:
            res_list = client.get("/api/poetry/meter_templates")
            self.assertEqual(res_list.status_code, 200)
            data_list = res_list.get_json()
            self.assertEqual(data_list["status"], "success")
            self.assertEqual(data_list["total"], 99)
            self.assertEqual(len(data_list["templates"]), 99)
            self.assertNotIn("stanzas", data_list["templates"][0])

            res_one = client.get("/api/poetry/meter_templates?template_id=清平乐")
            self.assertEqual(res_one.status_code, 200)
            data_one = res_one.get_json()
            self.assertEqual(data_one["status"], "success")
            self.assertEqual(data_one["template"]["id"], "清平乐")
            self.assertIn("stanzas", data_one["template"])

            res_404 = client.get("/api/poetry/meter_templates?template_id=不存在词牌")
            self.assertEqual(res_404.status_code, 404)

    def test_post_poetry_meter_like_csrf_guest_admin_idempotent_unlike_and_404(self):
        # 1. CSRF 403 拦截（session 中有 token 时必须校验）
        with self.app.test_client() as client:
            _ = self._get_csrf_token(client)
            res_no_csrf = client.post(
                "/api/poetry/meter_like",
                data=json.dumps({"template_id": "清平乐", "action": "like"}),
                content_type="application/json",
            )
            self.assertEqual(res_no_csrf.status_code, 403)

        # 2. 访客模式：返回 guest_local 且不落盘
        with self.app.test_client() as guest_client:
            res_guest = guest_client.post(
                "/api/poetry/meter_like",
                data=json.dumps({"template_id": "清平乐", "action": "like"}),
                content_type="application/json",
            )
            self.assertEqual(res_guest.status_code, 200)
            gdata = res_guest.get_json()
            self.assertEqual(gdata["status"], "guest_local")
            self.assertFalse(gdata["persisted"])
            self.assertFalse(gdata["authenticated"])
            self.assertEqual(gdata["template_id"], "清平乐")
            self.assertTrue(gdata["liked"])
            self.assertEqual(gdata["template"]["name"], "清平乐")
            self.assertFalse(self.user_data_path.exists(), "访客模式绝不能落盘写入")

        # 3. 管理员模式：收藏、幂等重复收藏、偏好接口返回、取消收藏、无效模板 404
        with self.app.test_client() as admin_client:
            token = self._get_csrf_token(admin_client)
            headers = {"X-CSRF-Token": token}

            res_404 = admin_client.post(
                "/api/poetry/meter_like",
                data=json.dumps({"template_id": "不存在的词牌", "action": "like"}),
                content_type="application/json",
                headers=headers,
            )
            self.assertEqual(res_404.status_code, 404)

            res_bad_action = admin_client.post(
                "/api/poetry/meter_like",
                data=json.dumps({"template_id": "清平乐", "action": "invalid"}),
                content_type="application/json",
                headers=headers,
            )
            self.assertEqual(res_bad_action.status_code, 400)

            res_like1 = admin_client.post(
                "/api/poetry/meter_like",
                data=json.dumps({"template_id": "清平乐", "action": "like"}),
                content_type="application/json",
                headers=headers,
            )
            self.assertEqual(res_like1.status_code, 200)
            d1 = res_like1.get_json()
            self.assertEqual(d1["status"], "success")
            self.assertTrue(d1["persisted"])
            self.assertTrue(d1["authenticated"])
            self.assertTrue(d1["liked"])
            self.assertEqual(len(d1["liked_meters"]), 1)
            self.assertEqual(d1["liked_meters"][0]["template_id"], "清平乐")

            # 幂等重复收藏
            res_like2 = admin_client.post(
                "/api/poetry/meter_like",
                data=json.dumps({"template_id": "清平乐", "action": "like"}),
                content_type="application/json",
                headers=headers,
            )
            self.assertEqual(res_like2.status_code, 200)
            self.assertEqual(len(res_like2.get_json()["liked_meters"]), 1)

            # 再收藏一首《临江仙》并校验 user_preferences
            admin_client.post(
                "/api/poetry/meter_like",
                data=json.dumps({"template_id": "临江仙", "action": "like"}),
                content_type="application/json",
                headers=headers,
            )
            prefs_res = admin_client.get("/api/poetry/user_preferences")
            self.assertEqual(prefs_res.status_code, 200)
            prefs = prefs_res.get_json()
            self.assertEqual([m["template_id"] for m in prefs["liked_meters"]], ["临江仙", "清平乐"])

            # 验证磁盘落盘
            self.assertTrue(self.user_data_path.exists())
            disk = json.loads(self.user_data_path.read_text(encoding="utf-8"))
            self.assertEqual([m["template_id"] for m in disk["liked_meters"]], ["临江仙", "清平乐"])

            # 取消收藏《清平乐》
            res_unlike = admin_client.post(
                "/api/poetry/meter_like",
                data=json.dumps({"template_id": "清平乐", "action": "unlike"}),
                content_type="application/json",
                headers=headers,
            )
            self.assertEqual(res_unlike.status_code, 200)
            du = res_unlike.get_json()
            self.assertFalse(du["liked"])
            self.assertEqual([m["template_id"] for m in du["liked_meters"]], ["临江仙"])

    def test_poetry_hall_ssr_contains_meter_elements_and_excludes_draft_inputs(self):
        with self.app.test_client() as client:
            self._login_admin(client)
            self.manager.record_meter_like("清平乐", "like")

            res = client.get("/poetry")
            self.assertEqual(res.status_code, 200)
            html = res.get_data(as_text=True)

            required_fragments = [
                'id="poetryHall"',
                'id="immersiveCardInner"',
                'is-flipped',
                'id="stageBackVerses"',
                'class="poem-reading-line verse-line verse-line-item"',
                'class="verse-line-dot"',
                'class="verse-line-text"',
                'id="btnImmLike"',
                'id="btnFlipCard"',
                'id="poetrySalonPanel"',
                'class="poetry-notebook-panel"',
                'id="tabExcerpts"',
                'id="tabPoems"',
                'id="tabMeters"',
                'id="notebookExcerptsList"',
                'id="notebookPoemsList"',
                'id="notebookMetersList"',
                'id="excerptPopover"',
                'id="btnPopoverExcerptLike"',
                'id="meterDockPanel"',
                'id="btnMeterToggle"',
                'id="btnMeterDock"',
                'id="btnMeterCollect"',
                'id="poetryCharTooltip"',
                'poetry.css?v=20261206-stream',
                'poetry.js?v=20261206-stream',
                '〔清平乐〕',
            ]
            for frag in required_fragments:
                self.assertIn(frag, html, f"/poetry SSR 页面缺失预期元素: {frag}")

            # 严格遵守决定：不做填词输入框
            self.assertNotIn("draft-input-line", html)
            self.assertNotIn("展开案头试填", html)

    def test_frontend_js_meter_overlay_dock_and_clean_selection_text(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("Node.js 不可用")

        js_path = PROJECT_ROOT / "static" / "js" / "poetry.js"
        with open(REAL_METERS_PATH, "r", encoding="utf-8") as f:
            meters_data = json.load(f)

        qpl_meter = meters_data["poems"]["poem_06"]
        qpl_tpl = meters_data["cipai_templates"]["清平乐"]
        ancient_meter = meters_data["poems"]["poem_53"]

        script = f"""
const assert = require("assert");
const store = {{}};
global.localStorage = {{
  getItem: (k) => (Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null),
  setItem: (k, v) => {{ store[k] = String(v); }},
}};
global.window = {{
  innerWidth: 1280,
  location: {{ pathname: "/poetry", search: "" }},
  history: {{ replaceState: () => {{}} }},
  getSelection: () => ({{ isCollapsed: true, rangeCount: 0, toString: () => "" }}),
  addEventListener: () => {{}},
  removeEventListener: () => {{}},
}};

function makeEl(id, tag = "div", initialClasses = []) {{
  const el = {{
    id,
    tagName: tag.toUpperCase(),
    textContent: "",
    _innerHTML: "",
    hidden: false,
    offsetWidth: 40,
    style: {{}},
    attrs: {{}},
    children: [],
    listeners: {{}},
    classList: {{
      _set: new Set(initialClasses),
      add(...cls) {{ cls.forEach(c => this._set.add(c)); }},
      remove(...cls) {{ cls.forEach(c => this._set.delete(c)); }},
      toggle(c, force) {{
        if (force === true) {{ this._set.add(c); return true; }}
        if (force === false) {{ this._set.delete(c); return false; }}
        if (this._set.has(c)) {{ this._set.delete(c); return false; }}
        this._set.add(c); return true;
      }},
      contains(c) {{ return this._set.has(c); }}
    }},
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }},
    addEventListener(ev, fn) {{ (this.listeners[ev] = this.listeners[ev] || []).push(fn); }},
    appendChild(child) {{ this.children.push(child); return child; }},
    contains() {{ return false; }},
    closest() {{ return null; }},
    scrollIntoView() {{}},
    querySelector(sel) {{
      if (sel === ".page-curl-label") return this._curlLabel || null;
      if (sel === ".seal-caption") return this._sealCaption || null;
      return null;
    }},
    querySelectorAll() {{ return []; }}
  }};
  Object.defineProperty(el, "innerHTML", {{
    get() {{ return this._innerHTML; }},
    set(v) {{
      this._innerHTML = String(v);
      if (this._innerHTML === "") {{
        this.children = [];
      }}
    }}
  }});
  return el;
}}

const ids = [
  "immersiveCardInner", "poetryDeskSplit", "poetryBackPaper", "meterDockPanel",
  "dockTitle", "dockSpec", "dockExcerptNote", "dockLines", "dockLegend",
  "btnDockClose", "btnDockCollectMeter", "dockCollectMeterText", "btnDockLoadSample",
  "meterRibbonBar", "btnMeterToggle", "btnMeterToggleLabel", "btnMeterDock",
  "btnMeterDockLabel", "btnMeterCollect", "btnMeterCollectLabel", "inlineMeterLegend",
  "poetryCharTooltip", "btnFlipCard", "flipCardLabel", "btnImmLike", "immLikeBtnText",
  "stageBackKicker", "stageBackTitle", "stageBackAuthor", "stageBackVerses",
  "stageGenreLabel", "stageQuoteLines", "stageFrontAuthor", "stageFrontTags",
  "tabExcerpts", "tabPoems", "tabMeters", "countExcerpts", "countPoems", "countMeters",
  "notebookExcerptsList", "notebookPoemsList", "notebookMetersList",
  "excerptsListBody", "poemsListBody", "metersListBody",
  "excerptsEmptyTip", "poemsEmptyTip", "metersEmptyTip"
];
const nodeById = {{}};
ids.forEach(id => {{
  nodeById[id] = makeEl(id, "div", id === "immersiveCardInner" ? ["poetry-flip-grid", "poetry-stage-card", "is-flipped"] : []);
}});
nodeById.btnFlipCard._curlLabel = nodeById.flipCardLabel;
nodeById.btnImmLike._sealCaption = makeEl("", "span");

const rootEl = makeEl("poetryHall", "main");
rootEl.querySelector = (sel) => nodeById[sel.replace(/^#/, "")] || null;
rootEl.querySelectorAll = () => [];

global.document = {{
  visibilityState: "visible",
  createElement: (tag) => makeEl("", tag),
  getElementById: (id) => nodeById[id] || makeEl(id, "div"),
  addEventListener: () => {{}},
  removeEventListener: () => {{}},
}};

const {{ PoetryHallApp }} = require({json.dumps(str(js_path))});
const poems = [
  {{
    id: "poem_06",
    title: "清平乐·秋风",
    author: "晏殊",
    dynasty: "北宋",
    cipai: "清平乐",
    highlight: "金风细细，叶叶梧桐坠。",
    content: ["金风细细，叶叶梧桐坠。", "绿酒初尝人易醉，一枕小窗浓睡。", "紫薇朱槿花残，斜阳却照阑干。", "双燕欲归时节，银屏昨夜微寒。"],
    tags: {{ style: "清丽婉约" }},
    is_handwritten: false
  }},
  {{
    id: "poem_53",
    title: "郡斋雨中与诸文士燕集",
    author: "韦应物",
    dynasty: "唐代",
    cipai: "",
    highlight: "今朝郡斋冷，忽念山中客。",
    content: ["今朝郡斋冷，忽念山中客。"],
    tags: {{ style: "澄澈疏朗" }},
    is_handwritten: false
  }}
];
const meterMap = {{
  poem_06: {{ poem_id: "poem_06", meter: {json.dumps(qpl_meter, ensure_ascii=False)}, template: {json.dumps(qpl_tpl, ensure_ascii=False)} }},
  poem_53: {{ poem_id: "poem_53", meter: {json.dumps(ancient_meter, ensure_ascii=False)}, template: null }}
}};

const mockApi = {{
  isAuthenticated: true,
  async getDataset() {{ return {{ poems, total: 2 }}; }},
  async getPreferences() {{ return {{ liked_poem_ids: [], liked_excerpts: [], liked_meters: [], tag_weights: {{}}, seen_counts: {{}}, recent_seen_ids: [] }}; }},
  async getPoemMeter(pid) {{ return meterMap[pid] || null; }},
  async getMeterTemplate(tid) {{ return tid === "清平乐" ? meterMap.poem_06.template : null; }},
  async toggleMeterLike(tpl, willLike) {{
    return {{ status: "success", liked: willLike, liked_meters: willLike ? [{{ template_id: tpl.id, name: tpl.name, spec: tpl.spec, sample_poem_id: tpl.sample_poem_id, sample_label: tpl.sample_label }}] : [] }};
  }},
  recordEffectiveDwell() {{ return null; }},
  recordInteraction() {{}}
}};

(async () => {{
  const app = new PoetryHallApp(rootEl, mockApi);
  await new Promise(r => setTimeout(r, 30));

  // 默认素笺态
  assert.strictEqual(app.meterMode, "hidden");
  assert.strictEqual(nodeById.btnMeterDock.hidden, true);
  assert.strictEqual(nodeById.btnMeterCollect.hidden, true);

  // 点击显格律 -> overlay，渲染逐字节点与换韵空 span，且剥离标签后为纯原诗文本
  await app.handleMeterToggleClick();
  assert.strictEqual(app.meterMode, "overlay");
  assert.strictEqual(nodeById.poetryBackPaper.classList.contains("is-meter-overlay"), true);
  assert.strictEqual(nodeById.btnMeterDock.hidden, false);
  assert.strictEqual(nodeById.btnMeterCollect.hidden, false);

  const line2Html = nodeById.stageBackVerses.children[2].innerHTML;
  assert.ok(line2Html.includes("rhyme-shift-chip"), "换韵微标应存在");
  assert.ok(!line2Html.includes(">换<"), "换韵微标不得在 DOM 中放入字面文本“换”");
  const strippedText = line2Html.replace(/<[^>]+>/g, "");
  assert.strictEqual(strippedText, poems[0].content[2], "格律叠加后的文本节点必须 100% 等于原诗文本");

  // 移至左案对照
  await app.handleMeterDockClick();
  assert.strictEqual(app.meterMode, "docked");
  assert.strictEqual(nodeById.meterDockPanel.hidden, false);
  assert.strictEqual(nodeById.poetryDeskSplit.classList.contains("is-docked-left"), true);
  assert.strictEqual(nodeById.dockTitle.textContent, "清平乐");
  assert.ok(!nodeById.dockLines.innerHTML.includes("draft-input-line"), "不得包含试填输入框");

  // 切换到无模板古体诗 poem_53，应自动平滑退回 overlay 且隐藏左案与收谱按钮
  app.currentPoem = poems[1];
  app.renderCurrentPoem();
  await new Promise(r => setTimeout(r, 30));
  assert.strictEqual(app.meterMode, "overlay");
  assert.strictEqual(nodeById.meterDockPanel.hidden, true);
  assert.strictEqual(nodeById.btnMeterDock.hidden, true);
  assert.strictEqual(nodeById.btnMeterCollect.hidden, true);

  app.dwellTracker.destroy();
  console.log("POETRY_METER_JS_OK");
}})();
"""
        proc = subprocess.run(
            [node_bin, "-e", script],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"Node meter test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertIn("POETRY_METER_JS_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
