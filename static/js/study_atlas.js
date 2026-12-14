/**
 * 书房双书精读引擎 v5（Study Atlas Engine v5）
 * - 一逻辑单元一页（同时支持陈嘉映读本 `slice_blocks` 与海德格尔原本 `merge_spines` 双书无缝嵌入）
 * - 首尾完全对称「卷首前奏卡」+「卷尾回望与延伸卡」→ 统一高浮层宣纸卷匣弹窗（遮罩空白处 / Esc / 合上按钮丝滑收回）
 * - 读前零输入框干扰（思维接力桥 + 无剧透前奏 + 可展开旧观点小传）；读后默认隐藏输入框（可选折叠心得复用书签接口）
 * - 读中纯净宣纸体验：仅留正文 + 朱批词条即时注解 + 顶栏下方极轻「本单元问题」吸顶细条（IntersectionObserver 自动显隐）
 * - 右侧「边批对谈」静默注入 `atlas_unit_context`（支持「苏格拉底引导 | 直接讲解」切换）
 * - 左侧耳签「总纲」：本章逻辑单元竖向答案接力链 + 全书总纲路线图；对无 Atlas 书籍 100% 零侵入
 */
(function (global) {
  "use strict";

  const PLAIN_PREF_KEY = "study_atlas_plain_default_v5";
  const COMP_MODE_PREF_KEY = "study_atlas_comp_mode_v5";
  const REFLECTION_QUOTE_PREFIX = "【单元思考】";

  function esc(str) {
    return String(str == null ? "" : str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function loadPlainPref() {
    try {
      const v = window.localStorage.getItem(PLAIN_PREF_KEY);
      if (v === "0" || v === "false") return false;
      return true;
    } catch (_e) {
      return true;
    }
  }

  function savePlainPref(val) {
    try {
      window.localStorage.setItem(PLAIN_PREF_KEY, val ? "1" : "0");
    } catch (_e) {}
  }

  function loadCompModePref() {
    try {
      const v = window.localStorage.getItem(COMP_MODE_PREF_KEY);
      return v === "direct" ? "direct" : "socratic";
    } catch (_e) {
      return "socratic";
    }
  }

  function saveCompModePref(mode) {
    try {
      window.localStorage.setItem(COMP_MODE_PREF_KEY, mode === "direct" ? "direct" : "socratic");
    } catch (_e) {}
  }

  function essayFieldClass(field) {
    const s = String(field || "");
    if (s.includes("文学")) return "ef-lit";
    if (s.includes("心理")) return "ef-psy";
    if (s.includes("认知") || s.includes("科学") || s.includes("媒介") || s.includes("神经")) return "ef-cog";
    return "ef-phil";
  }

  function createEngine(options) {
    const opts = options || {};
    const bookId = String(opts.bookId || "");
    const getContentEl = () => document.getElementById("epubContent");
    const fetchChapter = typeof opts.fetchChapter === "function" ? opts.fetchChapter : async () => null;
    const getFlowMode = typeof opts.getFlowMode === "function" ? opts.getFlowMode : () => "scroll";
    const getBookmarks = typeof opts.getBookmarks === "function" ? opts.getBookmarks : () => [];
    const onSaveUnitReflection =
      typeof opts.onSaveUnitReflection === "function" ? opts.onSaveUnitReflection : async () => false;
    const onNavigateChapter = typeof opts.onNavigateChapter === "function" ? opts.onNavigateChapter : () => {};
    const onUnitChanged = typeof opts.onUnitChanged === "function" ? opts.onUnitChanged : () => {};
    const onJumpToDomTarget = typeof opts.onJumpToDomTarget === "function" ? opts.onJumpToDomTarget : null;
    const onOpenCompanionAside =
      typeof opts.onOpenCompanionAside === "function" ? opts.onOpenCompanionAside : () => {};
    const onStartSocraticTurn =
      typeof opts.onStartSocraticTurn === "function" ? opts.onStartSocraticTurn : () => {};
    const onRelayout = typeof opts.onRelayout === "function" ? opts.onRelayout : () => {};
    const onShowToast = typeof opts.onShowToast === "function" ? opts.onShowToast : () => {};
    const onDrawerRefresh = typeof opts.onDrawerRefresh === "function" ? opts.onDrawerRefresh : () => {};

    let overview = null;
    let available = false;
    let overviewPromise = null;

    let currentSpine = -1;
    let currentChapterAtlas = null;
    let renderMode = "slice_blocks"; // "slice_blocks" | "merge_spines"
    let unitIdx = 0;
    let activeUnitSpines = [];
    const atlasChapterCache = new Map();
    let chapterApplySeq = 0;

    // UI states
    let modalMode = null; // null | "prelude" | "recap"
    let recapTab = "recap"; // "recap" | "extension"
    let recapNoteExpanded = false;
    let savingReflection = false;
    let plainDefault = loadPlainPref();
    let plainOverrides = {};
    let openBgKeys = new Set();
    let openEssayKeys = new Set();
    let expandedTreeSpines = new Set();

    let companionMode = loadCompModePref(); // "socratic" | "direct"
    let topGateInView = true;
    let bottomGateInView = false;
    let sqbDismissedUnitId = null;
    let gateObserver = null;
    let modalCloseTimer = null;

    function getUnits() {
      if (!currentChapterAtlas || !Array.isArray(currentChapterAtlas.logical_units)) {
        return [];
      }
      return currentChapterAtlas.logical_units;
    }

    function hasActiveUnit() {
      return available && getUnits().length > 0;
    }

    function curUnit() {
      const units = getUnits();
      if (!units.length) return null;
      const clamped = Math.max(0, Math.min(units.length - 1, unitIdx));
      return units[clamped] || units[0];
    }

    function getUnitSpines(u, fallbackSpine) {
      if (u && Array.isArray(u.unit_spines) && u.unit_spines.length) {
        return u.unit_spines.map(Number).filter((n) => !Number.isNaN(n) && n >= 0);
      }
      if (u && Array.isArray(u.original_spines) && u.original_spines.length && renderMode === "merge_spines") {
        return u.original_spines.map(Number).filter((n) => !Number.isNaN(n) && n >= 0);
      }
      if (currentChapterAtlas && Array.isArray(currentChapterAtlas.unit_spines) && currentChapterAtlas.unit_spines.length) {
        return currentChapterAtlas.unit_spines.map(Number).filter((n) => !Number.isNaN(n) && n >= 0);
      }
      return [typeof fallbackSpine === "number" ? fallbackSpine : Math.max(0, currentSpine)];
    }

    function getUnitPrimarySpine(u, fallbackSpine) {
      if (u && typeof u.primary_spine === "number" && u.primary_spine >= 0) {
        return u.primary_spine;
      }
      const spList = getUnitSpines(u, fallbackSpine);
      return spList.length ? spList[0] : Math.max(0, currentSpine);
    }

    function isPlainOpen(key) {
      if (Object.prototype.hasOwnProperty.call(plainOverrides, key)) {
        return Boolean(plainOverrides[key]);
      }
      return plainDefault;
    }

    function buildReflectionQuote(u) {
      const q = String((u && u.core_question) || "").trim();
      return `${REFLECTION_QUOTE_PREFIX}${q}`.slice(0, 1000);
    }

    function findUnitBookmark(u) {
      if (!u) return null;
      const bms = getBookmarks();
      if (!Array.isArray(bms) || !bms.length) return null;
      const targetQuote = buildReflectionQuote(u);
      const prefixKey = targetQuote.slice(0, 48);
      return (
        bms.find((bm) => bm && typeof bm.quote === "string" && bm.quote === targetQuote) ||
        bms.find((bm) => bm && typeof bm.quote === "string" && prefixKey.length > 8 && bm.quote.startsWith(prefixKey)) ||
        null
      );
    }

    function getSavedReflectionText(u) {
      const bm = findUnitBookmark(u);
      return bm && typeof bm.note === "string" ? bm.note.trim() : "";
    }

    // ==================== 1. 显隐同步与无 Atlas 退场保护 ====================
    function syncBookLevelVisibility() {
      const earAtlas = document.getElementById("earAtlasBtn");
      const tabAtlas = document.getElementById("drawerTabAtlas");
      if (earAtlas) earAtlas.hidden = !available;
      if (tabAtlas) tabAtlas.hidden = !available;
    }

    function teardownUnitView(rawChapterData) {
      activeUnitSpines = [];
      closeModal(true);

      const idsToHide = [
        "atlasTopbarUnitTag",
        "atlasStickyQuestionBar",
        "atlasUnitDots",
        "atlasUnitSubtitle",
        "atlasPreludeGate",
        "atlasProseDivider",
        "atlasDuplicateNotice",
        "atlasRecapGate",
        "atlasUnitPager",
        "atlasCompanionBar"
      ];
      idsToHide.forEach((id) => {
        const node = document.getElementById(id);
        if (node) {
          node.hidden = true;
          node.classList.remove("is-visible");
        }
      });

      const scrollFooter = document.getElementById("chapterScrollFooter");
      if (scrollFooter) scrollFooter.hidden = false;

      const contentEl = getContentEl();
      if (contentEl) {
        contentEl.classList.remove("is-atlas-v5-prose");
        contentEl.querySelectorAll(".is-atlas-unit-hidden").forEach((node) => {
          node.classList.remove("is-atlas-unit-hidden");
        });
      }

      if (rawChapterData) {
        const kickerEl = document.getElementById("epubChapterKicker");
        const titleEl = document.getElementById("epubChapterTitle");
        const tot = Number(rawChapterData.total_chapters) || 1;
        const sp = Number(rawChapterData.spine_index) || 0;
        if (kickerEl) kickerEl.textContent = `第 ${sp + 1} / ${tot} 卷`;
        if (titleEl) titleEl.textContent = rawChapterData.title || `第 ${sp + 1} 章`;
      }

      syncCompanionInputPlaceholder(false);
      syncBookLevelVisibility();
    }

    function syncCompanionInputPlaceholder(isAtlasUnitActive) {
      const input = document.getElementById("companionInput");
      if (!input) return;
      if (!isAtlasUnitActive) {
        input.placeholder = "写下你的想法，或划选正文点 ❝ 引用……";
        return;
      }
      input.placeholder =
        companionMode === "socratic"
          ? "说说你的第一直觉，伴读每次仅用 2–3 句反问陪你往下想……"
          : "写下你想弄清的地方，伴读将简明直接点破核心思路……";
    }

    // ==================== 2. 读中顶部吸顶细条 ====================
    function updateStickyBarVisibility() {
      const bar = document.getElementById("atlasStickyQuestionBar");
      if (!bar) return;
      const u = curUnit();
      if (!hasActiveUnit() || !u) {
        bar.classList.remove("is-visible");
        bar.setAttribute("aria-hidden", "true");
        bar.hidden = true;
        return;
      }
      bar.hidden = false;
      const isScrollFlow = getFlowMode() !== "paged";
      const show =
        isScrollFlow &&
        !topGateInView &&
        !bottomGateInView &&
        sqbDismissedUnitId !== u.id &&
        !modalMode;
      bar.classList.toggle("is-visible", show);
      bar.setAttribute("aria-hidden", show ? "false" : "true");
    }

    function ensureGateObserver() {
      if (gateObserver || typeof window.IntersectionObserver !== "function") return;
      const preGate = document.getElementById("atlasPreludeGate");
      const recGate = document.getElementById("atlasRecapGate");
      if (!preGate || !recGate) return;

      gateObserver = new window.IntersectionObserver(
        (entries) => {
          entries.forEach((entry) => {
            if (entry.target.id === "atlasPreludeGate") {
              topGateInView = entry.isIntersecting;
            } else if (entry.target.id === "atlasRecapGate") {
              bottomGateInView = entry.isIntersecting;
            }
          });
          updateStickyBarVisibility();
        },
        { threshold: 0.12, rootMargin: "-54px 0px 0px 0px" }
      );
      gateObserver.observe(preGate);
      gateObserver.observe(recGate);
    }

    // ==================== 3. 宣纸首尾门卡、页头与右侧苏格拉底状态条 ====================
    function syncGateCardsAndChrome() {
      const u = curUnit();
      const units = getUnits();
      if (!u || !currentChapterAtlas) return;

      const chapTitle = currentChapterAtlas.chapter_title || "";
      const savedNote = getSavedReflectionText(u);
      const bgsCount = Array.isArray(u.prelude && u.prelude.backgrounds) ? u.prelude.backgrounds.length : 0;
      const stepsCount = Array.isArray(u.recap && u.recap.logic_steps) ? u.recap.logic_steps.length : 0;
      const essaysCount = Array.isArray(u.recap && u.recap.essays) ? u.recap.essays.length : 0;
      const btRefsCount = Array.isArray(u.recap && u.recap.bt_refs) ? u.recap.bt_refs.length : 0;

      // 顶栏单元胶囊
      const topTag = document.getElementById("atlasTopbarUnitTag");
      if (topTag) {
        topTag.textContent = `单元 ${u.index}/${units.length} · ${u.sec_range || ""}`;
        topTag.hidden = false;
      }

      // 纸页大标题与逻辑单元圆点
      const kickerEl = document.getElementById("epubChapterKicker");
      const titleEl = document.getElementById("epubChapterTitle");
      const subEl = document.getElementById("atlasUnitSubtitle");
      const dotsEl = document.getElementById("atlasUnitDots");

      const readMins = Number(u.read_mins) || 4;
      if (kickerEl) {
        kickerEl.textContent = `${chapTitle} · 逻辑单元 ${u.index} / ${units.length} · ${u.sec_range || ""}（正文约 ${readMins} 分钟）`;
      }
      if (titleEl) {
        titleEl.textContent = u.title || chapTitle;
      }
      if (subEl) {
        subEl.textContent = u.subtitle || currentChapterAtlas.chapter_one_liner || "";
        subEl.hidden = !subEl.textContent;
      }
      if (dotsEl) {
        dotsEl.hidden = units.length <= 1;
        dotsEl.innerHTML = units
          .map(
            (item, idx) =>
              `<button type="button" class="atlas-unit-dot${idx === unitIdx ? " is-active" : ""}" data-atlas-jump-unit="${idx}" title="单元 ${item.index}：${esc(item.title)} (${esc(item.sec_range)})" aria-label="切换至单元 ${item.index}"></button>`
          )
          .join("");
      }

      // 吸顶轻提示条文本
      const sqbText = document.getElementById("atlasSqbText");
      if (sqbText) sqbText.textContent = u.core_question || "";

      // 首匣：卷首前奏卡
      const preGate = document.getElementById("atlasPreludeGate");
      if (preGate) {
        preGate.hidden = false;
        const preMins = Number(u.prelude_mins) || 2;
        const preMeta = document.getElementById("atlasPreludeMeta");
        const preRelay = document.getElementById("atlasPreludeRelay");
        const preQ = document.getElementById("atlasPreludeQuestion");
        const preBadges = document.getElementById("atlasPreludeBadges");
        if (preMeta) preMeta.textContent = `阅读前奏 · 约 ${preMins} 分钟`;
        if (preRelay) {
          const prevAns = (u.relay_from && u.relay_from.prev_answer) || "";
          preRelay.textContent = prevAns ? `承上：${prevAns}` : "";
          preRelay.hidden = !prevAns;
        }
        if (preQ) preQ.textContent = `本单元之问：「${u.core_question || ""}」`;
        if (preBadges) {
          preBadges.innerHTML = bgsCount > 0 ? `<span class="atlas-gate-chip">含 ${bgsCount} 篇旧观点小传</span>` : "";
        }
      }

      const proseDiv = document.getElementById("atlasProseDivider");
      if (proseDiv) proseDiv.hidden = false;

      // Spine 18 合卷去重提示（仅在 slice_blocks 末单元存在 epub_duplicate_notice 时展示）
      const dupEl = document.getElementById("atlasDuplicateNotice");
      const notice = currentChapterAtlas.epub_duplicate_notice;
      if (dupEl) {
        const showNotice =
          renderMode === "slice_blocks" &&
          unitIdx === units.length - 1 &&
          notice &&
          typeof notice === "object" &&
          Boolean(notice.message);
        if (showNotice) {
          const redirects = Array.isArray(notice.redirect_spines) ? notice.redirect_spines : [];
          dupEl.innerHTML = `
            <div class="atlas-dup-kicker">版本合卷去重提示</div>
            <p class="atlas-dup-msg">${esc(notice.message)}</p>
            ${
              redirects.length
                ? `<div class="atlas-dup-actions">
                    ${redirects
                      .map(
                        (rd) =>
                          `<button type="button" class="atlas-btn-ghost" data-atlas-dup-go="${Number(rd.spine_index)}">${esc(rd.label || `前往第 ${Number(rd.spine_index) + 1} 卷`)} →</button>`
                      )
                      .join("")}
                   </div>`
                : ""
            }
          `;
          dupEl.hidden = false;
        } else {
          dupEl.hidden = true;
          dupEl.replaceChildren();
        }
      }

      // 尾匣：卷尾回望与延伸卡
      const recGate = document.getElementById("atlasRecapGate");
      if (recGate) {
        recGate.hidden = false;
        const recMeta = document.getElementById("atlasRecapMeta");
        const recRelay = document.getElementById("atlasRecapRelay");
        const recQ = document.getElementById("atlasRecapQuestion");
        const recBadges = document.getElementById("atlasRecapBadges");
        if (recMeta) recMeta.textContent = `阅读回望 · ${stepsCount} 步路径 · ${essaysCount} 篇延伸`;
        if (recRelay) {
          const nextQ = (u.relay_to && u.relay_to.next_question) || "";
          recRelay.textContent = nextQ ? `启下悬念：${nextQ}` : "";
          recRelay.hidden = !nextQ;
        }
        if (recQ) recQ.textContent = `回望开篇之问：「${u.core_question || ""}」`;
        if (recBadges) {
          const btChipLabel = renderMode === "merge_spines" ? `本节金句 ${btRefsCount} 处` : `原著对照 ${btRefsCount} 处`;
          recBadges.innerHTML = `
            ${btRefsCount > 0 ? `<span class="atlas-gate-chip">${esc(btChipLabel)}</span>` : ""}
            ${savedNote ? `<span class="atlas-gate-chip is-saved">已记心得 ✓</span>` : ""}
          `;
        }
      }

      // 底部逻辑单元翻页栏（替代普通章节上下章栏）
      const scrollFooter = document.getElementById("chapterScrollFooter");
      if (scrollFooter) scrollFooter.hidden = true;
      syncUnitPagerUi(u, units);

      // 右侧伴读苏格拉底轻提示条
      syncCompanionBarUi(u, units);
    }

    function resolvePrevUnitAction() {
      const units = getUnits();
      if (!units.length || !currentChapterAtlas) return null;

      if (renderMode === "merge_spines") {
        if (unitIdx > 0) {
          const pu = units[unitIdx - 1];
          return {
            type: "spine",
            spine_index: getUnitPrimarySpine(pu, currentSpine),
            label: `← 单元 ${pu.index} · ${pu.sec_range || ""}`
          };
        }
        const pNav = currentChapterAtlas.prev_unit_nav;
        if (pNav && typeof pNav.primary_spine === "number") {
          return {
            type: "spine",
            spine_index: pNav.primary_spine,
            label: `← 上一章（${pNav.sec_range || pNav.chapter_title || "上一单元"}）`
          };
        }
        return null;
      }

      // slice_blocks 模式
      if (unitIdx > 0) {
        const pu = units[unitIdx - 1];
        return {
          type: "unit",
          unitIdx: unitIdx - 1,
          label: `← 单元 ${pu.index} · ${pu.sec_range || ""}`
        };
      }
      const prevChapNav = currentChapterAtlas.prev_chapter_nav;
      if (prevChapNav && typeof prevChapNav.spine_index === "number") {
        return {
          type: "prev_chapter_last_unit",
          spine_index: prevChapNav.spine_index,
          label: `← 上一章（${prevChapNav.sec_range || prevChapNav.chapter_title || "末单元"}）`
        };
      }
      if (overview && Array.isArray(overview.available_spines)) {
        const pos = overview.available_spines.indexOf(currentSpine);
        if (pos > 0) {
          const prevSp = overview.available_spines[pos - 1];
          const ovCh = (overview.chapters || []).find((c) => Number(c.spine_index) === prevSp);
          return {
            type: "prev_chapter_last_unit",
            spine_index: prevSp,
            label: `← 上一章（${(ovCh && (ovCh.sec_range || ovCh.title)) || "末单元"}）`
          };
        }
      }
      return null;
    }

    function resolveNextUnitAction() {
      const units = getUnits();
      if (!units.length || !currentChapterAtlas) return null;

      if (renderMode === "merge_spines") {
        if (unitIdx + 1 < units.length) {
          const nu = units[unitIdx + 1];
          return {
            type: "spine",
            spine_index: getUnitPrimarySpine(nu, currentSpine),
            label: `单元 ${nu.index} · ${nu.sec_range || ""} →`,
            modalLabel: `带着新问题进下一单元（${nu.sec_range || nu.title}） →`
          };
        }
        const nNav = currentChapterAtlas.next_unit_nav;
        if (nNav && typeof nNav.primary_spine === "number") {
          return {
            type: "spine",
            spine_index: nNav.primary_spine,
            label: `下一章（${nNav.sec_range || nNav.chapter_title || "首单元"}） →`,
            modalLabel: `带着新问题进下一章（${nNav.sec_range || nNav.chapter_title}） →`
          };
        }
        return null;
      }

      // slice_blocks 模式
      if (unitIdx + 1 < units.length) {
        const nu = units[unitIdx + 1];
        return {
          type: "unit",
          unitIdx: unitIdx + 1,
          label: `单元 ${nu.index} · ${nu.sec_range || ""} →`,
          modalLabel: `带着新问题进下一单元（${nu.sec_range || nu.title}） →`
        };
      }
      const nextChapNav = currentChapterAtlas.next_chapter_nav;
      if (nextChapNav && typeof nextChapNav.spine_index === "number") {
        return {
          type: "next_chapter_first_unit",
          spine_index: nextChapNav.spine_index,
          label: `下一章（${nextChapNav.sec_range || nextChapNav.chapter_title || "首单元"}） →`,
          modalLabel: `带着新问题进下一章（${nextChapNav.sec_range || nextChapNav.chapter_title}） →`
        };
      }
      if (overview && Array.isArray(overview.available_spines)) {
        const pos = overview.available_spines.indexOf(currentSpine);
        if (pos >= 0 && pos + 1 < overview.available_spines.length) {
          const nextSp = overview.available_spines[pos + 1];
          const ovCh = (overview.chapters || []).find((c) => Number(c.spine_index) === nextSp);
          const lb = (ovCh && (ovCh.sec_range || ovCh.title)) || "下一章";
          return {
            type: "next_chapter_first_unit",
            spine_index: nextSp,
            label: `下一章（${lb}） →`,
            modalLabel: `带着新问题进下一章（${lb}） →`
          };
        }
      }
      return null;
    }

    function executeUnitNavAction(act, navExtraOpts) {
      if (!act) return false;
      const extra = navExtraOpts || {};
      if (act.type === "unit") {
        switchUnitInCurrentChapter(act.unitIdx, {
          scrollTop: !extra.toLastPage,
          toLastPage: Boolean(extra.toLastPage),
          notify: true
        });
        return true;
      }
      if (act.type === "prev_chapter_last_unit") {
        onNavigateChapter(act.spine_index, {
          toLastUnit: true,
          toLastPage: Boolean(extra.toLastPage),
          fromUnitNav: true
        });
        return true;
      }
      if (act.type === "next_chapter_first_unit" || act.type === "spine") {
        onNavigateChapter(act.spine_index, {
          toLastUnit: false,
          toLastPage: Boolean(extra.toLastPage),
          fromUnitNav: true
        });
        return true;
      }
      return false;
    }

    function syncUnitPagerUi(u, units) {
      const pager = document.getElementById("atlasUnitPager");
      if (!pager) return;
      pager.hidden = false;

      const prevBtn = document.getElementById("atlasPrevUnitBtn");
      const nextBtn = document.getElementById("atlasNextUnitBtn");
      const titleEl = document.getElementById("atlasPagerTitle");
      const secEl = document.getElementById("atlasPagerSec");

      const prevAct = resolvePrevUnitAction();
      const nextAct = resolveNextUnitAction();

      if (prevBtn) {
        prevBtn.disabled = !prevAct;
        prevBtn.textContent = prevAct ? prevAct.label : "← 已是全书首单元";
      }
      if (nextBtn) {
        nextBtn.disabled = !nextAct;
        nextBtn.textContent = nextAct ? nextAct.label : "已达全书末单元 ✓";
      }
      if (titleEl) {
        titleEl.textContent = `逻辑单元 ${u.index} / ${units.length}`;
      }
      if (secEl) {
        if (renderMode === "merge_spines") {
          const spSpan =
            activeUnitSpines.length > 1
              ? `原书第 ${activeUnitSpines[0] + 1}–${activeUnitSpines[activeUnitSpines.length - 1] + 1} 卷`
              : `原书第 ${(activeUnitSpines[0] || 0) + 1} 卷`;
          secEl.textContent = `对应 ${u.sec_range || ""}（${spSpan}）`;
        } else {
          secEl.textContent = `对应 ${u.sec_range || ""}（段 ${u.block_start}–${u.block_end}）`;
        }
      }
    }

    function syncCompanionBarUi(u, units) {
      const bar = document.getElementById("atlasCompanionBar");
      if (!bar) return;
      if (!hasActiveUnit() || !u) {
        bar.hidden = true;
        syncCompanionInputPlaceholder(false);
        return;
      }
      bar.hidden = false;
      const lb = document.getElementById("atlasCompUnitLabel");
      const qEl = document.getElementById("atlasCompQuestion");
      const socBtn = document.getElementById("atlasModeSocraticBtn");
      const dirBtn = document.getElementById("atlasModeDirectBtn");
      const starterBtn = document.getElementById("atlasCompStarterBtn");

      if (socBtn) socBtn.classList.toggle("is-active", companionMode === "socratic");
      if (dirBtn) dirBtn.classList.toggle("is-active", companionMode === "direct");
      if (lb) {
        lb.textContent =
          companionMode === "socratic"
            ? `已注入单元 ${u.index}/${units.length}（${u.sec_range || ""}）· 苏格拉底引导`
            : `已注入单元 ${u.index}/${units.length}（${u.sec_range || ""}）· 直接讲解`;
      }
      if (qEl) {
        qEl.textContent = `「${u.core_question || ""}」`;
      }
      if (starterBtn) {
        starterBtn.textContent =
          companionMode === "socratic" ? "请伴读先抛一问 →" : "请伴读直接讲透本单元问题 →";
      }
      syncCompanionInputPlaceholder(true);
    }

    // ==================== 4. 双书正文切片（slice_blocks）与多卷拼接（merge_spines） ====================
    function applySliceBlocksDom(u) {
      const contentEl = getContentEl();
      if (!contentEl || !u) return;
      contentEl.classList.add("is-atlas-v5-prose");
      // 隐藏旧版逻辑页分割线，保持读中宣纸 100% 纯净
      contentEl.querySelectorAll(".zhipi-page-divider").forEach((div) => {
        div.classList.add("is-atlas-unit-hidden");
      });

      const bs = Number(u.block_start) || 0;
      const be = Number(u.block_end);
      contentEl.querySelectorAll("[data-block-idx]").forEach((node) => {
        const bIdx = parseInt(node.getAttribute("data-block-idx") || "-1", 10);
        node.setAttribute("data-spine-idx", String(currentSpine));
        const inUnit = !Number.isNaN(bIdx) && bIdx >= bs && (Number.isNaN(be) || bIdx <= be);
        node.classList.toggle("is-atlas-unit-hidden", !inUnit);
      });
    }

    function buildMergedSpinesDom(u, mergedChapters) {
      const contentEl = getContentEl();
      if (!contentEl) return;
      contentEl.classList.add("is-atlas-v5-prose");
      contentEl.replaceChildren();

      const spineTitleMap = new Map();
      const titleEntries =
        (u && Array.isArray(u.unit_spine_titles) && u.unit_spine_titles) ||
        (currentChapterAtlas && Array.isArray(currentChapterAtlas.unit_spine_titles) && currentChapterAtlas.unit_spine_titles) ||
        [];
      titleEntries.forEach((it) => {
        if (it && typeof it.spine_index === "number" && it.title) {
          spineTitleMap.set(it.spine_index, String(it.title).trim());
        }
      });

      mergedChapters.forEach((sChap, secIdx) => {
        if (!sChap) return;
        const sp = Number(sChap.spine_index);
        const secTitle = spineTitleMap.get(sp) || String(sChap.title || `第 ${sp + 1} 节`).trim();

        const secEl = document.createElement("section");
        secEl.className = "atlas-merged-spine-sec" + (secIdx > 0 ? " is-subsequent" : "");
        secEl.setAttribute("data-spine-idx", String(sp));

        const bodyWrap = document.createElement("div");
        bodyWrap.className = "atlas-merged-spine-body";
        bodyWrap.innerHTML = sChap.html || "";

        if (!bodyWrap.querySelector("[data-block-idx]")) {
          const blocks = bodyWrap.querySelectorAll("p, h1, h2, h3, h4, h5, h6, blockquote, pre, figure, li, table");
          blocks.forEach((node, idx) => {
            node.setAttribute("data-block-idx", String(idx));
          });
        }

        const allBlocks = Array.from(bodyWrap.querySelectorAll("[data-block-idx]"));
        allBlocks.forEach((node) => {
          node.setAttribute("data-spine-idx", String(sp));
        });

        // 若该 spine 仅有一行短章题（例如 spine 23「第三章 世界之为世界」），渲染为精炼章题横幅，避免冗余重复
        const totalText = (bodyWrap.textContent || "").replace(/\s+/g, " ").trim();
        const isShortBannerOnly = allBlocks.length <= 1 && totalText.length > 0 && totalText.length <= 42;

        if (isShortBannerOnly) {
          secEl.classList.add("is-chapter-banner");
        } else if (mergedChapters.length > 1) {
          const firstBlockText = allBlocks.length ? (allBlocks[0].textContent || "").replace(/\s+/g, " ").trim() : "";
          const normFirst = firstBlockText.replace(/[^\u4e00-\u9fffA-Za-z0-9]/g, "");
          const normTitle = secTitle.replace(/[^\u4e00-\u9fffA-Za-z0-9]/g, "");
          const alreadyHasSameHeading =
            normFirst && normTitle && (normFirst === normTitle || normFirst.startsWith(normTitle));

          const headBar = document.createElement("div");
          headBar.className = "atlas-merged-spine-head";
          headBar.innerHTML = alreadyHasSameHeading
            ? `<span class="amsh-badge">原书第 ${sp + 1} 卷</span>`
            : `<span class="amsh-badge">原书第 ${sp + 1} 卷</span><span class="amsh-title">${esc(secTitle)}</span>`;
          secEl.appendChild(headBar);
        }

        secEl.appendChild(bodyWrap);
        contentEl.appendChild(secEl);
      });
    }

    function switchUnitInCurrentChapter(nextIdx, switchOpts) {
      const units = getUnits();
      if (!units.length) return;
      const o = switchOpts || {};
      const clamped = Math.max(0, Math.min(units.length - 1, nextIdx));

      if (renderMode === "merge_spines") {
        const targetUnit = units[clamped];
        const targetPrimary = getUnitPrimarySpine(targetUnit, currentSpine);
        onNavigateChapter(targetPrimary, {
          fromUnitNav: true,
          toLastPage: Boolean(o.toLastPage)
        });
        return;
      }

      unitIdx = clamped;
      sqbDismissedUnitId = null;
      recapNoteExpanded = false;
      topGateInView = true;
      bottomGateInView = false;

      const u = curUnit();
      activeUnitSpines = [currentSpine];
      applySliceBlocksDom(u);
      syncGateCardsAndChrome();
      ensureGateObserver();
      updateStickyBarVisibility();
      onDrawerRefresh();

      if (o.notify !== false) {
        onUnitChanged({
          unit: u,
          unitSpines: activeUnitSpines.slice(),
          anchorBlock: Number(u.block_start) || 0,
          scrollTop: o.scrollTop !== false,
          toLastPage: Boolean(o.toLastPage),
          targetBlockIdx: typeof o.targetBlockIdx === "number" ? o.targetBlockIdx : null,
          highlightBlock: Boolean(o.highlightBlock)
        });
      }
    }

    // ==================== 5. 高浮层宣纸卷匣弹窗（读前前奏 & 读后回望/延伸阅读） ====================
    function openModal(mode, tab) {
      if (!hasActiveUnit()) return;
      window.clearTimeout(modalCloseTimer);
      modalMode = mode === "recap" ? "recap" : "prelude";
      if (modalMode === "recap") {
        recapTab = tab === "extension" ? "extension" : "recap";
        recapNoteExpanded = false;
      }
      renderModal({ resetScroll: true });
      const bd = document.getElementById("atlasModalBackdrop");
      if (bd) {
        bd.hidden = false;
        bd.setAttribute("aria-hidden", "false");
        window.requestAnimationFrame(() => {
          bd.classList.add("is-open");
        });
      }
      document.body.classList.add("is-atlas-modal-open");
      updateStickyBarVisibility();
    }

    function closeModal(immediate) {
      modalMode = null;
      const bd = document.getElementById("atlasModalBackdrop");
      if (bd) {
        bd.classList.remove("is-open");
        bd.setAttribute("aria-hidden", "true");
        window.clearTimeout(modalCloseTimer);
        if (immediate) {
          bd.hidden = true;
        } else {
          modalCloseTimer = window.setTimeout(() => {
            if (!modalMode && bd) bd.hidden = true;
          }, 220);
        }
      }
      document.body.classList.remove("is-atlas-modal-open");
      updateStickyBarVisibility();
    }

    function renderQuoteCardHtml(qKey, src, badge, quoteText, noteAfter, plainText, commentText, isExt) {
      const open = isPlainOpen(qKey);
      return `
        <div class="atlas-qcard${isExt ? " is-ext" : ""}">
          <div class="atlas-qc-head">
            <span class="atlas-qc-src">${esc(src)}</span>
            ${badge ? `<span class="atlas-qc-badge">${esc(badge)}</span>` : ""}
          </div>
          <div class="atlas-qc-orig-row">
            <div class="atlas-qc-orig">${esc(quoteText)}</div>
            <button type="button" class="atlas-qc-toggle${open ? " is-open" : ""}" data-atlas-plain-toggle="${esc(qKey)}">${open ? "隐译" : "译"}</button>
          </div>
          ${noteAfter ? `<div class="atlas-qc-note">${esc(noteAfter)}</div>` : ""}
          ${open ? `<div class="atlas-qc-plain"><span class="atlas-plain-pill">人话</span>${esc(plainText)}</div>` : ""}
          ${commentText ? `<div class="atlas-qc-comment">${esc(commentText)}</div>` : ""}
        </div>
      `;
    }

    function jumpToLogicStepTarget(st) {
      const contentEl = getContentEl();
      if (!contentEl || !st) return;

      closeModal(false);
      let targetEl = null;
      let targetBlock = typeof st.block_idx === "number" ? st.block_idx : 0;

      if (renderMode === "merge_spines") {
        const u = curUnit();
        const osp =
          typeof st.orig_spine === "number"
            ? st.orig_spine
            : getUnitPrimarySpine(u, currentSpine);
        const obIdx = typeof st.orig_block_idx === "number" ? st.orig_block_idx : null;
        if (obIdx !== null) {
          targetEl = contentEl.querySelector(`[data-spine-idx="${osp}"][data-block-idx="${obIdx}"]`);
          targetBlock = obIdx;
        }
        if (!targetEl) {
          targetEl =
            contentEl.querySelector(`section[data-spine-idx="${osp}"] [data-block-idx]`) ||
            contentEl.querySelector(`[data-spine-idx="${osp}"]`);
        }
      } else {
        targetEl = contentEl.querySelector(`[data-block-idx="${targetBlock}"]`);
      }

      if (!targetEl) return;

      if (onJumpToDomTarget) {
        onJumpToDomTarget(targetEl, targetBlock);
      } else {
        targetEl.scrollIntoView({ behavior: "smooth", block: "center" });
      }
      targetEl.classList.add("is-atlas-flash");
      window.setTimeout(() => {
        targetEl.classList.remove("is-atlas-flash");
      }, 2200);
    }

    function renderModal(renderOpts) {
      const u = curUnit();
      const units = getUnits();
      if (!u || !currentChapterAtlas || !modalMode) return;

      const modal = document.getElementById("atlasElevatedModal");
      const kicker = document.getElementById("atlasModalKicker");
      const title = document.getElementById("atlasModalTitle");
      const tabsBar = document.getElementById("atlasModalTabsBar");
      const plainMaster = document.getElementById("atlasPlainMasterBtn");
      const body = document.getElementById("atlasModalBody");
      const foot = document.getElementById("atlasModalFoot");
      if (!modal || !body || !foot) return;

      const resetScroll = Boolean(renderOpts && renderOpts.resetScroll);
      const prevScrollTop = resetScroll ? 0 : body.scrollTop;

      const isRecap = modalMode === "recap";
      modal.classList.toggle("is-recap-mode", isRecap);
      if (tabsBar) tabsBar.hidden = !isRecap;

      if (!isRecap) {
        // ===== 读前「阅读前奏」浮窗（纯净零输入框 + 思维接力桥 + 旧观点小传） =====
        const pre = u.prelude || {};
        const rf = u.relay_from || {};
        const paras = Array.isArray(pre.paragraphs) ? pre.paragraphs : [];
        const bgs = Array.isArray(pre.backgrounds) ? pre.backgrounds : [];

        if (kicker) {
          kicker.textContent = `读前 · 阅读前奏 · 逻辑单元 ${u.index} / ${units.length}（${u.sec_range || ""}） · 约 ${u.prelude_mins || 2} 分钟`;
        }
        if (title) title.textContent = u.title || "";
        if (plainMaster) plainMaster.hidden = true;

        body.innerHTML = `
          ${
            rf.prev_answer || rf.spark
              ? `<div class="atlas-relay-bridge">
                  <div class="atlas-rb-kicker">思维接力 · ${esc(rf.source_label || "承接上文刚站稳的结论")}</div>
                  ${rf.prev_answer ? `<p class="atlas-rb-prev">${esc(rf.prev_answer)}</p>` : ""}
                  ${rf.spark ? `<div class="atlas-rb-arrow">↓ 这个答案，顺势逼出了新的困惑</div><p class="atlas-rb-spark">${esc(rf.spark)}</p>` : ""}
                 </div>`
              : ""
          }

          ${pre.heading ? `<h3 class="atlas-prelude-heading">${esc(pre.heading)}</h3>` : ""}
          ${paras
            .map(
              (p) => `
              <div class="atlas-prelude-block">
                ${p.subhead ? `<div class="atlas-prelude-subhead">${esc(p.subhead)}</div>` : ""}
                <p class="atlas-prelude-text">${esc(p.text || "")}</p>
              </div>
            `
            )
            .join("")}

          ${
            bgs.length
              ? `<div class="atlas-bg-section">
                  <div class="atlas-bg-label">你需要了解的旧观点（点开看零门槛背景小传）</div>
                  ${bgs
                    .map((bg, idx) => {
                      const bk = `${u.id}_bg_${idx}`;
                      const isOpen = openBgKeys.has(bk);
                      return `
                        <div class="atlas-bg-card">
                          <button type="button" class="atlas-bg-trigger" data-atlas-bg="${esc(bk)}">
                            <div>
                              ${bg.tag ? `<span class="atlas-bg-tag">${esc(bg.tag)}</span>` : ""}
                              <div class="atlas-bg-title">${esc(bg.title || "")}</div>
                              <div class="atlas-bg-summary">${esc(bg.summary || "")}</div>
                            </div>
                            <span class="atlas-bg-chevron">${isOpen ? "收起 ▴" : "展开了解 →"}</span>
                          </button>
                          ${isOpen ? `<div class="atlas-bg-detail">${esc(bg.detail || "")}</div>` : ""}
                        </div>
                      `;
                    })
                    .join("")}
                 </div>`
              : ""
          }

          <div class="atlas-question-box">
            <div class="atlas-qb-kicker">带着这个问题往下读（不必作答，心里转个念头就好）</div>
            <p class="atlas-qb-q">${esc(u.core_question || "")}</p>
            ${pre.prompt_lead ? `<p class="atlas-qb-lead">${esc(pre.prompt_lead)}</p>` : ""}
          </div>
        `;

        foot.innerHTML = `
          <span class="atlas-modal-foot-tip">点窗口外任意空白处或按 Esc 收回</span>
          <div class="atlas-modal-foot-btns">
            <button type="button" class="atlas-btn-ghost" id="atlasChatBeforeReadBtn">先跟伴读聊两句 →</button>
            <button type="button" class="atlas-btn-primary" id="atlasStartReadingBtn">合上并开始阅读 ↓</button>
          </div>
        `;

        document.getElementById("atlasStartReadingBtn")?.addEventListener("click", () => closeModal(false));
        document.getElementById("atlasChatBeforeReadBtn")?.addEventListener("click", () => {
          closeModal(false);
          onOpenCompanionAside(true, { focusInput: true });
        });
      } else {
        // ===== 读后「阅读回望 & 延伸阅读」浮窗 =====
        const rec = u.recap || {};
        const rt = u.relay_to || {};
        const savedNote = getSavedReflectionText(u);
        const steps = Array.isArray(rec.logic_steps) ? rec.logic_steps : [];
        const btRefs = Array.isArray(rec.bt_refs) ? rec.bt_refs : [];
        const vQuotes = Array.isArray(rec.verified_quotes) ? rec.verified_quotes : [];
        const essays = Array.isArray(rec.essays) ? rec.essays : [];
        const pitfalls = Array.isArray(rec.pitfalls) ? rec.pitfalls : [];

        if (kicker) {
          kicker.textContent = `读后 · 阅读回望与延伸 · 逻辑单元 ${u.index} / ${units.length}（${u.sec_range || ""}）`;
        }
        if (title) title.textContent = u.title || "";
        document.getElementById("atlasTabRecapBtn")?.classList.toggle("is-active", recapTab === "recap");
        document.getElementById("atlasTabExtBtn")?.classList.toggle("is-active", recapTab === "extension");

        if (plainMaster) {
          plainMaster.hidden = recapTab !== "extension";
          plainMaster.classList.toggle("is-on", plainDefault);
          plainMaster.textContent = plainDefault ? "原典译注：全显" : "原典译注：全隐";
        }

        if (recapTab === "recap") {
          body.innerHTML = `
            <div class="atlas-question-box is-top">
              <div class="atlas-qb-kicker">现在，重新想想开篇那个问题</div>
              <p class="atlas-qb-q">${esc(u.core_question || "")}</p>
              ${rec.revisit_prompt ? `<p class="atlas-qb-lead">${esc(rec.revisit_prompt)}</p>` : ""}

              ${
                savedNote && !recapNoteExpanded
                  ? `<div class="atlas-saved-note">你的心得：「${esc(savedNote)}」</div>`
                  : ""
              }

              <div class="atlas-recap-actions">
                <button type="button" class="atlas-btn-primary" id="atlasDiscussSocraticBtn">与伴读苏格拉底式聊聊 →</button>
                <button type="button" class="atlas-btn-ghost" id="atlasToggleReflectionBtn">${
                  recapNoteExpanded ? "收起心得输入框" : savedNote ? "修改我的心得" : "随手记一句心得（可选）"
                }</button>
                <button type="button" class="atlas-btn-ghost" id="atlasSwitchToExtBtn">进入延伸阅读 · 互文与交锋 →</button>
              </div>

              ${
                recapNoteExpanded
                  ? `<div class="atlas-optional-note">
                      <textarea class="atlas-note-textarea" id="atlasReflectionInput" rows="2" maxlength="500" placeholder="可选：记一句读完本单元后的体会（将自动存入本书书签）">${esc(savedNote)}</textarea>
                      <div class="atlas-optional-note-foot">
                        <button type="button" class="atlas-btn-primary is-sm" id="atlasSaveReflectionBtn"${savingReflection ? " disabled" : ""}>${
                          savingReflection ? "保存中…" : "保存心得至书签"
                        }</button>
                      </div>
                     </div>`
                  : ""
              }
            </div>

            ${
              steps.length
                ? `<div class="atlas-logic-section">
                    <div class="atlas-sec-head">
                      <span>本单元论证路径（${steps.length} 步骨架）</span>
                      <span class="atlas-sec-sub">点击「定位原文」回到纸页对应段落</span>
                    </div>
                    <div class="atlas-logic-steps">
                      ${steps
                        .map(
                          (st, sIdx) => `
                          <div class="atlas-logic-step" data-num="${esc(st.step || String(sIdx + 1))}">
                            <div class="atlas-ls-head">
                              <span class="atlas-ls-title">${esc(st.label || "")}</span>
                              <button type="button" class="atlas-ls-jump" data-atlas-step-idx="${sIdx}">定位原文 ↗</button>
                            </div>
                            <p class="atlas-ls-text">${esc(st.text || "")}</p>
                          </div>
                        `
                        )
                        .join("")}
                    </div>
                   </div>`
                : ""
            }

            ${
              rt.this_answer || rt.next_question
                ? `<div class="atlas-relay-bridge is-next">
                    <div class="atlas-rb-kicker">答案接力 · ${esc(rt.next_label || "顺着本单元答案自然浮出下一问")}</div>
                    ${rt.this_answer ? `<p class="atlas-rb-prev">本单元落脚：${esc(rt.this_answer)}</p>` : ""}
                    ${rt.next_question ? `<div class="atlas-rb-arrow">↓ 顺着这个答案，自然浮出下一站的问题</div><p class="atlas-rb-spark">「${esc(rt.next_question)}」</p>` : ""}
                   </div>`
                : ""
            }
          `;

          document.getElementById("atlasDiscussSocraticBtn")?.addEventListener("click", () => {
            closeModal(false);
            onOpenCompanionAside(true, {
              focusInput: true,
              prefillIfEmpty: savedNote ? `读完这一单元，我的直觉体会是：${savedNote}` : ""
            });
          });
          document.getElementById("atlasToggleReflectionBtn")?.addEventListener("click", () => {
            recapNoteExpanded = !recapNoteExpanded;
            renderModal();
            if (recapNoteExpanded) {
              document.getElementById("atlasReflectionInput")?.focus();
            }
          });
          document.getElementById("atlasSaveReflectionBtn")?.addEventListener("click", async () => {
            if (savingReflection) return;
            const inp = document.getElementById("atlasReflectionInput");
            const noteVal = (inp ? inp.value : "").trim();
            const existingBm = findUnitBookmark(u);
            if (!noteVal && !existingBm) {
              recapNoteExpanded = false;
              renderModal();
              return;
            }
            savingReflection = true;
            renderModal();
            try {
              const chapTitle = `${currentChapterAtlas.chapter_title || ""} · ${u.sec_range || ""} ${u.title || ""}`.trim().slice(0, 120);
              await onSaveUnitReflection({
                spine_index: getUnitPrimarySpine(u, currentSpine),
                block_index: renderMode === "merge_spines" ? 0 : Math.max(0, Number(u.block_start) || 0),
                chapter_title: chapTitle,
                quote: buildReflectionQuote(u),
                note: noteVal,
                existing_bookmark_id: existingBm ? existingBm.id : null
              });
              recapNoteExpanded = false;
              syncGateCardsAndChrome();
            } finally {
              savingReflection = false;
              if (modalMode === "recap") renderModal();
            }
          });
          document.getElementById("atlasSwitchToExtBtn")?.addEventListener("click", () => {
            recapTab = "extension";
            renderModal({ resetScroll: true });
          });
          body.querySelectorAll("[data-atlas-step-idx]").forEach((btn) => {
            btn.addEventListener("click", () => {
              const idx = Number(btn.dataset.atlasStepIdx);
              if (!Number.isNaN(idx) && steps[idx]) {
                jumpToLogicStepTarget(steps[idx]);
              }
            });
          });
        } else {
          // 页签二：延伸阅读 · 互文与交锋
          const btHeading =
            currentChapterAtlas.ext_bt_heading ||
            (renderMode === "merge_spines" ? "① 本单元原著金句精解" : "① 《存在与时间》原著逐字对照");

          let extHtml = "";
          if (btRefs.length) {
            extHtml += `
              <div class="atlas-ext-group">
                <div class="atlas-ext-title">
                  <span>${esc(btHeading)}</span>
                  <span class="atlas-ext-sub">每条可单行开关 [译]</span>
                </div>
                ${btRefs
                  .map((r, i) => {
                    const tag = renderMode === "merge_spines" && (!r.tag || r.tag === "原著逐字") ? "本节金句" : (r.tag || "原著逐字");
                    return renderQuoteCardHtml(`${u.id}_bt_${i}`, r.section, tag, r.excerpt, "", r.plain, "", false);
                  })
                  .join("")}
              </div>
            `;
          }

          if (vQuotes.length) {
            extHtml += `
              <div class="atlas-ext-group">
                <div class="atlas-ext-title">
                  <span>② 经核实的经典原典回响</span>
                  <span class="atlas-ext-sub">仅收查实原典引文 · 零伪引号</span>
                </div>
                ${vQuotes
                  .map((vq, i) =>
                    renderQuoteCardHtml(`${u.id}_vq_${i}`, vq.who, vq.badge, vq.quote, vq.note_after, vq.plain, vq.comment, true)
                  )
                  .join("")}
              </div>
            `;
          }

          if (essays.length) {
            extHtml += `
              <div class="atlas-ext-group">
                <div class="atlas-ext-title">
                  <span>③ 延伸阅读短文（哲学史对话 · 心理学 · 文学 · 认知科学）</span>
                  <span class="atlas-ext-sub">点击展开完整短文</span>
                </div>
                ${essays
                  .map((es, i) => {
                    const ek = `${u.id}_es_${i}`;
                    const isOpen = openEssayKeys.has(ek);
                    const parasHtml = String(es.body || "")
                      .split(/\n{2,}/)
                      .map((p) => p.trim())
                      .filter(Boolean)
                      .map((p) => `<p>${esc(p)}</p>`)
                      .join("");
                    return `
                      <div class="atlas-essay-card">
                        <button type="button" class="atlas-essay-trigger" data-atlas-essay="${esc(ek)}">
                          <div>
                            <span class="atlas-essay-field ${essayFieldClass(es.field)}">${esc(es.field || "延伸阅读")}</span>
                            <div class="atlas-essay-title">${esc(es.title || "")}</div>
                            <div class="atlas-essay-preview">${esc(es.preview || "")}</div>
                          </div>
                          <span class="atlas-bg-chevron">${isOpen ? "收起 ▴" : "阅读短文 ▾"}</span>
                        </button>
                        ${isOpen ? `<div class="atlas-essay-body">${parasHtml}</div>` : ""}
                      </div>
                    `;
                  })
                  .join("")}
              </div>
            `;
          }

          if (pitfalls.length) {
            extHtml += `
              <div class="atlas-ext-group is-last">
                <div class="atlas-ext-title"><span>④ 误解排雷</span></div>
                ${pitfalls
                  .map(
                    (pf) => `
                    <div class="atlas-pitfall-card">
                      <div class="atlas-pf-myth">✕ ${esc(pf.myth || "")}</div>
                      <div class="atlas-pf-fix">✓ ${esc(pf.correction || "")}</div>
                    </div>
                  `
                  )
                  .join("")}
              </div>
            `;
          }

          body.innerHTML = extHtml || '<p class="drawer-empty">本单元暂无延伸条目。</p>';
        }

        const nextAct = resolveNextUnitAction();
        foot.innerHTML = `
          <span class="atlas-modal-foot-tip">点窗口外任意空白处或按 Esc 收回</span>
          <div class="atlas-modal-foot-btns">
            <button type="button" class="atlas-btn-ghost" id="atlasCloseModalFootBtn">合上卷匣</button>
            ${
              nextAct
                ? `<button type="button" class="atlas-btn-primary" id="atlasModalNextUnitBtn">${esc(nextAct.modalLabel || nextAct.label)}</button>`
                : ""
            }
          </div>
        `;

        document.getElementById("atlasCloseModalFootBtn")?.addEventListener("click", () => closeModal(false));
        document.getElementById("atlasModalNextUnitBtn")?.addEventListener("click", () => {
          closeModal(false);
          executeUnitNavAction(nextAct);
        });
      }

      body.querySelectorAll("[data-atlas-bg]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const k = btn.dataset.atlasBg;
          if (openBgKeys.has(k)) openBgKeys.delete(k);
          else openBgKeys.add(k);
          renderModal();
        });
      });

      body.querySelectorAll("[data-atlas-essay]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const k = btn.dataset.atlasEssay;
          if (openEssayKeys.has(k)) openEssayKeys.delete(k);
          else openEssayKeys.add(k);
          renderModal();
        });
      });

      body.querySelectorAll("[data-atlas-plain-toggle]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const k = btn.dataset.atlasPlainToggle;
          plainOverrides[k] = !isPlainOpen(k);
          renderModal();
        });
      });

      body.scrollTop = resetScroll ? 0 : prevScrollTop;
    }

    // ==================== 6. 左抽屉「总纲」：本章逻辑单元接力链 + 全书总纲树 ====================
    function isOverviewChapterCurrent(ch) {
      if (!ch) return false;
      if (Array.isArray(ch.spine_range) && ch.spine_range.length >= 2) {
        return currentSpine >= Number(ch.spine_range[0]) && currentSpine <= Number(ch.spine_range[1]);
      }
      return Number(ch.spine_index) === currentSpine;
    }

    function isOverviewChapterPast(ch) {
      if (!ch || currentSpine < 0) return false;
      if (Array.isArray(ch.spine_range) && ch.spine_range.length >= 2) {
        return Number(ch.spine_range[1]) < currentSpine;
      }
      return Number(ch.spine_index) < currentSpine;
    }

    function renderDrawerOverview(container) {
      if (!container) return;
      const prevScrollTop = container.scrollTop;
      container.replaceChildren();

      if (!overview) {
        const empty = document.createElement("p");
        empty.className = "drawer-empty";
        empty.textContent = "本书尚未配置全书总纲精读图谱。";
        container.appendChild(empty);
        return;
      }

      const wrap = document.createElement("div");
      wrap.className = "atlas-drawer-wrap";

      const units = getUnits();
      const chapters = Array.isArray(overview.chapters) ? overview.chapters : [];
      const availSet = new Set(Array.isArray(overview.available_spines) ? overview.available_spines : []);
      const allExpanded = chapters.length > 0 && expandedTreeSpines.size >= chapters.length;
      const nextAct = resolveNextUnitAction();

      let html = "";
      if (units.length) {
        html += `
          <div class="atlas-drawer-section">
            <div class="atlas-drawer-kicker">
              <span>本章 ${units.length} 个逻辑单元（上一单元答案 → 下一单元问题）</span>
            </div>
            <div class="atlas-unit-nav-list">
              ${units
                .map((u, idx) => {
                  const isLast = idx === units.length - 1;
                  const tailArrow = !isLast
                    ? "↓ 答案生出下一问"
                    : nextAct
                      ? `↓ ${esc(nextAct.label.replace(/\s*→$/, ""))}`
                      : "✓ 全书思到中途收官";
                  return `
                    <button type="button" class="atlas-unit-nav-btn${idx === unitIdx ? " is-active" : ""}" data-atlas-drawer-unit="${idx}">
                      <div class="aun-meta">
                        <span>单元 ${u.index} · ${esc(u.sec_range || "")}</span>
                        <span>约 ${Number(u.read_mins) || 4} 分钟</span>
                      </div>
                      <div class="aun-title">${esc(u.title || "")}</div>
                      <div class="aun-q">问：${esc(u.core_question || "")}</div>
                    </button>
                    <div class="atlas-unit-nav-arrow">${tailArrow}</div>
                  `;
                })
                .join("")}
            </div>
          </div>
        `;
      }

      html += `
        <div class="atlas-drawer-section">
          <div class="atlas-drawer-kicker">
            <span>全书思维接力总纲（点章展开承上启下）</span>
            ${
              chapters.length
                ? `<button type="button" class="atlas-mini-btn" id="atlasToggleAllTreeBtn">${allExpanded ? "全收粗略" : "展开全书"}</button>`
                : ""
            }
          </div>
          ${overview.one_liner ? `<p class="atlas-drawer-oneliner">${esc(overview.one_liner)}</p>` : ""}
          <div class="atlas-tree-list">
            ${chapters
              .map((ch) => {
                const sp = Number(ch.spine_index);
                const isCur = isOverviewChapterCurrent(ch);
                const isPast = !isCur && isOverviewChapterPast(ch);
                const status = isCur ? "current" : isPast ? "lit" : "fog";
                const isExp = expandedTreeSpines.has(sp);
                const hasAtlas = availSet.has(sp);
                const unitBadge = ch.unit_count ? ` · ${ch.unit_count} 单元` : "";
                return `
                  <div class="atlas-tree-node st-${status}${isExp ? " is-expanded" : ""}" data-tree-spine="${sp}">
                    <div class="atn-meta">
                      <span>${esc(ch.tier || "")}</span>
                      <span>${esc((ch.sec_range || "") + unitBadge)}</span>
                    </div>
                    <div class="atn-title">${esc(ch.title || "")}${isCur ? " ★" : ""}</div>
                    <div class="atn-brief">${esc(ch.brief || "")}</div>
                    ${
                      isExp
                        ? `<div class="atn-detail">
                            ${ch.goal_plain ? `<div>${esc(ch.goal_plain)}</div>` : ""}
                            ${ch.from_prev ? `<div class="atn-rel">← 承上：${esc(ch.from_prev)}</div>` : ""}
                            ${ch.to_next ? `<div class="atn-rel is-next">启下 →：${esc(ch.to_next)}</div>` : ""}
                            ${ch.first_question ? `<div class="atn-rel">首问：「${esc(ch.first_question)}」</div>` : ""}
                            <div class="atn-foot">
                              <button type="button" class="atlas-mini-btn is-primary" data-go-spine="${sp}">${isCur ? "回到本章首单元" : "前往本章 →"}</button>
                              ${hasAtlas ? `<span class="atn-ready">已含 v5 精读</span>` : ""}
                            </div>
                           </div>`
                        : ""
                    }
                  </div>
                `;
              })
              .join("")}
          </div>
        </div>
      `;

      wrap.innerHTML = html;
      container.appendChild(wrap);
      container.scrollTop = prevScrollTop;

      wrap.querySelectorAll("[data-atlas-drawer-unit]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const targetIdx = Number(btn.dataset.atlasDrawerUnit);
          if (!Number.isNaN(targetIdx)) {
            if (typeof opts.onCloseDrawer === "function") opts.onCloseDrawer();
            switchUnitInCurrentChapter(targetIdx, { scrollTop: true, notify: true });
          }
        });
      });

      wrap.querySelector("#atlasToggleAllTreeBtn")?.addEventListener("click", () => {
        if (allExpanded) expandedTreeSpines.clear();
        else chapters.forEach((ch) => expandedTreeSpines.add(Number(ch.spine_index)));
        renderDrawerOverview(container);
      });

      wrap.querySelectorAll("[data-tree-spine]").forEach((node) => {
        node.addEventListener("click", (e) => {
          if (e.target.closest("[data-go-spine]")) return;
          const sp = Number(node.dataset.treeSpine);
          if (expandedTreeSpines.has(sp)) expandedTreeSpines.delete(sp);
          else expandedTreeSpines.add(sp);
          renderDrawerOverview(container);
        });
      });

      wrap.querySelectorAll("[data-go-spine]").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          const sp = Number(btn.dataset.goSpine);
          if (Number.isNaN(sp)) return;
          if (typeof opts.onCloseDrawer === "function") opts.onCloseDrawer();
          if (sp === currentSpine && renderMode === "slice_blocks" && hasActiveUnit()) {
            switchUnitInCurrentChapter(0, { scrollTop: true, notify: true });
          } else {
            onNavigateChapter(sp, { fromUnitNav: true });
          }
        });
      });
    }

    // ==================== 7. 数据加载与章节应用生命周期 ====================
    function loadOverview() {
      if (overviewPromise) return overviewPromise;
      if (!bookId) {
        overviewPromise = Promise.resolve(false);
        return overviewPromise;
      }
      overviewPromise = (async () => {
        try {
          const res = await fetch(`/api/study/books/${encodeURIComponent(bookId)}/atlas`, {
            credentials: "same-origin"
          });
          if (!res.ok) return false;
          const data = await res.json();
          if (data && data.available && data.overview) {
            overview = data.overview;
            available = true;
            if (overview.render_mode === "merge_spines") {
              renderMode = "merge_spines";
            }
            syncBookLevelVisibility();
            onDrawerRefresh();
            return true;
          }
        } catch (_err) {
          // 无 Atlas 时静默零侵入降级
        }
        return false;
      })();
      return overviewPromise;
    }

    async function fetchChapterAtlas(spineIndex) {
      if (atlasChapterCache.has(spineIndex)) {
        return atlasChapterCache.get(spineIndex);
      }
      try {
        const res = await fetch(`/api/study/books/${encodeURIComponent(bookId)}/atlas/${spineIndex}`, {
          credentials: "same-origin"
        });
        if (!res.ok) {
          atlasChapterCache.set(spineIndex, null);
          return null;
        }
        const data = await res.json();
        const chap = data && data.available && data.chapter ? data.chapter : null;
        atlasChapterCache.set(spineIndex, chap);
        return chap;
      } catch (_err) {
        return null;
      }
    }

    async function applyForChapter(spineIndex, rawChapterData, applyOpts) {
      const aOpts = applyOpts || {};
      const mySeq = ++chapterApplySeq;
      currentSpine = Number(spineIndex);
      closeModal(true);
      sqbDismissedUnitId = null;
      recapNoteExpanded = false;
      topGateInView = true;
      bottomGateInView = false;

      if (overviewPromise) {
        await overviewPromise;
      }
      if (mySeq !== chapterApplySeq) return { active: false, aborted: true, spines: [currentSpine] };

      if (!available || !bookId || Number.isNaN(currentSpine) || currentSpine < 0) {
        currentChapterAtlas = null;
        teardownUnitView(rawChapterData);
        return { active: false, spines: [currentSpine] };
      }

      const chapAtlas = await fetchChapterAtlas(currentSpine);
      if (mySeq !== chapterApplySeq) return { active: false, aborted: true, spines: [currentSpine] };

      currentChapterAtlas = chapAtlas;
      const units = getUnits();
      if (!chapAtlas || !units.length) {
        teardownUnitView(rawChapterData);
        onDrawerRefresh();
        return { active: false, spines: [currentSpine] };
      }

      renderMode = chapAtlas.render_mode === "merge_spines" ? "merge_spines" : "slice_blocks";

      // 解析本轮应落地的逻辑单元索引
      let targetIdx = 0;
      if (renderMode === "merge_spines") {
        const actId = String(chapAtlas.active_unit_id || "");
        const byId = actId ? units.findIndex((u) => String(u.id || "") === actId) : -1;
        if (byId >= 0) {
          targetIdx = byId;
        } else {
          const bySpine = units.findIndex((u) => getUnitSpines(u, -1).includes(currentSpine));
          targetIdx = bySpine >= 0 ? bySpine : 0;
        }
      } else {
        if (aOpts.targetUnitId) {
          const hit = units.findIndex((u) => String(u.id || "") === String(aOpts.targetUnitId));
          if (hit >= 0) targetIdx = hit;
        } else if (typeof aOpts.targetBlockIdx === "number" && !Number.isNaN(aOpts.targetBlockIdx)) {
          const b = aOpts.targetBlockIdx;
          const hit = units.findIndex((u) => b >= Number(u.block_start) && b <= Number(u.block_end));
          if (hit >= 0) {
            targetIdx = hit;
          } else if (b > Number(units[units.length - 1].block_end)) {
            targetIdx = units.length - 1;
          }
        } else if (aOpts.toLastUnit) {
          targetIdx = units.length - 1;
        }
      }

      unitIdx = Math.max(0, Math.min(units.length - 1, targetIdx));
      const u = curUnit();

      if (renderMode === "merge_spines") {
        const uSpines = getUnitSpines(u, currentSpine);
        activeUnitSpines = uSpines.slice();
        const mergedChaps = await Promise.all(
          uSpines.map((sp) => (sp === currentSpine && rawChapterData ? Promise.resolve(rawChapterData) : fetchChapter(sp)))
        );
        if (mySeq !== chapterApplySeq) return { active: false, aborted: true, spines: uSpines };
        buildMergedSpinesDom(u, mergedChaps);
      } else {
        activeUnitSpines = [currentSpine];
        applySliceBlocksDom(u);
      }

      syncBookLevelVisibility();
      syncGateCardsAndChrome();
      ensureGateObserver();
      updateStickyBarVisibility();
      onDrawerRefresh();
      onRelayout();

      return {
        active: true,
        mode: renderMode,
        unit: u,
        spines: activeUnitSpines.slice(),
        primarySpine: getUnitPrimarySpine(u, currentSpine),
        enteredSpine: currentSpine,
        anchorBlock: renderMode === "merge_spines" ? 0 : Math.max(0, Number(u.block_start) || 0)
      };
    }

    function syncUnitForBlock(blockIndex, targetSpine) {
      if (!hasActiveUnit()) return false;
      if (renderMode === "merge_spines") {
        const sp = typeof targetSpine === "number" ? targetSpine : currentSpine;
        return activeUnitSpines.includes(sp);
      }
      if (typeof blockIndex !== "number" || Number.isNaN(blockIndex)) return false;
      const units = getUnits();
      let hitIdx = units.findIndex((u) => blockIndex >= Number(u.block_start) && blockIndex <= Number(u.block_end));
      if (hitIdx < 0 && units.length && blockIndex > Number(units[units.length - 1].block_end)) {
        hitIdx = units.length - 1;
      }
      if (hitIdx >= 0 && hitIdx !== unitIdx) {
        switchUnitInCurrentChapter(hitIdx, { scrollTop: false, notify: false });
        return true;
      }
      return hitIdx >= 0;
    }

    function hasMergedSpine(spineIndex) {
      return hasActiveUnit() && renderMode === "merge_spines" && activeUnitSpines.includes(Number(spineIndex));
    }

    function stepUnit(delta) {
      if (!hasActiveUnit()) return false;
      if (delta < 0) {
        const prevAct = resolvePrevUnitAction();
        return executeUnitNavAction(prevAct, { toLastPage: getFlowMode() === "paged" });
      }
      if (delta > 0) {
        const nextAct = resolveNextUnitAction();
        return executeUnitNavAction(nextAct, { toLastPage: false });
      }
      return false;
    }

    function getCompanionUnitContext() {
      if (!hasActiveUnit() || !currentChapterAtlas) return null;
      const u = curUnit();
      const units = getUnits();
      if (!u) return null;
      return {
        mode: companionMode,
        unit_id: String(u.id || ""),
        unit_index: Number(u.index) || unitIdx + 1,
        unit_total: units.length,
        chapter_title: String(currentChapterAtlas.chapter_title || ""),
        sec_range: String(u.sec_range || ""),
        unit_title: String(u.title || ""),
        prev_answer: String((u.relay_from && u.relay_from.prev_answer) || ""),
        core_question: String(u.core_question || ""),
        socratic_guide: u.socratic_guide || null
      };
    }

    function refreshSavedNotesUi() {
      if (!hasActiveUnit()) return;
      syncGateCardsAndChrome();
      if (modalMode === "recap") {
        renderModal();
      }
    }

    // ==================== 8. 全局交互事件绑定 ====================
    function bindEvents() {
      document.getElementById("atlasPreludeGate")?.addEventListener("click", () => openModal("prelude"));
      document.getElementById("atlasRecapGate")?.addEventListener("click", () => openModal("recap", "recap"));
      document.getElementById("atlasSqbText")?.addEventListener("click", () => openModal("prelude"));
      document.getElementById("atlasSqbOpenBtn")?.addEventListener("click", () => openModal("prelude"));
      document.getElementById("atlasSqbCloseBtn")?.addEventListener("click", () => {
        const u = curUnit();
        if (u) {
          sqbDismissedUnitId = u.id;
          updateStickyBarVisibility();
        }
      });

      document.getElementById("atlasModalBackdrop")?.addEventListener("click", (e) => {
        if (e.target && e.target.id === "atlasModalBackdrop") {
          closeModal(false);
        }
      });
      document.getElementById("atlasModalCloseBtn")?.addEventListener("click", () => closeModal(false));

      document.querySelectorAll("[data-atlas-mtab]").forEach((btn) => {
        btn.addEventListener("click", () => {
          recapTab = btn.dataset.atlasMtab === "extension" ? "extension" : "recap";
          renderModal({ resetScroll: true });
        });
      });

      document.getElementById("atlasPlainMasterBtn")?.addEventListener("click", () => {
        plainDefault = !plainDefault;
        plainOverrides = {};
        savePlainPref(plainDefault);
        renderModal();
      });

      document.getElementById("atlasUnitDots")?.addEventListener("click", (e) => {
        const dot = e.target.closest("[data-atlas-jump-unit]");
        if (!dot) return;
        const idx = Number(dot.dataset.atlasJumpUnit);
        if (!Number.isNaN(idx)) {
          switchUnitInCurrentChapter(idx, { scrollTop: true, notify: true });
        }
      });

      document.getElementById("atlasPrevUnitBtn")?.addEventListener("click", () => {
        stepUnit(-1);
      });
      document.getElementById("atlasNextUnitBtn")?.addEventListener("click", () => {
        stepUnit(1);
      });

      document.getElementById("atlasDuplicateNotice")?.addEventListener("click", (e) => {
        const goBtn = e.target.closest("[data-atlas-dup-go]");
        if (!goBtn) return;
        const targetSp = Number(goBtn.dataset.atlasDupGo);
        if (!Number.isNaN(targetSp)) {
          onNavigateChapter(targetSp, { fromUnitNav: true });
        }
      });

      document.querySelectorAll("[data-atlas-cmode]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const nextMode = btn.dataset.atlasCmode === "direct" ? "direct" : "socratic";
          if (nextMode === companionMode) return;
          companionMode = nextMode;
          saveCompModePref(companionMode);
          const u = curUnit();
          if (u) syncCompanionBarUi(u, getUnits());
          onShowToast(
            companionMode === "socratic"
              ? "已切换为「苏格拉底引导」：每次 2–3 句短追问，不说教"
              : "已切换为「直接讲解」：简明直答核心思路"
          );
        });
      });

      document.getElementById("atlasCompStarterBtn")?.addEventListener("click", () => {
        const u = curUnit();
        if (!u) return;
        const starter =
          companionMode === "socratic"
            ? `我们围绕这一单元（${u.sec_range || u.title}）的核心问题开始聊吧，请先抛一个反问考考我的直觉。`
            : `请直接帮我讲透这一单元（${u.sec_range || u.title}）的核心问题与论证思路。`;
        onStartSocraticTurn(starter);
      });
    }

    bindEvents();

    return {
      loadOverview,
      applyForChapter,
      loadForChapter: (sp) => applyForChapter(sp, null, {}),
      renderDrawerOverview,
      syncUnitForBlock,
      hasMergedSpine,
      hasActiveUnit,
      stepUnit,
      getCompanionUnitContext,
      refreshSavedNotesUi,
      notifyFlowChanged: () => updateStickyBarVisibility(),
      isModalOpen: () => Boolean(modalMode),
      closeModal: () => closeModal(false),
      isAvailable: () => available,
      getActiveSpines: () => (activeUnitSpines.length ? activeUnitSpines.slice() : [currentSpine])
    };
  }

  global.StudyAtlasEngine = { createEngine };
})(window);
