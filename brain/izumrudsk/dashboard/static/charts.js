"use strict";
/* Минимальный модуль графиков на canvas: линии (с 95 % ДИ) и столбики. Без внешних библиотек. */

const PALETTE = ["#4fc3f7", "#ffb74d", "#81c784", "#e57373", "#ba68c8", "#fff176",
  "#4db6ac", "#f06292", "#90a4ae", "#a1887f", "#7986cb", "#aed581"];

/* Механизмы распределения: фиксированный цвет на всех экранах (легенда «Сравнения», таблица). */
const MECH_COLORS = {
  central: "#4fc3f7", cnp: "#ffb74d", vickrey: "#81c784", board: "#ba68c8", random: "#e57373",
};
function mechColor(seriesName) {
  const m = String(seriesName || "").split(" ")[0];
  if (MECH_COLORS[m]) return MECH_COLORS[m];
  let h = 0;                       // детерминированный запасной цвет для прочих серий
  for (const ch of String(seriesName)) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return PALETTE[h % PALETTE.length];
}

function fmtAxis(x) {
  if (typeof x !== "number" || !isFinite(x)) return "—";
  const a = Math.abs(x);
  if (a >= 100000) return (x / 1000).toFixed(0) + "к";
  if (a >= 1000) return (x / 1000).toFixed(1) + "к";
  if (a >= 10) return x.toFixed(0);
  if (a >= 1) return x.toFixed(1);
  if (a === 0) return "0";
  return x.toFixed(2);
}

function _setup(canvas) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 600;
  const h = canvas.clientHeight || 180;
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  ctx.font = "10px system-ui, sans-serif";
  return { ctx, w, h };
}

function _ticks(min, max, n) {
  const span = max - min || 1;
  const step = Math.pow(10, Math.floor(Math.log10(span / n)));
  const err = span / n / step;
  const mul = err >= 5 ? 5 : err >= 2 ? 2 : 1;
  const s = step * mul;
  const out = [];
  for (let v = Math.ceil(min / s) * s; v <= max + 1e-9; v += s) out.push(v);
  return out;
}

/* series: [{name, data:[y] | points:[{x,y,ci}], color}] — data при равномерной сетке от xMin */
function lineChart(canvas, cfg) {
  const { ctx, w, h } = _setup(canvas);
  const M = { l: 46, r: 14, t: cfg.legend ? 22 : 10, b: 24 };
  const xMin = cfg.xMin ?? 0;
  const xMax = cfg.xMax ?? 1;
  let yMin = cfg.yMin, yMax = cfg.yMax;
  const pts = [];
  for (const s of cfg.series) {
    const arr = s.points || (s.data || []).map((y, i) => ({ x: xMin + i, y }));
    s._pts = arr;
    for (const p of arr) {
      pts.push(p.y, p.y + (p.ci || 0), p.y - (p.ci || 0));
    }
  }
  if (pts.length) {
    if (yMin === null || yMin === undefined) yMin = Math.min(0, ...pts);
    if (yMax === null || yMax === undefined) yMax = Math.max(...pts);
  } else { yMin = 0; yMax = 1; }
  if (yMax === yMin) yMax = yMin + 1;
  const X = x => M.l + (x - xMin) / (xMax - xMin || 1) * (w - M.l - M.r);
  const Y = y => h - M.b - (y - yMin) / (yMax - yMin) * (h - M.t - M.b);
  ctx.strokeStyle = "#2a3244"; ctx.fillStyle = "#8892a6"; ctx.lineWidth = 1;
  for (const tv of _ticks(yMin, yMax, 4)) {
    const y = Y(tv);
    ctx.beginPath(); ctx.moveTo(M.l, y); ctx.lineTo(w - M.r, y); ctx.stroke();
    ctx.textAlign = "right"; ctx.fillText(fmtAxis(tv), M.l - 5, y + 3);
  }
  for (const tv of _ticks(xMin, xMax, 6)) {
    const x = X(tv);
    ctx.textAlign = "center";
    ctx.fillText(fmtAxis(tv), x, h - M.b + 12);
  }
  if (cfg.yLabel) { ctx.textAlign = "left"; ctx.fillText(cfg.yLabel, M.l, 10); }
  // линии и усы ДИ
  cfg.series.forEach((s, si) => {
    const color = s.color || PALETTE[si % PALETTE.length];
    const arr = s._pts || [];
    if (!arr.length) return;
    ctx.strokeStyle = color; ctx.lineWidth = 1.6;
    ctx.beginPath();
    arr.forEach((p, i) => { const x = X(p.x), y = Y(p.y); i ? ctx.lineTo(x, y) : ctx.moveTo(x, y); });
    ctx.stroke();
    if (arr.some(p => p.ci)) {
      ctx.lineWidth = 1;
      for (const p of arr) {
        const x = X(p.x);
        ctx.beginPath(); ctx.moveTo(x, Y(p.y - p.ci)); ctx.lineTo(x, Y(p.y + p.ci)); ctx.stroke();
        ctx.beginPath(); ctx.moveTo(x - 3, Y(p.y + p.ci)); ctx.lineTo(x + 3, Y(p.y + p.ci)); ctx.stroke();
        ctx.beginPath(); ctx.moveTo(x - 3, Y(p.y - p.ci)); ctx.lineTo(x + 3, Y(p.y - p.ci)); ctx.stroke();
      }
    }
    if (arr.length <= 40) {
      ctx.fillStyle = color;
      for (const p of arr) { ctx.beginPath(); ctx.arc(X(p.x), Y(p.y), 2.2, 0, 7); ctx.fill(); }
    }
  });
  // курсор текущего такта
  if (cfg.cursor !== null && cfg.cursor !== undefined && cfg.cursor >= xMin && cfg.cursor <= xMax) {
    const x = X(cfg.cursor);
    ctx.strokeStyle = "#e57373"; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(x, M.t); ctx.lineTo(x, h - M.b); ctx.stroke();
  }
  // легенда
  if (cfg.legend && cfg.series.length) {
    let lx = w - M.r;
    ctx.textAlign = "right";
    for (let si = cfg.series.length - 1; si >= 0; si--) {
      const s = cfg.series[si];
      const color = s.color || PALETTE[si % PALETTE.length];
      ctx.fillStyle = color;
      ctx.fillRect(lx - 8, M.t - 8, 8, 3);
      ctx.fillStyle = "#aeb8cc";
      const label = s.name || "";
      ctx.fillText(label, lx - 11, M.t - 4);
      lx -= 16 + ctx.measureText(label).width;
      if (lx < M.l + 100) break;
    }
  }
  if (cfg.onSeek) {
    canvas.onclick = e => {
      const r = canvas.getBoundingClientRect();
      const x = e.clientX - r.left;
      const v = xMin + (x - M.l) / (w - M.l - M.r) * (xMax - xMin);
      cfg.onSeek(Math.round(v));
    };
    canvas.style.cursor = "crosshair";
  } else {
    canvas.onclick = null;
    canvas.style.cursor = "default";
  }
}

/* ---------- столбики: группы по значению оси сетки, серии — механизмы ---------- */

const _BAR_TXT = { charW: 5.6, xCharW: 6.2, rotDeg: 40, maxLabel: 14 };

/* Чистая раскладка без DOM — используется barChart и проверкой геометрии (ui_check.py):
   возвращает прямоугольники всех текстов, чтобы проверять отсутствие наложений. */
function groupedBarLayout(cfg, w, h) {
  const groups = cfg.groups || [];
  const M = { l: 52, r: 14 };
  // 1. легенда справа сверху, перенос при нехватке ширины
  const seen = new Set();
  const legend = [];
  for (const g of groups) for (const v of g.values) {
    if (seen.has(v.name)) continue;
    seen.add(v.name);
    legend.push({ name: v.name, color: v.color });
  }
  let lx = w - M.r, rowY = 4;
  for (const it of legend) {
    const wIt = 16 + it.name.length * _BAR_TXT.charW;
    if (lx - wIt < M.l + 40) { rowY += 16; lx = w - M.r; }
    it.rect = { x: lx - wIt, y: rowY, w: wIt, h: 12 };
    it.swatch = [it.rect.x + 1, rowY + 4];
    lx = it.rect.x - 12;
  }
  M.t = rowY + 18 + (cfg.yLabel ? 14 : 0);
  // 2. подписи групп: горизонтально, если влезают, иначе все с поворотом и прореживанием
  const rot = Math.sin(_BAR_TXT.rotDeg * Math.PI / 180), cos = Math.cos(_BAR_TXT.rotDeg * Math.PI / 180);
  const labels = groups.map(g => {
    let s = String(g.label ?? "");
    if (s.length > _BAR_TXT.maxLabel) s = s.slice(0, _BAR_TXT.maxLabel - 1) + "…";
    return s;
  });
  const maxW = Math.max(0, ...labels.map(s => s.length * _BAR_TXT.xCharW));
  const slot = (w - M.l - M.r) / (groups.length || 1);
  const horizontal = maxW + 6 <= slot;
  const step = horizontal ? 1 : Math.max(1, Math.ceil((maxW * cos + 10) / slot));
  M.b = horizontal ? 40 : Math.min(h * 0.5, 20 + maxW * rot + 10);
  // 3. масштаб Y и столбики
  let yMax = 0;
  for (const g of groups) for (const v of g.values) yMax = Math.max(yMax, (v.mean || 0) + (v.ci || 0));
  if (yMax <= 0) yMax = 1;
  const plotW = w - M.l - M.r, plotH = h - M.t - M.b;
  const Y = y => M.t + plotH - y / yMax * plotH;
  const yTicks = _ticks(0, yMax, 4);
  const rects = [];
  const yLabelRect = cfg.yLabel ? { x: M.l, y: M.t - 12, w: cfg.yLabel.length * _BAR_TXT.charW + 4, h: 11, kind: "ylabel" } : null;
  if (yLabelRect) rects.push(yLabelRect);
  for (const tv of yTicks) rects.push({ x: 2, y: Y(tv) - 5, w: M.l - 8, h: 10, kind: "y" });
  const out = { M, yMax, yTicks, slot, plotH, w, h, yLabelRect, groups: [], bars: [], legend, rects };
  const groupW = slot * 0.78;
  groups.forEach((g, gi) => {
    const nB = g.values.length || 1;
    const barW = Math.min(46, groupW / nB);
    const gw = barW * nB;
    const cx = M.l + slot * gi + slot / 2;
    const grp = { label: labels[gi], cx, showLabel: labels[gi] !== "" && (horizontal || gi % step === 0) };
    if (grp.showLabel) {
      if (horizontal) {
        const tw = labels[gi].length * _BAR_TXT.xCharW;
        grp.rect = { x: cx - tw / 2, y: h - M.b + 4, w: tw, h: 11, kind: "x" };
        grp.anchor = [cx, h - M.b + 14];
        grp.rot = 0;
      } else {
        const tw = labels[gi].length * _BAR_TXT.xCharW;
        grp.anchor = [cx + 3, h - M.b + 16];
        grp.rect = { x: grp.anchor[0] - tw * cos, y: grp.anchor[1] - 10, w: tw * cos + 4, h: tw * rot + 12, kind: "x" };
        grp.rot = -_BAR_TXT.rotDeg;
      }
      rects.push(grp.rect);
    }
    out.groups.push(grp);
    g.values.forEach((v, vi) => {
      const x0 = cx - gw / 2 + vi * barW;
      const bar = {
        name: v.name, color: v.color,
        x0, x1: x0 + barW - Math.min(4, barW * 0.12),
        yTop: Y(v.mean), yBase: Y(0),
        wTop: v.ci ? Y(v.mean + v.ci) : null, wBot: v.ci ? Y(Math.max(0, v.mean - v.ci)) : null,
      };
      // значение над столбиком: только если влезает по ширине и не залезает в легенду
      const txt = fmtAxis(v.mean);
      const vw = txt.length * _BAR_TXT.charW + 4;
      const vy = (bar.wTop ?? bar.yTop) - 13;
      if (vw <= barW - 2 && vy >= M.t + 1) {
        bar.value = { text: txt, x: (x0 + bar.x1) / 2, y: vy + 9, rect: { x: (x0 + bar.x1) / 2 - vw / 2, y: vy, w: vw, h: 10, kind: "value" } };
        rects.push(bar.value.rect);
      }
      out.bars.push(bar);
    });
  });
  for (const it of legend) rects.push({ ...it.rect, kind: "legend" });
  return out;
}

/* Отрисовка сгруппированных столбиков по раскладке groupedBarLayout. */
function barChart(canvas, cfg) {
  const { ctx, w, h } = _setup(canvas);
  const L = groupedBarLayout(cfg, w, h);
  const M = L.M;
  ctx.strokeStyle = "#2a3244"; ctx.fillStyle = "#8892a6"; ctx.lineWidth = 1;
  const Y = y => M.t + L.plotH - y / L.yMax * L.plotH;
  for (const tv of L.yTicks) {
    ctx.beginPath(); ctx.moveTo(M.l, Y(tv)); ctx.lineTo(w - M.r, Y(tv)); ctx.stroke();
    ctx.textAlign = "right"; ctx.fillText(fmtAxis(tv), M.l - 5, Y(tv) + 3);
  }
  if (cfg.yLabel) { ctx.textAlign = "left"; ctx.fillStyle = "#aeb8cc"; ctx.fillText(cfg.yLabel, M.l, M.t - 3); }
  for (const b of L.bars) {
    ctx.fillStyle = b.color;
    ctx.fillRect(b.x0, b.yTop, b.x1 - b.x0, b.yBase - b.yTop);
    ctx.strokeStyle = b.color; ctx.lineWidth = 1.4;
    if (b.wTop !== null && b.wTop !== undefined) {
      const cx = (b.x0 + b.x1) / 2;
      ctx.beginPath(); ctx.moveTo(cx, b.wTop); ctx.lineTo(cx, b.wBot); ctx.stroke();
      [-1, 1].forEach(s => {
        ctx.beginPath(); ctx.moveTo(cx - 4, s < 0 ? b.wTop : b.wBot); ctx.lineTo(cx + 4, s < 0 ? b.wTop : b.wBot); ctx.stroke();
      });
    }
    if (b.value) {
      ctx.fillStyle = "#c9d2e3"; ctx.textAlign = "center";
      ctx.fillText(b.value.text, b.value.x, b.value.y);
    }
  }
  for (const g of L.groups) {
    if (!g.showLabel) continue;
    ctx.fillStyle = "#8892a6";
    if (g.rot) {
      ctx.save(); ctx.translate(g.anchor[0], g.anchor[1]); ctx.rotate(g.rot * Math.PI / 180);
      ctx.textAlign = "right"; ctx.fillText(g.label, 0, 0); ctx.restore();
    } else {
      ctx.textAlign = "center"; ctx.fillText(g.label, g.anchor[0], g.anchor[1]);
    }
  }
  for (const it of L.legend) {
    ctx.fillStyle = it.color;
    ctx.fillRect(it.swatch[0], it.swatch[1], 10, 4);
    ctx.fillStyle = "#aeb8cc"; ctx.textAlign = "left";
    ctx.fillText(it.name, it.rect.x + 14, it.rect.y + 10);
  }
}
