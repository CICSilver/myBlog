/**
 * static/js/study_shelf.js
 * 私人「书房」书架页交互脚本
 */
(function () {
  "use strict";

  const ALLOWED_TONES = new Set([
    "tone-pine",
    "tone-slate",
    "tone-umber",
    "tone-claret",
    "tone-indigo",
    "tone-ochre"
  ]);

  let dashboardState = {
    books: [],
    desk_book: null,
    summary: {},
    time_ranking: [],
    heatmap: []
  };
  let activeFilter = "all";
  let pendingUploadFile = null;
  let suggestedTitleCache = "";
  let selectedUploadTone = "tone-pine";
  let editingBookId = null;
  let editSelectedTone = "tone-pine";
  let editSelectedStatus = "reading";
  let editSelectedRefIds = [];
  let deleteConfirmTimer = null;
  let isUploading = false;
  let isSavingEdit = false;
  let toastTimer = null;

  // ============================================================
  // 1. 基础工具函数（含严格 DOM 安全辅助与 CSRF）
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

  function extractApiErrorMessage(resp, payload, fallback) {
    if (payload && typeof payload.message === "string" && payload.message.trim()) {
      return payload.message.trim();
    }
    if (resp && resp.status === 401) {
      return "管理员登录已失效，请刷新页面后重新登录";
    }
    if (resp && resp.status === 403) {
      return "请求被拒绝，请刷新页面或重新登录后重试";
    }
    if (resp && resp.status === 413) {
      return "文件超过服务器允许的上传大小";
    }
    if (resp && (resp.status === 502 || resp.status === 504)) {
      return "服务器处理超时或暂时不可用，请稍后重试";
    }
    if (resp && resp.status >= 400) {
      return `${fallback}（HTTP ${resp.status}）`;
    }
    return fallback;
  }

  function showToast(message) {
    const toast = document.getElementById("studyToast");
    if (!toast) return;
    toast.textContent = String(message || "");
    toast.classList.add("is-show");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => {
      toast.classList.remove("is-show");
    }, 2400);
  }

  function normalizeTone(tone, fallbackIndex) {
    if (tone && ALLOWED_TONES.has(tone)) return tone;
    const list = Array.from(ALLOWED_TONES);
    return list[(fallbackIndex || 0) % list.length];
  }

  function getBookSeconds(book) {
    if (!book) return 0;
    if (typeof book.total_reading_seconds === "number") return Math.max(0, book.total_reading_seconds);
    if (typeof book.reading_seconds === "number") return Math.max(0, book.reading_seconds);
    if (typeof book.seconds === "number") return Math.max(0, book.seconds);
    if (typeof book.minutes === "number") return Math.max(0, book.minutes * 60);
    return 0;
  }

  function formatLastReadLabel(book) {
    if (!book) return "尚未开读";
    if (book.last_read_label) return String(book.last_read_label);
    const raw = book.last_read_at;
    if (!raw) return "尚未开读";
    const dt = new Date(raw);
    if (Number.isNaN(dt.getTime())) return String(raw);
    const now = new Date();
    const todayStr = `${now.getFullYear()}-${now.getMonth()}-${now.getDate()}`;
    const yest = new Date(now.getTime() - 86400000);
    const yestStr = `${yest.getFullYear()}-${yest.getMonth()}-${yest.getDate()}`;
    const dtStr = `${dt.getFullYear()}-${dt.getMonth()}-${dt.getDate()}`;
    const hm = `${String(dt.getHours()).padStart(2, "0")}:${String(dt.getMinutes()).padStart(2, "0")}`;
    if (dtStr === todayStr) return `今天 ${hm}`;
    if (dtStr === yestStr) return `昨天 ${hm}`;
    return `${String(dt.getMonth() + 1).padStart(2, "0")}-${String(dt.getDate()).padStart(2, "0")} ${hm}`;
  }

  function formatDurationLabel(seconds) {
    const sec = Math.max(0, Math.floor(Number(seconds) || 0));
    const totalMins = Math.floor(sec / 60);
    const hours = Math.floor(totalMins / 60);
    const mins = totalMins % 60;
    if (hours > 0) {
      return `${hours}h ${String(mins).padStart(2, "0")}m`;
    }
    if (totalMins > 0) {
      return `${totalMins}m`;
    }
    if (sec > 0) {
      return "<1m";
    }
    return "0m";
  }

  function getBookProgressPct(book) {
    if (!book) return 0;
    let raw = 0;
    if (typeof book.overall_percent === "number") {
      raw = book.overall_percent;
    } else if (typeof book.progress_percent === "number") {
      raw = book.progress_percent;
    } else if (typeof book.progress_pct === "number") {
      raw = book.progress_pct;
    } else if (typeof book.progress === "number") {
      raw = book.progress;
    } else if (book.progress && typeof book.progress === "object") {
      if (typeof book.progress.percent === "number") {
        raw = book.progress.percent;
      } else if (typeof book.progress.progress_percent === "number") {
        raw = book.progress.progress_percent;
      }
    }
    if (book.status === "finished" && raw < 100) {
      raw = 100;
    }
    return Math.max(0, Math.min(100, Math.round(raw)));
  }

  function getBookChapterTitle(book) {
    if (!book) return "";
    if (book.current_chapter_title) return String(book.current_chapter_title);
    if (book.chapter_title) return String(book.chapter_title);
    if (book.progress && typeof book.progress === "object" && book.progress.chapter_title) {
      return String(book.progress.chapter_title);
    }
    return "";
  }

  function getBookStatus(book) {
    if (!book) return "unread";
    if (["unread", "reading", "finished"].includes(book.status)) {
      return book.status;
    }
    const pct = getBookProgressPct(book);
    if (pct >= 100) return "finished";
    if (pct > 0 || getBookSeconds(book) > 0) return "reading";
    return "unread";
  }

  function getBookReadUrl(bookId, hash) {
    const base = `/study/read/${encodeURIComponent(String(bookId))}`;
    return hash ? `${base}#${hash}` : base;
  }

  function hasBookCover(book) {
    return Boolean(book && (book.has_cover || book.cover_url));
  }

  function getBookCoverUrl(book) {
    if (book.cover_url) return String(book.cover_url);
    return `/study/books/${encodeURIComponent(String(book.id))}/cover`;
  }

  function cleanFilenameForTitle(filename) {
    return String(filename || "")
      .replace(/\.epub$/i, "")
      .replace(/\s*\([^)]*(z-lib|zlibrary|1lib|zlib|anna|epub|libgen)[^)]*\)/gi, "")
      .replace(/\s*\[[^\]]*(z-lib|zlibrary|1lib|zlib|anna)[^\]]*\]/gi, "")
      .replace(/[_]+/g, " ")
      .replace(/\s{2,}/g, " ")
      .trim();
  }

  function readInitialDashboard() {
    const node = document.getElementById("study-initial-data");
    if (!node) return null;
    try {
      const parsed = JSON.parse(node.textContent || "{}");
      return parsed && typeof parsed === "object" ? parsed : null;
    } catch (error) {
      return null;
    }
  }

  function normalizeDashboard(raw) {
    const data = raw && typeof raw === "object" ? raw : {};
    return {
      books: Array.isArray(data.books) ? data.books : [],
      desk_book: data.desk_book || null,
      summary: data.summary && typeof data.summary === "object" ? data.summary : {},
      time_ranking: Array.isArray(data.time_ranking) ? data.time_ranking : [],
      heatmap: data.heatmap || []
    };
  }

  // ============================================================
  // 2. 构建实体书影元素（支持真实封面 + 失败降级布面）
  // ============================================================
  function buildBookCoverVisual(book, isDesk, tone) {
    const container = el("div", isDesk ? `desk-book-artifact ${tone}` : `book-volume ${tone}`);

    const stitching = el("span", "book-stitching");
    stitching.setAttribute("aria-hidden", "true");
    container.appendChild(stitching);

    if (!isDesk) {
      const pct = getBookProgressPct(book);
      const hasStarted = pct > 0 || getBookSeconds(book) > 0 || getBookStatus(book) !== "unread";
      const ribbon = el("span", `book-top-ribbon${hasStarted ? "" : " is-unread"}`);
      ribbon.setAttribute("aria-hidden", "true");
      container.appendChild(ribbon);
    }

    const fallbackFrame = el("div", isDesk ? "desk-cover-frame" : "book-inner-border");
    if (isDesk) {
      const topMeta = el("div");
      topMeta.appendChild(el("div", "desk-cover-title", book.title || "未命名书卷"));
      if (book.author) {
        topMeta.appendChild(el("div", "desk-cover-author", book.author));
      }
      fallbackFrame.appendChild(topMeta);
      fallbackFrame.appendChild(el("span", "desk-cover-seal", "EPUB"));
    } else {
      fallbackFrame.appendChild(el("div", "book-cover-name", book.title || "未命名书卷"));
      fallbackFrame.appendChild(el("div", "book-cover-writer", book.author || "佚名"));
    }

    const fallbackFoot = !isDesk ? el("div", "book-cover-foot") : null;
    if (fallbackFoot) {
      fallbackFoot.appendChild(el("span", "book-format-stamp", "EPUB"));
      fallbackFoot.appendChild(el("span", "", `${getBookProgressPct(book)}%`));
    }

    if (hasBookCover(book)) {
      container.classList.add("has-cover");
      const media = el("div", "book-cover-media");
      const img = document.createElement("img");
      img.src = getBookCoverUrl(book);
      img.alt = `《${book.title || "藏书"}》封面`;
      img.loading = "lazy";
      img.addEventListener("error", () => {
        container.classList.remove("has-cover");
        media.remove();
        container.appendChild(fallbackFrame);
        if (fallbackFoot) container.appendChild(fallbackFoot);
      });
      media.appendChild(img);
      container.appendChild(media);
    } else {
      container.appendChild(fallbackFrame);
      if (fallbackFoot) container.appendChild(fallbackFoot);
    }

    if (isDesk) {
      const tail = el("span", "desk-ribbon-tail");
      tail.setAttribute("aria-hidden", "true");
      container.appendChild(tail);
    }

    return container;
  }

  // ============================================================
  // 3. 渲染四大区块
  // ============================================================
  function renderOverviewKpis() {
    const books = dashboardState.books;
    const summary = dashboardState.summary || {};

    const bookCount =
      typeof summary.total_books === "number"
        ? summary.total_books
        : typeof summary.book_count === "number"
        ? summary.book_count
        : books.length;

    let hoursLabel = summary.total_reading_hours_label || summary.total_hours_label;
    if (!hoursLabel) {
      let totalSeconds = 0;
      if (typeof summary.total_reading_seconds === "number") {
        totalSeconds = summary.total_reading_seconds;
      } else if (typeof summary.total_reading_hours === "number") {
        totalSeconds = summary.total_reading_hours * 3600;
      } else {
        totalSeconds = books.reduce((sum, item) => sum + getBookSeconds(item), 0);
      }
      hoursLabel = `${(totalSeconds / 3600).toFixed(1)}h`;
    }

    const bookmarkCount =
      typeof summary.total_bookmarks === "number"
        ? summary.total_bookmarks
        : typeof summary.bookmark_count === "number"
        ? summary.bookmark_count
        : books.reduce((sum, item) => sum + (Number(item.bookmark_count) || 0), 0);

    const elBooks = document.getElementById("kpiBookCount");
    const elHours = document.getElementById("kpiTotalHours");
    const elBm = document.getElementById("kpiBookmarkCount");
    if (elBooks) elBooks.textContent = String(bookCount);
    if (elHours) elHours.textContent = String(hoursLabel);
    if (elBm) elBm.textContent = String(bookmarkCount);
  }

  function renderDeskSection() {
    const host = document.getElementById("deskReadingSection");
    if (!host) return;
    host.replaceChildren();

    const books = dashboardState.books;
    const deskBook = dashboardState.desk_book || books[0] || null;

    if (!deskBook) {
      const emptyCard = el("div", "study-empty-desk");
      emptyCard.tabIndex = 0;
      emptyCard.setAttribute("role", "button");
      emptyCard.setAttribute("aria-label", "上传第一本 EPUB 藏书");
      emptyCard.appendChild(el("span", "study-empty-seal", "书"));
      emptyCard.appendChild(el("h3", "", "案头尚空，待展新卷"));
      emptyCard.appendChild(
        el("p", "", "书架此刻尚未收入藏书。点击此处或下方黄铜书立空位，登记你的第一本 EPUB 书稿，即可灯下展卷。")
      );
      const cta = el("span", "btn-ink-primary", "＋ 添置第一卷 EPUB");
      emptyCard.appendChild(cta);
      emptyCard.addEventListener("click", () => openUploadModal());
      emptyCard.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          openUploadModal();
        }
      });
      host.appendChild(emptyCard);
      return;
    }

    const panel = el("div", "desk-reading-panel");
    const tone = normalizeTone(deskBook.tone, 0);

    const coverLink = document.createElement("a");
    coverLink.href = getBookReadUrl(deskBook.id);
    coverLink.title = `点击展卷续读《${deskBook.title || ""}》`;
    coverLink.appendChild(buildBookCoverVisual(deskBook, true, tone));
    panel.appendChild(coverLink);

    const body = el("div", "desk-reading-body");

    // 头部
    const head = el("div", "desk-reading-head");
    const headLeft = el("div");
    const deskLabel = el("p", "section-label", "On The Desk · 案头摊开");
    deskLabel.style.marginBottom = "4px";
    headLeft.appendChild(deskLabel);

    const titleH3 = el("h3", "desk-reading-title");
    titleH3.appendChild(document.createTextNode(`《${deskBook.title || "未命名书卷"}》`));
    if (deskBook.author) {
      titleH3.appendChild(el("small", "", deskBook.author));
    }
    if (deskBook.sync_paper) {
      titleH3.appendChild(el("span", "desk-sync-badge", "接力实体"));
    }
    headLeft.appendChild(titleH3);
    head.appendChild(headLeft);

    const timeSpan = el("span", "desk-reading-time");
    timeSpan.innerHTML =
      '<svg width="14" height="16" viewBox="0 0 18 22" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">' +
      '<path d="M3 2h12M3 20h12M5 2c0 5 4 7 4 9s-4 4-4 9M13 2c0 5-4 7-4 9s4 4 4 9"/>' +
      "</svg>";
    const timeLabel = deskBook.reading_time_label || formatDurationLabel(getBookSeconds(deskBook));
    const lastReadLabel = formatLastReadLabel(deskBook);
    timeSpan.appendChild(document.createTextNode(`已读 ${timeLabel} · 上次翻阅：${lastReadLabel}`));
    head.appendChild(timeSpan);
    body.appendChild(head);

    // 丝带进度尺
    const pct = getBookProgressPct(deskBook);
    const chapTitle = getBookChapterTitle(deskBook);
    const progWrap = el("div", "ribbon-progress-wrap");
    const progMeta = el("div", "ribbon-progress-meta");
    progMeta.appendChild(
      el("span", "", chapTitle ? `正读至 · ${chapTitle}` : pct > 0 ? "正在读此卷" : "新卷待展")
    );
    const pctEl = el("span", "", `${pct}%`);
    pctEl.style.fontFamily = "var(--font-mono)";
    progMeta.appendChild(pctEl);
    progWrap.appendChild(progMeta);

    const progTrack = el("div", "ribbon-progress-track");
    const progFill = el("div", "ribbon-progress-fill");
    progFill.style.width = `${Math.max(2, pct)}%`;
    progTrack.appendChild(progFill);
    progWrap.appendChild(progTrack);
    body.appendChild(progWrap);

    // 最近一条书签
    const latestBm = deskBook.latest_bookmark;
    if (latestBm && (latestBm.quote || latestBm.note)) {
      const quoteBox = el("blockquote", "desk-last-bookmark");
      quoteBox.appendChild(el("b", "", "最近书签"));
      const qText = latestBm.quote ? `“${latestBm.quote}”` : latestBm.chapter_title || "已添加书签";
      quoteBox.appendChild(document.createTextNode(qText));
      if (latestBm.note) {
        quoteBox.appendChild(el("span", "bm-note-tag", `备注：${latestBm.note}`));
      }
      body.appendChild(quoteBox);
    }

    // 动作按钮
    const actions = el("div", "desk-reading-actions");
    const readBtn = el("a", "btn-ink-primary", pct > 0 ? "续读此卷 →" : "展卷开读 →");
    readBtn.href = getBookReadUrl(deskBook.id);
    actions.appendChild(readBtn);

    const bmCount = Number(deskBook.bookmark_count) || 0;
    const bmBtn = el("a", "btn-ink-ghost", bmCount > 0 ? `查看本书书签 (${bmCount})` : "查看本书书签");
    bmBtn.href = getBookReadUrl(deskBook.id, "bookmarks");
    actions.appendChild(bmBtn);

    body.appendChild(actions);
    panel.appendChild(body);
    host.appendChild(panel);
  }

  function renderShelfGrid() {
    const grid = document.getElementById("shelfGrid");
    if (!grid) return;
    grid.replaceChildren();

    const books = dashboardState.books;
    const filtered = books.filter((book) => {
      const st = getBookStatus(book);
      if (activeFilter === "reading") return st === "reading";
      if (activeFilter === "finished") return st === "finished";
      if (activeFilter === "sync") return Boolean(book.sync_paper);
      return true;
    });

    if (books.length > 0 && filtered.length === 0) {
      grid.appendChild(el("p", "shelf-filter-empty", "当前筛选下暂无藏书，可切换筛选或直接添置新卷。"));
    }

    filtered.forEach((book, idx) => {
      const item = el("div", "book-item");
      const tone = normalizeTone(book.tone, idx);

      const editBtn = el("button", "book-edit-btn", "编辑");
      editBtn.type = "button";
      editBtn.title = `编辑《${book.title || ""}》书籍信息`;
      editBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        openEditModal(book);
      });
      item.appendChild(editBtn);

      const link = document.createElement("a");
      link.className = "book-card-link";
      link.href = getBookReadUrl(book.id);
      link.title = `点击抽出并展卷《${book.title || ""}》`;

      link.appendChild(buildBookCoverVisual(book, false, tone));

      const plate = el("div", "book-plate");
      plate.appendChild(el("div", "book-plate-title", book.title || "未命名书卷"));

      const pct = getBookProgressPct(book);
      const progBar = el("div", "book-plate-progress");
      const fill = document.createElement("i");
      fill.style.width = `${pct}%`;
      progBar.appendChild(fill);
      plate.appendChild(progBar);

      const meta = el("div", "book-plate-meta");
      const timeText = book.reading_time_label || formatDurationLabel(getBookSeconds(book));
      meta.appendChild(el("span", "", timeText));
      if (book.sync_paper) {
        const syncTag = el("span", "is-sync", "接力实体");
        syncTag.title = "与家中实体书接力阅读";
        meta.appendChild(syncTag);
      } else if (getBookStatus(book) === "finished") {
        meta.appendChild(el("span", "is-done", "已读完"));
      } else {
        meta.appendChild(el("span", "", `${pct}%`));
      }
      plate.appendChild(meta);
      link.appendChild(plate);

      item.appendChild(link);
      grid.appendChild(item);
    });

    // 末位器物：黄铜书立 + 虚线空书位
    const bookend = el("button", "bookend-upload-slot");
    bookend.type = "button";
    bookend.id = "bookendUploadSlot";
    bookend.title = "点击或拖入 .epub 文件添置新卷入架";

    const slotBox = el("div", "bookend-slot-box");
    slotBox.appendChild(el("span", "bookend-plus-stamp", "＋"));
    slotBox.appendChild(el("span", "bookend-slot-title", "添置新卷"));
    const hint = el("span", "bookend-slot-hint");
    hint.appendChild(document.createTextNode("拖入或点选"));
    hint.appendChild(document.createElement("br"));
    hint.appendChild(document.createTextNode("EPUB 入架"));
    slotBox.appendChild(hint);

    const stand = el("span", "bookend-brass-stand");
    stand.setAttribute("aria-hidden", "true");
    slotBox.appendChild(stand);
    bookend.appendChild(slotBox);

    const bookendPlate = el("div", "book-plate");
    const bookendMeta = el("div", "book-plate-meta");
    bookendMeta.style.justifyContent = "center";
    bookendMeta.appendChild(el("span", "", "黄铜书立 · 空余书位"));
    bookendPlate.appendChild(bookendMeta);
    bookend.appendChild(bookendPlate);

    bookend.addEventListener("click", () => openUploadModal());
    bindFileDropTarget(bookend, (file) => {
      openUploadModal(file);
    });

    grid.appendChild(bookend);
  }

  function renderTimeRanking() {
    const list = document.getElementById("timeBarsList");
    if (!list) return;
    list.replaceChildren();

    let rows = dashboardState.time_ranking;
    if (!rows || !rows.length) {
      rows = [...dashboardState.books]
        .sort((a, b) => getBookSeconds(b) - getBookSeconds(a))
        .slice(0, 6);
    }

    if (!rows.length) {
      list.appendChild(el("p", "chronicle-empty", "尚无阅读计时记录。展卷阅读时，右下角黄铜沙漏将自动为你留痕。"));
      return;
    }

    const maxSec = Math.max(...rows.map((r) => getBookSeconds(r)), 1);

    rows.forEach((row) => {
      const bookId = row.book_id || row.id;
      const secs = getBookSeconds(row);
      const pct = getBookProgressPct(row);
      const timeText = row.reading_label || row.reading_time_label || formatDurationLabel(secs);

      const anchor = document.createElement("a");
      anchor.className = "time-bar-row";
      anchor.href = bookId ? getBookReadUrl(bookId) : "#";
      if (!bookId) {
        anchor.addEventListener("click", (e) => e.preventDefault());
      }

      const top = el("div", "time-bar-top");
      top.appendChild(el("span", "time-bar-book", `《${row.title || "未命名书卷"}》`));
      top.appendChild(el("span", "time-bar-val", `${timeText} · ${pct}%`));
      anchor.appendChild(top);

      const track = el("div", "time-bar-track");
      const fill = el("div", "time-bar-fill");
      const widthPct = secs > 0 ? Math.max(4, Math.round((secs / maxSec) * 100)) : 0;
      fill.style.width = `${widthPct}%`;
      track.appendChild(fill);
      anchor.appendChild(track);

      list.appendChild(anchor);
    });
  }

  function computeHeatmapLevel(minutes, explicitLevel) {
    if (typeof explicitLevel === "number" && explicitLevel >= 0 && explicitLevel <= 4) {
      return explicitLevel;
    }
    if (minutes <= 0) return 0;
    if (minutes < 15) return 1;
    if (minutes < 35) return 2;
    if (minutes < 70) return 3;
    return 4;
  }

  function renderHeatmap() {
    const grid = document.getElementById("heatmapGrid");
    const summaryEl = document.getElementById("heatCadenceSummary");
    const tipEl = document.getElementById("heatHoverTip");
    if (!grid) return;
    grid.replaceChildren();

    const rawHeat = dashboardState.heatmap;
    let cells = [];
    if (Array.isArray(rawHeat)) {
      cells = rawHeat;
    } else if (rawHeat && typeof rawHeat === "object") {
      cells = rawHeat.days || rawHeat.cells || rawHeat.items || [];
    }

    // 规范成 56 格（不足前补空白格，超出取最近 56 天）
    const totalSlots = 56;
    const normalized = [];
    if (cells.length >= totalSlots) {
      normalized.push(...cells.slice(cells.length - totalSlots));
    } else {
      const pad = totalSlots - cells.length;
      for (let i = 0; i < pad; i++) {
        const d = new Date();
        d.setDate(d.getDate() - (totalSlots - 1 - i));
        normalized.push({
          date: d.toISOString().slice(0, 10),
          seconds: 0,
          minutes: 0,
          level: 0
        });
      }
      normalized.push(...cells);
    }

    let computedWeekSec = 0;
    let computedStreak = 0;
    for (let i = normalized.length - 1; i >= 0; i--) {
      const c = normalized[i];
      const sec = typeof c.seconds === "number" ? c.seconds : (Number(c.minutes) || 0) * 60;
      if (i >= normalized.length - 7) {
        computedWeekSec += sec;
      }
    }
    for (let i = normalized.length - 1; i >= 0; i--) {
      const c = normalized[i];
      const sec = typeof c.seconds === "number" ? c.seconds : (Number(c.minutes) || 0) * 60;
      if (sec > 0) {
        computedStreak++;
      } else if (i < normalized.length - 1) {
        break;
      }
    }

    const heatMeta = rawHeat && !Array.isArray(rawHeat) ? rawHeat : {};
    const summaryData = dashboardState.summary || {};
    const rawWeekSeconds =
      typeof heatMeta.week_seconds === "number"
        ? heatMeta.week_seconds
        : typeof summaryData.week_reading_seconds === "number"
        ? summaryData.week_reading_seconds
        : typeof summaryData.week_seconds === "number"
        ? summaryData.week_seconds
        : computedWeekSec;
    const weekLabel =
      rawWeekSeconds > 0
        ? heatMeta.week_label ||
          summaryData.week_reading_label ||
          summaryData.week_label ||
          formatDurationLabel(rawWeekSeconds)
        : "0m";
    const streakDays =
      typeof heatMeta.streak_days === "number"
        ? heatMeta.streak_days
        : typeof summaryData.current_streak_days === "number"
        ? summaryData.current_streak_days
        : typeof summaryData.streak_days === "number"
        ? summaryData.streak_days
        : computedStreak;

    if (summaryEl) {
      summaryEl.textContent = `本周已读 ${weekLabel} · 连续 ${streakDays} 天`;
    }

    normalized.forEach((cellData, idx) => {
      const sec =
        typeof cellData.seconds === "number"
          ? cellData.seconds
          : Math.round((Number(cellData.minutes) || 0) * 60);
      const mins = typeof cellData.minutes === "number" ? Math.round(cellData.minutes) : Math.round(sec / 60);
      const lv = computeHeatmapLevel(mins, cellData.level);

      const cell = el("div", "heat-cell" + (lv > 0 ? ` lv-${lv}` : ""));
      cell.tabIndex = 0;
      cell.setAttribute("role", "gridcell");

      const dateStr = cellData.date || `近第 ${totalSlots - idx} 天`;
      const bookTitle = cellData.top_book_title || cellData.book_title || cellData.main_book || "";

      let hoverText = "";
      if (sec > 0) {
        const durText = mins > 0 ? `${mins} 分钟` : "不足 1 分钟";
        hoverText = bookTitle
          ? `${dateStr} · 主读《${bookTitle}》 ${durText}`
          : `${dateStr} · 共读 ${durText}`;
      } else {
        hoverText = `${dateStr} · 案头暂歇`;
      }

      cell.title = hoverText;
      cell.setAttribute("aria-label", hoverText);

      const updateTip = () => {
        if (tipEl) tipEl.textContent = hoverText;
      };
      cell.addEventListener("mouseenter", updateTip);
      cell.addEventListener("focus", updateTip);
      grid.appendChild(cell);
    });
  }

  function renderAll() {
    renderOverviewKpis();
    renderDeskSection();
    renderShelfGrid();
    renderTimeRanking();
    renderHeatmap();
  }

  // ============================================================
  // 4. 拖拽绑定与校验逻辑
  // ============================================================
  function validateEpubFile(file) {
    if (!file) return "请先选择要入架的 .epub 文件";
    const name = String(file.name || "").toLowerCase();
    if (!name.endsWith(".epub")) {
      return "目前书房仅支持 .epub 格式电子书";
    }
    const maxMb = Number(window.STUDY_MAX_BOOK_MB) || 60;
    const maxBytes = maxMb * 1024 * 1024;
    if (file.size > maxBytes) {
      return `文件体积超过上限（最大支持 ${maxMb} MB）`;
    }
    if (file.size === 0) {
      return "所选文件为空，请检查后重试";
    }
    return "";
  }

  function bindFileDropTarget(targetEl, onFileDropped) {
    if (!targetEl) return;
    ["dragenter", "dragover"].forEach((evt) => {
      targetEl.addEventListener(evt, (e) => {
        e.preventDefault();
        e.stopPropagation();
        targetEl.classList.add("is-dragover");
      });
    });
    ["dragleave", "drop"].forEach((evt) => {
      targetEl.addEventListener(evt, (e) => {
        e.preventDefault();
        e.stopPropagation();
        targetEl.classList.remove("is-dragover");
      });
    });
    targetEl.addEventListener("drop", (e) => {
      const files = e.dataTransfer && e.dataTransfer.files;
      if (files && files.length > 0) {
        onFileDropped(files[0]);
      }
    });
  }

  // ============================================================
  // 5. 藏书登记卡弹窗（上传 EPUB）
  // ============================================================
  function setUploadStatus(msg, isError) {
    const banner = document.getElementById("uploadStatusBanner");
    if (!banner) return;
    if (!msg) {
      banner.hidden = true;
      banner.textContent = "";
      banner.classList.remove("is-error");
      return;
    }
    banner.hidden = false;
    banner.textContent = msg;
    banner.classList.toggle("is-error", Boolean(isError));
  }

  function selectUploadTone(tone) {
    selectedUploadTone = normalizeTone(tone, 0);
    document.querySelectorAll("#uploadTonePicker .tone-swatch-btn").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.tone === selectedUploadTone);
    });
  }

  function applyPickedFile(file) {
    const err = validateEpubFile(file);
    const nameEl = document.getElementById("uploadFileName");
    const sugRow = document.getElementById("titleSuggestionRow");
    const sugText = document.getElementById("titleSuggestionText");

    if (err) {
      pendingUploadFile = null;
      if (nameEl) nameEl.textContent = "点选或拖入 .epub 书稿";
      if (sugRow) sugRow.hidden = true;
      setUploadStatus(err, true);
      return;
    }

    pendingUploadFile = file;
    setUploadStatus("", false);
    const sizeMb = (file.size / (1024 * 1024)).toFixed(2);
    if (nameEl) nameEl.textContent = `已选：${file.name}（${sizeMb} MB）`;

    suggestedTitleCache = cleanFilenameForTitle(file.name);
    if (sugRow && sugText) {
      if (suggestedTitleCache) {
        sugText.textContent = `清洗建议书名：《${suggestedTitleCache}》`;
        sugRow.hidden = false;
      } else {
        sugRow.hidden = true;
      }
    }
  }

  function openUploadModal(preselectedFile) {
    const modal = document.getElementById("uploadModal");
    if (!modal) return;
    pendingUploadFile = null;
    suggestedTitleCache = "";
    const fileInput = document.getElementById("epubFileInput");
    if (fileInput) fileInput.value = "";
    const titleInput = document.getElementById("inputBookTitle");
    if (titleInput) titleInput.value = "";
    const authorInput = document.getElementById("inputBookAuthor");
    if (authorInput) authorInput.value = "";
    const syncCheck = document.getElementById("inputBookSyncPaper");
    if (syncCheck) syncCheck.checked = false;
    const nameEl = document.getElementById("uploadFileName");
    if (nameEl) nameEl.textContent = "点选或拖入 .epub 书稿";
    const sugRow = document.getElementById("titleSuggestionRow");
    if (sugRow) sugRow.hidden = true;
    setUploadStatus("", false);
    selectUploadTone("tone-pine");

    modal.hidden = false;
    modal.classList.add("is-visible");
    if (preselectedFile) {
      applyPickedFile(preselectedFile);
    }
  }

  function closeUploadModal() {
    if (isUploading) return;
    const modal = document.getElementById("uploadModal");
    if (modal) {
      modal.classList.remove("is-visible");
      modal.hidden = true;
    }
  }

  async function handleUploadSubmit(event) {
    event.preventDefault();
    if (isUploading) return;

    const fileInput = document.getElementById("epubFileInput");
    const file = pendingUploadFile || (fileInput && fileInput.files && fileInput.files[0]);
    const err = validateEpubFile(file);
    if (err) {
      setUploadStatus(err, true);
      return;
    }

    const titleVal = (document.getElementById("inputBookTitle")?.value || "").trim();
    const authorVal = (document.getElementById("inputBookAuthor")?.value || "").trim();
    const syncPaper = Boolean(document.getElementById("inputBookSyncPaper")?.checked);

    const formData = new FormData();
    formData.append("file", file);
    if (titleVal) formData.append("title", titleVal);
    if (authorVal) formData.append("author", authorVal);
    formData.append("tone", selectedUploadTone);
    formData.append("sync_paper", syncPaper ? "true" : "false");

    const submitBtn = document.getElementById("submitUploadBtn");
    const cancelBtn = document.getElementById("cancelUploadBtn");
    isUploading = true;
    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.textContent = "解析入架中…";
    }
    if (cancelBtn) cancelBtn.disabled = true;
    setUploadStatus("正在上传并解析 EPUB 章节与内嵌封面，请稍候…", false);

    try {
      const resp = await fetch("/api/study/books", {
        method: "POST",
        headers: {
          "X-CSRF-Token": getCsrfToken()
        },
        body: formData
      });
      const payload = await resp.json().catch(() => ({}));
      if (!resp.ok || payload.status !== "success") {
        throw new Error(extractApiErrorMessage(resp, payload, "藏书入架失败，请检查 EPUB 文件是否完整"));
      }

      if (payload.dashboard) {
        dashboardState = normalizeDashboard(payload.dashboard);
      } else {
        await refreshDashboardFromApi();
      }

      isUploading = false;
      closeUploadModal();
      renderAll();
      const bookTitle = (payload.book && payload.book.title) || titleVal || suggestedTitleCache || "新卷";
      showToast(`《${bookTitle}》已登记入架`);
    } catch (error) {
      setUploadStatus(error.message || "上传失败，请稍后重试", true);
    } finally {
      isUploading = false;
      if (submitBtn) {
        submitBtn.disabled = false;
        submitBtn.textContent = "登记入架";
      }
      if (cancelBtn) cancelBtn.disabled = false;
    }
  }

  // ============================================================
  // 6. 藏书修润编辑弹窗
  // ============================================================
  function setEditStatus(msg) {
    const banner = document.getElementById("editStatusBanner");
    if (!banner) return;
    if (!msg) {
      banner.hidden = true;
      banner.textContent = "";
    } else {
      banner.hidden = false;
      banner.textContent = msg;
    }
  }

  function resetDeleteConfirm() {
    window.clearTimeout(deleteConfirmTimer);
    deleteConfirmTimer = null;
    const delBtn = document.getElementById("deleteBookBtn");
    if (delBtn) {
      delBtn.classList.remove("is-confirming");
      delBtn.textContent = "移出书架";
    }
  }

  function selectEditTone(tone) {
    editSelectedTone = normalizeTone(tone, 0);
    document.querySelectorAll("#editTonePicker .tone-swatch-btn").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.tone === editSelectedTone);
    });
  }

  function selectEditStatus(status) {
    const allowed = ["unread", "reading", "finished"];
    editSelectedStatus = allowed.includes(status) ? status : "unread";
    document.querySelectorAll("#editStatusSegs button").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.status === editSelectedStatus);
    });
  }

  function renderEditRefList(currentBookId, selectedIds) {
    const container = document.getElementById("editBookRefList");
    if (!container) return;
    container.replaceChildren();

    const candidates = dashboardState.books.filter((b) => String(b.id) !== String(currentBookId));
    if (!candidates.length) {
      container.appendChild(el("p", "exlibris-ref-empty", "书架中暂无其他藏书可关联"));
      return;
    }

    const selectedSet = new Set((Array.isArray(selectedIds) ? selectedIds : []).map(String));
    candidates.forEach((cand) => {
      const candId = String(cand.id);
      const isChecked = selectedSet.has(candId);

      const label = el("label", `exlibris-ref-item${isChecked ? " is-checked" : ""}`);
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.value = candId;
      cb.checked = isChecked;

      cb.addEventListener("change", () => {
        if (cb.checked) {
          if (editSelectedRefIds.length >= 2) {
            cb.checked = false;
            showToast("最多选 2 本参考书");
            return;
          }
          if (!editSelectedRefIds.includes(candId)) {
            editSelectedRefIds.push(candId);
          }
          label.classList.add("is-checked");
        } else {
          editSelectedRefIds = editSelectedRefIds.filter((id) => id !== candId);
          label.classList.remove("is-checked");
        }
      });

      const info = el("span", "exlibris-ref-info");
      info.appendChild(el("span", "exlibris-ref-title", `《${cand.title || "未命名书卷"}》`));
      if (cand.author) {
        info.appendChild(el("span", "exlibris-ref-author", cand.author));
      }

      label.appendChild(cb);
      label.appendChild(info);
      container.appendChild(label);
    });
  }

  function openEditModal(book) {
    const modal = document.getElementById("editBookModal");
    if (!modal || !book) return;
    editingBookId = book.id;

    const titleInput = document.getElementById("editBookTitleInput");
    const authorInput = document.getElementById("editBookAuthorInput");
    const syncInput = document.getElementById("editBookSyncPaper");
    if (titleInput) titleInput.value = book.title || "";
    if (authorInput) authorInput.value = book.author || "";
    if (syncInput) syncInput.checked = Boolean(book.sync_paper);

    selectEditTone(book.tone);
    const rawStatus = ["unread", "reading", "finished"].includes(book.status) ? book.status : getBookStatus(book);
    selectEditStatus(rawStatus);

    const validCandidateIds = new Set(
      dashboardState.books
        .filter((b) => String(b.id) !== String(book.id))
        .map((b) => String(b.id))
    );
    editSelectedRefIds = Array.isArray(book.reference_book_ids)
      ? book.reference_book_ids.map(String).filter((id) => validCandidateIds.has(id)).slice(0, 2)
      : [];
    renderEditRefList(book.id, editSelectedRefIds);

    setEditStatus("");
    resetDeleteConfirm();
    modal.hidden = false;
    modal.classList.add("is-visible");
    if (titleInput) titleInput.focus();
  }

  function closeEditModal() {
    if (isSavingEdit) return;
    resetDeleteConfirm();
    editingBookId = null;
    const modal = document.getElementById("editBookModal");
    if (modal) {
      modal.classList.remove("is-visible");
      modal.hidden = true;
    }
  }

  async function handleEditSubmit(event) {
    event.preventDefault();
    if (!editingBookId || isSavingEdit) return;

    const title = (document.getElementById("editBookTitleInput")?.value || "").trim();
    const author = (document.getElementById("editBookAuthorInput")?.value || "").trim();
    const syncPaper = Boolean(document.getElementById("editBookSyncPaper")?.checked);

    if (!title) {
      setEditStatus("书名不能为空");
      return;
    }

    const saveBtn = document.getElementById("saveEditBtn");
    isSavingEdit = true;
    if (saveBtn) {
      saveBtn.disabled = true;
      saveBtn.textContent = "保存中…";
    }
    setEditStatus("");

    try {
      const resp = await fetch(`/api/study/books/${encodeURIComponent(String(editingBookId))}`, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": getCsrfToken()
        },
        body: JSON.stringify({
          title,
          author,
          tone: editSelectedTone,
          sync_paper: syncPaper,
          status: editSelectedStatus,
          reference_book_ids: editSelectedRefIds
        })
      });
      const payload = await resp.json().catch(() => ({}));
      if (!resp.ok || payload.status !== "success") {
        throw new Error(extractApiErrorMessage(resp, payload, "保存修改失败"));
      }

      if (payload.dashboard) {
        dashboardState = normalizeDashboard(payload.dashboard);
      } else {
        await refreshDashboardFromApi();
      }

      isSavingEdit = false;
      closeEditModal();
      renderAll();
      showToast(`已更新《${title}》藏书录`);
    } catch (error) {
      setEditStatus(error.message || "保存失败，请重试");
    } finally {
      isSavingEdit = false;
      if (saveBtn) {
        saveBtn.disabled = false;
        saveBtn.textContent = "保存修改";
      }
    }
  }

  async function handleDeleteBookClick() {
    if (!editingBookId || isSavingEdit) return;
    const delBtn = document.getElementById("deleteBookBtn");
    if (!delBtn) return;

    if (!delBtn.classList.contains("is-confirming")) {
      delBtn.classList.add("is-confirming");
      delBtn.textContent = "确认移出？再点一次";
      window.clearTimeout(deleteConfirmTimer);
      deleteConfirmTimer = window.setTimeout(() => {
        resetDeleteConfirm();
      }, 3600);
      return;
    }

    isSavingEdit = true;
    delBtn.disabled = true;
    delBtn.textContent = "移出中…";
    setEditStatus("");

    try {
      const resp = await fetch(`/api/study/books/${encodeURIComponent(String(editingBookId))}`, {
        method: "DELETE",
        headers: {
          "X-CSRF-Token": getCsrfToken()
        }
      });
      const payload = await resp.json().catch(() => ({}));
      if (!resp.ok || payload.status !== "success") {
        throw new Error(extractApiErrorMessage(resp, payload, "移出书架失败"));
      }

      if (payload.dashboard) {
        dashboardState = normalizeDashboard(payload.dashboard);
      } else {
        await refreshDashboardFromApi();
      }

      isSavingEdit = false;
      closeEditModal();
      renderAll();
      showToast("已将该卷从书架移出");
    } catch (error) {
      setEditStatus(error.message || "删除失败，请稍后重试");
      resetDeleteConfirm();
    } finally {
      isSavingEdit = false;
      delBtn.disabled = false;
    }
  }

  async function refreshDashboardFromApi() {
    const resp = await fetch("/api/study/books", {
      headers: { Accept: "application/json" }
    });
    const payload = await resp.json().catch(() => ({}));
    if (resp.ok && payload.status === "success" && payload.dashboard) {
      dashboardState = normalizeDashboard(payload.dashboard);
    }
  }

  // ============================================================
  // 7. 事件初始化
  // ============================================================
  function bindEvents() {
    // 筛选按钮
    document.querySelectorAll(".shelf-filter-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".shelf-filter-btn").forEach((item) => {
          item.classList.remove("is-active");
          item.setAttribute("aria-selected", "false");
        });
        btn.classList.add("is-active");
        btn.setAttribute("aria-selected", "true");
        activeFilter = btn.dataset.filter || "all";
        renderShelfGrid();
      });
    });

    // 上传弹窗
    const uploadModal = document.getElementById("uploadModal");
    document.getElementById("closeUploadModalBtn")?.addEventListener("click", closeUploadModal);
    document.getElementById("cancelUploadBtn")?.addEventListener("click", closeUploadModal);
    uploadModal?.addEventListener("click", (e) => {
      if (e.target === uploadModal) closeUploadModal();
    });

    const epubInput = document.getElementById("epubFileInput");
    epubInput?.addEventListener("change", () => {
      const file = epubInput.files && epubInput.files[0];
      if (file) applyPickedFile(file);
    });

    bindFileDropTarget(document.getElementById("uploadDropzone"), (file) => {
      applyPickedFile(file);
    });

    document.getElementById("applySuggestedTitleBtn")?.addEventListener("click", () => {
      const titleInput = document.getElementById("inputBookTitle");
      if (titleInput && suggestedTitleCache) {
        titleInput.value = suggestedTitleCache;
        titleInput.focus();
      }
    });

    document.querySelectorAll("#uploadTonePicker .tone-swatch-btn").forEach((btn) => {
      btn.addEventListener("click", () => selectUploadTone(btn.dataset.tone));
    });

    document.getElementById("uploadBookForm")?.addEventListener("submit", handleUploadSubmit);

    // 编辑弹窗
    const editModal = document.getElementById("editBookModal");
    document.getElementById("closeEditModalBtn")?.addEventListener("click", closeEditModal);
    document.getElementById("cancelEditBtn")?.addEventListener("click", closeEditModal);
    editModal?.addEventListener("click", (e) => {
      if (e.target === editModal) closeEditModal();
    });

    document.querySelectorAll("#editTonePicker .tone-swatch-btn").forEach((btn) => {
      btn.addEventListener("click", () => selectEditTone(btn.dataset.tone));
    });

    document.querySelectorAll("#editStatusSegs button").forEach((btn) => {
      btn.addEventListener("click", () => selectEditStatus(btn.dataset.status));
    });

    document.getElementById("editBookForm")?.addEventListener("submit", handleEditSubmit);
    document.getElementById("deleteBookBtn")?.addEventListener("click", handleDeleteBookClick);

    // Esc 关闭弹窗
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape") return;
      if (uploadModal && !uploadModal.hidden) closeUploadModal();
      if (editModal && !editModal.hidden) closeEditModal();
    });
  }

  function init() {
    const initial = readInitialDashboard();
    if (initial) {
      dashboardState = normalizeDashboard(initial);
    }
    bindEvents();
    renderAll();
  }

  document.addEventListener("DOMContentLoaded", init);
})();
