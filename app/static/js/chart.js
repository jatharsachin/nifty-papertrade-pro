import { apiFetch, loadPrefs, savePref } from "./api.js";

export const SPOT_SYMBOL = "NSE:NIFTY50-INDEX";

export class ChartInstance {
  constructor({ containerId, symbolLabelId, ltpLabelId, countdownId, defaultSymbol, onDrawUsed }) {
    this.container = document.getElementById(containerId);
    this.symbolLabel = document.getElementById(symbolLabelId);
    this.ltpLabel = document.getElementById(ltpLabelId);
    this.countdownLabel = document.getElementById(countdownId);
    this.activeSymbol = defaultSymbol || SPOT_SYMBOL;
    this.onDrawUsed = onDrawUsed;
    this.resolution = "1";
    this.chart = null;
    this.series = null;
    this.candles = [];
    this.lastBar = null;
    this.drawMode = null;
    this.trendStart = null;
    this.priceLines = [];
    this.trendSeriesList = [];
    this.emaSeries = null;
    this.emaEnabled = false;
  }

  init() {
    if (!this.container || typeof window.LightweightCharts === "undefined") return;
    this.chart = window.LightweightCharts.createChart(this.container, {
      layout: { background: { color: "#0b111c" }, textColor: "#94a3b8" },
      grid: {
        vertLines: { color: "rgba(148,163,184,0.06)" },
        horzLines: { color: "rgba(148,163,184,0.06)" },
      },
      crosshair: { mode: 0 },
      rightPriceScale: { borderColor: "rgba(148,163,184,0.16)" },
      timeScale: { borderColor: "rgba(148,163,184,0.16)", timeVisible: true, secondsVisible: true },
    });

    this.series = this.chart.addCandlestickSeries({
      upColor: "#10b981",
      downColor: "#ef4444",
      borderVisible: false,
      wickUpColor: "#10b981",
      wickDownColor: "#ef4444",
    });

    new ResizeObserver(() => {
      if (this.chart && this.container.clientWidth > 0 && this.container.clientHeight > 0) {
        this.chart.applyOptions({ width: this.container.clientWidth, height: this.container.clientHeight });
      }
    }).observe(this.container);

    this.chart.subscribeClick((param) => {
      if (!this.drawMode || !param.point || !param.time) return;
      const price = this.series.coordinateToPrice(param.point.y);
      if (price == null || !Number.isFinite(price)) return;

      if (this.drawMode === "hline") {
        const line = this.series.createPriceLine({
          price: Number(price.toFixed(2)),
          color: "#3b82f6",
          lineWidth: 1.5,
          lineStyle: 2,
          axisLabelVisible: true,
          title: "S/R",
        });
        this.priceLines.push(line);
        this.onDrawUsed?.();
      } else if (this.drawMode === "trend") {
        if (!this.trendStart) {
          this.trendStart = { time: param.time, value: Number(price.toFixed(2)) };
        } else {
          const endPt = { time: param.time, value: Number(price.toFixed(2)) };
          const pts = [this.trendStart, endPt].sort((a, b) => a.time - b.time);
          if (pts[0].time !== pts[1].time) {
            const ts = this.chart.addLineSeries({
              color: "#f59e0b",
              lineWidth: 2,
              priceLineVisible: false,
              lastValueVisible: false,
            });
            ts.setData(pts);
            this.trendSeriesList.push(ts);
          }
          this.trendStart = null;
          this.onDrawUsed?.();
        }
      }
    });

    this.loadSymbol(this.activeSymbol);
  }

  setDrawMode(mode) {
    this.drawMode = mode;
    if (!mode) this.trendStart = null;
    if (this.container) this.container.style.cursor = mode ? "crosshair" : "default";
  }

  toggleEma(enabled) {
    this.emaEnabled = enabled;
    if (this.emaSeries) {
      try { this.chart?.removeSeries(this.emaSeries); } catch {}
      this.emaSeries = null;
    }
    if (this.ema21Series) {
      try { this.chart?.removeSeries(this.ema21Series); } catch {}
      this.ema21Series = null;
    }
    if (!this.emaEnabled || this.candles.length < 5) return;

    const calcEma = (period) => {
      const k = 2 / (period + 1);
      let ema = this.candles[0].close;
      return this.candles.map((c, idx) => {
        ema = idx === 0 ? c.close : c.close * k + ema * (1 - k);
        return { time: c.time, value: Number(ema.toFixed(2)) };
      });
    };

    this.emaSeries = this.chart.addLineSeries({
      color: "#3b82f6",
      lineWidth: 1.5,
      priceLineVisible: false,
      lastValueVisible: false,
    });
    this.emaSeries.setData(calcEma(9));

    this.ema21Series = this.chart.addLineSeries({
      color: "#ec4899",
      lineWidth: 1.5,
      priceLineVisible: false,
      lastValueVisible: false,
    });
    this.ema21Series.setData(calcEma(21));
  }

  clearDrawings() {
    for (const pl of this.priceLines) {
      try { this.series?.removePriceLine(pl); } catch {}
    }
    this.priceLines = [];
    for (const ts of this.trendSeriesList) {
      try { this.chart?.removeSeries(ts); } catch {}
    }
    this.trendSeriesList = [];
    this.trendStart = null;
  }

  async loadSymbol(symbol, resolution) {
    if (resolution) this.resolution = resolution;
    this.activeSymbol = symbol;
    if (this.symbolLabel) this.symbolLabel.textContent = symbol;
    try {
      const data = await apiFetch(
        `/api/market/candles?symbol=${encodeURIComponent(symbol)}&resolution=${encodeURIComponent(this.resolution)}`
      );
      if (this.series && Array.isArray(data.candles)) {
        this.candles = data.candles;
        this.series.setData(this.candles);
        this.lastBar = this.candles.length > 0 ? { ...this.candles[this.candles.length - 1] } : null;
        this.toggleEma(this.emaEnabled);
        this.chart?.timeScale().fitContent();
      }
    } catch {}
  }

  onSnapshot(snap, spotSym = SPOT_SYMBOL) {
    if (!this.series || !snap) return;
    let ltp = null;
    if ((this.activeSymbol === SPOT_SYMBOL || this.activeSymbol === spotSym) && snap.spot) {
      ltp = snap.spot.ltp;
    } else if (Array.isArray(snap.chain)) {
      for (const row of snap.chain) {
        if (row.CE?.symbol === this.activeSymbol) { ltp = row.CE.ltp; break; }
        if (row.PE?.symbol === this.activeSymbol) { ltp = row.PE.ltp; break; }
      }
    }
    if (ltp != null && ltp > 0) {
      const px = Number(ltp);
      if (this.ltpLabel) this.ltpLabel.textContent = px.toFixed(2);
      const barSec = Number(this.resolution || 1) * 60;
      const nowSec = Math.floor(Date.now() / 1000);
      const bucket = nowSec - (nowSec % barSec);

      if (this.lastBar && bucket === this.lastBar.time) {
        this.lastBar = {
          time: bucket,
          open: this.lastBar.open,
          high: Math.max(this.lastBar.high, px),
          low: Math.min(this.lastBar.low, px),
          close: px,
        };
        this.series.update(this.lastBar);
      } else if (!this.lastBar || bucket > this.lastBar.time) {
        const openPx = this.lastBar ? this.lastBar.close : px;
        this.lastBar = {
          time: bucket,
          open: openPx,
          high: Math.max(openPx, px),
          low: Math.min(openPx, px),
          close: px,
        };
        this.candles.push(this.lastBar);
        this.series.update(this.lastBar);
      }
    }
  }
}

export class ChartController {
  constructor() {
    const prefs = loadPrefs();
    this.resolution = prefs.resolution || "1";
    this.drawMode = null;
    this.emaEnabled = Boolean(prefs.emaEnabled);
    this.layoutMode = prefs.layoutMode || "3x"; // "1x" | "2x" | "3x"

    const resetDraw = () => this.setDrawMode(null);
    this.primary = new ChartInstance({
      containerId: "tv-chart-1",
      symbolLabelId: "chart1-symbol",
      ltpLabelId: "chart1-ltp",
      defaultSymbol: prefs.chart1Symbol || SPOT_SYMBOL,
      onDrawUsed: resetDraw,
    });
    this.secondary = new ChartInstance({
      containerId: "tv-chart-2",
      symbolLabelId: "chart2-symbol",
      ltpLabelId: "chart2-ltp",
      defaultSymbol: prefs.chart2Symbol || SPOT_SYMBOL,
      onDrawUsed: resetDraw,
    });
    this.tertiary = new ChartInstance({
      containerId: "tv-chart-3",
      symbolLabelId: "chart3-symbol",
      ltpLabelId: "chart3-ltp",
      defaultSymbol: prefs.chart3Symbol || SPOT_SYMBOL,
      onDrawUsed: resetDraw,
    });
    this.countdownLabel = document.getElementById("chart-countdown");
  }

  get activeSymbol() {
    return this.primary.activeSymbol;
  }

  get chart() {
    return this.primary.chart;
  }

  init() {
    this.primary.resolution = this.resolution;
    this.secondary.resolution = this.resolution;
    this.tertiary.resolution = this.resolution;
    this.primary.emaEnabled = this.emaEnabled;
    this.secondary.emaEnabled = this.emaEnabled;
    this.tertiary.emaEnabled = this.emaEnabled;
    this.primary.init();
    this.secondary.init();
    this.tertiary.init();
    this._bindToolbar();
    document.querySelectorAll(".tf-btn").forEach((b) => {
      b.className = b.dataset.tf === this.resolution
        ? "tf-btn px-2.5 py-1 rounded-md text-xs font-semibold bg-blue-600 text-white"
        : "tf-btn px-2.5 py-1 rounded-md text-xs font-semibold text-slate-400 hover:text-white";
    });
    const emaBtn = document.getElementById("tool-ema");
    if (emaBtn && this.emaEnabled) {
      emaBtn.classList.add("bg-amber-500/20", "text-amber-300");
    }
    this.setLayoutMode(this.layoutMode);
    setInterval(() => this._updateCountdown(), 1000);
  }

  _bindToolbar() {
    document.getElementById("btn-chart-spot")?.addEventListener("click", () => {
      this.primary.loadSymbol(SPOT_SYMBOL, this.resolution);
      const sel = document.getElementById("chart-symbol-select");
      if (sel) sel.value = SPOT_SYMBOL;
    });

    document.getElementById("chart-symbol-select")?.addEventListener("change", (e) => {
      this.loadSymbol(e.target.value);
    });

    document.getElementById("tf-group")?.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-tf]");
      if (!btn) return;
      this.resolution = btn.dataset.tf;
      savePref("resolution", this.resolution);
      document.querySelectorAll(".tf-btn").forEach((b) => {
        b.className = b === btn
          ? "tf-btn px-2.5 py-1 rounded-md text-xs font-semibold bg-blue-600 text-white"
          : "tf-btn px-2.5 py-1 rounded-md text-xs font-semibold text-slate-400 hover:text-white";
      });
      this.primary.loadSymbol(this.primary.activeSymbol, this.resolution);
      if (this.layoutMode !== "1x") this.secondary.loadSymbol(this.secondary.activeSymbol, this.resolution);
      if (this.layoutMode === "3x") this.tertiary.loadSymbol(this.tertiary.activeSymbol, this.resolution);
    });

    document.getElementById("btn-layout-1x")?.addEventListener("click", () => this.setLayoutMode("1x"));
    document.getElementById("btn-layout-2x")?.addEventListener("click", () => this.setLayoutMode("2x"));
    document.getElementById("btn-layout-3x")?.addEventListener("click", () => this.setLayoutMode("3x"));

    document.getElementById("tool-cursor")?.addEventListener("click", () => this.setDrawMode(null));
    document.getElementById("tool-hline")?.addEventListener("click", () => {
      this.setDrawMode(this.drawMode === "hline" ? null : "hline");
    });
    document.getElementById("tool-trend")?.addEventListener("click", () => {
      this.setDrawMode(this.drawMode === "trend" ? null : "trend");
    });
    document.getElementById("tool-ema")?.addEventListener("click", (e) => {
      this.emaEnabled = !this.emaEnabled;
      savePref("emaEnabled", this.emaEnabled);
      e.currentTarget.classList.toggle("bg-amber-500/20", this.emaEnabled);
      e.currentTarget.classList.toggle("text-amber-300", this.emaEnabled);
      this.primary.toggleEma(this.emaEnabled);
      this.secondary.toggleEma(this.emaEnabled);
      this.tertiary.toggleEma(this.emaEnabled);
    });
    document.getElementById("tool-clear")?.addEventListener("click", () => {
      this.primary.clearDrawings();
      this.secondary.clearDrawings();
      this.tertiary.clearDrawings();
      this.setDrawMode(null);
    });
  }

  setLayoutMode(mode) {
    this.layoutMode = mode;
    savePref("layoutMode", mode);
    const rightCol = document.getElementById("charts-right-col");
    const leftCol = document.getElementById("charts-left-col");
    const pane2 = document.getElementById("chart-pane-2");
    const pane3 = document.getElementById("chart-pane-3");
    const grid = document.getElementById("charts-grid");
    const c1 = document.getElementById("tv-chart-1");
    const c2 = document.getElementById("tv-chart-2");
    const c3 = document.getElementById("tv-chart-3");

    rightCol?.classList.toggle("hidden", mode === "1x");
    pane2?.classList.toggle("hidden", mode === "1x");
    pane3?.classList.toggle("hidden", mode !== "3x");

    if (grid) {
      grid.className = mode === "1x"
        ? "flex-1 grid grid-cols-1"
        : "flex-1 grid grid-cols-1 lg:grid-cols-12 divide-y lg:divide-y-0 lg:divide-x divide-slate-800";
    }
    if (leftCol) {
      leftCol.className = mode === "1x" ? "flex flex-col" : "lg:col-span-7 flex flex-col";
    }
    if (c1) c1.style.height = mode === "3x" ? "508px" : "460px";
    if (c2) c2.style.height = mode === "3x" ? "238px" : "460px";
    if (c3) c3.style.height = "238px";

    const btns = {
      "1x": document.getElementById("btn-layout-1x"),
      "2x": document.getElementById("btn-layout-2x"),
      "3x": document.getElementById("btn-layout-3x"),
    };
    for (const [k, el] of Object.entries(btns)) {
      if (!el) continue;
      el.className = k === mode
        ? "px-2.5 py-1 rounded-md text-xs font-semibold bg-blue-600 text-white"
        : "px-2.5 py-1 rounded-md text-xs font-semibold text-slate-400 hover:text-white";
    }

    if (mode !== "1x") this.secondary.loadSymbol(this.secondary.activeSymbol, this.resolution);
    if (mode === "3x") this.tertiary.loadSymbol(this.tertiary.activeSymbol, this.resolution);

    requestAnimationFrame(() => {
      this.primary.chart?.timeScale().fitContent();
      if (mode !== "1x") this.secondary.chart?.timeScale().fitContent();
      if (mode === "3x") this.tertiary.chart?.timeScale().fitContent();
    });
  }

  setDrawMode(mode) {
    this.drawMode = mode;
    this.primary.setDrawMode(mode);
    this.secondary.setDrawMode(mode);
    this.tertiary.setDrawMode(mode);
    const map = { null: "tool-cursor", hline: "tool-hline", trend: "tool-trend" };
    ["tool-cursor", "tool-hline", "tool-trend"].forEach((id) => {
      const el = document.getElementById(id);
      if (!el) return;
      const active = map[String(mode)] === id;
      el.classList.toggle("bg-blue-600", active);
      el.classList.toggle("text-white", active);
      el.classList.toggle("text-slate-400", !active);
    });
  }

  _updateCountdown() {
    if (!this.countdownLabel) return;
    const barSec = Number(this.resolution || 1) * 60;
    const nowSec = Math.floor(Date.now() / 1000);
    const rem = barSec - (nowSec % barSec);
    const mins = String(Math.floor(rem / 60)).padStart(2, "0");
    const secs = String(rem % 60).padStart(2, "0");
    this.countdownLabel.textContent = `${mins}:${secs}`;
  }

  loadSymbol(symbol) {
    const sel = document.getElementById("chart-symbol-select");
    if (sel) sel.value = symbol;
    if (this.layoutMode !== "1x" && symbol !== SPOT_SYMBOL) {
      if (symbol.endsWith("PE") && this.layoutMode === "3x") {
        savePref("chart3Symbol", symbol);
        this.tertiary.loadSymbol(symbol, this.resolution);
      } else {
        savePref("chart2Symbol", symbol);
        this.secondary.loadSymbol(symbol, this.resolution);
      }
    } else {
      savePref("chart1Symbol", symbol);
      this.primary.loadSymbol(symbol, this.resolution);
    }
  }

  onSnapshot(snap, ceLeg = null, peLeg = null) {
    const spotSym = snap?.query_symbol || SPOT_SYMBOL;
    const sel = document.getElementById("chart-symbol-select");
    if (sel && snap?.connected && Array.isArray(snap.chain) && sel.options.length <= 1) {
      const opts = [`<option value="${spotSym}">${snap.underlying || "Spot"}</option>`];
      for (const r of snap.chain) {
        if (r.CE?.symbol) opts.push(`<option value="${r.CE.symbol}">${r.strike} CE</option>`);
        if (r.PE?.symbol) opts.push(`<option value="${r.PE.symbol}">${r.strike} PE</option>`);
      }
      sel.innerHTML = opts.join("");
      sel.value = this.layoutMode !== "1x" ? this.secondary.activeSymbol : this.primary.activeSymbol;
    }

    this.primary.onSnapshot(snap, spotSym);
    if (this.layoutMode !== "1x") {
      if (ceLeg?.symbol && this.secondary.activeSymbol === SPOT_SYMBOL) {
        this.secondary.loadSymbol(ceLeg.symbol, this.resolution);
      }
      this.secondary.onSnapshot(snap, spotSym);
    }
    if (this.layoutMode === "3x") {
      if (peLeg?.symbol && this.tertiary.activeSymbol === SPOT_SYMBOL) {
        this.tertiary.loadSymbol(peLeg.symbol, this.resolution);
      }
      this.tertiary.onSnapshot(snap, spotSym);
    }
  }
}
