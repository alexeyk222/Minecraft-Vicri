"use strict";
/* Панель «Изумрудск»: экраны Прогоны / Прогон / Сравнение / Запуск.
   Данные — только JSON API сервера панели; внешних ресурсов нет. */

const $ = (s, r = document) => r.querySelector(s);

/* ---------- утилиты ---------- */

function el(tag, attrs = {}, ...children) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined) continue;
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else if (k.startsWith("on") && typeof v === "function") n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v);
  }
  for (const c of children.flat(Infinity)) {  // плоский массив узлов — заголовки таблиц и т. п.
    if (c === null || c === undefined) continue;
    n.append(c.nodeType ? c : document.createTextNode(String(c)));
  }
  return n;
}

const fmt = (x, d = 2) => (typeof x === "number" && isFinite(x)) ? Number(x.toFixed(d)).toLocaleString("ru-RU") : "—";
const pctf = x => (typeof x === "number" && isFinite(x)) ? (x * 100).toFixed(1) + " %" : "—";
const shortJson = (o, n = 90) => {
  const s = JSON.stringify(o);
  return s === undefined ? "" : (s.length > n ? s.slice(0, n) + "…" : s);
};
const GOODS_RU = { grain: "зерно", logs: "брёвна", ore: "руда", bread: "хлеб", planks: "доски", tools: "инструмент" };
const ru = g => GOODS_RU[g] || g;
const PHASE_RU = {
  published: "опубликован", assigned: "назначен", in_work: "в работе", delivered: "сдан в срок",
  delivered_late: "сдан с опозданием", expired: "истёк", failed: "сорван",
};
/* Человеческие названия метрик (экран «Сравнение»: селектор, подпись оси, таблица) */
const METRIC_RU = {
  orders: "заказов опубликовано", delivered: "выполнено заказов",
  on_time_ratio: "доля заказов в срок", completed_ratio: "доля выполненных",
  lead_time_mean: "среднее время исполнения", lead_time_p95: "время исполнения, p95",
  coordination_latency_mean: "задержка координации, средняя", coordination_latency_p95: "задержка координации, p95",
  social_cost: "суммарная себестоимость", treasury_payouts: "выплаты казны",
  treasury_kept: "удержания казны", treasury_spend: "нетто-расход казны",
  overpay_ratio: "переплата казны", welfare_util: "благосостояние (сумма)",
  welfare_min: "благосостояние (минимум)", gini_income: "Джини доходов", jain_income: "Джейн доходов",
  messages_total: "сообщений всего", messages_per_order: "сообщений на заказ",
  messages_lost: "потеряно сообщений", bytes_total: "объём сообщений, байт",
  comm_efficiency: "заказов на сообщение", idle_share: "доля простоя",
  llm_tokens_per_order: "токенов LLM на заказ", contracts_failed: "сорвано грамот",
  profit_truthful: "прибыль честной стратегии", wall_s: "время счёта, с", seed: "сид",
};
const metricRu = c => c.startsWith("msg_share_")
  ? "доля сообщений «" + c.slice("msg_share_".length) + "»" : (METRIC_RU[c] || c);

async function api(path, opts) {
  const r = await fetch(path, opts);
  let j = null;
  try { j = await r.json(); } catch (_) { /* пустой ответ */ }
  if (!r.ok) throw new Error((j && j.error) || ("HTTP " + r.status));
  return j;
}

/* t-квантиль 0.975 (как в experiments/plots.py) — для 95 % ДИ на экране «Сравнение» */
const T975 = [12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179,
  2.160, 2.145, 2.131, 2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060,
  2.056, 2.052, 2.048, 2.045, 2.042];
function meanCi(xs) {
  const n = xs.length;
  if (!n) return [NaN, NaN];
  const m = xs.reduce((a, b) => a + b, 0) / n;
  if (n === 1) return [m, 0];
  const sd = Math.sqrt(xs.reduce((a, b) => a + (b - m) ** 2, 0) / (n - 1));
  const t = n - 1 <= T975.length ? T975[n - 2] : 1.96;
  return [m, t * sd / Math.sqrt(n)];
}

/* ---------- состояние ---------- */

const S = {
  tab: "runs",
  runs: [], results: [],
  runId: null, meta: null, series: null, lastState: null,
  t: 0, playing: false, speed: 4, timer: null,
  feed: { perf: "", channel: "", agent: "", conv: "" },
  comm: { window: 24, mode: "graph", data: null },
  compare: { file: "", axis: "", metric: "", byMech: true },
  conflict: null,
  check: { run: "", kind: "" },
  side: { a: "", b: "", t: 0, data: {} },
  jobs: [],
};

/* ---------- вкладки ---------- */

function showTab(name) {
  S.tab = name;
  for (const b of $("#tabs").children) b.classList.toggle("active", b.dataset.tab === name);
  for (const sec of document.querySelectorAll("main > section")) {
    sec.hidden = sec.id !== "tab-" + name;
  }
  if (name === "runs") loadRuns();
  if (name === "compare" && !$("#compare-controls").childElementCount) initCompare();
  if (name === "launch" && !$("#launch-form").childElementCount) initLaunch();
  if (name === "check" && !$("#check-controls").childElementCount) initCheck();
  if (name === "side" && !$("#side-controls").childElementCount) initSide();
}

$("#tabs").addEventListener("click", e => {
  const b = e.target.closest("button");
  if (b) showTab(b.dataset.tab);
});

/* ---------- экран «Прогоны» ---------- */

async function loadRuns() {
  try {
    const d = await api("/api/runs");
    S.runs = d.runs || [];
    S.results = d.results || [];
  } catch (e) { S.runs = []; S.results = []; }
  renderRuns();
}

function renderRuns() {
  const f = ($("#runs-filter").value || "").toLowerCase();
  const box = $("#runs-table");
  box.textContent = "";
  if (!S.runs.length) {
    box.append(el("div", { class: "empty", text: "В каталоге прогонов нет трасс .jsonl" }));
  }
  const rows = S.runs.filter(r => !f || [r.id, r.scenario, r.mechanism, String(r.seed)]
    .join(" ").toLowerCase().includes(f));
  const t = el("table", {},
    el("tr", {}, ["файл", "сценарий", "механизм", "сид", "событий", "в срок", "выполнено",
      "сообщений", "казна", ""].map(h => el("th", { text: h }))),
    ...rows.map(r => el("tr", { class: "clickable", onclick: () => openRun(r.id) },
      el("td", { class: "mono", text: r.id }),
      el("td", { text: r.scenario }),
      el("td", { text: r.mechanism }),
      el("td", { text: r.seed ?? "—" }),
      el("td", { text: fmt(r.n_events, 0) }),
      el("td", { text: pctf(r.metrics.on_time_ratio) }),
      el("td", { text: pctf(r.metrics.completed_ratio) }),
      el("td", { text: fmt(r.metrics.messages_total, 0) }),
      el("td", { text: fmt(r.metrics.treasury_spend, 0) }),
      el("td", {}, el("button", { text: "открыть", onclick: e => { e.stopPropagation(); openRun(r.id); } })),
    )));
  box.append(t);

  const rb = $("#results-table");
  rb.textContent = "";
  if (!S.results.length) {
    rb.append(el("div", { class: "empty", text: "Файлов results.csv не найдено (запустите серию через izumrudsk.experiments.runner)" }));
  }
  rb.append(el("table", {},
    el("tr", {}, ["каталог", "сетка", "строк", ""].map(h => el("th", { text: h }))),
    ...S.results.map(r => el("tr", { class: "clickable", onclick: () => openCompare(r.file) },
      el("td", { class: "mono", text: r.id }),
      el("td", { text: r.grid || "—" }),
      el("td", { text: fmt(r.n_rows, 0) }),
      el("td", {}, el("button", { text: "сравнить", onclick: e => { e.stopPropagation(); openCompare(r.file); } })),
    ))));
}

$("#runs-filter").addEventListener("input", renderRuns);

/* ---------- экран «Прогон» ---------- */

async function openRun(id) {
  S.runId = id;
  S.meta = null;
  S.series = null;
  S.lastState = null;
  S.conflict = null;
  stopPlay();
  showTab("run");
  $("#run-label").textContent = "загрузка " + id + "…";
  const enc = encodeURIComponent(id);
  try {
    const [meta, series, conflict] = await Promise.all([
      api(`/api/run/${enc}/meta`),
      api(`/api/run/${enc}/series`),
      api(`/api/run/${enc}/conflict`).catch(() => null),
    ]);
    S.meta = meta;
    S.series = series;
    S.conflict = conflict;
  } catch (e) {
    $("#run-label").textContent = "ошибка загрузки: " + e.message;
    return;
  }
  S.feed = { perf: "", channel: "", agent: "", conv: "" };
  buildRunScreen();
  await setTick(S.meta.t_end, true);  // meta из try недоступна вне блока — берём из состояния
  loadAlerts();
}
function buildRunScreen() {
  const m = S.meta;
  $("#run-label").textContent =
    `прогон: ${m.mechanism} · ${m.scenario} · сид ${m.seed} · ${m.n_events} событий`;
  // шапка с ключевыми метриками
  const k = m.metrics || {};
  const head = $("#run-header");
  head.textContent = "";
  const chips = [
    ["механизм", m.mechanism], ["сценарий", m.scenario], ["сид", m.seed],
    ["заказов", fmt(k.orders, 0)], ["выполнено", `${fmt(k.delivered, 0)} (${pctf(k.completed_ratio)})`],
    ["в срок", pctf(k.on_time_ratio)], ["сообщений", fmt(k.messages_total, 0)],
    ["казна потратила", fmt(k.treasury_spend, 0)], ["Джини доходов", fmt(k.gini_income)],
    ["задержка координации", fmt(k.coordination_latency_mean, 1)],
    ["простой", pctf(k.idle_share)],
  ];
  for (const [a, b] of chips) head.append(el("span", { class: "chip" }, el("span", { class: "dim" }, a + ": "), el("b", { text: String(b) })));

  // шкала времени
  const tb = $("#timebar");
  tb.textContent = "";
  const btnPlay = el("button", { id: "btn-play", text: "▶ пуск", onclick: togglePlay });
  const slider = el("input", { type: "range", id: "tick-slider", min: m.t_min, max: m.t_end, value: m.t_end, step: 1 });
  slider.addEventListener("input", () => setTick(+slider.value));
  tb.append(
    btnPlay,
    el("button", { text: "◀", title: "на такт назад", onclick: () => setTick(S.t - 1) }),
    el("button", { text: "▶", title: "на такт вперёд", onclick: () => setTick(S.t + 1) }),
    el("select", { id: "speed-select", title: "тактов в секунду" },
      ...[1, 2, 4, 8, 16, 32].map(v => el("option", { value: v, text: "×" + v }))),
    slider,
    el("span", { id: "tick-label" }),
  );
  $("#speed-select").value = String(S.speed);
  $("#speed-select").addEventListener("change", e => { S.speed = +e.target.value; if (S.playing) { stopPlay(); startPlay(); } });
  renderOrderLegend();
  buildFeedFilters();
  buildCommControls();
  renderConflictPanel();
}

/* --- время: пуск/пауза/шаг/скорость --- */

function startPlay() {
  if (S.playing) return;
  S.playing = true;
  $("#btn-play").textContent = "‖ пауза";
  S.timer = setInterval(() => {
    if (S.t >= S.meta.t_end) { stopPlay(); return; }
    setTick(S.t + 1);
  }, 1000 / S.speed);
}
function stopPlay() {
  S.playing = false;
  if (S.timer) clearInterval(S.timer);
  S.timer = null;
  const b = $("#btn-play");
  if (b) b.textContent = "▶ пуск";
}
function togglePlay() {
  if (S.playing) { stopPlay(); return; }
  if (S.t >= S.meta.t_end) setTick(S.meta.t_min, true);
  startPlay();
}

let _tickTimer = null;
async function setTick(t, force = false) {
  const m = S.meta;
  if (!m) return;
  t = Math.max(m.t_min, Math.min(Math.round(t), m.t_end));
  S.t = t;
  const slider = $("#tick-slider");
  if (slider) slider.value = String(t);
  const tpd = m.ticks_per_day || 24;
  $("#tick-label").textContent = `такт ${t} из ${m.t_end} · сутки ${Math.floor(t / tpd)}, час ${t % tpd}`;
  drawCharts();
  if (_tickTimer) clearTimeout(_tickTimer);
  const work = async () => {
    try {
      const st = await api(`/api/run/${encodeURIComponent(S.runId)}/state?t=${t}`);
      S.lastState = st;
      renderState(st);
    } catch (e) { console.warn(e); }
    refreshFeed();
    refreshComm();
  };
  if (force) await work();
  else _tickTimer = setTimeout(work, 50);
}

/* --- карта --- */

function mapScale(places, w, h) {
  const xs = places.map(p => p.pos && p.pos[0]).filter(v => typeof v === "number");
  const ys = places.map(p => p.pos && p.pos[1]).filter(v => typeof v === "number");
  const minx = Math.min(...xs, 0), maxx = Math.max(...xs, 0);
  const miny = Math.min(...ys, 0), maxy = Math.max(...ys, 0);
  const pad = 46;
  const kx = (w - 2 * pad) / ((maxx - minx) || 1);
  const ky = (h - 2 * pad) / ((maxy - miny) || 1);
  const k = Math.min(kx, ky);
  return p => {
    const [x, z] = p.pos || [0, 0];
    return [pad + (x - minx) * k + (w - 2 * pad - (maxx - minx) * k) / 2,
            pad + (z - miny) * k + (h - 2 * pad - (maxy - miny) * k) / 2];
  };
}

/* Карта прогрона на любом canvas (экран «Прогон» и «Бок о бок»): возвращает функцию
   «артель → [x, y]» для подсказок. Положение артелей — по событиям move (c1). */
function drawMap(canvas, meta, st) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 600, h = canvas.clientHeight || 330;
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const places = (meta.places || []).filter(p => p && p.pos);
  if (!places.length) {
    ctx.fillStyle = "#8892a6";
    ctx.font = "13px system-ui";
    ctx.fillText("В конфиге трассы нет мест с координатами", 20, 40);
    return () => null;
  }
  const P = mapScale(places, w, h);
  // дороги
  for (const r of (meta.roads || [])) {
    const a = places.find(p => p.id === r.a), b = places.find(p => p.id === r.b);
    if (!a || !b) continue;
    ctx.strokeStyle = "#2c3547";
    ctx.lineWidth = 2;
    ctx.setLineDash(r.capacity === 1 ? [6, 5] : []);  // паром — пунктиром
    ctx.beginPath(); ctx.moveTo(...P(a)); ctx.lineTo(...P(b)); ctx.stroke();
  }
  ctx.setLineDash([]);
  // места
  ctx.font = "11px system-ui";
  for (const p of places) {
    const [x, y] = P(p);
    const city = p.kind === "city";
    ctx.fillStyle = city ? "#4fc3f7" : "#81c784";
    ctx.strokeStyle = "#0d111a";
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.arc(x, y, city ? 9 : 6, 0, 7);
    ctx.fill(); ctx.stroke();
    ctx.fillStyle = "#aeb8cc";
    ctx.textAlign = "center";
    ctx.fillText(p.id + (p.raw ? ` (${ru(p.raw)})` : ""), x, y + (city ? 22 : 17));
  }
  // артели
  const maxq = Math.max(1, ...st.artels.map(a => a.max_queue || 3));
  const dot = a => {
    const pos = a.pos || {};
    if (pos.place !== undefined) {
      const p = places.find(q => q.id === pos.place);
      if (p) return P(p);
    }
    if (pos.from !== undefined && pos.to !== undefined) {
      const f = places.find(q => q.id === pos.from), t2 = places.find(q => q.id === pos.to);
      if (f && t2) {
        const [x1, y1] = P(f), [x2, y2] = P(t2);
        const fr = Math.max(0, Math.min(1, pos.frac || 0));
        return [x1 + (x2 - x1) * fr, y1 + (y2 - y1) * fr];
      }
    }
    return null;
  };
  for (const a of st.artels) {
    const xy = dot(a);
    if (!xy) continue;
    const load = Math.min(1, (a.load || 0) / maxq);
    const hue = 120 - 120 * load;         // зелёный → красный
    const r = 5 + 2.4 * (a.load || 0);
    ctx.fillStyle = `hsl(${hue} 60% 55%)`;
    ctx.strokeStyle = "#0d111a";
    ctx.lineWidth = 1.5;
    ctx.beginPath(); ctx.arc(xy[0], xy[1], r, 0, 7); ctx.fill(); ctx.stroke();
    ctx.fillStyle = "#dfe6f1";
    ctx.textAlign = "center";
    ctx.fillText(a.id, xy[0], xy[1] - r - 4);
  }
  return dot;
}

function renderMap(st) {
  const dot = drawMap($("#map-canvas"), S.meta, st);
  st._dot = dot;
}

$("#map-canvas").addEventListener("mousemove", e => {
  const st = S.lastState;
  const tip = $("#tooltip");
  if (!st || !st._dot) { tip.hidden = true; return; }
  const r = e.target.getBoundingClientRect();
  const mx = e.clientX - r.left, my = e.clientY - r.top;
  const near = st.artels.map(a => ({ a, xy: st._dot(a) }))
    .filter(o => o.xy && Math.hypot(o.xy[0] - mx, o.xy[1] - my) < 14)
    .sort((u, v) => Math.hypot(u.xy[0] - mx, u.xy[1] - my) - Math.hypot(v.xy[0] - mx, v.xy[1] - my))[0];
  if (!near) { tip.hidden = true; return; }
  const a = near.a;
  const posTxt = a.pos.place !== undefined ? a.pos.place
    : `${a.pos.from} → ${a.pos.to} (${Math.round((a.pos.frac || 0) * 100)} % пути)`;
  tip.innerHTML = `<b>${a.id}</b> <span class="dim">(${a.strategy || "стратегия?"})</span><br>` +
    `кошелёк: ${fmt(a.wallet, 0)} · загрузка: ${a.load}/${a.max_queue ?? "?"}<br>` +
    `склад: ${shortJson(a.stock) || "пуст"}<br>` +
    `занят: ${a.current ? `${a.current.order} (сдача к ${a.current.eta ?? "?"})` : "свободен"}<br>` +
    `<span class="dim">место: ${posTxt}</span>`;
  tip.hidden = false;
  tip.style.left = Math.min(window.innerWidth - 340, e.clientX + 14) + "px";
  tip.style.top = (e.clientY + 14) + "px";
});
$("#map-canvas").addEventListener("mouseleave", () => { $("#tooltip").hidden = true; });

/* --- таблица агентов --- */

function renderAgents(st) {
  const box = $("#agents-table");
  box.textContent = "";
  const t = el("table", {},
    el("tr", {}, ["артель", "стратегия", "кошелёк", "склад", "очередь", "чем занят", "положение"].map(h => el("th", { text: h }))));
  for (const a of st.artels) {
    const pos = a.pos.place !== undefined ? a.pos.place
      : el("span", { class: "pos-edge" }, `${a.pos.from} → ${a.pos.to} (${Math.round((a.pos.frac || 0) * 100)} %)`);
    t.append(el("tr", {},
      el("td", { text: a.id }),
      el("td", { class: "mono", text: a.strategy ? shortJson(a.strategy, 30) : "—" }),
      el("td", { text: fmt(a.wallet, 0) }),
      el("td", { text: Object.entries(a.stock).map(([g, q]) => `${ru(g)}:${q}`).join(", ") || "—" }),
      el("td", { text: a.queue.length ? a.queue.map(c => c.id).join(", ") : "—" }),
      el("td", { text: a.current ? `${a.current.order} (сдача к такту ${a.current.eta ?? "?"})` : "свободен" }),
      el("td", {}, pos),
    ));
  }
  box.append(t);
  // прочие кошельки и склады мест
  const others = Object.entries(st.wallets).filter(([k]) =>
    !st.artels.some(a => a.id === k));
  const t2 = el("table", {}, el("tr", {}, el("th", { text: "кошелёк / место" }), el("th", { text: "изумруды" }), el("th", { text: "склад" })));
  for (const [k, v] of others) {
    t2.append(el("tr", {},
      el("td", { text: k }),
      el("td", { text: fmt(v, 0) }),
      el("td", { text: Object.entries(st.stocks[k] || {}).map(([g, q]) => `${ru(g)}:${q}`).join(", ") || "—" }),
    ));
  }
  box.append(el("div", { class: "panel-title", style: "border-top:1px solid var(--border);margin-top:6px", text: "Казна, эскроу и деревни" }), t2);
}

/* --- заказы --- */

const SEG_COLORS = { published: "#64748b", assigned: "#4fc3f7", inwork: "#ffb74d", done: "#81c784", late: "#ff8a65", expired: "#e57373", failed: "#b0455b" };

function renderOrderLegend() {
  const lg = $("#order-legend");
  lg.textContent = "";
  const items = [["published", "опубликован"], ["assigned", "назначен"], ["inwork", "в работе"],
    ["done", "сдан в срок"], ["late", "сдан с опозданием"], ["expired", "истёк"], ["failed", "сорван"]];
  for (const [k, txt] of items) lg.append(el("span", {}, el("i", { style: `background:${SEG_COLORS[k]}` }), txt));
}

function orderSegments(o, tNow) {
  /* Полоса жизни по отметкам: серый → синий → жёлтый, исход — цветной вспышкой. */
  const segs = [];
  let t0 = o.created;
  let k = "published";
  for (const m of (o.marks || [])) {
    if (m.t > tNow) break;
    if (m.t > t0) segs.push({ k, t0, t1: m.t });
    if (m.k === "delivered") {
      segs.push({ k: Number(o.late) > 0 ? "late" : "done", t0: m.t - 0.5, t1: m.t });
      t0 = m.t; k = "closed";
    } else if (m.k === "failed") {
      segs.push({ k: "failed", t0: Math.max(t0, m.t - 0.5), t1: m.t });
      t0 = m.t; k = "closed";
    } else if (m.k === "expired") {
      if (o.deadline > t0 && o.deadline < m.t) segs.push({ k: "expired", t0: o.deadline, t1: m.t });
      t0 = m.t; k = "closed";
    } else if (m.k === "reopened") {
      t0 = m.t; k = "published";
    } else if (m.k === "contract") {
      t0 = m.t; k = "assigned";
    } else if (m.k === "start") {
      t0 = m.t; k = "inwork";
    }
  }
  if (k !== "closed" && t0 < tNow) segs.push({ k, t0, t1: tNow });
  return segs;
}

function renderOrders(st) {
  const box = $("#orders-list");
  box.textContent = "";
  const tEnd = S.meta.t_end;
  const x = v => Math.max(0, Math.min(100, v / tEnd * 100));
  for (const o of st.orders.slice().reverse()) {
    const row = el("div", { class: "order-row", onclick: () => showOrderConversation(o) },
      el("div", { class: "order-top" },
        el("span", { class: "oid", text: o.id }),
        el("span", { text: `${ru(o.product)}×${o.qty} → ${o.dest}` }),
        el("span", { class: "dim", text: `R=${o.R ?? "?"} срок ${o.deadline}` }),
        el("span", { class: "ostate", text: PHASE_RU[o.phase] || o.state }),
      ),
      el("div", { class: "order-bar" }),
    );
    const bar = row.querySelector(".order-bar");
    for (const s of orderSegments(o, st.t)) {
      const left = x(s.t0), right = x(Math.max(s.t0, Math.min(s.t1, st.t)));
      if (right <= left) continue;
      bar.append(el("span", { class: `seg ${s.k}`, style: `left:${left}%;width:${right - left}%` }));
    }
    bar.append(el("span", { class: "mark", style: `left:${x(o.deadline)}%`, title: "срок" }));
    bar.append(el("span", { class: "cursor", style: `left:${x(st.t)}%` }));
    box.append(row);
  }
  if (!st.orders.length) box.append(el("div", { class: "empty", text: "заказов к этому такту ещё нет" }));
}

/* --- разговор по заказу (модальное окно) --- */

async function showOrderConversation(o) {
  const enc = encodeURIComponent(S.runId);
  $("#modal-title").textContent = `Разговор по заказу ${o.id} (${ru(o.product)}×${o.qty} → ${o.dest})`;
  const body = $("#modal-body");
  body.textContent = "загрузка…";
  $("#modal").hidden = false;
  try {
    const d = await api(`/api/run/${enc}/events?order=${o.id}&limit=1000`);
    body.textContent = "";
    body.append(el("div", { class: "dim", style: "margin-bottom:6px" },
      `событий: ${d.total}${d.truncated ? " (показаны первые " + d.events.length + ")" : ""}`));
    for (const e of d.events) body.append(eventRow(e));
  } catch (err) {
    body.textContent = "ошибка: " + err.message;
  }
}

function eventRow(e) {
  const k = e.kind || "?";
  const row = el("div", { class: "order-row", style: "padding:3px 4px" });
  const head = el("div", { class: "order-top" });
  head.append(el("span", { class: "mono", text: `t=${e.t ?? "?"}` }));
  head.append(el("span", { class: "badge", style: "color:#8892a6", text: k }));
  if (e.perf) head.append(el("span", { class: "perf", text: e.perf }));
  if (e.sender) head.append(el("span", { text: `${e.sender} → ${e.receiver ?? "?"}` }));
  if (e.agent && !e.sender) head.append(el("span", { text: String(e.agent) }));
  head.append(el("span", { class: "feed-content", text: shortJson(pickContent(e), 110) }));
  row.append(head);
  const full = el("pre", { class: "json", text: JSON.stringify(e, null, 1), hidden: true });
  row.append(full);
  row.classList.add("clickable");
  row.addEventListener("click", () => { full.hidden = !full.hidden; });
  return row;
}

function pickContent(e) {
  const c = e.content || {};
  if (e.kind === "msg_sent") return { ...c };
  const skip = new Set(["t", "kind"]);
  const out = {};
  for (const [k, v] of Object.entries(e)) if (!skip.has(k)) out[k] = v;
  return out;
}

$("#modal-close").addEventListener("click", () => { $("#modal").hidden = true; });
$("#modal").addEventListener("click", e => { if (e.target.id === "modal") $("#modal").hidden = true; });

/* --- лента сообщений --- */

function buildFeedFilters() {
  const m = S.meta;
  const box = $("#feed-filters");
  box.textContent = "";
  const KEYS = { "f-perf": "perf", "f-chan": "channel", "f-agent": "agent" };
  const mk = (id, label, options) => {
    const sel = el("select", { id, title: label }, el("option", { value: "", text: label + ": все" }),
      ...options.map(o => el("option", { value: o, text: o, selected: o === S.feed[KEYS[id]] })));
    sel.addEventListener("change", () => { S.feed[KEYS[id]] = sel.value; refreshFeed(); });
    return sel;
  };
  box.append(
    mk("f-perf", "перформатив", Object.keys(m.performatives || {}).sort()),
    mk("f-chan", "канал", Object.keys(m.channels || {}).sort()),
    mk("f-agent", "агент", (m.agents_list || []).filter(a => a && a !== "board")),
  );
  const conv = el("input", { id: "f-conv", placeholder: "разговор (подстрока)", value: S.feed.conv, style: "width:170px" });
  conv.addEventListener("input", () => { S.feed.conv = conv.value; refreshFeed(); });
  box.append(conv);
}

async function refreshFeed() {
  if (!S.runId) return;
  const f = S.feed;
  const win = 300;
  const q = new URLSearchParams({
    from: String(Math.max(S.meta.t_min, S.t - win)), to: String(S.t),
    kind: "msg_sent,msg_delivered,msg_lost", limit: "600",
  });
  if (f.agent) q.set("agent", f.agent);
  if (f.conv) q.set("conv", f.conv);
  if (f.channel) q.set("channel", f.channel);
  const box = $("#feed-table");
  try {
    const d = await api(`/api/run/${encodeURIComponent(S.runId)}/events?${q}`);
    const lost = new Set(d.events.filter(e => e.kind === "msg_lost").map(e => e.id));
    const delays = {};
    for (const e of d.events) if (e.kind === "msg_delivered") delays[e.id] = e.delay;
    const msgs = d.events.filter(e => e.kind === "msg_sent").reverse();
    const show = msgs.filter(e => !f.perf || e.perf === f.perf);
    box.textContent = "";
    const tbl = el("table", {},
      el("tr", {}, ["такт", "перформатив", "от → кому", "канал", "разговор", "содержимое", "статус"].map(h => el("th", { text: h }))));
    for (const e of show) {
      const isLost = lost.has(e.id);
      const tr = el("tr", { class: "feed-row" + (isLost ? " lost" : "") },
        el("td", { text: e.t }),
        el("td", { class: "perf", text: e.perf || "?" }),
        el("td", { text: `${e.sender} → ${e.receiver}` }),
        el("td", { text: e.channel || "" }),
        el("td", { class: "mono", text: e.conv || "" }),
        el("td", {}, el("span", { class: "feed-content", text: shortJson(e.content, 70) })),
        el("td", {}, isLost ? el("span", { class: "badge", text: "потеряно" })
          : (delays[e.id] !== undefined ? `доставка +${delays[e.id]}` : "в пути")),
      );
      tr.classList.add("clickable");
      tr.addEventListener("click", () => {
        const old = tr.nextElementSibling;
        if (old && old.classList.contains("json-wrap")) { old.remove(); return; }
        const wrap = el("tr", { class: "json-wrap" }, el("td", { colspan: 7 }, el("pre", { class: "json", text: JSON.stringify(e, null, 1) })));
        tr.after(wrap);
      });
      tbl.append(tr);
    }
    box.append(el("div", { style: "color:var(--muted);padding:2px 4px" },
      `показано ${show.length} из ${d.total} событий в окне ${Math.max(S.meta.t_min, S.t - win)}…${S.t}`));
    box.append(tbl);
    if (!show.length) box.append(el("div", { class: "empty", text: "в этом окне сообщений нет" }));
  } catch (err) {
    box.textContent = "ошибка: " + err.message;
  }
}

/* --- граф коммуникаций --- */

function buildCommControls() {
  const box = $("#comm-controls");
  box.textContent = "";
  const sel = el("select", { title: "интервал" },
    el("option", { value: "24", text: "последние сутки" }),
    el("option", { value: "48", text: "последние двое суток" }),
    el("option", { value: "all", text: "весь прогон" }));
  sel.value = String(S.comm.window);
  sel.addEventListener("change", () => { S.comm.window = sel.value === "all" ? "all" : +sel.value; refreshComm(); });
  const mode = el("select", { title: "вид" },
    el("option", { value: "graph", text: "граф" }),
    el("option", { value: "matrix", text: "матрица" }));
  mode.value = S.comm.mode;
  mode.addEventListener("change", () => { S.comm.mode = mode.value; renderComm(); });
  box.append(sel, mode);
}

async function refreshComm() {
  if (!S.runId) return;
  try {
    const w = S.comm.window;
    const from = w === "all" ? S.meta.t_min : Math.max(S.meta.t_min, S.t - w);
    const d = await api(`/api/run/${encodeURIComponent(S.runId)}/comm?from=${from}&to=${S.t}`);
    S.comm.data = d;
    renderComm();
  } catch (e) { console.warn(e); }
}

function renderComm() {
  const d = S.comm.data;
  const canvas = $("#comm-canvas");
  const matrixBox = $("#comm-matrix");
  if (!d) return;
  if (S.comm.mode === "matrix") {
    canvas.hidden = true;
    matrixBox.textContent = "";
    const agents = d.agents;
    const cnt = {};
    for (const p of d.pairs) cnt[p.from + "→" + p.to] = p.n;
    const wrap = el("div", { class: "matrix-wrap" });
    const tbl = el("table", { class: "matrix" });
    tbl.append(el("tr", {}, el("th", { text: "от → к" }), ...agents.map(a => el("th", { text: a }))));
    for (const a of agents) {
      tbl.append(el("tr", {}, el("td", { text: a }),
        ...agents.map(b => el("td", { text: cnt[a + "→" + b] || "·" }))));
    }
    wrap.append(tbl);
    matrixBox.append(wrap);
    return;
  }
  canvas.hidden = false;
  matrixBox.textContent = "";
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 500, h = canvas.clientHeight || 330;
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const agents = d.agents;
  if (!agents.length) {
    ctx.fillStyle = "#8892a6"; ctx.font = "12px system-ui";
    ctx.fillText("за интервал сообщений нет", 20, 30);
    return;
  }
  const R = Math.min(w, h) / 2 - 48;
  const cx = w / 2, cy = h / 2;
  const pos = {};
  agents.forEach((a, i) => {
    const ang = Math.PI * 2 * i / agents.length - Math.PI / 2;
    pos[a] = [cx + R * Math.cos(ang), cy + R * Math.sin(ang)];
  });
  const maxN = Math.max(...d.pairs.map(p => p.n), 1);
  ctx.setLineDash([]);
  for (const p of d.pairs) {
    const [x1, y1] = pos[p.from], [x2, y2] = pos[p.to];
    ctx.strokeStyle = `rgba(79, 195, 247, ${0.15 + 0.6 * p.n / maxN})`;
    ctx.lineWidth = 0.6 + 4 * Math.sqrt(p.n / maxN);
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.quadraticCurveTo(cx + (y1 - cy) * 0.35, cy - (x1 - cx) * 0.35, x2, y2);
    ctx.stroke();
  }
  ctx.font = "10px system-ui";
  const deg = {};
  for (const p of d.pairs) { deg[p.from] = (deg[p.from] || 0) + p.n; deg[p.to] = (deg[p.to] || 0) + p.n; }
  const maxDeg = Math.max(...Object.values(deg), 1);
  for (const a of agents) {
    const [x, y] = pos[a];
    const r = 4 + 8 * Math.sqrt((deg[a] || 0) / maxDeg);
    ctx.fillStyle = a === "board" ? "#ba68c8" : a.includes("elder") ? "#81c784"
      : a === "magistrate" ? "#4fc3f7" : "#ffb74d";
    ctx.strokeStyle = "#0d111a";
    ctx.beginPath(); ctx.arc(x, y, r, 0, 7); ctx.fill(); ctx.stroke();
    ctx.fillStyle = "#aeb8cc";
    ctx.textAlign = "center";
    ctx.fillText(a, x, y + r + 11);
  }
  canvas.onmousemove = e => {
    const rect = canvas.getBoundingClientRect();
    const mx = e.clientX - rect.left, my = e.clientY - rect.top;
    const hit = d.pairs.find(p => {
      const [x1, y1] = pos[p.from], [x2, y2] = pos[p.to];
      const mxm = (x1 + x2) / 2 + (y1 - cy) * 0.175, mym = (y1 + y2) / 2 - (x1 - cx) * 0.175;
      return Math.hypot(mxm - mx, mym - my) < 12;
    });
    const tip = $("#tooltip");
    if (hit) {
      tip.innerHTML = `<b>${hit.from}</b> → <b>${hit.to}</b>: ${hit.n} сообщ.`;
      tip.hidden = false;
      tip.style.left = (e.clientX + 14) + "px";
      tip.style.top = (e.clientY + 14) + "px";
    } else tip.hidden = true;
  };
  canvas.onmouseleave = () => { $("#tooltip").hidden = true; };
}

/* --- графики по времени --- */

function drawCharts() {
  if (!S.series || S.tab !== "run") return;
  const s = S.series;
  const perfs = Object.keys(s.msgs_cum).sort();
  lineChart($("#chart-msgs"), {
    series: perfs.map((p, i) => ({ name: p, data: s.msgs_cum[p], color: PALETTE[i % PALETTE.length] })),
    xMin: s.t0, xMax: s.t1, cursor: S.t, yLabel: "накоплено сообщений по перформативам",
    onSeek: t => setTick(t),
  });
  const o = s.orders;
  lineChart($("#chart-orders"), {
    series: [
      { name: "незавершённые", data: o.unfinished, color: "#4fc3f7" },
      { name: "в контрактах", data: o.contracted, color: "#ffb74d" },
      { name: "выполнены", data: o.delivered, color: "#81c784" },
      { name: "истекли", data: o.expired, color: "#e57373" },
    ],
    xMin: s.t0, xMax: s.t1, cursor: S.t, yLabel: "заказы",
    onSeek: t => setTick(t),
  });
  lineChart($("#chart-treasury"), {
    series: [{ name: "казна", data: s.treasury, color: "#81c784" }],
    xMin: s.t0, xMax: s.t1, cursor: S.t, yLabel: "изумруды в казне",
    onSeek: t => setTick(t),
  });
  drawConflict();
}

/* --- панели ЛР3: репутация, паром, цена зерна, нормы (данные /conflict) --- */

function conflictAvailable(c) {
  if (!c) return false;
  const rep = c.reputation || {};
  // продажи зерна бывают и в ЛР2 — сами по себе панель ЛР3 не открывают
  return (rep.mode && rep.mode !== "off") || (c.ferry || []).length ||
    (c.ferry_yields || []).length || (c.ferry_tolls || []).length ||
    (c.norms || []).length || (c.sanctions || []).length || (c.blocks || []).length;
}

function renderConflictPanel() {
  const c = S.conflict;
  const panel = $("#panel-lr3");
  if (!conflictAvailable(c)) { panel.hidden = true; return; }
  panel.hidden = false;
  const rep = c.reputation || {};
  const notes = [];
  if (rep.mode && rep.mode !== "off") {
    notes.push("реестр: " + (rep.exact ? "центральный (точно по трассе)" : "слухи (приближение, без RUMOR)"));
    if (rep.e_min) notes.push("допуск к торгам при E > " + rep.e_min);
  }
  $("#rep-note").textContent = notes.join(" · ");
  renderNormsTable(c);
}

function blankChart(canvas, text) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 400, h = canvas.clientHeight || 170;
  canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = "#8892a6"; ctx.font = "12px system-ui";
  ctx.fillText(text, 16, 28);
}

function drawConflict() {
  if (!S.conflict || S.tab !== "run" || $("#panel-lr3").hidden) return;
  const c = S.conflict;
  const rep = c.reputation || {};
  if (rep.mode && rep.mode !== "off" && (rep.ticks || []).length) {
    const agents = Object.keys(rep.series);
    lineChart($("#chart-rep"), {
      series: agents.map((a, i) => ({
        name: a,
        points: rep.ticks.map((t, j) => ({ x: t, y: rep.series[a][j] })),
        color: PALETTE[i % PALETTE.length],
      })),
      xMin: S.meta.t_min, xMax: S.meta.t_end, cursor: S.t,
      yMin: 0, yMax: 1, yLabel: "репутация E(t)", legend: true, onSeek: t => setTick(t),
    });
  } else blankChart($("#chart-rep"), "репутация выключена");
  const f = c.ferry || [];
  if (f.length) {
    lineChart($("#chart-ferry"), {
      series: [{ name: "ожидание, тактов", points: f.map(g => ({ x: g.t, y: g.waited })),
                 color: "#4fc3f7" }],
      xMin: S.meta.t_min, xMax: S.meta.t_end, cursor: S.t, yMin: 0,
      yLabel: "паром: ожидание переправы, тактов", onSeek: t => setTick(t),
    });
  } else blankChart($("#chart-ferry"), "парома в сценарии нет");
  const g = c.grain || [];
  if (g.length) {
    lineChart($("#chart-grain"), {
      series: [{ name: "цена", points: g.map(p => ({ x: p.t, y: p.price })), color: "#ffb74d" }],
      xMin: S.meta.t_min, xMax: S.meta.t_end, cursor: S.t, yMin: 0,
      yLabel: "цена зерна по сделкам (sell/resell/торг)", onSeek: t => setTick(t),
    });
  } else blankChart($("#chart-grain"), "сделок по зерну нет");
}

const NORM_RU = { n1: "O: сдать в срок", n2: "F: лимит сырья в день", n3: "F: слот парома", n4: "P: уступить место" };

function renderNormsTable(c) {
  const box = $("#norms-table");
  box.textContent = "";
  const norms = c.norms || [], sanc = c.sanctions || [], blocks = c.blocks || [];
  const fines = sanc.reduce((a, s) => a + (s.fine || 0), 0);
  box.append(el("div", { class: "dim", style: "margin-bottom:4px" },
    `нарушений: ${norms.length} · санкций: ${sanc.length} (штрафов на ${fines} изумр.) · недопусков: ${blocks.length}`));
  const rows = [
    ...norms.map(v => ({ t: v.t, norm: v.norm, agent: v.agent, cls: "bad",
      txt: (v.detail && typeof v.detail === "object") ? shortJson(v.detail, 60) : String(v.detail ?? "") })),
    ...sanc.map(s => ({ t: s.t, norm: s.norm, agent: s.subject, cls: "warn",
      txt: `штраф ${s.fine ?? 0}, бан до такта ${s.ban_until ?? "—"}` })),
  ].sort((a, b) => a.t - b.t).slice(-200);
  const tbl = el("table", {}, el("tr", {}, ["такт", "норма", "кто", "суть"].map(h => el("th", { text: h }))));
  for (const r of rows) {
    tbl.append(el("tr", { class: "clickable", onclick: () => setTick(r.t) },
      el("td", { text: r.t }),
      el("td", { text: NORM_RU[r.norm] || r.norm || "?" }),
      el("td", { text: r.agent ?? "?" }),
      el("td", { class: r.cls, text: r.txt })));
  }
  box.append(tbl);
}

/* --- нарушения и защита --- */

async function loadAlerts() {
  const kinds = Object.keys((S.meta.alert_kinds) || {});
  const panel = $("#panel-alerts");
  if (!kinds.length) { panel.hidden = true; return; }
  panel.hidden = false;
  const box = $("#alerts-table");
  box.textContent = "загрузка…";
  try {
    const d = await api(`/api/run/${encodeURIComponent(S.runId)}/events?kind=${kinds.join(",")}&limit=200`);
    box.textContent = "";
    box.append(el("div", { style: "color:var(--muted);margin-bottom:4px" },
      `видов событий: ${kinds.join(", ")} · всего ${d.total}`));
    for (const e of d.events) box.append(eventRow(e));
  } catch (err) {
    box.textContent = "ошибка: " + err.message;
  }
}

function renderState(st) {
  renderMap(st);
  renderAgents(st);
  renderOrders(st);
}

window.addEventListener("resize", () => {
  if (S.tab === "run" && S.lastState) {
    renderMap(S.lastState);
    drawCharts();
    renderComm();
  }
  if (S.tab === "side") {
    for (const w of ["a", "b"]) {
      const d = S.side.data[w];
      if (d && d.st) {
        const c = $(`#side-map-${w}`);
        if (c) drawMap(c, d.meta, d.st);
        drawSideCharts(w);
      }
    }
  }
});

/* ---------- экран «Сравнение» ---------- */

function initCompare() {
  const box = $("#compare-controls");
  box.textContent = "";
  const file = el("select", { id: "cmp-file", style: "min-width:240px" },
    ...S.results.map(r => el("option", { value: r.file, text: `${r.id} (${r.n_rows} строк)` })),
    ...(S.results.length ? [] : [el("option", { value: "", text: "нет файлов results.csv" })]));
  file.addEventListener("change", () => { S.compare.file = file.value; loadCompare(); });
  const axis = el("select", { id: "cmp-axis" }, el("option", { value: "", text: "ось X: без оси (столбики)" }));
  const metric = el("select", { id: "cmp-metric", style: "min-width:210px" });
  const byMech = el("label", {}, el("input", { type: "checkbox", checked: "" }), " группировать по механизму");
  const cb = byMech.querySelector("input");
  cb.addEventListener("change", () => { S.compare.byMech = cb.checked; renderCompare(); });
  axis.addEventListener("change", () => { S.compare.axis = axis.value; renderCompare(); });
  metric.addEventListener("change", () => { S.compare.metric = metric.value; renderCompare(); });
  box.append(file, axis, metric, byMech);
  if (S.compare.file) file.value = S.compare.file;
  if (!S.compare.file && S.results.length) {
    S.compare.file = S.results[0].file;
    file.value = S.compare.file;
  }
  if (S.compare.file) loadCompare();
}

function openCompare(file) {
  S.compare.file = file;
  $("#compare-controls").textContent = "";
  showTab("compare");
  initCompare();
}

async function loadCompare() {
  if (!S.compare.file) return;
  const d = await api(`/api/results?path=${encodeURIComponent(S.compare.file)}`);
  S.compareData = d;
  const axis = $("#cmp-axis"), metric = $("#cmp-metric");
  axis.textContent = "";
  metric.textContent = "";
  axis.append(el("option", { value: "", text: "ось X: без оси (столбики)" }));
  const first = d.rows[0] || {};
  const axes = String(first.axes || "").split("|").filter(Boolean);
  for (const a of axes) axis.append(el("option", { value: a, text: "ось X: " + a }));
  for (const c of d.numeric_columns) {
    if (["seed", "index"].includes(c)) continue;
    metric.append(el("option", { value: c, text: metricRu(c) }));
  }
  S.compare.axis = axes.includes(S.compare.axis) ? S.compare.axis : "";
  if (!S.compare.metric || !d.numeric_columns.includes(S.compare.metric)) {
    S.compare.metric = d.numeric_columns.includes("on_time_ratio") ? "on_time_ratio"
      : (d.numeric_columns.filter(c => !["seed", "index", "wall_s"].includes(c))[0] || "");
  }
  axis.value = S.compare.axis;
  metric.value = S.compare.metric;
  renderCompare();
}

function compareGroups() {
  const d = S.compareData;
  if (!d || !d.rows.length) return [];
  const { metric, axis, byMech } = S.compare;
  const first = d.rows[0];
  const axes = String(first.axes || "").split("|").filter(Boolean);
  const others = axes.filter(a => a !== axis);
  const groups = {};
  for (const r of d.rows) {
    if (r[metric] === "" || r[metric] === undefined) continue;
    const seriesKey = (byMech ? r.mechanism + " " : "") +
      others.map(a => `${a.split(".").pop()}=${r[a]}`).join(" ");
    const xv = axis ? r[axis] : "";
    const key = seriesKey || "все";
    groups[key] = groups[key] || {};
    groups[key][xv] = groups[key][xv] || [];
    groups[key][xv].push(parseFloat(r[metric]));
  }
  return groups;
}

function renderCompare() {
  const canvas = $("#compare-canvas");
  const tblBox = $("#compare-table");
  const groups = compareGroups();
  if (!Object.keys(groups).length) {
    canvas.width = 0;
    tblBox.textContent = "";
    tblBox.append(el("div", { class: "empty", text: "нет данных: выберите файл результатов" }));
    return;
  }
  const { metric, axis } = S.compare;
  const seriesNames = Object.keys(groups);
  const xVals = [...new Set(seriesNames.flatMap(s => Object.keys(groups[s])))];
  const numericVals = xVals.every(v => v !== "" && isFinite(parseFloat(v)));
  const sortedX = numericVals
    ? xVals.sort((a, b) => parseFloat(a) - parseFloat(b))
    : xVals.sort((a, b) => a.localeCompare(b));
  const colors = {};
  seriesNames.forEach(s => { colors[s] = mechColor(s); });
  // столбики: группы по значению оси сетки, серии — механизмы (цвет = механизм)
  const barGroups = sortedX.map(v => ({
    label: v,
    values: seriesNames.filter(s => groups[s][v]).map(s => {
      const [m, ci] = meanCi(groups[s][v]);
      return { name: s, color: colors[s], mean: m, ci, n: groups[s][v].length };
    }),
  }));
  barChart(canvas, { groups: barGroups, yLabel: metricRu(metric), legend: true });
  // таблица
  tblBox.textContent = "";
  const tbl = el("table", {}, el("tr", {},
    ["серия", ...(axis ? ["x"] : []), "среднее", "95 % ДИ ±", "n"].map(h => el("th", { text: h }))));
  for (const s of seriesNames) {
    for (const v of sortedX.filter(v => groups[s][v])) {
      const xs = groups[s][v];
      const [m, ci] = meanCi(xs);
      tbl.append(el("tr", {},
        el("td", {}, el("i", { style: `display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:5px;background:${colors[s]}` }), el("span", { text: s, class: "mono" })),
        ...(axis ? [el("td", { text: v })] : []),
        el("td", { text: fmt(m, 3) }),
        el("td", { text: fmt(ci, 3) }),
        el("td", { text: String(xs.length) }),
      ));
    }
  }
  tblBox.append(tbl);
}

/* ---------- экран «Проверка» (ЛР4: инварианты, атаки, защиты) ---------- */

const ALERT_KINDS = ["attack", "defense", "violation", "llm_call"];
const ALERT_BADGE = { attack: "bad", defense: "warn", violation: "bad", llm_call: "dim" };

async function initCheck() {
  if (!S.runs.length) {
    try { const d = await api("/api/runs"); S.runs = d.runs || []; } catch (_) { /* пусто */ }
  }
  const box = $("#check-controls");
  box.textContent = "";
  const sel = el("select", { id: "chk-run", style: "min-width:300px" },
    el("option", { value: "", text: "выберите прогон…" }),
    ...S.runs.map(r => el("option", { value: r.id, text: `${r.id} · ${r.mechanism} · сид ${r.seed}` })));
  sel.value = S.check.run || S.runId || "";
  S.check.run = sel.value;
  sel.addEventListener("change", () => { S.check.run = sel.value; });
  box.append(sel,
    el("button", { id: "chk-btn", text: "Проверить инварианты", onclick: runInvariants }),
    el("span", { id: "chk-status", class: "dim" }));
  buildAlertFilters();
  refreshAlertFeed();
}

async function runInvariants() {
  const id = S.check.run;
  const status = $("#chk-status");
  if (!id) { status.textContent = "сначала выберите прогон"; return; }
  status.textContent = "проверяю…";
  try {
    const enc = encodeURIComponent(id);
    const [inv, meta] = await Promise.all([
      api(`/api/run/${enc}/invariants`),
      api(`/api/run/${enc}/meta`),
    ]);
    S.check.agents = meta.agents_list || [];
    renderInvariants(id, inv, meta);
    buildAlertFilters();
    refreshAlertFeed();
    status.textContent = "готово";
  } catch (e) { status.textContent = "ошибка: " + e.message; }
}

function renderInvariants(runId, inv, meta) {
  const k = meta.kinds || {};
  const res = (meta.metrics || {}).resilience || {};
  const box = $("#check-counters");
  box.textContent = "";
  const chips = [
    ["нарушений инвариантов", inv.total],
    ["атак (границ интервалов)", k.attack || 0],
    ["срабатываний защит", k.defense || 0],
    ["нарушений норм", k.violation || 0],
    ["вызовов LLM", k.llm_call || 0],
  ];
  if (res.time_to_detection !== undefined && res.time_to_detection !== null)
    chips.push(["до обнаружения", "такт " + res.time_to_detection]);
  if (res.false_triggers !== undefined && res.false_triggers !== null)
    chips.push(["ложных срабатываний", res.false_triggers]);
  for (const [a, b] of chips) {
    box.append(el("span", { class: "chip" }, el("span", { class: "dim" }, a + ": "), el("b", { text: String(b) })));
  }
  const tbl = $("#inv-table");
  tbl.textContent = "";
  if (!inv.total) {
    tbl.append(el("div", { class: "empty", text: "нарушений нет — инварианты соблюдены" }));
    return;
  }
  const rows = el("table", {}, el("tr", {}, ["такт", "инвариант", "участники", "суть"].map(h => el("th", { text: h }))));
  for (const v of inv.violations) {
    rows.append(el("tr", { class: "clickable", onclick: () => openRunAt(runId, v.t) },
      el("td", { text: v.t }),
      el("td", { class: "mono", text: v.invariant }),
      el("td", { text: (v.agents || []).join(", ") }),
      el("td", { text: v.detail }),
    ));
  }
  tbl.append(rows);
  tbl.append(el("div", { class: "dim", style: "margin-top:4px" },
    "по видам: " + Object.entries(inv.by).map(([n, c]) => `${n}=${c}`).join(", ")));
}

async function openRunAt(runId, t) {
  if (S.runId !== runId || !S.meta) await openRun(runId);
  showTab("run");
  await setTick(t, true);
}

function buildAlertFilters() {
  const box = $("#alert-filters");
  box.textContent = "";
  const sel = el("select", { id: "chk-kind", title: "вид события" },
    el("option", { value: "", text: "вид: все" }),
    ...ALERT_KINDS.map(o => el("option", { value: o, text: o, selected: o === S.check.kind })));
  sel.addEventListener("change", () => { S.check.kind = sel.value; refreshAlertFeed(); });
  const agents = S.check.agents || [];
  const agent = el("select", { id: "chk-agent", title: "агент" },
    el("option", { value: "", text: "агент: все" }),
    ...agents.map(o => el("option", { value: o, text: o, selected: o === S.check.agent })));
  agent.addEventListener("change", () => { S.check.agent = agent.value; refreshAlertFeed(); });
  box.append(sel, agent);
}

async function refreshAlertFeed() {
  const box = $("#alert-feed");
  const id = S.check.run;
  if (!id) {
    box.textContent = "";
    box.append(el("div", { class: "empty", text: "выберите прогон и нажмите «Проверить инварианты»" }));
    return;
  }
  const q = new URLSearchParams({ limit: "400", kind: S.check.kind || ALERT_KINDS.join(",") });
  if (S.check.agent) q.set("agent", S.check.agent);
  try {
    const d = await api(`/api/run/${encodeURIComponent(id)}/events?${q}`);
    box.textContent = "";
    box.append(el("div", { class: "dim", style: "margin-bottom:4px" },
      `событий: ${d.total}${d.truncated ? " (показаны последние " + d.events.length + ")" : ""}`));
    for (const e of d.events.slice().reverse()) box.append(alertRow(e));
    if (!d.total) box.append(el("div", { class: "empty", text: "таких событий в прогоне нет" }));
  } catch (err) { box.textContent = "ошибка: " + err.message; }
}

function alertRow(e) {
  const row = el("div", { class: "order-row" });
  const head = el("div", { class: "order-top" });
  head.append(el("span", { class: "mono", text: `t=${e.t ?? "?"}` }));
  head.append(el("span", { class: "badge " + (ALERT_BADGE[e.kind] || "dim"), text: e.kind }));
  if (e.kind === "attack") {
    head.append(el("span", { text: `${e.id} · фаза ${e.phase} · цель ${e.target ?? "?"} (${e.mode ?? "?"})` }));
  } else if (e.kind === "defense") {
    head.append(el("span", { text: `${e.name}: ${e.verdict} → ${e.target ?? "?"}` }),
      el("span", { class: "dim", text: e.detail || "" }));
  } else if (e.kind === "violation") {
    head.append(el("span", { text: `${NORM_RU[e.norm] || e.norm || "норма"}: ${e.agent ?? "?"} (${e.detector ?? "?"})` }),
      el("span", { class: "dim", text: shortJson(e.detail, 80) }));
  } else if (e.kind === "llm_call") {
    head.append(el("span", { text: `${e.role} · ${e.prompt ?? "?"} → ${e.outcome}/${e.check}` }),
      el("span", { class: "dim", text: e.error || "" }));
  }
  row.append(head);
  const full = el("pre", { class: "json", text: JSON.stringify(e, null, 1), hidden: true });
  row.classList.add("clickable");
  row.addEventListener("click", () => { full.hidden = !full.hidden; });
  row.append(full);
  return row;
}

/* ---------- экран «Бок о бок»: два прогона с общим ползунком ---------- */

const SIDE_KEYS = { a: "side-a", b: "side-b" };

async function initSide() {
  if (!S.runs.length) {
    try { const d = await api("/api/runs"); S.runs = d.runs || []; } catch (_) { /* пусто */ }
  }
  const box = $("#side-controls");
  box.textContent = "";
  const opts = () => S.runs.map(r => el("option", { value: r.id, text: `${r.id} · ${r.mechanism} · сид ${r.seed}` }));
  const a = el("select", { id: "side-sel-a", style: "min-width:260px" },
    el("option", { value: "", text: "прогон A…" }), ...opts());
  const b = el("select", { id: "side-sel-b", style: "min-width:260px" },
    el("option", { value: "", text: "прогон B…" }), ...opts());
  a.addEventListener("change", () => { S.side.a = a.value; loadSide("a"); });
  b.addEventListener("change", () => { S.side.b = b.value; loadSide("b"); });
  const slider = el("input", { type: "range", id: "side-slider", min: 0, max: 1, value: 0 });
  slider.addEventListener("input", () => sideSeek(+slider.value));
  box.append(el("span", { class: "dim" }, "A:"), a, el("span", { class: "dim" }, "B:"), b, slider,
    el("span", { id: "side-tick", class: "dim", style: "min-width:120px" }));
  if (S.side.a) a.value = S.side.a;
  if (S.side.b) b.value = S.side.b;
  if (S.runs.length) {
    if (!S.side.a) { S.side.a = S.runId && S.runs.some(r => r.id === S.runId) ? S.runId : S.runs[0].id; a.value = S.side.a; }
    if (!S.side.b || S.side.b === S.side.a) {
      const other = S.runs.find(r => r.id !== S.side.a);
      S.side.b = (other || S.runs[0]).id;
      b.value = S.side.b;
    }
  }
  await Promise.all([loadSide("a"), loadSide("b")]);
}

async function loadSide(which) {
  const id = S.side[which];
  const col = $("#" + SIDE_KEYS[which]);
  if (!id) {
    col.textContent = "";
    col.append(el("div", { class: "empty", text: "выберите прогон" }));
    return;
  }
  col.textContent = "загрузка…";
  const enc = encodeURIComponent(id);
  try {
    const [meta, series] = await Promise.all([
      api(`/api/run/${enc}/meta`), api(`/api/run/${enc}/series`)]);
    S.side.data[which] = { id, meta, series };
    buildSideCol(which);
    const t = Math.min(S.side.t, meta.t_end);
    await sideState(which, t, true);
    sideSyncSlider();
  } catch (e) { col.textContent = "ошибка: " + e.message; }
}

function sideSyncSlider() {
  const slider = $("#side-slider");
  if (!slider) return;
  const ds = ["a", "b"].map(w => S.side.data[w]).filter(Boolean);
  if (!ds.length) return;
  const tMin = Math.min(...ds.map(d => d.meta.t_min));
  const tMax = Math.max(...ds.map(d => d.meta.t_end));
  slider.min = String(tMin);
  slider.max = String(tMax);
  S.side.t = Math.max(tMin, Math.min(S.side.t, tMax));
  slider.value = String(S.side.t);
  const lab = $("#side-tick");
  if (lab) lab.textContent = `такт ${S.side.t}`;
}

function buildSideCol(which) {
  const d = S.side.data[which];
  const col = $("#" + SIDE_KEYS[which]);
  col.textContent = "";
  const k = d.meta.metrics || {};
  const chips = el("div", { class: "chiprow" });
  for (const [a, b] of [["прогон", d.id], ["в срок", pctf(k.on_time_ratio)],
    ["выполнено", fmt(k.delivered, 0)], ["сообщений", fmt(k.messages_total, 0)],
    ["казна потратила", fmt(k.treasury_spend, 0)], ["Джини", fmt(k.gini_income)]]) {
    chips.append(el("span", { class: "chip" }, el("span", { class: "dim" }, a + ": "), el("b", { text: String(b) })));
  }
  col.append(chips,
    el("div", { class: "panel" }, el("div", { class: "panel-title", text: "Карта" }),
      el("div", { class: "panel-body map-body" }, el("canvas", { id: `side-map-${which}`, class: "side-map" }))),
    el("div", { class: "panel" }, el("div", { class: "panel-title", text: "Заказы" }),
      el("div", { class: "panel-body charts" }, el("canvas", { id: `side-chart-orders-${which}`, class: "chart" }))),
    el("div", { class: "panel" }, el("div", { class: "panel-title", text: "Казна и сообщения" }),
      el("div", { class: "panel-body charts" },
        el("canvas", { id: `side-chart-treasury-${which}`, class: "chart" }),
        el("canvas", { id: `side-chart-msgs-${which}`, class: "chart" }))),
  );
}

let _sideTimer = null;
function sideSeek(t) {
  S.side.t = t;
  const lab = $("#side-tick");
  if (lab) lab.textContent = `такт ${t}`;
  if (_sideTimer) clearTimeout(_sideTimer);
  _sideTimer = setTimeout(() => { sideState("a", t); sideState("b", t); }, 60);
}

async function sideState(which, t, force = false) {
  const d = S.side.data[which];
  if (!d) return;
  t = Math.max(d.meta.t_min, Math.min(Math.round(t), d.meta.t_end));
  const doWork = async () => {
    try {
      d.st = await api(`/api/run/${encodeURIComponent(d.id)}/state?t=${t}`);
    } catch (_) { return; }
    const canvas = $(`#side-map-${which}`);
    if (canvas) drawMap(canvas, d.meta, d.st);
    drawSideCharts(which);
  };
  if (force) return doWork();
  return new Promise(res => setTimeout(res, 80)).then(doWork);
}

function drawSideCharts(which) {
  const d = S.side.data[which];
  if (!d || S.tab !== "side") return;
  const s = d.series;
  const o = s.orders;
  lineChart($(`#side-chart-orders-${which}`), {
    series: [
      { name: "незавершённые", data: o.unfinished, color: "#4fc3f7" },
      { name: "выполнены", data: o.delivered, color: "#81c784" },
    ],
    xMin: s.t0, xMax: s.t1, cursor: S.side.t, yLabel: "заказы",
  });
  lineChart($(`#side-chart-treasury-${which}`), {
    series: [{ name: "казна", data: s.treasury, color: "#81c784" }],
    xMin: s.t0, xMax: s.t1, cursor: S.side.t, yLabel: "изумруды в казне",
  });
  lineChart($(`#side-chart-msgs-${which}`), {
    series: [{ name: "сообщений за такт", data: s.msgs_tick, color: "#ffb74d" }],
    xMin: s.t0, xMax: s.t1, cursor: S.side.t, yLabel: "сообщения за такт",
  });
}

/* ---------- экран «Запуск» ---------- */

const MECHANISMS = ["central", "cnp", "vickrey", "board", "random", "oracle"];

async function initLaunch() {
  let scenarios = [];
  let reg = { attacks: [], defenses: [], strategies: ["truthful", "markup", "adaptive", "risk_aware", "llm"],
              mechanisms: MECHANISMS };
  try { scenarios = (await api("/api/scenarios")).scenarios || []; } catch (_) { /* пусто */ }
  try { reg = { ...reg, ...(await api("/api/registries")) }; } catch (_) { /* сервер старый */ }
  const form = $("#launch-form");
  form.textContent = "";
  form.classList.add("form-grid");
  const scen = el("input", { list: "scenarios-list", id: "l-scen", value: scenarios[0] || "scenarios/fair_small.json", style: "width:320px" });
  const dl = el("datalist", { id: "scenarios-list" }, ...scenarios.map(s => el("option", { value: s })));
  const mech = el("select", {}, ...reg.mechanisms.map(m => el("option", { value: m, text: m })));
  mech.value = "cnp";
  const seed = el("input", { type: "number", value: "1", min: "0", step: "1" });
  // ЛР4: атака (id из реестра ATTACKS), её цель и начало интервала
  const atk = el("select", { id: "l-attack", title: "атака ЛР4" },
    el("option", { value: "", text: "нет" }), ...reg.attacks.map(a => el("option", { value: a, text: a })));
  const target = el("select", { id: "l-target", title: "цель атаки (артель)", disabled: "" });
  const atkStart = el("input", { type: "number", id: "l-atk-start", value: "0", min: "0", step: "1", disabled: "" });
  atk.addEventListener("change", () => {
    const on = !!atk.value;
    target.disabled = !on;
    atkStart.disabled = !on;
  });
  // ЛР4: защиты (флаги) и стратегия ставок
  const defBox = el("div", { id: "l-defenses", style: "display:flex;gap:10px;flex-wrap:wrap" },
    ...reg.defenses.map(d => {
      const cb = el("input", { type: "checkbox", id: "l-def-" + d, value: d });
      return el("label", { style: "display:flex;gap:4px;align-items:center" }, cb, d);
    }));
  const strat = el("select", { id: "l-strategy", title: "стратегия ставок артелей" },
    el("option", { value: "", text: "по сценарию" }),
    ...reg.strategies.map(s => el("option", { value: s, text: s })));
  const overrides = el("textarea", { rows: "3", placeholder: '{"bus.p_loss": 0.1, "orders.lambda": 0.6}',
    style: "width:320px;font-family:ui-monospace,monospace" });
  const submit = el("button", { type: "submit", text: "Запустить прогон" });
  form.append(
    el("label", { text: "сценарий" }), el("span", {}, scen, dl),
    el("label", { text: "механизм" }), mech,
    el("label", { text: "сид" }), seed,
    el("label", { text: "атака (ЛР4)" }), el("span", {}, atk, target,
      el("span", { class: "dim" }, " с такта "), atkStart),
    el("label", { text: "защиты (ЛР4)" }), defBox,
    el("label", { text: "стратегия ставок" }), strat,
    el("label", { text: "переопределения (JSON)" }), overrides,
    el("span", {}), el("span", { class: "form-actions" }, submit),
  );
  const loadTargets = async () => {
    try {
      const d = await api("/api/scenario/" + encodeURIComponent(scen.value));
      target.textContent = "";
      for (const a of d.artels || []) target.append(el("option", { value: a, text: a }));
      if (!target.childElementCount) target.append(el("option", { value: "", text: "—" }));
    } catch (_) { /* сценарий не читается — цель впишет пользователь JSON-ом */ }
  };
  scen.addEventListener("change", loadTargets);
  loadTargets();
  form.addEventListener("submit", async e => {
    e.preventDefault();
    const ov = {};
    const st = strat.value;
    if (st) ov["strategies.default"] = st;
    if (atk.value) {
      ov.attacks = [{ id: atk.value, target: target.value || null, start: +atkStart.value || 0 }];
    }
    const defs = {};
    for (const cb of defBox.querySelectorAll("input[type=checkbox]")) {
      if (cb.checked) defs[cb.value] = true;
    }
    if (Object.keys(defs).length) ov.defenses = defs;
    const raw = overrides.value.trim();
    if (raw) {
      let extra;
      try { extra = JSON.parse(raw); } catch (err) { alert("Переопределения — не корректный JSON: " + err.message); return; }
      Object.assign(ov, extra);  // явный JSON поверх полей формы
    }
    try {
      const job = await api("/api/launch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ scenario: scen.value, mechanism: mech.value, seed: +seed.value, overrides: ov }),
      });
      S.jobs.unshift(job);
      pollJob(job.id);
    } catch (err) { alert("Не удалось запустить: " + err.message); }
  });
}

function pollJob(jid) {
  const tick = async () => {
    let j;
    try { j = await api(`/api/launch/${jid}`); } catch (e) { renderJobs(); return; }
    const i = S.jobs.findIndex(x => x.id === jid);
    if (i >= 0) S.jobs[i] = j;
    renderJobs();
    if (j.state === "running") setTimeout(tick, 700);
    else if (j.state === "done") loadRuns();
  };
  tick();
}

function renderJobs() {
  const box = $("#jobs-list");
  box.textContent = "";
  if (!S.jobs.length) box.append(el("div", { class: "empty", text: "заданий ещё нет" }));
  for (const j of S.jobs) {
    const p = j.params || {};
    const row = el("div", { class: "job-row" },
      el("span", { class: "mono", text: `${p.mechanism} · ${p.scenario.split("/").pop()} · сид ${p.seed}` }),
      el("span", { class: "job-state " + j.state, text: j.state === "running" ? "выполняется…" : j.state === "done" ? "готов" : "ошибка" }),
      el("span", { class: "dim", style: "color:var(--muted)", text: "старт " + (j.started || "") }),
    );
    if (j.state === "done" && j.run_id) {
      row.append(el("button", { text: "открыть прогон", onclick: () => openRun(j.run_id) }));
      if (j.metrics) row.append(el("span", { class: "dim", text: `в срок ${pctf(j.metrics.on_time_ratio)} · сообщений ${fmt(j.metrics.messages_total, 0)}` }));
    }
    if (j.state === "error" && j.error) row.append(el("span", { class: "error-text", text: j.error }));
    box.append(row);
  }
}

/* ---------- старт ---------- */

showTab("runs");
