/**
 * static/js/poetry.js
 * 个人博客诗斋与今日诗笺（Warm Editorial Archive）专用交互脚本
 * 规范：零 Emoji、零赏析、双轨持久化、手势拖选隔离、3D 翻牌与标点分句
 */
(function () {
  "use strict";

  // ==========================================
  // 1. 常量与工具函数
  // ==========================================
  const PUNCT_REGEX = /[，。！？、；：\s\u3000\xa0\u200b,.\!?;:\"'“”‘’（）《》〈〉【】〔〕——……—·]/g;
  const CLAUSE_SPLIT_REGEX = /[^，。！？；]+[，。！？；]?/g;
  const GUEST_STORAGE_KEY = "silver_blog_poetry_guest_v2";
  const MAX_RECENT_SEEN = 200;
  const EFFECTIVE_DWELL_MS = 5000;
  const EFFECTIVE_SEEN_SOURCE = "poetry_hall";

  const DIMENSION_COEFFS = {
    style: 1.2,
    mood: 1.2,
    theme: 1.0,
    dynasty: 0.8
  };

  function getCsrfToken() {
    if (window.BLOG_CSRF_TOKEN) return window.BLOG_CSRF_TOKEN;
    const meta = document.querySelector('meta[name="csrf-token"]');
    if (meta && meta.content) return meta.content;
    const match = document.cookie.match(/(?:^|;\s*)(?:csrf_token|_csrf_token)=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  function showToast(message) {
    let toast = document.getElementById("toastNotice");
    if (!toast) {
      toast = document.createElement("div");
      toast.id = "toastNotice";
      toast.className = "poetry-toast";
      toast.innerHTML = '<span id="toastMessage"></span>';
      document.body.appendChild(toast);
    }
    const msgEl = toast.querySelector("#toastMessage") || toast;
    msgEl.textContent = message;
    toast.classList.add("is-show");
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => {
      toast.classList.remove("is-show");
    }, 2400);
  }

  function splitQuoteToClauses(containerEl, rawText) {
    if (!containerEl || !rawText) return;
    const text = String(rawText).trim();
    const matches = text.match(CLAUSE_SPLIT_REGEX);
    containerEl.innerHTML = "";
    if (matches && matches.length > 0) {
      matches.forEach(clause => {
        const span = document.createElement("span");
        span.className = "poetry-clause";
        span.textContent = clause;
        containerEl.appendChild(span);
      });
    } else {
      const span = document.createElement("span");
      span.className = "poetry-clause";
      span.textContent = text;
      containerEl.appendChild(span);
    }
  }

  function cleanExcerptText(text) {
    if (!text || typeof text !== "string") return "";
    return text.replace(/\s*\r?\n\s*/g, "").trim();
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderLineWithMarks(lineText, partialExcerpts) {
    if (!partialExcerpts || partialExcerpts.length === 0) {
      return escapeHtml(lineText);
    }
    const ranges = [];
    partialExcerpts.forEach(excText => {
      if (!excText || excText === lineText) return;
      let startIdx = 0;
      while (startIdx < lineText.length) {
        const idx = lineText.indexOf(excText, startIdx);
        if (idx === -1) break;
        ranges.push([idx, idx + excText.length]);
        startIdx = idx + excText.length;
      }
    });
    if (ranges.length === 0) {
      return escapeHtml(lineText);
    }
    ranges.sort((a, b) => a[0] - b[0] || b[1] - a[1]);
    const merged = [ranges[0]];
    for (let i = 1; i < ranges.length; i++) {
      const prev = merged[merged.length - 1];
      const curr = ranges[i];
      if (curr[0] <= prev[1]) {
        prev[1] = Math.max(prev[1], curr[1]);
      } else {
        merged.push(curr);
      }
    }
    let out = "";
    let cursor = 0;
    merged.forEach(([s, e]) => {
      if (s > cursor) out += escapeHtml(lineText.slice(cursor, s));
      out += `<mark class="verse-inline-mark">${escapeHtml(lineText.slice(s, e))}</mark>`;
      cursor = e;
    });
    if (cursor < lineText.length) out += escapeHtml(lineText.slice(cursor));
    return out;
  }

  function normalizeSeenCounts(rawCounts) {
    const cleaned = {};
    if (!rawCounts || typeof rawCounts !== "object" || Array.isArray(rawCounts)) {
      return cleaned;
    }
    Object.entries(rawCounts).forEach(([key, val]) => {
      const pid = typeof key === "string" ? key.trim() : "";
      const cnt = Number(val);
      if (pid && Number.isFinite(cnt) && cnt > 0) {
        cleaned[pid] = Math.floor(cnt);
      }
    });
    return cleaned;
  }

  function normalizeRecentSeenIds(rawIds, limit = MAX_RECENT_SEEN) {
    if (!Array.isArray(rawIds)) return [];
    const seen = new Set();
    const dedupReversed = [];
    for (let i = rawIds.length - 1; i >= 0; i--) {
      const pid = typeof rawIds[i] === "string" ? rawIds[i].trim() : "";
      if (pid && !seen.has(pid)) {
        seen.add(pid);
        dedupReversed.push(pid);
      }
    }
    dedupReversed.reverse();
    if (dedupReversed.length > limit) {
      return dedupReversed.slice(-limit);
    }
    return dedupReversed;
  }

  function getLocalDateString(nowMs = Date.now()) {
    const d = new Date(nowMs);
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function normalizeSeenDates(rawDates) {
    const cleaned = {};
    if (!rawDates || typeof rawDates !== "object" || Array.isArray(rawDates)) {
      return cleaned;
    }
    Object.entries(rawDates).forEach(([key, val]) => {
      const pid = typeof key === "string" ? key.trim() : "";
      const dateStr = typeof val === "string" ? val.trim() : "";
      if (pid && dateStr) {
        cleaned[pid] = dateStr;
      }
    });
    return cleaned;
  }

  function normalizeLikedMeters(rawMeters) {
    if (!Array.isArray(rawMeters)) return [];
    const seen = new Set();
    const out = [];
    rawMeters.forEach(item => {
      if (!item || typeof item !== "object") return;
      const tid = String(item.template_id || item.id || "").trim();
      if (!tid || seen.has(tid)) return;
      seen.add(tid);
      out.push({
        template_id: tid,
        name: String(item.name || tid).trim(),
        category: String(item.category || "").trim(),
        spec: String(item.spec || "").trim(),
        rhyme_desc: String(item.rhyme_desc || "").trim(),
        sample_poem_id: String(item.sample_poem_id || "").trim(),
        sample_label: String(item.sample_label || "").trim(),
        saved_at: String(item.saved_at || "").trim()
      });
    });
    return out;
  }

  const RING_VARIANTS = ["is-v1", "is-v3", "is-v2", "is-v4"];
  const HALF_VARIANTS = ["is-half-a", "is-half-b"];

  function toneSvg(t, size = 10) {
    if (t === "P") {
      return `<svg viewBox="0 0 12 12" width="${size}" height="${size}" aria-hidden="true"><circle cx="6" cy="6" r="4.1" fill="none" stroke="var(--meter-tone)" stroke-width="1.4"/></svg>`;
    }
    if (t === "Z") {
      return `<svg viewBox="0 0 12 12" width="${size}" height="${size}" aria-hidden="true"><circle cx="6" cy="6" r="4.2" fill="var(--meter-tone)"/></svg>`;
    }
    if (t === "M") {
      return `<svg viewBox="0 0 12 12" width="${size}" height="${size}" aria-hidden="true"><circle cx="6" cy="6" r="4.1" fill="none" stroke="var(--meter-mid)" stroke-width="1.3"/><path d="M6 1.9 A4.1 4.1 0 0 0 6 10.1 Z" fill="var(--meter-mid)"/></svg>`;
    }
    return "";
  }

  function brushRhymeRingHtml(rhymeColor, optional, seqIndex = 0) {
    const isInk = rhymeColor === "ink" || rhymeColor === "B";
    const variantCls = optional
      ? `is-optional ${HALF_VARIANTS[seqIndex % HALF_VARIANTS.length]}`
      : RING_VARIANTS[seqIndex % RING_VARIANTS.length];
    const cls = `rhyme-brush-ring ${isInk ? "rhyme-b" : "rhyme-a"} ${variantCls}`;
    return `<span class="${cls}" aria-hidden="true"></span>`;
  }

  function buildCharTipData(item, mode) {
    const ch = item && item.c ? String(item.c) : "";
    const parts = [];
    if (mode === "full_meter") {
      const toneName = item.t === "P" ? "必平" : item.t === "Z" ? "必仄" : item.t === "M" ? "可平可仄" : "";
      if (toneName) {
        parts.push(`谱律：${toneName}`);
      }
      if (item.r) {
        const rbTag = item.rb ? (item.shift ? `换韵·${item.rb}` : item.rb) : (item.shift ? "换韵" : "");
        const paren = rbTag ? `（${rbTag}）` : "";
        parts.push(`${item.opt ? "可押可不押" : "必押韵"}${paren}`);
      }
      if (item.a) {
        parts.push(`实读「${item.a}」`);
      }
    } else {
      if (item.a) {
        parts.push(`实读「${item.a}」`);
      }
      if (item.r) {
        const rbTag = item.rb ? (item.shift ? `换韵·${item.rb}` : item.rb) : (item.shift ? "换韵" : "");
        const paren = rbTag ? `（${rbTag}）` : "";
        parts.push(`押韵${paren}`);
      }
    }
    return {
      ch,
      desc: parts.join(" · ")
    };
  }

  function computeLineInlineMarkedIndices(lineText, partialExcerpts) {
    const marked = new Set();
    if (!lineText || !Array.isArray(partialExcerpts) || partialExcerpts.length === 0) {
      return marked;
    }
    partialExcerpts.forEach(excText => {
      if (!excText || excText === lineText) return;
      let startIdx = 0;
      while (startIdx < lineText.length) {
        const idx = lineText.indexOf(excText, startIdx);
        if (idx === -1) break;
        for (let k = idx; k < idx + excText.length; k++) {
          marked.add(k);
        }
        startIdx = idx + excText.length;
      }
    });
    return marked;
  }

  function buildDockLineRhymeNote(lineItems) {
    if (!Array.isArray(lineItems) || lineItems.length === 0) {
      return null;
    }
    const rhymes = lineItems.filter(item => item && item.r);
    if (rhymes.length === 0) {
      return null;
    }
    const last = rhymes[rhymes.length - 1];
    const hasShift = rhymes.some(item => Boolean(item.shift)) || last.rc === "ink";
    const isInk = last.rc === "ink" || last.r === "B";
    const toneLabel = last.t === "P" ? "平韵" : last.t === "Z" ? "仄韵" : "韵";
    let label = "";
    let isOptional = false;

    if (rhymes.length > 1 && rhymes[0].opt && !last.opt) {
      label = "首句可押 · 末必押";
    } else if (last.opt) {
      isOptional = true;
      label = hasShift ? "可押可不押 · 换韵" : "可押可不押";
    } else if (hasShift) {
      label = `必押 · 换${toneLabel}`;
    } else {
      label = `必押 · ${toneLabel}`;
    }

    return {
      label,
      isInk,
      isOptional
    };
  }

  function mergeSeenState(serverCounts, serverRecent, localCounts, localRecent, serverDates, localDates) {
    const sCounts = normalizeSeenCounts(serverCounts);
    const lCounts = normalizeSeenCounts(localCounts);
    const mergedCounts = { ...sCounts };
    Object.entries(lCounts).forEach(([pid, cnt]) => {
      mergedCounts[pid] = Math.max(mergedCounts[pid] || 0, cnt);
    });

    const baseRecent = normalizeRecentSeenIds(serverRecent);
    const baseSet = new Set(baseRecent);
    const lRecent = normalizeRecentSeenIds(localRecent);
    const localNewer = lRecent.filter(
      pid => !baseSet.has(pid) || (lCounts[pid] || 0) > (sCounts[pid] || 0)
    );
    const mergedRecent = normalizeRecentSeenIds(baseRecent.concat(localNewer));

    const sDates = normalizeSeenDates(serverDates);
    const lDates = normalizeSeenDates(localDates);
    const mergedDates = { ...sDates };
    Object.entries(lDates).forEach(([pid, dStr]) => {
      if (!mergedDates[pid] || dStr > mergedDates[pid]) {
        mergedDates[pid] = dStr;
      }
    });

    return {
      seen_counts: mergedCounts,
      recent_seen_ids: mergedRecent,
      seen_dates: mergedDates
    };
  }

  // ==========================================
  // 2. 数据层与 API 客户端
  // ==========================================
  class PoetryDataClient {
    constructor(isAuthenticated) {
      this.isAuthenticated = isAuthenticated;
      this.baseUrl = "/api/poetry";
      this._memoryPrefs = null;
      this._meterCache = new Map();
      this._templateCache = new Map();
    }

    async _fetch(url, options = {}) {
      const headers = {
        "Content-Type": "application/json",
        "X-CSRF-Token": getCsrfToken(),
        ...(options.headers || {})
      };
      return fetch(url, { ...options, headers });
    }

    async getDataset() {
      try {
        const res = await this._fetch(`${this.baseUrl}/dataset`);
        if (!res.ok) throw new Error("HTTP " + res.status);
        const data = await res.json();
        if (data.status === "success") {
          try {
            localStorage.setItem("poetry_dataset_cache_v2", JSON.stringify(data));
          } catch (e) {}
          return data;
        }
      } catch (e) {
        try {
          const cached = localStorage.getItem("poetry_dataset_cache_v2");
          if (cached) return JSON.parse(cached);
        } catch (err) {}
      }
      return null;
    }

    async getPreferences() {
      const local = this.getLocalPreferences();
      if (!this.isAuthenticated) {
        return local;
      }
      try {
        const res = await this._fetch(`${this.baseUrl}/preferences`);
        if (!res.ok) throw new Error("HTTP " + res.status);
        const serverPrefs = await res.json();

        // 仅保留本地经有效停留(带有 seen_dates)记录的条目参与合并，避免旧版无门槛 view 缓存污染服务端权威状态
        const localSeenDates = normalizeSeenDates(local.seen_dates);
        const validLocalCounts = {};
        Object.entries(normalizeSeenCounts(local.seen_counts)).forEach(([pid, cnt]) => {
          if (localSeenDates[pid]) {
            validLocalCounts[pid] = cnt;
          }
        });
        const validLocalRecent = normalizeRecentSeenIds(local.recent_seen_ids).filter(
          pid => Boolean(localSeenDates[pid])
        );

        const merged = mergeSeenState(
          serverPrefs.seen_counts,
          serverPrefs.recent_seen_ids,
          validLocalCounts,
          validLocalRecent,
          serverPrefs.seen_dates,
          localSeenDates
        );
        serverPrefs.seen_counts = merged.seen_counts;
        serverPrefs.recent_seen_ids = merged.recent_seen_ids;
        serverPrefs.seen_dates = merged.seen_dates;
        local.seen_counts = { ...merged.seen_counts };
        local.recent_seen_ids = merged.recent_seen_ids.slice();
        local.seen_dates = { ...merged.seen_dates };
        this.saveLocalPreferences(local);
        return serverPrefs;
      } catch (e) {
        return local;
      }
    }

    getLocalPreferences() {
      let parsed = null;
      try {
        const raw = localStorage.getItem(GUEST_STORAGE_KEY);
        if (raw) parsed = JSON.parse(raw);
      } catch (e) {}
      if (!parsed && this._memoryPrefs) {
        parsed = this._memoryPrefs;
      }
      const base = (parsed && typeof parsed === "object" && !Array.isArray(parsed)) ? parsed : {};
      return {
        liked_poem_ids: Array.isArray(base.liked_poem_ids) ? base.liked_poem_ids.slice() : [],
        liked_excerpts: Array.isArray(base.liked_excerpts) ? base.liked_excerpts.slice() : [],
        liked_meters: normalizeLikedMeters(base.liked_meters),
        tag_weights: (base.tag_weights && typeof base.tag_weights === "object" && !Array.isArray(base.tag_weights))
          ? { ...base.tag_weights }
          : {},
        seen_counts: normalizeSeenCounts(base.seen_counts),
        recent_seen_ids: normalizeRecentSeenIds(base.recent_seen_ids),
        seen_dates: normalizeSeenDates(base.seen_dates)
      };
    }

    saveLocalPreferences(prefs) {
      const normalized = {
        liked_poem_ids: Array.isArray(prefs && prefs.liked_poem_ids) ? prefs.liked_poem_ids.slice() : [],
        liked_excerpts: Array.isArray(prefs && prefs.liked_excerpts) ? prefs.liked_excerpts.slice() : [],
        liked_meters: normalizeLikedMeters(prefs && prefs.liked_meters),
        tag_weights: (prefs && prefs.tag_weights && typeof prefs.tag_weights === "object" && !Array.isArray(prefs.tag_weights))
          ? { ...prefs.tag_weights }
          : {},
        seen_counts: normalizeSeenCounts(prefs && prefs.seen_counts),
        recent_seen_ids: normalizeRecentSeenIds(prefs && prefs.recent_seen_ids),
        seen_dates: normalizeSeenDates(prefs && prefs.seen_dates)
      };
      this._memoryPrefs = normalized;
      try {
        localStorage.setItem(GUEST_STORAGE_KEY, JSON.stringify(normalized));
      } catch (e) {}
    }

    recordEffectiveDwell(poemId, dwellSeconds = 5, onSynced = null) {
      const pid = typeof poemId === "string" ? poemId.trim() : "";
      const secs = Number(dwellSeconds);
      if (!pid || !Number.isFinite(secs) || secs < 5) {
        return null;
      }

      const todayStr = getLocalDateString();
      const local = this.getLocalPreferences();
      const seenCounts = normalizeSeenCounts(local.seen_counts);
      const seenDates = normalizeSeenDates(local.seen_dates);
      let recentSeenIds = normalizeRecentSeenIds(local.recent_seen_ids);

      const alreadyCountedToday = seenDates[pid] === todayStr;
      if (!alreadyCountedToday) {
        seenCounts[pid] = (seenCounts[pid] || 0) + 1;
        recentSeenIds = normalizeRecentSeenIds(
          recentSeenIds.filter(id => id !== pid).concat([pid])
        );
        seenDates[pid] = todayStr;
        local.seen_counts = seenCounts;
        local.recent_seen_ids = recentSeenIds;
        local.seen_dates = seenDates;
        this.saveLocalPreferences(local);
      }

      if (this.isAuthenticated) {
        try {
          const reqPromise = this._fetch(`${this.baseUrl}/interaction`, {
            method: "POST",
            keepalive: true,
            body: JSON.stringify({
              poem_id: pid,
              action: "dwell",
              details: {
                dwell_seconds: secs,
                source: EFFECTIVE_SEEN_SOURCE
              }
            })
          });
          if (reqPromise && typeof reqPromise.then === "function") {
            reqPromise
              .then(res => (res && res.ok ? res.json() : null))
              .then(serverData => {
                if (!serverData || typeof serverData !== "object" || !serverData.seen_counts) {
                  return;
                }
                const latestLocal = this.getLocalPreferences();
                const merged = mergeSeenState(
                  serverData.seen_counts,
                  serverData.recent_seen_ids,
                  latestLocal.seen_counts,
                  latestLocal.recent_seen_ids,
                  serverData.seen_dates,
                  latestLocal.seen_dates
                );
                latestLocal.seen_counts = merged.seen_counts;
                latestLocal.recent_seen_ids = merged.recent_seen_ids;
                latestLocal.seen_dates = merged.seen_dates;
                this.saveLocalPreferences(latestLocal);
                if (typeof onSynced === "function") {
                  onSynced({
                    seen_counts: { ...merged.seen_counts },
                    recent_seen_ids: merged.recent_seen_ids.slice(),
                    seen_dates: { ...merged.seen_dates }
                  });
                }
              })
              .catch(() => {});
          }
        } catch (e) {}
      }

      return {
        seen_counts: { ...seenCounts },
        recent_seen_ids: recentSeenIds.slice(),
        seen_dates: { ...seenDates },
        counted_as_seen: !alreadyCountedToday,
        already_counted_today: alreadyCountedToday
      };
    }

    async togglePoemLike(poem, willLike) {
      const action = willLike ? "like" : "unlike";
      let serverPersisted = false;
      try {
        const res = await this._fetch(`${this.baseUrl}/like`, {
          method: "POST",
          body: JSON.stringify({ poem_id: poem.id, action, tags: poem.tags || {} })
        });
        if (res.ok) {
          const data = await res.json();
          serverPersisted = Boolean(data && data.persisted);
        }
      } catch (e) {
        if (this.isAuthenticated) console.warn("Server like error:", e);
      }

      if (this.isAuthenticated || serverPersisted) {
        try {
          const serverRes = await this._fetch(`${this.baseUrl}/preferences`);
          if (serverRes.ok) return await serverRes.json();
        } catch (e) {}
      }

      const local = this.getLocalPreferences();
      const set = new Set(local.liked_poem_ids || []);
      if (willLike) set.add(poem.id);
      else set.delete(poem.id);
      local.liked_poem_ids = Array.from(set);

      local.tag_weights = local.tag_weights || {};
      if (poem.tags) {
        Object.entries(poem.tags).forEach(([dim, val]) => {
          if (!val) return;
          const delta = (willLike ? 2.0 : -2.0) * (DIMENSION_COEFFS[dim] || 1.0);
          local.tag_weights[val] = Math.max(0, (local.tag_weights[val] || 0) + delta);
        });
      }
      this.saveLocalPreferences(local);
      return local;
    }

    async toggleExcerptLike(poem, text, willLike) {
      const action = willLike ? "like" : "unlike";
      let serverPersisted = false;
      try {
        const res = await this._fetch(`${this.baseUrl}/excerpt_like`, {
          method: "POST",
          body: JSON.stringify({ poem_id: poem.id, text, action, tags: poem.tags || {} })
        });
        if (res.ok) {
          const data = await res.json();
          serverPersisted = Boolean(data && data.persisted);
        }
      } catch (e) {
        if (this.isAuthenticated) console.warn("Server excerpt error:", e);
      }

      if (this.isAuthenticated || serverPersisted) {
        try {
          const serverRes = await this._fetch(`${this.baseUrl}/preferences`);
          if (serverRes.ok) return await serverRes.json();
        } catch (e) {}
      }

      const local = this.getLocalPreferences();
      local.liked_excerpts = local.liked_excerpts || [];
      if (willLike) {
        const exists = local.liked_excerpts.some(item => item.poem_id === poem.id && item.text === text);
        if (!exists) {
          local.liked_excerpts.unshift({
            poem_id: poem.id,
            text,
            poem_title: poem.title,
            title: poem.title,
            poem_author: poem.author,
            author: poem.author,
            dynasty: poem.dynasty,
            timestamp: new Date().toISOString()
          });
        }
      } else {
        local.liked_excerpts = local.liked_excerpts.filter(item => !(item.poem_id === poem.id && item.text === text));
      }

      local.tag_weights = local.tag_weights || {};
      if (poem.tags) {
        Object.entries(poem.tags).forEach(([dim, val]) => {
          if (!val) return;
          const delta = (willLike ? 1.0 : -1.0) * (DIMENSION_COEFFS[dim] || 1.0);
          local.tag_weights[val] = Math.max(0, (local.tag_weights[val] || 0) + delta);
        });
      }
      this.saveLocalPreferences(local);
      return local;
    }

    recordInteraction(poemId, action, details = null) {
      if (!this.isAuthenticated) return;
      try {
        const body = { poem_id: poemId, action };
        if (details && typeof details === "object") {
          body.details = details;
        }
        this._fetch(`${this.baseUrl}/interaction`, {
          method: "POST",
          keepalive: true,
          body: JSON.stringify(body)
        }).catch(() => {});
      } catch (e) {}
    }

    async getDailyPoem() {
      try {
        const res = await this._fetch(`${this.baseUrl}/daily`);
        if (!res.ok) throw new Error("HTTP " + res.status);
        return await res.json();
      } catch (e) {
        return null;
      }
    }

    async getPoemMeter(poemId) {
      const pid = String(poemId || "").trim();
      if (!pid) return null;
      if (this._meterCache.has(pid)) {
        return this._meterCache.get(pid);
      }
      try {
        const res = await this._fetch(`${this.baseUrl}/meter/${encodeURIComponent(pid)}`);
        if (!res.ok) return null;
        const data = await res.json();
        if (data && data.status === "success" && data.meter) {
          const payload = {
            poem_id: data.poem_id || pid,
            meter: data.meter,
            template: data.template || null
          };
          this._meterCache.set(pid, payload);
          if (payload.template && payload.template.id) {
            this._templateCache.set(payload.template.id, payload.template);
          }
          return payload;
        }
      } catch (e) {}
      return null;
    }

    async getMeterTemplate(templateId) {
      const tid = String(templateId || "").trim();
      if (!tid) return null;
      if (this._templateCache.has(tid)) {
        return this._templateCache.get(tid);
      }
      try {
        const res = await this._fetch(`${this.baseUrl}/meter_templates?template_id=${encodeURIComponent(tid)}`);
        if (!res.ok) return null;
        const data = await res.json();
        if (data && data.status === "success" && data.template) {
          this._templateCache.set(tid, data.template);
          return data.template;
        }
      } catch (e) {}
      return null;
    }

    async toggleMeterLike(templateSummary, willLike) {
      const tid = String((templateSummary && (templateSummary.template_id || templateSummary.id)) || "").trim();
      if (!tid) return this.getLocalPreferences();
      const action = willLike ? "like" : "unlike";
      let serverPersisted = false;
      let serverData = null;

      try {
        const res = await this._fetch(`${this.baseUrl}/meter_like`, {
          method: "POST",
          body: JSON.stringify({ template_id: tid, action })
        });
        if (res.ok) {
          serverData = await res.json();
          serverPersisted = Boolean(serverData && serverData.persisted);
        }
      } catch (e) {
        if (this.isAuthenticated) console.warn("Server meter like error:", e);
      }

      if (serverPersisted && serverData && Array.isArray(serverData.liked_meters)) {
        return serverData;
      }
      if (this.isAuthenticated || serverPersisted) {
        try {
          const serverRes = await this._fetch(`${this.baseUrl}/preferences`);
          if (serverRes.ok) return await serverRes.json();
        } catch (e) {}
      }

      const local = this.getLocalPreferences();
      const currentList = normalizeLikedMeters(local.liked_meters);
      if (willLike) {
        const meta = (serverData && serverData.template) || templateSummary || {};
        const entry = {
          template_id: tid,
          name: String(meta.name || tid).trim(),
          category: String(meta.category || "").trim(),
          spec: String(meta.spec || "").trim(),
          rhyme_desc: String(meta.rhyme_desc || "").trim(),
          sample_poem_id: String(meta.sample_poem_id || "").trim(),
          sample_label: String(meta.sample_label || "").trim(),
          saved_at: new Date().toISOString()
        };
        local.liked_meters = [entry].concat(currentList.filter(item => item.template_id !== tid));
      } else {
        local.liked_meters = currentList.filter(item => item.template_id !== tid);
      }
      this.saveLocalPreferences(local);
      return local;
    }

    async getSalonThread(poemId, jobId = "") {
      const params = [];
      if (poemId) params.push(`poem_id=${encodeURIComponent(poemId)}`);
      if (jobId) params.push(`job_id=${encodeURIComponent(jobId)}`);
      const query = params.length ? `?${params.join("&")}` : "";
      try {
        const res = await this._fetch(`${this.baseUrl}/salon/thread${query}`);
        if (!res.ok) throw new Error("HTTP " + res.status);
        return await res.json();
      } catch (e) {
        return {
          status: "success",
          poem_id: poemId || "",
          messages: [],
          memory_count: 0,
          upstream_offline: true
        };
      }
    }

    async postSalonChat(payload) {
      const res = await this._fetch(`${this.baseUrl}/salon/chat`, {
        method: "POST",
        body: JSON.stringify(payload)
      });
      let data = null;
      try {
        data = await res.json();
      } catch (e) {
        data = null;
      }
      if (!res.ok) {
        const err = new Error((data && data.message) ? data.message : "诗斋茶炉暂未生火，请稍后再试");
        err.status = res.status;
        throw err;
      }
      return data;
    }
  }

  // ==========================================
  // 3. 抽样推荐与口味评估算法
  // ==========================================
  function pickNextPoem(pool, currentPoemId, tagWeights, seenState) {
    if (!pool || pool.length === 0) return null;
    if (pool.length === 1) return pool[0];

    const candidates = pool.filter(p => p.id !== currentPoemId);
    if (candidates.length === 0) return pool[0];
    if (candidates.length === 1) return candidates[0];

    let activeCandidates = candidates;
    let applyDecay = false;
    let seenCounts = {};
    let likedSet = new Set();

    if (seenState && seenState.seenCounts) {
      seenCounts = normalizeSeenCounts(seenState.seenCounts);
      const recentSeenIds = Array.isArray(seenState.recentSeenIds) ? seenState.recentSeenIds : [];
      if (seenState.likedPoemIds instanceof Set) {
        likedSet = seenState.likedPoemIds;
      } else if (Array.isArray(seenState.likedPoemIds)) {
        likedSet = new Set(seenState.likedPoemIds);
      }

      const unseen = candidates.filter(p => !(seenCounts[p.id] > 0));
      if (unseen.length > 0) {
        if (unseen.length === 1) return unseen[0];
        activeCandidates = unseen;
      } else {
        const candidateIdSet = new Set(candidates.map(p => p.id));
        const recentInPool = normalizeRecentSeenIds(recentSeenIds, recentSeenIds.length)
          .filter(id => candidateIdSet.has(id));
        const k = Math.min(recentInPool.length, Math.floor((candidates.length - 1) / 2));
        const recentExcludeSet = new Set(k > 0 ? recentInPool.slice(-k) : []);
        const filtered = candidates.filter(p => !recentExcludeSet.has(p.id));
        activeCandidates = filtered.length > 0 ? filtered : candidates;
        applyDecay = true;
      }
    }

    const scored = activeCandidates.map(poem => {
      let score = 0;
      if (poem.tags && tagWeights) {
        Object.entries(poem.tags).forEach(([dim, val]) => {
          const w = tagWeights[val] || 0;
          const coeff = DIMENSION_COEFFS[dim] || 1.0;
          score += w * coeff;
        });
      }
      return { poem, score };
    });

    const maxScore = scored.reduce((m, item) => Math.max(m, item.score), -Infinity);
    const weights = scored.map(item => {
      const baseWeight = Math.exp((item.score - maxScore) / 2.0);
      if (!applyDecay) return baseWeight;
      const seenCount = Math.max(1, Number(seenCounts[item.poem.id]) || 1);
      const decayFactor = likedSet.has(item.poem.id) ? 0.55 : 0.25;
      return baseWeight * Math.pow(decayFactor, seenCount);
    });

    let totalWeight = weights.reduce((sum, v) => sum + v, 0);
    let finalWeights = weights;

    if (!(totalWeight > 0) || !Number.isFinite(totalWeight)) {
      const logWeights = scored.map(item => {
        const baseLog = (item.score - maxScore) / 2.0;
        if (!applyDecay) return baseLog;
        const seenCount = Math.max(1, Number(seenCounts[item.poem.id]) || 1);
        const decayFactor = likedSet.has(item.poem.id) ? 0.55 : 0.25;
        return baseLog + seenCount * Math.log(decayFactor);
      });
      const maxLog = logWeights.reduce((m, v) => Math.max(m, v), -Infinity);
      finalWeights = logWeights.map(lw => Math.exp(lw - maxLog));
      totalWeight = finalWeights.reduce((sum, v) => sum + v, 0);
    }

    const rand = Math.random() * totalWeight;
    let accum = 0;
    for (let i = 0; i < scored.length; i++) {
      accum += finalWeights[i];
      if (rand <= accum) {
        return scored[i].poem;
      }
    }
    return activeCandidates[0];
  }

  function generateTasteDescription(tagWeights, isGuest) {
    if (!tagWeights || Object.keys(tagWeights).length === 0) {
      return "字面澄澈如水洗，意象清丽如画。";
    }
    const entries = Object.entries(tagWeights).filter(([_, w]) => w > 0);
    if (entries.length === 0) {
      return "字面澄澈如水洗，意象清丽如画。";
    }
    entries.sort((a, b) => b[1] - a[1]);
    const topTags = entries.slice(0, 2).map(e => e[0]).join(" · ");
    const guestNotice = isGuest ? "（当前为访客本地暂存）" : "";
    return `近期常驻于「${topTags}」之间。${guestNotice}`;
  }

  // ==========================================
  // 3.5 可见停留追踪器 (PoemDwellTracker)
  // ==========================================
  class PoemDwellTracker {
    constructor(options = {}) {
      this.thresholdMs = (typeof options.thresholdMs === "number" && options.thresholdMs > 0)
        ? options.thresholdMs
        : EFFECTIVE_DWELL_MS;
      this.onEffectiveDwell = typeof options.onEffectiveDwell === "function"
        ? options.onEffectiveDwell
        : null;
      this.now = typeof options.now === "function" ? options.now : () => Date.now();
      this.isVisible = typeof options.isVisible === "function"
        ? options.isVisible
        : () => (typeof document === "undefined" ? true : document.visibilityState === "visible");
      this.setTimer = typeof options.setTimer === "function"
        ? options.setTimer
        : (fn, ms) => setTimeout(fn, ms);
      this.clearTimer = typeof options.clearTimer === "function"
        ? options.clearTimer
        : (id) => clearTimeout(id);
      this.doc = options.doc !== undefined
        ? options.doc
        : (typeof document !== "undefined" ? document : null);
      this.win = options.win !== undefined
        ? options.win
        : (typeof window !== "undefined" ? window : null);

      this.currentPoemId = null;
      this.accumulatedMs = 0;
      this.visibleSince = null;
      this.timerId = null;
      this.reportedPoemIds = new Set();
      this._destroyed = false;

      this._onVisibilityChange = () => this.onVisibilityChange();
      this._onPageHide = () => this.flush();

      if (this.doc && typeof this.doc.addEventListener === "function") {
        this.doc.addEventListener("visibilitychange", this._onVisibilityChange);
      }
      if (this.win && typeof this.win.addEventListener === "function") {
        this.win.addEventListener("pagehide", this._onPageHide);
      }
    }

    _clearTimer() {
      if (this.timerId !== null && this.timerId !== undefined) {
        this.clearTimer(this.timerId);
        this.timerId = null;
      }
    }

    _accumulateNow() {
      if (this.visibleSince !== null) {
        const elapsed = Math.max(0, this.now() - this.visibleSince);
        this.accumulatedMs += elapsed;
        this.visibleSince = null;
      }
    }

    _triggerIfQualified() {
      if (!this.currentPoemId || this.reportedPoemIds.has(this.currentPoemId)) {
        return false;
      }
      if (this.accumulatedMs < this.thresholdMs) {
        return false;
      }
      const pid = this.currentPoemId;
      const dwellSeconds = Math.max(
        Math.ceil(this.thresholdMs / 1000),
        Math.floor(this.accumulatedMs / 1000)
      );
      this.reportedPoemIds.add(pid);
      this._clearTimer();
      this.visibleSince = null;
      if (this.onEffectiveDwell) {
        this.onEffectiveDwell(pid, dwellSeconds);
      }
      return true;
    }

    _scheduleTimer() {
      this._clearTimer();
      if (this._destroyed || !this.currentPoemId || this.reportedPoemIds.has(this.currentPoemId)) {
        return;
      }
      if (!this.isVisible()) {
        return;
      }
      if (this.visibleSince === null) {
        this.visibleSince = this.now();
      }
      const remaining = Math.max(0, this.thresholdMs - this.accumulatedMs);
      const targetPoemId = this.currentPoemId;
      this.timerId = this.setTimer(() => {
        this.timerId = null;
        if (this._destroyed || this.currentPoemId !== targetPoemId) return;
        this._accumulateNow();
        if (!this._triggerIfQualified() && this.isVisible()) {
          this.visibleSince = this.now();
          this._scheduleTimer();
        }
      }, remaining);
    }

    trackPoem(poemId) {
      if (this._destroyed) return;
      const pid = typeof poemId === "string" ? poemId.trim() : "";
      if (this.currentPoemId && this.currentPoemId !== pid) {
        this.flush();
      }
      if (this.currentPoemId === pid && pid) {
        if (!this.reportedPoemIds.has(pid) && this.isVisible() && this.timerId === null) {
          this._scheduleTimer();
        }
        return;
      }
      this._clearTimer();
      this.currentPoemId = pid || null;
      this.accumulatedMs = 0;
      this.visibleSince = null;

      if (!this.currentPoemId || this.reportedPoemIds.has(this.currentPoemId)) {
        return;
      }
      if (this.isVisible()) {
        this.visibleSince = this.now();
        this._scheduleTimer();
      }
    }

    onVisibilityChange() {
      if (this._destroyed || !this.currentPoemId || this.reportedPoemIds.has(this.currentPoemId)) {
        return;
      }
      if (!this.isVisible()) {
        this._accumulateNow();
        this._clearTimer();
        this._triggerIfQualified();
      } else {
        if (this.visibleSince === null) {
          this.visibleSince = this.now();
        }
        this._scheduleTimer();
      }
    }

    flush() {
      if (this._destroyed || !this.currentPoemId) return false;
      if (this.isVisible() || this.visibleSince !== null) {
        this._accumulateNow();
      }
      this._clearTimer();
      return this._triggerIfQualified();
    }

    destroy() {
      this._destroyed = true;
      this._clearTimer();
      this.visibleSince = null;
      if (this.doc && typeof this.doc.removeEventListener === "function") {
        this.doc.removeEventListener("visibilitychange", this._onVisibilityChange);
      }
      if (this.win && typeof this.win.removeEventListener === "function") {
        this.win.removeEventListener("pagehide", this._onPageHide);
      }
    }
  }

  // ==========================================
  // 4. 首页侧边栏控制器 (SidebarPoetryCard)
  // ==========================================
  class SidebarPoetryCard {
    constructor(rootEl, apiClient) {
      this.root = rootEl;
      this.api = apiClient;
      this.dataset = null;
      this.currentPoem = null;
      this.likedPoemIds = new Set();
      this.tagWeights = {};
      this.seenCounts = {};
      this.recentSeenIds = [];

      this.innerGrid = rootEl.querySelector("#sidebarCardInner");
      this.switchBtn = rootEl.querySelector("#sidebarSwitchBtn");
      this.quoteLines = rootEl.querySelector("#sidebarQuoteLines");
      this.authorEl = rootEl.querySelector("#sidebarAuthor");
      this.badgeEl = rootEl.querySelector("#sidebarBadge");
      this.likeBtn = rootEl.querySelector("#sidebarLikeBtn");
      this.backLikeBtn = rootEl.querySelector("#sidebarBackLikeBtn");
      this.backTitle = rootEl.querySelector("#sidebarBackTitle");
      this.backAuthor = rootEl.querySelector("#sidebarBackAuthor");
      this.versesFull = rootEl.querySelector("#sidebarPoemFull");
      this.enterHallLink = rootEl.querySelector("#sidebarEnterHallLink");

      this.isFlipped = false;
      this.pointerStartX = 0;
      this.pointerStartY = 0;

      this.init();
    }

    async init() {
      this.dataset = await this.api.getDataset();
      const prefs = await this.api.getPreferences();
      this.likedPoemIds = new Set(prefs.liked_poem_ids || []);
      this.tagWeights = prefs.tag_weights || {};
      this.seenCounts = normalizeSeenCounts(prefs.seen_counts);
      this.recentSeenIds = normalizeRecentSeenIds(prefs.recent_seen_ids);

      if (this.dataset && this.dataset.poems) {
        const firstId = this.likeBtn ? this.likeBtn.getAttribute("data-poem-id") : null;
        this.currentPoem = this.dataset.poems.find(p => p.id === firstId) || this.dataset.poems[0];
      }

      this.bindEvents();
      if (this.currentPoem) {
        this.render(this.currentPoem);
      }
    }

    bindEvents() {
      if (this.switchBtn) {
        this.switchBtn.addEventListener("click", e => {
          e.stopPropagation();
          this.switchNext();
        });
      }

      const handleLike = async e => {
        e.stopPropagation();
        if (!this.currentPoem) return;
        const willLike = !this.likedPoemIds.has(this.currentPoem.id);
        if (willLike) this.likedPoemIds.add(this.currentPoem.id);
        else this.likedPoemIds.delete(this.currentPoem.id);

        this.updateLikeButtons(willLike);
        showToast(willLike ? "已喜欢此诗" : "已取消喜欢");
        const updated = await this.api.togglePoemLike(this.currentPoem, willLike);
        if (updated && Array.isArray(updated.liked_poem_ids)) {
          this.likedPoemIds = new Set(updated.liked_poem_ids);
          this.updateLikeButtons(this.likedPoemIds.has(this.currentPoem.id));
        }
        if (updated && updated.tag_weights) this.tagWeights = updated.tag_weights;
      };

      if (this.likeBtn) this.likeBtn.addEventListener("click", handleLike);
      if (this.backLikeBtn) this.backLikeBtn.addEventListener("click", handleLike);

      // 翻转按钮专属监听（避免与 pointerup 叠加双触发）
      const flipBtn = this.root.querySelector("#sidebarFlipBtn");
      if (flipBtn) flipBtn.addEventListener("click", e => { e.stopPropagation(); this.toggleFlip(); });
      const flipBackBtn = this.root.querySelector("#sidebarFlipBackBtn");
      if (flipBackBtn) flipBackBtn.addEventListener("click", e => { e.stopPropagation(); this.toggleFlip(); });

      // 纸面热区点击翻转（带手势与选区隔离）
      this.root.querySelectorAll("[data-side-flip-trigger]").forEach(el => {
        el.addEventListener("pointerdown", e => {
          this.pointerStartX = e.clientX;
          this.pointerStartY = e.clientY;
        });

        el.addEventListener("pointerup", e => {
          if (e.target.closest("button, a")) return;
          const dx = Math.abs(e.clientX - this.pointerStartX);
          const dy = Math.abs(e.clientY - this.pointerStartY);
          if (dx > 8 || dy > 8) return;

          const sel = window.getSelection();
          if (sel && sel.toString().trim().length > 0) return;

          this.toggleFlip();
        });
      });
    }

    toggleFlip() {
      this.isFlipped = !this.isFlipped;
      if (this.innerGrid) {
        this.innerGrid.classList.toggle("is-flipped", this.isFlipped);
      }
      if (this.currentPoem) {
        this.api.recordInteraction(this.currentPoem.id, "flip");
      }
    }

    switchNext() {
      if (!this.dataset || !this.dataset.poems) return;
      const next = pickNextPoem(
        this.dataset.poems,
        this.currentPoem ? this.currentPoem.id : null,
        this.tagWeights,
        {
          seenCounts: this.seenCounts,
          recentSeenIds: this.recentSeenIds,
          likedPoemIds: this.likedPoemIds
        }
      );
      if (!next) return;
      this.currentPoem = next;
      this.render(next);
      showToast("已呈上新的一阕");
    }

    render(poem) {
      if (!poem) return;

      if (this.quoteLines) {
        splitQuoteToClauses(this.quoteLines, poem.highlight);
      }
      if (this.authorEl) {
        this.authorEl.textContent = `${poem.dynasty} · ${poem.author}〈${poem.cipai || poem.title}〉`;
      }
      if (this.badgeEl) {
        this.badgeEl.hidden = !poem.is_handwritten;
      }

      if (this.backTitle) this.backTitle.textContent = `《${poem.title}》`;
      if (this.backAuthor) this.backAuthor.textContent = `${poem.dynasty} · ${poem.author}`;
      if (this.versesFull) {
        this.versesFull.innerHTML = "";
        (poem.content || []).forEach(line => {
          const p = document.createElement("p");
          p.className = "poetry-side-line";
          p.textContent = line;
          this.versesFull.appendChild(p);
        });
      }

      if (this.enterHallLink) {
        this.enterHallLink.href = `/poetry?poem=${encodeURIComponent(poem.id)}`;
      }

      const isLiked = this.likedPoemIds.has(poem.id);
      this.updateLikeButtons(isLiked);
      if (this.likeBtn) this.likeBtn.setAttribute("data-poem-id", poem.id);
      if (this.backLikeBtn) this.backLikeBtn.setAttribute("data-poem-id", poem.id);
    }

    updateLikeButtons(isLiked) {
      [this.likeBtn, this.backLikeBtn].forEach(btn => {
        if (!btn) return;
        btn.classList.toggle("is-liked", isLiked);
        const label = btn.querySelector(".like-label");
        if (label) label.textContent = isLiked ? "已喜欢" : "喜欢";
      });
    }
  }

  // ==========================================
  // 4.5 诗斋夜话小窗控制器 (SalonController)
  // ==========================================
  function formatSalonTimestamp(rawTs) {
    if (!rawTs) return "";
    const str = String(rawTs).trim();
    if (!str) return "";
    if (/^\d{2}:\d{2}$/.test(str)) return str;
    const d = new Date(str);
    if (!Number.isNaN(d.getTime())) {
      const pad = n => String(n).padStart(2, "0");
      const now = new Date();
      const sameDay = d.getFullYear() === now.getFullYear() &&
        d.getMonth() === now.getMonth() &&
        d.getDate() === now.getDate();
      const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
      if (sameDay) return hm;
      return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}`;
    }
    return str.length > 16 ? str.slice(0, 16) : str;
  }

  function renderSalonMessageParagraphs(text, options = {}) {
    const showCursor = Boolean(options && options.streaming);
    const cursorHtml = showCursor ? '<span class="salon-stream-cursor" aria-hidden="true"></span>' : "";
    const raw = String(text || "").replace(/\r\n/g, "\n").trim();
    if (!raw) return `<p class="salon-msg-p">${cursorHtml}</p>`;
    const lines = raw.split(/\n+/).map(line => line.trim()).filter(Boolean);
    if (lines.length === 0) return `<p class="salon-msg-p">${escapeHtml(raw)}${cursorHtml}</p>`;
    return lines.map((line, idx) => {
      const suffix = (idx === lines.length - 1) ? cursorHtml : "";
      return `<p class="salon-msg-p">${escapeHtml(line)}${suffix}</p>`;
    }).join("");
  }

  class SalonController {
    constructor(panelEl, apiClient, options = {}) {
      this.panel = panelEl;
      this.api = apiClient;
      this.onBackToToday = typeof options.onBackToToday === "function" ? options.onBackToToday : null;

      this.todayPoemId = panelEl ? (panelEl.getAttribute("data-today-poem-id") || "") : "";
      this.currentPoemLabel = panelEl ? panelEl.querySelector("#salonCurrentPoemLabel") : null;
      this.btnBackToToday = panelEl ? panelEl.querySelector("#btnBackToTodayPoem") : null;
      this.memoryCountEl = panelEl ? panelEl.querySelector("#salonMemoryCount") : null;
      this.messagesList = panelEl ? panelEl.querySelector("#salonMessagesList") : null;
      this.emptyState = panelEl ? panelEl.querySelector("#salonEmptyState") : null;
      this.btnAskOpening = panelEl ? panelEl.querySelector("#btnSalonAskOpening") : null;
      this.composerForm = panelEl ? panelEl.querySelector("#salonComposerForm") : null;
      this.inputEl = panelEl ? panelEl.querySelector("#salonInput") : null;
      this.btnSend = panelEl ? panelEl.querySelector("#btnSalonSend") : null;

      this.currentPoem = null;
      this.messages = [];
      this.memoryCount = 0;
      this.upstreamOffline = false;
      this.isBusy = false;
      this._isComposing = false;
      this._loadSeq = 0;
      this._activeLoadedPoemId = null;
      this._pollTimer = null;
      this._slowHintTimer = null;
      this._eventSource = null;
      this._streamingArticle = null;
      this._pollSeq = 0;
      this.EventSourceCtor = Object.prototype.hasOwnProperty.call(options, "EventSource")
        ? options.EventSource
        : (typeof EventSource === "function" ? EventSource : null);
      this.streamBaseUrl = typeof options.streamBaseUrl === "string" && options.streamBaseUrl
        ? options.streamBaseUrl
        : "/api/poetry/salon/stream";
      this.pollIntervalMs = typeof options.pollIntervalMs === "number" && options.pollIntervalMs > 0
        ? options.pollIntervalMs
        : 350;
      this.slowHintDelayMs = typeof options.slowHintDelayMs === "number" && options.slowHintDelayMs >= 0
        ? options.slowHintDelayMs
        : 18000;
      this.maxPollMs = typeof options.maxPollMs === "number" && options.maxPollMs > 0
        ? options.maxPollMs
        : 260000;

      this.bindEvents();
    }

    clearPolling() {
      this._pollSeq += 1;
      if (this._pollTimer) {
        clearTimeout(this._pollTimer);
        this._pollTimer = null;
      }
      if (this._slowHintTimer) {
        clearTimeout(this._slowHintTimer);
        this._slowHintTimer = null;
      }
      if (this._eventSource) {
        try {
          this._eventSource.close();
        } catch (e) {}
        this._eventSource = null;
      }
    }

    setTodayPoemId(poemId) {
      if (poemId) {
        this.todayPoemId = poemId;
      }
      this.updateBackButtonVisibility();
    }

    updateBackButtonVisibility() {
      if (!this.btnBackToToday || !this.currentPoem) return;
      const shouldShow = Boolean(this.todayPoemId && this.currentPoem.id !== this.todayPoemId);
      this.btnBackToToday.hidden = !shouldShow;
    }

    bindEvents() {
      if (!this.panel) return;

      if (this.btnBackToToday) {
        this.btnBackToToday.addEventListener("click", () => {
          if (this.onBackToToday) this.onBackToToday();
        });
      }

      if (this.btnAskOpening) {
        this.btnAskOpening.addEventListener("click", () => {
          this.askOpening();
        });
      }

      if (this.composerForm) {
        this.composerForm.addEventListener("submit", e => {
          e.preventDefault();
          this.sendChat();
        });
      }

      if (this.inputEl) {
        this.inputEl.addEventListener("compositionstart", () => {
          this._isComposing = true;
        });
        this.inputEl.addEventListener("compositionend", () => {
          this._isComposing = false;
        });
        this.inputEl.addEventListener("keydown", e => {
          if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !this._isComposing && e.keyCode !== 229) {
            e.preventDefault();
            this.sendChat();
          }
        });
        this.inputEl.addEventListener("input", () => {
          this.inputEl.style.height = "auto";
          const nextHeight = Math.min(160, Math.max(46, this.inputEl.scrollHeight));
          this.inputEl.style.height = `${nextHeight}px`;
        });
      }
    }

    onPoemChanged(poem) {
      if (!this.panel || !poem) return;
      const isSamePoem = this._activeLoadedPoemId === poem.id;
      this.currentPoem = poem;

      if (this.currentPoemLabel) {
        this.currentPoemLabel.textContent = `正在共读 · ${poem.dynasty} · ${poem.author}〈${poem.title}〉`;
      }
      this.updateBackButtonVisibility();

      if (!isSamePoem) {
        this.clearPolling();
        this.setBusy(false, "chat");
        this._activeLoadedPoemId = poem.id;
        this.loadThread(poem.id);
      }
    }

    async loadThread(poemId) {
      if (!poemId) return;
      const seq = ++this._loadSeq;
      this.clearPolling();
      this.messages = [];
      this.upstreamOffline = false;
      this.renderMessages();

      const data = await this.api.getSalonThread(poemId);
      if (seq !== this._loadSeq || !this.currentPoem || this.currentPoem.id !== poemId) {
        return;
      }

      this.messages = this.extractMessagesList(data);
      if (data && typeof data.memory_count === "number") {
        this.memoryCount = data.memory_count;
      }
      this.upstreamOffline = Boolean(data && data.upstream_offline);
      this.updateMemoryBadge();

      if (data && data.pending === true) {
        const mode = this.messages.length === 0 ? "opening" : "chat";
        const pendingText = mode === "opening"
          ? "Argon 正在烹茶展卷……"
          : "Argon 正在细品字句……";
        const initialLiveText = typeof data.live_text === "string" ? data.live_text : "";
        const initialThought = typeof data.live_thought_summary === "string" ? data.live_thought_summary : "";
        const initialStage = typeof data.live_stage === "string" ? data.live_stage : "connecting";
        this.setBusy(true, mode);
        this.renderMessages([this.buildPendingMessage({
          liveText: initialLiveText,
          thoughtSummary: initialThought,
          stage: initialStage,
          fallbackText: pendingText
        })]);
        this.subscribeToJob({
          poemId,
          jobId: data.job_id || "",
          streamToken: data.stream_token || "",
          mode,
          prevMessages: this.messages.slice(),
          draftSnapshot: "",
          fromLoadThread: true,
          pendingText,
          slowPendingText: "Argon 正在翻检诗卷细品字句，请稍候片刻……",
          initialLiveText,
          initialThought,
          initialStage
        });
        return;
      }

      this.renderMessages();
    }

    buildPendingMessage(state) {
      const s = state || {};
      const liveText = typeof s.liveText === "string" ? s.liveText : "";
      const thoughtSummary = typeof s.thoughtSummary === "string" ? s.thoughtSummary.trim() : "";
      const fallbackText = s.fallbackText || "Argon 正在细品字句……";
      const hasLiveText = liveText.trim().length > 0;
      return {
        role: "assistant",
        content: hasLiveText ? liveText : fallbackText,
        thoughtSummary,
        stage: s.stage || (hasLiveText ? "streaming" : (thoughtSummary ? "thinking" : "connecting")),
        streaming: hasLiveText,
        timestamp: "",
        pending: true
      };
    }

    buildArticleInnerHtml(msg, isUser) {
      const isPending = Boolean(msg.pending);
      const isStreaming = Boolean(msg.streaming);
      const thoughtSummary = typeof msg.thoughtSummary === "string" ? msg.thoughtSummary.trim() : "";
      const rawContent = msg.content ?? msg.text ?? msg.message ?? "";
      const timeStr = formatSalonTimestamp(msg.timestamp || msg.created_at || msg.time);

      const authorHtml = isUser
        ? '<span class="salon-msg-author">主人</span>'
        : '<span class="salon-msg-author"><span class="cinnabar-dot" aria-hidden="true"></span><span>Argon · 诗斋</span></span>';
      const timeHtml = timeStr ? `<time class="salon-msg-time">${escapeHtml(timeStr)}</time>` : "";

      let thoughtHtml = "";
      if (isPending && !isUser && thoughtSummary) {
        thoughtHtml = `
          <div class="salon-thought-summary${isStreaming ? " is-settled" : ""}" role="status">
            <span class="salon-thought-dot" aria-hidden="true"></span>
            <span class="salon-thought-text">${escapeHtml(thoughtSummary)}</span>
          </div>
        `;
      }

      const showBody = !isPending || isStreaming || !thoughtSummary;
      const bodyHtml = showBody
        ? `<div class="salon-msg-body">${renderSalonMessageParagraphs(rawContent, { streaming: isStreaming })}</div>`
        : "";

      return `
        <header class="salon-msg-meta">
          ${authorHtml}
          ${timeHtml}
        </header>
        ${thoughtHtml}
        ${bodyHtml}
      `;
    }

    isScrollNearBottom() {
      if (!this.messagesList) return true;
      const ch = Number(this.messagesList.clientHeight || 0);
      if (!ch) return true;
      const sh = Number(this.messagesList.scrollHeight || 0);
      const st = Number(this.messagesList.scrollTop || 0);
      return (sh - st - ch) <= 72;
    }

    upsertPendingArticle(pendingState) {
      if (!this.messagesList) return;
      const pendingMsg = this.buildPendingMessage(pendingState);
      const shouldScroll = this.isScrollNearBottom();
      const targetClass = `salon-msg is-assistant is-pending${pendingMsg.streaming ? " is-streaming" : ""}${pendingMsg.thoughtSummary && !pendingMsg.streaming ? " is-thinking" : ""}`;

      const hasMounted = this._streamingArticle &&
        (!Array.isArray(this.messagesList.children) || this.messagesList.children.includes(this._streamingArticle));

      if (!hasMounted) {
        this.renderMessages([pendingMsg]);
        return;
      }

      this._streamingArticle.className = targetClass;
      this._streamingArticle.innerHTML = this.buildArticleInnerHtml(pendingMsg, false);
      if (shouldScroll) {
        this.messagesList.scrollTop = this.messagesList.scrollHeight;
      }
    }

    subscribeToJob(opts) {
      const {
        poemId,
        jobId = "",
        streamToken = "",
        mode = "chat",
        prevMessages = [],
        draftSnapshot = "",
        fromLoadThread = false,
        pendingText = "Argon 正在细品字句……",
        slowPendingText = "Argon 正在翻检诗卷细品字句，请稍候片刻……",
        initialLiveText = "",
        initialThought = "",
        initialStage = "connecting"
      } = opts || {};

      if (!streamToken || !jobId || typeof this.EventSourceCtor !== "function") {
        this.pollUntilDone({
          poemId,
          jobId,
          mode,
          prevMessages,
          draftSnapshot,
          fromLoadThread,
          pendingText,
          slowPendingText,
          initialLiveText,
          initialThought,
          initialStage
        });
        return;
      }

      this.clearPolling();
      const subSeq = this._pollSeq;
      const startedAt = Date.now();
      let liveText = initialLiveText;
      let thoughtSummary = initialThought;
      let stage = initialStage;
      let slowHintApplied = false;
      let settled = false;

      const isActive = () => (
        !settled &&
        this._pollSeq === subSeq &&
        this.currentPoem &&
        this.currentPoem.id === poemId
      );

      const renderLive = () => {
        this.upsertPendingArticle({
          liveText,
          thoughtSummary,
          stage,
          fallbackText: slowHintApplied ? slowPendingText : pendingText
        });
      };

      const finishSuccess = (serverMsgs, memoryCount) => {
        if (!isActive()) return;
        settled = true;
        this.clearPolling();
        this.messages = Array.isArray(serverMsgs) ? serverMsgs.slice() : this.messages;
        if (typeof memoryCount === "number") {
          this.memoryCount = memoryCount;
        }
        this.upstreamOffline = false;
        this.updateMemoryBadge();
        this.renderMessages();
        this.setBusy(false, mode);
      };

      const finishFailure = (errMsg, serverMessages = null) => {
        if (!isActive()) return;
        settled = true;
        this.clearPolling();
        if (fromLoadThread && Array.isArray(serverMessages)) {
          this.messages = serverMessages;
          this.renderMessages();
        } else {
          this.messages = prevMessages.slice();
          this.renderMessages();
          if (mode === "chat" && this.inputEl) {
            this.inputEl.value = draftSnapshot;
            this.inputEl.focus();
          }
        }
        showToast(errMsg || "诗斋茶炉暂未生火，请稍后再试");
        this.setBusy(false, mode);
      };

      const fallbackToPolling = () => {
        if (!isActive()) return;
        settled = true;
        this.pollUntilDone({
          poemId,
          jobId,
          mode,
          prevMessages,
          draftSnapshot,
          fromLoadThread,
          pendingText,
          slowPendingText,
          initialLiveText: liveText,
          initialThought: thoughtSummary,
          initialStage: stage,
          startedAtOverride: startedAt
        });
      };

      const remainingSlow = Math.max(0, this.slowHintDelayMs - (Date.now() - startedAt));
      this._slowHintTimer = setTimeout(() => {
        if (!isActive()) return;
        if (!liveText && !thoughtSummary) {
          slowHintApplied = true;
          renderLive();
        }
      }, remainingSlow);

      const streamUrl = `${this.streamBaseUrl}?poem_id=${encodeURIComponent(poemId)}&job_id=${encodeURIComponent(jobId)}&token=${encodeURIComponent(streamToken)}`;
      let es = null;
      try {
        es = new this.EventSourceCtor(streamUrl);
      } catch (e) {
        fallbackToPolling();
        return;
      }
      this._eventSource = es;

      const parseEvtData = ev => {
        if (!ev || typeof ev.data !== "string" || !ev.data) return null;
        try {
          return JSON.parse(ev.data);
        } catch (e) {
          return null;
        }
      };

      es.addEventListener("state", ev => {
        if (!isActive()) return;
        const payload = parseEvtData(ev);
        if (!payload) return;
        if (typeof payload.live_text === "string") liveText = payload.live_text;
        if (typeof payload.thought_summary === "string") thoughtSummary = payload.thought_summary;
        if (typeof payload.stage === "string") stage = payload.stage;
        renderLive();
      });

      es.addEventListener("thought", ev => {
        if (!isActive()) return;
        const payload = parseEvtData(ev);
        if (!payload) return;
        if (typeof payload.thought_summary === "string") thoughtSummary = payload.thought_summary;
        if (typeof payload.stage === "string") stage = payload.stage;
        renderLive();
      });

      es.addEventListener("delta", ev => {
        if (!isActive()) return;
        const payload = parseEvtData(ev);
        if (!payload || typeof payload.delta !== "string") return;
        liveText += payload.delta;
        stage = payload.stage || "streaming";
        renderLive();
      });

      es.addEventListener("done", ev => {
        if (!isActive()) return;
        const payload = parseEvtData(ev);
        if (payload && Array.isArray(payload.messages)) {
          finishSuccess(payload.messages, payload.memory_count);
          return;
        }
        fallbackToPolling();
      });

      es.addEventListener("error", ev => {
        if (!isActive()) return;
        const payload = parseEvtData(ev);
        if (payload && payload.message) {
          finishFailure(payload.message);
          return;
        }
        // 连接级异常（断网、代理断开、token 过期等）：静默无缝降级至 /salon/thread 轮询兜底
        fallbackToPolling();
      });
    }

    pollUntilDone(opts) {
      const {
        poemId,
        jobId = "",
        mode = "chat",
        prevMessages = [],
        draftSnapshot = "",
        fromLoadThread = false,
        pendingText = "Argon 正在细品字句……",
        slowPendingText = "Argon 正在翻检诗卷细品字句，请稍候片刻……",
        initialLiveText = "",
        initialThought = "",
        initialStage = "connecting",
        startedAtOverride = 0
      } = opts || {};

      this.clearPolling();
      const pollSeq = this._pollSeq;
      const startedAt = startedAtOverride > 0 ? startedAtOverride : Date.now();
      let consecutiveErrors = 0;
      let slowHintApplied = false;
      let lastLiveText = initialLiveText;
      let lastThought = initialThought;
      let lastStage = initialStage;

      const restoreOnFailure = (errMsg, serverMessages = null) => {
        if (this._pollSeq !== pollSeq || !this.currentPoem || this.currentPoem.id !== poemId) {
          return;
        }
        this.clearPolling();
        if (fromLoadThread && Array.isArray(serverMessages)) {
          this.messages = serverMessages;
          this.renderMessages();
        } else {
          this.messages = prevMessages.slice();
          this.renderMessages();
          if (mode === "chat" && this.inputEl) {
            this.inputEl.value = draftSnapshot;
            this.inputEl.focus();
          }
        }
        showToast(errMsg || "诗斋茶炉暂未生火，请稍后再试");
        this.setBusy(false, mode);
      };

      const scheduleNext = () => {
        if (this._pollSeq !== pollSeq) return;
        this._pollTimer = setTimeout(tick, this.pollIntervalMs);
      };

      const tick = async () => {
        if (this._pollSeq !== pollSeq || !this.currentPoem || this.currentPoem.id !== poemId) {
          return;
        }
        if (Date.now() - startedAt >= this.maxPollMs) {
          restoreOnFailure("夜话等待超时，请稍后再试");
          return;
        }

        let threadData = null;
        try {
          threadData = await this.api.getSalonThread(poemId, jobId);
        } catch (e) {
          threadData = null;
        }

        if (this._pollSeq !== pollSeq || !this.currentPoem || this.currentPoem.id !== poemId) {
          return;
        }

        if (!threadData || threadData.upstream_offline) {
          consecutiveErrors += 1;
          if (consecutiveErrors > 3) {
            restoreOnFailure("诗斋茶炉暂未生火，请稍后再试");
            return;
          }
          scheduleNext();
          return;
        }

        consecutiveErrors = 0;
        this.upstreamOffline = false;

        if (threadData.pending === true) {
          const latestMsgs = this.extractMessagesList(threadData);
          const hasNewMsg = latestMsgs.length > this.messages.length;
          if (hasNewMsg) {
            this.messages = latestMsgs;
          }
          const nextLiveText = typeof threadData.live_text === "string" ? threadData.live_text : lastLiveText;
          const nextThought = typeof threadData.live_thought_summary === "string"
            ? threadData.live_thought_summary
            : lastThought;
          const nextStage = typeof threadData.live_stage === "string" ? threadData.live_stage : lastStage;

          const liveChanged = nextLiveText !== lastLiveText || nextThought !== lastThought || nextStage !== lastStage;
          lastLiveText = nextLiveText;
          lastThought = nextThought;
          lastStage = nextStage;

          let slowJustApplied = false;
          if (!slowHintApplied && !lastLiveText && !lastThought && Date.now() - startedAt >= this.slowHintDelayMs) {
            slowHintApplied = true;
            slowJustApplied = true;
          }

          if (hasNewMsg) {
            this.renderMessages([this.buildPendingMessage({
              liveText: lastLiveText,
              thoughtSummary: lastThought,
              stage: lastStage,
              fallbackText: slowHintApplied ? slowPendingText : pendingText
            })]);
          } else if (liveChanged || slowJustApplied) {
            this.upsertPendingArticle({
              liveText: lastLiveText,
              thoughtSummary: lastThought,
              stage: lastStage,
              fallbackText: slowHintApplied ? slowPendingText : pendingText
            });
          }
          scheduleNext();
          return;
        }

        const serverMsgs = this.extractMessagesList(threadData);
        const jobMatches = !jobId || !threadData.job_id || threadData.job_id === jobId;
        const noNewMessages = serverMsgs.length <= prevMessages.length;

        if (threadData.job_status === "error" && (jobMatches || noNewMessages)) {
          restoreOnFailure(
            threadData.error_message || "诗斋茶炉暂未生火，请稍后再试",
            serverMsgs
          );
          return;
        }

        this.clearPolling();
        this.messages = serverMsgs;
        if (typeof threadData.memory_count === "number") {
          this.memoryCount = threadData.memory_count;
        }
        this.updateMemoryBadge();
        this.renderMessages();
        this.setBusy(false, mode);
      };

      scheduleNext();
    }

    extractMessagesList(data) {
      if (!data || typeof data !== "object") return [];
      if (Array.isArray(data.messages)) return data.messages.slice();
      if (data.thread && Array.isArray(data.thread.messages)) return data.thread.messages.slice();
      return [];
    }

    applyChatResponse(data, prevMessages) {
      if (!data || typeof data !== "object") return prevMessages.slice();
      if (Array.isArray(data.messages)) {
        return data.messages.slice();
      }
      if (data.thread && Array.isArray(data.thread.messages)) {
        return data.thread.messages.slice();
      }
      const next = prevMessages.slice();
      const replyObj = (data.assistant_message && typeof data.assistant_message === "object")
        ? data.assistant_message
        : (data.message && typeof data.message === "object")
          ? data.message
          : null;
      if (replyObj) {
        next.push(replyObj);
        return next;
      }
      const replyText = data.reply || data.opening || data.content || data.text || (typeof data.message === "string" ? data.message : "");
      if (replyText) {
        next.push({
          role: "assistant",
          content: replyText,
          timestamp: data.timestamp || new Date().toISOString()
        });
      }
      return next;
    }

    updateMemoryBadge() {
      if (this.memoryCountEl) {
        this.memoryCountEl.textContent = String(this.memoryCount || 0);
      }
    }

    setBusy(busy, mode = "chat") {
      this.isBusy = busy;
      if (this.btnSend) {
        this.btnSend.disabled = busy;
        this.btnSend.textContent = (busy && mode === "chat") ? "落笔中…" : "落笔";
      }
      if (this.btnAskOpening) {
        this.btnAskOpening.disabled = busy;
        this.btnAskOpening.textContent = (busy && mode === "opening") ? "正在烹茶展卷……" : "请 Argon 先讲讲这首";
      }
    }

    renderMessages(extraMessages = []) {
      if (!this.messagesList) return;
      this._streamingArticle = null;
      Array.from(this.messagesList.querySelectorAll(".salon-msg, .salon-offline-note")).forEach(el => el.remove());

      const list = this.messages.concat(extraMessages);
      if (list.length === 0) {
        if (this.emptyState) {
          this.emptyState.hidden = false;
        }
        if (this.upstreamOffline) {
          const offlineNote = document.createElement("p");
          offlineNote.className = "salon-offline-note";
          offlineNote.textContent = "茶炉暂歇中，待茶熟后再与 Argon 夜话。";
          this.messagesList.appendChild(offlineNote);
        }
        return;
      }

      if (this.emptyState) {
        this.emptyState.hidden = true;
      }

      list.forEach(msg => {
        if (!msg || typeof msg !== "object") return;
        const rawRole = String(msg.role || "assistant").toLowerCase();
        const isUser = rawRole === "user" || rawRole === "master";
        const isPending = Boolean(msg.pending);
        const isStreaming = Boolean(msg.streaming);
        const hasThoughtOnly = isPending && !isStreaming && Boolean(msg.thoughtSummary);

        const article = document.createElement("article");
        article.className = `salon-msg ${isUser ? "is-user" : "is-assistant"}${isPending ? " is-pending" : ""}${isStreaming ? " is-streaming" : ""}${hasThoughtOnly ? " is-thinking" : ""}`;
        article.innerHTML = this.buildArticleInnerHtml(msg, isUser);
        this.messagesList.appendChild(article);
        if (isPending && !isUser) {
          this._streamingArticle = article;
        }
      });

      this.messagesList.scrollTop = this.messagesList.scrollHeight;
    }

    async askOpening() {
      if (this.isBusy || !this.currentPoem) return;
      const targetPoemId = this.currentPoem.id;
      const prevMessages = this.messages.slice();
      const pendingOpeningText = "Argon 正在烹茶展卷……";
      const pendingOpening = this.buildPendingMessage({
        fallbackText: pendingOpeningText
      });

      this.clearPolling();
      this.setBusy(true, "opening");
      this.renderMessages([pendingOpening]);

      try {
        const data = await this.api.postSalonChat({
          poem_id: targetPoemId,
          mode: "opening",
          async: true
        });
        if (!this.currentPoem || this.currentPoem.id !== targetPoemId) return;
        this.upstreamOffline = false;
        if (data && typeof data.memory_count === "number") {
          this.memoryCount = data.memory_count;
          this.updateMemoryBadge();
        }

        if (data && (data.status === "accepted" || data.pending === true)) {
          const acceptedMsgs = this.extractMessagesList(data);
          if (acceptedMsgs.length) {
            this.messages = acceptedMsgs;
          }
          const initialLiveText = typeof data.live_text === "string" ? data.live_text : "";
          const initialThought = typeof data.live_thought_summary === "string" ? data.live_thought_summary : "";
          const initialStage = typeof data.live_stage === "string" ? data.live_stage : "connecting";
          this.renderMessages([this.buildPendingMessage({
            liveText: initialLiveText,
            thoughtSummary: initialThought,
            stage: initialStage,
            fallbackText: pendingOpeningText
          })]);
          this.subscribeToJob({
            poemId: targetPoemId,
            jobId: data.job_id || "",
            streamToken: data.stream_token || "",
            mode: "opening",
            prevMessages,
            draftSnapshot: "",
            pendingText: pendingOpeningText,
            slowPendingText: "Argon 正在翻检诗卷细品字句，请稍候片刻……",
            initialLiveText,
            initialThought,
            initialStage
          });
          return;
        }

        this.messages = this.applyChatResponse(data, prevMessages);
        this.renderMessages();
        this.setBusy(false, "opening");
      } catch (err) {
        if (!this.currentPoem || this.currentPoem.id !== targetPoemId) return;
        this.messages = prevMessages;
        this.renderMessages();
        showToast((err && err.message) ? err.message : "诗斋茶炉暂未生火，请稍后再试");
        this.setBusy(false, "opening");
      }
    }

    async sendChat() {
      if (this.isBusy || !this.currentPoem || !this.inputEl) return;
      const rawText = this.inputEl.value;
      const cleaned = rawText.trim();
      if (!cleaned) {
        showToast("请先写下想聊的字句");
        return;
      }
      if (cleaned.length > 2000) {
        showToast("夜话内容不能超过 2000 字");
        return;
      }

      const targetPoemId = this.currentPoem.id;
      const draftSnapshot = rawText;
      const prevMessages = this.messages.slice();

      this.inputEl.value = "";
      this.inputEl.style.height = "";
      this.clearPolling();
      this.setBusy(true, "chat");

      const optimisticUser = {
        role: "user",
        content: cleaned,
        timestamp: new Date().toISOString()
      };
      const pendingText = "Argon 正在细品字句……";
      const pendingAssistant = this.buildPendingMessage({
        fallbackText: pendingText
      });
      this.messages = prevMessages.concat([optimisticUser]);
      this.renderMessages([pendingAssistant]);

      try {
        const data = await this.api.postSalonChat({
          poem_id: targetPoemId,
          mode: "chat",
          message: cleaned,
          async: true
        });
        if (!this.currentPoem || this.currentPoem.id !== targetPoemId) return;
        this.upstreamOffline = false;
        if (data && typeof data.memory_count === "number") {
          this.memoryCount = data.memory_count;
          this.updateMemoryBadge();
        }

        if (data && (data.status === "accepted" || data.pending === true)) {
          const acceptedMsgs = this.extractMessagesList(data);
          this.messages = acceptedMsgs.length ? acceptedMsgs : prevMessages.concat([optimisticUser]);
          const initialLiveText = typeof data.live_text === "string" ? data.live_text : "";
          const initialThought = typeof data.live_thought_summary === "string" ? data.live_thought_summary : "";
          const initialStage = typeof data.live_stage === "string" ? data.live_stage : "connecting";
          this.renderMessages([this.buildPendingMessage({
            liveText: initialLiveText,
            thoughtSummary: initialThought,
            stage: initialStage,
            fallbackText: pendingText
          })]);
          this.subscribeToJob({
            poemId: targetPoemId,
            jobId: data.job_id || "",
            streamToken: data.stream_token || "",
            mode: "chat",
            prevMessages,
            draftSnapshot,
            pendingText,
            slowPendingText: "Argon 正在翻检诗卷细品字句，请稍候片刻……",
            initialLiveText,
            initialThought,
            initialStage
          });
          return;
        }

        this.messages = this.applyChatResponse(data, this.messages);
        this.renderMessages();
        this.setBusy(false, "chat");
      } catch (err) {
        if (!this.currentPoem || this.currentPoem.id !== targetPoemId) return;
        this.messages = prevMessages;
        this.renderMessages();
        this.inputEl.value = draftSnapshot;
        this.inputEl.focus();
        showToast((err && err.message) ? err.message : "诗斋茶炉暂未生火，请稍后再试");
        this.setBusy(false, "chat");
      }
    }
  }

  // ==========================================
  // 5. 独立诗斋沉浸页控制器 (PoetryHallApp)
  // ==========================================
  class PoetryHallApp {
    constructor(rootEl, apiClient) {
      this.root = rootEl;
      this.api = apiClient;
      this.dataset = null;
      this.currentPoem = null;
      this.likedPoemIds = new Set();
      this.likedExcerpts = [];
      this.likedMeters = [];
      this.tagWeights = {};
      this.seenCounts = {};
      this.recentSeenIds = [];

      this.meterMode = "hidden"; // hidden | overlay | docked
      this.dockOverlayEnabled = false;
      this.currentPoemMeter = null;
      this.dockedTemplate = null;
      this.dockedFromSaved = false;
      this._meterSeq = 0;

      this.filterState = {
        dim: null,
        tag: null,
        onlyHandwritten: false
      };

      this.innerGrid = rootEl.querySelector("#immersiveCardInner");
      this.deskSplit = rootEl.querySelector("#poetryDeskSplit");
      this.backPaper = rootEl.querySelector("#poetryBackPaper");
      this.dockPanel = rootEl.querySelector("#meterDockPanel");
      this.dockTitle = rootEl.querySelector("#dockTitle");
      this.dockSpec = rootEl.querySelector("#dockSpec");
      this.dockExcerptNote = rootEl.querySelector("#dockExcerptNote");
      this.dockLines = rootEl.querySelector("#dockLines");
      this.dockLegend = rootEl.querySelector("#dockLegend");
      this.btnDockClose = rootEl.querySelector("#btnDockClose");
      this.btnDockCollect = rootEl.querySelector("#btnDockCollectMeter");
      this.dockCollectText = rootEl.querySelector("#dockCollectMeterText");
      this.btnDockLoadSample = rootEl.querySelector("#btnDockLoadSample");

      this.meterRibbonBar = rootEl.querySelector("#meterRibbonBar");
      this.btnMeterToggle = rootEl.querySelector("#btnMeterToggle");
      this.btnMeterToggleLabel = rootEl.querySelector("#btnMeterToggleLabel");
      this.btnMeterDock = rootEl.querySelector("#btnMeterDock");
      this.btnMeterDockLabel = rootEl.querySelector("#btnMeterDockLabel");
      this.btnMeterCollect = rootEl.querySelector("#btnMeterCollect");
      this.btnMeterCollectLabel = rootEl.querySelector("#btnMeterCollectLabel");
      this.inlineMeterLegend = rootEl.querySelector("#inlineMeterLegend");
      this.charTooltip = rootEl.querySelector("#poetryCharTooltip") || (typeof document !== "undefined" ? document.getElementById("poetryCharTooltip") : null);

      this.btnSwitch = rootEl.querySelector("#btnSwitchPoem");
      this.btnFlip = rootEl.querySelector("#btnFlipCard");
      this.btnLike = rootEl.querySelector("#btnImmLike");
      this.likeText = rootEl.querySelector("#immLikeBtnText");

      this.tasteNoteEl = rootEl.querySelector("#poetryTasteNote");
      this.kpiTotalEl = rootEl.querySelector("#kpiTotalPoems");
      this.kpiLikedPoemsEl = rootEl.querySelector("#kpiLikedPoems");
      this.kpiLikedExcerptsEl = rootEl.querySelector("#kpiLikedExcerpts");

      this.btnFilterAll = rootEl.querySelector("#btnFilterAll");
      this.btnFilterHandwritten = rootEl.querySelector("#btnFilterHandwritten");
      this.filterSummaryText = rootEl.querySelector("#filterSummaryText");
      this.btnFilterClear = rootEl.querySelector("#btnFilterClear");
      this.filterTray = rootEl.querySelector("#filterTray");

      this.genreLabel = rootEl.querySelector("#stageGenreLabel");
      this.handwrittenTag = rootEl.querySelector("#stageHandwrittenTag");
      this.quoteLines = rootEl.querySelector("#stageQuoteLines");
      this.frontAuthor = rootEl.querySelector("#stageFrontAuthor");
      this.frontTags = rootEl.querySelector("#stageFrontTags");

      this.backKicker = rootEl.querySelector("#stageBackKicker");
      this.backTitle = rootEl.querySelector("#stageBackTitle");
      this.backAuthor = rootEl.querySelector("#stageBackAuthor");
      this.backVerses = rootEl.querySelector("#stageBackVerses") || rootEl.querySelector("#immFullContent");

      this.tabExcerpts = rootEl.querySelector("#tabExcerpts");
      this.tabPoems = rootEl.querySelector("#tabPoems");
      this.tabMeters = rootEl.querySelector("#tabMeters");
      this.countExcerptsEl = rootEl.querySelector("#countExcerpts");
      this.countPoemsEl = rootEl.querySelector("#countPoems");
      this.countMetersEl = rootEl.querySelector("#countMeters");
      this.paneExcerpts = rootEl.querySelector("#notebookExcerptsList");
      this.panePoems = rootEl.querySelector("#notebookPoemsList");
      this.paneMeters = rootEl.querySelector("#notebookMetersList");
      this.excerptsBody = rootEl.querySelector("#excerptsListBody");
      this.poemsBody = rootEl.querySelector("#poemsListBody");
      this.metersBody = rootEl.querySelector("#metersListBody");
      this.excerptsEmptyTip = rootEl.querySelector("#excerptsEmptyTip");
      this.poemsEmptyTip = rootEl.querySelector("#poemsEmptyTip");
      this.metersEmptyTip = rootEl.querySelector("#metersEmptyTip");

      this.popover = rootEl.querySelector("#excerptPopover");
      this.popoverBtn = rootEl.querySelector("#btnPopoverExcerptLike");
      this.popoverBtnText = rootEl.querySelector("#popoverBtnText");
      this.currentSelectionText = "";

      this.isFlipped = this.innerGrid ? this.innerGrid.classList.contains("is-flipped") : true;
      this.pointerStartX = 0;
      this.pointerStartY = 0;
      this._selectionCooldown = 0;

      this.dwellTracker = new PoemDwellTracker({
        thresholdMs: EFFECTIVE_DWELL_MS,
        onEffectiveDwell: (poemId, dwellSeconds) => {
          const state = this.api.recordEffectiveDwell(poemId, dwellSeconds, syncedState => {
            if (syncedState) {
              this.seenCounts = syncedState.seen_counts;
              this.recentSeenIds = syncedState.recent_seen_ids;
            }
          });
          if (state) {
            this.seenCounts = state.seen_counts;
            this.recentSeenIds = state.recent_seen_ids;
          }
        }
      });

      this.init();
    }

    async init() {
      this.dataset = await this.api.getDataset();
      const prefs = await this.api.getPreferences();
      this.likedPoemIds = new Set(prefs.liked_poem_ids || []);
      this.likedExcerpts = prefs.liked_excerpts || [];
      this.likedMeters = normalizeLikedMeters(prefs.liked_meters);
      this.tagWeights = prefs.tag_weights || {};
      this.seenCounts = normalizeSeenCounts(prefs.seen_counts);
      this.recentSeenIds = normalizeRecentSeenIds(prefs.recent_seen_ids);

      if (!this.dataset || !this.dataset.poems) return;

      const salonPanel = this.root.querySelector("#poetrySalonPanel");
      const ssrPoemId = this.btnLike ? this.btnLike.getAttribute("data-poem-id") : null;
      this.todayPoemId = (salonPanel && salonPanel.getAttribute("data-today-poem-id")) || ssrPoemId || (this.dataset.poems[0] && this.dataset.poems[0].id);
      this.todayPoem = this.dataset.poems.find(p => p.id === this.todayPoemId) || this.dataset.poems[0];

      const params = new URLSearchParams(window.location.search);
      const urlPoemId = params.get("poem");
      if (urlPoemId) {
        this.currentPoem = this.dataset.poems.find(p => p.id === urlPoemId) || this.todayPoem;
      } else {
        this.currentPoem = this.todayPoem;
      }

      this.salon = salonPanel
        ? new SalonController(salonPanel, this.api, {
            onBackToToday: () => this.backToTodayPoem()
          })
        : null;
      if (this.salon && this.todayPoemId) {
        this.salon.setTodayPoemId(this.todayPoemId);
      }

      this.bindEvents();
      this.renderDockLegend();
      this.renderCurrentPoem();
      if (this.dwellTracker && this.currentPoem) {
        this.dwellTracker.trackPoem(this.currentPoem.id);
      }
      this.updateOverviewAndKpis();
      this.renderNotebook();
    }

    backToTodayPoem() {
      if (!this.todayPoem) return;
      this.currentPoem = this.todayPoem;
      if (!this.isFlipped) {
        this.toggleFlip();
      }
      this.renderCurrentPoem();
      if (this.dwellTracker) {
        this.dwellTracker.trackPoem(this.todayPoem.id);
      }
      if (typeof window !== "undefined" && window.history && window.location && window.location.search) {
        const params = new URLSearchParams(window.location.search);
        if (params.has("poem")) {
          params.delete("poem");
          const qs = params.toString();
          const nextUrl = window.location.pathname + (qs ? `?${qs}` : "");
          window.history.replaceState(null, "", nextUrl);
        }
      }
      this.root.scrollIntoView({ behavior: "smooth", block: "start" });
    }

    bindEvents() {
      if (this.btnSwitch) {
        this.btnSwitch.addEventListener("click", () => this.switchNext());
      }

      if (this.btnFlip) {
        this.btnFlip.addEventListener("click", e => {
          e.stopPropagation();
          this.toggleFlip();
        });
      }

      if (this.btnLike) {
        this.btnLike.addEventListener("click", e => {
          e.stopPropagation();
          this.toggleCurrentPoemLike();
        });
      }

      this.root.querySelectorAll("[data-hall-like-trigger]").forEach(el => {
        if (el === this.btnLike) return;
        el.addEventListener("click", e => {
          e.stopPropagation();
          this.toggleCurrentPoemLike();
        });
      });

      // 卡片点击与翻牌手势隔离（抵御移动端 350ms 合成点击及交互元素过滤）
      if (this.innerGrid) {
        this.innerGrid.addEventListener("click", (e) => {
          if (Date.now() - this._selectionCooldown < 350) return;
          const interactive = e.target.closest(
            "button, a, [data-prevent-flip], .poem-reading-line, .back-poem-line, .verse-line, .excerpt-selection-popover, .popover-cinnabar-btn, .verse-line-item, .meter-ribbon-bar, .meter-slip-btn, .char-tooltip, [role='button']"
          );
          if (interactive) return;
          const sel = window.getSelection();
          if (sel && sel.toString().trim().length > 0) return;
          this.toggleFlip();
        });
      }

      // 翻面触发器（支持 data 属性与返回提示类名；#btnFlipCard 已独立监听，避免双触发）
      this.root.querySelectorAll("[data-hall-flip-trigger], .back-flip-return-hint").forEach(el => {
        if (el === this.btnFlip) return;
        el.addEventListener("click", e => {
          if (el.tagName !== "BUTTON") {
            if (Date.now() - this._selectionCooldown < 350) return;
            if (e.target.closest("button, a")) return;
            const sel = window.getSelection();
            if (sel && sel.toString().trim().length > 0) return;
          }
          e.stopPropagation();
          this.toggleFlip();
        });
      });

      // 背面诗行点击与格律悬停委托（兼容首屏 SSR 节点与切诗后动态节点）
      if (this.backVerses) {
        this.backVerses.addEventListener("click", (e) => {
          const pLine = e.target.closest(".verse-line-item, .poem-reading-line");
          if (!pLine || !this.backVerses.contains(pLine)) return;
          e.stopPropagation();
          if (Date.now() - this._selectionCooldown < 350) return;
          const sel = window.getSelection();
          if (sel && sel.toString().trim().length > 0) return;
          const lineText = pLine.getAttribute("data-line-text") || pLine.textContent.trim();
          this.toggleLineExcerptLike(lineText);
        });

        this.backVerses.addEventListener("mouseover", (e) => {
          const cell = e.target.closest(".char-cell");
          if (cell && this.backVerses.contains(cell)) {
            this.showCharTooltip(cell);
          }
          const pLine = e.target.closest(".verse-line-item, .poem-reading-line");
          if (pLine && this.backVerses.contains(pLine)) {
            const idx = pLine.getAttribute("data-line-index");
            if (idx !== null) this.highlightDockPair(idx, true);
          }
        });

        this.backVerses.addEventListener("mouseout", (e) => {
          const cell = e.target.closest(".char-cell");
          if (cell && (!e.relatedTarget || !cell.contains(e.relatedTarget))) {
            this.hideCharTooltip();
          }
          const pLine = e.target.closest(".verse-line-item, .poem-reading-line");
          if (pLine && (!e.relatedTarget || !pLine.contains(e.relatedTarget))) {
            const idx = pLine.getAttribute("data-line-index");
            if (idx !== null) this.highlightDockPair(idx, false);
          }
        });
      }

      if (this.dockLines) {
        this.dockLines.addEventListener("mouseover", (e) => {
          const dLine = e.target.closest(".dock-line");
          if (dLine && this.dockLines.contains(dLine)) {
            const idx = dLine.getAttribute("data-line-index");
            if (idx !== null) this.highlightDockPair(idx, true);
          }
        });
        this.dockLines.addEventListener("mouseout", (e) => {
          const dLine = e.target.closest(".dock-line");
          if (dLine && (!e.relatedTarget || !dLine.contains(e.relatedTarget))) {
            const idx = dLine.getAttribute("data-line-index");
            if (idx !== null) this.highlightDockPair(idx, false);
          }
        });
      }

      if (this.btnMeterToggle) {
        this.btnMeterToggle.addEventListener("click", (e) => {
          e.stopPropagation();
          this.handleMeterToggleClick();
        });
      }
      if (this.btnMeterDock) {
        this.btnMeterDock.addEventListener("click", (e) => {
          e.stopPropagation();
          this.handleMeterDockClick();
        });
      }
      if (this.btnMeterCollect) {
        this.btnMeterCollect.addEventListener("click", (e) => {
          e.stopPropagation();
          this.toggleCollectCurrentMeter();
        });
      }
      if (this.btnDockClose) {
        this.btnDockClose.addEventListener("click", (e) => {
          e.stopPropagation();
          this.closeDockPanel();
        });
      }
      if (this.btnDockCollect) {
        this.btnDockCollect.addEventListener("click", (e) => {
          e.stopPropagation();
          this.toggleCollectDockMeter();
        });
      }
      if (this.btnDockLoadSample) {
        this.btnDockLoadSample.addEventListener("click", (e) => {
          e.stopPropagation();
          this.loadDockSamplePoem();
        });
      }

      if (this.btnFilterAll) {
        this.btnFilterAll.addEventListener("click", () => this.resetFilters());
      }
      if (this.btnFilterClear) {
        this.btnFilterClear.addEventListener("click", () => this.resetFilters());
      }
      if (this.btnFilterHandwritten) {
        this.btnFilterHandwritten.addEventListener("click", () => {
          this.filterState.onlyHandwritten = !this.filterState.onlyHandwritten;
          this.btnFilterHandwritten.classList.toggle("is-active", this.filterState.onlyHandwritten);
          if (this.btnFilterAll) this.btnFilterAll.classList.toggle("is-active", !this.hasActiveFilter());
          this.applyFilter();
        });
      }

      this.root.querySelectorAll("[data-dim-toggle]").forEach(btn => {
        btn.addEventListener("click", () => {
          if (!this.filterTray) return;
          const dim = btn.getAttribute("data-dim-toggle");
          if (this.filterState.dim === dim && !this.filterTray.hidden) {
            this.filterTray.hidden = true;
          } else {
            this.filterState.dim = dim;
            this.renderFilterTray(dim);
            this.filterTray.hidden = false;
          }
        });
      });

      // 选区捕获与移动端 touchend 处理（严格限定在背面诗句容器内）
      const handleSelectionEnd = () => {
        this.evaluateVerseSelection(true);
      };

      document.addEventListener("selectionchange", () => {
        this.evaluateVerseSelection(false);
      });
      window.addEventListener("scroll", () => {
        if (this.popover && !this.popover.hidden) {
          this.evaluateVerseSelection(false);
        }
        this.hideCharTooltip();
      }, { passive: true });
      document.addEventListener("mouseup", handleSelectionEnd);
      document.addEventListener("touchend", handleSelectionEnd);

      // 朱笔圈点墨签点击显式调用 e.stopPropagation() & preventDefault()
      const popoverEl = this.popover || this.root.querySelector(".excerpt-selection-popover");
      if (popoverEl) {
        popoverEl.addEventListener("click", (e) => {
          e.stopPropagation();
          e.preventDefault();
          if (!this.currentSelectionText || !this.currentPoem) return;
          const targetText = this.currentSelectionText;
          this.hidePopover();
          const sel = window.getSelection();
          if (sel) sel.removeAllRanges();
          this.toggleCustomExcerptLike(targetText);
        });
      }

      document.addEventListener("pointerdown", e => {
        if (this.popover && !this.popover.hidden && !this.popover.contains(e.target)) {
          this.hidePopover();
        }
      });

      if (this.tabExcerpts) {
        this.tabExcerpts.addEventListener("click", () => this.switchNotebookTab("excerpts"));
      }
      if (this.tabPoems) {
        this.tabPoems.addEventListener("click", () => this.switchNotebookTab("poems"));
      }
      if (this.tabMeters) {
        this.tabMeters.addEventListener("click", () => this.switchNotebookTab("meters"));
      }

      window.addEventListener("keydown", e => {
        const tag = (e.target && e.target.tagName ? e.target.tagName : "").toLowerCase();
        if (tag === "input" || tag === "textarea" || tag === "select" || tag === "button" || tag === "a" || (e.target && e.target.isContentEditable)) {
          return;
        }

        if (e.code === "Enter" || e.key === "f" || e.key === "F") {
          e.preventDefault();
          this.toggleFlip();
        } else if (e.key === "l" || e.key === "L") {
          e.preventDefault();
          this.toggleCurrentPoemLike();
        }
      });
    }

    hasActiveFilter() {
      return Boolean(this.filterState.tag || this.filterState.onlyHandwritten);
    }

    renderFilterTray(dim) {
      if (!this.dataset || !this.dataset.tags || !this.dataset.tags[dim]) {
        this.filterTray.hidden = true;
        return;
      }
      this.filterTray.innerHTML = "";
      const tags = this.dataset.tags[dim] || [];
      tags.forEach(tag => {
        const pill = document.createElement("button");
        pill.className = "poetry-filter-tag-pill";
        pill.type = "button";
        pill.textContent = tag;
        if (this.filterState.tag === tag) {
          pill.classList.add("is-selected");
        }
        pill.addEventListener("click", () => {
          if (this.filterState.tag === tag) {
            this.filterState.tag = null;
            pill.classList.remove("is-selected");
          } else {
            this.filterState.tag = tag;
            this.filterTray.querySelectorAll(".poetry-filter-tag-pill").forEach(p => p.classList.remove("is-selected"));
            pill.classList.add("is-selected");
          }
          this.btnFilterAll.classList.toggle("is-active", !this.hasActiveFilter());
          this.applyFilter();
        });
        this.filterTray.appendChild(pill);
      });
    }

    resetFilters() {
      this.filterState = { dim: null, tag: null, onlyHandwritten: false };
      if (this.filterTray) this.filterTray.hidden = true;
      if (this.btnFilterAll) this.btnFilterAll.classList.add("is-active");
      if (this.btnFilterHandwritten) this.btnFilterHandwritten.classList.remove("is-active");
      this.root.querySelectorAll("[data-dim-toggle]").forEach(b => b.classList.remove("is-active"));
      if (this.filterSummaryText) this.filterSummaryText.textContent = "";
      if (this.btnFilterClear) this.btnFilterClear.hidden = true;
      this.applyFilter();
    }

    applyFilter() {
      if (!this.dataset || !this.dataset.poems) return;
      let pool = this.dataset.poems;

      if (this.filterState.onlyHandwritten) {
        pool = pool.filter(p => p.is_handwritten);
      }
      if (this.filterState.tag) {
        pool = pool.filter(p => {
          if (!p.tags) return false;
          return Object.values(p.tags).includes(this.filterState.tag);
        });
      }

      if (this.hasActiveFilter()) {
        if (this.filterSummaryText) this.filterSummaryText.textContent = `匹配 ${pool.length} 阕`;
        if (this.btnFilterClear) this.btnFilterClear.hidden = false;
      } else {
        if (this.filterSummaryText) this.filterSummaryText.textContent = "";
        if (this.btnFilterClear) this.btnFilterClear.hidden = true;
      }

      if (pool.length > 0 && (!this.currentPoem || !pool.some(p => p.id === this.currentPoem.id))) {
        this.currentPoem = pool[0];
        this.renderCurrentPoem();
        if (this.dwellTracker) {
          this.dwellTracker.trackPoem(this.currentPoem.id);
        }
      }
    }

    toggleFlip() {
      this.isFlipped = !this.isFlipped;
      if (this.innerGrid) {
        this.innerGrid.classList.toggle("is-flipped", this.isFlipped);
      }
      if (this.btnFlip) {
        const flipLabel = this.btnFlip.querySelector(".page-curl-label") || this.btnFlip;
        flipLabel.textContent = this.isFlipped ? "合回词眼" : "展卷全篇";
      }
      if (this.currentPoem) {
        this.api.recordInteraction(this.currentPoem.id, "flip");
      }
      this.hidePopover();
      this.hideCharTooltip();
    }

    switchNext() {
      if (!this.dataset || !this.dataset.poems) return;
      let pool = this.dataset.poems;
      if (this.filterState.onlyHandwritten) pool = pool.filter(p => p.is_handwritten);
      if (this.filterState.tag) {
        pool = pool.filter(p => p.tags && Object.values(p.tags).includes(this.filterState.tag));
      }

      const next = pickNextPoem(
        pool,
        this.currentPoem ? this.currentPoem.id : null,
        this.tagWeights,
        {
          seenCounts: this.seenCounts,
          recentSeenIds: this.recentSeenIds,
          likedPoemIds: this.likedPoemIds
        }
      );
      if (!next) return;
      this.currentPoem = next;
      this.renderCurrentPoem();
      if (this.dwellTracker) {
        this.dwellTracker.trackPoem(next.id);
      }
      showToast("已呈上新的一阕");
    }

    renderCurrentPoem() {
      const poem = this.currentPoem;
      if (!poem) return;

      if (this.genreLabel) this.genreLabel.textContent = `${poem.dynasty} · ${poem.cipai || poem.title}`;
      if (this.handwrittenTag) this.handwrittenTag.hidden = !poem.is_handwritten;
      if (this.quoteLines) splitQuoteToClauses(this.quoteLines, poem.highlight);
      if (this.frontAuthor) this.frontAuthor.textContent = `${poem.dynasty} · ${poem.author}《${poem.title}》`;

      if (this.frontTags) {
        this.frontTags.innerHTML = "";
        if (poem.tags) {
          Object.entries(poem.tags).forEach(([dim, val]) => {
            const tagEl = document.createElement("span");
            tagEl.className = "poetry-mini-tag is-static";
            tagEl.setAttribute("data-tag-dim", dim);
            tagEl.setAttribute("data-tag-val", val);
            tagEl.textContent = val;
            this.frontTags.appendChild(tagEl);
          });
        }
      }

      if (this.backKicker) {
        this.backKicker.textContent = `${poem.dynasty} · ${poem.cipai || poem.genre || "诗词"}`;
      }
      if (this.backTitle) this.backTitle.textContent = `《${poem.title}》`;
      if (this.backAuthor) {
        this.backAuthor.textContent = this.backKicker ? (poem.author || "") : `${poem.dynasty} · ${poem.author}`;
      }

      this.hideCharTooltip();
      this.currentPoemMeter = (this.api && this.api._meterCache && typeof this.api._meterCache.get === "function")
        ? (this.api._meterCache.get(poem.id) || null)
        : null;
      this.renderBackVerses();
      this.syncMeterUI();
      this.loadAndSyncPoemMeter(poem);

      const isLiked = this.likedPoemIds.has(poem.id);
      this.updateLikeButtonsUI(poem.id, isLiked, false);

      if (this.salon) {
        this.salon.onPoemChanged(poem);
      }
    }

    updateLikeButtonsUI(poemId, isLiked, playStampAnim = false) {
      const buttons = [];
      if (this.btnLike) buttons.push(this.btnLike);
      if (this.root && typeof this.root.querySelectorAll === "function") {
        this.root.querySelectorAll("[data-hall-like-trigger]").forEach(btn => {
          if (!buttons.includes(btn)) buttons.push(btn);
        });
      }
      buttons.forEach(btn => {
        if (poemId) btn.setAttribute("data-poem-id", poemId);
        btn.classList.toggle("is-liked", isLiked);
        btn.classList.toggle("is-stamped", isLiked);
        if (playStampAnim && isLiked) {
          btn.classList.remove("is-stamping");
          void btn.offsetWidth;
          btn.classList.add("is-stamping");
        } else if (!isLiked) {
          btn.classList.remove("is-stamping");
        }
        const caption = btn.querySelector(".seal-caption") || (btn === this.btnLike ? this.likeText : null);
        if (caption) {
          caption.textContent = isLiked ? "已落心赏印" : "落印心赏";
        }
      });
      if (this.likeText && !this.likeText.closest(".seal-stamp-btn")) {
        this.likeText.textContent = isLiked ? "已落心赏印" : "落印心赏";
      }
    }

    renderBackVerses() {
      if (!this.backVerses || !this.currentPoem) return;
      this.backVerses.innerHTML = "";
      const lines = this.currentPoem.content || [];
      const poemExcerpts = this.likedExcerpts
        .filter(item => item.poem_id === this.currentPoem.id)
        .map(item => item.text || "")
        .filter(Boolean);

      const meterObj = this.currentPoemMeter && this.currentPoemMeter.meter ? this.currentPoemMeter.meter : null;
      const showOverlay = Boolean(
        meterObj &&
        Array.isArray(meterObj.lines) &&
        meterObj.lines.length === lines.length &&
        (this.meterMode === "overlay" || (this.meterMode === "docked" && this.dockOverlayEnabled))
      );
      const stanzaBreaks = new Set(
        meterObj && Array.isArray(meterObj.stanza_breaks) ? meterObj.stanza_breaks : []
      );
      let rhymeSeq = 0;

      lines.forEach((line, index) => {
        const pLine = document.createElement("div");
        pLine.className = "poem-reading-line verse-line verse-line-item";
        if (stanzaBreaks.has(index)) {
          pLine.classList.add("is-stanza-start");
        }
        pLine.setAttribute("data-line-index", String(index));
        pLine.setAttribute("data-line-text", line);

        const isFullMarked = this.isLineLiked(this.currentPoem.id, line);
        const partialExcerpts = poemExcerpts.filter(t => t !== line && line.includes(t));
        if (isFullMarked) {
          pLine.classList.add("is-marked", "is-excerpt-liked", "is-liked");
        }

        let renderedLineHtml = "";
        if (showOverlay) {
          const meterLine = meterObj.lines[index] || [];
          const inlineMarkedSet = computeLineInlineMarkedIndices(line, partialExcerpts);
          let charOffset = 0;
          meterLine.forEach(item => {
            if (!item) return;
            if (item.p) {
              const pLen = String(item.p).length;
              charOffset += pLen;
              renderedLineHtml += `<span class="char-punc">${escapeHtml(item.p)}</span>`;
              return;
            }
            const ch = String(item.c || "");
            const isInlineMarked = inlineMarkedSet.has(charOffset);
            charOffset += ch.length;

            const badgeHtml = item.t
              ? `<span class="tone-badge" aria-hidden="true">${toneSvg(item.t, 9.5)}</span>`
              : "";
            const ringHtml = item.r
              ? brushRhymeRingHtml(item.rc || "red", Boolean(item.opt), rhymeSeq++)
              : "";
            const shiftHtml = item.shift
              ? `<span class="rhyme-shift-chip" aria-hidden="true"></span>`
              : "";
            const tip = buildCharTipData(item, meterObj.mode);
            renderedLineHtml += `<span class="char-cell${item.r ? " has-rhyme" : ""}${isInlineMarked ? " is-inline-marked" : ""}" data-tip-ch="${escapeHtml(tip.ch)}" data-tip-desc="${escapeHtml(tip.desc)}">${badgeHtml}<span class="char-glyph">${escapeHtml(ch)}${ringHtml}${shiftHtml}</span></span>`;
          });
        } else {
          renderedLineHtml = renderLineWithMarks(line, partialExcerpts);
        }

        pLine.innerHTML = `<span class="verse-line-dot" aria-hidden="true"></span><span class="verse-line-text">${renderedLineHtml}</span>`;
        this.backVerses.appendChild(pLine);
      });
    }

    async loadAndSyncPoemMeter(poem) {
      if (!poem || !this.api || typeof this.api.getPoemMeter !== "function") return;
      const seq = ++this._meterSeq;
      const data = await this.api.getPoemMeter(poem.id);
      if (seq !== this._meterSeq || !this.currentPoem || this.currentPoem.id !== poem.id) {
        return;
      }
      this.currentPoemMeter = data || null;

      if (this.meterMode === "docked") {
        if (!this.dockedFromSaved) {
          if (data && data.template) {
            this.dockedTemplate = data.template;
          } else {
            // 当前诗无定格模板（古体/元曲）时，自动平滑回退到透纸叠放
            this.meterMode = "overlay";
            this.dockOverlayEnabled = false;
            this.dockedTemplate = null;
          }
        }
      }

      this.renderBackVerses();
      this.syncMeterUI();
    }

    isTemplateLiked(templateId) {
      const tid = String(templateId || "").trim();
      if (!tid) return false;
      return this.likedMeters.some(item => item.template_id === tid);
    }

    setMeterMode(mode) {
      this.meterMode = mode;
      this.hideCharTooltip();
      if (mode !== "docked") {
        this.dockOverlayEnabled = false;
        if (mode === "hidden") {
          this.dockedFromSaved = false;
        }
      }
      this.renderBackVerses();
      this.syncMeterUI();
    }

    async handleMeterToggleClick() {
      if (!this.currentPoem) return;
      if (!this.currentPoemMeter && this.api && typeof this.api.getPoemMeter === "function") {
        await this.loadAndSyncPoemMeter(this.currentPoem);
      }
      if (this.meterMode === "hidden") {
        this.setMeterMode("overlay");
      } else if (this.meterMode === "overlay") {
        this.setMeterMode("hidden");
      } else {
        this.dockOverlayEnabled = !this.dockOverlayEnabled;
        this.renderBackVerses();
        this.syncMeterUI();
      }
    }

    async handleMeterDockClick() {
      if (!this.currentPoem) return;
      if (!this.currentPoemMeter && this.api && typeof this.api.getPoemMeter === "function") {
        await this.loadAndSyncPoemMeter(this.currentPoem);
      }
      if (this.meterMode === "docked") {
        this.dockedFromSaved = false;
        this.setMeterMode("overlay");
        return;
      }
      const tpl = this.currentPoemMeter && this.currentPoemMeter.template ? this.currentPoemMeter.template : null;
      if (!tpl) {
        showToast("当前篇目为古体或散曲，暂无固定词谱定格");
        return;
      }
      this.dockedTemplate = tpl;
      this.dockedFromSaved = false;
      this.dockOverlayEnabled = false;
      this.setMeterMode("docked");
    }

    closeDockPanel() {
      this.dockedFromSaved = false;
      const hasMeter = Boolean(this.currentPoemMeter && this.currentPoemMeter.meter);
      this.setMeterMode(hasMeter ? "overlay" : "hidden");
    }

    syncMeterUI() {
      const meterObj = this.currentPoemMeter && this.currentPoemMeter.meter ? this.currentPoemMeter.meter : null;
      const curTpl = this.currentPoemMeter && this.currentPoemMeter.template ? this.currentPoemMeter.template : null;
      const hasTemplate = Boolean(curTpl && meterObj && meterObj.mode === "full_meter");
      const isOverlayActive = Boolean(
        meterObj && (this.meterMode === "overlay" || (this.meterMode === "docked" && this.dockOverlayEnabled))
      );
      const isDocked = Boolean(this.meterMode === "docked" && this.dockedTemplate);

      if (this.backPaper) {
        this.backPaper.classList.toggle("is-meter-overlay", isOverlayActive);
      }
      if (this.deskSplit) {
        this.deskSplit.classList.toggle("is-docked-left", isDocked);
      }
      if (this.root) {
        this.root.classList.toggle("has-docked-meter", isDocked);
      }
      if (this.dockPanel) {
        this.dockPanel.hidden = !isDocked;
      }

      if (this.btnMeterToggle) {
        this.btnMeterToggle.classList.toggle("is-active", isOverlayActive);
      }
      if (this.btnMeterToggleLabel) {
        if (isDocked) {
          this.btnMeterToggleLabel.textContent = this.dockOverlayEnabled ? "隐右笺叠谱" : "同显叠谱";
        } else {
          this.btnMeterToggleLabel.textContent = isOverlayActive ? "隐去格律" : "显格律";
        }
      }

      if (this.btnMeterDock) {
        this.btnMeterDock.hidden = !(hasTemplate && (this.meterMode === "overlay" || isDocked));
        this.btnMeterDock.classList.toggle("is-active", isDocked);
      }
      if (this.btnMeterDockLabel) {
        this.btnMeterDockLabel.textContent = isDocked ? "已移左案" : "移至左案";
      }

      if (this.btnMeterCollect) {
        this.btnMeterCollect.hidden = !(hasTemplate && (this.meterMode === "overlay" || isDocked));
        const curCollected = curTpl ? this.isTemplateLiked(curTpl.id) : false;
        this.btnMeterCollect.classList.toggle("is-active", curCollected);
        if (this.btnMeterCollectLabel) {
          this.btnMeterCollectLabel.textContent = curCollected ? "已收谱" : "收谱";
        }
      }

      this.renderInlineLegend(meterObj, isOverlayActive);
      if (isDocked) {
        this.renderDockPanel();
      }
    }

    renderInlineLegend(meterObj, isOverlayActive) {
      if (!this.inlineMeterLegend) return;
      if (!isOverlayActive || !meterObj) {
        this.inlineMeterLegend.innerHTML = "";
        return;
      }
      const ringReq = `<span class="legend-brush-icon" aria-hidden="true"></span>`;
      const ringOpt = `<span class="legend-brush-icon is-optional" aria-hidden="true"></span>`;
      const ringShift = `<span class="legend-brush-icon is-shift" aria-hidden="true"></span>`;

      if (meterObj.mode === "full_meter") {
        const sysTag = meterObj.rhyme_system ? `<span class="inline-legend-sep">|</span><span>${escapeHtml(meterObj.rhyme_system)}</span>` : "";
        const excerptTag = meterObj.excerpt_note ? `<span class="inline-legend-sep">|</span><span style="color:var(--cinnabar)">${escapeHtml(meterObj.excerpt_note)}</span>` : "";
        this.inlineMeterLegend.innerHTML = `
          <span class="legend-item">${toneSvg("P", 10)} 平</span>
          <span class="legend-item">${toneSvg("Z", 10)} 仄</span>
          <span class="legend-item">${toneSvg("M", 10)} 可平可仄</span>
          <span class="inline-legend-sep">|</span>
          <span class="legend-item">${ringReq} 必押</span>
          <span class="legend-item">${ringOpt} 可押可不押</span>
          <span class="legend-item">${ringShift} 换韵</span>
          ${sysTag}
          ${excerptTag}
        `;
      } else {
        const desc = meterObj.rhyme_desc || meterObj.rhyme_system || "古音实读与押韵标注";
        this.inlineMeterLegend.innerHTML = `
          <span class="legend-item">${ringReq} 押韵</span>
          <span class="inline-legend-sep">|</span>
          <span>${escapeHtml(desc)}</span>
        `;
      }
    }

    renderDockLegend() {
      if (!this.dockLegend) return;
      const ringReq = `<span class="legend-brush-icon" aria-hidden="true"></span>`;
      const ringOpt = `<span class="legend-brush-icon is-optional" aria-hidden="true"></span>`;
      const ringShift = `<span class="legend-brush-icon is-shift" aria-hidden="true"></span>`;
      this.dockLegend.innerHTML = `
        <span class="legend-item">${toneSvg("P", 10)} 必平</span>
        <span class="legend-item">${toneSvg("Z", 10)} 必仄</span>
        <span class="legend-item">${toneSvg("M", 10)} 可平可仄</span>
        <span class="legend-item">${ringReq} 必押韵</span>
        <span class="legend-item">${ringOpt} 可押可不押</span>
        <span class="legend-item">${ringShift} 换韵</span>
      `;
    }

    canLinkDockLines() {
      const tpl = this.dockedTemplate;
      const meterObj = this.currentPoemMeter && this.currentPoemMeter.meter ? this.currentPoemMeter.meter : null;
      if (!tpl || !meterObj || meterObj.template_id !== tpl.id || meterObj.excerpt_note) {
        return false;
      }
      const tplLineCount = Array.isArray(tpl.stanzas)
        ? tpl.stanzas.reduce((sum, st) => sum + (Array.isArray(st) ? st.length : 0), 0)
        : 0;
      const poemLineCount = Array.isArray(meterObj.lines) ? meterObj.lines.length : 0;
      return tplLineCount > 0 && tplLineCount === poemLineCount;
    }

    highlightDockPair(lineIdx, on) {
      const idxStr = String(lineIdx);
      const shouldLink = Boolean(on && this.meterMode === "docked" && this.canLinkDockLines());
      if (this.backVerses && typeof this.backVerses.querySelectorAll === "function") {
        this.backVerses.querySelectorAll(`[data-line-index="${idxStr}"]`).forEach(el => {
          el.classList.toggle("is-linked", shouldLink);
        });
      }
      if (this.dockLines && typeof this.dockLines.querySelectorAll === "function") {
        this.dockLines.querySelectorAll(`[data-line-index="${idxStr}"]`).forEach(el => {
          el.classList.toggle("is-linked", shouldLink);
        });
      }
    }

    renderDockPanel() {
      const tpl = this.dockedTemplate;
      if (!tpl || !this.dockPanel) return;

      if (this.dockTitle) {
        this.dockTitle.textContent = tpl.name || tpl.id || "词谱";
      }
      if (this.dockSpec) {
        const src = tpl.source ? `（${tpl.source}）` : "";
        this.dockSpec.textContent = `${tpl.spec || ""}${src}`;
      }
      if (this.dockExcerptNote) {
        const meterObj = this.currentPoemMeter && this.currentPoemMeter.meter ? this.currentPoemMeter.meter : null;
        const note = (meterObj && meterObj.template_id === tpl.id && meterObj.excerpt_note) ? meterObj.excerpt_note : "";
        this.dockExcerptNote.textContent = note;
        this.dockExcerptNote.hidden = !note;
      }

      if (this.dockLines) {
        this.dockLines.innerHTML = "";
        const stanzas = Array.isArray(tpl.stanzas) ? tpl.stanzas : [];
        let flatIdx = 0;
        let rhymeSeq = 0;
        stanzas.forEach((stanza, sIdx) => {
          if (sIdx > 0) {
            const divider = document.createElement("div");
            divider.className = "dock-stanza-divider";
            divider.textContent = stanzas.length === 2 ? "下片" : `第${sIdx + 1}片`;
            this.dockLines.appendChild(divider);
          }
          (Array.isArray(stanza) ? stanza : []).forEach(lineItems => {
            const lineDiv = document.createElement("div");
            lineDiv.className = "dock-line";
            lineDiv.setAttribute("data-line-index", String(flatIdx++));

            let symsHtml = "";
            (Array.isArray(lineItems) ? lineItems : []).forEach(item => {
              if (!item) return;
              if (item.p) {
                symsHtml += `<span class="dock-punc">${escapeHtml(item.p)}</span>`;
              } else {
                const ring = item.r ? brushRhymeRingHtml(item.rc || "red", Boolean(item.opt), rhymeSeq++) : "";
                symsHtml += `<span class="dock-sym-cell${item.r ? " has-rhyme" : ""}">${toneSvg(item.t, 10)}${ring}</span>`;
              }
            });

            const noteInfo = buildDockLineRhymeNote(lineItems);
            const badgeCls = noteInfo
              ? `dock-rhyme-note ${noteInfo.isInk ? "is-rhyme-b" : "is-rhyme-a"}${noteInfo.isOptional ? " is-optional" : ""}`
              : "";
            const noteHtml = noteInfo ? `<span class="${badgeCls}">${escapeHtml(noteInfo.label)}</span>` : "";

            lineDiv.innerHTML = `<div class="dock-line-top"><div class="dock-symbols">${symsHtml}</div>${noteHtml}</div>`;
            this.dockLines.appendChild(lineDiv);
          });
        });
      }

      const collected = this.isTemplateLiked(tpl.id);
      if (this.btnDockCollect) {
        this.btnDockCollect.classList.toggle("is-collected", collected);
      }
      if (this.dockCollectText) {
        this.dockCollectText.textContent = collected ? "已收入私藏词谱" : "收谱入册";
      }

      if (this.btnDockLoadSample) {
        const curTid = this.currentPoemMeter && this.currentPoemMeter.meter ? this.currentPoemMeter.meter.template_id : "";
        const samplePid = tpl.sample_poem_id || "";
        const showSample = Boolean(
          samplePid &&
          this.currentPoem &&
          this.currentPoem.id !== samplePid &&
          curTid !== tpl.id
        );
        this.btnDockLoadSample.hidden = !showSample;
      }
    }

    async toggleCollectMeterTemplate(tpl) {
      if (!tpl || !(tpl.template_id || tpl.id)) return;
      const tid = tpl.template_id || tpl.id;
      const willLike = !this.isTemplateLiked(tid);
      const updated = await this.api.toggleMeterLike(tpl, willLike);
      if (updated && Array.isArray(updated.liked_meters)) {
        this.likedMeters = normalizeLikedMeters(updated.liked_meters);
      } else {
        const local = this.api.getLocalPreferences();
        this.likedMeters = normalizeLikedMeters(local.liked_meters);
      }
      showToast(willLike ? `已收藏《${tpl.name || tid}》词谱入册` : `已从册页移出《${tpl.name || tid}》词谱`);
      this.syncMeterUI();
      this.updateOverviewAndKpis();
      this.renderNotebook();
    }

    async toggleCollectCurrentMeter() {
      if (!this.currentPoemMeter && this.currentPoem && this.api && typeof this.api.getPoemMeter === "function") {
        await this.loadAndSyncPoemMeter(this.currentPoem);
      }
      const tpl = this.currentPoemMeter && this.currentPoemMeter.template ? this.currentPoemMeter.template : null;
      if (!tpl) return;
      await this.toggleCollectMeterTemplate(tpl);
    }

    async toggleCollectDockMeter() {
      const tpl = this.dockedTemplate || (this.currentPoemMeter && this.currentPoemMeter.template) || null;
      if (!tpl) return;
      await this.toggleCollectMeterTemplate(tpl);
    }

    loadDockSamplePoem() {
      const tpl = this.dockedTemplate;
      if (!tpl || !tpl.sample_poem_id || !this.dataset || !Array.isArray(this.dataset.poems)) return;
      const samplePoem = this.dataset.poems.find(p => p.id === tpl.sample_poem_id);
      if (!samplePoem) return;
      this.dockedFromSaved = false;
      this.currentPoem = samplePoem;
      if (!this.isFlipped) {
        this.toggleFlip();
      }
      this.renderCurrentPoem();
      if (this.dwellTracker) {
        this.dwellTracker.trackPoem(samplePoem.id);
      }
      showToast(`已呈上范词《${samplePoem.title}》对照`);
    }

    async openSavedMeterOnLeft(templateId) {
      const tid = String(templateId || "").trim();
      if (!tid || !this.api || typeof this.api.getMeterTemplate !== "function") return;
      const tpl = await this.api.getMeterTemplate(tid);
      if (!tpl) {
        showToast("暂未能读取该词谱定格");
        return;
      }
      this.dockedTemplate = tpl;
      this.dockedFromSaved = true;
      this.dockOverlayEnabled = false;
      if (!this.isFlipped) {
        this.toggleFlip();
      }
      this.setMeterMode("docked");
      const target = this.deskSplit || this.root;
      if (target && typeof target.scrollIntoView === "function") {
        target.scrollIntoView({ behavior: "smooth", block: "start" });
      }
      showToast(`已将《${tpl.name || tid}》词谱移至左案对照`);
    }

    showCharTooltip(cell) {
      if (!this.charTooltip || !cell) return;
      const ch = cell.getAttribute("data-tip-ch") || "";
      const desc = cell.getAttribute("data-tip-desc") || "";
      if (!ch || !desc) return;
      const rect = typeof cell.getBoundingClientRect === "function" ? cell.getBoundingClientRect() : null;
      if (!rect) return;
      this.charTooltip.innerHTML = `<b>「${escapeHtml(ch)}」</b>${escapeHtml(desc)}`;
      const left = Math.min((window.innerWidth || 1280) - 90, Math.max(90, rect.left + rect.width / 2));
      const top = Math.max(40, rect.top);
      this.charTooltip.style.left = `${left}px`;
      this.charTooltip.style.top = `${top}px`;
      this.charTooltip.hidden = false;
      this.charTooltip.setAttribute("aria-hidden", "false");
    }

    hideCharTooltip() {
      if (!this.charTooltip) return;
      this.charTooltip.hidden = true;
      this.charTooltip.setAttribute("aria-hidden", "true");
    }

    switchNotebookTab(tabName) {
      const mapping = [
        { key: "excerpts", tab: this.tabExcerpts, pane: this.paneExcerpts },
        { key: "poems", tab: this.tabPoems, pane: this.panePoems },
        { key: "meters", tab: this.tabMeters, pane: this.paneMeters }
      ];
      mapping.forEach(entry => {
        const active = entry.key === tabName;
        if (entry.tab) {
          entry.tab.classList.toggle("is-active", active);
          entry.tab.setAttribute("aria-selected", active ? "true" : "false");
        }
        if (entry.pane) {
          entry.pane.hidden = !active;
          entry.pane.classList.toggle("is-active", active);
        }
      });
    }

    isLineLiked(poemId, lineText) {
      const cleanLine = lineText.replace(PUNCT_REGEX, "").trim();
      if (!cleanLine) return false;
      return this.likedExcerpts.some(item => {
        if (item.poem_id !== poemId) return false;
        const cleanExc = (item.text || "").replace(PUNCT_REGEX, "").trim();
        return cleanExc === cleanLine;
      });
    }

    isExactExcerptLiked(poemId, text) {
      const cleanTarget = cleanExcerptText(text).replace(PUNCT_REGEX, "").trim();
      if (!cleanTarget) return false;
      return this.likedExcerpts.some(item => {
        if (item.poem_id !== poemId) return false;
        const cleanExc = (item.text || "").replace(PUNCT_REGEX, "").trim();
        return cleanExc === cleanTarget;
      });
    }

    findMatchingExcerptText(poemId, text) {
      const cleanTarget = cleanExcerptText(text).replace(PUNCT_REGEX, "").trim();
      const found = this.likedExcerpts.find(item => {
        if (item.poem_id !== poemId) return false;
        const cleanExc = (item.text || "").replace(PUNCT_REGEX, "").trim();
        return cleanExc === cleanTarget;
      });
      return found ? found.text : text;
    }

    async toggleCurrentPoemLike() {
      if (!this.currentPoem) return;
      const willLike = !this.likedPoemIds.has(this.currentPoem.id);
      if (willLike) this.likedPoemIds.add(this.currentPoem.id);
      else this.likedPoemIds.delete(this.currentPoem.id);

      this.updateLikeButtonsUI(this.currentPoem.id, willLike, willLike);
      showToast(willLike ? "已钤朱砂「心赏」印" : "已拭去此笺心赏印");

      const updated = await this.api.togglePoemLike(this.currentPoem, willLike);
      if (updated && Array.isArray(updated.liked_poem_ids)) {
        this.likedPoemIds = new Set(updated.liked_poem_ids);
      }
      if (updated && updated.tag_weights) this.tagWeights = updated.tag_weights;
      this.renderCurrentPoem();
      this.updateOverviewAndKpis();
      this.renderNotebook();
    }

    async toggleLineExcerptLike(lineText) {
      if (!this.currentPoem) return;
      const isAlready = this.isLineLiked(this.currentPoem.id, lineText);
      const willLike = !isAlready;
      const targetText = willLike ? lineText : this.findMatchingExcerptText(this.currentPoem.id, lineText);

      showToast(willLike ? "已将本句标入朱砂旁批" : "已移出朱砂旁批");
      const updated = await this.api.toggleExcerptLike(this.currentPoem, targetText, willLike);
      this.likedExcerpts = (updated && updated.liked_excerpts) ? updated.liked_excerpts : [];
      if (updated && updated.tag_weights) this.tagWeights = updated.tag_weights;

      this.renderBackVerses();
      this.updateOverviewAndKpis();
      this.renderNotebook();
    }

    async toggleCustomExcerptLike(excerptText) {
      if (!this.currentPoem || !excerptText) return;
      const cleaned = cleanExcerptText(excerptText);
      const isAlready = this.isExactExcerptLiked(this.currentPoem.id, cleaned);
      const willLike = !isAlready;
      const targetText = willLike ? cleaned : this.findMatchingExcerptText(this.currentPoem.id, cleaned);

      showToast(willLike ? "已将片语摘入朱砂旁批" : "已移出朱砂旁批");
      const updated = await this.api.toggleExcerptLike(this.currentPoem, targetText, willLike);
      this.likedExcerpts = (updated && updated.liked_excerpts) ? updated.liked_excerpts : [];
      if (updated && updated.tag_weights) this.tagWeights = updated.tag_weights;

      this.renderBackVerses();
      this.updateOverviewAndKpis();
      this.renderNotebook();
    }

    isSelectionInsideVerses(sel) {
      if (!this.isFlipped || !this.backVerses || !sel || sel.isCollapsed || sel.rangeCount === 0) {
        return false;
      }
      const range = sel.getRangeAt(0);
      const anchorEl = sel.anchorNode && sel.anchorNode.nodeType === 3 ? sel.anchorNode.parentNode : sel.anchorNode;
      const focusEl = sel.focusNode && sel.focusNode.nodeType === 3 ? sel.focusNode.parentNode : sel.focusNode;
      const commonEl = range.commonAncestorContainer && range.commonAncestorContainer.nodeType === 3
        ? range.commonAncestorContainer.parentNode
        : range.commonAncestorContainer;
      return Boolean(
        anchorEl && focusEl && commonEl &&
        this.backVerses.contains(anchorEl) &&
        this.backVerses.contains(focusEl) &&
        this.backVerses.contains(commonEl)
      );
    }

    isValidPoemExcerpt(cleaned) {
      if (!this.currentPoem || !cleaned) return false;
      const pureChinese = cleaned.replace(PUNCT_REGEX, "").trim();
      if (pureChinese.length < 2) return false;
      const fullText = (this.currentPoem.content || []).join("");
      if (fullText.includes(cleaned)) return true;
      const normFull = fullText.replace(PUNCT_REGEX, "");
      return normFull.includes(pureChinese);
    }

    evaluateVerseSelection(isPointerEnd) {
      const sel = window.getSelection();
      if (!this.isSelectionInsideVerses(sel)) {
        this.hidePopover();
        return;
      }

      const cleaned = cleanExcerptText(sel.toString());
      if (!this.isValidPoemExcerpt(cleaned)) {
        this.hidePopover();
        return;
      }

      if (isPointerEnd) {
        this._selectionCooldown = Date.now();
      }

      const range = sel.getRangeAt(0);
      const rect = range.getBoundingClientRect();
      this.currentSelectionText = cleaned;
      const alreadyLiked = this.isExactExcerptLiked(this.currentPoem.id, cleaned);
      if (this.popoverBtnText) {
        this.popoverBtnText.textContent = alreadyLiked ? "移出旁批" : "摘入旁批";
      }

      if (rect.width > 0 && rect.height > 0) {
        this.showPopover(rect);
      } else if (isPointerEnd && this.backVerses) {
        const fallbackRect = this.backVerses.getBoundingClientRect();
        this.showPopover(fallbackRect);
      } else {
        this.hidePopover();
      }
    }

    showPopover(rect) {
      if (!this.popover) return;
      const top = Math.max(44, rect.top - 6);
      const left = Math.min(window.innerWidth - 64, Math.max(64, rect.left + rect.width / 2));
      this.popover.style.top = `${top}px`;
      this.popover.style.left = `${left}px`;
      this.popover.hidden = false;
      this.popover.classList.add("is-visible");
      this.popover.setAttribute("aria-hidden", "false");
    }

    hidePopover() {
      if (this.popover) {
        this.popover.hidden = true;
        this.popover.classList.remove("is-visible");
        this.popover.setAttribute("aria-hidden", "true");
      }
      this.currentSelectionText = "";
    }

    updateOverviewAndKpis() {
      if (this.kpiLikedPoemsEl) this.kpiLikedPoemsEl.textContent = String(this.likedPoemIds.size);
      if (this.kpiLikedExcerptsEl) this.kpiLikedExcerptsEl.textContent = String(this.likedExcerpts.length);
      if (this.countExcerptsEl) this.countExcerptsEl.textContent = String(this.likedExcerpts.length);
      if (this.countPoemsEl) this.countPoemsEl.textContent = String(this.likedPoemIds.size);
      if (this.countMetersEl) this.countMetersEl.textContent = String(this.likedMeters.length);

      if (this.tasteNoteEl) {
        this.tasteNoteEl.textContent = generateTasteDescription(this.tagWeights, !this.api.isAuthenticated);
      }
    }

    renderNotebook() {
      if (this.excerptsBody) {
        this.excerptsBody.innerHTML = "";
        if (this.likedExcerpts.length === 0) {
          if (this.excerptsEmptyTip) this.excerptsEmptyTip.hidden = false;
        } else {
          if (this.excerptsEmptyTip) this.excerptsEmptyTip.hidden = true;
          this.likedExcerpts.forEach(item => {
            const poemMeta = (this.dataset && this.dataset.poems)
              ? this.dataset.poems.find(x => x.id === item.poem_id)
              : null;
            const resolvedTitle = item.poem_title || item.title || (poemMeta && poemMeta.title) || "诗篇";
            const resolvedAuthor = item.poem_author || item.author || (poemMeta && poemMeta.author) || "";

            const art = document.createElement("article");
            art.className = "notebook-item";
            art.setAttribute("data-poem-id", item.poem_id || "");
            art.setAttribute("data-excerpt-text", item.text || "");
            art.innerHTML = `
              <div class="notebook-item-main" role="button" tabindex="0" title="在上方卡片中查看此诗">
                <span class="cinnabar-dot" aria-hidden="true"></span>
                <p class="notebook-item-quote">${escapeHtml(item.text)}</p>
                <span class="notebook-item-source">〈${escapeHtml(resolvedTitle)}〉${escapeHtml(resolvedAuthor)}</span>
              </div>
              <button class="poetry-text-btn is-faint btn-remove-excerpt" type="button">移出</button>
            `;

            art.querySelector(".notebook-item-main").addEventListener("click", () => {
              if (this.dataset && this.dataset.poems) {
                const p = this.dataset.poems.find(x => x.id === item.poem_id);
                if (p) {
                  this.currentPoem = p;
                  this.renderCurrentPoem();
                  if (this.dwellTracker) {
                    this.dwellTracker.trackPoem(p.id);
                  }
                  if (!this.isFlipped) this.toggleFlip();
                  this.root.scrollIntoView({ behavior: "smooth", block: "start" });
                }
              }
            });

            art.querySelector("button").addEventListener("click", async e => {
              e.stopPropagation();
              const p = (this.dataset && this.dataset.poems)
                ? (this.dataset.poems.find(x => x.id === item.poem_id) || { id: item.poem_id, tags: item.tags || {} })
                : (this.currentPoem || { id: item.poem_id, tags: {} });
              const updated = await this.api.toggleExcerptLike(p, item.text, false);
              this.likedExcerpts = (updated && updated.liked_excerpts) ? updated.liked_excerpts : [];
              if (updated && updated.tag_weights) this.tagWeights = updated.tag_weights;
              this.renderBackVerses();
              this.updateOverviewAndKpis();
              this.renderNotebook();
              showToast("已移出朱砂旁批");
            });

            this.excerptsBody.appendChild(art);
          });
        }
      }

      if (this.poemsBody && this.dataset && this.dataset.poems) {
        this.poemsBody.innerHTML = "";
        const likedList = this.dataset.poems.filter(p => this.likedPoemIds.has(p.id));
        if (likedList.length === 0) {
          if (this.poemsEmptyTip) this.poemsEmptyTip.hidden = false;
        } else {
          if (this.poemsEmptyTip) this.poemsEmptyTip.hidden = true;
          likedList.forEach(p => {
            const art = document.createElement("article");
            art.className = "notebook-item";
            art.setAttribute("data-poem-id", p.id);
            art.innerHTML = `
              <div class="notebook-item-main" role="button" tabindex="0" title="在上方卡片中展读此诗">
                <span class="cinnabar-dot" aria-hidden="true"></span>
                <p class="notebook-item-quote">《${escapeHtml(p.title)}》</p>
                <span class="notebook-item-source">${escapeHtml(p.dynasty)} · ${escapeHtml(p.author)}</span>
              </div>
              <button class="poetry-text-btn is-faint btn-remove-poem" type="button">移出</button>
            `;

            art.querySelector(".notebook-item-main").addEventListener("click", () => {
              this.currentPoem = p;
              this.renderCurrentPoem();
              if (this.dwellTracker) {
                this.dwellTracker.trackPoem(p.id);
              }
              if (this.isFlipped) this.toggleFlip();
              this.root.scrollIntoView({ behavior: "smooth", block: "start" });
            });

            art.querySelector("button").addEventListener("click", async e => {
              e.stopPropagation();
              this.likedPoemIds.delete(p.id);
              const updated = await this.api.togglePoemLike(p, false);
              if (updated && Array.isArray(updated.liked_poem_ids)) {
                this.likedPoemIds = new Set(updated.liked_poem_ids);
              }
              if (updated && updated.tag_weights) this.tagWeights = updated.tag_weights;
              this.renderCurrentPoem();
              this.updateOverviewAndKpis();
              this.renderNotebook();
              showToast("已移出全篇私藏");
            });

            this.poemsBody.appendChild(art);
          });
        }
      }

      if (this.metersBody) {
        this.metersBody.innerHTML = "";
        if (this.likedMeters.length === 0) {
          if (this.metersEmptyTip) this.metersEmptyTip.hidden = false;
        } else {
          if (this.metersEmptyTip) this.metersEmptyTip.hidden = true;
          this.likedMeters.forEach(item => {
            const art = document.createElement("article");
            art.className = "notebook-item meter-saved-row";
            art.setAttribute("data-template-id", item.template_id);
            const sampleSuffix = item.sample_label ? ` · 范词：${item.sample_label}` : "";
            art.innerHTML = `
              <div class="meter-saved-info" role="button" tabindex="0" title="将此词谱移至左案对照">
                <span class="meter-saved-name">〔${escapeHtml(item.name || item.template_id)}〕</span>
                <span class="meter-saved-meta">${escapeHtml(item.spec)}${escapeHtml(sampleSuffix)}</span>
              </div>
              <div class="meter-saved-actions">
                <button class="poetry-text-btn btn-open-meter-dock" type="button">移至左案对照 →</button>
                <button class="poetry-text-btn is-faint btn-remove-meter" type="button">移出</button>
              </div>
            `;

            const infoEl = art.querySelector(".meter-saved-info");
            if (infoEl) {
              infoEl.addEventListener("click", () => this.openSavedMeterOnLeft(item.template_id));
              infoEl.addEventListener("keydown", (e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  this.openSavedMeterOnLeft(item.template_id);
                }
              });
            }
            const openBtn = art.querySelector(".btn-open-meter-dock");
            if (openBtn) {
              openBtn.addEventListener("click", (e) => {
                e.stopPropagation();
                this.openSavedMeterOnLeft(item.template_id);
              });
            }
            const removeBtn = art.querySelector(".btn-remove-meter");
            if (removeBtn) {
              removeBtn.addEventListener("click", async (e) => {
                e.stopPropagation();
                await this.toggleCollectMeterTemplate(item);
              });
            }

            this.metersBody.appendChild(art);
          });
        }
      }
    }
  }

  // ==========================================
  // 6. 模块入口挂载
  // ==========================================
  if (typeof document !== "undefined") {
    document.addEventListener("DOMContentLoaded", () => {
      const sidebarEl = document.getElementById("sidebarPoetryCard");
      if (sidebarEl) {
        const isAuth = sidebarEl.getAttribute("data-authenticated") === "true";
        const apiClient = new PoetryDataClient(isAuth);
        new SidebarPoetryCard(sidebarEl, apiClient);
      }

      const hallEl = document.getElementById("poetryHall");
      if (hallEl) {
        const isAuth = hallEl.getAttribute("data-authenticated") === "true";
        const apiClient = new PoetryDataClient(isAuth);
        new PoetryHallApp(hallEl, apiClient);
      }
    });
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = {
      EFFECTIVE_DWELL_MS,
      EFFECTIVE_SEEN_SOURCE,
      PoetryDataClient,
      PoemDwellTracker,
      SidebarPoetryCard,
      SalonController,
      PoetryHallApp,
      pickNextPoem,
      generateTasteDescription,
      normalizeSeenCounts,
      normalizeRecentSeenIds,
      normalizeSeenDates,
      normalizeLikedMeters,
      mergeSeenState
    };
  }
})();
