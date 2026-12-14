/**
 * static/js/study_reader.js
 * 器物风 EPUB 沉浸阅读器交互脚本
 */
(function () {
  "use strict";

  const THEME_STORAGE_KEY = "silver-blog-theme";
  const READER_PREFS_KEY = "silver-study-reader-prefs";
  const ZHIPI_ENABLED_KEY = "study_zhipi_enabled_v1";
  const IDLE_TIMEOUT_MS = 120 * 1000;
  const REPORT_INTERVAL_SEC = 30;
  const MAX_REPORT_SLICE_SEC = 120;

  const PAPER_LABELS = {
    xuan: "宣纸暖白",
    parchment: "古籍羊皮",
    night: "深夜墨纸"
  };

  let bootBook = {};
  let bookId = "";
  let totalChapters = 1;
  let spineCharCounts = [];
  let totalChars = 0;
  let serverOverallPercent = null;
  let tocList = [];
  let bookmarks = [];

  let currentSpineIndex = 0;
  let currentChapterData = null;
  let currentPageIndex = 0;
  let totalPages = 1;
  let pageStride = 0;
  let highlightedBlockIdx = null;
  let renderSeq = 0;
  let progressDirty = false;
  let suppressScrollDirtyUntil = 0;

  // 朱批圈点与已掌握词库状态
  let zhipiEnabled = true;
  let sketchEngine = null;
  let atlasEngine = null;
  let zhipiKnownTerms = [];
  let zhipiReferenceBooks = [];
  let shelfBooks = [];
  let zhipiRefSaving = false;
  let zhipiChapterState = {
    spineIndex: -1,
    cached: false,
    complete: false,
    inProgress: false,
    doneChunks: 0,
    totalChunks: 0,
    coveredRanges: [],
    completedPages: [],
    pageIndex: 0,
    totalPages: 0,
    donePages: 0,
    currentPageCovered: false,
    currentPageRange: null,
    aheadReadyCount: 0,
    activeChunkIndex: null,
    lastError: "",
    marks: [],
    model: "",
    createdAt: "",
    staleRefs: false,
    loading: false,
    fetched: false
  };
  let zhipiNavState = {
    initialized: false,
    mainlineSpine: null,
    mainlineBlock: 0,
    lastSpine: null,
    lastSpineEnteredAt: 0,
    lastSpineChars: 0,
    lastStableBlock: 0,
    lastStableScrollY: 0,
    recentSwitchTimes: [],
    browsingMode: false,
    browsingEntryPage: 0
  };
  let zhipiAutoTimer = null;
  let zhipiPollTimer = null;
  let zhipiContinueTimer = null;
  let zhipiRelayoutTimer = null;
  let zhipiReqSeq = 0;
  let zhipiExtraMergedMarks = [];

  const chapterCache = new Map();
  const inflightChapters = new Map();

  let prefs = {
    paper: "xuan",
    flow: "scroll",
    font: "serif",
    size: 18,
    line: 1.92,
    width: 720,
    lastTheme: "light"
  };

  // 计时器状态
  let sessionSeconds = 0;
  let unsentSeconds = 0;
  let lastActivityAt = Date.now();
  let manualPaused = false;
  let idlePaused = false;
  let clockInterval = null;
  let isReportingTime = false;

  // 防抖句柄
  let scrollSaveTimer = null;
  let resizeTimer = null;
  let toastTimer = null;
  let pendingHighlightClear = false;
  let activeDrawerTab = "toc";
  let pendingBookmarkContext = null;

  // ============================================================
  // 1. 工具函数与安全 DOM 构建
  // ============================================================
  function getCsrfToken() {
    if (window.BLOG_CSRF_TOKEN) return window.BLOG_CSRF_TOKEN;
    const meta = document.querySelector('meta[name="csrf-token"]');
    if (meta && meta.content) return meta.content;
    const match = document.cookie.match(/(?:^|;\s*)(?:csrf_token|_csrf_token)=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function showToast(message, options) {
    const toast = document.getElementById("studyToast");
    if (!toast) return;
    const opts = options && typeof options === "object" ? options : {};
    window.clearTimeout(toastTimer);
    toast.replaceChildren();
    toast.appendChild(document.createTextNode(String(message || "")));

    if (opts.actionLabel && typeof opts.onAction === "function") {
      toast.classList.add("has-action");
      const btn = el("button", "study-toast-action", opts.actionLabel);
      btn.type = "button";
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        window.clearTimeout(toastTimer);
        toast.classList.remove("is-show", "has-action");
        opts.onAction();
      });
      toast.appendChild(btn);
    } else {
      toast.classList.remove("has-action");
    }

    toast.classList.add("is-show");
    const duration = typeof opts.duration === "number" ? opts.duration : opts.actionLabel ? 3500 : 2200;
    toastTimer = window.setTimeout(() => {
      toast.classList.remove("is-show", "has-action");
    }, duration);
  }

  function readBootData() {
    const node = document.getElementById("study-reader-boot");
    if (!node) return { book: {}, bookmarks: [] };
    try {
      const data = JSON.parse(node.textContent || "{}");
      return {
        book: data && data.book && typeof data.book === "object" ? data.book : {},
        bookmarks: data && Array.isArray(data.bookmarks) ? data.bookmarks : []
      };
    } catch (error) {
      return { book: {}, bookmarks: [] };
    }
  }

  function getInitialProgress() {
    const p = bootBook.progress && typeof bootBook.progress === "object" ? bootBook.progress : {};
    const spine =
      typeof bootBook.current_spine_index === "number"
        ? bootBook.current_spine_index
        : typeof p.spine_index === "number"
        ? p.spine_index
        : typeof bootBook.spine_index === "number"
        ? bootBook.spine_index
        : typeof bootBook.last_spine_index === "number"
        ? bootBook.last_spine_index
        : 0;
    const block =
      typeof bootBook.current_block_index === "number"
        ? bootBook.current_block_index
        : typeof p.block_index === "number"
        ? p.block_index
        : typeof bootBook.block_index === "number"
        ? bootBook.block_index
        : 0;
    const ratio =
      typeof bootBook.current_chapter_ratio === "number"
        ? bootBook.current_chapter_ratio
        : typeof p.chapter_ratio === "number"
        ? p.chapter_ratio
        : typeof bootBook.chapter_ratio === "number"
        ? bootBook.chapter_ratio
        : 0;
    return {
      spineIndex: Math.max(0, spine),
      blockIndex: Math.max(0, block),
      chapterRatio: Math.max(0, Math.min(1, ratio))
    };
  }

  // ============================================================
  // 2. 主题台灯联动 & 活字排版匣偏好持久化
  // ============================================================
  function getCurrentTheme() {
    return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
  }

  function loadReaderPrefs() {
    const currentTheme = getCurrentTheme();
    const defaults = {
      paper: currentTheme === "dark" ? "night" : "xuan",
      flow: "scroll",
      font: "serif",
      size: 18,
      line: 1.92,
      width: 720,
      lastTheme: currentTheme
    };
    try {
      const raw = window.localStorage.getItem(READER_PREFS_KEY);
      if (!raw) return defaults;
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object") return defaults;

      const merged = {
        paper: ["xuan", "parchment", "night"].includes(parsed.paper) ? parsed.paper : defaults.paper,
        flow: ["scroll", "paged"].includes(parsed.flow) ? parsed.flow : defaults.flow,
        font: ["serif", "sans"].includes(parsed.font) ? parsed.font : defaults.font,
        size: Math.max(15, Math.min(24, Number(parsed.size) || defaults.size)),
        line: Math.max(1.55, Math.min(2.35, Number(parsed.line) || defaults.line)),
        width: Math.max(580, Math.min(880, Number(parsed.width) || defaults.width)),
        lastTheme: ["light", "dark"].includes(parsed.lastTheme) ? parsed.lastTheme : currentTheme
      };

      // 若全站昼夜主题在书架页被切换过，自动同步阅读纸色
      if (merged.lastTheme !== currentTheme) {
        merged.paper = currentTheme === "dark" ? "night" : "xuan";
        merged.lastTheme = currentTheme;
      }
      return merged;
    } catch (error) {
      return defaults;
    }
  }

  function saveReaderPrefs() {
    try {
      window.localStorage.setItem(READER_PREFS_KEY, JSON.stringify(prefs));
    } catch (error) {
      return;
    }
  }

  function updateLampButtonState(theme) {
    const btn = document.getElementById("readerLampToggle");
    if (!btn) return;
    const isDark = theme === "dark";
    const label = isDark ? "轻拉灯绳，回到宣纸昼光" : "轻拉灯绳，切换灯影夜读";
    btn.setAttribute("aria-pressed", isDark ? "true" : "false");
    btn.setAttribute("aria-label", label);
    btn.setAttribute("title", label);
    btn.dataset.themeState = theme;
  }

  function toggleThemeWithLamp() {
    const current = getCurrentTheme();
    const next = current === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    document.documentElement.style.colorScheme = next;
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, next);
    } catch (error) {
      // ignore storage failure
    }
    updateLampButtonState(next);

    const btn = document.getElementById("readerLampToggle");
    if (btn) {
      if (btn._pullTimer) window.clearTimeout(btn._pullTimer);
      btn.classList.remove("is-pulled");
      void btn.offsetWidth;
      btn.classList.add("is-pulled");
      btn._pullTimer = window.setTimeout(() => {
        btn.classList.remove("is-pulled");
      }, 460);
    }

    const wash = document.getElementById("readerLampWash");
    if (wash) {
      if (wash._flashTimer) window.clearTimeout(wash._flashTimer);
      wash.classList.remove("is-flashing");
      void wash.offsetWidth;
      wash.classList.add("is-flashing");
      wash._flashTimer = window.setTimeout(() => {
        wash.classList.remove("is-flashing");
      }, 460);
    }

    prefs.lastTheme = next;
    applyPaper(next === "dark" ? "night" : "xuan", true);
    showToast(next === "dark" ? "轻拉灯绳 · 已切换灯影夜读" : "轻拉灯绳 · 已回到宣纸昼光");
  }

  function applyPaper(paperKey, silent) {
    const key = ["xuan", "parchment", "night"].includes(paperKey) ? paperKey : "xuan";
    prefs.paper = key;
    const appEl = document.getElementById("studyReaderApp");
    if (appEl) appEl.setAttribute("data-paper", key);
    const sheet = document.getElementById("readerSheet");
    if (sheet) sheet.setAttribute("data-paper", key);
    const label = document.getElementById("paperNameLabel");
    if (label) label.textContent = PAPER_LABELS[key] || "宣纸暖白";
    document.querySelectorAll(".paper-swatch").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.paperPick === key);
    });
    saveReaderPrefs();
    if (!silent) showToast(`纸色已换为：${PAPER_LABELS[key]}`);
  }

  function applyTypographyVars(preservePosition) {
    let anchorBlock = null;
    let fallbackRatio = 0;
    if (preservePosition && prefs.flow === "paged") {
      anchorBlock = getCurrentTopBlockInfo().blockIndex;
      fallbackRatio = totalPages > 1 ? currentPageIndex / (totalPages - 1) : 0;
    }

    const readerRoot = document.getElementById("studyReaderApp") || document.documentElement;
    readerRoot.style.setProperty(
      "--reader-font",
      prefs.font === "serif" ? "var(--font-display)" : "var(--font-body)"
    );
    readerRoot.style.setProperty("--reader-size", `${prefs.size}px`);
    readerRoot.style.setProperty("--reader-line", String(prefs.line));
    readerRoot.style.setProperty("--reader-width", `${prefs.width}px`);
    if (companionOpen) {
      window.requestAnimationFrame(updateCompanionLayoutShift);
    }

    const sizeLabel = document.getElementById("sizeValLabel");
    const lineLabel = document.getElementById("lineValLabel");
    const widthLabel = document.getElementById("widthValLabel");
    const sizeSlider = document.getElementById("sizeSlider");
    const lineSlider = document.getElementById("lineSlider");
    const widthSlider = document.getElementById("widthSlider");

    if (sizeLabel) sizeLabel.textContent = `${prefs.size}px`;
    if (lineLabel) lineLabel.textContent = prefs.line.toFixed(2);
    if (widthLabel) widthLabel.textContent = `${prefs.width}px`;
    if (sizeSlider) sizeSlider.value = String(prefs.size);
    if (lineSlider) lineSlider.value = String(prefs.line);
    if (widthSlider) widthSlider.value = String(prefs.width);

    document.querySelectorAll("[data-font]").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.font === prefs.font);
    });
    document.querySelectorAll("[data-flow]").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.flow === prefs.flow);
    });
    const flowLabel = document.getElementById("flowNameLabel");
    if (flowLabel) {
      flowLabel.textContent = prefs.flow === "paged" ? "展页翻阅" : "长卷滚动";
    }

    const sheet = document.getElementById("readerSheet");
    if (sheet) {
      sheet.classList.toggle("is-paged-mode", prefs.flow === "paged");
    }
    readerRoot.classList.toggle("is-paged", prefs.flow === "paged");

    if (preservePosition && prefs.flow === "paged") {
      window.requestAnimationFrame(() => {
        recalculatePagination({
          targetBlockIdx: anchorBlock,
          targetRatio: fallbackRatio,
          animate: false
        });
        scheduleZhipiRelayout(60);
      });
    } else if (preservePosition) {
      window.requestAnimationFrame(() => {
        scheduleZhipiRelayout(60);
      });
    }
    saveReaderPrefs();
  }

  // ============================================================
  // 3. 展页翻阅 CSS Multi-Column 分页计算与定位
  // ============================================================
  function resetTrackColumns() {
    const track = document.getElementById("epubPagedTrack");
    const viewport = document.getElementById("epubPagedViewport");
    if (track) {
      track.style.width = "";
      track.style.columnWidth = "";
      track.style.columnGap = "";
      track.style.transform = "";
    }
    if (viewport) {
      viewport.scrollLeft = 0;
    }
  }

  function findPageForElement(targetEl) {
    const track = document.getElementById("epubPagedTrack");
    if (!track || !targetEl || !pageStride) return 0;
    const trackRect = track.getBoundingClientRect();
    const elRect = targetEl.getBoundingClientRect();
    const relLeft = elRect.left - trackRect.left;
    const pageIdx = Math.floor((relLeft + 6) / pageStride);
    return Math.max(0, Math.min(totalPages - 1, pageIdx));
  }

  function applyPageTransform(animate) {
    const track = document.getElementById("epubPagedTrack");
    const viewport = document.getElementById("epubPagedViewport");
    if (!track || !viewport) return;
    viewport.scrollLeft = 0;
    if (!animate) {
      const prevTransition = track.style.transition;
      track.style.transition = "none";
      track.style.transform = `translateX(-${currentPageIndex * pageStride}px)`;
      void track.offsetWidth;
      track.style.transition = prevTransition;
    } else {
      track.style.transform = `translateX(-${currentPageIndex * pageStride}px)`;
    }
    updatePagedFooter();
    updateBottomRail();
  }

  function updatePagedFooter() {
    const indicator = document.getElementById("pagedIndicator");
    if (indicator) {
      indicator.textContent = `第 ${currentPageIndex + 1} / ${totalPages} 页 · 键盘 ← → 可翻页`;
    }
    const prevBtn = document.getElementById("btnPagedPrev");
    const nextBtn = document.getElementById("btnPagedNext");
    const hasPrevChap = currentChapterData && currentChapterData.prev_index !== null && currentChapterData.prev_index !== undefined;
    const hasNextChap = currentChapterData && currentChapterData.next_index !== null && currentChapterData.next_index !== undefined;
    if (prevBtn) {
      prevBtn.disabled = currentPageIndex === 0 && !hasPrevChap;
      prevBtn.textContent = currentPageIndex === 0 && hasPrevChap ? "← 上一章" : "← 上一页";
    }
    if (nextBtn) {
      nextBtn.disabled = currentPageIndex >= totalPages - 1 && !hasNextChap;
      nextBtn.textContent = currentPageIndex >= totalPages - 1 && hasNextChap ? "下一章 →" : "下一页 →";
    }
  }

  function recalculatePagination(options) {
    const opts = options || {};
    if (prefs.flow !== "paged") {
      resetTrackColumns();
      return;
    }
    const viewport = document.getElementById("epubPagedViewport");
    const track = document.getElementById("epubPagedTrack");
    const contentEl = document.getElementById("epubContent");
    if (!viewport || !track) return;

    const colWidth = Math.max(240, viewport.clientWidth);
    const gap = window.innerWidth <= 640 ? 28 : 48;
    pageStride = colWidth + gap;

    track.style.width = `${colWidth}px`;
    track.style.columnWidth = `${colWidth}px`;
    track.style.columnGap = `${gap}px`;
    viewport.scrollLeft = 0;

    // 测量所有列总宽
    const totalW = track.scrollWidth;
    if (totalW <= colWidth + 6) {
      totalPages = 1;
    } else {
      totalPages = Math.max(1, Math.round((totalW + gap - 2) / pageStride));
    }

    let nextPage = currentPageIndex;
    if (opts.targetElement && contentEl && contentEl.contains(opts.targetElement)) {
      nextPage = findPageForElement(opts.targetElement);
    } else if (opts.targetAnchor && contentEl) {
      const anchorEl = findAnchorElement(contentEl, opts.targetAnchor);
      if (anchorEl) {
        nextPage = findPageForElement(anchorEl);
      }
    } else if (typeof opts.targetBlockIdx === "number" && contentEl) {
      const targetSp = typeof opts.targetSpineIdx === "number" ? opts.targetSpineIdx : null;
      const blockEl =
        (targetSp !== null &&
          contentEl.querySelector(`[data-spine-idx="${targetSp}"][data-block-idx="${opts.targetBlockIdx}"]:not(.is-atlas-unit-hidden)`)) ||
        contentEl.querySelector(`[data-block-idx="${opts.targetBlockIdx}"]:not(.is-atlas-unit-hidden)`);
      if (blockEl) {
        nextPage = findPageForElement(blockEl);
      }
    } else if (opts.toLastPage) {
      nextPage = totalPages - 1;
    } else if (typeof opts.targetRatio === "number" && opts.targetRatio > 0) {
      nextPage = Math.round(opts.targetRatio * Math.max(0, totalPages - 1));
    }

    currentPageIndex = Math.max(0, Math.min(totalPages - 1, nextPage));
    applyPageTransform(Boolean(opts.animate));
  }

  function turnPage(delta) {
    if (prefs.flow !== "paged" || !currentChapterData) return;
    sketchEngine?.closePopover();
    const next = currentPageIndex + delta;
    if (next >= 0 && next < totalPages) {
      currentPageIndex = next;
      progressDirty = true;
      applyPageTransform(true);
      scheduleProgressSave(400);
      scheduleLongChapterZhipiCheck(650);
      return;
    }

    if (next >= totalPages) {
      if (atlasEngine && atlasEngine.hasActiveUnit()) {
        if (!atlasEngine.stepUnit(1)) {
          showToast("已是全书最后一页");
        }
        return;
      }
      if (currentChapterData.next_index !== null && currentChapterData.next_index !== undefined) {
        loadAndRenderChapter(currentChapterData.next_index, { toLastPage: false });
      } else {
        showToast("已是全书最后一页");
      }
      return;
    }

    if (next < 0) {
      if (atlasEngine && atlasEngine.hasActiveUnit()) {
        if (!atlasEngine.stepUnit(-1)) {
          showToast("已是全书第一页");
        }
        return;
      }
      if (currentChapterData.prev_index !== null && currentChapterData.prev_index !== undefined) {
        loadAndRenderChapter(currentChapterData.prev_index, { toLastPage: true });
      } else {
        showToast("已是全书第一页");
      }
    }
  }

  // ============================================================
  // 4. 按章拉取、缓存、渲染与书内链接
  // ============================================================
  async function fetchChapter(spineIndex) {
    if (chapterCache.has(spineIndex)) {
      return chapterCache.get(spineIndex);
    }
    if (inflightChapters.has(spineIndex)) {
      return inflightChapters.get(spineIndex);
    }
    const promise = (async () => {
      const resp = await fetch(
        `/api/study/books/${encodeURIComponent(bookId)}/chapter/${encodeURIComponent(String(spineIndex))}`,
        { headers: { Accept: "application/json" } }
      );
      const payload = await resp.json().catch(() => ({}));
      if (!resp.ok || payload.status !== "success" || !payload.chapter) {
        throw new Error(payload.message || "章节内容加载失败");
      }
      chapterCache.set(spineIndex, payload.chapter);
      return payload.chapter;
    })();

    inflightChapters.set(spineIndex, promise);
    try {
      return await promise;
    } finally {
      inflightChapters.delete(spineIndex);
    }
  }

  function prefetchChapter(spineIndex) {
    if (spineIndex === null || spineIndex === undefined) return;
    if (chapterCache.has(spineIndex) || inflightChapters.has(spineIndex)) return;
    fetchChapter(spineIndex).catch(() => {
      // 静默预取失败忽略
    });
  }

  function ensureBlockIndices(contentEl) {
    if (!contentEl) return;
    if (contentEl.querySelector("[data-block-idx]")) return;
    const blocks = contentEl.querySelectorAll("p, h1, h2, h3, h4, h5, h6, blockquote, pre, figure, li, table");
    blocks.forEach((node, idx) => {
      node.setAttribute("data-block-idx", String(idx));
    });
  }

  function renderLogicalPageDividers(contentEl, logicalPages) {
    if (!contentEl) return;
    contentEl.querySelectorAll(".zhipi-page-divider").forEach((node) => node.remove());
    if (!Array.isArray(logicalPages) || logicalPages.length <= 1) return;

    const total = logicalPages.length;
    let inserted = 0;
    for (let i = 1; i < total; i += 1) {
      const page = logicalPages[i];
      if (!page || page.start_block === undefined || page.start_block === null) continue;
      const startBlock = Number(page.start_block);
      if (Number.isNaN(startBlock)) continue;
      const pageIndex = typeof page.page_index === "number" ? page.page_index : i;
      const targetEl = contentEl.querySelector(`[data-block-idx="${startBlock}"]`);
      if (!targetEl || !targetEl.parentNode) continue;

      const divider = document.createElement("div");
      divider.className = "zhipi-page-divider";
      divider.setAttribute("data-logical-page", String(pageIndex));
      divider.setAttribute("data-start-block", String(startBlock));
      divider.setAttribute("aria-hidden", "true");

      const lineLeft = document.createElement("span");
      lineLeft.className = "zhipi-page-divider-line";

      const meta = document.createElement("span");
      meta.className = "zhipi-page-divider-meta";

      const numSpan = document.createElement("span");
      numSpan.className = "zhipi-page-divider-num";
      numSpan.textContent = `第 ${pageIndex + 1} / ${total} 页`;

      const statusSpan = document.createElement("span");
      statusSpan.className = "zhipi-page-divider-status";

      meta.appendChild(numSpan);
      meta.appendChild(statusSpan);

      const lineRight = document.createElement("span");
      lineRight.className = "zhipi-page-divider-line";

      divider.appendChild(lineLeft);
      divider.appendChild(meta);
      divider.appendChild(lineRight);
      targetEl.parentNode.insertBefore(divider, targetEl);
      inserted += 1;
    }

    if (inserted > 0 && prefs.flow !== "paged" && zhipiEnabled) {
      scheduleZhipiRelayout(60);
    }
  }

  function updateLogicalPageDividerStates() {
    const contentEl = document.getElementById("epubContent");
    if (!contentEl) return;
    const dividers = contentEl.querySelectorAll(".zhipi-page-divider");
    if (!dividers.length) return;

    const sameChapter = zhipiChapterState.spineIndex === currentSpineIndex;
    const completedPages = Array.isArray(zhipiChapterState.completedPages) ? zhipiChapterState.completedPages : [];
    const isBusy = Boolean(zhipiChapterState.inProgress || zhipiChapterState.loading);
    const activeIdx = zhipiChapterState.activeChunkIndex;

    dividers.forEach((divider) => {
      const statusEl = divider.querySelector(".zhipi-page-divider-status");
      if (!statusEl) return;
      statusEl.replaceChildren();
      divider.classList.remove("is-annotated", "is-annotating", "is-browsing-action");
      divider.setAttribute("aria-hidden", "true");

      if (!zhipiEnabled || !sameChapter) {
        return;
      }

      const pageIndex = parseInt(divider.getAttribute("data-logical-page") || "-1", 10);
      const startBlock = parseInt(divider.getAttribute("data-start-block") || "0", 10);
      const isAnnotatingThis = Boolean(isBusy && activeIdx === pageIndex);
      const isCovered = Boolean(
        zhipiChapterState.complete ||
          completedPages.includes(pageIndex) ||
          isBlockCoveredByZhipi(startBlock, 0)
      );

      if (isAnnotatingThis) {
        divider.classList.add("is-annotating");
        statusEl.appendChild(el("span", "zhipi-divider-working", "· 点校中"));
      } else if (isCovered) {
        divider.classList.add("is-annotated");
        const dot = document.createElement("span");
        dot.className = "zhipi-divider-dot";
        dot.title = "该页已点校";
        statusEl.appendChild(dot);
      } else if (zhipiNavState.browsingMode && !isBusy) {
        divider.classList.add("is-browsing-action");
        divider.removeAttribute("aria-hidden");
        const actionBtn = document.createElement("button");
        actionBtn.type = "button";
        actionBtn.className = "zhipi-divider-action";
        actionBtn.textContent = "点此页";
        actionBtn.title = `点校第 ${pageIndex + 1} 逻辑页`;
        actionBtn.addEventListener("click", (e) => {
          e.preventDefault();
          e.stopPropagation();
          triggerManualLogicalPageZhipi(startBlock, pageIndex);
        });
        statusEl.appendChild(actionBtn);
      }
    });
  }

  function findAnchorElement(container, anchor) {
    if (!container || !anchor) return null;
    const clean = String(anchor).replace(/^#/, "");
    if (!clean) return null;
    const byId = document.getElementById(clean);
    if (byId && container.contains(byId)) return byId;
    try {
      return container.querySelector(`[id="${CSS.escape(clean)}"], [name="${CSS.escape(clean)}"]`);
    } catch (error) {
      return null;
    }
  }

  function updateHeaderCrumb(chapterTitle) {
    const crumb = document.getElementById("readerCrumb");
    if (!crumb) return;
    crumb.replaceChildren();
    const strong = el("strong", "", `《${bootBook.title || "展卷阅读"}》`);
    crumb.appendChild(strong);
    if (chapterTitle) {
      crumb.appendChild(document.createTextNode(` · ${chapterTitle}`));
    }
  }

  function updateScrollFooterButtons() {
    const prevBtn = document.getElementById("btnScrollPrevChap");
    const nextBtn = document.getElementById("btnScrollNextChap");
    const hasPrev = currentChapterData && currentChapterData.prev_index !== null && currentChapterData.prev_index !== undefined;
    const hasNext = currentChapterData && currentChapterData.next_index !== null && currentChapterData.next_index !== undefined;
    if (prevBtn) prevBtn.disabled = !hasPrev;
    if (nextBtn) nextBtn.disabled = !hasNext;
  }

  function applyBlockHighlight(blockIdx, spineIdx) {
    const contentEl = document.getElementById("epubContent");
    if (!contentEl) return;
    contentEl.querySelectorAll("[data-block-idx].is-highlighted").forEach((node) => {
      node.classList.remove("is-highlighted");
    });
    if (typeof blockIdx !== "number") {
      highlightedBlockIdx = null;
      return;
    }
    const target =
      (typeof spineIdx === "number" &&
        contentEl.querySelector(`[data-spine-idx="${spineIdx}"][data-block-idx="${blockIdx}"]:not(.is-atlas-unit-hidden)`)) ||
      contentEl.querySelector(`[data-block-idx="${blockIdx}"]:not(.is-atlas-unit-hidden)`);
    if (target) {
      target.classList.add("is-highlighted");
      highlightedBlockIdx = blockIdx;
    }
  }

  async function loadAndRenderChapter(spineIndex, options) {
    const opts = options || {};
    const mySeq = ++renderSeq;
    const contentEl = document.getElementById("epubContent");
    const titleEl = document.getElementById("epubChapterTitle");
    const kickerEl = document.getElementById("epubChapterKicker");
    const prevSpineSnapshot = zhipiNavState.initialized ? currentSpineIndex : null;
    const prevCharsSnapshot = zhipiNavState.initialized ? estimateCurrentChapterChars() : 0;

    stopZhipiTimers();
    zhipiReqSeq += 1;
    sketchEngine?.clear();

    if (contentEl && !chapterCache.has(spineIndex)) {
      currentChapterData = null;
      syncHourglassUi();
      contentEl.replaceChildren(el("div", "epub-loading-state", "正在展卷调取篇章…"));
    }

    try {
      const chap = await fetchChapter(spineIndex);
      if (mySeq !== renderSeq) return;

      currentChapterData = chap;
      currentSpineIndex = Number(chap.spine_index);
      if (typeof chap.total_chapters === "number" && chap.total_chapters > 0) {
        totalChapters = chap.total_chapters;
      }
      updateZhipiNavOnChapterEnter(currentSpineIndex, prevSpineSnapshot, prevCharsSnapshot);
      syncHourglassUi();

      const chapTitle = chap.title || `第 ${currentSpineIndex + 1} 章`;
      if (kickerEl) kickerEl.textContent = `第 ${currentSpineIndex + 1} / ${totalChapters} 卷`;
      if (titleEl) titleEl.textContent = chapTitle;
      updateHeaderCrumb(chapTitle);

      if (contentEl) {
        // 仅后端消毒后的 chapter.html 使用 innerHTML
        contentEl.innerHTML = chap.html || '<p data-block-idx="0">（本章暂无正文内容）</p>';
        ensureBlockIndices(contentEl);
        contentEl.querySelectorAll("[data-block-idx]").forEach((node) => {
          node.setAttribute("data-spine-idx", String(currentSpineIndex));
        });
      }

      let atlasRes = { active: false, spines: [currentSpineIndex] };
      if (atlasEngine) {
        atlasRes = await atlasEngine.applyForChapter(currentSpineIndex, chap, {
          targetBlockIdx: typeof opts.targetBlockIdx === "number" ? opts.targetBlockIdx : null,
          toLastUnit: Boolean(opts.toLastUnit || opts.toLastPage),
          targetUnitId: opts.targetUnitId || null,
          highlightBlock: Boolean(opts.highlightBlock)
        });
        if (mySeq !== renderSeq || (atlasRes && atlasRes.aborted)) return;
      }

      if (contentEl && (!atlasRes || !atlasRes.active)) {
        renderLogicalPageDividers(contentEl, chap.logical_pages);
        updateLogicalPageDividerStates();
      }

      updateScrollFooterButtons();
      updateBookmarkIndicators();
      if (document.getElementById("readerDrawer")?.classList.contains("is-open") && activeDrawerTab === "toc") {
        renderDrawerBody();
      }

      const enteredNonPrimaryMergedSpine =
        Boolean(atlasRes && atlasRes.active && atlasRes.mode === "merge_spines") &&
        !opts.fromUnitNav &&
        typeof atlasRes.primarySpine === "number" &&
        currentSpineIndex !== atlasRes.primarySpine &&
        typeof opts.targetBlockIdx !== "number";

      if (prefs.flow === "paged") {
        currentPageIndex = 0;
        window.requestAnimationFrame(() => {
          if (mySeq !== renderSeq) return;
          const nonPrimarySecEl =
            enteredNonPrimaryMergedSpine && contentEl
              ? contentEl.querySelector(`section[data-spine-idx="${currentSpineIndex}"]`)
              : null;
          recalculatePagination({
            targetElement: nonPrimarySecEl,
            targetAnchor: opts.targetAnchor,
            targetBlockIdx: opts.targetBlockIdx,
            targetSpineIdx: currentSpineIndex,
            targetRatio: opts.targetRatio,
            toLastPage: opts.toLastPage,
            animate: false
          });
          if (opts.highlightBlock && typeof opts.targetBlockIdx === "number") {
            applyBlockHighlight(opts.targetBlockIdx, currentSpineIndex);
          }
          updateBottomRail();
          if (opts.saveProgress !== false) {
            progressDirty = true;
            scheduleProgressSave(200);
          }
          syncZhipiNavLandedPosition();
          loadZhipiForActiveSpines(atlasRes && atlasRes.spines ? atlasRes.spines : [currentSpineIndex]);
        });
      } else {
        resetTrackColumns();
        suppressScrollDirtyUntil = Date.now() + 350;
        window.requestAnimationFrame(() => {
          if (mySeq !== renderSeq) return;
          suppressScrollDirtyUntil = Date.now() + 350;
          if (opts.targetAnchor && contentEl) {
            const anchorEl = findAnchorElement(contentEl, opts.targetAnchor);
            if (anchorEl) {
              anchorEl.scrollIntoView({ behavior: "smooth", block: "start" });
            }
          } else if (typeof opts.targetBlockIdx === "number" && contentEl) {
            const blockEl =
              contentEl.querySelector(
                `[data-spine-idx="${currentSpineIndex}"][data-block-idx="${opts.targetBlockIdx}"]:not(.is-atlas-unit-hidden)`
              ) || contentEl.querySelector(`[data-block-idx="${opts.targetBlockIdx}"]:not(.is-atlas-unit-hidden)`);
            if (blockEl) {
              blockEl.scrollIntoView({ behavior: opts.highlightBlock ? "smooth" : "instant", block: "center" });
              if (opts.highlightBlock) {
                applyBlockHighlight(opts.targetBlockIdx, currentSpineIndex);
              }
            } else {
              window.scrollTo({ top: 0, behavior: "instant" });
            }
          } else if (enteredNonPrimaryMergedSpine && contentEl) {
            const secEl = contentEl.querySelector(`section[data-spine-idx="${currentSpineIndex}"]`);
            if (secEl) {
              secEl.scrollIntoView({ behavior: "instant", block: "start" });
            } else {
              window.scrollTo({ top: 0, behavior: "instant" });
            }
          } else if (typeof opts.targetRatio === "number" && opts.targetRatio > 0 && !(atlasRes && atlasRes.active)) {
            const maxScroll = Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
            window.scrollTo({ top: Math.round(maxScroll * opts.targetRatio), behavior: "instant" });
          } else {
            window.scrollTo({ top: 0, behavior: "instant" });
          }
          updateBottomRail();
          if (opts.saveProgress !== false) {
            progressDirty = true;
            scheduleProgressSave(200);
          }
          syncZhipiNavLandedPosition();
          loadZhipiForActiveSpines(atlasRes && atlasRes.spines ? atlasRes.spines : [currentSpineIndex]);
        });
      }

      // 静默预取下一章
      if (chap.next_index !== null && chap.next_index !== undefined) {
        prefetchChapter(chap.next_index);
      }
    } catch (error) {
      if (mySeq !== renderSeq) return;
      currentChapterData = null;
      syncHourglassUi();
      if (contentEl) {
        contentEl.replaceChildren(el("div", "epub-loading-state", error.message || "章节加载失败，请稍后重试"));
      }
      showToast(error.message || "章节加载失败");
    }
  }

  // ============================================================
  // 5. 视口最靠上正文块检测 & 进度计算/保存
  // ============================================================
  function getCurrentTopBlockInfo() {
    const contentEl = document.getElementById("epubContent");
    const chapTitle = (currentChapterData && currentChapterData.title) || "";
    if (!contentEl) {
      return { blockIndex: 0, quote: chapTitle };
    }

    const blocks = Array.from(contentEl.querySelectorAll("[data-block-idx]:not(.is-atlas-unit-hidden)"));
    if (!blocks.length) {
      const raw = (contentEl.textContent || "").replace(/\s+/g, " ").trim();
      const firstImg = contentEl.querySelector("img");
      const imgAlt = firstImg ? (firstImg.alt || "").trim() : "";
      return {
        spineIndex: currentSpineIndex,
        blockIndex: 0,
        quote: raw.slice(0, 60) || (firstImg ? (imgAlt || chapTitle || "插图") : chapTitle)
      };
    }

    const hasReadableContent = (node) => {
      const text = (node.textContent || "").replace(/\s+/g, " ").trim();
      if (text.length > 0) return true;
      return node.tagName === "IMG" || Boolean(node.querySelector("img"));
    };

    let picked = blocks[0];
    if (prefs.flow === "paged" && pageStride > 0) {
      const viewport = document.getElementById("epubPagedViewport");
      const vpRect = viewport ? viewport.getBoundingClientRect() : null;
      if (vpRect) {
        const viewLeft = vpRect.left + 4;
        const viewRight = vpRect.right - 4;
        const inPage = blocks.find((node) => {
          if (!hasReadableContent(node)) return false;
          const rects = typeof node.getClientRects === "function" ? Array.from(node.getClientRects()) : [];
          if (rects.length) {
            return rects.some((r) => r.width > 0 && r.height > 0 && r.right > viewLeft && r.left < viewRight);
          }
          const rect = node.getBoundingClientRect();
          return rect.right > viewLeft && rect.left < viewRight;
        });
        if (inPage) picked = inPage;
      }
    } else {
      const topThreshold = 76;
      const inView = blocks.find((node) => {
        const rect = node.getBoundingClientRect();
        return rect.bottom > topThreshold && hasReadableContent(node);
      });
      if (inView) picked = inView;
    }

    const blockIdx = Math.max(0, parseInt(picked.getAttribute("data-block-idx") || "0", 10) || 0);
    const sAttr = picked.getAttribute("data-spine-idx");
    const pickedSpine =
      sAttr !== null && sAttr !== "" && !Number.isNaN(parseInt(sAttr, 10))
        ? Math.max(0, parseInt(sAttr, 10))
        : currentSpineIndex;
    const cleaned = (picked.textContent || "").replace(/\s+/g, " ").trim();
    const imgEl = picked.tagName === "IMG" ? picked : picked.querySelector("img");
    const imgAlt = imgEl ? (imgEl.alt || "").trim() : "";
    return {
      spineIndex: pickedSpine,
      blockIndex: blockIdx,
      quote: cleaned.slice(0, 60) || (imgEl ? (imgAlt || chapTitle || "插图") : chapTitle)
    };
  }

  function computeChapterRatio() {
    if (prefs.flow === "paged") {
      if (totalPages <= 1) return 1;
      return Math.max(0, Math.min(1, currentPageIndex / (totalPages - 1)));
    }
    const maxScroll = document.documentElement.scrollHeight - window.innerHeight;
    if (maxScroll <= 10) return 1;
    return Math.max(0, Math.min(1, window.scrollY / maxScroll));
  }

  function computeWeightedOverallPercent() {
    if (!currentChapterData) {
      return typeof serverOverallPercent === "number"
        ? Math.max(0, Math.min(100, Math.round(serverOverallPercent)))
        : 0;
    }
    const ratio = computeChapterRatio();
    if (totalChars > 0 && spineCharCounts.length === totalChapters) {
      let completedChars = 0;
      for (let i = 0; i < currentSpineIndex && i < spineCharCounts.length; i++) {
        completedChars += Math.max(0, spineCharCounts[i] || 0);
      }
      completedChars += Math.max(0, spineCharCounts[currentSpineIndex] || 0) * ratio;
      return Math.min(100, Math.max(0, Math.round((completedChars / totalChars) * 100)));
    }
    return Math.min(
      100,
      Math.max(0, Math.round(((currentSpineIndex + ratio) / Math.max(1, totalChapters)) * 100))
    );
  }

  function updateBottomRail(overridePct) {
    const fill = document.getElementById("readerBottomFill");
    if (!fill) return;
    const pct =
      typeof overridePct === "number"
        ? Math.max(0, Math.min(100, Math.round(overridePct)))
        : computeWeightedOverallPercent();
    fill.style.width = `${pct}%`;
  }

  function saveReadingProgress(useKeepalive) {
    if (!bookId || !currentChapterData) return;
    progressDirty = false;
    const info = getCurrentTopBlockInfo();
    const ratio = computeChapterRatio();
    const payload = {
      spine_index: currentSpineIndex,
      block_index: info.blockIndex,
      chapter_ratio: Number(ratio.toFixed(4)),
      chapter_title: currentChapterData.title || ""
    };

    fetch(`/api/study/books/${encodeURIComponent(bookId)}/progress`, {
      method: "POST",
      keepalive: Boolean(useKeepalive),
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": getCsrfToken()
      },
      body: JSON.stringify(payload)
    })
      .then((resp) => {
        if (!resp.ok) {
          throw new Error(`HTTP ${resp.status}`);
        }
        return resp.json().catch(() => null);
      })
      .then((data) => {
        if (!data || data.status !== "success") return;
        const overallPct =
          data.book && typeof data.book.overall_percent === "number"
            ? data.book.overall_percent
            : data.progress && typeof data.progress.overall_percent === "number"
              ? data.progress.overall_percent
              : null;
        if (typeof overallPct === "number") {
          serverOverallPercent = overallPct;
          updateBottomRail(serverOverallPercent);
        }
      })
      .catch(() => {
        // 保存失败时恢复脏标记，待网络恢复或离页时补存
        progressDirty = true;
      });
  }

  function scheduleProgressSave(delayMs) {
    window.clearTimeout(scrollSaveTimer);
    scrollSaveTimer = window.setTimeout(() => {
      saveReadingProgress(false);
    }, delayMs || 1200);
  }

  // ============================================================
  // 6. 朱砂丝带书签 & 左侧抽屉（卷目 / 书签）
  // ============================================================
  function updateBookmarkIndicators() {
    const countEl = document.getElementById("earBmCount");
    if (countEl) {
      countEl.textContent = String(bookmarks.length);
      countEl.hidden = bookmarks.length === 0;
    }

    const isMarkedHere = bookmarks.some((bm) => Number(bm.spine_index) === currentSpineIndex);
    const btn = document.getElementById("sheetBookmarkBtn");
    const tip = document.getElementById("ribbonTooltip");
    if (btn) btn.classList.toggle("is-marked", isMarkedHere);
    if (tip) tip.textContent = isMarkedHere ? "此章已有书签 · 再添一枚" : "添加书签";
  }

  function openBookmarkPopover(customCtx) {
    if (!currentChapterData) {
      showToast("正文尚未就绪，暂不能添加书签");
      return;
    }
    const pop = document.getElementById("bookmarkPopover");
    const preview = document.getElementById("popoverQuotePreview");
    const input = document.getElementById("bookmarkNoteInput");
    if (!pop) return;

    const info = getCurrentTopBlockInfo();
    const chapTitle = (currentChapterData && currentChapterData.title) || "当前章节";
    const hasCustom = customCtx && typeof customCtx === "object" && !("isTrusted" in customCtx);
    const customQuoteRaw = hasCustom
      ? typeof customCtx.quote === "string" && customCtx.quote.trim()
        ? customCtx.quote
        : typeof customCtx.text === "string" && customCtx.text.trim()
        ? customCtx.text
        : ""
      : "";
    const resolvedQuote = customQuoteRaw ? customQuoteRaw.trim().slice(0, 1000) : info.quote;
    const resolvedBlock = hasCustom && typeof customCtx.block_index === "number"
      ? Math.max(0, customCtx.block_index)
      : info.blockIndex;
    const resolvedSpine = hasCustom && typeof customCtx.spine_index === "number"
      ? Math.max(0, customCtx.spine_index)
      : currentSpineIndex;
    const resolvedChapterTitle = hasCustom && typeof customCtx.chapter_title === "string" && customCtx.chapter_title.trim()
      ? customCtx.chapter_title.trim()
      : chapTitle;

    pendingBookmarkContext = {
      spine_index: resolvedSpine,
      block_index: resolvedBlock,
      chapter_title: resolvedChapterTitle,
      quote: resolvedQuote
    };

    if (preview) {
      const q = resolvedQuote
        ? `“${resolvedQuote.slice(0, 120)}${resolvedQuote.length > 120 ? "…" : ""}”`
        : "（当前位置无文本摘句）";
      preview.textContent = `《${resolvedChapterTitle}》 · ${q}`;
    }
    if (input) input.value = "";
    pop.hidden = false;
    if (input) input.focus();
  }

  function closeBookmarkPopover() {
    const pop = document.getElementById("bookmarkPopover");
    if (pop) pop.hidden = true;
    pendingBookmarkContext = null;
  }

  function toggleBookmarkPopover() {
    const pop = document.getElementById("bookmarkPopover");
    if (!pop) return;
    if (pop.hidden) {
      if (!currentChapterData) {
        showToast("正文尚未就绪，暂不能添加书签");
        return;
      }
      openBookmarkPopover();
    } else {
      closeBookmarkPopover();
    }
  }

  async function saveCurrentBookmark() {
    if (!currentChapterData) {
      showToast("正文尚未就绪，暂不能添加书签");
      return;
    }
    if (!bookId || !pendingBookmarkContext) return;
    const note = (document.getElementById("bookmarkNoteInput")?.value || "").trim();
    const saveBtn = document.getElementById("saveBookmarkBtn");
    if (saveBtn) {
      saveBtn.disabled = true;
      saveBtn.textContent = "保存中…";
    }

    try {
      const resp = await fetch(`/api/study/books/${encodeURIComponent(bookId)}/bookmarks`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": getCsrfToken()
        },
        body: JSON.stringify({
          spine_index: pendingBookmarkContext.spine_index,
          block_index: pendingBookmarkContext.block_index,
          chapter_title: pendingBookmarkContext.chapter_title,
          quote: pendingBookmarkContext.quote,
          note
        })
      });
      const payload = await resp.json().catch(() => ({}));
      if (!resp.ok || payload.status !== "success") {
        throw new Error(payload.message || "书签保存失败");
      }

      if (Array.isArray(payload.bookmarks)) {
        bookmarks = payload.bookmarks;
      } else if (payload.bookmark) {
        bookmarks = [payload.bookmark, ...bookmarks];
      }

      closeBookmarkPopover();
      updateBookmarkIndicators();
      atlasEngine?.refreshSavedNotesUi();
      if (document.getElementById("readerDrawer")?.classList.contains("is-open") && activeDrawerTab === "bookmarks") {
        renderDrawerBody();
      }
      showToast("已添加书签");
    } catch (error) {
      showToast(error.message || "保存书签失败，请稍后重试");
    } finally {
      if (saveBtn) {
        saveBtn.disabled = false;
        saveBtn.textContent = "保存书签";
      }
    }
  }

  async function deleteBookmark(bookmarkId) {
    if (!bookId || !bookmarkId) return;
    try {
      const resp = await fetch(
        `/api/study/books/${encodeURIComponent(bookId)}/bookmarks/${encodeURIComponent(String(bookmarkId))}`,
        {
          method: "DELETE",
          headers: {
            "X-CSRF-Token": getCsrfToken()
          }
        }
      );
      const payload = await resp.json().catch(() => ({}));
      if (!resp.ok || payload.status !== "success") {
        throw new Error(payload.message || "取下书签失败");
      }
      if (Array.isArray(payload.bookmarks)) {
        bookmarks = payload.bookmarks;
      } else {
        bookmarks = bookmarks.filter((bm) => String(bm.id) !== String(bookmarkId));
      }
      updateBookmarkIndicators();
      atlasEngine?.refreshSavedNotesUi();
      renderDrawerBody();
      showToast("已取下该枚书签");
    } catch (error) {
      showToast(error.message || "操作失败，请重试");
    }
  }

  function jumpToBookmark(bm) {
    if (!bm) return;
    closeDrawer();
    const targetSpine = Math.max(0, Number(bm.spine_index) || 0);
    const targetBlock = Math.max(0, Number(bm.block_index) || 0);

    const alreadyOnSheet =
      currentChapterData &&
      (targetSpine === currentSpineIndex || Boolean(atlasEngine && atlasEngine.hasMergedSpine(targetSpine)));

    if (alreadyOnSheet) {
      atlasEngine?.syncUnitForBlock(targetBlock, targetSpine);
      progressDirty = true;
      if (prefs.flow === "paged") {
        recalculatePagination({ targetBlockIdx: targetBlock, targetSpineIdx: targetSpine, animate: true });
      } else {
        const contentEl = document.getElementById("epubContent");
        const blockEl =
          contentEl &&
          (contentEl.querySelector(`[data-spine-idx="${targetSpine}"][data-block-idx="${targetBlock}"]:not(.is-atlas-unit-hidden)`) ||
            contentEl.querySelector(`[data-block-idx="${targetBlock}"]:not(.is-atlas-unit-hidden)`));
        if (blockEl) {
          blockEl.scrollIntoView({ behavior: "smooth", block: "center" });
        }
      }
      applyBlockHighlight(targetBlock, targetSpine);
      scheduleZhipiRelayout(80);
      scheduleProgressSave(300);
      scheduleLongChapterZhipiCheck(200);
    } else {
      loadAndRenderChapter(targetSpine, {
        targetBlockIdx: targetBlock,
        highlightBlock: true
      });
    }
    showToast(`已翻至书签处：${bm.chapter_title || "书签位置"}`);
  }

  function renderDrawerBody() {
    const body = document.getElementById("drawerBody");
    if (!body) return;
    body.replaceChildren();

    if (activeDrawerTab === "toc") {
      if (!tocList.length) {
        body.appendChild(el("p", "drawer-empty", "本书暂未解析出目录节点，可通过正文上下章按钮顺序阅读。"));
        return;
      }
      const wrap = el("div", "toc-list");
      let activeItemEl = null;

      tocList.forEach((item, idx) => {
        const itemSpine = typeof item.spine_index === "number" ? item.spine_index : idx;
        const level = Math.max(0, Math.min(4, Number(item.level) || 0));
        const anchor = item.anchor || item.fragment || "";
        const isCurrent = itemSpine === currentSpineIndex;

        const btn = el("button", `toc-item${isCurrent ? " is-current" : ""}`);
        btn.type = "button";
        btn.style.paddingLeft = `${12 + level * 14}px`;

        btn.appendChild(el("span", "toc-item-title", item.title || `第 ${itemSpine + 1} 节`));
        btn.appendChild(el("small", "", String(itemSpine + 1).padStart(2, "0")));

        btn.addEventListener("click", () => {
          closeDrawer();
          if (itemSpine === currentSpineIndex && currentChapterData && anchor) {
            if (prefs.flow === "paged") {
              recalculatePagination({ targetAnchor: anchor, animate: true });
              progressDirty = true;
              scheduleProgressSave(400);
            } else {
              const contentEl = document.getElementById("epubContent");
              const target = findAnchorElement(contentEl, anchor);
              if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
            }
            scheduleLongChapterZhipiCheck(200);
          } else {
            loadAndRenderChapter(itemSpine, { targetAnchor: anchor || null });
          }
        });

        if (isCurrent && !activeItemEl) {
          activeItemEl = btn;
        }
        wrap.appendChild(btn);
      });

      body.appendChild(wrap);
      if (activeItemEl) {
        window.requestAnimationFrame(() => {
          activeItemEl.scrollIntoView({ block: "nearest" });
        });
      }
      return;
    }

    if (activeDrawerTab === "zhipi") {
      renderZhipiDrawerBody(body);
      return;
    }

    if (activeDrawerTab === "atlas") {
      if (atlasEngine) {
        atlasEngine.renderDrawerOverview(body);
      } else {
        body.appendChild(el("p", "drawer-empty", "本书暂未配置全书总纲精读图谱。"));
      }
      return;
    }

    // 书签 tab
    if (!bookmarks.length) {
      body.appendChild(
        el("p", "drawer-empty", "本书尚未添加书签。点击右上角朱砂丝带，或划选正文点书签图标即可添加。")
      );
      return;
    }

    const listWrap = el("div", "bm-list");
    bookmarks.forEach((bm) => {
      const card = el("div", "bm-card");
      card.tabIndex = 0;

      const head = el("div", "bm-card-head");
      head.appendChild(el("span", "bm-card-chapter", bm.chapter_title || `第 ${(Number(bm.spine_index) || 0) + 1} 章`));

      const metaRight = el("span", "bm-card-meta");
      const timeStr = bm.time_label || bm.created_at_label || (bm.created_at ? String(bm.created_at).slice(0, 16).replace("T", " ") : "");
      if (timeStr) {
        metaRight.appendChild(document.createTextNode(timeStr));
      }
      const rmBtn = el("button", "bm-remove-btn", "取下");
      rmBtn.type = "button";
      rmBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        deleteBookmark(bm.id);
      });
      metaRight.appendChild(rmBtn);
      head.appendChild(metaRight);
      card.appendChild(head);

      if (bm.quote) {
        card.appendChild(el("p", "bm-card-quote", `“${bm.quote}”`));
      }
      if (bm.note) {
        card.appendChild(el("p", "bm-card-note", `注：${bm.note}`));
      }

      card.addEventListener("click", () => jumpToBookmark(bm));
      card.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          jumpToBookmark(bm);
        }
      });

      listWrap.appendChild(card);
    });
    body.appendChild(listWrap);
  }

  function switchDrawerTab(tab) {
    activeDrawerTab = tab === "bookmarks" ? "bookmarks" : tab === "zhipi" ? "zhipi" : tab === "atlas" ? "atlas" : "toc";
    document.getElementById("drawerTabToc")?.classList.toggle("is-active", activeDrawerTab === "toc");
    document.getElementById("drawerTabBm")?.classList.toggle("is-active", activeDrawerTab === "bookmarks");
    document.getElementById("drawerTabZhipi")?.classList.toggle("is-active", activeDrawerTab === "zhipi");
    document.getElementById("drawerTabAtlas")?.classList.toggle("is-active", activeDrawerTab === "atlas");
    document.getElementById("earTocBtn")?.classList.toggle("is-active", activeDrawerTab === "toc");
    document.getElementById("earBmBtn")?.classList.toggle("is-active", activeDrawerTab === "bookmarks");
    document.getElementById("earRefBtn")?.classList.toggle("is-active", activeDrawerTab === "zhipi");
    document.getElementById("earAtlasBtn")?.classList.toggle("is-active", activeDrawerTab === "atlas");
    renderDrawerBody();
  }

  function openDrawer(tab) {
    document.getElementById("drawerBackdrop")?.classList.add("is-open");
    const drawer = document.getElementById("readerDrawer");
    if (drawer) {
      drawer.classList.add("is-open");
      drawer.setAttribute("aria-hidden", "false");
    }
    switchDrawerTab(tab || "toc");
  }

  function closeDrawer() {
    document.getElementById("drawerBackdrop")?.classList.remove("is-open");
    const drawer = document.getElementById("readerDrawer");
    if (drawer) {
      drawer.classList.remove("is-open");
      drawer.setAttribute("aria-hidden", "true");
    }
    document.getElementById("earTocBtn")?.classList.remove("is-active");
    document.getElementById("earBmBtn")?.classList.remove("is-active");
    document.getElementById("earRefBtn")?.classList.remove("is-active");
    document.getElementById("earAtlasBtn")?.classList.remove("is-active");
  }

  // ============================================================
  // 6.5 朱批圈点 · 已掌握词库 · 关联对照原著
  // ============================================================
  function loadZhipiEnabled() {
    try {
      const saved = window.localStorage.getItem(ZHIPI_ENABLED_KEY);
      if (saved === "0" || saved === "false") return false;
      if (saved === "1" || saved === "true") return true;
    } catch (e) {
      // ignore storage failure
    }
    return true;
  }

  function saveZhipiEnabled(enabled) {
    try {
      window.localStorage.setItem(ZHIPI_ENABLED_KEY, enabled ? "1" : "0");
    } catch (e) {
      // ignore storage failure
    }
  }

  function stopZhipiTimers() {
    window.clearTimeout(zhipiAutoTimer);
    window.clearTimeout(zhipiPollTimer);
    window.clearTimeout(zhipiContinueTimer);
    zhipiAutoTimer = null;
    zhipiPollTimer = null;
    zhipiContinueTimer = null;
  }

  function makeEmptyZhipiState(spineIndex) {
    return {
      spineIndex,
      cached: false,
      complete: false,
      inProgress: false,
      doneChunks: 0,
      totalChunks: 0,
      coveredRanges: [],
      completedPages: [],
      pageIndex: 0,
      totalPages: 0,
      donePages: 0,
      currentPageCovered: false,
      currentPageRange: null,
      aheadReadyCount: 0,
      activeChunkIndex: null,
      lastError: "",
      marks: [],
      model: "",
      createdAt: "",
      staleRefs: false,
      loading: false,
      fetched: false
    };
  }

  function estimateCurrentChapterChars() {
    const contentEl = document.getElementById("epubContent");
    if (contentEl) {
      const domLen = (contentEl.textContent || "").replace(/\s+/g, "").length;
      if (domLen > 0) return domLen;
    }
    if (
      currentSpineIndex >= 0 &&
      currentSpineIndex < spineCharCounts.length &&
      spineCharCounts[currentSpineIndex] > 0
    ) {
      return spineCharCounts[currentSpineIndex];
    }
    return 0;
  }

  function updateZhipiNavOnChapterEnter(nextSpine, prevSpine, prevChars) {
    const now = Date.now();
    zhipiNavState.recentSwitchTimes = (zhipiNavState.recentSwitchTimes || []).filter((t) => now - t <= 20000);

    if (!zhipiNavState.initialized) {
      zhipiNavState.initialized = true;
      zhipiNavState.browsingMode = false;
      zhipiNavState.mainlineSpine = nextSpine;
      zhipiNavState.mainlineBlock = 0;
      zhipiNavState.lastSpine = nextSpine;
      zhipiNavState.lastSpineEnteredAt = now;
      zhipiNavState.lastSpineChars = 0;
      return;
    }

    if (prevSpine !== null && nextSpine === prevSpine) {
      zhipiNavState.lastSpine = nextSpine;
      zhipiNavState.lastSpineEnteredAt = now;
      zhipiNavState.lastSpineChars = prevChars;
      return;
    }

    const recentCountBefore = zhipiNavState.recentSwitchTimes.length;
    zhipiNavState.recentSwitchTimes.push(now);
    const prevDwellMs = now - (zhipiNavState.lastSpineEnteredAt || 0);

    if (zhipiNavState.mainlineSpine !== null && nextSpine === zhipiNavState.mainlineSpine) {
      zhipiNavState.browsingMode = false;
      zhipiNavState.recentSwitchTimes = [];
    } else if (
      !zhipiNavState.browsingMode &&
      prevSpine !== null &&
      ((prevChars > 0 && prevChars < 800) || prevSpine <= 2) &&
      prevDwellMs < 10000
    ) {
      // 前导短章或前 3 章快速略过寻正文，豁免为主线推进
      zhipiNavState.browsingMode = false;
      zhipiNavState.mainlineSpine = nextSpine;
      zhipiNavState.mainlineBlock = 0;
    } else if (
      !zhipiNavState.browsingMode &&
      prevSpine !== null &&
      nextSpine === prevSpine + 1 &&
      recentCountBefore < 2
    ) {
      zhipiNavState.browsingMode = false;
      zhipiNavState.mainlineSpine = nextSpine;
      zhipiNavState.mainlineBlock = 0;
    } else if (
      prevSpine !== null &&
      (zhipiNavState.browsingMode || Math.abs(nextSpine - prevSpine) >= 2 || recentCountBefore >= 2 || nextSpine !== prevSpine + 1)
    ) {
      zhipiNavState.browsingMode = true;
    }

    zhipiNavState.lastSpine = nextSpine;
    zhipiNavState.lastSpineEnteredAt = now;
    zhipiNavState.lastSpineChars = prevChars;
  }

  function syncZhipiNavLandedPosition() {
    const landedBlock = getCurrentTopBlockInfo().blockIndex;
    zhipiNavState.lastStableBlock = landedBlock;
    zhipiNavState.lastStableScrollY = window.scrollY;
    zhipiNavState.browsingEntryPage = currentPageIndex;
    if (!zhipiNavState.browsingMode && zhipiNavState.mainlineSpine === currentSpineIndex) {
      zhipiNavState.mainlineBlock = landedBlock;
    }
  }

  function exitBrowsingModeToCurrent(anchorBlock) {
    const anchor = typeof anchorBlock === "number" ? anchorBlock : getCurrentTopBlockInfo().blockIndex;
    zhipiNavState.browsingMode = false;
    zhipiNavState.mainlineSpine = currentSpineIndex;
    zhipiNavState.mainlineBlock = anchor;
    zhipiNavState.lastStableBlock = anchor;
    zhipiNavState.lastStableScrollY = window.scrollY;
    zhipiNavState.browsingEntryPage = currentPageIndex;
    zhipiNavState.recentSwitchTimes = [];
  }

  function syncZhipiNavInChapter(anchorBlock) {
    const prevBlock = typeof zhipiNavState.lastStableBlock === "number" ? zhipiNavState.lastStableBlock : 0;
    const blockJump = Math.abs(anchorBlock - prevBlock);

    if (!zhipiNavState.browsingMode) {
      if (blockJump >= 18) {
        zhipiNavState.browsingMode = true;
        zhipiNavState.browsingEntryPage = currentPageIndex;
        zhipiNavState.lastStableScrollY = window.scrollY;
        zhipiNavState.lastStableBlock = anchorBlock;
        updateZhipiToggleUi();
        refreshZhipiDrawerIfOpen();
        return { transitionedToMainline: false };
      }
      zhipiNavState.lastStableBlock = anchorBlock;
      zhipiNavState.lastStableScrollY = window.scrollY;
      if (zhipiNavState.mainlineSpine === currentSpineIndex) {
        zhipiNavState.mainlineBlock = anchorBlock;
      }
      return { transitionedToMainline: false };
    }

    if (blockJump >= 18) {
      // 翻查过程中再次大幅拖拽跳转，刷新翻查锚点并保持翻查态
      zhipiNavState.browsingEntryPage = currentPageIndex;
      zhipiNavState.lastStableScrollY = window.scrollY;
      zhipiNavState.lastStableBlock = anchorBlock;
      return { transitionedToMainline: false };
    }

    const pagedContinue = prefs.flow === "paged" && currentPageIndex > (zhipiNavState.browsingEntryPage || 0);
    const scrollContinue =
      prefs.flow === "scroll" &&
      window.scrollY - (zhipiNavState.lastStableScrollY || 0) > window.innerHeight * 0.9;

    zhipiNavState.lastStableBlock = anchorBlock;
    if (pagedContinue || scrollContinue) {
      exitBrowsingModeToCurrent(anchorBlock);
      updateZhipiToggleUi();
      refreshZhipiDrawerIfOpen();
      return { transitionedToMainline: true };
    }
    return { transitionedToMainline: false };
  }

  function isZhipiBrowsingPromptState() {
    const isBusy = Boolean(zhipiChapterState.loading || zhipiChapterState.inProgress);
    return (
      zhipiEnabled &&
      zhipiNavState.browsingMode &&
      zhipiChapterState.fetched &&
      !zhipiChapterState.currentPageCovered &&
      !isBusy
    );
  }

  function refreshZhipiDrawerIfOpen() {
    if (document.getElementById("readerDrawer")?.classList.contains("is-open") && activeDrawerTab === "zhipi") {
      renderDrawerBody();
    }
  }

  function updateZhipiToggleUi() {
    const btn = document.getElementById("zhipiToggleBtn");
    const label = document.getElementById("zhipiToggleLabel");
    const isLoading = Boolean(zhipiChapterState.loading || zhipiChapterState.inProgress);
    const browsingPrompt = isZhipiBrowsingPromptState();
    const pageTotal = Number(zhipiChapterState.totalPages || zhipiChapterState.totalChunks) || 0;
    const pageDone = Number(zhipiChapterState.donePages || zhipiChapterState.doneChunks) || 0;

    if (btn) {
      btn.classList.toggle("is-active", zhipiEnabled && !browsingPrompt);
      btn.classList.toggle("is-loading", zhipiEnabled && isLoading);
      btn.classList.toggle("is-browsing-prompt", browsingPrompt);
      btn.setAttribute("aria-pressed", zhipiEnabled ? "true" : "false");
      if (!zhipiEnabled) {
        btn.title = "朱批已关闭（点击开启 AI 圈点）";
      } else if (isLoading) {
        btn.title = "正在识文点校当前逻辑页，完成后自动显现圈点";
      } else if (browsingPrompt) {
        btn.title = "临时翻查中，暂未自动点校；点此立即点校当前页，或往下续翻自动恢复";
      } else if (zhipiChapterState.currentPageCovered && pageTotal > 0) {
        const aheadReady = Number(zhipiChapterState.aheadReadyCount) || 0;
        btn.title = `当前第 ${Math.min(pageTotal, (Number(zhipiChapterState.pageIndex) || 0) + 1)}/${pageTotal} 逻辑页已点校（已预备后 ${aheadReady}/2 页），点击隐藏朱批`;
      } else if (pageTotal > 1 && pageDone > 0) {
        btn.title = `本节已点校 ${pageDone}/${pageTotal} 个逻辑页（点击隐藏朱批）`;
      } else {
        btn.title = "朱批已开启（点击隐藏圈点）";
      }
    }
    if (label) {
      if (zhipiEnabled && isLoading) {
        label.textContent = "点校中…";
      } else if (browsingPrompt) {
        label.textContent = "点此页";
      } else {
        label.textContent = "朱批";
      }
    }
    updateLogicalPageDividerStates();
  }

  function scheduleZhipiRelayout(delayMs) {
    window.clearTimeout(zhipiRelayoutTimer);
    zhipiRelayoutTimer = window.setTimeout(() => {
      if (zhipiEnabled && sketchEngine) {
        sketchEngine.relayout();
      }
    }, typeof delayMs === "number" ? delayMs : 45);
  }

  function updateRefEarBadge() {
    const countEl = document.getElementById("earRefCount");
    if (countEl) {
      countEl.textContent = String(zhipiReferenceBooks.length);
      countEl.hidden = zhipiReferenceBooks.length === 0;
    }
  }

  function syncZhipiMetadataFromPayload(data) {
    if (!data || typeof data !== "object") return;
    if (Array.isArray(data.known_terms)) {
      zhipiKnownTerms = data.known_terms.slice();
      sketchEngine?.setKnownTerms(zhipiKnownTerms);
    }
    if (Array.isArray(data.reference_books)) {
      zhipiReferenceBooks = data.reference_books.slice();
      updateRefEarBadge();
    }
  }

  function isBlockCoveredByZhipi(blockIndex, margin) {
    const ranges = Array.isArray(zhipiChapterState.coveredRanges) ? zhipiChapterState.coveredRanges : [];
    if (!ranges.length) return false;
    const pad = typeof margin === "number" ? margin : 0;
    for (let i = 0; i < ranges.length; i++) {
      const r = ranges[i];
      if (!Array.isArray(r) || r.length < 2) continue;
      if (blockIndex >= r[0] && blockIndex <= r[1] - pad) {
        return true;
      }
    }
    return false;
  }

  function isAnchorOutsideCurrentPageRange(anchor) {
    const r = zhipiChapterState.currentPageRange;
    if (!Array.isArray(r) || r.length < 2) return false;
    return anchor < Number(r[0]) || anchor > Number(r[1]);
  }

  function scheduleLongChapterZhipiCheck(delayMs) {
    if (!bookId || !currentChapterData) return;

    window.clearTimeout(zhipiContinueTimer);
    zhipiContinueTimer = window.setTimeout(async () => {
      if (!currentChapterData) return;
      const anchor = getCurrentTopBlockInfo().blockIndex;
      syncZhipiNavInChapter(anchor);

      if (!zhipiEnabled || zhipiChapterState.spineIndex !== currentSpineIndex) return;
      if (!zhipiChapterState.fetched || zhipiChapterState.inProgress || zhipiChapterState.loading) return;

      const covered = isBlockCoveredByZhipi(anchor, 0);
      const movedOutOfCurrentPage = isAnchorOutsideCurrentPageRange(anchor);

      if (zhipiNavState.browsingMode) {
        if (movedOutOfCurrentPage) {
          const mySeq = zhipiReqSeq;
          try {
            const resp = await fetch(
              `/api/study/books/${encodeURIComponent(bookId)}/annotations/${encodeURIComponent(String(currentSpineIndex))}?anchor_block_index=${encodeURIComponent(String(anchor))}&prefetch=0`,
              { headers: { Accept: "application/json" } }
            );
            const data = await resp.json().catch(() => ({}));
            if (mySeq !== zhipiReqSeq || !zhipiEnabled || currentSpineIndex !== zhipiChapterState.spineIndex) return;
            if (resp.ok && data.status === "success") {
              applyZhipiServerPayload(currentSpineIndex, data, { instant: true, incremental: false });
            }
          } catch (e) {
            // 静默忽略翻查探测网络波动
          }
        } else {
          zhipiChapterState.currentPageCovered = covered;
          updateZhipiToggleUi();
          refreshZhipiDrawerIfOpen();
        }
        return;
      }

      if (!covered) {
        requestChapterAnnotations(currentSpineIndex, {
          force: false,
          manual: false,
          maxChunks: 1,
          prefetch: true,
          reqSeq: zhipiReqSeq
        });
        return;
      }

      if (movedOutOfCurrentPage) {
        const mySeq = zhipiReqSeq;
        try {
          const resp = await fetch(
            `/api/study/books/${encodeURIComponent(bookId)}/annotations/${encodeURIComponent(String(currentSpineIndex))}?anchor_block_index=${encodeURIComponent(String(anchor))}&prefetch=1`,
            { headers: { Accept: "application/json" } }
          );
          const data = await resp.json().catch(() => ({}));
          if (mySeq !== zhipiReqSeq || !zhipiEnabled || currentSpineIndex !== zhipiChapterState.spineIndex) return;
          if (resp.ok && data.status === "success") {
            const hadMarksBefore = zhipiChapterState.marks.length > 0;
            applyZhipiServerPayload(currentSpineIndex, data, {
              instant: false,
              incremental: hadMarksBefore
            });
          }
        } catch (e) {
          // 静默忽略滑动刷新网络波动
        }
      }
    }, typeof delayMs === "number" ? delayMs : 750);
  }

  function isSpineOnCurrentSheet(spineIndex) {
    return (
      spineIndex === currentSpineIndex ||
      Boolean(atlasEngine && typeof atlasEngine.hasMergedSpine === "function" && atlasEngine.hasMergedSpine(spineIndex))
    );
  }

  function applyZhipiServerPayload(spineIndex, data, renderOpts) {
    syncZhipiMetadataFromPayload(data);
    const rawMarks = Array.isArray(data.marks) ? data.marks : [];
    const marks = rawMarks.map((m) => (m && m.spine_index !== undefined ? m : Object.assign({}, m, { spine_index: spineIndex })));
    const inProgress = Boolean(data.in_progress);
    const complete = typeof data.complete === "boolean" ? data.complete : Boolean(data.cached);
    const doneChunks = Number(data.done_chunks) || 0;
    const totalChunks = Number(data.total_chunks) || 0;
    const coveredRanges = Array.isArray(data.covered_ranges) ? data.covered_ranges : [];
    const completedPages = Array.isArray(data.completed_pages)
      ? data.completed_pages.map((n) => Number(n)).filter((n) => !Number.isNaN(n))
      : [];
    const pageIndex = Number(data.page_index) || 0;
    const totalPages = Number(data.total_pages !== undefined ? data.total_pages : totalChunks) || 0;
    const donePages = Number(data.done_pages !== undefined ? data.done_pages : doneChunks) || 0;
    const currentPageCovered =
      typeof data.current_page_covered === "boolean" ? data.current_page_covered : complete;
    const currentPageRange =
      Array.isArray(data.current_page_range) && data.current_page_range.length >= 2
        ? [Number(data.current_page_range[0]) || 0, Number(data.current_page_range[1]) || 0]
        : null;
    const aheadReadyCount = Number(data.ahead_ready_count) || 0;
    const activeChunkIndex =
      data.active_chunk_index !== undefined && data.active_chunk_index !== null
        ? Number(data.active_chunk_index)
        : null;
    const lastError = typeof data.last_error === "string" ? data.last_error : "";

    zhipiChapterState = {
      spineIndex,
      cached: Boolean(data.cached || marks.length > 0),
      complete,
      inProgress,
      doneChunks,
      totalChunks,
      coveredRanges,
      completedPages,
      pageIndex,
      totalPages,
      donePages,
      currentPageCovered,
      currentPageRange,
      aheadReadyCount,
      activeChunkIndex,
      lastError,
      marks,
      model: data.model || "",
      createdAt: data.created_at || "",
      staleRefs: Boolean(data.stale_refs),
      loading: inProgress,
      fetched: true
    };

    const combinedMarks = zhipiExtraMergedMarks.length ? marks.concat(zhipiExtraMergedMarks) : marks;
    if (zhipiEnabled && sketchEngine && combinedMarks.length > 0) {
      const ro = renderOpts || {};
      sketchEngine.render(combinedMarks, {
        instant: Boolean(ro.instant),
        incremental: Boolean(ro.incremental)
      });
    }
    updateZhipiToggleUi();
    refreshZhipiDrawerIfOpen();
  }

  function startZhipiPolling(spineIndex, mySeq, options) {
    window.clearTimeout(zhipiPollTimer);
    const opts = options || {};
    const manual = Boolean(opts.manual);
    const force = Boolean(opts.force);
    const forcePrevCreatedAt = String(opts.forcePrevCreatedAt || "");
    const anchorBlock = typeof opts.anchorBlockIndex === "number" ? opts.anchorBlockIndex : getCurrentTopBlockInfo().blockIndex;
    let polls = 0;
    const MAX_POLLS = 180; // 最长约 6.5 分钟

    const tick = async () => {
      if (mySeq !== zhipiReqSeq || !zhipiEnabled || !isSpineOnCurrentSheet(spineIndex)) {
        return;
      }
      polls += 1;
      try {
        const resp = await fetch(
          `/api/study/books/${encodeURIComponent(bookId)}/annotations/${encodeURIComponent(String(spineIndex))}?anchor_block_index=${encodeURIComponent(String(anchorBlock))}&prefetch=0`,
          { headers: { Accept: "application/json" } }
        );
        const data = await resp.json().catch(() => ({}));
        if (mySeq !== zhipiReqSeq || !zhipiEnabled || !isSpineOnCurrentSheet(spineIndex)) return;

        if (!resp.ok || data.status !== "success") {
          throw new Error(data.message || "查询朱批点校进度失败");
        }

        const stillOldForceCache =
          force &&
          Boolean(data.in_progress) &&
          forcePrevCreatedAt &&
          String(data.created_at || "") === forcePrevCreatedAt;

        if (stillOldForceCache) {
          // 重校尚未覆盖磁盘旧缓存前，仅刷新进度状态，不把被重校页的旧批注重画回来
          zhipiChapterState.inProgress = true;
          zhipiChapterState.loading = true;
          zhipiChapterState.doneChunks = Number(data.done_chunks) || 0;
          zhipiChapterState.totalChunks = Number(data.total_chunks) || zhipiChapterState.totalChunks;
          zhipiChapterState.donePages = Number(data.done_pages !== undefined ? data.done_pages : data.done_chunks) || 0;
          zhipiChapterState.totalPages = Number(data.total_pages !== undefined ? data.total_pages : data.total_chunks) || zhipiChapterState.totalPages;
          if (data.active_chunk_index !== undefined && data.active_chunk_index !== null) {
            zhipiChapterState.activeChunkIndex = Number(data.active_chunk_index);
          }
          updateZhipiToggleUi();
          refreshZhipiDrawerIfOpen();
        } else {
          const hadMarksBefore = zhipiChapterState.marks.length > 0;
          applyZhipiServerPayload(spineIndex, data, {
            instant: false,
            incremental: hadMarksBefore
          });
        }

        if (data.in_progress && polls < MAX_POLLS) {
          zhipiPollTimer = window.setTimeout(tick, 2200);
          return;
        }

        // 本批次点校任务已结束
        zhipiChapterState.inProgress = false;
        zhipiChapterState.loading = false;
        updateZhipiToggleUi();
        refreshZhipiDrawerIfOpen();

        const finalMarks = zhipiChapterState.marks;
        const errMsg = zhipiChapterState.lastError;
        if (errMsg && (manual || finalMarks.length === 0)) {
          showToast(errMsg);
        } else if (manual) {
          const pTotal = Number(zhipiChapterState.totalPages || zhipiChapterState.totalChunks) || 1;
          const pIdx = Math.min(pTotal, (Number(zhipiChapterState.pageIndex) || 0) + 1);
          showToast(
            force
              ? `当前第 ${pIdx}/${pTotal} 逻辑页已重新点校`
              : `当前第 ${pIdx}/${pTotal} 逻辑页已完成点校`
          );
        }
      } catch (error) {
        if (mySeq !== zhipiReqSeq || !zhipiEnabled || !isSpineOnCurrentSheet(spineIndex)) return;
        if (polls < 3) {
          zhipiPollTimer = window.setTimeout(tick, 3000);
          return;
        }
        zhipiChapterState.inProgress = false;
        zhipiChapterState.loading = false;
        zhipiChapterState.lastError = (error && error.message) || "朱批点校连接中断，请稍后重试";
        updateZhipiToggleUi();
        refreshZhipiDrawerIfOpen();
        if (manual || zhipiChapterState.marks.length === 0) {
          showToast(zhipiChapterState.lastError);
        }
      }
    };

    zhipiPollTimer = window.setTimeout(tick, 1800);
  }

  async function requestChapterAnnotations(spineIndex, options) {
    if (!bookId) return;
    const opts = options || {};
    const force = Boolean(opts.force);
    const manual = Boolean(opts.manual);
    const scope = opts.scope || (force ? "page" : "chapter");
    const maxChunks = typeof opts.maxChunks === "number" ? opts.maxChunks : 1;
    const wantPrefetch = opts.prefetch !== undefined ? Boolean(opts.prefetch) : !zhipiNavState.browsingMode;
    const mySeq = typeof opts.reqSeq === "number" ? opts.reqSeq : ++zhipiReqSeq;
    const prevCreatedAt = zhipiChapterState.spineIndex === spineIndex ? zhipiChapterState.createdAt : "";

    stopZhipiTimers();
    if (force) {
      if (scope === "page" && Array.isArray(zhipiChapterState.currentPageRange) && zhipiChapterState.currentPageRange.length >= 2) {
        const r0 = Number(zhipiChapterState.currentPageRange[0]);
        const r1 = Number(zhipiChapterState.currentPageRange[1]);
        const keptMarks = zhipiChapterState.marks.filter((m) => {
          const bIdx = Number(m && m.block_index);
          return Number.isNaN(bIdx) || bIdx < r0 || bIdx > r1;
        });
        zhipiChapterState.marks = keptMarks;
        zhipiChapterState.currentPageCovered = false;
        if (keptMarks.length > 0 && zhipiEnabled && sketchEngine) {
          sketchEngine.render(keptMarks, { instant: true });
        } else {
          sketchEngine?.clear();
        }
      } else {
        sketchEngine?.clear();
        zhipiChapterState.marks = [];
        zhipiChapterState.coveredRanges = [];
        zhipiChapterState.complete = false;
        zhipiChapterState.doneChunks = 0;
        zhipiChapterState.currentPageCovered = false;
      }
    }
    zhipiChapterState.loading = true;
    zhipiChapterState.inProgress = true;
    zhipiChapterState.lastError = "";
    if (typeof opts.activeChunkIndex === "number" && !Number.isNaN(opts.activeChunkIndex)) {
      zhipiChapterState.activeChunkIndex = opts.activeChunkIndex;
    } else if (zhipiChapterState.activeChunkIndex === null && typeof zhipiChapterState.pageIndex === "number") {
      zhipiChapterState.activeChunkIndex = zhipiChapterState.pageIndex;
    }
    updateZhipiToggleUi();
    refreshZhipiDrawerIfOpen();

    const anchorInfo = getCurrentTopBlockInfo();
    const anchorBlockIndex =
      typeof opts.anchorBlockIndex === "number" && !Number.isNaN(opts.anchorBlockIndex)
        ? opts.anchorBlockIndex
        : typeof anchorInfo.blockIndex === "number"
          ? anchorInfo.blockIndex
          : 0;

    try {
      const postBody = {
        force,
        async: true,
        anchor_block_index: anchorBlockIndex,
        max_chunks: maxChunks,
        prefetch: wantPrefetch
      };
      if (force) {
        postBody.scope = scope;
      }

      const resp = await fetch(
        `/api/study/books/${encodeURIComponent(bookId)}/annotations/${encodeURIComponent(String(spineIndex))}`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": getCsrfToken()
          },
          body: JSON.stringify(postBody)
        }
      );
      const data = await resp.json().catch(() => ({}));
      if (mySeq !== zhipiReqSeq || !isSpineOnCurrentSheet(spineIndex)) return;

      if (resp.status === 202 || data.status === "accepted" || data.in_progress) {
        if (force) {
          syncZhipiMetadataFromPayload(data);
          zhipiChapterState.inProgress = true;
          zhipiChapterState.loading = true;
          zhipiChapterState.doneChunks = Number(data.done_chunks) || zhipiChapterState.doneChunks;
          zhipiChapterState.totalChunks = Number(data.total_chunks) || zhipiChapterState.totalChunks;
          zhipiChapterState.donePages =
            Number(data.done_pages !== undefined ? data.done_pages : data.done_chunks) || zhipiChapterState.donePages;
          zhipiChapterState.totalPages =
            Number(data.total_pages !== undefined ? data.total_pages : data.total_chunks) || zhipiChapterState.totalPages;
          if (Array.isArray(data.completed_pages)) {
            zhipiChapterState.completedPages = data.completed_pages
              .map((n) => Number(n))
              .filter((n) => !Number.isNaN(n));
          }
          if (data.active_chunk_index !== undefined && data.active_chunk_index !== null) {
            zhipiChapterState.activeChunkIndex = Number(data.active_chunk_index);
          }
          updateZhipiToggleUi();
          refreshZhipiDrawerIfOpen();
        } else {
          const hadMarksBefore = zhipiChapterState.marks.length > 0;
          applyZhipiServerPayload(spineIndex, Object.assign({}, data, { in_progress: true }), {
            instant: true,
            incremental: hadMarksBefore
          });
        }
        startZhipiPolling(spineIndex, mySeq, {
          manual,
          force,
          forcePrevCreatedAt: force ? prevCreatedAt : "",
          anchorBlockIndex
        });
        return;
      }

      if (!resp.ok || data.status !== "success") {
        throw new Error(data.message || "朱批点校服务暂未就绪，请稍后再试");
      }

      applyZhipiServerPayload(spineIndex, data, {
        instant: false,
        incremental: zhipiChapterState.marks.length > 0
      });
      if (manual) {
        const pTotal = Number(zhipiChapterState.totalPages || zhipiChapterState.totalChunks) || 1;
        const pIdx = Math.min(pTotal, (Number(zhipiChapterState.pageIndex) || 0) + 1);
        showToast(
          force
            ? `当前第 ${pIdx}/${pTotal} 逻辑页已重新点校`
            : `当前第 ${pIdx}/${pTotal} 逻辑页已完成点校`
        );
      }
    } catch (error) {
      if (mySeq !== zhipiReqSeq || !isSpineOnCurrentSheet(spineIndex)) return;
      zhipiChapterState.loading = false;
      zhipiChapterState.inProgress = false;
      zhipiChapterState.lastError = (error && error.message) || "朱批点校服务暂未就绪，请稍后再试";
      updateZhipiToggleUi();
      refreshZhipiDrawerIfOpen();
      if (manual || zhipiChapterState.marks.length === 0) {
        showToast(zhipiChapterState.lastError);
      }
    }
  }

  async function loadZhipiForActiveSpines(activeSpines) {
    const spines = Array.isArray(activeSpines) && activeSpines.length ? activeSpines : [currentSpineIndex];
    zhipiExtraMergedMarks = [];

    if (spines.length <= 1) {
      return loadZhipiForChapter(spines[0]);
    }

    // 多卷合并模式（海德格尔原本 merge_spines）：挑选首个正文实质卷作为主点校卷，并并行拉取其余合并卷已有缓存朱批
    const contentEl = document.getElementById("epubContent");
    let primaryProseSpine = spines[0];
    if (contentEl) {
      for (let i = 0; i < spines.length; i++) {
        const sec = contentEl.querySelector(`section[data-spine-idx="${spines[i]}"]`);
        const txtLen = sec ? (sec.textContent || "").replace(/\s+/g, "").length : 0;
        if (txtLen > 80) {
          primaryProseSpine = spines[i];
          break;
        }
      }
    }

    const siblingSpines = spines.filter((s) => s !== primaryProseSpine);
    if (zhipiEnabled && bookId && siblingSpines.length) {
      try {
        const siblingPayloads = await Promise.all(
          siblingSpines.map((sp) =>
            fetch(
              `/api/study/books/${encodeURIComponent(bookId)}/annotations/${encodeURIComponent(String(sp))}?anchor_block_index=0&prefetch=0`,
              { headers: { Accept: "application/json" } }
            )
              .then((r) => (r.ok ? r.json() : null))
              .catch(() => null)
          )
        );
        const collected = [];
        siblingPayloads.forEach((p, idx) => {
          const sp = siblingSpines[idx];
          if (p && p.status === "success" && Array.isArray(p.marks)) {
            p.marks.forEach((m) => {
              if (m) collected.push(Object.assign({}, m, { spine_index: sp }));
            });
          }
        });
        zhipiExtraMergedMarks = collected;
      } catch (_e) {
        zhipiExtraMergedMarks = [];
      }
    }

    return loadZhipiForChapter(primaryProseSpine);
  }

  async function loadZhipiForChapter(spineIndex) {
    stopZhipiTimers();
    const mySeq = ++zhipiReqSeq;
    if (!(atlasEngine && atlasEngine.hasMergedSpine(spineIndex) && zhipiExtraMergedMarks.length)) {
      zhipiExtraMergedMarks = [];
    }
    zhipiChapterState = makeEmptyZhipiState(spineIndex);
    updateZhipiToggleUi();
    sketchEngine?.clear();

    if (!zhipiEnabled || !bookId) {
      refreshZhipiDrawerIfOpen();
      return;
    }

    const topInfo = getCurrentTopBlockInfo();
    const anchor = topInfo.spineIndex === spineIndex ? topInfo.blockIndex : 0;
    const prefetchParam = zhipiNavState.browsingMode ? 0 : 1;

    try {
      const resp = await fetch(
        `/api/study/books/${encodeURIComponent(bookId)}/annotations/${encodeURIComponent(String(spineIndex))}?anchor_block_index=${encodeURIComponent(String(anchor))}&prefetch=${prefetchParam}`,
        { headers: { Accept: "application/json" } }
      );
      const data = await resp.json().catch(() => ({}));
      if (mySeq !== zhipiReqSeq || !zhipiEnabled || !isSpineOnCurrentSheet(spineIndex)) return;
      if (!resp.ok || data.status !== "success") return;

      applyZhipiServerPayload(spineIndex, data, { instant: true, incremental: false });

      // 场景 1：已有任务正在运行 -> 接回进度轮询，绝不重复发 POST
      if (data.in_progress) {
        startZhipiPolling(spineIndex, mySeq, { manual: false, force: false, anchorBlockIndex: anchor });
        return;
      }

      // 场景 2：当前逻辑页已点校覆盖 -> 秒开完成（顺读态后端已顺手滑动预取后 2 页）
      if (zhipiChapterState.currentPageCovered) {
        return;
      }

      // 场景 3：临时翻查状态下当前页未点校 -> 绝不自动发 POST 或预取，提示“点此页”
      if (zhipiNavState.browsingMode) {
        updateZhipiToggleUi();
        refreshZhipiDrawerIfOpen();
        return;
      }

      // 场景 4：主线顺读状态下当前逻辑页未点校 -> 驻留 2200ms 后自动点校当前 1 个逻辑页 + 预取后 2 页
      zhipiAutoTimer = window.setTimeout(() => {
        if (mySeq !== zhipiReqSeq || !zhipiEnabled || !isSpineOnCurrentSheet(spineIndex)) return;
        const latestInfo = getCurrentTopBlockInfo();
        const latestAnchor = latestInfo.spineIndex === spineIndex ? latestInfo.blockIndex : 0;
        if (isBlockCoveredByZhipi(latestAnchor, 0)) return;
        requestChapterAnnotations(spineIndex, {
          force: false,
          manual: false,
          maxChunks: 1,
          prefetch: true,
          anchorBlockIndex: latestAnchor,
          reqSeq: mySeq
        });
      }, 2200);
    } catch (error) {
      // 静默处理网络偶发波动，不阻断正文阅读
    } finally {
      if (mySeq === zhipiReqSeq) {
        refreshZhipiDrawerIfOpen();
      }
    }
  }

  async function addKnownTerm(rawTerm) {
    if (!bookId) return;
    const coreTerm = window.StudySketchEngine
      ? window.StudySketchEngine.extractCoreTerm(rawTerm)
      : String(rawTerm || "").trim();
    if (!coreTerm) return;

    const targetKey = window.StudySketchEngine
      ? window.StudySketchEngine.normalizeTermKey(coreTerm)
      : coreTerm.toLowerCase();
    const prevTerms = zhipiKnownTerms.slice();
    const alreadyExists = prevTerms.some((t) =>
      window.StudySketchEngine
        ? window.StudySketchEngine.normalizeTermKey(t) === targetKey
        : String(t).trim().toLowerCase() === targetKey
    );

    if (!alreadyExists) {
      zhipiKnownTerms = prevTerms.concat([coreTerm]);
      sketchEngine?.setKnownTerms(zhipiKnownTerms);
      if (document.getElementById("readerDrawer")?.classList.contains("is-open") && activeDrawerTab === "zhipi") {
        renderDrawerBody();
      }
    }

    try {
      const resp = await fetch(`/api/study/books/${encodeURIComponent(bookId)}/known-terms`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": getCsrfToken()
        },
        body: JSON.stringify({ term: coreTerm })
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || data.status !== "success") {
        throw new Error(data.message || "加入已掌握词库失败");
      }
      if (Array.isArray(data.known_terms)) {
        zhipiKnownTerms = data.known_terms.slice();
        sketchEngine?.setKnownTerms(zhipiKnownTerms);
      }
      if (document.getElementById("readerDrawer")?.classList.contains("is-open") && activeDrawerTab === "zhipi") {
        renderDrawerBody();
      }
      showToast(`已将「${coreTerm}」加入已掌握词库`, {
        actionLabel: "撤回",
        duration: 3500,
        onAction: () => removeKnownTerm(coreTerm, { undo: true })
      });
    } catch (error) {
      zhipiKnownTerms = prevTerms;
      sketchEngine?.setKnownTerms(prevTerms);
      if (document.getElementById("readerDrawer")?.classList.contains("is-open") && activeDrawerTab === "zhipi") {
        renderDrawerBody();
      }
      showToast((error && error.message) || "操作失败，请稍后重试");
    }
  }

  async function removeKnownTerm(term, options) {
    if (!bookId || !term) return;
    const opts = options || {};
    const targetKey = window.StudySketchEngine
      ? window.StudySketchEngine.normalizeTermKey(term)
      : String(term).trim().toLowerCase();
    const prevTerms = zhipiKnownTerms.slice();

    zhipiKnownTerms = prevTerms.filter((t) =>
      window.StudySketchEngine
        ? window.StudySketchEngine.normalizeTermKey(t) !== targetKey
        : String(t).trim().toLowerCase() !== targetKey
    );
    sketchEngine?.setKnownTerms(zhipiKnownTerms);
    if (document.getElementById("readerDrawer")?.classList.contains("is-open") && activeDrawerTab === "zhipi") {
      renderDrawerBody();
    }

    try {
      const resp = await fetch(`/api/study/books/${encodeURIComponent(bookId)}/known-terms`, {
        method: "DELETE",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": getCsrfToken()
        },
        body: JSON.stringify({ term })
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || data.status !== "success") {
        throw new Error(data.message || "移出已掌握词库失败");
      }
      if (Array.isArray(data.known_terms)) {
        zhipiKnownTerms = data.known_terms.slice();
        sketchEngine?.setKnownTerms(zhipiKnownTerms);
      }
      if (document.getElementById("readerDrawer")?.classList.contains("is-open") && activeDrawerTab === "zhipi") {
        renderDrawerBody();
      }
      showToast(opts.undo ? `已撤回，恢复「${term}」的朱批显示` : `已将「${term}」移出已掌握词库`);
    } catch (error) {
      zhipiKnownTerms = prevTerms;
      sketchEngine?.setKnownTerms(prevTerms);
      if (document.getElementById("readerDrawer")?.classList.contains("is-open") && activeDrawerTab === "zhipi") {
        renderDrawerBody();
      }
      showToast((error && error.message) || "移出失败，请稍后重试");
    }
  }

  function handleMarkKnownFromPopover(mark) {
    if (!mark) return;
    const raw = mark.term || mark.quote || "";
    addKnownTerm(raw);
  }

  function handleAskCompanionFromPopover(mark) {
    if (!mark) return;
    markUserActivity();
    const quoteText = String(mark.quote || "").trim().slice(0, 1500);
    const markSpine =
      typeof mark.spine_index === "number" && !Number.isNaN(mark.spine_index) ? mark.spine_index : currentSpineIndex;
    const chapTitle = ((currentChapterData && currentChapterData.title) || `第 ${markSpine + 1} 节`).slice(0, 120);

    if (quoteText) {
      const exists = pendingQuotes.some(
        (q) => q && q.text === quoteText && Number(q.spine_index) === markSpine
      );
      if (!exists) {
        if (pendingQuotes.length >= MAX_PENDING_QUOTES) {
          showToast(`单次最多引用 ${MAX_PENDING_QUOTES} 条原文片段`);
        } else {
          pendingQuotes.push({
            text: quoteText,
            spine_index: markSpine,
            block_index: Math.max(0, Number(mark.block_index) || 0),
            chapter_title: chapTitle
          });
          renderPendingQuotes();
        }
      }
    }

    setCompanionOpen(true);
    const input = document.getElementById("companionInput");
    if (input) {
      if (!input.value.trim()) {
        const label = mark.term || mark.quote || "此处";
        input.value = `关于「${label}」，我想再深聊一下：`;
        autoResizeCompanionInput();
      }
      window.setTimeout(() => {
        input.focus();
        const len = input.value.length;
        if (typeof input.setSelectionRange === "function") {
          input.setSelectionRange(len, len);
        }
      }, 80);
    }
  }

  function triggerManualLogicalPageZhipi(startBlock, pageIndex) {
    if (!currentChapterData) return;
    const anchor =
      typeof startBlock === "number" && !Number.isNaN(startBlock)
        ? startBlock
        : getCurrentTopBlockInfo().blockIndex;
    markUserActivity();
    if (!zhipiEnabled) {
      zhipiEnabled = true;
      saveZhipiEnabled(true);
      sketchEngine?.setVisible(true);
    }
    exitBrowsingModeToCurrent(anchor);
    if (typeof pageIndex === "number" && !Number.isNaN(pageIndex)) {
      zhipiChapterState.activeChunkIndex = pageIndex;
    }
    updateZhipiToggleUi();
    refreshZhipiDrawerIfOpen();
    const seq = ++zhipiReqSeq;
    requestChapterAnnotations(currentSpineIndex, {
      force: false,
      scope: "page",
      maxChunks: 1,
      prefetch: true,
      manual: true,
      anchorBlockIndex: anchor,
      activeChunkIndex: typeof pageIndex === "number" && !Number.isNaN(pageIndex) ? pageIndex : undefined,
      reqSeq: seq
    });
  }

  function triggerManualCurrentPageZhipi() {
    if (!currentChapterData) return;
    markUserActivity();
    if (!zhipiEnabled) {
      zhipiEnabled = true;
      saveZhipiEnabled(true);
      sketchEngine?.setVisible(true);
    }
    const anchor = getCurrentTopBlockInfo().blockIndex;
    exitBrowsingModeToCurrent(anchor);
    updateZhipiToggleUi();
    refreshZhipiDrawerIfOpen();
    const seq = ++zhipiReqSeq;
    requestChapterAnnotations(currentSpineIndex, {
      force: false,
      scope: "page",
      maxChunks: 1,
      prefetch: true,
      manual: true,
      reqSeq: seq
    });
  }

  function handleZhipiToggleBtnClick() {
    if (isZhipiBrowsingPromptState()) {
      triggerManualCurrentPageZhipi();
      return;
    }
    toggleZhipiEnabled();
  }

  function toggleZhipiEnabled() {
    markUserActivity();
    zhipiEnabled = !zhipiEnabled;
    saveZhipiEnabled(zhipiEnabled);

    if (!zhipiEnabled) {
      stopZhipiTimers();
      zhipiReqSeq += 1;
      zhipiChapterState.loading = false;
      zhipiChapterState.inProgress = false;
      sketchEngine?.setVisible(false);
      updateZhipiToggleUi();
      refreshZhipiDrawerIfOpen();
      showToast("已隐藏朱批，恢复纯净纸页");
      return;
    }

    sketchEngine?.setVisible(true);
    updateZhipiToggleUi();
    if (zhipiChapterState.spineIndex === currentSpineIndex && zhipiChapterState.currentPageCovered && zhipiChapterState.marks.length > 0) {
      const combined = zhipiExtraMergedMarks.length
        ? zhipiChapterState.marks.concat(zhipiExtraMergedMarks)
        : zhipiChapterState.marks;
      sketchEngine?.render(combined, { instant: true });
    } else if (currentChapterData) {
      loadZhipiForActiveSpines(atlasEngine ? atlasEngine.getActiveSpines() : [currentSpineIndex]);
    }
    showToast("已开启书页朱批");
  }

  async function saveReferenceBookIds(nextIds) {
    if (!bookId || zhipiRefSaving) return;

    const normalizedIds = Array.from(
      new Set(
        (Array.isArray(nextIds) ? nextIds : [])
          .map((id) => String(id).trim())
          .filter((id) => id && id !== String(bookId))
      )
    ).slice(0, 2);

    zhipiRefSaving = true;
    const picker = document.getElementById("zhipiRefPicker");
    if (picker) {
      picker.classList.add("is-saving");
      picker.querySelectorAll('input[type="checkbox"]').forEach((input) => {
        input.disabled = true;
      });
    }

    try {
      const resp = await fetch(`/api/study/books/${encodeURIComponent(bookId)}`, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": getCsrfToken()
        },
        body: JSON.stringify({ reference_book_ids: normalizedIds })
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || data.status !== "success" || !data.book) {
        throw new Error(data.message || "保存参考书失败，请稍后重试");
      }

      const updatedBook = data.book;
      zhipiReferenceBooks = Array.isArray(updatedBook.reference_books)
        ? updatedBook.reference_books.slice()
        : [];
      bootBook.reference_book_ids = Array.isArray(updatedBook.reference_book_ids)
        ? updatedBook.reference_book_ids.slice()
        : normalizedIds;
      bootBook.reference_books = zhipiReferenceBooks.slice();
      updateRefEarBadge();
      zhipiChapterState.staleRefs = true;
      showToast(
        zhipiReferenceBooks.length
          ? "参考书已更新，可重新生成当前页批注以加入原著对照"
          : "已取消参考书关联"
      );
    } catch (error) {
      showToast((error && error.message) || "保存参考书失败，请稍后重试");
    } finally {
      zhipiRefSaving = false;
      refreshZhipiDrawerIfOpen();
    }
  }

  function renderZhipiDrawerBody(body) {
    const wrap = el("div", "zhipi-drawer-panel");

    // 1. 参考书（最多 2 本）
    const selectedRefIds = zhipiReferenceBooks.length
      ? zhipiReferenceBooks.map((rb) => String(rb.id))
      : Array.isArray(bootBook.reference_book_ids)
      ? bootBook.reference_book_ids.map(String)
      : [];
    const selectedSet = new Set(selectedRefIds);

    const secRefs = el("section", "zhipi-drawer-sec");
    const refsHead = el("div", "zhipi-drawer-sec-head");
    refsHead.appendChild(el("h3", "zhipi-drawer-title", "参考书（最多 2 本）"));
    refsHead.appendChild(el("span", "zhipi-drawer-count", `${selectedRefIds.length}/2`));
    secRefs.appendChild(refsHead);
    secRefs.appendChild(
      el("p", "zhipi-drawer-meta", "勾选书房里的原著或资料书后，书页批注与侧边问答会自动对照原文。")
    );

    if (shelfBooks.length > 0) {
      const picker = el("div", `zhipi-ref-picker${zhipiRefSaving ? " is-saving" : ""}`);
      picker.id = "zhipiRefPicker";
      shelfBooks.forEach((sb) => {
        const sbId = String(sb.id);
        const isChecked = selectedSet.has(sbId);
        const item = el("label", `zhipi-ref-check-item${isChecked ? " is-checked" : ""}`);

        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.value = sbId;
        cb.checked = isChecked;
        cb.disabled = zhipiRefSaving;
        cb.addEventListener("change", () => {
          if (zhipiRefSaving) {
            cb.checked = isChecked;
            return;
          }
          const currentIds = zhipiReferenceBooks.length
            ? zhipiReferenceBooks.map((rb) => String(rb.id))
            : Array.isArray(bootBook.reference_book_ids)
            ? bootBook.reference_book_ids.map(String)
            : [];
          if (cb.checked) {
            if (currentIds.length >= 2 && !currentIds.includes(sbId)) {
              cb.checked = false;
              showToast("最多选 2 本参考书");
              return;
            }
            item.classList.add("is-checked");
            const nextIds = currentIds.includes(sbId) ? currentIds : currentIds.concat(sbId);
            saveReferenceBookIds(nextIds);
          } else {
            item.classList.remove("is-checked");
            const nextIds = currentIds.filter((id) => id !== sbId);
            saveReferenceBookIds(nextIds);
          }
        });

        const info = el("span", "zhipi-ref-check-info");
        info.appendChild(el("span", "zhipi-ref-book-name", `《${sb.title || "未命名书卷"}》`));
        if (sb.author) {
          info.appendChild(el("span", "zhipi-ref-book-author", sb.author));
        }

        item.appendChild(cb);
        item.appendChild(info);
        picker.appendChild(item);
      });
      secRefs.appendChild(picker);
    } else {
      secRefs.appendChild(
        el("p", "zhipi-drawer-empty", "书房里暂无其他书。先上传参考书 EPUB 后，即可在这里直接勾选。")
      );
      const uploadLink = el("a", "btn-ink-ghost zhipi-upload-ref-link", "去书房上传");
      uploadLink.href = "/study";
      secRefs.appendChild(uploadLink);
    }
    wrap.appendChild(secRefs);

    // 2. 当前页批注
    const secStatus = el("section", "zhipi-drawer-sec");
    const statusHead = el("div", "zhipi-drawer-sec-head");
    statusHead.appendChild(el("h3", "zhipi-drawer-title", "当前页批注"));
    const switchBtn = el(
      "button",
      `zhipi-drawer-switch${zhipiEnabled ? " is-on" : ""}`,
      zhipiEnabled ? "关闭批注" : "开启批注"
    );
    switchBtn.type = "button";
    switchBtn.id = "zhipiDrawerToggleBtn";
    switchBtn.addEventListener("click", () => {
      toggleZhipiEnabled();
      refreshZhipiDrawerIfOpen();
    });
    statusHead.appendChild(switchBtn);
    secStatus.appendChild(statusHead);

    const stats = sketchEngine ? sketchEngine.getStats() : { total: zhipiChapterState.marks.length, visible: zhipiChapterState.marks.length, filtered: 0 };
    const isBusy = Boolean(zhipiChapterState.loading || zhipiChapterState.inProgress);
    const totalPagesCount = Number(zhipiChapterState.totalPages || zhipiChapterState.totalChunks) || 0;
    const pageDisplayIdx = totalPagesCount > 0
      ? Math.min(totalPagesCount, (Number(zhipiChapterState.pageIndex) || 0) + 1)
      : 1;
    const aheadReady = Math.max(0, Math.min(2, Number(zhipiChapterState.aheadReadyCount) || 0));

    let statusDesc = "尚未生成当前页批注";
    if (!zhipiEnabled) {
      statusDesc = "当前已关闭书页批注";
    } else if (isBusy) {
      statusDesc = "正在生成当前页批注…";
    } else if (zhipiNavState.browsingMode && !zhipiChapterState.currentPageCovered) {
      statusDesc = "翻查模式，当前页未自动批注";
    } else if (zhipiChapterState.currentPageCovered) {
      statusDesc = totalPagesCount > 0
        ? `第 ${pageDisplayIdx} / ${totalPagesCount} 页已批注 · 已预备后 ${aheadReady} 页`
        : `当前页已批注 · 已预备后 ${aheadReady} 页`;
    }
    secStatus.appendChild(el("p", "zhipi-drawer-meta", statusDesc));

    if (zhipiEnabled && zhipiChapterState.currentPageCovered) {
      const markSummary = stats.filtered > 0
        ? `本页已显示 ${stats.visible} 条批注（已忽略 ${stats.filtered} 个词），向后翻页会自动预备后 2 页。`
        : `本页已显示 ${stats.visible} 条批注，向后翻页会自动预备后 2 页。`;
      secStatus.appendChild(el("p", "zhipi-drawer-empty", markSummary));
    } else if (zhipiEnabled && zhipiNavState.browsingMode && !zhipiChapterState.currentPageCovered) {
      secStatus.appendChild(
        el("p", "zhipi-drawer-empty", "已暂停自动批注以节省额度；点下方按钮或继续往下阅读会自动恢复。")
      );
    }

    if (zhipiChapterState.lastError) {
      secStatus.appendChild(
        el("p", "zhipi-drawer-stale", `上次生成未完成：${zhipiChapterState.lastError}`)
      );
    }

    if (zhipiChapterState.staleRefs) {
      secStatus.appendChild(
        el("p", "zhipi-drawer-stale", "参考书已变更，可重新生成当前页批注以加入原文对照")
      );
    }

    const needInitialAnnotate = !zhipiChapterState.currentPageCovered;
    const actionLabel = isBusy
      ? "生成中…"
      : (needInitialAnnotate ? "生成当前页批注" : "重新生成当前页批注");
    const reBtn = el("button", "btn-ink-ghost zhipi-reannotate-btn", actionLabel);
    reBtn.type = "button";
    reBtn.id = "zhipiReannotateBtn";
    reBtn.disabled = isBusy || !currentChapterData;
    reBtn.addEventListener("click", () => {
      if (!currentChapterData) return;
      markUserActivity();
      if (!zhipiEnabled) {
        zhipiEnabled = true;
        saveZhipiEnabled(true);
        sketchEngine?.setVisible(true);
      }
      const anchor = getCurrentTopBlockInfo().blockIndex;
      exitBrowsingModeToCurrent(anchor);
      updateZhipiToggleUi();
      const seq = ++zhipiReqSeq;
      requestChapterAnnotations(currentSpineIndex, {
        force: !needInitialAnnotate,
        scope: "page",
        maxChunks: 1,
        prefetch: true,
        manual: true,
        reqSeq: seq
      });
    });
    secStatus.appendChild(reBtn);
    wrap.appendChild(secStatus);

    // 3. 已忽略词
    const secKnown = el("section", "zhipi-drawer-sec");
    const knownHead = el("div", "zhipi-drawer-sec-head");
    knownHead.appendChild(el("h3", "zhipi-drawer-title", "已忽略词"));
    knownHead.appendChild(el("span", "zhipi-drawer-count", `${zhipiKnownTerms.length} 词`));
    secKnown.appendChild(knownHead);

    if (!zhipiKnownTerms.length) {
      secKnown.appendChild(
        el("p", "zhipi-drawer-empty", "暂无已忽略词。点开书页批注后点「已掌握 · 不再提示」即可加入。")
      );
    } else {
      const chipWrap = el("div", "zhipi-known-chips");
      zhipiKnownTerms.forEach((term) => {
        const chip = el("span", "zhipi-known-chip");
        chip.appendChild(el("span", "zhipi-known-text", term));
        const delBtn = el("button", "zhipi-known-del", "×");
        delBtn.type = "button";
        delBtn.title = `恢复「${term}」的批注显示`;
        delBtn.setAttribute("aria-label", `移出已忽略词「${term}」`);
        delBtn.addEventListener("click", () => removeKnownTerm(term, { undo: false }));
        chip.appendChild(delBtn);
        chipWrap.appendChild(chip);
      });
      secKnown.appendChild(chipWrap);
    }
    wrap.appendChild(secKnown);

    body.appendChild(wrap);
  }

  // ============================================================
  // 7. 黄铜沙漏 · 防挂机阅读计时器 & 案几工具收放
  // ============================================================
  const DESK_TOOLS_COLLAPSED_KEY = "study_desk_tools_collapsed_v1";
  let deskToolsCollapsed = true;

  function loadDeskToolsCollapsed() {
    try {
      const saved = window.localStorage.getItem(DESK_TOOLS_COLLAPSED_KEY);
      if (saved === "0") return false;
      if (saved === "1") return true;
    } catch (error) {
      // ignore storage failure
    }
    return true;
  }

  function updateDeskToolsToggleHint() {
    const toggleBtn = document.getElementById("deskToolsToggleBtn");
    if (!toggleBtn) return;
    const clockText = document.getElementById("sessionClock")?.textContent || "00:00";
    const stateText = document.getElementById("hourglassState")?.textContent || "细沙流转";
    if (deskToolsCollapsed) {
      toggleBtn.title = `展开案几工具（纸墨排版 · ${stateText} ${clockText}）`;
      toggleBtn.setAttribute("aria-label", `展开案几工具，当前${stateText} ${clockText}`);
    } else {
      toggleBtn.title = "收起纸墨排版与沙漏";
      toggleBtn.setAttribute("aria-label", "收起纸墨排版与沙漏");
    }
  }

  function setDeskToolsCollapsed(collapsed, persist = true) {
    deskToolsCollapsed = Boolean(collapsed);
    const wrap = document.getElementById("readerDeskTools");
    const tray = document.getElementById("deskToolsTray");
    const toggleBtn = document.getElementById("deskToolsToggleBtn");
    const typoBox = document.getElementById("typographyBox");

    if (wrap) wrap.classList.toggle("is-collapsed", deskToolsCollapsed);
    if (tray) {
      tray.setAttribute("aria-hidden", deskToolsCollapsed ? "true" : "false");
      if ("inert" in tray) tray.inert = deskToolsCollapsed;
    }
    if (toggleBtn) {
      toggleBtn.setAttribute("aria-expanded", deskToolsCollapsed ? "false" : "true");
    }
    if (deskToolsCollapsed && typoBox) {
      typoBox.hidden = true;
    }
    updateDeskToolsToggleHint();

    if (persist) {
      try {
        window.localStorage.setItem(DESK_TOOLS_COLLAPSED_KEY, deskToolsCollapsed ? "1" : "0");
      } catch (error) {
        // ignore storage failure
      }
    }
  }

  function renderClockDisplay() {
    const clockEl = document.getElementById("sessionClock");
    if (!clockEl) return;
    const h = Math.floor(sessionSeconds / 3600);
    const m = Math.floor((sessionSeconds % 3600) / 60);
    const s = sessionSeconds % 60;
    clockEl.textContent =
      h > 0
        ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`
        : `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
    updateDeskToolsToggleHint();
  }

  function syncHourglassUi() {
    const pill = document.getElementById("hourglassPill");
    const toggleBtn = document.getElementById("deskToolsToggleBtn");
    const stateEl = document.getElementById("hourglassState");
    const hasContent = currentChapterData !== null;
    const paused = !hasContent || manualPaused || idlePaused || document.visibilityState !== "visible";
    if (pill) pill.classList.toggle("is-paused", paused);
    if (toggleBtn) toggleBtn.classList.toggle("is-paused", paused);
    if (stateEl) {
      stateEl.textContent = !hasContent
        ? "等待展卷"
        : manualPaused || idlePaused
        ? "静置暂歇"
        : "细沙流转";
    }
    updateDeskToolsToggleHint();
  }

  function flushReadingTime(useKeepalive) {
    if (!bookId || unsentSeconds <= 0) return;
    if (isReportingTime && !useKeepalive) return;

    const delta = Math.min(MAX_REPORT_SLICE_SEC, unsentSeconds);
    unsentSeconds -= delta;
    isReportingTime = true;

    fetch(`/api/study/books/${encodeURIComponent(bookId)}/reading-time`, {
      method: "POST",
      keepalive: Boolean(useKeepalive),
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": getCsrfToken()
      },
      body: JSON.stringify({ delta_seconds: delta })
    })
      .then((resp) => {
        if (!resp.ok) throw new Error("report failed");
        return resp.json().catch(() => ({}));
      })
      .catch(() => {
        // 失败回滚待下次上报
        unsentSeconds += delta;
      })
      .finally(() => {
        isReportingTime = false;
      });
  }

  function markUserActivity() {
    lastActivityAt = Date.now();
    if (idlePaused) {
      idlePaused = false;
      syncHourglassUi();
    }
  }

  function startHourglassClock() {
    if (clockInterval) window.clearInterval(clockInterval);
    clockInterval = window.setInterval(() => {
      if (document.visibilityState !== "visible" || currentChapterData === null) {
        syncHourglassUi();
        return;
      }
      if (manualPaused) {
        syncHourglassUi();
        return;
      }
      if (Date.now() - lastActivityAt >= IDLE_TIMEOUT_MS) {
        if (!idlePaused) {
          idlePaused = true;
          syncHourglassUi();
          if (unsentSeconds > 0) flushReadingTime(false);
        }
        return;
      }

      if (idlePaused) {
        idlePaused = false;
        syncHourglassUi();
      }

      sessionSeconds += 1;
      unsentSeconds += 1;
      renderClockDisplay();

      if (unsentSeconds >= REPORT_INTERVAL_SEC) {
        flushReadingTime(false);
      }
    }, 1000);
  }

  // ============================================================
  // 7.5 方案 B「同纸边批」哲学伴读 & 划词极简引用浮标
  // ============================================================
  const MAX_PENDING_QUOTES = 6;
  const COMPANION_WIDTH_KEY = "study_companion_width_v1";
  const COMPANION_MIN_W = 320;
  const COMPANION_MAX_W = 540;
  let companionWidth = 390;
  let companionOpen = false;
  let companionLoaded = false;
  let companionBusy = false;
  let companionMessages = [];
  let companionSessionActive = false;
  let companionUpstreamOffline = false;
  let pendingQuotes = [];
  let lastSelectionContext = null;
  let selectionDebounceTimer = null;
  let companionPollTimer = null;
  let companionSlowHintTimer = null;
  let companionEventSource = null;
  let companionStreamingArticle = null;
  let companionPollSeq = 0;
  let companionLoadSeq = 0;
  let companionComposing = false;

  function loadCompanionWidth() {
    try {
      const saved = parseInt(window.localStorage.getItem(COMPANION_WIDTH_KEY) || "", 10);
      if (!Number.isNaN(saved) && saved >= COMPANION_MIN_W && saved <= COMPANION_MAX_W) {
        return saved;
      }
    } catch (e) {
      // ignore
    }
    return 390;
  }

  function saveCompanionWidth(px) {
    try {
      window.localStorage.setItem(COMPANION_WIDTH_KEY, String(Math.round(px)));
    } catch (e) {
      // ignore
    }
  }

  function isMobileCompanionViewport() {
    return Boolean(window.matchMedia && window.matchMedia("(max-width: 640px)").matches);
  }

  function isFoldSplitViewport() {
    return Boolean(window.matchMedia && window.matchMedia("(min-width: 641px) and (max-width: 1040px)").matches);
  }

  let lastCompanionVvHeight = 0;
  let foldRelayoutTimer = null;

  function syncCompanionVisualViewport() {
    const appEl = document.getElementById("studyReaderApp");
    if (!appEl) return;

    const isNarrow = isMobileCompanionViewport() || isFoldSplitViewport();
    if (!companionOpen || !isNarrow) {
      appEl.style.removeProperty("--companion-vp-top");
      appEl.style.removeProperty("--companion-vp-height");
      lastCompanionVvHeight = 0;
      return;
    }

    const topbarEl = document.querySelector(".reader-topbar");
    const topbarRect = topbarEl ? topbarEl.getBoundingClientRect() : null;
    const headerHeight = topbarRect && topbarRect.height > 0 ? Math.round(topbarRect.height) : 54;

    const vv = window.visualViewport;
    const layoutH = window.innerHeight || document.documentElement.clientHeight || 720;
    const vvTop = vv && typeof vv.offsetTop === "number" ? Math.max(0, Math.round(vv.offsetTop)) : 0;
    const vvHeight = vv && typeof vv.height === "number" ? Math.max(180, Math.round(vv.height)) : layoutH;

    const headerBottom = topbarRect ? Math.max(0, Math.round(topbarRect.bottom)) : headerHeight;
    const panelTop = Math.max(vvTop, headerBottom || headerHeight);
    const panelHeight = Math.max(160, vvTop + vvHeight - panelTop);

    appEl.style.setProperty("--companion-vp-top", `${panelTop}px`);
    appEl.style.setProperty("--companion-vp-height", `${panelHeight}px`);

    const inputEl = document.getElementById("companionInput");
    const isInputFocused = Boolean(inputEl && document.activeElement === inputEl);
    const shrunkByDelta = lastCompanionVvHeight > 0 && lastCompanionVvHeight - vvHeight > 80;
    const shrunkVsLayout = layoutH - vvHeight > 100;
    if (isInputFocused && (shrunkByDelta || shrunkVsLayout)) {
      const msgList = document.getElementById("companionMessages");
      if (msgList) {
        window.requestAnimationFrame(() => {
          msgList.scrollTo({ top: msgList.scrollHeight, behavior: "smooth" });
        });
      }
    }
    lastCompanionVvHeight = vvHeight;
  }

  function syncCompanionMobileLock() {
    if (!document.body) return;
    document.body.classList.toggle("is-companion-mobile-lock", Boolean(companionOpen && isMobileCompanionViewport()));
  }

  // 方案 B：正文定宽锁死零重排，仅当右侧余量不足时平滑左移纸页与左侧耳签避让抽屉
  function updateCompanionLayoutShift() {
    const appEl = document.getElementById("studyReaderApp");
    if (!appEl) return;

    const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
    const clampedDrawerW = Math.max(COMPANION_MIN_W, Math.min(COMPANION_MAX_W, Math.round(companionWidth), Math.floor(vw * 0.48)));
    appEl.style.setProperty("--companion-width", `${clampedDrawerW}px`);

    if (!companionOpen || isMobileCompanionViewport() || isFoldSplitViewport()) {
      appEl.style.setProperty("--companion-shift-x", "0px");
      return;
    }

    const sheetWrap = document.querySelector(".reader-sheet-wrap");
    const sheetW = sheetWrap ? sheetWrap.offsetWidth : Math.min(vw, prefs.width + 128);
    const rightGap = (vw - sheetW) / 2;
    const neededRight = clampedDrawerW + 20;
    let shiftX = 0;
    if (rightGap < neededRight) {
      const desiredShift = neededRight - rightGap;
      // 保留左侧竖排耳签（36px）+ 安全边距不顶出视口左边缘
      const maxLeftShift = Math.max(0, rightGap - 48);
      shiftX = Math.min(desiredShift, maxLeftShift);
    }
    appEl.style.setProperty("--companion-shift-x", shiftX >= 1 ? `${-Math.round(shiftX)}px` : "0px");
  }

  function escapeHtml(text) {
    return String(text || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatInlineMarkdownSafe(escapedText) {
    let out = escapedText;
    out = out.replace(/`([^`\n]+)`/g, "<code>$1</code>");
    out = out.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
    out = out.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
    return out;
  }

  function renderCompanionBodyHtml(text, options) {
    const opts = options || {};
    const showCursor = Boolean(opts.streaming);
    const cursorHtml = showCursor ? '<span class="companion-stream-cursor" aria-hidden="true"></span>' : "";
    const raw = String(text || "").replace(/\r\n/g, "\n").trim();
    if (!raw) {
      return `<p>${cursorHtml}</p>`;
    }

    const lines = raw.split("\n");
    const blocks = [];
    let quoteLines = [];
    let paraLines = [];

    const flushPara = () => {
      if (!paraLines.length) return;
      blocks.push({ type: "p", lines: paraLines });
      paraLines = [];
    };
    const flushQuote = () => {
      if (!quoteLines.length) return;
      blocks.push({ type: "quote", lines: quoteLines });
      quoteLines = [];
    };

    for (let i = 0; i < lines.length; i++) {
      const line = lines[i].trim();
      if (!line) {
        flushPara();
        flushQuote();
        continue;
      }
      if (line.startsWith(">")) {
        flushPara();
        quoteLines.push(line.replace(/^>\s?/, ""));
      } else {
        flushQuote();
        paraLines.push(line);
      }
    }
    flushPara();
    flushQuote();

    if (!blocks.length) {
      return `<p>${formatInlineMarkdownSafe(escapeHtml(raw))}${cursorHtml}</p>`;
    }

    return blocks
      .map((blk, idx) => {
        const isLast = idx === blocks.length - 1;
        const suffix = isLast ? cursorHtml : "";
        const joined = blk.lines.map((l) => formatInlineMarkdownSafe(escapeHtml(l))).join("<br>");
        if (blk.type === "quote") {
          return `<blockquote>${joined}${suffix}</blockquote>`;
        }
        return `<p>${joined}${suffix}</p>`;
      })
      .join("");
  }

  function formatCompanionTime(rawTs) {
    if (!rawTs) return "";
    const str = String(rawTs).trim();
    if (!str) return "";
    if (/^\d{2}:\d{2}$/.test(str)) return str;
    const d = new Date(str);
    if (!Number.isNaN(d.getTime())) {
      const pad = (n) => String(n).padStart(2, "0");
      const now = new Date();
      const sameDay =
        d.getFullYear() === now.getFullYear() &&
        d.getMonth() === now.getMonth() &&
        d.getDate() === now.getDate();
      const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
      return sameDay ? hm : `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}`;
    }
    return str.length > 16 ? str.slice(0, 16) : str;
  }

  function autoResizeCompanionInput() {
    const input = document.getElementById("companionInput");
    if (!input) return;
    const maxH = 180;
    input.style.height = "auto";
    const sh = input.scrollHeight;
    if (sh > maxH) {
      input.style.height = `${maxH}px`;
      input.style.overflowY = "auto";
    } else {
      input.style.height = `${Math.max(26, sh)}px`;
      input.style.overflowY = "hidden";
    }
  }

  function resetCompanionInputHeight() {
    const input = document.getElementById("companionInput");
    if (!input) return;
    input.style.height = "26px";
    input.style.overflowY = "hidden";
  }

  function clearCompanionPolling() {
    companionPollSeq += 1;
    if (companionPollTimer) {
      window.clearTimeout(companionPollTimer);
      companionPollTimer = null;
    }
    if (companionSlowHintTimer) {
      window.clearTimeout(companionSlowHintTimer);
      companionSlowHintTimer = null;
    }
    if (companionEventSource) {
      try {
        companionEventSource.close();
      } catch (e) {
        // ignore
      }
      companionEventSource = null;
    }
  }

  function updateCompanionSessionSub() {
    const subEl = document.getElementById("companionSessionSub");
    const textEl = document.getElementById("companionSessionText");
    if (!subEl || !textEl) return;
    subEl.classList.toggle("is-offline", companionUpstreamOffline);
    if (companionUpstreamOffline) {
      textEl.textContent = "伴读服务暂未连接，请稍后重试";
    } else if (companionSessionActive || companionMessages.length > 0) {
      textEl.textContent = "本书会话进行中";
    } else {
      textEl.textContent = "本书独立会话 · 首轮自动锚定书目与文本";
    }
  }

  function setCompanionBusy(busy) {
    companionBusy = Boolean(busy);
    const sendBtn = document.getElementById("companionSendBtn");
    const toggleBtn = document.getElementById("companionToggleBtn");
    if (sendBtn) {
      sendBtn.disabled = companionBusy;
      sendBtn.textContent = companionBusy ? "推演中…" : "落笔发送";
    }
    if (toggleBtn) {
      toggleBtn.classList.toggle("is-thinking", companionBusy);
    }
  }

  function renderPendingQuotes() {
    const container = document.getElementById("companionPendingQuotes");
    if (!container) return;
    container.replaceChildren();
    pendingQuotes.forEach((q, idx) => {
      const chip = el("div", "companion-pending-chip");
      const textSpan = el("span", "companion-pending-text", `“${q.text}”`);
      const delBtn = el("button", "companion-pending-del", "×");
      delBtn.type = "button";
      delBtn.setAttribute("aria-label", "移除此条引用");
      delBtn.addEventListener("click", () => {
        pendingQuotes.splice(idx, 1);
        renderPendingQuotes();
      });
      chip.appendChild(textSpan);
      chip.appendChild(delBtn);
      container.appendChild(chip);
    });
  }

  function buildPendingCompanionMessage(state) {
    const s = state || {};
    const liveText = typeof s.liveText === "string" ? s.liveText : "";
    const thoughtSummary = typeof s.thoughtSummary === "string" ? s.thoughtSummary.trim() : "";
    const fallbackText = s.fallbackText || "正在顺着书页脉络推演……";
    const hasLiveText = liveText.trim().length > 0;
    return {
      role: "assistant",
      content: hasLiveText ? liveText : fallbackText,
      thoughtSummary,
      stage: s.stage || (hasLiveText ? "streaming" : thoughtSummary ? "thinking" : "connecting"),
      streaming: hasLiveText,
      timestamp: "",
      pending: true
    };
  }

  function buildCompanionArticleHtml(msg, isUser, msgIndex) {
    const isPending = Boolean(msg.pending);
    const isStreaming = Boolean(msg.streaming);
    const thoughtSummary = String(msg.thoughtSummary || msg.thought_summary || "").trim();
    const rawContent = msg.content ?? msg.text ?? msg.message ?? "";
    const timeStr = formatCompanionTime(msg.timestamp || msg.created_at || msg.time);

    const authorHtml = isUser
      ? '<span class="companion-msg-author">你</span>'
      : '<span class="companion-msg-author"><span class="companion-author-dot" aria-hidden="true"></span><span>伴读</span></span>';
    const timeHtml = timeStr ? `<time>${escapeHtml(timeStr)}</time>` : "";

    let quotesHtml = "";
    if (isUser && Array.isArray(msg.quotes) && msg.quotes.length > 0) {
      quotesHtml = msg.quotes
        .map((q) => {
          if (!q || !q.text) return "";
          const spineIdx = Math.max(0, Number(q.spine_index) || 0);
          const blockIdx = Math.max(0, Number(q.block_index) || 0);
          const chapTitle = String(q.chapter_title || `第 ${spineIdx + 1} 节`);
          const preview = String(q.text).trim();
          return (
            `<div class="companion-quote-ref" role="button" tabindex="0"` +
            ` data-spine-index="${spineIdx}"` +
            ` data-block-index="${blockIdx}"` +
            ` data-chapter-title="${escapeHtml(chapTitle)}"` +
            ` title="点击跳回原书对应段落">` +
            `<span class="companion-quote-ref-cap">${escapeHtml(chapTitle)} · 点击回定位 ↗</span>` +
            `「${escapeHtml(preview)}」` +
            `</div>`
          );
        })
        .join("");
    }

    let thoughtHtml = "";
    if (!isUser && thoughtSummary) {
      const settled = !isPending || isStreaming;
      thoughtHtml =
        `<div class="companion-thought-summary${settled ? " is-settled" : ""}" role="status">` +
        `<span class="companion-thought-dot" aria-hidden="true"></span>` +
        `<span>${escapeHtml(thoughtSummary)}</span>` +
        `</div>`;
    }

    const showBody = !isPending || isStreaming || !thoughtSummary;
    const bodyHtml = showBody
      ? `<div class="companion-msg-body">${renderCompanionBodyHtml(rawContent, { streaming: isStreaming })}</div>`
      : "";

    const actionsHtml =
      !isUser && !isPending && typeof msgIndex === "number" && String(rawContent).trim()
        ? `<div class="companion-msg-actions"><button class="companion-save-bm-btn" type="button" data-save-bm-idx="${msgIndex}">存入书签</button></div>`
        : "";

    return (
      `<div class="companion-msg-meta">${authorHtml}${timeHtml}</div>` +
      quotesHtml +
      thoughtHtml +
      bodyHtml +
      actionsHtml
    );
  }

  function isCompanionScrollNearBottom() {
    const box = document.getElementById("companionMessages");
    if (!box) return true;
    const ch = Number(box.clientHeight || 0);
    if (!ch) return true;
    return box.scrollHeight - box.scrollTop - ch <= 72;
  }

  function renderCompanionMessages(extraMessages) {
    const listEl = document.getElementById("companionMessages");
    const emptyHint = document.getElementById("companionEmptyHint");
    if (!listEl) return;

    companionStreamingArticle = null;
    Array.from(listEl.querySelectorAll(".companion-msg, .companion-offline-note")).forEach((node) => node.remove());

    const extras = Array.isArray(extraMessages) ? extraMessages : [];
    const list = companionMessages.concat(extras);

    if (!list.length) {
      if (emptyHint) emptyHint.hidden = false;
      if (companionUpstreamOffline) {
        const note = el("p", "companion-offline-note", "书房伴读服务暂未就绪，可先继续阅读，稍后再展开重试。");
        listEl.appendChild(note);
      }
      return;
    }

    if (emptyHint) emptyHint.hidden = true;

    list.forEach((msg, idx) => {
      if (!msg || typeof msg !== "object") return;
      const rawRole = String(msg.role || "assistant").toLowerCase();
      const isUser = rawRole === "user" || rawRole === "master";
      const isPending = Boolean(msg.pending);
      const isStreaming = Boolean(msg.streaming);
      const msgIndex = idx < companionMessages.length ? idx : null;

      const article = document.createElement("article");
      article.className = `companion-msg ${isUser ? "is-user" : "is-assistant"}${isPending ? " is-pending" : ""}${isStreaming ? " is-streaming" : ""}`;
      article.innerHTML = buildCompanionArticleHtml(msg, isUser, msgIndex);
      listEl.appendChild(article);
      if (isPending && !isUser) {
        companionStreamingArticle = article;
      }
    });

    listEl.scrollTop = listEl.scrollHeight;
  }

  function upsertPendingCompanionArticle(pendingState) {
    const listEl = document.getElementById("companionMessages");
    if (!listEl) return;
    const pendingMsg = buildPendingCompanionMessage(pendingState);
    const shouldScroll = isCompanionScrollNearBottom();
    const targetClass = `companion-msg is-assistant is-pending${pendingMsg.streaming ? " is-streaming" : ""}`;

    if (!companionStreamingArticle || !listEl.contains(companionStreamingArticle)) {
      renderCompanionMessages([pendingMsg]);
      return;
    }

    companionStreamingArticle.className = targetClass;
    companionStreamingArticle.innerHTML = buildCompanionArticleHtml(pendingMsg, false, null);
    if (shouldScroll) {
      listEl.scrollTop = listEl.scrollHeight;
    }
  }

  function extractCompanionMessages(data) {
    if (!data || typeof data !== "object") return [];
    if (Array.isArray(data.messages)) return data.messages.slice();
    if (data.thread && Array.isArray(data.thread.messages)) return data.thread.messages.slice();
    return [];
  }

  async function fetchCompanionThread(jobId, warmup) {
    const params = new URLSearchParams();
    if (jobId) params.set("job_id", jobId);
    if (warmup) params.set("warmup", "1");
    const qs = params.toString();
    const url = `/api/study/books/${encodeURIComponent(bookId)}/companion/thread${qs ? `?${qs}` : ""}`;
    const resp = await fetch(url, { headers: { Accept: "application/json" } });
    const data = await resp.json().catch(() => null);
    if (!resp.ok || !data) {
      throw new Error((data && data.message) || "加载伴读记录失败");
    }
    return data;
  }

  async function loadCompanionThread(options) {
    if (!bookId) return;
    const opts = options || {};
    const mySeq = ++companionLoadSeq;
    clearCompanionPolling();

    try {
      const data = await fetchCompanionThread("", Boolean(opts.warmup));
      if (mySeq !== companionLoadSeq) return;
      companionLoaded = true;
      companionMessages = extractCompanionMessages(data);
      companionSessionActive = Boolean(data.session_active || data.session_id || companionMessages.length);
      companionUpstreamOffline = Boolean(data.upstream_offline);
      updateCompanionSessionSub();

      if (data.pending === true && data.job_id) {
        const pendingText = "正在顺着书页脉络推演……";
        const initialLiveText = typeof data.live_text === "string" ? data.live_text : "";
        const initialThought = typeof data.live_thought_summary === "string" ? data.live_thought_summary : "";
        const initialStage = typeof data.live_stage === "string" ? data.live_stage : "connecting";
        setCompanionBusy(true);
        renderCompanionMessages([
          buildPendingCompanionMessage({
            liveText: initialLiveText,
            thoughtSummary: initialThought,
            stage: initialStage,
            fallbackText: pendingText
          })
        ]);
        subscribeCompanionJob({
          jobId: data.job_id,
          streamToken: data.stream_token || "",
          prevMessages: companionMessages.slice(),
          draftText: "",
          draftQuotes: [],
          fromLoadThread: true,
          pendingText,
          slowPendingText: "正在对照章节脉络细细斟酌，请稍候片刻……",
          initialLiveText,
          initialThought,
          initialStage
        });
        return;
      }

      setCompanionBusy(false);
      renderCompanionMessages();
    } catch (error) {
      if (mySeq !== companionLoadSeq) return;
      companionUpstreamOffline = true;
      updateCompanionSessionSub();
      renderCompanionMessages();
    }
  }

  function subscribeCompanionJob(opts) {
    const {
      jobId = "",
      streamToken = "",
      prevMessages = [],
      draftText = "",
      draftQuotes = [],
      fromLoadThread = false,
      pendingText = "正在顺着书页脉络推演……",
      slowPendingText = "正在对照章节脉络细细斟酌，请稍候片刻……",
      initialLiveText = "",
      initialThought = "",
      initialStage = "connecting"
    } = opts || {};

    if (!streamToken || !jobId || typeof window.EventSource !== "function") {
      pollCompanionUntilDone({
        jobId,
        prevMessages,
        draftText,
        draftQuotes,
        fromLoadThread,
        pendingText,
        slowPendingText,
        initialLiveText,
        initialThought,
        initialStage
      });
      return;
    }

    clearCompanionPolling();
    const subSeq = companionPollSeq;
    const startedAt = Date.now();
    let liveText = initialLiveText;
    let thoughtSummary = initialThought;
    let stage = initialStage;
    let slowHintApplied = false;
    let settled = false;

    const isActive = () => !settled && companionPollSeq === subSeq;

    const renderLive = () => {
      upsertPendingCompanionArticle({
        liveText,
        thoughtSummary,
        stage,
        fallbackText: slowHintApplied ? slowPendingText : pendingText
      });
    };

    const finishSuccess = (serverMsgs, sessionActiveFlag) => {
      if (!isActive()) return;
      settled = true;
      clearCompanionPolling();
      if (Array.isArray(serverMsgs)) {
        companionMessages = serverMsgs.slice();
      }
      if (typeof sessionActiveFlag === "boolean") {
        companionSessionActive = sessionActiveFlag;
      } else {
        companionSessionActive = companionMessages.length > 0;
      }
      companionUpstreamOffline = false;
      updateCompanionSessionSub();
      renderCompanionMessages();
      setCompanionBusy(false);
    };

    const finishFailure = (errMsg, serverMsgs) => {
      if (!isActive()) return;
      settled = true;
      clearCompanionPolling();
      if (fromLoadThread && Array.isArray(serverMsgs)) {
        companionMessages = serverMsgs;
      } else {
        companionMessages = prevMessages.slice();
        const input = document.getElementById("companionInput");
        if (input && draftText) {
          input.value = draftText;
          autoResizeCompanionInput();
          input.focus();
        }
        if (Array.isArray(draftQuotes) && draftQuotes.length) {
          pendingQuotes = draftQuotes.slice();
          renderPendingQuotes();
        }
      }
      renderCompanionMessages();
      showToast(errMsg || "书房伴读服务暂未就绪，请稍后再试");
      setCompanionBusy(false);
    };

    const fallbackToPolling = () => {
      if (!isActive()) return;
      settled = true;
      pollCompanionUntilDone({
        jobId,
        prevMessages,
        draftText,
        draftQuotes,
        fromLoadThread,
        pendingText,
        slowPendingText,
        initialLiveText: liveText,
        initialThought: thoughtSummary,
        initialStage: stage,
        startedAtOverride: startedAt
      });
    };

    companionSlowHintTimer = window.setTimeout(() => {
      if (!isActive()) return;
      if (!liveText && !thoughtSummary) {
        slowHintApplied = true;
        renderLive();
      }
    }, 18000);

    const streamUrl =
      `/api/study/companion/stream?book_id=${encodeURIComponent(bookId)}` +
      `&job_id=${encodeURIComponent(jobId)}` +
      `&token=${encodeURIComponent(streamToken)}`;

    let es = null;
    try {
      es = new window.EventSource(streamUrl);
    } catch (e) {
      fallbackToPolling();
      return;
    }
    companionEventSource = es;

    const parseEvtData = (ev) => {
      if (!ev || typeof ev.data !== "string" || !ev.data) return null;
      try {
        return JSON.parse(ev.data);
      } catch (e) {
        return null;
      }
    };

    const handleStateLike = (ev) => {
      if (!isActive()) return;
      const payload = parseEvtData(ev);
      if (!payload) return;
      if (typeof payload.live_text === "string") liveText = payload.live_text;
      else if (typeof payload.text === "string") liveText = payload.text;
      if (typeof payload.thought_summary === "string") thoughtSummary = payload.thought_summary;
      if (typeof payload.stage === "string") stage = payload.stage;
      renderLive();
    };

    es.addEventListener("snapshot", handleStateLike);
    es.addEventListener("state", handleStateLike);
    es.addEventListener("stage", handleStateLike);

    es.addEventListener("thought", (ev) => {
      if (!isActive()) return;
      const payload = parseEvtData(ev);
      if (!payload) return;
      if (typeof payload.thought_summary === "string") thoughtSummary = payload.thought_summary;
      if (typeof payload.stage === "string") stage = payload.stage;
      renderLive();
    });

    es.addEventListener("delta", (ev) => {
      if (!isActive()) return;
      const payload = parseEvtData(ev);
      if (!payload) return;
      if (typeof payload.delta === "string") {
        liveText += payload.delta;
      } else if (typeof payload.text === "string") {
        liveText = payload.text;
      } else {
        return;
      }
      stage = payload.stage || "streaming";
      renderLive();
    });

    es.addEventListener("done", (ev) => {
      if (!isActive()) return;
      const payload = parseEvtData(ev);
      if (payload && Array.isArray(payload.messages)) {
        finishSuccess(payload.messages, payload.session_active);
        return;
      }
      fallbackToPolling();
    });

    es.addEventListener("error", (ev) => {
      if (!isActive()) return;
      const payload = parseEvtData(ev);
      if (payload && payload.message) {
        finishFailure(payload.message, null);
        return;
      }
      fallbackToPolling();
    });
  }

  function pollCompanionUntilDone(opts) {
    const {
      jobId = "",
      prevMessages = [],
      draftText = "",
      draftQuotes = [],
      fromLoadThread = false,
      pendingText = "正在顺着书页脉络推演……",
      slowPendingText = "正在对照章节脉络细细斟酌，请稍候片刻……",
      initialLiveText = "",
      initialThought = "",
      initialStage = "connecting",
      startedAtOverride = 0
    } = opts || {};

    clearCompanionPolling();
    const myPollSeq = companionPollSeq;
    const startedAt = startedAtOverride > 0 ? startedAtOverride : Date.now();
    const maxPollMs = 260000;
    let consecutiveErrors = 0;
    let slowHintApplied = false;
    let lastLiveText = initialLiveText;
    let lastThought = initialThought;
    let lastStage = initialStage;

    const restoreOnFailure = (errMsg, serverMsgs) => {
      if (companionPollSeq !== myPollSeq) return;
      clearCompanionPolling();
      if (fromLoadThread && Array.isArray(serverMsgs)) {
        companionMessages = serverMsgs;
      } else {
        companionMessages = prevMessages.slice();
        const input = document.getElementById("companionInput");
        if (input && draftText) {
          input.value = draftText;
          autoResizeCompanionInput();
          input.focus();
        }
        if (Array.isArray(draftQuotes) && draftQuotes.length) {
          pendingQuotes = draftQuotes.slice();
          renderPendingQuotes();
        }
      }
      renderCompanionMessages();
      showToast(errMsg || "书房伴读服务暂未就绪，请稍后再试");
      setCompanionBusy(false);
    };

    const scheduleNext = () => {
      if (companionPollSeq !== myPollSeq) return;
      companionPollTimer = window.setTimeout(tick, 420);
    };

    const tick = async () => {
      if (companionPollSeq !== myPollSeq) return;
      if (Date.now() - startedAt >= maxPollMs) {
        restoreOnFailure("伴读推演等待超时，请稍后再试", null);
        return;
      }

      let threadData = null;
      try {
        threadData = await fetchCompanionThread(jobId, false);
      } catch (e) {
        threadData = null;
      }

      if (companionPollSeq !== myPollSeq) return;

      if (!threadData || threadData.upstream_offline) {
        consecutiveErrors += 1;
        if (consecutiveErrors > 4) {
          restoreOnFailure("书房伴读服务暂未就绪，请稍后再试", null);
          return;
        }
        scheduleNext();
        return;
      }

      consecutiveErrors = 0;
      companionUpstreamOffline = false;

      if (threadData.pending === true) {
        const latestMsgs = extractCompanionMessages(threadData);
        const hasNewMsg = latestMsgs.length > companionMessages.length;
        if (hasNewMsg) {
          companionMessages = latestMsgs;
        }
        const nextLiveText = typeof threadData.live_text === "string" ? threadData.live_text : lastLiveText;
        const nextThought =
          typeof threadData.live_thought_summary === "string" ? threadData.live_thought_summary : lastThought;
        const nextStage = typeof threadData.live_stage === "string" ? threadData.live_stage : lastStage;

        const changed = nextLiveText !== lastLiveText || nextThought !== lastThought || nextStage !== lastStage;
        lastLiveText = nextLiveText;
        lastThought = nextThought;
        lastStage = nextStage;

        let slowJustApplied = false;
        if (!slowHintApplied && !lastLiveText && !lastThought && Date.now() - startedAt >= 18000) {
          slowHintApplied = true;
          slowJustApplied = true;
        }

        if (hasNewMsg) {
          renderCompanionMessages([
            buildPendingCompanionMessage({
              liveText: lastLiveText,
              thoughtSummary: lastThought,
              stage: lastStage,
              fallbackText: slowHintApplied ? slowPendingText : pendingText
            })
          ]);
        } else if (changed || slowJustApplied) {
          upsertPendingCompanionArticle({
            liveText: lastLiveText,
            thoughtSummary: lastThought,
            stage: lastStage,
            fallbackText: slowHintApplied ? slowPendingText : pendingText
          });
        }
        scheduleNext();
        return;
      }

      const serverMsgs = extractCompanionMessages(threadData);
      const jobMatches = !jobId || !threadData.job_id || threadData.job_id === jobId;
      const noNewMsgs = serverMsgs.length <= prevMessages.length;
      if (threadData.job_status === "error" && (jobMatches || noNewMsgs)) {
        restoreOnFailure(threadData.error_message || "书房伴读服务暂未就绪，请稍后再试", serverMsgs);
        return;
      }

      clearCompanionPolling();
      companionMessages = serverMsgs;
      companionSessionActive = Boolean(threadData.session_active || threadData.session_id || serverMsgs.length);
      updateCompanionSessionSub();
      renderCompanionMessages();
      setCompanionBusy(false);
    };

    scheduleNext();
  }

  async function sendCompanionMessage(overrideText) {
    if (companionBusy || !bookId) return;
    const input = document.getElementById("companionInput");
    if (!input) return;

    const hasOverride = typeof overrideText === "string" && overrideText.trim().length > 0;
    const rawText = hasOverride ? overrideText : input.value;
    const cleaned = rawText.trim();
    if (!cleaned && pendingQuotes.length === 0) {
      showToast("请先写下想法或引用正文片段");
      return;
    }
    if (cleaned.length > 4000) {
      showToast("单次提问内容不能超过 4000 字");
      return;
    }

    markUserActivity();
    const draftText = rawText;
    const draftQuotes = pendingQuotes.slice();
    const prevMessages = companionMessages.slice();

    input.value = "";
    resetCompanionInputHeight();
    pendingQuotes = [];
    renderPendingQuotes();
    clearCompanionPolling();
    setCompanionBusy(true);

    const optimisticUser = {
      role: "user",
      content: cleaned,
      quotes: draftQuotes,
      timestamp: new Date().toISOString()
    };
    const pendingText = "正在顺着书页脉络推演……";
    companionMessages = prevMessages.concat([optimisticUser]);
    renderCompanionMessages([buildPendingCompanionMessage({ fallbackText: pendingText })]);

    try {
      const chatPayload = {
        message: cleaned,
        quotes: draftQuotes,
        current_chapter: {
          spine_index: currentSpineIndex,
          chapter_title: (currentChapterData && currentChapterData.title) || ""
        },
        async: true
      };
      const atlasCtx =
        atlasEngine && typeof atlasEngine.getCompanionUnitContext === "function"
          ? atlasEngine.getCompanionUnitContext()
          : null;
      if (atlasCtx) {
        chatPayload.atlas_unit_context = atlasCtx;
      }

      const resp = await fetch(`/api/study/books/${encodeURIComponent(bookId)}/companion/chat`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": getCsrfToken()
        },
        body: JSON.stringify(chatPayload)
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || data.status === "error") {
        throw new Error(data.message || "书房伴读服务暂未就绪，请稍后再试");
      }

      companionLoaded = true;
      companionUpstreamOffline = false;
      companionSessionActive = true;
      updateCompanionSessionSub();

      if (data.status === "accepted" || data.pending === true) {
        const acceptedMsgs = extractCompanionMessages(data);
        if (acceptedMsgs.length) {
          companionMessages = acceptedMsgs;
        }
        const initialLiveText = typeof data.live_text === "string" ? data.live_text : "";
        const initialThought = typeof data.live_thought_summary === "string" ? data.live_thought_summary : "";
        const initialStage = typeof data.live_stage === "string" ? data.live_stage : "connecting";
        renderCompanionMessages([
          buildPendingCompanionMessage({
            liveText: initialLiveText,
            thoughtSummary: initialThought,
            stage: initialStage,
            fallbackText: pendingText
          })
        ]);
        subscribeCompanionJob({
          jobId: data.job_id || "",
          streamToken: data.stream_token || "",
          prevMessages,
          draftText,
          draftQuotes,
          fromLoadThread: false,
          pendingText,
          slowPendingText: "正在对照章节脉络细细斟酌，请稍候片刻……",
          initialLiveText,
          initialThought,
          initialStage
        });
        return;
      }

      const nextMsgs = extractCompanionMessages(data);
      if (nextMsgs.length) {
        companionMessages = nextMsgs;
      } else if (data.assistant_message && typeof data.assistant_message === "object") {
        companionMessages = companionMessages.concat([data.assistant_message]);
      } else if (typeof data.reply === "string" && data.reply.trim()) {
        companionMessages = companionMessages.concat([
          { role: "assistant", content: data.reply, timestamp: data.timestamp || new Date().toISOString() }
        ]);
      }
      renderCompanionMessages();
      setCompanionBusy(false);
    } catch (error) {
      companionMessages = prevMessages;
      renderCompanionMessages();
      input.value = draftText;
      autoResizeCompanionInput();
      input.focus();
      pendingQuotes = draftQuotes;
      renderPendingQuotes();
      showToast((error && error.message) || "书房伴读服务暂未就绪，请稍后再试");
      setCompanionBusy(false);
    }
  }

  async function saveCompanionMessageAsBookmark(msgIndex) {
    if (!bookId) return;
    const msg = companionMessages[msgIndex];
    if (!msg) return;
    const rawNote = String(msg.content ?? msg.text ?? msg.message ?? "").trim();
    if (!rawNote) return;

    // 从最近一条用户消息中查找所引原文，否则回退到当前阅读章节坐标
    let linkedQuote = null;
    for (let i = msgIndex - 1; i >= 0; i--) {
      const cand = companionMessages[i];
      if (!cand) continue;
      const role = String(cand.role || "").toLowerCase();
      if (role === "user" || role === "master") {
        if (Array.isArray(cand.quotes) && cand.quotes.length > 0 && cand.quotes[0].text) {
          linkedQuote = cand.quotes[0];
        }
        break;
      }
    }

    const fallbackInfo = getCurrentTopBlockInfo();
    const chapTitle =
      (linkedQuote && linkedQuote.chapter_title) ||
      (currentChapterData && currentChapterData.title) ||
      `第 ${currentSpineIndex + 1} 节`;
    const spineIdx = linkedQuote ? Math.max(0, Number(linkedQuote.spine_index) || 0) : currentSpineIndex;
    const blockIdx = linkedQuote ? Math.max(0, Number(linkedQuote.block_index) || 0) : fallbackInfo.blockIndex;
    const quoteText = ((linkedQuote && linkedQuote.text) || fallbackInfo.quote || rawNote).trim().slice(0, 1000);
    const noteText = rawNote.slice(0, 2000);

    try {
      const resp = await fetch(`/api/study/books/${encodeURIComponent(bookId)}/bookmarks`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": getCsrfToken()
        },
        body: JSON.stringify({
          spine_index: spineIdx,
          block_index: blockIdx,
          chapter_title: chapTitle,
          quote: quoteText,
          note: noteText
        })
      });
      const payload = await resp.json().catch(() => ({}));
      if (!resp.ok || payload.status !== "success") {
        throw new Error(payload.message || "存入书签失败");
      }
      if (Array.isArray(payload.bookmarks)) {
        bookmarks = payload.bookmarks;
      } else if (payload.bookmark) {
        bookmarks = [payload.bookmark, ...bookmarks];
      }
      updateBookmarkIndicators();
      if (document.getElementById("readerDrawer")?.classList.contains("is-open") && activeDrawerTab === "bookmarks") {
        renderDrawerBody();
      }
      showToast("已将该段边批思辨存入本书书签");
    } catch (error) {
      showToast((error && error.message) || "存入书签失败，请稍后重试");
    }
  }

  function setCompanionOpen(open) {
    const nextOpen = Boolean(open);
    const isMobileOverlay = isMobileCompanionViewport();
    const isFoldSplit = isFoldSplitViewport();

    companionOpen = nextOpen;
    const appEl = document.getElementById("studyReaderApp");
    const asideEl = document.getElementById("companionAside");
    const toggleBtn = document.getElementById("companionToggleBtn");

    if (appEl) appEl.classList.toggle("is-companion-open", nextOpen);
    if (asideEl) {
      asideEl.setAttribute("aria-hidden", nextOpen ? "false" : "true");
      if ("inert" in asideEl) {
        asideEl.inert = !nextOpen;
      }
    }
    if (toggleBtn) {
      toggleBtn.classList.toggle("is-active", nextOpen);
      toggleBtn.setAttribute("aria-expanded", nextOpen ? "true" : "false");
      toggleBtn.title = nextOpen ? "点击收起边批对谈" : "展开边批对谈";
    }
    syncCompanionMobileLock();
    updateCompanionLayoutShift();
    syncCompanionVisualViewport();
    if ((nextOpen && isMobileOverlay) || isFoldSplit) {
      hideSelectionPop();
    }
    if (isFoldSplit) {
      sketchEngine?.closePopover();
      const anchorBlock = getCurrentTopBlockInfo().blockIndex;
      if (prefs.flow === "paged") {
        window.requestAnimationFrame(() => {
          recalculatePagination({ targetBlockIdx: anchorBlock, animate: false });
        });
      }
      scheduleZhipiRelayout(320);
      window.clearTimeout(foldRelayoutTimer);
      foldRelayoutTimer = window.setTimeout(() => {
        if (prefs.flow === "paged") {
          recalculatePagination({ targetBlockIdx: getCurrentTopBlockInfo().blockIndex, animate: false });
        }
        if (zhipiEnabled && sketchEngine) {
          sketchEngine.relayout();
        }
      }, 360);
    }

    if (nextOpen && !companionLoaded && bookId) {
      loadCompanionThread({ warmup: true });
    }
  }

  function hideSelectionPop() {
    const pop = document.getElementById("readerSelectionPop");
    if (pop) pop.hidden = true;
  }

  function positionSelectionPop(pop, rect) {
    if (!pop || !rect) return;
    const vw = window.innerWidth || document.documentElement.clientWidth || 1024;
    const vv = window.visualViewport;
    const vh = (vv && typeof vv.height === "number" ? vv.height : window.innerHeight) || 768;
    const placeBelow = rect.top < 112 && rect.bottom + 56 < vh;
    pop.classList.toggle("is-below", placeBelow);

    pop.style.visibility = "hidden";
    pop.hidden = false;
    const popW = pop.offsetWidth || 136;
    const halfW = Math.ceil(popW / 2);

    const minLeftEdge = 10;
    const maxLeftEdge =
      isFoldSplitViewport() && companionOpen
        ? Math.max(minLeftEdge, Math.floor(vw * 0.5) - popW - 10)
        : Math.max(minLeftEdge, vw - popW - 10);
    const desiredLeftEdge = rect.left + rect.width / 2 - halfW;
    const clampedLeftEdge = Math.max(minLeftEdge, Math.min(maxLeftEdge, desiredLeftEdge));

    pop.style.left = `${Math.round(clampedLeftEdge + halfW)}px`;
    pop.style.top = placeBelow
      ? `${Math.min(vh - 54, Math.max(60, rect.bottom))}px`
      : `${Math.max(60, rect.top)}px`;
    pop.style.visibility = "";
  }

  function evaluateReaderSelection() {
    const contentEl = document.getElementById("epubContent");
    const pop = document.getElementById("readerSelectionPop");
    if (!contentEl || !pop) return;

    const sel = window.getSelection ? window.getSelection() : null;
    if (!sel || sel.isCollapsed || sel.rangeCount === 0) {
      hideSelectionPop();
      return;
    }

    const anchorNode = sel.anchorNode;
    const focusNode = sel.focusNode;
    if (!anchorNode || !focusNode || !contentEl.contains(anchorNode) || !contentEl.contains(focusNode)) {
      hideSelectionPop();
      return;
    }

    const text = sel.toString().replace(/\s+/g, " ").trim();
    if (text.length < 2) {
      hideSelectionPop();
      return;
    }

    const anchorElem = anchorNode.nodeType === 1 ? anchorNode : anchorNode.parentElement;
    const blockEl = anchorElem ? anchorElem.closest("[data-block-idx]") : null;
    const blockIndex = blockEl ? Math.max(0, parseInt(blockEl.getAttribute("data-block-idx") || "0", 10) || 0) : 0;
    const sAttr = blockEl ? blockEl.getAttribute("data-spine-idx") : null;
    const selSpine =
      sAttr !== null && sAttr !== "" && !Number.isNaN(parseInt(sAttr, 10))
        ? Math.max(0, parseInt(sAttr, 10))
        : currentSpineIndex;
    const chapterTitle = (currentChapterData && currentChapterData.title) || `第 ${selSpine + 1} 节`;

    lastSelectionContext = {
      text: text.slice(0, 1500),
      spine_index: selSpine,
      block_index: blockIndex,
      chapter_title: chapterTitle.slice(0, 120)
    };

    const range = sel.getRangeAt(0);
    const rect = range.getBoundingClientRect();
    if (!rect || (rect.width === 0 && rect.height === 0)) {
      hideSelectionPop();
      return;
    }

    positionSelectionPop(pop, rect);
  }

  function jumpToCompanionQuoteRef(quoteRef) {
    if (!quoteRef) return;
    const spineIdx = Math.max(0, parseInt(quoteRef.getAttribute("data-spine-index") || "0", 10) || 0);
    const blockIdx = Math.max(0, parseInt(quoteRef.getAttribute("data-block-index") || "0", 10) || 0);
    const chapTitle = quoteRef.getAttribute("data-chapter-title") || "";
    if (isMobileCompanionViewport() && companionOpen) {
      setCompanionOpen(false);
    }
    jumpToBookmark({
      spine_index: spineIdx,
      block_index: blockIdx,
      chapter_title: chapTitle
    });
  }

  function bindCompanionEvents() {
    document.getElementById("companionToggleBtn")?.addEventListener("click", () => {
      markUserActivity();
      setCompanionOpen(!companionOpen);
    });
    document.getElementById("companionSendBtn")?.addEventListener("click", () => sendCompanionMessage());

    const inputEl = document.getElementById("companionInput");
    if (inputEl) {
      inputEl.addEventListener("compositionstart", () => {
        companionComposing = true;
      });
      inputEl.addEventListener("compositionend", () => {
        companionComposing = false;
      });
      inputEl.addEventListener("focus", () => {
        window.setTimeout(syncCompanionVisualViewport, 120);
        window.setTimeout(syncCompanionVisualViewport, 300);
      });
      inputEl.addEventListener("input", () => {
        markUserActivity();
        autoResizeCompanionInput();
      });
      inputEl.addEventListener("keydown", (e) => {
        markUserActivity();
        if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !companionComposing && e.keyCode !== 229) {
          e.preventDefault();
          sendCompanionMessage();
        }
      });
      window.requestAnimationFrame(autoResizeCompanionInput);
    }

    if (window.visualViewport) {
      window.visualViewport.addEventListener("resize", syncCompanionVisualViewport);
      window.visualViewport.addEventListener("scroll", syncCompanionVisualViewport);
    }

    const msgList = document.getElementById("companionMessages");
    msgList?.addEventListener("scroll", markUserActivity, { passive: true });
    msgList?.addEventListener("click", (e) => {
      const saveBtn = e.target.closest(".companion-save-bm-btn");
      if (saveBtn) {
        const idx = parseInt(saveBtn.getAttribute("data-save-bm-idx") || "-1", 10);
        if (idx >= 0) {
          saveCompanionMessageAsBookmark(idx);
        }
        return;
      }

      const quoteRef = e.target.closest(".companion-quote-ref");
      if (quoteRef) {
        jumpToCompanionQuoteRef(quoteRef);
      }
    });
    msgList?.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" && e.key !== " ") return;
      const quoteRef = e.target.closest(".companion-quote-ref");
      if (!quoteRef) return;
      e.preventDefault();
      jumpToCompanionQuoteRef(quoteRef);
    });

    // 划词极简浮标事件（含移动端 selectionchange 触控拖拽适配）
    const contentEl = document.getElementById("epubContent");
    const scheduleSelectionCheck = (delayMs = 20) => {
      window.clearTimeout(selectionDebounceTimer);
      selectionDebounceTimer = window.setTimeout(evaluateReaderSelection, delayMs);
    };
    contentEl?.addEventListener("mouseup", () => scheduleSelectionCheck(20));
    contentEl?.addEventListener("touchend", () => scheduleSelectionCheck(160));
    document.addEventListener("selectionchange", () => {
      if (companionOpen && isMobileCompanionViewport()) return;
      scheduleSelectionCheck(180);
    });

    document.addEventListener("mousedown", (e) => {
      const pop = document.getElementById("readerSelectionPop");
      if (pop && !pop.hidden && !pop.contains(e.target)) {
        hideSelectionPop();
      }
    });
    window.addEventListener("scroll", hideSelectionPop, { passive: true });

    const selQuoteBtn = document.getElementById("selPopQuoteBtn");
    selQuoteBtn?.addEventListener("mousedown", (e) => e.preventDefault());
    selQuoteBtn?.addEventListener("click", () => {
      if (!lastSelectionContext) return;
      if (pendingQuotes.length >= MAX_PENDING_QUOTES) {
        showToast(`单次最多引用 ${MAX_PENDING_QUOTES} 条原文片段`);
        hideSelectionPop();
        return;
      }
      pendingQuotes.push({ ...lastSelectionContext });
      renderPendingQuotes();
      hideSelectionPop();
      try {
        window.getSelection()?.removeAllRanges();
      } catch (e) {
        // ignore
      }
      setCompanionOpen(true);
      const input = document.getElementById("companionInput");
      if (input) {
        window.setTimeout(() => input.focus(), 60);
      }
      showToast("已引用到同纸边批，落笔即可发送");
    });

    const selBookmarkBtn = document.getElementById("selPopBookmarkBtn");
    selBookmarkBtn?.addEventListener("mousedown", (e) => e.preventDefault());
    selBookmarkBtn?.addEventListener("click", (e) => {
      e.stopPropagation();
      if (!lastSelectionContext) return;
      const ctx = {
        ...lastSelectionContext,
        quote: lastSelectionContext.text
      };
      hideSelectionPop();
      try {
        window.getSelection()?.removeAllRanges();
      } catch (err) {
        // ignore
      }
      openBookmarkPopover(ctx);
    });

    // 右侧抽屉左缘拖拽调宽（仅桌面端）
    const resizeHandle = document.getElementById("companionResizeHandle");
    if (resizeHandle) {
      let dragging = false;
      const endDrag = () => {
        if (!dragging) return;
        dragging = false;
        resizeHandle.classList.remove("is-dragging");
        document.getElementById("studyReaderApp")?.classList.remove("is-resizing-companion");
        saveCompanionWidth(companionWidth);
      };
      resizeHandle.addEventListener("mousedown", (e) => {
        if (isMobileCompanionViewport() || isFoldSplitViewport()) return;
        dragging = true;
        resizeHandle.classList.add("is-dragging");
        document.getElementById("studyReaderApp")?.classList.add("is-resizing-companion");
        e.preventDefault();
      });
      window.addEventListener("mousemove", (e) => {
        if (!dragging) return;
        const vw = window.innerWidth || 1280;
        const rawW = vw - e.clientX;
        companionWidth = Math.max(COMPANION_MIN_W, Math.min(COMPANION_MAX_W, Math.floor(vw * 0.48), rawW));
        updateCompanionLayoutShift();
      });
      window.addEventListener("mouseup", endDrag);
      window.addEventListener("blur", endDrag);
    }
  }

  // ============================================================
  // 8. 事件绑定与启动
  // ============================================================
  function bindEvents() {
    // 顶栏朱批开关 / 翻查提示「点此页」
    document.getElementById("zhipiToggleBtn")?.addEventListener("click", handleZhipiToggleBtnClick);

    // 顶栏拉绳台灯
    document.getElementById("readerLampToggle")?.addEventListener("click", toggleThemeWithLamp);

    // 归架前冲刷进度与时长（仅当本次会话产生实际阅读位移时上报进度）
    document.getElementById("readerReturnLink")?.addEventListener("click", () => {
      if (progressDirty) saveReadingProgress(true);
      flushReadingTime(true);
    });

    // 左侧耳签与抽屉
    document.getElementById("earTocBtn")?.addEventListener("click", () => openDrawer("toc"));
    document.getElementById("earBmBtn")?.addEventListener("click", () => openDrawer("bookmarks"));
    document.getElementById("earRefBtn")?.addEventListener("click", () => openDrawer("zhipi"));
    document.getElementById("earAtlasBtn")?.addEventListener("click", () => openDrawer("atlas"));
    document.getElementById("drawerBackdrop")?.addEventListener("click", closeDrawer);
    document.getElementById("closeDrawerBtn")?.addEventListener("click", closeDrawer);
    document.getElementById("drawerTabToc")?.addEventListener("click", () => switchDrawerTab("toc"));
    document.getElementById("drawerTabBm")?.addEventListener("click", () => switchDrawerTab("bookmarks"));
    document.getElementById("drawerTabZhipi")?.addEventListener("click", () => switchDrawerTab("zhipi"));
    document.getElementById("drawerTabAtlas")?.addEventListener("click", () => switchDrawerTab("atlas"));

    // 右上角朱砂丝带落签
    document.getElementById("sheetBookmarkBtn")?.addEventListener("click", toggleBookmarkPopover);
    document.getElementById("closeBookmarkPopoverBtn")?.addEventListener("click", closeBookmarkPopover);
    document.getElementById("cancelBookmarkBtn")?.addEventListener("click", closeBookmarkPopover);
    document.getElementById("saveBookmarkBtn")?.addEventListener("click", saveCurrentBookmark);

    // 角落案几工具收放钮 & 活字排版匣
    document.getElementById("deskToolsToggleBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      markUserActivity();
      setDeskToolsCollapsed(!deskToolsCollapsed, true);
    });

    const typoBox = document.getElementById("typographyBox");
    document.getElementById("typeblockBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      if (typoBox) typoBox.hidden = !typoBox.hidden;
    });
    typoBox?.addEventListener("click", (e) => e.stopPropagation());

    document.addEventListener("click", (e) => {
      if (typoBox && !typoBox.hidden) {
        const typeBtn = document.getElementById("typeblockBtn");
        if (!typoBox.contains(e.target) && e.target !== typeBtn && !typeBtn?.contains(e.target)) {
          typoBox.hidden = true;
        }
      }
      const pop = document.getElementById("bookmarkPopover");
      const ribbon = document.getElementById("sheetBookmarkBtn");
      const selBmBtn = document.getElementById("selPopBookmarkBtn");
      if (
        pop &&
        !pop.hidden &&
        !pop.contains(e.target) &&
        e.target !== ribbon &&
        !ribbon?.contains(e.target) &&
        e.target !== selBmBtn &&
        !selBmBtn?.contains(e.target)
      ) {
        closeBookmarkPopover();
      }
    });

    document.querySelectorAll(".paper-swatch").forEach((btn) => {
      btn.addEventListener("click", () => applyPaper(btn.dataset.paperPick, false));
    });

    document.querySelectorAll("[data-flow]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextFlow = btn.dataset.flow === "paged" ? "paged" : "scroll";
        if (nextFlow === prefs.flow) return;
        const anchorInfo = getCurrentTopBlockInfo();
        const anchorRatio = computeChapterRatio();
        prefs.flow = nextFlow;
        applyTypographyVars(false);

        if (nextFlow === "paged") {
          atlasEngine?.notifyFlowChanged();
          window.requestAnimationFrame(() => {
            recalculatePagination({
              targetBlockIdx: anchorInfo.blockIndex,
              targetSpineIdx: anchorInfo.spineIndex,
              targetRatio: anchorRatio,
              animate: false
            });
            scheduleZhipiRelayout(60);
          });
        } else {
          resetTrackColumns();
          atlasEngine?.notifyFlowChanged();
          window.requestAnimationFrame(() => {
            const contentEl = document.getElementById("epubContent");
            const blockEl =
              contentEl &&
              (contentEl.querySelector(
                `[data-spine-idx="${anchorInfo.spineIndex}"][data-block-idx="${anchorInfo.blockIndex}"]:not(.is-atlas-unit-hidden)`
              ) ||
                contentEl.querySelector(`[data-block-idx="${anchorInfo.blockIndex}"]:not(.is-atlas-unit-hidden)`));
            if (blockEl) {
              blockEl.scrollIntoView({ behavior: "instant", block: "start" });
            }
            scheduleZhipiRelayout(60);
          });
        }
        showToast(nextFlow === "paged" ? "已切换为展页翻阅" : "已切换为长卷滚动");
      });
    });

    document.querySelectorAll("[data-font]").forEach((btn) => {
      btn.addEventListener("click", () => {
        prefs.font = btn.dataset.font === "sans" ? "sans" : "serif";
        applyTypographyVars(true);
      });
    });

    document.getElementById("sizeSlider")?.addEventListener("input", (e) => {
      prefs.size = Number(e.target.value) || 18;
      applyTypographyVars(true);
    });
    document.getElementById("lineSlider")?.addEventListener("input", (e) => {
      prefs.line = Number(e.target.value) || 1.92;
      applyTypographyVars(true);
    });
    document.getElementById("widthSlider")?.addEventListener("input", (e) => {
      prefs.width = Number(e.target.value) || 720;
      applyTypographyVars(true);
    });

    // 章节翻卷按钮（滚动模式 & 分页模式）
    document.getElementById("btnScrollPrevChap")?.addEventListener("click", () => {
      if (currentChapterData && currentChapterData.prev_index !== null && currentChapterData.prev_index !== undefined) {
        loadAndRenderChapter(currentChapterData.prev_index);
      }
    });
    document.getElementById("btnScrollNextChap")?.addEventListener("click", () => {
      if (currentChapterData && currentChapterData.next_index !== null && currentChapterData.next_index !== undefined) {
        loadAndRenderChapter(currentChapterData.next_index);
      }
    });
    document.getElementById("btnPagedPrev")?.addEventListener("click", () => turnPage(-1));
    document.getElementById("btnPagedNext")?.addEventListener("click", () => turnPage(1));

    // 正文书内链接拦截 + 图片加载后重算分页
    const contentEl = document.getElementById("epubContent");
    contentEl?.addEventListener("click", (e) => {
      const link = e.target.closest("a");
      if (!link) return;

      const spineAttr = link.getAttribute("data-epub-spine");
      const hrefAttr = link.getAttribute("href") || "";
      const hashPart = link.getAttribute("data-epub-anchor") || (hrefAttr.includes("#") ? hrefAttr.split("#")[1] : "");

      if (spineAttr !== null && spineAttr !== "") {
        e.preventDefault();
        const targetSpine = parseInt(spineAttr, 10);
        if (!Number.isNaN(targetSpine)) {
          if (targetSpine === currentSpineIndex && currentChapterData) {
            if (hashPart) {
              if (prefs.flow === "paged") {
                recalculatePagination({ targetAnchor: hashPart, animate: true });
                progressDirty = true;
                scheduleProgressSave(400);
              } else {
                const target = findAnchorElement(contentEl, hashPart);
                if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
              }
              scheduleLongChapterZhipiCheck(200);
            }
          } else {
            loadAndRenderChapter(targetSpine, { targetAnchor: hashPart || null });
          }
        }
        return;
      }

      if (hrefAttr.startsWith("#") && hashPart) {
        e.preventDefault();
        if (prefs.flow === "paged") {
          recalculatePagination({ targetAnchor: hashPart, animate: true });
          progressDirty = true;
          scheduleProgressSave(400);
        } else {
          const target = findAnchorElement(contentEl, hashPart);
          if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
        }
        scheduleLongChapterZhipiCheck(200);
      }
    });

    contentEl?.addEventListener(
      "load",
      (e) => {
        if (e.target && e.target.tagName === "IMG") {
          if (prefs.flow === "paged") {
            window.clearTimeout(resizeTimer);
            resizeTimer = window.setTimeout(() => {
              const anchor = getCurrentTopBlockInfo().blockIndex;
              recalculatePagination({ targetBlockIdx: anchor, animate: false });
              scheduleZhipiRelayout(40);
            }, 120);
          } else {
            scheduleZhipiRelayout(80);
          }
        }
      },
      true
    );

    // 滚动监听（长卷模式进度条 & 防抖续读保存 & 清除旧高亮 & 自动收起朱批小笺）
    window.addEventListener(
      "scroll",
      () => {
        markUserActivity();
        sketchEngine?.closePopover();
        if (prefs.flow === "scroll") {
          updateBottomRail();
          if (Date.now() > suppressScrollDirtyUntil && currentChapterData) {
            progressDirty = true;
            scheduleProgressSave(1200);
            scheduleLongChapterZhipiCheck(750);
          }
          if (highlightedBlockIdx !== null && !pendingHighlightClear) {
            pendingHighlightClear = true;
          }
        }
      },
      { passive: true }
    );

    // 窗口缩放重排分页 & 同步边批智能避让与移动端滚动锁 & 重算朱批圈线
    window.addEventListener("resize", () => {
      syncCompanionMobileLock();
      updateCompanionLayoutShift();
      syncCompanionVisualViewport();
      sketchEngine?.closePopover();
      if (prefs.flow !== "paged") {
        scheduleZhipiRelayout(80);
        return;
      }
      window.clearTimeout(resizeTimer);
      resizeTimer = window.setTimeout(() => {
        const anchor = getCurrentTopBlockInfo().blockIndex;
        const ratio = totalPages > 1 ? currentPageIndex / (totalPages - 1) : 0;
        recalculatePagination({ targetBlockIdx: anchor, targetRatio: ratio, animate: false });
        scheduleZhipiRelayout(40);
      }, 150);
    });

    // 键盘翻页 & Esc
    window.addEventListener("keydown", (e) => {
      markUserActivity();
      const tag = document.activeElement ? document.activeElement.tagName : "";
      const isEditing = ["INPUT", "TEXTAREA", "SELECT"].includes(tag);

      if (e.key === "Escape") {
        if (atlasEngine && atlasEngine.isModalOpen()) {
          atlasEngine.closeModal();
          return;
        }
        closeDrawer();
        closeBookmarkPopover();
        hideSelectionPop();
        sketchEngine?.closePopover();
        if (typoBox) typoBox.hidden = true;
        return;
      }

      if (isEditing || (atlasEngine && atlasEngine.isModalOpen())) return;

      if (prefs.flow === "paged") {
        if (e.key === "ArrowRight") {
          e.preventDefault();
          turnPage(1);
        } else if (e.key === "ArrowLeft") {
          e.preventDefault();
          turnPage(-1);
        } else if (e.key === " " || e.code === "Space") {
          e.preventDefault();
          turnPage(e.shiftKey ? -1 : 1);
        }
      }
    });

    // 黄铜沙漏点击切换手动暂歇
    document.getElementById("hourglassPill")?.addEventListener("click", () => {
      manualPaused = !manualPaused;
      if (!manualPaused) {
        lastActivityAt = Date.now();
        idlePaused = false;
      }
      syncHourglassUi();
      showToast(manualPaused ? "沙漏已定格暂歇" : "沙漏恢复流转，继续累计本卷阅读时长");
    });

    // 活跃交互检测（防挂机）
    ["wheel", "pointerdown", "mousemove", "touchstart"].forEach((evt) => {
      window.addEventListener(evt, markUserActivity, { passive: true });
    });

    // 切后台 / 离开页面冲刷进度与计时（未操作过的旧标签页不覆盖新进度）
    document.addEventListener("visibilitychange", () => {
      syncHourglassUi();
      if (document.visibilityState === "hidden") {
        if (progressDirty) saveReadingProgress(true);
        flushReadingTime(true);
      } else {
        lastActivityAt = Date.now();
        idlePaused = false;
        syncHourglassUi();
      }
    });

    window.addEventListener("pagehide", () => {
      stopZhipiTimers();
      if (progressDirty) saveReadingProgress(true);
      flushReadingTime(true);
    });

    bindCompanionEvents();
  }

  function init() {
    const boot = readBootData();
    bootBook = boot.book || {};
    bookId = bootBook.id ? String(bootBook.id) : "";
    totalChapters = Math.max(
      1,
      Number(bootBook.chapter_count || bootBook.total_chapters || bootBook.spine_count) || 1
    );
    spineCharCounts = Array.isArray(bootBook.spine_char_counts)
      ? bootBook.spine_char_counts.map((n) => Math.max(0, Number(n) || 0))
      : [];
    totalChars = Math.max(0, Number(bootBook.total_chars) || 0);
    serverOverallPercent = typeof bootBook.overall_percent === "number" ? bootBook.overall_percent : null;
    tocList = Array.isArray(bootBook.toc) ? bootBook.toc : [];
    bookmarks = Array.isArray(boot.bookmarks) ? boot.bookmarks : [];
    zhipiKnownTerms = Array.isArray(bootBook.known_terms) ? bootBook.known_terms.slice() : [];
    zhipiReferenceBooks = Array.isArray(bootBook.reference_books) ? bootBook.reference_books.slice() : [];
    shelfBooks = Array.isArray(boot.shelf_books) ? boot.shelf_books.slice() : [];
    zhipiEnabled = loadZhipiEnabled();

    if (window.StudySketchEngine) {
      sketchEngine = window.StudySketchEngine.createEngine({
        svgLayer: document.getElementById("zhipiSvgLayer"),
        hitLayer: document.getElementById("zhipiHitLayer"),
        popoverHost: document.getElementById("zhipiPopoverHost"),
        trackEl: document.getElementById("epubPagedTrack"),
        contentEl: document.getElementById("epubContent"),
        sheetEl: document.getElementById("readerSheet"),
        visible: zhipiEnabled,
        onMarkKnown: handleMarkKnownFromPopover,
        onAskCompanion: handleAskCompanionFromPopover
      });
      sketchEngine.setKnownTerms(zhipiKnownTerms);
    }
    updateZhipiToggleUi();

    if (window.StudyAtlasEngine && bookId) {
      atlasEngine = window.StudyAtlasEngine.createEngine({
        bookId,
        fetchChapter,
        getFlowMode: () => prefs.flow,
        getBookmarks: () => bookmarks,
        onCloseDrawer: () => closeDrawer(),
        onNavigateChapter: (targetSpine, navOpts) => {
          closeDrawer();
          const nOpts = navOpts || {};
          loadAndRenderChapter(targetSpine, {
            toLastUnit: Boolean(nOpts.toLastUnit),
            toLastPage: Boolean(nOpts.toLastPage),
            fromUnitNav: Boolean(nOpts.fromUnitNav),
            targetBlockIdx: typeof nOpts.targetBlockIdx === "number" ? nOpts.targetBlockIdx : null,
            highlightBlock: Boolean(nOpts.highlightBlock)
          });
        },
        onUnitChanged: (changeInfo) => {
          const info = changeInfo || {};
          sketchEngine?.closePopover();
          hideSelectionPop();
          if (prefs.flow === "paged") {
            currentPageIndex = 0;
            window.requestAnimationFrame(() => {
              recalculatePagination({
                targetBlockIdx: typeof info.targetBlockIdx === "number" ? info.targetBlockIdx : null,
                toLastPage: Boolean(info.toLastPage),
                animate: false
              });
              if (info.highlightBlock && typeof info.targetBlockIdx === "number") {
                applyBlockHighlight(info.targetBlockIdx, currentSpineIndex);
              }
              updateBottomRail();
              progressDirty = true;
              scheduleProgressSave(300);
              scheduleZhipiRelayout(60);
              scheduleLongChapterZhipiCheck(250);
            });
          } else {
            suppressScrollDirtyUntil = Date.now() + 350;
            window.requestAnimationFrame(() => {
              const contentEl = document.getElementById("epubContent");
              if (typeof info.targetBlockIdx === "number" && contentEl) {
                const target = contentEl.querySelector(
                  `[data-block-idx="${info.targetBlockIdx}"]:not(.is-atlas-unit-hidden)`
                );
                if (target) {
                  target.scrollIntoView({ behavior: "smooth", block: "center" });
                }
                if (info.highlightBlock) {
                  applyBlockHighlight(info.targetBlockIdx, currentSpineIndex);
                }
              } else if (info.scrollTop) {
                window.scrollTo({ top: 0, behavior: "smooth" });
              }
              updateBottomRail();
              progressDirty = true;
              scheduleProgressSave(300);
              scheduleZhipiRelayout(60);
              scheduleLongChapterZhipiCheck(250);
            });
          }
        },
        onJumpToDomTarget: (targetEl) => {
          if (!targetEl) return;
          if (prefs.flow === "paged") {
            recalculatePagination({ targetElement: targetEl, animate: true });
            scheduleZhipiRelayout(80);
          } else {
            targetEl.scrollIntoView({ behavior: "smooth", block: "center" });
          }
        },
        onSaveUnitReflection: async (ctx) => {
          if (!ctx || !bookId) return false;
          const noteVal = String(ctx.note || "").trim();
          const oldId = ctx.existing_bookmark_id;
          if (!noteVal && oldId) {
            await deleteBookmark(oldId);
            showToast("已清空本单元阅读心得");
            return true;
          }
          if (!noteVal) return false;

          const resp = await fetch(`/api/study/books/${encodeURIComponent(bookId)}/bookmarks`, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-CSRF-Token": getCsrfToken()
            },
            body: JSON.stringify({
              spine_index: ctx.spine_index,
              block_index: ctx.block_index,
              chapter_title: ctx.chapter_title,
              quote: ctx.quote,
              note: noteVal
            })
          });
          const payload = await resp.json().catch(() => ({}));
          if (!resp.ok || payload.status !== "success") {
            showToast(payload.message || "保存心得失败，请稍后重试");
            return false;
          }
          if (Array.isArray(payload.bookmarks)) {
            bookmarks = payload.bookmarks;
          } else if (payload.bookmark) {
            bookmarks = [payload.bookmark, ...bookmarks];
          }
          if (oldId) {
            try {
              const delResp = await fetch(
                `/api/study/books/${encodeURIComponent(bookId)}/bookmarks/${encodeURIComponent(String(oldId))}`,
                {
                  method: "DELETE",
                  headers: { "X-CSRF-Token": getCsrfToken() }
                }
              );
              const delPayload = await delResp.json().catch(() => ({}));
              if (delResp.ok && Array.isArray(delPayload.bookmarks)) {
                bookmarks = delPayload.bookmarks;
              }
            } catch (_e) {
              // ignore cleanup error
            }
          }
          updateBookmarkIndicators();
          atlasEngine?.refreshSavedNotesUi();
          if (document.getElementById("readerDrawer")?.classList.contains("is-open") && activeDrawerTab === "bookmarks") {
            renderDrawerBody();
          }
          showToast("已将本单元阅读心得存入书签");
          return true;
        },
        onOpenCompanionAside: (open, draftOpts) => {
          setCompanionOpen(Boolean(open));
          const dOpts = draftOpts || {};
          const input = document.getElementById("companionInput");
          if (input && open) {
            if (dOpts.prefillIfEmpty && !input.value.trim()) {
              input.value = dOpts.prefillIfEmpty;
              autoResizeCompanionInput();
            }
            if (dOpts.focusInput) {
              window.setTimeout(() => {
                input.focus();
                const len = input.value.length;
                if (typeof input.setSelectionRange === "function") {
                  input.setSelectionRange(len, len);
                }
              }, 80);
            }
          }
        },
        onStartSocraticTurn: (starterText) => {
          setCompanionOpen(true);
          if (companionBusy) {
            showToast("伴读正在推演上一条消息，请稍候片刻");
            return;
          }
          sendCompanionMessage(starterText);
        },
        onRelayout: () => {
          scheduleZhipiRelayout(60);
        },
        onShowToast: (msg) => showToast(msg),
        onDrawerRefresh: () => {
          if (document.getElementById("readerDrawer")?.classList.contains("is-open") && activeDrawerTab === "atlas") {
            renderDrawerBody();
          }
        }
      });
      atlasEngine.loadOverview();
    }

    companionWidth = loadCompanionWidth();
    const initAsideEl = document.getElementById("companionAside");
    if (initAsideEl && "inert" in initAsideEl) {
      initAsideEl.inert = true;
    }
    updateCompanionLayoutShift();

    updateLampButtonState(getCurrentTheme());
    prefs = loadReaderPrefs();
    applyPaper(prefs.paper, true);
    applyTypographyVars(false);
    updateBookmarkIndicators();
    updateRefEarBadge();
    updateBottomRail(serverOverallPercent);
    updateHeaderCrumb("");
    bindEvents();

    const initPos = getInitialProgress();
    currentSpineIndex = initPos.spineIndex;

    setDeskToolsCollapsed(loadDeskToolsCollapsed(), false);
    startHourglassClock();
    syncHourglassUi();

    if (bookId) {
      loadAndRenderChapter(initPos.spineIndex, {
        targetBlockIdx: initPos.blockIndex > 0 ? initPos.blockIndex : null,
        targetRatio: initPos.blockIndex > 0 ? 0 : initPos.chapterRatio,
        saveProgress: false
      }).then(() => {
        if (window.location.hash === "#bookmarks") {
          openDrawer("bookmarks");
        }
      });
    } else {
      const contentEl = document.getElementById("epubContent");
      if (contentEl) {
        contentEl.replaceChildren(el("div", "epub-loading-state", "未找到对应藏书信息，请返回书房重试。"));
      }
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
