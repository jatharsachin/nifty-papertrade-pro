import { apiFetch } from "./api.js";

const SPOT_SYMBOL = "NSE:NIFTY50-INDEX";

export class ChartController {
  constructor() {
    this.container = document.getElementById("tv-chart-container");
    this.symbolLabel = document.getElementById("chart-symbol-label");
    this.ltpLabel = document.getElementById("chart-ltp-label");
    this.countdownLabel = document.getElementById("chart-countdown");
    this.activeSymbol = SPOT_SYMBOL;
    this.resolution = "1";
    this.chart = null;
    this.series = null;
    this.candles = [];
    this.lastBar = null;

    // Drawing & Indicator state
    this.drawMode = null; // null | "hline" | "trend"
    this.trendStart = null;
    this.priceLines = [];
    this.trendSeriesList = [];
    this.emaSeries = null;
    this.emaEnabled = false;
  }

  init() {
    if (!this.container || typeof window.LightweightCharts === "undefined") return;
    this.chart = window.LightweightCharts.createChart(this.container, {
      layout: {
        background: { color: "#0b111c" },
        textColor: "#94a3b8",
      },
      grid: {
        vertLines: { color: "rgba(148,163,184,0.06)" },
        horzLines: { color: "rgba(148,163,184,0.06)" },
      },
      crosshair: { mode: 0 },
      rightPriceScale: { borderColor: "rgba(148,163,184,0.16)" },
      timeScale: {
        borderColor: "rgba(148,163,184,0.16)",
        timeVisible: true,
        secondsVisible: true,
      },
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
        this.chart.applyOptions({
          width: this.container.clientWidth,
          height: this.container.clientHeight,
        });
      }
    }).observe(this.container);

    // Chart click handler for H-Line & 2-point Trendline drawings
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
        this.setDrawMode(null);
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
          this.setDrawMode(null);
        }
      }
    });

    this._bindToolbar();
    this.loadSymbol(SPOT_SYMBOL);
    setInterval(() => this._updateCountdown(), 1000);
  }

  _bindToolbar() {
    document.getElementById("btn-chart-spot")?.addEventListener("click", () => {
      this.loadSymbol(SPOT_SYMBOL);
    });

    document.getElementById("tf-group")?.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-tf]");
      if (!btn) return;
      this.resolution = btn.dataset.tf;
      document.querySelectorAll(".tf-btn").forEach((b) => {
        b.className = b === btn
          ? "tf-btn px-2.5 py-1 rounded-md text-xs font-semibold bg-blue-600 text-white"
          : "tf-btn px-2.5 py-1 rounded-md text-xs font-semibold text-slate-400 hover:text-white";
      });
      this.loadSymbol(this.activeSymbol);
    });

    document.getElementById("btn-draw-hline")?.addEventListener("click", () => {
      this.setDrawMode(this.drawMode === "hline" ? null : "hline");
    });
    document.getElementById("btn-draw-trend")?.addEventListener("click", () => {
      this.trendStart = null;
      this.setDrawMode(this.drawMode === "trend" ? null : "trend");
    });
    document.getElementById("btn-toggle-ema")?.addEventListener("click", (e) => {
      this.emaEnabled = !this.emaEnabled;
      e.target.classList.toggle("bg-amber-500/20", this.emaEnabled);
      e.target.classList.toggle("text-amber-300", this.emaEnabled);
      this._renderEma();
    });
    document.getElementById("btn-clear-drawings")?.addEventListener("click", () => {
      this.clearDrawings();
    });
  }

  setDrawMode(mode) {
    this.drawMode = mode;
    const hBtn = document.getElementById("btn-draw-hline");
    const tBtn = document.getElementById("btn-draw-trend");
    hBtn?.classList.toggle("bg-blue-600", mode === "hline");
    hBtn?.classList.toggle("text-white", mode === "hline");
    tBtn?.classList.toggle("bg-blue-600", mode === "trend");
    tBtn?.classList.toggle("text-white", mode === "trend");
    if (this.container) {
      this.container.style.cursor = mode ? "crosshair" : "default";
    }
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
    this.setDrawMode(null);
  }

  _renderEma() {
    if (this.emaSeries) {
      try { this.chart?.removeSeries(this.emaSeries); } catch {}
      this.emaSeries = null;
    }
    if (!this.emaEnabled || this.candles.length < 5) return;
    const period = 20;
    const k = 2 / (period + 1);
    let ema = this.candles[0].close;
    const emaData = this.candles.map((c, idx) => {
      ema = idx === 0 ? c.close : c.close * k + ema * (1 - k);
      return { time: c.time, value: Number(ema.toFixed(2)) };
    });
    this.emaSeries = this.chart.addLineSeries({
      color: "#f59e0b",
      lineWidth: 1.5,
      priceLineVisible: false,
      lastValueVisible: true,
    });
    this.emaSeries.setData(emaData);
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

  async loadSymbol(symbol) {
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
        this._renderEma();
        this.chart?.timeScale().fitContent();
      }
    } catch {
      // Ignore if Fyers not connected yet
    }
  }

  onSnapshot(snap) {
    if (!this.series || !snap) return;
    let ltp = null;
    if (this.activeSymbol === SPOT_SYMBOL && snap.spot) {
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
