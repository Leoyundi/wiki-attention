import * as d3 from "d3";
import "./style.css";

/**
 * Arquivos esperados em dashboard/public/data:
 *  - data/macro_views_wide.csv
 *  - data/seeds/<MACRO>.csv        (Top-15 seeds por dia do macro)
 *  - data/seed_pages/<MACRO>.csv   (Top-5 páginas por dia+seed para tooltip)
 *
 * import.meta.env.BASE_URL permite funcionar tanto localmente quanto no GitHub Pages.
 */

const DATA_BASE = `${import.meta.env.BASE_URL}data`;

const DATA_WIDE_URL = `${DATA_BASE}/macro_views_wide.csv`;
const SEEDS_DIR = `${DATA_BASE}/seeds`;
const SEED_PAGES_DIR = `${DATA_BASE}/seed_pages`;

const parseDate = d3.timeParse("%Y-%m-%d");
const fmtDate = d3.timeFormat("%Y-%m-%d");
const fmtMD = d3.timeFormat("%m-%d");
const fmtMonth = d3.timeFormat("%b");
const fmtDayMonth = d3.timeFormat("%d %b");
const fmtMonthYear = d3.timeFormat("%b %Y");
const formatInt = d3.format(",");

function prettyMacro(m) {
  return m.replaceAll("_", " ");
}

function toColorScale(macros) {
  const palette = d3.schemeTableau10.concat(d3.schemeSet3).slice(0, macros.length);
  return d3.scaleOrdinal().domain(macros).range(palette);
}

// ------------------------
// Vis 2 controls
// ------------------------
let vis2Granularity = "day"; // "day" | "month"

// ------------------------
// Vis 3 controls
// ------------------------
const SEASON_PERIOD = 365;
let vis3Mode = "raw"; // "raw" | "baseline" | "residual"

let hwAlpha = 0.2;
let hwBeta = 0.05;
let hwGamma = 0.2;

function clamp01(x) {
  if (!Number.isFinite(x)) return 0.2;
  return Math.max(0.01, Math.min(0.99, x));
}

function holtWintersAdditive(series, m, alpha, beta, gamma) {
  const n = series.length;

  if (n === 0) return { baseline: [], residual: [] };

  if (n < m + 2) {
    const baseline = series.map((d) => ({ date: d.date, value: d.value }));
    const residual = series.map((d) => ({ date: d.date, value: 0 }));
    return { baseline, residual };
  }

  const a = clamp01(alpha);
  const b = clamp01(beta);
  const g = clamp01(gamma);

  const initLevel = d3.mean(series.slice(0, m), (d) => d.value) ?? 0;
  const initTrend =
    (d3.mean(series.slice(m, 2 * m), (d) => d.value) ?? initLevel) - initLevel;

  const seasonals = new Array(m).fill(0).map((_, i) => {
    return series[i].value - initLevel;
  });

  let level = initLevel;
  let trend = initTrend;

  const baseline = [];
  const residual = [];

  for (let t = 0; t < n; t++) {
    const sIdx = t % m;
    const y = series[t].value;

    const fitted = level + trend + seasonals[sIdx];

    baseline.push({ date: series[t].date, value: fitted });
    residual.push({ date: series[t].date, value: y - fitted });

    const prevLevel = level;

    level = a * (y - seasonals[sIdx]) + (1 - a) * (level + trend);
    trend = b * (level - prevLevel) + (1 - b) * trend;
    seasonals[sIdx] = g * (y - level) + (1 - g) * seasonals[sIdx];
  }

  return { baseline, residual };
}

// ------------------------
// Vis 2 aggregation helpers
// ------------------------
function dayOfYearNoLeap(date) {
  const m = date.getMonth();
  const d = date.getDate();

  if (m === 1 && d === 29) return null;

  const monthDays = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];

  let doy = 0;
  for (let i = 0; i < m; i++) doy += monthDays[i];

  doy += d - 1;
  return doy;
}

function bucketKey(date, granularity) {
  const y = date.getFullYear();

  if (granularity === "month") {
    return `${y}-${String(date.getMonth() + 1).padStart(2, "0")}`;
  }

  return `${y}-${fmtMD(date)}`;
}

function alignedXValue(date, granularity) {
  if (granularity === "month") {
    return new Date(2000, date.getMonth(), 1);
  }

  const doy = dayOfYearNoLeap(date);
  if (doy == null) return null;

  const base = new Date(2001, 0, 1);
  const out = new Date(base);
  out.setDate(base.getDate() + doy);

  return out;
}

// ------------------------
// Wide aggregation
// ------------------------
function startOfISOWeek(date) {
  const d = new Date(date);
  const day = (d.getDay() + 6) % 7;

  d.setDate(d.getDate() - day);
  d.setHours(0, 0, 0, 0);

  return d;
}

function aggregateWideByWeek(rows, macros) {
  const map = new Map();

  for (const r of rows) {
    const wk = startOfISOWeek(r.date);
    const key = +wk;

    if (!map.has(key)) {
      const o = { date: wk, dateStr: fmtDate(wk) };
      for (const m of macros) o[m] = 0;
      map.set(key, o);
    }

    const o = map.get(key);
    for (const m of macros) o[m] += r[m];
  }

  return Array.from(map.values()).sort((a, b) => a.date - b.date);
}

// ------------------------
// Layout
// ------------------------
const app = d3.select("#app");

app.html(`
  <div class="card" id="card-vis1">
    <h2>Vis 1 — Streamgraph (100%, weekly): 12 macrothemes share over time</h2>
    <div class="hint">Mouse wheel: zoom • Drag: pan • Hover: highlight • Click: select macro</div>
    <div id="vis1"></div>
    <div id="vis1-buttons" style="margin-top:10px;"></div>
  </div>

  <div class="card" id="card-vis2">
    <div style="display:flex; align-items:flex-end; justify-content:space-between; gap:12px;">
      <div>
        <h2 id="vis2-title" style="margin:0 0 6px 0;">Vis 2 — Vertical year-over-year streamgraph (selected macro)</h2>
        <div class="hint">Each layer = a year. Y-axis = aligned timeline. Click a year to filter Vis 3.</div>
      </div>
      <div style="display:flex; align-items:center; gap:10px;">
        <div style="font-size:12px; color:#666;">Aggregate:</div>
        <div style="display:inline-flex; border:1px solid #ddd; border-radius:999px; overflow:hidden;">
          <button id="btn-g-day" style="border:0; padding:6px 10px; cursor:pointer; background:#111; color:#fff; font-size:12px; font-weight:700;">Day</button>
          <button id="btn-g-month" style="border:0; padding:6px 10px; cursor:pointer; background:transparent; color:#111; font-size:12px; font-weight:700;">Month</button>
        </div>
      </div>
    </div>

    <div id="vis2" style="margin-top:10px;"></div>
  </div>

  <div class="card" id="card-vis3">
    <div style="display:flex; align-items:flex-end; justify-content:space-between; gap:12px;">
      <div>
        <h2 id="vis3-title" style="margin:0 0 6px 0;">Vis 3 — Daily series (selected macro)</h2>
        <div class="hint">Mouse wheel: zoom • Drag: pan • Click a day: Top-15 seeds</div>
      </div>

      <div style="display:flex; align-items:flex-end; gap:12px; flex-wrap:wrap;">
        <div style="display:flex; align-items:center; gap:10px;">
          <div style="font-size:12px; color:#666;">Mode:</div>

          <div id="vis3-mode-switch" style="display:inline-flex; border:1px solid #ddd; border-radius:999px; overflow:hidden;">
            <button id="btn-mode-raw" style="border:0; padding:6px 10px; cursor:pointer; background:#111; color:#fff; font-size:12px; font-weight:700;">Raw</button>
            <button id="btn-mode-baseline" style="border:0; padding:6px 10px; cursor:pointer; background:transparent; color:#111; font-size:12px; font-weight:700;">Baseline</button>
            <button id="btn-mode-residual" style="border:0; padding:6px 10px; cursor:pointer; background:transparent; color:#111; font-size:12px; font-weight:700;">Residual (raw-baseline)</button>
          </div>
        </div>

        <div id="hw-controls" style="display:flex; align-items:center; gap:12px; flex-wrap:wrap;">
          <div style="display:flex; align-items:center; gap:10px;">
            <div style="font-size:12px; color:#666;">α</div>
            <input id="hw-alpha" type="range" min="0.01" max="0.99" step="0.01" value="0.20" style="width:120px;">
            <div id="hw-alpha-val" style="font-size:12px; width:36px; text-align:right;">0.20</div>
          </div>

          <div style="display:flex; align-items:center; gap:10px;">
            <div style="font-size:12px; color:#666;">β</div>
            <input id="hw-beta" type="range" min="0.01" max="0.99" step="0.01" value="0.05" style="width:120px;">
            <div id="hw-beta-val" style="font-size:12px; width:36px; text-align:right;">0.05</div>
          </div>

          <div style="display:flex; align-items:center; gap:10px;">
            <div style="font-size:12px; color:#666;">γ</div>
            <input id="hw-gamma" type="range" min="0.01" max="0.99" step="0.01" value="0.20" style="width:120px;">
            <div id="hw-gamma-val" style="font-size:12px; width:36px; text-align:right;">0.20</div>
          </div>
        </div>
      </div>
    </div>

    <div id="vis3" style="margin-top:10px;"></div>
  </div>

  <div class="card" id="card-vis4">
    <h2 id="vis4-title" style="margin:0 0 6px 0;">Top-15 seeds of the day</h2>
    <div class="hint">Select a macro (Vis 1) and click a day (Vis 3). Hover a seed to see Top-5 pages.</div>
    <div id="vis4"></div>
  </div>
`);

const vis1El = document.getElementById("vis1");
const vis1ButtonsEl = document.getElementById("vis1-buttons");
const vis2El = document.getElementById("vis2");
const vis3El = document.getElementById("vis3");
const vis4El = document.getElementById("vis4");

const btnGDay = document.getElementById("btn-g-day");
const btnGMonth = document.getElementById("btn-g-month");

const btnModeRaw = document.getElementById("btn-mode-raw");
const btnModeBaseline = document.getElementById("btn-mode-baseline");
const btnModeResidual = document.getElementById("btn-mode-residual");

const hwControls = document.getElementById("hw-controls");

const hwAlphaInput = document.getElementById("hw-alpha");
const hwBetaInput = document.getElementById("hw-beta");
const hwGammaInput = document.getElementById("hw-gamma");
const hwAlphaVal = document.getElementById("hw-alpha-val");
const hwBetaVal = document.getElementById("hw-beta-val");
const hwGammaVal = document.getElementById("hw-gamma-val");

const tooltip = d3.select("body").append("div").attr("class", "tooltip").style("opacity", 0);

// ------------------------
// State + caches
// ------------------------
const dispatch = d3.dispatch(
  "macroselect",
  "macrohighlight",
  "datechange",
  "vis2granularity",
  "yearselect"
);

let wideRows = [];
let macros = [];
let color = null;

let selectedMacro = null;
let hoveredMacro = null;
let selectedDate = null;
let selectedYear = null;

const seedCache = new Map();
const seedPagesCache = new Map();
const dailyMacroCache = new Map();

let sliderScrollLock = null;
let vis3RerenderToken = 0;

function getActiveMacro() {
  return hoveredMacro || selectedMacro;
}

function setSelectedMacroToggle(m) {
  if (selectedMacro === m) selectedMacro = null;
  else selectedMacro = m;

  selectedDate = null;
  selectedYear = null;
}

function setHoveredMacro(m) {
  hoveredMacro = m;
}

// ------------------------
// Scroll preservation helpers
// ------------------------
function captureScrollPosition() {
  const scrollEl = document.scrollingElement || document.documentElement;

  return {
    x: window.scrollX || scrollEl.scrollLeft || 0,
    y: window.scrollY || scrollEl.scrollTop || 0,
  };
}

function restoreScrollPosition(pos) {
  if (!pos) return;

  const scrollEl = document.scrollingElement || document.documentElement;

  function restore() {
    window.scrollTo(pos.x, pos.y);

    if (scrollEl && typeof scrollEl.scrollTo === "function") {
      scrollEl.scrollTo(pos.x, pos.y);
    } else if (scrollEl) {
      scrollEl.scrollLeft = pos.x;
      scrollEl.scrollTop = pos.y;
    }
  }

  requestAnimationFrame(() => {
    restore();

    requestAnimationFrame(() => {
      restore();
    });

    setTimeout(() => {
      restore();
    }, 0);

    setTimeout(() => {
      restore();
    }, 50);

    setTimeout(() => {
      restore();
    }, 120);
  });
}

function getLockedOrCurrentScrollPosition() {
  return sliderScrollLock || captureScrollPosition();
}

// ------------------------
// Daily macro cache
// ------------------------
async function loadDailyForMacro(macro) {
  if (dailyMacroCache.has(macro)) {
    return dailyMacroCache.get(macro);
  }

  const rawDaily = await d3.csv(DATA_WIDE_URL);

  const daily = rawDaily
    .map((r) => ({
      date: parseDate(r.date),
      dateStr: r.date,
      value: +r[macro],
    }))
    .filter((d) => d.date);

  dailyMacroCache.set(macro, daily);
  return daily;
}

async function rerenderVis3OnlyKeepingScroll(scrollPos = getLockedOrCurrentScrollPosition()) {
  if (!selectedMacro) {
    restoreScrollPosition(scrollPos);
    return;
  }

  const token = ++vis3RerenderToken;

  try {
    const daily = await loadDailyForMacro(selectedMacro);

    if (token !== vis3RerenderToken) return;

    d3.select("#vis3-title").text(
      `Vis 3 — Daily series: ${prettyMacro(selectedMacro)} (${vis3Mode}${
        selectedYear ? `, ${selectedYear}` : ""
      })`
    );

    renderVis3DailySeries({
      el: vis3El,
      macro: selectedMacro,
      series: daily,
      color,
      mode: vis3Mode,
      alpha: hwAlpha,
      beta: hwBeta,
      gamma: hwGamma,
      selectedYear,
      height: 320,
      onDateClick: (d) => dispatch.call("datechange", null, d),
    });
  } finally {
    restoreScrollPosition(scrollPos);
  }
}

// ------------------------
// Init
// ------------------------
(async function init() {
  const raw = await d3.csv(DATA_WIDE_URL);

  macros = raw.columns.filter((c) => c !== "date");
  color = toColorScale(macros);

  const daily = raw
    .map((r) => {
      const d = parseDate(r.date);
      const obj = { date: d, dateStr: r.date };
      for (const m of macros) obj[m] = +r[m];
      return obj;
    })
    .filter((d) => d.date);

  wideRows = aggregateWideByWeek(daily, macros);

  renderVis1Stream100({
    el: vis1El,
    buttonsEl: vis1ButtonsEl,
    data: wideRows,
    macros,
    color,
    height: 360,
    onMacroHover: (m) => {
      setHoveredMacro(m);
      dispatch.call("macrohighlight", null, getActiveMacro());
    },
    onMacroLeave: () => {
      setHoveredMacro(null);
      dispatch.call("macrohighlight", null, getActiveMacro());
    },
    onMacroClick: (m) => {
      setSelectedMacroToggle(m);
      dispatch.call("macroselect", null, selectedMacro);
      dispatch.call("macrohighlight", null, getActiveMacro());
    },
  });

  renderVis2YearOverYear({
    el: vis2El,
    macro: null,
    series: [],
    granularity: vis2Granularity,
    color,
    selectedYear,
    height: 650,
    onYearClick: (year) => dispatch.call("yearselect", null, year),
  });

  renderVis3DailySeries({
    el: vis3El,
    macro: null,
    series: [],
    color,
    mode: vis3Mode,
    alpha: hwAlpha,
    beta: hwBeta,
    gamma: hwGamma,
    selectedYear,
    height: 320,
    onDateClick: (d) => dispatch.call("datechange", null, d),
  });

  renderVis4Seeds({
    el: vis4El,
    macro: null,
    date: null,
    rows: null,
    loading: false,
  });

  updateGranularityButtons();
})();

// ------------------------
// Vis 2 button UI
// ------------------------
function updateGranularityButtons() {
  const buttons = [
    { granularity: "day", el: btnGDay },
    { granularity: "month", el: btnGMonth },
  ];

  for (const { granularity, el } of buttons) {
    const active = granularity === vis2Granularity;

    el.style.background = active ? "#111" : "transparent";
    el.style.color = active ? "#fff" : "#111";
    el.style.boxShadow = active ? "inset 0 0 0 1px #111" : "none";
  }
}

btnGDay.addEventListener("click", () => {
  const scrollPos = captureScrollPosition();

  vis2Granularity = "day";
  updateGranularityButtons();
  dispatch.call("vis2granularity", null, vis2Granularity);

  restoreScrollPosition(scrollPos);
});

btnGMonth.addEventListener("click", () => {
  const scrollPos = captureScrollPosition();

  vis2Granularity = "month";
  updateGranularityButtons();
  dispatch.call("vis2granularity", null, vis2Granularity);

  restoreScrollPosition(scrollPos);
});

// ------------------------
// Vis 3 mode switch + HW params
// ------------------------
const vis3ModeButtons = [
  { mode: "raw", el: btnModeRaw },
  { mode: "baseline", el: btnModeBaseline },
  { mode: "residual", el: btnModeResidual },
];

function updateHWUI() {
  hwAlphaInput.value = String(hwAlpha);
  hwBetaInput.value = String(hwBeta);
  hwGammaInput.value = String(hwGamma);

  hwAlphaVal.textContent = hwAlpha.toFixed(2);
  hwBetaVal.textContent = hwBeta.toFixed(2);
  hwGammaVal.textContent = hwGamma.toFixed(2);

  for (const { mode, el } of vis3ModeButtons) {
    const active = mode === vis3Mode;

    el.style.background = active ? "#111" : "transparent";
    el.style.color = active ? "#fff" : "#111";
    el.style.boxShadow = active ? "inset 0 0 0 1px #111" : "none";
  }

  const hwEnabled = vis3Mode === "baseline" || vis3Mode === "residual";

  hwAlphaInput.disabled = !hwEnabled;
  hwBetaInput.disabled = !hwEnabled;
  hwGammaInput.disabled = !hwEnabled;

  d3.select(hwControls)
    .style("opacity", hwEnabled ? 1 : 0.35)
    .style("pointer-events", hwEnabled ? "auto" : "none");
}

function setVis3Mode(mode) {
  if (vis3Mode === mode) return;

  const scrollPos = captureScrollPosition();

  vis3Mode = mode;
  updateHWUI();

  if (selectedMacro) {
    dispatch.call("macroselect", null, selectedMacro);
  }

  restoreScrollPosition(scrollPos);
}

btnModeRaw.addEventListener("click", () => setVis3Mode("raw"));
btnModeBaseline.addEventListener("click", () => setVis3Mode("baseline"));
btnModeResidual.addEventListener("click", () => setVis3Mode("residual"));

function lockSliderScroll() {
  sliderScrollLock = captureScrollPosition();
}

function unlockSliderScroll() {
  const scrollPos = sliderScrollLock;
  sliderScrollLock = null;
  restoreScrollPosition(scrollPos);
}

for (const input of [hwAlphaInput, hwBetaInput, hwGammaInput]) {
  input.addEventListener("pointerdown", lockSliderScroll);
  input.addEventListener("touchstart", lockSliderScroll, { passive: true });
  input.addEventListener("keydown", lockSliderScroll);
  input.addEventListener("pointerup", unlockSliderScroll);
  input.addEventListener("touchend", unlockSliderScroll);
  input.addEventListener("blur", unlockSliderScroll);
}

hwAlphaInput.addEventListener("input", () => {
  const scrollPos = getLockedOrCurrentScrollPosition();

  hwAlpha = +hwAlphaInput.value;
  updateHWUI();

  rerenderVis3OnlyKeepingScroll(scrollPos);
});

hwBetaInput.addEventListener("input", () => {
  const scrollPos = getLockedOrCurrentScrollPosition();

  hwBeta = +hwBetaInput.value;
  updateHWUI();

  rerenderVis3OnlyKeepingScroll(scrollPos);
});

hwGammaInput.addEventListener("input", () => {
  const scrollPos = getLockedOrCurrentScrollPosition();

  hwGamma = +hwGammaInput.value;
  updateHWUI();

  rerenderVis3OnlyKeepingScroll(scrollPos);
});

updateHWUI();

// ------------------------
// Vis 1
// ------------------------
function renderVis1Stream100({
  el,
  buttonsEl,
  data,
  macros,
  color,
  height = 360,
  onMacroHover,
  onMacroLeave,
  onMacroClick,
}) {
  el.innerHTML = "";
  buttonsEl.innerHTML = "";

  const margin = { top: 10, right: 18, bottom: 30, left: 64 };
  const width = el.clientWidth || 900;
  const innerW = Math.max(10, width - margin.left - margin.right);
  const innerH = Math.max(10, height - margin.top - margin.bottom);

  const svg = d3.select(el).append("svg").attr("width", width).attr("height", height);
  const g = svg.append("g").attr("transform", `translate(${margin.left},${margin.top})`);

  svg.node().addEventListener("wheel", (e) => e.preventDefault(), { passive: false });

  const rows = data.map((r) => {
    const total = d3.sum(macros, (m) => r[m]) || 1;
    const o = { date: r.date, dateStr: r.dateStr };

    for (const m of macros) o[m] = r[m] / total;

    return o;
  });

  const x0 = d3.scaleTime().domain(d3.extent(rows, (d) => d.date)).range([0, innerW]);
  const y = d3.scaleLinear().domain([0, 1]).range([innerH, 0]);

  const xAxisG = g.append("g").attr("transform", `translate(0,${innerH})`);
  const yAxisG = g.append("g");

  xAxisG.call(d3.axisBottom(x0).ticks(8));
  yAxisG.call(d3.axisLeft(y).ticks(5).tickFormat(d3.format(".0%")));

  const clipId = "clip-vis1";

  svg
    .append("defs")
    .append("clipPath")
    .attr("id", clipId)
    .append("rect")
    .attr("x", 0)
    .attr("y", 0)
    .attr("width", innerW)
    .attr("height", innerH);

  const stack = d3.stack().keys(macros).offset(d3.stackOffsetExpand);
  const stacked = stack(rows);

  const area0 = d3
    .area()
    .x((d) => x0(d.data.date))
    .y0((d) => y(d[0]))
    .y1((d) => y(d[1]));

  const layersG = g.append("g").attr("clip-path", `url(#${clipId})`);

  let currentTransform = d3.zoomIdentity;

  const paths = layersG
    .selectAll("path.layer")
    .data(stacked, (d) => d.key)
    .join("path")
    .attr("class", "layer")
    .attr("fill", (d) => color(d.key))
    .attr("d", area0)
    .style("cursor", "pointer")
    .on("mousemove", (event, layer) => {
      onMacroHover(layer.key);

      const [mx] = d3.pointer(event, layersG.node());
      const zx = currentTransform.rescaleX(x0);
      const date = zx.invert(mx);

      const i = d3.bisector((d) => d.date).left(rows, date, 1);
      const a = rows[Math.max(0, i - 1)];
      const b = rows[i] || a;
      const row = b && date - a.date > b.date - date ? b : a;

      const share = row[layer.key] || 0;
      const baseRow = data.find((r) => r.dateStr === row.dateStr);
      const totalViews = baseRow ? d3.sum(macros, (m) => baseRow[m]) : 0;
      const abs = Math.round(share * totalViews);

      tooltip
        .style("opacity", 1)
        .html(
          `<b>${prettyMacro(layer.key)}</b><br/>Week of: ${row.dateStr}<br/>Share: ${(
            share * 100
          ).toFixed(2)}%<br/>Views: ${formatInt(abs)}`
        )
        .style("left", event.pageX + 12 + "px")
        .style("top", event.pageY + 12 + "px");
    })
    .on("mouseleave", () => {
      onMacroLeave();
      tooltip.style("opacity", 0);
    })
    .on("click", (event, layer) => {
      event.stopPropagation();
      onMacroClick(layer.key);
    });

  function applyHighlight() {
    const active = getActiveMacro();

    paths.attr("opacity", (d) => {
      if (!active) return 1.0;
      return d.key === active ? 1.0 : 0.25;
    });
  }

  dispatch.on("macrohighlight.vis1", () => applyHighlight());
  dispatch.on("macroselect.vis1", () => applyHighlight());

  applyHighlight();

  function midYForLayer(layer) {
    const midIdx = Math.floor(layer.length / 2);
    const d = layer[midIdx];
    return (y(d[0]) + y(d[1])) / 2 + 6;
  }

  function meanShare(layer) {
    return d3.mean(layer, (d) => d[1] - d[0]) ?? 0;
  }

  const labelScale = d3.scaleSqrt().domain([0.02, 0.25]).range([10, 24]).clamp(true);

  const labels = layersG
    .selectAll("text.layer-label")
    .data(stacked, (d) => d.key)
    .join("text")
    .attr("class", "layer-label")
    .attr("text-anchor", "middle")
    .style("pointer-events", "none")
    .style("font-weight", "700")
    .style("paint-order", "stroke")
    .style("stroke", "rgba(0,0,0,0.35)")
    .style("stroke-width", "3px")
    .style("fill", "rgba(255,255,255,0.92)")
    .text((d) => prettyMacro(d.key));

  function positionLabels(xScale) {
    const midIdx = Math.floor(rows.length / 2);

    labels
      .attr("x", xScale(rows[midIdx].date))
      .attr("y", (d) => midYForLayer(d))
      .style("font-size", (d) => `${labelScale(meanShare(d))}px`)
      .style("display", (d) => (meanShare(d) >= 0.05 ? null : "none"));
  }

  positionLabels(x0);

  const zoom = d3
    .zoom()
    .scaleExtent([1, 40])
    .translateExtent([
      [0, 0],
      [innerW, innerH],
    ])
    .extent([
      [0, 0],
      [innerW, innerH],
    ])
    .filter((event) => {
      if (event.type === "wheel") return true;
      if (event.type === "mousedown") return event.button === 0;
      if (event.type === "touchstart") return true;
      return false;
    })
    .on("zoom", (event) => {
      currentTransform = event.transform;
      const zx = currentTransform.rescaleX(x0);

      xAxisG.call(d3.axisBottom(zx).ticks(8));

      layersG.selectAll("path.layer").attr(
        "d",
        d3
          .area()
          .x((d) => zx(d.data.date))
          .y0((d) => y(d[0]))
          .y1((d) => y(d[1]))
      );

      positionLabels(zx);
    });

  svg.call(zoom);

  const ordered = macros.slice();
  const wrap = d3.select(buttonsEl);

  const grid = wrap
    .append("div")
    .style("display", "grid")
    .style("grid-template-columns", "repeat(6, max-content)")
    .style("justify-content", "center")
    .style("gap", "10px 12px");

  const btn = grid
    .selectAll("button")
    .data(ordered)
    .join("button")
    .text((d) => prettyMacro(d))
    .style("border", "1px solid #ddd")
    .style("border-radius", "999px")
    .style("padding", "6px 10px")
    .style("cursor", "pointer")
    .style("background", (d) => color(d))
    .style("opacity", 0.95)
    .on("mouseenter", (_, m) => onMacroHover(m))
    .on("mouseleave", () => onMacroLeave())
    .on("click", (_, m) => onMacroClick(m));

  function applyButtonState() {
    const active = getActiveMacro();

    btn
      .style("opacity", (d) => {
        if (!active) return 0.95;
        return d === active ? 1 : 0.45;
      })
      .style("outline", (d) => {
        if (!selectedMacro) return "none";
        return d === selectedMacro ? "2px solid #111" : "none";
      });
  }

  dispatch.on("macrohighlight.vis1buttons", () => applyButtonState());
  dispatch.on("macroselect.vis1buttons", () => applyButtonState());

  applyButtonState();
}

// ------------------------
// Data loading
// ------------------------
async function loadSeedsForMacro(macro) {
  if (seedCache.has(macro)) return seedCache.get(macro);

  const url = `${SEEDS_DIR}/${macro}.csv`;

  const rows = await d3.csv(url, (d) => ({
    dateStr: d.date,
    date: parseDate(d.date),
    seed: d.seed,
    views_total: +d.views_total,
    rank: +d.rank,
  }));

  const byDate = new Map();

  for (const r of rows) {
    if (!byDate.has(r.dateStr)) byDate.set(r.dateStr, []);
    byDate.get(r.dateStr).push(r);
  }

  for (const [, arr] of byDate.entries()) {
    arr.sort((a, b) => d3.ascending(a.rank, b.rank));
  }

  const obj = { byDate };
  seedCache.set(macro, obj);

  return obj;
}

async function loadSeedPagesForMacro(macro) {
  if (seedPagesCache.has(macro)) return seedPagesCache.get(macro);

  const url = `${SEED_PAGES_DIR}/${macro}.csv`;

  const rows = await d3.csv(url, (d) => ({
    dateStr: d.date,
    seed: d.seed,
    page_title: d.page_title,
    page_views: +d.page_views,
    rank: +d.rank,
  }));

  const byDateSeed = new Map();

  for (const r of rows) {
    const key = `${r.dateStr}|${r.seed}`;

    if (!byDateSeed.has(key)) byDateSeed.set(key, []);
    byDateSeed.get(key).push(r);
  }

  for (const [, arr] of byDateSeed.entries()) {
    arr.sort((a, b) => d3.ascending(a.rank, b.rank));
  }

  const obj = { byDateSeed };
  seedPagesCache.set(macro, obj);

  return obj;
}

// ------------------------
// Wiring
// ------------------------
dispatch.on("macroselect.main", async (macroSelected) => {
  const scrollPos = captureScrollPosition();

  try {
    d3.select("#vis2-title").text(
      macroSelected
        ? `Vis 2 — Vertical year-over-year streamgraph: ${prettyMacro(macroSelected)} (${
            vis2Granularity === "day" ? "Day" : "Month"
          }, Feb 29 removed${selectedYear ? `, selected year: ${selectedYear}` : ""})`
        : "Vis 2 — Vertical year-over-year streamgraph (selected macro)"
    );

    d3.select("#vis3-title").text(
      macroSelected
        ? `Vis 3 — Daily series: ${prettyMacro(macroSelected)} (${vis3Mode}${
            selectedYear ? `, ${selectedYear}` : ""
          })`
        : "Vis 3 — Daily series (selected macro)"
    );

    if (!macroSelected) {
      renderVis2YearOverYear({
        el: vis2El,
        macro: null,
        series: [],
        granularity: vis2Granularity,
        color,
        selectedYear,
        height: 650,
        onYearClick: (year) => dispatch.call("yearselect", null, year),
      });

      renderVis3DailySeries({
        el: vis3El,
        macro: null,
        series: [],
        color,
        mode: vis3Mode,
        alpha: hwAlpha,
        beta: hwBeta,
        gamma: hwGamma,
        selectedYear,
        height: 320,
        onDateClick: (d) => dispatch.call("datechange", null, d),
      });

      renderVis4Seeds({
        el: vis4El,
        macro: null,
        date: null,
        rows: null,
        loading: false,
      });

      return;
    }

    const daily = await loadDailyForMacro(macroSelected);

    renderVis2YearOverYear({
      el: vis2El,
      macro: macroSelected,
      series: daily,
      granularity: vis2Granularity,
      color,
      selectedYear,
      height: 650,
      onYearClick: (year) => dispatch.call("yearselect", null, year),
    });

    renderVis3DailySeries({
      el: vis3El,
      macro: macroSelected,
      series: daily,
      color,
      mode: vis3Mode,
      alpha: hwAlpha,
      beta: hwBeta,
      gamma: hwGamma,
      selectedYear,
      height: 320,
      onDateClick: (d) => dispatch.call("datechange", null, d),
    });

    if (selectedDate) {
      renderVis4Seeds({
        el: vis4El,
        macro: macroSelected,
        date: selectedDate,
        rows: null,
        loading: true,
      });

      try {
        const cache = seedCache.get(macroSelected) || (await loadSeedsForMacro(macroSelected));
        const rows = cache.byDate.get(fmtDate(selectedDate)) || [];

        renderVis4Seeds({
          el: vis4El,
          macro: macroSelected,
          date: selectedDate,
          rows,
          loading: false,
        });
      } catch (e) {
        renderVis4Seeds({
          el: vis4El,
          macro: macroSelected,
          date: selectedDate,
          rows: null,
          loading: false,
        });

        d3.select(vis4El)
          .append("div")
          .attr("class", "small")
          .style("color", "#b00020")
          .text(`Error loading seeds: ${e?.message || e}`);
      }
    } else {
      renderVis4Seeds({
        el: vis4El,
        macro: macroSelected,
        date: null,
        rows: null,
        loading: true,
      });

      try {
        await loadSeedsForMacro(macroSelected);

        renderVis4Seeds({
          el: vis4El,
          macro: macroSelected,
          date: null,
          rows: null,
          loading: false,
        });
      } catch (e) {
        renderVis4Seeds({
          el: vis4El,
          macro: macroSelected,
          date: null,
          rows: null,
          loading: false,
        });

        d3.select(vis4El)
          .append("div")
          .attr("class", "small")
          .style("color", "#b00020")
          .text(`Error loading seeds: ${e?.message || e}`);
      }
    }
  } finally {
    restoreScrollPosition(scrollPos);
  }
});

dispatch.on("vis2granularity.main", async (gran) => {
  const scrollPos = captureScrollPosition();

  vis2Granularity = gran;

  if (selectedMacro) {
    dispatch.call("macroselect", null, selectedMacro);
  }

  restoreScrollPosition(scrollPos);
});

dispatch.on("yearselect.main", async (year) => {
  if (!selectedMacro) return;

  const scrollPos = captureScrollPosition();

  selectedYear = selectedYear === year ? null : year;
  selectedDate = null;

  dispatch.call("macroselect", null, selectedMacro);

  restoreScrollPosition(scrollPos);
});

dispatch.on("datechange.main", async (date) => {
  const scrollPos = captureScrollPosition();

  try {
    selectedDate = date;

    const macro = selectedMacro;
    if (!macro) return;

    const dateStr = fmtDate(date);

    let cache = seedCache.get(macro);

    if (!cache) {
      renderVis4Seeds({
        el: vis4El,
        macro,
        date,
        rows: null,
        loading: true,
      });

      cache = await loadSeedsForMacro(macro);
    }

    const rows = cache.byDate.get(dateStr) || [];

    renderVis4Seeds({
      el: vis4El,
      macro,
      date,
      rows,
      loading: false,
    });
  } finally {
    restoreScrollPosition(scrollPos);
  }
});

// ------------------------
// Vis 2
// ------------------------
function renderVis2YearOverYear({
  el,
  macro,
  series,
  granularity,
  color,
  selectedYear,
  height = 650,
  onYearClick,
}) {
  el.innerHTML = "";

  const finalHeight = Math.max(height, 650);

  const margin = { top: 18, right: 18, bottom: 18, left: 64 };
  const width = el.clientWidth || 900;
  const innerW = Math.max(10, width - margin.left - margin.right);
  const innerH = Math.max(10, finalHeight - margin.top - margin.bottom);

  const svg = d3.select(el).append("svg").attr("width", width).attr("height", finalHeight);
  const g = svg.append("g").attr("transform", `translate(${margin.left},${margin.top})`);

  if (!macro || series.length === 0) {
    g.append("text")
      .attr("x", innerW / 2)
      .attr("y", innerH / 2)
      .attr("text-anchor", "middle")
      .style("fill", "#b00020")
      .style("font-size", "18px")
      .style("font-weight", "700")
      .text("Select a macro in Vis 1");

    return;
  }

  const byYear = d3.group(series, (d) => d.date.getFullYear());
  const years = Array.from(byYear.keys()).sort((a, b) => a - b);

  function aggregateYearPoints(year, arr) {
    const map = new Map();

    for (const d of arr) {
      const yTime = alignedXValue(d.date, granularity);
      if (!yTime) continue;

      const key = bucketKey(d.date, granularity);

      if (!map.has(key)) {
        map.set(key, { yTime, sum: 0, n: 0 });
      }

      const o = map.get(key);
      o.sum += d.value;
      o.n += 1;
    }

    return Array.from(map.values())
      .sort((a, b) => a.yTime - b.yTime)
      .map((o) => ({
        year,
        yTime: o.yTime,
        value: o.sum,
      }));
  }

  const long = years.flatMap((y) => aggregateYearPoints(y, byYear.get(y)));
  const stackKeys = years.map((y) => String(y));

  const byTime = new Map();

  for (const d of long) {
    const k = +d.yTime;

    if (!byTime.has(k)) {
      byTime.set(k, { yTime: d.yTime });
    }

    byTime.get(k)[String(d.year)] = d.value;
  }

  const rows = Array.from(byTime.values()).sort((a, b) => a.yTime - b.yTime);

  const stack = d3.stack().keys(stackKeys).offset(d3.stackOffsetSilhouette);
  const stacked = stack(rows);

  const xMin = d3.min(stacked, (layer) => d3.min(layer, (d) => d[0])) ?? 0;
  const xMax = d3.max(stacked, (layer) => d3.max(layer, (d) => d[1])) ?? 1;

  const xValue = d3.scaleLinear().domain([xMin, xMax]).nice().range([0, innerW]);

  const yTime0 = d3
    .scaleTime()
    .domain(d3.extent(rows, (d) => d.yTime))
    .range([0, innerH]);

  const yAxisG = g.append("g");

  yAxisG.call(
    d3
      .axisLeft(yTime0)
      .ticks(d3.timeMonth.every(1))
      .tickFormat((d) => fmtMonth(d))
  );

  const clipId = "clip-vis2";

  svg
    .append("defs")
    .append("clipPath")
    .attr("id", clipId)
    .append("rect")
    .attr("x", 0)
    .attr("y", 0)
    .attr("width", innerW)
    .attr("height", innerH);

  const col = d3.color(color(macro));
  col.opacity = 0.8;
  const col80 = col.formatRgb();

  const layersG = g.append("g").attr("clip-path", `url(#${clipId})`);

  function verticalArea(yScale) {
    return d3
      .area()
      .y((d) => yScale(d.data.yTime))
      .x0((d) => xValue(d[0]))
      .x1((d) => xValue(d[1]));
  }

  const yearPaths = layersG
    .selectAll("path.year-layer")
    .data(stacked, (d) => d.key)
    .join("path")
    .attr("class", "year-layer")
    .attr("fill", col80)
    .attr("stroke", "#111")
    .attr("stroke-opacity", 0.28)
    .attr("stroke-width", 0.45)
    .attr("stroke-linejoin", "round")
    .attr("vector-effect", "non-scaling-stroke")
    .attr("d", verticalArea(yTime0))
    .style("cursor", "pointer");

  const labels = layersG
    .selectAll("text.year-label")
    .data(stacked, (d) => d.key)
    .join("text")
    .attr("class", "year-label")
    .attr("text-anchor", "middle")
    .style("font-size", "11px")
    .style("font-weight", "700")
    .style("fill", "#111")
    .style("paint-order", "stroke")
    .style("stroke", "rgba(255,255,255,0.75)")
    .style("stroke-width", "3px")
    .style("pointer-events", "none")
    .text((d) => d.key);

  function positionLabels(yScale) {
    const midIdx = Math.floor(rows.length / 2);

    labels
      .attr("x", (layer) => {
        const d = layer[midIdx];
        return (xValue(d[0]) + xValue(d[1])) / 2;
      })
      .attr("y", yScale(rows[midIdx].yTime));
  }

  function applyYearState(hoverYear = null) {
    yearPaths.attr("fill-opacity", (d, i) => {
      const year = +d.key;
      const base = i % 2 === 0 ? 0.8 : 0.6;

      if (hoverYear != null) {
        return year === hoverYear ? 0.95 : 0.22;
      }

      if (selectedYear != null) {
        return year === selectedYear ? 0.95 : 0.22;
      }

      return base;
    });

    labels
      .style("opacity", (d) => {
        const year = +d.key;

        if (hoverYear != null) {
          return year === hoverYear ? 1 : 0.35;
        }

        if (selectedYear != null) {
          return year === selectedYear ? 1 : 0.35;
        }

        return 1;
      })
      .style("font-weight", (d) => {
        const year = +d.key;
        return selectedYear === year ? "900" : "700";
      });
  }

  positionLabels(yTime0);
  applyYearState();

  let currentTransform = d3.zoomIdentity;

  svg.node().addEventListener("wheel", (e) => e.preventDefault(), { passive: false });

  const bisect = d3.bisector((d) => d.yTime).left;

  yearPaths
    .on("mousemove", (event, layer) => {
      const year = +layer.key;

      applyYearState(year);

      const [, my] = d3.pointer(event, layersG.node());
      const zy = currentTransform.rescaleY(yTime0);
      const yDate = zy.invert(my);

      const i = bisect(rows, yDate, 1);
      const a = rows[Math.max(0, i - 1)];
      const b = rows[i] || a;
      const row = b && yDate - a.yTime > b.yTime - yDate ? b : a;

      const val = row[layer.key] || 0;

      const timeLabel =
        granularity === "day"
          ? fmtDayMonth(row.yTime)
          : fmtMonth(row.yTime);

      tooltip
        .style("opacity", 1)
        .html(
          `<b>${layer.key}</b><br/>${timeLabel}<br/>Value: ${formatInt(
            Math.round(val)
          )}<br/><br/><span style="font-size:11px;">Click to ${
            selectedYear === year ? "clear year filter" : "filter Vis 3 by this year"
          }</span>`
        )
        .style("left", event.pageX + 12 + "px")
        .style("top", event.pageY + 12 + "px");
    })
    .on("mouseleave", () => {
      applyYearState();
      tooltip.style("opacity", 0);
    })
    .on("click", (event, layer) => {
      event.stopPropagation();

      const scrollPos = captureScrollPosition();
      onYearClick(+layer.key);
      restoreScrollPosition(scrollPos);
    });

  const zoom = d3
    .zoom()
    .scaleExtent([1, 40])
    .translateExtent([
      [0, 0],
      [innerW, innerH],
    ])
    .extent([
      [0, 0],
      [innerW, innerH],
    ])
    .filter((event) => {
      if (event.type === "wheel") return true;
      if (event.type === "mousedown") return event.button === 0;
      if (event.type === "touchstart") return true;
      return false;
    })
    .on("zoom", (event) => {
      currentTransform = event.transform;
      const zy = currentTransform.rescaleY(yTime0);

      yAxisG.call(
        d3
          .axisLeft(zy)
          .ticks(d3.timeMonth.every(1))
          .tickFormat((d) => fmtMonth(d))
      );

      layersG.selectAll("path.year-layer").attr("d", verticalArea(zy));

      positionLabels(zy);
      applyYearState();
    });

  svg.call(zoom);
}

// ------------------------
// Vis 3
// ------------------------
function renderVis3DailySeries({
  el,
  macro,
  series,
  color,
  mode,
  alpha,
  beta,
  gamma,
  selectedYear = null,
  height = 320,
  onDateClick,
}) {
  el.innerHTML = "";

  const margin = { top: 10, right: 18, bottom: 30, left: 64 };
  const width = el.clientWidth || 800;
  const innerW = Math.max(10, width - margin.left - margin.right);
  const innerH = Math.max(10, height - margin.top - margin.bottom);

  const svg = d3.select(el).append("svg").attr("width", width).attr("height", height);
  const g = svg.append("g").attr("transform", `translate(${margin.left},${margin.top})`);

  if (!macro || series.length === 0) {
    g.append("text")
      .attr("x", innerW / 2)
      .attr("y", innerH / 2)
      .attr("text-anchor", "middle")
      .style("fill", "#b00020")
      .style("font-size", "18px")
      .style("font-weight", "700")
      .text("Select a macro in Vis 1");

    return;
  }

  const fullSeries = series.map((d) => ({
    date: d.date,
    value: d.value,
  }));

  let plotSeries = fullSeries;

  if (mode === "baseline" || mode === "residual") {
    const hw = holtWintersAdditive(fullSeries, SEASON_PERIOD, alpha, beta, gamma);
    plotSeries = mode === "baseline" ? hw.baseline : hw.residual;
  }

  if (selectedYear) {
    plotSeries = plotSeries.filter((d) => d.date.getFullYear() === selectedYear);
  }

  const x0 = d3.scaleTime().domain(d3.extent(plotSeries, (d) => d.date)).range([0, innerW]);

  const yMin = d3.min(plotSeries, (d) => d.value) ?? 0;
  const yMax = d3.max(plotSeries, (d) => d.value) ?? 1;

  const y =
    mode === "residual"
      ? d3
          .scaleLinear()
          .domain([Math.min(0, yMin), Math.max(0, yMax)])
          .nice()
          .range([innerH, 0])
      : d3
          .scaleLinear()
          .domain([0, yMax || 1])
          .nice()
          .range([innerH, 0]);

  const xAxisG = g.append("g").attr("transform", `translate(0,${innerH})`);
  const yAxisG = g.append("g");

  function timeAxisFormatter(xScale) {
    const domain = xScale.domain();
    const spanMs = +domain[1] - +domain[0];
    const dayMs = 24 * 3600 * 1000;

    if (spanMs > 365 * dayMs * 2) return d3.timeFormat("%Y");
    if (spanMs > 60 * dayMs) return d3.timeFormat("%b %Y");

    return d3.timeFormat("%d %b %Y");
  }

  xAxisG.call(d3.axisBottom(x0).ticks(8).tickFormat(timeAxisFormatter(x0)));
  yAxisG.call(d3.axisLeft(y).ticks(5).tickFormat(d3.format(".2s")));

  const clipId = "clip-vis3";

  svg
    .append("defs")
    .append("clipPath")
    .attr("id", clipId)
    .append("rect")
    .attr("x", 0)
    .attr("y", 0)
    .attr("width", innerW)
    .attr("height", innerH);

  const col = d3.color(color(macro));
  col.opacity = 0.8;
  const col80 = col.formatRgb();

  const areaPath = g
    .append("path")
    .datum(plotSeries)
    .attr("clip-path", `url(#${clipId})`)
    .attr("fill", col80)
    .attr("fill-opacity", 0.9)
    .attr("stroke", "#111")
    .attr("stroke-opacity", 0.28)
    .attr("stroke-width", 0.45)
    .attr("stroke-linejoin", "round")
    .attr("vector-effect", "non-scaling-stroke")
    .attr(
      "d",
      d3
        .area()
        .x((d) => x0(d.date))
        .y0(y(0))
        .y1((d) => y(d.value))
    );

  const overlay = g
    .append("rect")
    .attr("width", innerW)
    .attr("height", innerH)
    .attr("fill", "transparent")
    .style("pointer-events", "all")
    .classed("plot-overlay", true);

  overlay.on("wheel", (event) => event.preventDefault(), { passive: false });

  const focusLine = g
    .append("line")
    .attr("y1", 0)
    .attr("y2", innerH)
    .attr("stroke", "#111")
    .attr("stroke-opacity", 0.25)
    .style("display", "none");

  const focusDot = g
    .append("circle")
    .attr("r", 3.5)
    .attr("fill", "#000")
    .attr("stroke", "#fff")
    .attr("stroke-width", 1.2)
    .style("display", "none");

  const selectedDot = g
    .append("circle")
    .attr("r", 3.8)
    .attr("fill", "#000")
    .attr("stroke", "#fff")
    .attr("stroke-width", 1.4)
    .style("display", "none");

  const bisect = d3.bisector((d) => d.date).left;

  function nearestPoint(xScale, mx) {
    const date = xScale.invert(mx);
    const i = bisect(plotSeries, date, 1);
    const a = plotSeries[i - 1];
    const b = plotSeries[i] || a;

    return b && date - a.date > b.date - date ? b : a;
  }

  function redraw(xScale) {
    xAxisG.call(d3.axisBottom(xScale).ticks(8).tickFormat(timeAxisFormatter(xScale)));

    areaPath.attr(
      "d",
      d3
        .area()
        .x((d) => xScale(d.date))
        .y0(y(0))
        .y1((d) => y(d.value))
    );

    if (selectedDate) {
      const i = bisect(plotSeries, selectedDate, 1);
      const a = plotSeries[Math.max(0, i - 1)];
      const b = plotSeries[i] || a;
      const dd = b && selectedDate - a.date > b.date - selectedDate ? b : a;

      selectedDot
        .style("display", null)
        .attr("cx", xScale(dd.date))
        .attr("cy", y(dd.value));
    } else {
      selectedDot.style("display", "none");
    }
  }

  const zoom = d3
    .zoom()
    .scaleExtent([1, 80])
    .translateExtent([
      [0, 0],
      [innerW, innerH],
    ])
    .extent([
      [0, 0],
      [innerW, innerH],
    ])
    .on("zoom", (event) => {
      redraw(event.transform.rescaleX(x0));
    });

  overlay.call(zoom);

  overlay
    .on("mousemove", (event) => {
      const [mx] = d3.pointer(event, overlay.node());
      const t = d3.zoomTransform(overlay.node());
      const zx = t.rescaleX(x0);
      const d = nearestPoint(zx, mx);

      focusLine
        .style("display", null)
        .attr("x1", zx(d.date))
        .attr("x2", zx(d.date));

      focusDot
        .style("display", null)
        .attr("cx", zx(d.date))
        .attr("cy", y(d.value));

      tooltip
        .style("opacity", 1)
        .html(
          `<b>${prettyMacro(macro)}</b><br/>${fmtDate(d.date)}<br/>Value: ${formatInt(
            Math.round(d.value)
          )}`
        )
        .style("left", event.pageX + 12 + "px")
        .style("top", event.pageY + 12 + "px");
    })
    .on("mouseleave", () => {
      focusLine.style("display", "none");
      focusDot.style("display", "none");
      tooltip.style("opacity", 0);
    })
    .on("click", (event) => {
      const scrollPos = captureScrollPosition();

      const [mx] = d3.pointer(event, overlay.node());
      const t = d3.zoomTransform(overlay.node());
      const zx = t.rescaleX(x0);
      const d = nearestPoint(zx, mx);

      selectedDate = d.date;

      redraw(zx);
      onDateClick(d.date);

      restoreScrollPosition(scrollPos);
    });

  redraw(x0);
}

// ------------------------
// Vis 4
// ------------------------
function renderVis4Seeds({ el, macro, date, rows, loading }) {
  const title = d3.select("#vis4-title");
  const wrap = d3.select(el);

  wrap.html("");

  function centeredRedMessage(msg) {
    wrap
      .append("div")
      .style("display", "flex")
      .style("align-items", "center")
      .style("justify-content", "center")
      .style("height", "120px")
      .style("color", "#b00020")
      .style("font-size", "18px")
      .style("font-weight", "700")
      .text(msg);
  }

  if (!macro) {
    title.text("Top-15 seeds of the day");
    centeredRedMessage("Select a macro in Vis 1.");
    return;
  }

  if (!date) {
    title.text(`Top-15 seeds — ${prettyMacro(macro)} (select a day)`);
    centeredRedMessage("Select a macro (Vis 1) and click a day (Vis 3).");
    return;
  }

  title.text(`Top-15 seeds — ${prettyMacro(macro)} (${fmtDate(date)})`);

  if (loading) {
    wrap.append("div").attr("class", "loading").text("Loading seeds...");
    return;
  }

  if (!rows || rows.length === 0) {
    wrap.append("div").attr("class", "small").text("No seed data for this day.");
    return;
  }

  const width = el.clientWidth || 800;
  const margin = { top: 6, right: 120, bottom: 10, left: 220 };
  const barH = 18;
  const height = margin.top + margin.bottom + rows.length * (barH + 6);

  const svg = wrap.append("svg").attr("width", width).attr("height", height);

  const innerW = width - margin.left - margin.right;

  const g = svg.append("g").attr("transform", `translate(${margin.left},${margin.top})`);

  const x = d3
    .scaleLinear()
    .domain([0, d3.max(rows, (d) => d.views_total) || 1])
    .nice()
    .range([0, innerW]);

  const y = d3
    .scaleBand()
    .domain(rows.map((d) => d.seed))
    .range([0, rows.length * (barH + 6)])
    .padding(0.18);

  const col = d3.color(color(macro));
  col.opacity = 0.8;
  const col80 = col.formatRgb();

  g.append("g")
    .call(d3.axisLeft(y).tickSize(0))
    .selectAll("text")
    .style("font-size", "11px");

  g.selectAll("rect")
    .data(rows)
    .join("rect")
    .attr("x", 0)
    .attr("y", (d) => y(d.seed))
    .attr("width", (d) => x(d.views_total))
    .attr("height", y.bandwidth())
    .attr("fill", col80)
    .attr("opacity", 0.88)
    .style("cursor", "default")
    .on("mousemove", async (event, d) => {
      const dateStr = fmtDate(date);

      let pagesCache = seedPagesCache.get(macro);
      if (!pagesCache) pagesCache = await loadSeedPagesForMacro(macro);

      const key = `${dateStr}|${d.seed}`;
      const pages = pagesCache.byDateSeed.get(key) || [];

      const lines = pages
        .slice(0, 5)
        .map((p, i) => `${i + 1}. ${p.page_title}`);

      tooltip
        .style("opacity", 1)
        .html(`<b>${d.seed}</b><br/>${dateStr}<br/><br/>${lines.join("<br/>")}`)
        .style("left", event.pageX + 12 + "px")
        .style("top", event.pageY + 12 + "px");
    })
    .on("mouseleave", () => tooltip.style("opacity", 0));

  g.selectAll("text.value")
    .data(rows)
    .join("text")
    .attr("class", "value")
    .attr("x", (d) => x(d.views_total) + 6)
    .attr("y", (d) => y(d.seed) + y.bandwidth() / 2)
    .attr("dy", "0.35em")
    .style("font-size", "11px")
    .text((d) => formatInt(d.views_total));
}