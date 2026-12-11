import { fmtOI } from "./api.js";

export class OptionChainController {
  constructor({ onSelectOrder, onSelectChart }) {
    this.tbody = document.getElementById("oc-tbody");
    this.onSelectOrder = onSelectOrder;
    this.onSelectChart = onSelectChart;
    this.showGreeks = true;
    this.strikeRange = 10;
    this.lastChain = null;
    this.prevPrices = new Map();

    document.getElementById("toggle-greeks")?.addEventListener("change", (e) => {
      this.showGreeks = e.target.checked;
      document.querySelectorAll(".greek-col").forEach((el) => {
        el.style.display = this.showGreeks ? "" : "none";
      });
      if (this.lastChain) this.render(this.lastChain);
    });

    document.getElementById("strike-range-select")?.addEventListener("change", (e) => {
      this.strikeRange = Number(e.target.value || 10);
      if (this.lastChain) this.render(this.lastChain);
    });

    this.tbody?.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-action]");
      if (!btn) return;
      const action = btn.dataset.action;
      const strike = Number(btn.dataset.strike);
      const optType = btn.dataset.type;
      const symbol = btn.dataset.symbol;
      const expiry = btn.dataset.expiry;
      const ltp = Number(btn.dataset.ltp);

      if (action === "BUY" || action === "SELL") {
        this.onSelectOrder({ strike, option_type: optType, expiry, symbol, side: action, ltp });
      } else if (action === "CHART") {
        this.onSelectChart(symbol);
      }
    });
  }

  render(snap) {
    if (!this.tbody || !snap) return;
    if (!snap.connected || !Array.isArray(snap.chain) || snap.chain.length === 0) {
      this.tbody.innerHTML = "";
      return;
    }

    this.lastChain = snap;
    const spot = snap.spot?.ltp || 0;
    const greekDisplay = this.showGreeks ? "" : 'style="display:none"';

    let rows = snap.chain;
    if (this.strikeRange < 50) {
      const atmIdx = rows.findIndex((r) => r.is_atm);
      if (atmIdx >= 0) {
        const start = Math.max(0, atmIdx - this.strikeRange);
        const end = Math.min(rows.length, atmIdx + this.strikeRange + 1);
        rows = rows.slice(start, end);
      }
    }

    let maxOi = 1;
    for (const r of rows) {
      maxOi = Math.max(maxOi, r.CE?.oi || 0, r.PE?.oi || 0);
    }

    const html = rows
      .map((row) => {
        const ce = row.CE;
        const pe = row.PE;
        const atmCls = row.is_atm ? "oc-atm-row" : "";
        const ceItm = row.strike < spot ? "oc-itm-ce" : "";
        const peItm = row.strike > spot ? "oc-itm-pe" : "";

        const cePrev = this.prevPrices.get(ce.symbol);
        const pePrev = this.prevPrices.get(pe.symbol);
        const ceFlash = cePrev != null && ce.ltp !== cePrev ? (ce.ltp > cePrev ? "tick-up" : "tick-down") : "";
        const peFlash = pePrev != null && pe.ltp !== pePrev ? (pe.ltp > pePrev ? "tick-up" : "tick-down") : "";
        this.prevPrices.set(ce.symbol, ce.ltp);
        this.prevPrices.set(pe.symbol, pe.ltp);

        const ceOiPct = Math.min(100, Math.round(((ce.oi || 0) / maxOi) * 100));
        const peOiPct = Math.min(100, Math.round(((pe.oi || 0) / maxOi) * 100));

        return `
          <tr class="oc-row ${atmCls}">
            <td class="text-left oi-cell text-slate-300 ${ceItm}">
              <div class="oi-bar-ce" style="width:${ceOiPct}%"></div>
              <span class="oi-val">${fmtOI(ce.oi)}</span>
            </td>
            <td class="greek-col text-slate-400 ${ceItm}" ${greekDisplay}>${Number(ce.iv || 0).toFixed(1)}%</td>
            <td class="greek-col text-slate-400 ${ceItm}" ${greekDisplay}>${Number(ce.delta || 0).toFixed(2)}</td>
            <td class="greek-col text-slate-400 ${ceItm}" ${greekDisplay}>${Number(ce.theta || 0).toFixed(1)}</td>
            <td class="font-bold text-white ${ceItm} ${ceFlash}">${Number(ce.ltp || 0).toFixed(2)}</td>
            <td class="text-center ${ceItm}">
              <button class="btn-micro bg-emerald-600/85 text-white" data-action="BUY" data-strike="${row.strike}" data-type="CE" data-symbol="${ce.symbol}" data-expiry="${ce.expiry}" data-ltp="${ce.ltp}">B</button>
              <button class="btn-micro bg-red-600/85 text-white" data-action="SELL" data-strike="${row.strike}" data-type="CE" data-symbol="${ce.symbol}" data-expiry="${ce.expiry}" data-ltp="${ce.ltp}">S</button>
              <button class="btn-micro bg-[#1c2536] text-slate-300" data-action="CHART" data-symbol="${ce.symbol}" title="Open CE Chart">C</button>
            </td>
            <td class="text-center font-bold bg-[#151c2a] text-white">${row.strike}</td>
            <td class="text-center ${peItm}">
              <button class="btn-micro bg-emerald-600/85 text-white" data-action="BUY" data-strike="${row.strike}" data-type="PE" data-symbol="${pe.symbol}" data-expiry="${pe.expiry}" data-ltp="${pe.ltp}">B</button>
              <button class="btn-micro bg-red-600/85 text-white" data-action="SELL" data-strike="${row.strike}" data-type="PE" data-symbol="${pe.symbol}" data-expiry="${pe.expiry}" data-ltp="${pe.ltp}">S</button>
              <button class="btn-micro bg-[#1c2536] text-slate-300" data-action="CHART" data-symbol="${pe.symbol}" title="Open PE Chart">C</button>
            </td>
            <td class="font-bold text-white ${peItm} ${peFlash}">${Number(pe.ltp || 0).toFixed(2)}</td>
            <td class="greek-col text-slate-400 ${peItm}" ${greekDisplay}>${Number(pe.theta || 0).toFixed(1)}</td>
            <td class="greek-col text-slate-400 ${peItm}" ${greekDisplay}>${Number(pe.delta || 0).toFixed(2)}</td>
            <td class="greek-col text-slate-400 ${peItm}" ${greekDisplay}>${Number(pe.iv || 0).toFixed(1)}%</td>
            <td class="oi-cell text-slate-300 ${peItm}">
              <div class="oi-bar-pe" style="width:${peOiPct}%"></div>
              <span class="oi-val">${fmtOI(pe.oi)}</span>
            </td>
          </tr>
        `;
      })
      .join("");

    this.tbody.innerHTML = html;
  }
}
