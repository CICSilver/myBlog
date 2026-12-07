# 书房阅读器「朱批圈点 · 已掌握词库 · 原著对照」实施设计方案

> **当前基线**：commit `c71d9f3`（已完成 EPUB 自动纯文本抽取 `<book_id>.text/`、常驻 `neon-high` 哲学边批对谈、方案 B 零重排智能左移右侧抽屉、划词引用与书签、可收放案几工具）。
>
> **文档目标**：为下一阶段开发提供开箱即用的完整规格，包含产品交互约束、后端 API 与缓存设计、原著防幻觉检索、独立快速标注通道、前端程序化手绘引擎架构，以及未来给右侧边批对谈扩展「绘图 Skill（逻辑连线/概念图）」的预留接口。

---

## 1. 开工前待用户最终拍板的 2 个小开关

以下两项为轻量化偏好选项，开工前与用户确认即可：

1. **朱批触发节奏**
   - **选项 A（推荐）**：顶栏增加一颗「朱批」开关（`localStorage` 记忆状态）。开启时，进入未标注的新章节停留 `2s` 防抖后后台静默点校并慢笔浮现，标完永久缓存；翻回已标章节 `0ms` 秒出；关闭时一键隐藏全部圈线且绝不发请求。
   - **选项 B**：纯手动点击「点校本节」才触发，标完永久缓存。
2. **朱批快速通道默认模型**
   - 服务器 `agy acp` 已确认可用：`gemini-4-neon-low`、`gemini-4-hydrogen-low`、`gemini-4-hydrogen-medium` 等。
   - **推荐默认**：`gemini-4-neon-low`（与主对谈 `neon-high` 同源哲学语义理解力，低思考档响应快，通过环境变量 `STUDY_ANNOTATE_MODEL` 可一键切换至 `gemini-4-hydrogen-low`）。

---

## 2. 产品目标与核心体验约束（已与用户对齐）

### 2.1 纸面视觉原则（极简克制）
- **只画两类有机手绘笔触**（不往纸面强写文字、不铺背景高亮底色、不挂生硬「注」圆圈，彻底杜绝叠字与窄屏白边不足问题）：
  1. **手绘红圈（`circle`）**：圈出 2~7 字核心复合术语/概念枢纽（例如海德格尔阅读中的 `存在者层次`、`存在论`、`存在论生存论`、`此在`、`上手状态`）。
  2. **跨行自适应波浪线（`wavy`）**：划出 8~32 字绕口长定语、译文难句或关键论断（例如 `先于存在论的实际生存上的含义`）。
- **零底色高亮**：笔触本身即是清晰提示；鼠标悬停时仅让对应红圈/波浪线柔和提亮加粗一丝。
- **慢笔思考动效**：新标注落成时按正文顺序用 SVG `stroke-dashoffset` 缓缓一笔一划描出；命中缓存或缩放/调字号重算时瞬时贴合渲染，不重复播动画。
- **全端一致**：桌面端、笔记本（含打开方案 B 对谈左移态）、移动端均在 `.book-sheet` 内部相对定位叠层，调字号（15~24px）、行距、栏宽（580~880px）、切纸色（宣纸/羊皮/夜墨）实时重算 0 偏移。

### 2.2 点击原句弹出「清秀楷体注解小笺」
- 字体固定使用清秀楷体链：`"Kaiti SC", "STKaiti", "KaiTi", "FangSong", "Noto Serif SC", serif`。
- 小笺自上而下结构：
  1. **词头 + 分类标**：如 `存在者层次` · `核心圈点` / `难点句注`。
  2. **白话释义（50~110 字）**：先用日常大白话把黑话或绕口句拆明白，再说明其在当前段落论证中的作用；若是译名可顺带附公认外文原词（如 `ontisch` / `ontologisch`），严禁 1/2/3 分点作文。
  3. **原著对照栏（仅在关联原著命中真原文时展示）**：底部细竖线小一号宋体引文区，格式为 `《原著书名》· 节名：「真原文短摘句」`。
  4. **底栏两颗轻操作**：
     - 左：**「已掌握 · 不再提示」**（加入本书注解黑名单，前端 0ms 隐藏该词圈线并提供 3 秒可撤回 Toast）。
     - 右：**「带入对谈 ↗」**（自动打开右侧 `neon-high` 边批抽屉，将该原句与注解带入待引用卡片，方便无缝深聊）。

### 2.3 注解黑名单（已掌握词库 `known_terms`）
- **不做“全书仅首次出现注解”**：哲学概念往往需跨章反复见到多次才能消化。
  - **单块/同页内去重**：同一文本块内同一术语仅标最关键那一处，不重复画圈。
  - **跨章持续注解**：只要未拉入黑名单，后文再出现仍可注解。
- **按书独立存储**：哲学译词跨作者语义差异极大（如康德与黑格尔的「直观」、海德格尔与维特根斯坦的「世界」），黑名单按书存在书籍元数据 `known_terms: list[str]` 中，随删书清理。
- **双向生效**：
  1. **前端即时过滤**：拉黑后立刻隐去当前页及所有已缓存章节中对应词条的圈线；移出黑名单后已缓存注解即时恢复，无需重调模型。
  2. **后端后续增量避让**：对未缓存的新章节发起朱批时，将本书 `known_terms` 发给 AI，提示词明确跳过已掌握词，把每块 5~8 处宝贵名额自动留给新术语与更深难句。
- **管理入口（防误点）**：在左侧抽屉（现已有「卷目目录」「本书书签」）增加轻量「已掌握词」管理区或第三标签，支持查看与一键移出黑名单。

### 2.4 关联对照原著（如读陈嘉映读本，带上《存在与时间》原书）
- **复用书房已有藏书（不造第二套上传系统）**：
  - 用户将原著（如《存在与时间》）照常上传到书房（上传时已由 `app/study_epub.py` 自动抽取干净的 `<book_id>.text/INDEX.md` + `chapters/*.txt`）。
  - 在书架页「编辑书目」弹窗（`templates/study.html` + `static/js/study_shelf.js`）增加 **「关联对照原著（选填，最多 2 本）」**，从书房其他已上传藏书中勾选，存为书籍元数据 `reference_book_ids: list[str]`。
- **两处自动受益**：
  1. **右侧 `neon-high` 边批对谈**：`app/routes.py` 构建伴读 book 上下文时，一并附带 `reference_books` 的书名、作者与 `.text/` 绝对路径，方便 `study-companion` 用已有 `grep_search`/`read_file` 直接查原书回答追问。
  2. **页面「朱批」快速注解（防慢 + 零幻觉）**：后端在调用朱批模型前，用纯 Python 在 ~50ms 内基于当前章节标题、高频专名/引号词检索关联原著的 `.text/chapters/*.txt`，筛出最相关的 1~2 段真原文（总计 ~1500~2000 字，带精确原著节名）随当前正文一次性喂给模型；提示词硬约束**只在附带真原文里找到真实对应处时才填 `source_ref`，严禁凭记忆编造原著引文**。

---

## 3. 提示词规范与严格输出协议（`study-annotator`）

### 3.1 专用无工具 Agent 配置（服务端）
新建 `/root/.gemini/config/agents/study-annotator.md`（与现有 `/root/.gemini/config/agents/study-companion.md` 物理隔离）：
- **工具权限**：禁用所有文件、命令行、联网、MCP 与子代理工具（纯文本单轮直出，零 tool-call 延迟）。
- **核心 System Prompt 要点**：
  - 角色：精通中西方哲学与思想史的精读点校助手，负责为中文读者做克制的「朱批圈点」。
  - 选词准则：
    - `circle`（2~7 字）：优先圈出带特殊哲学/学术含义的复合术语与易混概念对子（如 `存在者层次`、`存在论`、`存在论生存论`、`先验统觉`），不圈常识词、人名、过渡虚词；同一文本块内同一术语只圈最关键一处。
    - `wavy`（8~32 字）：划出句法缠绕、多层定语嵌套或转折紧凑的核心论断。
    - **严守黑名单**：`known_terms` 列表中的词一律跳过，把名额留给读者尚未掌握的新词与难句。
    - **密度上限**：每 ~1500~2000 字严格输出 **5~8 条**（约 2~4 个 `circle` + 2~4 个 `wavy`），宁缺毋滥。
  - 精确锚定铁律：
    - 输入文本每段前缀 `[B<block_index>]`（对应正文 `data-block-idx`）。
    - `quote` 必须**逐字原样摘自输入正文中的连续子串**，严禁改写标点、删字或使用省略号 `…`。
  - 原著对照防幻觉铁律：
    - 仅当请求中提供了 `reference_excerpts` 且其中确实出现对应论述时，才填写 `source_ref`；其中 `excerpt` 必须逐字摘自所提供的 `reference_excerpts`（<= 80 字）；否则必须为 `null`。
  - 输出格式：仅输出合法 JSON 对象，不附带 Markdown 说明废话。

### 3.2 JSON Schema 契约
```json
{
  "marks": [
    {
      "id": "m1",
      "block_index": 2,
      "quote": "存在者层次",
      "type": "circle",
      "term": "存在者层次（ontisch）",
      "kind": "核心圈点",
      "note": "指停留在「具体有哪些东西存在」的经验事实层面——把世界看成装满石头、桌椅等现成物件的大容器，与追问「存在本身何以可能」的存在论层次相对。",
      "source_ref": {
        "book_title": "存在与时间",
        "chapter_title": "第十四节 一般世界之为世界的观念",
        "excerpt": "世界作为存在者层次上的概念，指能够现成存在于世界之内的存在者的总体。"
      }
    }
  ]
}
```
> 校验兜底：后端解析 JSON 时兼容剥离围栏 ```` ```json ````，过滤字段缺失、空 `quote`、`quote` 不在原文中的项，截断超长 `note`（<= 240 字），并规范化 `type` 仅允许 `"circle"` / `"wavy"`。

---

## 4. 后端与守护进程架构设计

### 4.1 数据存储与缓存位置
1. **书籍元数据扩展（`app/study_store.py`）**：
   - `known_terms`: `list[str]`（单本书上限如 300 条，自动去重与 strip，长度 <= 40 字）。
   - `reference_book_ids`: `list[str]`（最多 2 本，校验不能包含自身 `book_id`，且目标书籍存在；当被引用的原著被删除时，读取阶段优雅忽略已失效 ID）。
2. **章节朱批持久化缓存**：
   - 存放路径：`<books_dir>/<book_id>.text/annotations/<spine_index>.json`（随 `delete_book` 删除 `<book_id>.text/` 自动一并清理）。
   - 缓存结构：
     ```json
     {
       "version": 1,
       "book_id": "...",
       "spine_index": 3,
       "model": "gemini-4-neon-low",
       "reference_fingerprint": "ref_id1,ref_id2",
       "known_terms_snapshot": ["此在"],
       "created_at": "2026-12-07T...",
       "marks": [ ... ]
     }
     ```
   - 原子写入（临时文件 + `os.replace`）+ 章节级进程内并发去重锁，避免同一章重复触发两次模型请求。

### 4.2 长章分块与原著 50ms 本地检索引擎（新建模块 `app/study_annotations.py`）
- **正文块提取**：复用 `app/study_epub.py` 解析当前 `spine_index` 的正文块，得到带真实 `block_index` 的 `[(block_index, plain_text), ...]`（确保 `[B<idx>]` 与前端 DOM `data-block-idx` 100% 一致！）。
- **长章自动切片**：若章节总字符数 > `2600` 字，按自然段边界切分为约 `1800~2200` 字/块，分块调用并合并 `marks`（单章总条数设合理上限，如每 2000 字最多 8 条，全章封顶 28 条，控制耗时与 Token）。
- **纯 Python 原著片段检索（无外部向量库依赖）**：
  - 从当前章节提取：章节标题词 + 双引号内高频词 + 2~6 字中文高频词组（去除常见停用词）。
  - 遍历每个关联原著 `<ref_id>.text/chapters/*.txt`（通常几十个小文件、合计几百 KB，纯内存扫一遍 < 50ms）：
    - 先按标题相似度 + 术语命中密度选出 Top 2 原著章节；
    - 再在选中章节内按滑动窗口（~600~900 字）评分，取出 Top 2 段落窗口（合计控制在 ~1800 字以内），连同 `book_title` 与 `chapter_title` 一并传给朱批端点。

### 4.3 守护进程独立快速通道（`/opt/argon-hub/study_companion_daemon.py`）
- **物理隔离，不阻塞主对谈**：
  - 保留现有 `PersistentStudyAcpPool`（`--agent study-companion`，`gemini-4-neon-high`）不动。
  - 在同一守护进程内新增独立锁的按需子池 `StudyAnnotatorAcpWorker`：
    - 启动参数：`agy acp --dangerously-skip-permissions --agent study-annotator`（不挂 `--add-dir`、无工具权限）。
    - 每次标注新建无状态临时 session，调用 `session/set_model` 设为 `STUDY_ANNOTATE_MODEL`（默认 `gemini-4-neon-low`），完成后即弃用 session，不累积上下文。
    - 闲置 10 分钟自动回收子进程释放内存。
  - 新增本地 HTTP 端点 `POST http://127.0.0.1:8906/companion/annotate`：
    - 请求：`{book_title, author, chapter_title, blocks: [{block_index, text}], known_terms, reference_excerpts}`
    - 响应：`{status: "ok", model, marks: [...]}`（上游离线/失败返回结构化错误，Flask 优雅降级）。

### 4.4 Flask 路由设计（`app/routes.py`，全部 `@login_required` + 写操作 CSRF 校验）
1. `GET /api/study/books/<book_id>/annotations/<int:spine_index>`
   - 返回当前章节已缓存的 `marks`（未缓存则 `cached: false, marks: []`）、`known_terms`、`reference_books` 摘要与 `stale_refs`（关联书目变更提示）。
2. `POST /api/study/books/<book_id>/annotations/<int:spine_index>`
   - Body：`{force?: bool}`。命中有效缓存且 `force` 为 false 直接秒返；否则执行分块 + 原著检索 + 调 `8906/companion/annotate` + 落盘缓存并返回完整 `marks`。
3. `POST /api/study/books/<book_id>/known-terms`
   - Body：`{term: str}`，追加至本书 `known_terms` 并返回最新列表。
4. `DELETE /api/study/books/<book_id>/known-terms`
   - Body：`{term: str}`，移出本书 `known_terms` 并返回最新列表。
5. 扩展现有 `PATCH /api/study/books/<book_id>`
   - 支持更新 `reference_book_ids`（校验 <= 2 本、非自身、ID 存在）。
6. 扩展现有 `POST /api/study/books/<book_id>/companion/chat`
   - 传给 `study-companion` 的 `book` 元数据中附带 `reference_books: [{id, title, author, text_dir, index_path}]`。

---

## 5. 前端动态手绘引擎与预留扩展架构

### 5.1 独立内部模块划分（可在 `static/js/study_sketch.js` 独立成文件，供 `study_reader.js` 调用）
参考已验收的交互预览（`study-sketch-canvas-preview.html` v3），将手绘能力抽离成干净模块 `window.StudySketchEngine`：
- **语义定位器（三级容错）**：
  1. 优先在 `[data-block-idx="<block_index>"]` 内精确匹配 `quote` 文本节点 Range；
  2. 失败则在相邻 ±2 段及全章内做空白/标点归一化模糊匹配；
  3. 通过 `Range.getClientRects()` 合并同行碎片，得到相对 `#readerSheet` 的逐行矩形数组 `rects`。
- **程序化有机笔触原语**：
  - `drawOrganicCircle(rect, seed)`：确定性伪随机微扰 + Catmull-Rom 转 Cubic Bezier，起收笔自然略微交叠 12°~18°，自适应短词宽高，调字号重算时姿态稳定不乱抖。
  - `drawOrganicWavy(rects, seed)`：逐行生成柔和小波峰二次贝塞尔曲线，天然完美支持任意长度跨行短语。
  - **预留扩展原语（供后续右侧对谈绘图 Skill 复用）**：保留 `drawOrganicArrow`、`connectQuotes`（页边呼应虚线弧）与 `drawSketchDiagram` 接口钩子，现阶段朱批只启用 `circle` + `wavy`，零代码返工。
- **交互与黑名单过滤**：
  - 渲染前用 `knownTerms` 集合过滤（匹配 `mark.term` 归一化主词或 `mark.quote`），点「已掌握 · 不再提示」后乐观移除并调 `POST /known-terms`，提供 3 秒 Toast「撤回」按钮。
  - 悬停透明 `.zp-hit` 热区时仅微亮对应 SVG 笔触；点击展开清秀楷体小笺（自动上下/左右防出界定位）；点「带入对谈 ↗」将 `{text: mark.quote, spine_index, block_index, chapter_title}` 推入 `pendingQuotes` 并 `setCompanionOpen(true)`。
  - 在 `window.resize`、字号/行距/栏宽滑块变动、以及长卷/分页模式切换时，防抖 40ms 瞬时重算全部圈线坐标。
  - **展页翻阅（分页模式）注意**：在 `is-paged-mode` 下，SVG 叠层应挂在 `#epubPagedTrack`（随平移翻页同步移动的轨道容器）内部，而不是外层静止的 `#readerSheet` 上，确保分页翻页时红圈与波浪线严格跟着对应书页一起滑动！

### 5.2 UI 改动清单
- `templates/study_reader.html`：
  - 顶栏 `.reader-top-right` 在 `#companionToggleBtn` 左侧新增 `#zhipiToggleBtn`（「朱批」开关，窄屏同风格紧凑显示）。
  - `#epubPagedTrack` 内预置 `.zhipi-svg-layer` 与 `.zhipi-hit-layer` 容器（兼顾长卷与展页两种模式）。
  - 左侧抽屉 `#readerDrawer` 增加「已掌握词」管理入口（可移除黑名单、查看本书已关联原著及手动点「重新点校本节」）。
  - 引入 `static/js/study_sketch.js` 并升级 CSS/JS 缓存版本号。
- `templates/study.html` & `static/js/study_shelf.js`：
  - 「编辑书目」弹窗中新增「关联对照原著（最多 2 本）」多选列表。

---

## 6. 推荐实施顺序与验证清单

### 实施阶段
1. **后端存储与原著检索**：
   - 更新 `app/study_store.py`（`known_terms`、`reference_book_ids` 读写与删书清理）。
   - 新建 `app/study_annotations.py`（正文带 `block_index` 提取、长章分块、50ms 纯 Python 原著片段检索、JSON 容错校验与原子缓存）。
   - 更新 `app/routes.py` 新增 4 个路由并扩展 `PATCH /books/<id>` 与 `/companion/chat` 原著上下文。
2. **服务端守护进程快速标注通道**：
   - 新增 `/root/.gemini/config/agents/study-annotator.md`。
   - 更新 `/opt/argon-hub/study_companion_daemon.py` 新增 `StudyAnnotatorAcpWorker` 与 `POST /companion/annotate`，实测单次标注延迟与 JSON 合规率，重启 `study-companion.service`。
3. **前端引擎与界面联动**：
   - 新建 `static/js/study_sketch.js`，接入 `static/js/study_reader.js`、`static/css/study.css`、`templates/study_reader.html`、`templates/study.html`、`static/js/study_shelf.js`。
4. **测试与上线验收**：
   - 补充单元测试 `tests/test_study_annotations.py`（原著片段检索、黑名单增删、缓存命中与失效、关联原著校验、CSRF/鉴权、上游离线优雅降级、SSR 关键元素检查）。
   - 执行 `node --check static/js/study_sketch.js static/js/study_reader.js static/js/study_shelf.js` 与 `python -m unittest discover -s tests -q`。
   - 先同步线上调试实测（真实用《陈嘉映读本》+《存在与时间》验证原著对照、黑名单秒隐/撤回、长卷与分页模式、调字号 0 偏移、手机端弹窗），待用户确认后再 `git commit` & `push` 并以 `/home/xyr/update_myblog.sh` 正式对齐部署。

### 运维小备注（下轮顺手处理）
- 建议将 `app/data/study_companion_chats.json` 与 `app/data/study_companion.lock` 补入 `.gitignore`（与现有 `poetry_chats.json` / `poetry_salon.lock` 保持一致），避免生产运行数据污染 `git status`。
