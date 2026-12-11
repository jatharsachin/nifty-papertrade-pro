import { apiFetch } from "./api.js";

const SPOT_SYMBOL = "NSE:NIFTY50-INDEX";

export class ChartController {
  constructor() {
    this.container = document.getElementById("tv-chart-container");
    this.symbolLabel = document.getElementById("chart-symbol-label");
    this.ltpLabel = document.getElementById("chart-ltp-label");
    this.activeSymbol = SPOT_SYMBOL;
    this.resolution = "1";
    this.chart = null;
    this.series = null;
    this.lastBar = null;
    this.collapsed = false;
  }

  init() {
    if (!this.container || typeof window.LightweightCharts === "undefined") return;
    this.chart = window.LightweightCharts.createChart(this.container, {
      layout: {
        background: { color: "#070a0f" },
        textColor: "#8b9bb4",
      },
      grid: {
        vertLines: { color: "#121824" },
        horzLines: { color: "#121824" },
      },
      crosshair: { mode: 1 },
      rightPriceScale: { borderColor: "#1e2736" },
      timeScale: {
        borderColor: "#1e2736",
        timeVisible: true,
        secondsVisible: false,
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

    document.getElementById("btn-chart-spot")?.addEventListener("click", () => {
      this.loadSymbol(SPOT_SYMBOL);
    });

    document.getElementById("btn-toggle-chart")?.addEventListener("click", (e) => {
      this.collapsed = !this.collapsed;
      this.container.classList.toggle("hidden", this.collapsed);
      e.target.textContent = this.collapsed ? "Expand" : "Collapse";
      if (!this.collapsed) {
        requestAnimationFrame(() => this.chart?.timeScale().fitContent());
      }
    });

    document.getElementById("tf-group")?.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-tf]");
      if (!btn) return;
      this.resolution = btn.dataset.tf;
      document.querySelectorAll(".tf-btn").forEach((b) => {
        b.className = b === btn
          ? "tf-btn px-2 py-0.5 rounded text-[11px] font-semibold bg-blue-600 text-white"
          : "tf-btn px-2 py-0.5 rounded text-[11px] font-semibold text-slate-400 hover:text-white";
      });
      this.loadSymbol(this.activeSymbol);
    });

    this.loadSymbol(SPOT_SYMBOL);
  }

  async loadSymbol(symbol) {
    this.activeSymbol = symbol;
    if (this.symbolLabel) this.symbolLabel.textContent = symbol;
    try {
      const data = await apiFetch(
        `/api/market/candles?symbol=${encodeURIComponent(symbol)}&resolution=${encodeURIComponent(this.resolution)}`
      );
      if (this.series && Array.isArray(data.candles)) {
        this.series.setData(data.candles);
        this.lastBar = data.candles.length > 0 ? { ...data.candles[data.candles.length - 1] } : null;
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
        if (row.CE?.symbol === this.activeSymbol) {
          ltp = row.CE.ltp;
          break;
        }
        if (row.PE?.symbol === this.activeSymbol) {
          ltp = row.PE.ltp;
          break;
        }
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
        this.series.update(this.lastBar);
      }
    }
  }
}
