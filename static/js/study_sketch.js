/**
 * static/js/study_sketch.js
 * 书房阅读器「朱批圈点」程序化手绘引擎（暴露 window.StudySketchEngine）
 *
 * 严格视觉原则：
 * 1. 纸面上仅绘制两类有机手绘笔触：红圈（circle）与跨行自适应波浪线（wavy）。
 * 2. 零背景高亮底色、零纸面裸写文字、零多余「注」字圆圈。
 * 3. 点击透明热区原地弹出视口级（position: fixed）清秀楷体注解小笺。
 */
(function (global) {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";

  // ============================================================
  // 1. 术语规范化与确定性伪随机数
  // ============================================================
  function stripParentheticalNotes(str) {
    return String(str || "")
      .replace(/[（(][^）)]*[）)]/g, "")
      .trim();
  }

  function normalizeTermKey(str) {
    let s = stripParentheticalNotes(str);
    s = s.replace(/\s+/g, "");
    s = s.replace(/^[“”"'‘’「」『』《》【】]+|[“”"'‘’「」『』《》【】]+$/g, "");
    return s.toLowerCase();
  }

  function extractCoreTerm(str) {
    let s = stripParentheticalNotes(str);
    s = s.replace(/^[“”"'‘’「」『』]+|[“”"'‘’「」『』]+$/g, "").trim();
    return s;
  }

  function makeRng(seedStr) {
    const str = String(seedStr || "zhipi");
    let h = 2166136261;
    for (let i = 0; i < str.length; i++) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    let s = (h >>> 0) || 1;
    return function nextRand() {
      s = (Math.imul(1664525, s) + 1013904223) >>> 0;
      return s / 4294967296;
    };
  }

  // ============================================================
  // 2. 三级语义定位与展页坐标系转换
  // ============================================================
  function collectTextSegments(rootEl) {
    const walker = document.createTreeWalker(rootEl, NodeFilter.SHOW_TEXT);
    const segs = [];
    let full = "";
    let node;
    while ((node = walker.nextNode())) {
      const val = node.nodeValue || "";
      if (!val) continue;
      const start = full.length;
      full += val;
      segs.push({ node, start, end: full.length });
    }
    return { full, segs };
  }

  function buildRangeFromIndices(segs, startIdx, endIdx) {
    if (startIdx < 0 || endIdx <= startIdx || !segs.length) return null;
    let sSeg = null;
    let eSeg = null;
    for (let i = 0; i < segs.length; i++) {
      const seg = segs[i];
      if (!sSeg && startIdx >= seg.start && startIdx < seg.end) {
        sSeg = seg;
      }
      if (endIdx > seg.start && endIdx <= seg.end) {
        eSeg = seg;
        break;
      }
    }
    if (!sSeg || !eSeg) return null;
    try {
      const range = document.createRange();
      range.setStart(sSeg.node, Math.max(0, startIdx - sSeg.start));
      range.setEnd(eSeg.node, Math.max(0, endIdx - eSeg.start));
      return range;
    } catch (e) {
      return null;
    }
  }

  function normalizeCharForMatch(ch, stripPunct) {
    if (/\s/.test(ch)) return "";
    if (ch === "“" || ch === "”" || ch === "「" || ch === "」" || ch === "『" || ch === "』") return '"';
    if (ch === "‘" || ch === "’") return "'";
    if (ch === "—" || ch === "–" || ch === "―") return "-";
    if (stripPunct && /[，,。.；;：:！!？?、"'()（）[\]【】<>《》\-—–―·…]/.test(ch)) {
      return "";
    }
    return ch;
  }

  function buildNormalizedTextWithMap(text, stripPunct) {
    let norm = "";
    const idxMap = [];
    for (let i = 0; i < text.length; i++) {
      const mapped = normalizeCharForMatch(text[i], stripPunct);
      if (!mapped) continue;
      norm += mapped;
      idxMap.push(i);
    }
    return { norm, idxMap };
  }

  function normalizeQuoteString(quote, stripPunct) {
    let out = "";
    for (let i = 0; i < quote.length; i++) {
      const mapped = normalizeCharForMatch(quote[i], stripPunct);
      if (mapped) out += mapped;
    }
    return out;
  }

  function matchRangeInElement(el, quote, mode) {
    if (!el || !quote) return null;
    const { full, segs } = collectTextSegments(el);
    if (!full || !segs.length) return null;

    if (mode === "exact") {
      const idx = full.indexOf(quote);
      if (idx === -1) return null;
      return buildRangeFromIndices(segs, idx, idx + quote.length);
    }

    const stripPunct = mode === "fuzzy_nopunct";
    const normQuote = normalizeQuoteString(quote, stripPunct);
    if (!normQuote || normQuote.length < 2) return null;

    const { norm, idxMap } = buildNormalizedTextWithMap(full, stripPunct);
    const hitIdx = norm.indexOf(normQuote);
    if (hitIdx === -1) return null;

    const origStart = idxMap[hitIdx];
    const origEnd = idxMap[hitIdx + normQuote.length - 1] + 1;
    return buildRangeFromIndices(segs, origStart, origEnd);
  }

  /**
   * 将 Range 转为相对 trackEl（#epubPagedTrack）局部坐标系的逐行矩形列表。
   * 展页模式下 trackEl 带有 translateX(...)，getBoundingClientRect() 与 range.getClientRects()
   * 同处视口坐标系，差值会自动抵消 translateX，得到恒定的 track 局部坐标。
   */
  function rangeToLineRects(range, trackEl) {
    if (!range || !trackEl) return [];
    const trackRect = trackEl.getBoundingClientRect();
    const raw = Array.from(range.getClientRects()).filter((r) => r.width > 1.5 && r.height > 4);
    const lines = [];

    for (let i = 0; i < raw.length; i++) {
      const r = raw[i];
      const x = r.left - trackRect.left;
      const y = r.top - trackRect.top;
      const prev = lines[lines.length - 1];
      const maxH = prev ? Math.max(prev.height, r.height) : r.height;
      const minH = prev ? Math.min(prev.height, r.height) : r.height;
      const sameRowY = prev && Math.abs(prev.y - y) < minH * 0.55;
      // 防止 CSS multi-column 跨列时把左列末尾与右列顶部同高度的碎片误合并
      const horizGap = prev
        ? Math.max(x - (prev.x + prev.width), prev.x - (x + r.width))
        : Infinity;
      const adjacentX = prev && horizGap <= Math.max(22, maxH * 1.4);

      if (sameRowY && adjacentX) {
        const left = Math.min(prev.x, x);
        const top = Math.min(prev.y, y);
        const right = Math.max(prev.x + prev.width, x + r.width);
        const bottom = Math.max(prev.y + prev.height, y + r.height);
        prev.x = left;
        prev.y = top;
        prev.width = right - left;
        prev.height = bottom - top;
      } else {
        lines.push({ x, y, width: r.width, height: r.height });
      }
    }
    return lines;
  }

  function findQuoteRects(quote, blockIndex, contentEl, trackEl, spineIndex) {
    const cleanQuote = String(quote || "").trim();
    if (!cleanQuote || !contentEl || !trackEl) return [];

    const allBlocks = Array.from(contentEl.querySelectorAll("[data-block-idx]"));
    const hasSpine = typeof spineIndex === "number" && !Number.isNaN(spineIndex) && spineIndex >= 0;
    const blockMap = new Map();
    const spineBlockMap = new Map();
    for (let i = 0; i < allBlocks.length; i++) {
      const bIdx = parseInt(allBlocks[i].getAttribute("data-block-idx") || "-1", 10);
      if (Number.isNaN(bIdx) || bIdx < 0) continue;
      if (!blockMap.has(bIdx)) {
        blockMap.set(bIdx, allBlocks[i]);
      }
      const sAttr = allBlocks[i].getAttribute("data-spine-idx");
      if (sAttr !== null && sAttr !== "") {
        const sIdx = parseInt(sAttr, 10);
        if (!Number.isNaN(sIdx)) {
          const skey = `${sIdx}:${bIdx}`;
          if (!spineBlockMap.has(skey)) {
            spineBlockMap.set(skey, allBlocks[i]);
          }
        }
      }
    }

    const targetIdx = typeof blockIndex === "number" && !Number.isNaN(blockIndex) ? blockIndex : -1;
    const primaryBlock =
      targetIdx >= 0
        ? (hasSpine && spineBlockMap.get(`${spineIndex}:${targetIdx}`)) || blockMap.get(targetIdx)
        : null;

    // 1. Level 1：在指定 [data-block-idx] 内精确匹配（失败则在该段内做空白/引号归一化）
    if (primaryBlock) {
      const rExact = matchRangeInElement(primaryBlock, cleanQuote, "exact");
      if (rExact) {
        const rects = rangeToLineRects(rExact, trackEl);
        if (rects.length) return rects;
      }
      const rNorm = matchRangeInElement(primaryBlock, cleanQuote, "fuzzy_quote");
      if (rNorm) {
        const rects = rangeToLineRects(rNorm, trackEl);
        if (rects.length) return rects;
      }
    }

    // 2. Level 2：在相邻 ±2 段，以及全章其它段落中精确匹配
    const candidateBlocks = [];
    const seen = new Set();
    if (primaryBlock) seen.add(primaryBlock);

    if (targetIdx >= 0) {
      const nearOffsets = [-1, 1, -2, 2];
      for (let i = 0; i < nearOffsets.length; i++) {
        const nb = blockMap.get(targetIdx + nearOffsets[i]);
        if (nb && !seen.has(nb)) {
          seen.add(nb);
          candidateBlocks.push(nb);
        }
      }
    }
    for (let i = 0; i < allBlocks.length; i++) {
      if (!seen.has(allBlocks[i])) {
        seen.add(allBlocks[i]);
        candidateBlocks.push(allBlocks[i]);
      }
    }

    for (let i = 0; i < candidateBlocks.length; i++) {
      const rExact = matchRangeInElement(candidateBlocks[i], cleanQuote, "exact");
      if (rExact) {
        const rects = rangeToLineRects(rExact, trackEl);
        if (rects.length) return rects;
      }
    }

    // 3. Level 3：去空白/中英文引号归一化，以及去标点模糊匹配（先局部段，再全章容器兜底）
    const orderedFuzzyBlocks = primaryBlock ? [primaryBlock, ...candidateBlocks] : candidateBlocks;
    for (let i = 0; i < orderedFuzzyBlocks.length; i++) {
      const rNorm = matchRangeInElement(orderedFuzzyBlocks[i], cleanQuote, "fuzzy_quote");
      if (rNorm) {
        const rects = rangeToLineRects(rNorm, trackEl);
        if (rects.length) return rects;
      }
    }
    for (let i = 0; i < orderedFuzzyBlocks.length; i++) {
      const rLoose = matchRangeInElement(orderedFuzzyBlocks[i], cleanQuote, "fuzzy_nopunct");
      if (rLoose) {
        const rects = rangeToLineRects(rLoose, trackEl);
        if (rects.length) return rects;
      }
    }

    // 最终整章兜底（应对跨块引用或缺少 data-block-idx）
    const rWholeExact = matchRangeInElement(contentEl, cleanQuote, "exact");
    if (rWholeExact) {
      const rects = rangeToLineRects(rWholeExact, trackEl);
      if (rects.length) return rects;
    }
    const rWholeFuzzy = matchRangeInElement(contentEl, cleanQuote, "fuzzy_quote");
    if (rWholeFuzzy) {
      const rects = rangeToLineRects(rWholeFuzzy, trackEl);
      if (rects.length) return rects;
    }
    return [];
  }

  // ============================================================
  // 3. 程序化有机笔触原语（红圈、波浪线、预留箭头与连弧）
  // ============================================================
  function pointsToSmoothPath(pts) {
    if (!pts || !pts.length) return "";
    let d = `M ${pts[0].x.toFixed(1)} ${pts[0].y.toFixed(1)}`;
    for (let i = 0; i < pts.length - 1; i++) {
      const p0 = pts[Math.max(0, i - 1)];
      const p1 = pts[i];
      const p2 = pts[i + 1];
      const p3 = pts[Math.min(pts.length - 1, i + 2)];
      const cp1x = p1.x + (p2.x - p0.x) / 6;
      const cp1y = p1.y + (p2.y - p0.y) / 6;
      const cp2x = p2.x - (p3.x - p1.x) / 6;
      const cp2y = p2.y - (p3.y - p1.y) / 6;
      d += ` C ${cp1x.toFixed(1)} ${cp1y.toFixed(1)}, ${cp2x.toFixed(1)} ${cp2y.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
    }
    return d;
  }

  function buildOrganicCircle(rect, seed) {
    const rng = makeRng(seed);
    const padX = Math.max(6, Math.min(11, rect.height * 0.34));
    const padY = Math.max(3.5, Math.min(6.5, rect.height * 0.2));
    const cx = rect.x + rect.width / 2 + (rng() - 0.5) * 1.2;
    const cy = rect.y + rect.height / 2 + (rng() - 0.5) * 1.1;
    const rx = rect.width / 2 + padX;
    const ry = rect.height / 2 + padY;
    const startAngle = -Math.PI * 0.65 + (rng() - 0.5) * 0.14;
    // 起收笔交叠 12°~18°（0.21~0.314 rad）
    const overlapRad = 0.21 + rng() * 0.104;
    const sweep = Math.PI * 2 + overlapRad;
    const pts = [];
    for (let i = 0; i <= 16; i++) {
      const ang = startAngle + sweep * (i / 16);
      const flare = i === 0 ? 1.06 : i === 16 ? 1.04 : 1;
      pts.push({
        x: cx + Math.cos(ang) * rx * flare + (rng() - 0.5) * 1.9,
        y: cy + Math.sin(ang) * ry * flare + (rng() - 0.5) * 1.7
      });
    }
    return pointsToSmoothPath(pts);
  }

  function buildOrganicWavy(rects, seed) {
    const rng = makeRng(seed);
    return rects.map((r) => {
      const yBase = r.y + r.height + 1.5;
      const startX = r.x - 1;
      const endX = r.x + r.width + 1.5;
      const span = Math.max(14, endX - startX);
      const count = Math.max(2, Math.round(span / (11 + rng() * 1.8)));
      const step = span / count;
      let d = `M ${startX.toFixed(1)} ${(yBase + (rng() - 0.5) * 0.8).toFixed(1)}`;
      for (let i = 0; i < count; i++) {
        const x1 = startX + step * (i + 0.5);
        const x2 = startX + step * (i + 1);
        const amp = (1.85 + rng() * 0.85) * (i % 2 === 0 ? 1 : -1);
        d += ` Q ${x1.toFixed(1)} ${(yBase + amp).toFixed(1)}, ${x2.toFixed(1)} ${(yBase + (rng() - 0.5) * 0.8).toFixed(1)}`;
      }
      return d;
    });
  }

  function drawOrganicArrow(svgLayer, fromPt, toPt, opts) {
    if (!svgLayer || !fromPt || !toPt) return [];
    const o = opts || {};
    const rng = makeRng(o.seed || `${fromPt.x},${fromPt.y}->${toPt.x},${toPt.y}`);
    const dx = toPt.x - fromPt.x;
    const dy = toPt.y - fromPt.y;
    const dist = Math.hypot(dx, dy) || 1;
    const nx = -dy / dist;
    const ny = dx / dist;
    const curveOffset = (o.curve !== undefined ? o.curve : Math.min(36, dist * 0.16)) * (rng() > 0.5 ? 1 : -1);
    const cpx = (fromPt.x + toPt.x) / 2 + nx * curveOffset;
    const cpy = (fromPt.y + toPt.y) / 2 + ny * curveOffset;

    const shaft = document.createElementNS(SVG_NS, "path");
    shaft.setAttribute(
      "d",
      `M ${fromPt.x.toFixed(1)} ${fromPt.y.toFixed(1)} Q ${cpx.toFixed(1)} ${cpy.toFixed(1)}, ${toPt.x.toFixed(1)} ${toPt.y.toFixed(1)}`
    );
    shaft.setAttribute("class", `zp-stroke ${o.className || "is-arrow"}`);
    if (o.dashed) shaft.setAttribute("stroke-dasharray", o.dashed === true ? "5 4" : String(o.dashed));
    svgLayer.appendChild(shaft);

    const ang = Math.atan2(toPt.y - cpy, toPt.x - cpx);
    const headLen = o.headLength || 8;
    const spread = 0.48;
    const h1x = toPt.x - Math.cos(ang - spread) * headLen;
    const h1y = toPt.y - Math.sin(ang - spread) * headLen;
    const h2x = toPt.x - Math.cos(ang + spread) * headLen;
    const h2y = toPt.y - Math.sin(ang + spread) * headLen;

    const head = document.createElementNS(SVG_NS, "path");
    head.setAttribute(
      "d",
      `M ${h1x.toFixed(1)} ${h1y.toFixed(1)} L ${toPt.x.toFixed(1)} ${toPt.y.toFixed(1)} L ${h2x.toFixed(1)} ${h2y.toFixed(1)}`
    );
    head.setAttribute("class", `zp-stroke ${o.className || "is-arrow"}`);
    svgLayer.appendChild(head);
    return [shaft, head];
  }

  function connectQuotes(svgLayer, contentEl, trackEl, quoteA, quoteB, opts) {
    const aSpec = typeof quoteA === "string" ? { quote: quoteA } : quoteA || {};
    const bSpec = typeof quoteB === "string" ? { quote: quoteB } : quoteB || {};
    const rectsA = findQuoteRects(aSpec.quote, aSpec.block_index, contentEl, trackEl);
    const rectsB = findQuoteRects(bSpec.quote, bSpec.block_index, contentEl, trackEl);
    if (!rectsA.length || !rectsB.length) return [];

    const ra = rectsA[0];
    const rb = rectsB[0];
    const fromPt = { x: ra.x + ra.width / 2, y: ra.y + ra.height / 2 };
    const toPt = { x: rb.x + rb.width / 2, y: rb.y + rb.height / 2 };
    return drawOrganicArrow(svgLayer, fromPt, toPt, Object.assign({ dashed: "5 4", className: "is-link-arc" }, opts || {}));
  }

  // ============================================================
  // 4. 引擎实例工厂
  // ============================================================
  function createEngine(options) {
    const opts = options || {};
    const svgLayer = opts.svgLayer;
    const hitLayer = opts.hitLayer;
    const popoverHost = opts.popoverHost;
    const trackEl = opts.trackEl;
    const contentEl = opts.contentEl;
    const sheetEl = opts.sheetEl || null;
    const onMarkKnown = typeof opts.onMarkKnown === "function" ? opts.onMarkKnown : null;
    const onAskCompanion = typeof opts.onAskCompanion === "function" ? opts.onAskCompanion : null;

    let visible = opts.visible !== false;
    let currentMarks = [];
    let knownKeySet = new Set();
    let runSeq = 0;
    let activePopover = null;
    let activeHitGroup = [];
    let renderedMarkKeys = new Set();
    let attemptedMarkKeys = new Set();
    let isDrawingLoop = false;

    function getMarkStableKey(mark) {
      if (!mark) return "";
      const bIdx = typeof mark.block_index === "number" && !Number.isNaN(mark.block_index) ? mark.block_index : -1;
      const sPrefix =
        typeof mark.spine_index === "number" && !Number.isNaN(mark.spine_index) ? `${mark.spine_index}:` : "";
      return `${sPrefix}${bIdx}|${String(mark.quote || "").trim()}`;
    }

    function syncVisibilityClass() {
      if (sheetEl) {
        sheetEl.classList.toggle("is-zhipi-off", !visible);
      }
      if (svgLayer) svgLayer.classList.toggle("is-hidden", !visible);
      if (hitLayer) hitLayer.classList.toggle("is-hidden", !visible);
    }

    function setKnownTerms(list) {
      knownKeySet = new Set();
      if (Array.isArray(list)) {
        for (let i = 0; i < list.length; i++) {
          const key = normalizeTermKey(list[i]);
          if (key) knownKeySet.add(key);
        }
      }
      if (currentMarks.length) {
        render(currentMarks, { instant: true });
      }
    }

    function isMarkFiltered(mark) {
      if (!mark || !knownKeySet.size) return false;
      const termKey = normalizeTermKey(mark.term || "");
      const quoteKey = normalizeTermKey(mark.quote || "");
      if (termKey && knownKeySet.has(termKey)) return true;
      if (quoteKey && knownKeySet.has(quoteKey)) return true;
      return false;
    }

    function getVisibleMarks() {
      return currentMarks.filter((m) => m && m.quote && !isMarkFiltered(m));
    }

    function closePopover() {
      if (activePopover) {
        activePopover.remove();
        activePopover = null;
      }
    }

    function clearLayersOnly() {
      closePopover();
      if (svgLayer) svgLayer.replaceChildren();
      if (hitLayer) hitLayer.replaceChildren();
      activeHitGroup = [];
      renderedMarkKeys.clear();
      attemptedMarkKeys.clear();
      isDrawingLoop = false;
    }

    function clear() {
      runSeq += 1;
      currentMarks = [];
      clearLayersOnly();
    }

    function positionPopoverFixed(pop, anchorHits) {
      const rects = anchorHits
        .map((el) => el.getBoundingClientRect())
        .filter((r) => r.width > 0 && r.height > 0);
      if (!rects.length) {
        closePopover();
        return;
      }

      const firstR = rects[0];
      const lastR = rects[rects.length - 1];
      const vw = global.innerWidth || document.documentElement.clientWidth || 1024;
      const vv = global.visualViewport;
      const vh =
        vv && typeof vv.height === "number"
          ? vv.height
          : global.innerHeight || document.documentElement.clientHeight || 768;
      const vvTop = vv && typeof vv.offsetTop === "number" ? vv.offsetTop : 0;

      const appEl =
        (sheetEl && typeof sheetEl.closest === "function" && sheetEl.closest(".reader-view")) ||
        document.getElementById("studyReaderApp");
      const isFoldSplit = Boolean(
        appEl && appEl.classList.contains("is-companion-open") && vw > 640 && vw <= 1040
      );

      if (isFoldSplit) {
        const foldMaxW = Math.max(200, Math.min(310, Math.floor(vw * 0.5) - 20));
        pop.style.maxWidth = `${foldMaxW}px`;
      } else {
        pop.style.maxWidth = "";
      }

      const popW = pop.offsetWidth || (isFoldSplit ? 280 : 310);
      const popH = pop.offsetHeight || 170;

      const minLeft = isFoldSplit ? 10 : 12;
      const maxRight = isFoldSplit ? Math.floor(vw * 0.5) - 10 : vw - 12;
      const maxLeft = Math.max(minLeft, maxRight - popW);
      const desiredLeft = firstR.left + firstR.width / 2 - popW / 2;
      const clampedLeft = Math.max(minLeft, Math.min(maxLeft, desiredLeft));

      const topBarSafe = Math.max(62, Math.round(vvTop) + 12);
      const vvBottom = Math.round(vvTop + vh);
      const bottomSafe = 16;
      const spaceBelow = vvBottom - bottomSafe - lastR.bottom;
      const spaceAbove = firstR.top - topBarSafe;

      let top;
      if (spaceBelow >= popH + 12) {
        top = lastR.bottom + 10;
      } else if (spaceAbove >= popH + 12) {
        top = firstR.top - popH - 10;
      } else {
        const maxTop = Math.max(topBarSafe, vvBottom - popH - bottomSafe);
        top = Math.max(topBarSafe, Math.min(maxTop, lastR.bottom + 10));
      }

      pop.style.left = `${Math.round(clampedLeft)}px`;
      pop.style.top = `${Math.round(top)}px`;
    }

    function openPopover(mark, hitElements) {
      closePopover();
      if (!popoverHost || !visible || !hitElements || !hitElements.length) return;

      const pop = document.createElement("div");
      pop.className = "zp-popover";
      pop.setAttribute("role", "dialog");
      pop.setAttribute("aria-label", mark.term || mark.quote || "朱批注解");

      const head = document.createElement("div");
      head.className = "zp-pop-head";
      const termEl = document.createElement("span");
      termEl.className = "zp-pop-term";
      termEl.textContent = mark.term || mark.quote || "";
      const kindEl = document.createElement("span");
      kindEl.className = "zp-pop-kind";
      kindEl.textContent = mark.kind || (mark.type === "circle" ? "核心圈点" : "难点句注");
      head.appendChild(termEl);
      head.appendChild(kindEl);
      pop.appendChild(head);

      const body = document.createElement("p");
      body.className = "zp-pop-body";
      body.textContent = mark.note || "";
      pop.appendChild(body);

      if (mark.source_ref && mark.source_ref.excerpt) {
        const refBox = document.createElement("div");
        refBox.className = "zp-pop-ref";
        const refMeta = document.createElement("div");
        refMeta.className = "zp-pop-ref-meta";
        const rawTitle = String(mark.source_ref.book_title || "").trim();
        const bTitle = rawTitle
          ? /^《.*》$/.test(rawTitle)
            ? rawTitle
            : `《${rawTitle}》`
          : "原著对照";
        const cTitle = mark.source_ref.chapter_title ? ` · ${mark.source_ref.chapter_title}` : "";
        refMeta.textContent = `${bTitle}${cTitle}`;
        const refQuote = document.createElement("p");
        refQuote.className = "zp-pop-ref-excerpt";
        const rawExcerpt = String(mark.source_ref.excerpt || "").trim();
        refQuote.textContent = /^「.*」$/.test(rawExcerpt) ? rawExcerpt : `「${rawExcerpt}」`;
        refBox.appendChild(refMeta);
        refBox.appendChild(refQuote);
        pop.appendChild(refBox);
      }

      const foot = document.createElement("div");
      foot.className = "zp-pop-foot";

      const knownBtn = document.createElement("button");
      knownBtn.className = "zp-known-btn";
      knownBtn.type = "button";
      knownBtn.textContent = "已掌握 · 不再提示";
      knownBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        closePopover();
        if (onMarkKnown) onMarkKnown(mark);
      });

      const askBtn = document.createElement("button");
      askBtn.className = "zp-ask-btn";
      askBtn.type = "button";
      askBtn.textContent = "带入对谈 ↗";
      askBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        closePopover();
        if (onAskCompanion) onAskCompanion(mark);
      });

      foot.appendChild(knownBtn);
      foot.appendChild(askBtn);
      pop.appendChild(foot);

      popoverHost.appendChild(pop);
      positionPopoverFixed(pop, hitElements);
      activePopover = pop;
    }

    function animatePath(pathEl, ms, seq, instant) {
      if (instant) return Promise.resolve(seq === runSeq);
      let len = 220;
      try {
        if (typeof pathEl.getTotalLength === "function") {
          len = Math.max(18, pathEl.getTotalLength());
        }
      } catch (e) {
        len = 220;
      }
      pathEl.style.strokeDasharray = `${len.toFixed(1)}`;
      pathEl.style.strokeDashoffset = `${len.toFixed(1)}`;
      pathEl.style.setProperty("--len", `${len.toFixed(1)}`);
      pathEl.style.setProperty("--ms", `${ms}ms`);
      void pathEl.getBoundingClientRect();
      pathEl.classList.add("is-drawing");
      return new Promise((resolve) => {
        global.setTimeout(() => resolve(seq === runSeq), ms);
      });
    }

    async function drawSingleMark(mark, idxHint, mySeq, instant) {
      const rects = findQuoteRects(mark.quote, mark.block_index, contentEl, trackEl, mark.spine_index);
      if (!rects.length) return false;

      const seed = `${mark.block_index !== undefined ? mark.block_index : idxHint}|${mark.quote}`;
      const strokeEls = [];
      const useCircle = mark.type === "circle" && rects.length === 1 && rects[0].width <= 210;

      if (useCircle) {
        const p = document.createElementNS(SVG_NS, "path");
        p.setAttribute("d", buildOrganicCircle(rects[0], seed));
        p.setAttribute("class", "zp-stroke is-circle");
        svgLayer.appendChild(p);
        strokeEls.push(p);
        if (!(await animatePath(p, 520, mySeq, instant))) {
          return null;
        }
      } else {
        const waveDs = buildOrganicWavy(rects, seed);
        for (let j = 0; j < waveDs.length; j++) {
          const p = document.createElementNS(SVG_NS, "path");
          p.setAttribute("d", waveDs[j]);
          p.setAttribute("class", "zp-stroke is-wavy");
          svgLayer.appendChild(p);
          strokeEls.push(p);
          if (!(await animatePath(p, 380, mySeq, instant))) {
            return null;
          }
        }
      }

      const hitEls = [];
      for (let k = 0; k < rects.length; k++) {
        const r = rects[k];
        const hit = document.createElement("div");
        hit.className = "zp-hit";
        hit.style.left = `${(r.x - 3).toFixed(1)}px`;
        hit.style.top = `${(r.y - 2).toFixed(1)}px`;
        hit.style.width = `${(r.width + 6).toFixed(1)}px`;
        hit.style.height = `${(r.height + 6).toFixed(1)}px`;
        hit.setAttribute("role", "button");
        hit.setAttribute("tabindex", "0");
        hit.setAttribute("aria-label", `查看「${mark.term || mark.quote}」朱批注解`);

        const onEnter = () => strokeEls.forEach((el) => el.classList.add("is-hover"));
        const onLeave = () => strokeEls.forEach((el) => el.classList.remove("is-hover"));
        const onOpen = (e) => {
          e.stopPropagation();
          openPopover(mark, hitEls);
        };

        hit.addEventListener("mouseenter", onEnter);
        hit.addEventListener("mouseleave", onLeave);
        hit.addEventListener("click", onOpen);
        hit.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onOpen(e);
          }
        });
        hitLayer.appendChild(hit);
        hitEls.push(hit);
      }
      activeHitGroup.push({ mark, hitEls });
      return true;
    }

    async function render(marks, renderOpts) {
      const rOpts = renderOpts || {};
      const instant = Boolean(rOpts.instant);
      const wantIncremental = Boolean(rOpts.incremental);
      currentMarks = Array.isArray(marks) ? marks.slice() : [];
      syncVisibilityClass();

      if (!visible || !svgLayer || !hitLayer || !contentEl || !trackEl) {
        if (!wantIncremental) {
          runSeq += 1;
          clearLayersOnly();
        }
        return { total: currentMarks.length, rendered: 0, filtered: 0 };
      }

      // 判断是否能安全走增量模式：已有画出的笔触全部仍在新列表中，避免 force 重标或黑名单变化残留旧笔触
      const initialActive = getVisibleMarks();
      const nextKeySet = new Set(initialActive.map(getMarkStableKey));
      let canIncremental = wantIncremental && (renderedMarkKeys.size > 0 || isDrawingLoop);
      if (canIncremental) {
        for (const existingKey of renderedMarkKeys) {
          if (!nextKeySet.has(existingKey)) {
            canIncremental = false;
            break;
          }
        }
      }

      if (canIncremental) {
        // 如果当前已有增量绘制循环在跑，直接返回，循环会自动消费新追加到 currentMarks 里的笔触
        if (isDrawingLoop) {
          return {
            total: currentMarks.length,
            rendered: renderedMarkKeys.size,
            filtered: Math.max(0, currentMarks.length - initialActive.length)
          };
        }
        const hasPending = initialActive.some((m) => !attemptedMarkKeys.has(getMarkStableKey(m)));
        if (!hasPending) {
          return {
            total: currentMarks.length,
            rendered: renderedMarkKeys.size,
            filtered: Math.max(0, currentMarks.length - initialActive.length)
          };
        }
      } else {
        runSeq += 1;
        clearLayersOnly();
      }

      const mySeq = runSeq;
      isDrawingLoop = true;

      try {
        while (mySeq === runSeq && visible) {
          const activeNow = getVisibleMarks();
          let nextMark = null;
          let nextIdx = -1;
          for (let i = 0; i < activeNow.length; i++) {
            const key = getMarkStableKey(activeNow[i]);
            if (key && !attemptedMarkKeys.has(key)) {
              nextMark = activeNow[i];
              nextIdx = i;
              break;
            }
          }
          if (!nextMark) break;

          const key = getMarkStableKey(nextMark);
          attemptedMarkKeys.add(key);

          const ok = await drawSingleMark(nextMark, nextIdx, mySeq, instant);
          if (ok === null || mySeq !== runSeq || !visible) {
            break;
          }
          if (ok) {
            renderedMarkKeys.add(key);
            if (!instant) {
              const morePending = getVisibleMarks().some((m) => !attemptedMarkKeys.has(getMarkStableKey(m)));
              if (morePending) {
                await new Promise((resolve) => global.setTimeout(resolve, 120));
              }
            }
          }
        }
      } finally {
        if (mySeq === runSeq) {
          isDrawingLoop = false;
        }
      }

      const finalActive = getVisibleMarks();
      return {
        total: currentMarks.length,
        rendered: renderedMarkKeys.size,
        filtered: Math.max(0, currentMarks.length - finalActive.length)
      };
    }

    function relayout() {
      closePopover();
      if (!visible || !currentMarks.length) return;
      render(currentMarks, { instant: true });
    }

    function setVisible(nextVisible) {
      visible = Boolean(nextVisible);
      syncVisibilityClass();
      if (!visible) {
        runSeq += 1;
        closePopover();
      } else if (currentMarks.length) {
        render(currentMarks, { instant: true });
      }
    }

    function getStats() {
      const visibleMarks = getVisibleMarks();
      return {
        total: currentMarks.length,
        visible: visibleMarks.length,
        filtered: Math.max(0, currentMarks.length - visibleMarks.length)
      };
    }

    // 点页面其它空白处自动收起小笺
    document.addEventListener("click", (e) => {
      if (!activePopover) return;
      if (activePopover.contains(e.target)) return;
      if (e.target && typeof e.target.closest === "function" && e.target.closest(".zp-hit")) return;
      closePopover();
    });

    syncVisibilityClass();

    return {
      render,
      relayout,
      setVisible,
      setKnownTerms,
      closePopover,
      clear,
      getStats,
      isVisible: () => visible,
      drawOrganicArrow: (fromPt, toPt, arrowOpts) => drawOrganicArrow(svgLayer, fromPt, toPt, arrowOpts),
      connectQuotes: (qA, qB, connOpts) => connectQuotes(svgLayer, contentEl, trackEl, qA, qB, connOpts)
    };
  }

  global.StudySketchEngine = {
    createEngine,
    normalizeTermKey,
    extractCoreTerm,
    buildOrganicCircle,
    buildOrganicWavy,
    drawOrganicArrow,
    connectQuotes
  };
})(window);
