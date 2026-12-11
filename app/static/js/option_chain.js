import { fmtOI } from "./api.js";

function fmtOIChg(val) {
  const n = Number(val || 0);
  if (n === 0) return '<span class="text-slate-500">0</span>';
  const sign = n > 0 ? "+" : "-";
  const abs = Math.abs(n);
  const str = abs >= 100000 ? `${(abs / 100000).toFixed(1)}L` : abs >= 1000 ? `${(abs / 1000).toFixed(0)}K` : String(abs);
  const cls = n > 0 ? "text-emerald-400" : "text-rose-400";
  return `<span class="${cls}">${sign}${str}</span>`;
}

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

  _computeMaxPain(rows) {
    if (!rows || rows.length === 0) return null;
    let bestStrike = rows[0].strike;
    let minPain = Infinity;
    for (const cand of rows) {
      const s = cand.strike;
      let pain = 0;
      for (const r of rows) {
        if (s > r.strike) pain += (s - r.strike) * (r.CE?.oi || 0);
        if (s < r.strike) pain += (r.strike - s) * (r.PE?.oi || 0);
      }
      if (pain < minPain) {
        minPain = pain;
        bestStrike = s;
      }
    }
    return bestStrike;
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

    // Update Sensibull Max Pain & ATM IV
    const maxPain = this._computeMaxPain(snap.chain);
    const mpEl = document.getElementById("oc-max-pain");
    if (mpEl && maxPain) mpEl.textContent = String(maxPain);

    const atmFull = snap.chain.find((r) => r.is_atm);
    const ivEl = document.getElementById("oc-atm-iv");
    if (ivEl && atmFull?.CE) ivEl.textContent = `${Number(atmFull.CE.iv || 0).toFixed(1)}%`;

    let rows = snap.chain;
    if (this.strikeRange < 50) {
      const atmIdx = rows.findIndex((r) => r.is_atm);
      if (atmIdx >= 0) {
        rows = rows.slice(
          Math.max(0, atmIdx - this.strikeRange),
          Math.min(rows.length, atmIdx + this.strikeRange + 1)
        );
      }
    }

    let maxCeOi = 1;
    let maxPeOi = 1;
    for (const r of rows) {
      maxCeOi = Math.max(maxCeOi, r.CE?.oi || 0);
      maxPeOi = Math.max(maxPeOi, r.PE?.oi || 0);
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

        const ceOiPct = Math.min(100, Math.round(((ce.oi || 0) / maxCeOi) * 100));
        const peOiPct = Math.min(100, Math.round(((pe.oi || 0) / maxPeOi) * 100));
        const ceResBadge = ce.oi === maxCeOi ? '<span class="ml-1 px-1 rounded bg-emerald-500/20 text-emerald-300 text-[9px] font-bold">R1</span>' : "";
        const peSupBadge = pe.oi === maxPeOi ? '<span class="mr-1 px-1 rounded bg-rose-500/20 text-rose-300 text-[9px] font-bold">S1</span>' : "";

        const strikeCell = row.is_atm
          ? `<div class="font-bold text-white">${row.strike}</div><div class="text-[9px] text-blue-300 font-semibold">SPOT ${Number(spot).toFixed(0)}</div>`
          : `<span class="font-bold text-slate-100">${row.strike}</span>`;

        return `
          <tr class="oc-row group ${atmCls}">
            <td class="text-left text-xs ${ceItm}">${fmtOIChg(ce.oi_change)}</td>
            <td class="text-left oi-cell text-slate-200 ${ceItm}">
              <div class="oi-bar-ce" style="width:${ceOiPct}%"></div>
              <span class="oi-val">${fmtOI(ce.oi)}${ceResBadge}</span>
            </td>
            <td class="greek-col text-slate-400 ${ceItm}" ${greekDisplay}>${Number(ce.iv || 0).toFixed(1)}%</td>
            <td class="greek-col text-slate-400 ${ceItm}" ${greekDisplay}>${Number(ce.delta || 0).toFixed(2)}</td>
            <td class="greek-col text-slate-400 ${ceItm}" ${greekDisplay}>${Number(ce.theta || 0).toFixed(1)}</td>
            <td class="${ceItm} ${ceFlash}">
              <div class="flex items-center justify-end gap-2">
                <div class="opacity-85 group-hover:opacity-100 flex items-center gap-1">
                  <button class="btn-micro bg-emerald-600 text-white" data-action="BUY" data-strike="${row.strike}" data-type="CE" data-symbol="${ce.symbol}" data-expiry="${ce.expiry}" data-ltp="${ce.ltp}">B</button>
                  <button class="btn-micro bg-rose-600 text-white" data-action="SELL" data-strike="${row.strike}" data-type="CE" data-symbol="${ce.symbol}" data-expiry="${ce.expiry}" data-ltp="${ce.ltp}">S</button>
                  <button class="btn-micro bg-slate-700 text-slate-200" data-action="CHART" data-symbol="${ce.symbol}" title="Open CE Chart">C</button>
                </div>
                <span class="font-bold text-white min-w-[52px]">${Number(ce.ltp || 0).toFixed(2)}</span>
              </div>
            </td>
            <td class="text-center bg-[#141c2c] border-x border-slate-800/80">${strikeCell}</td>
            <td class="text-left ${peItm} ${peFlash}">
              <div class="flex items-center justify-start gap-2">
                <span class="font-bold text-white min-w-[52px]">${Number(pe.ltp || 0).toFixed(2)}</span>
                <div class="opacity-85 group-hover:opacity-100 flex items-center gap-1">
                  <button class="btn-micro bg-emerald-600 text-white" data-action="BUY" data-strike="${row.strike}" data-type="PE" data-symbol="${pe.symbol}" data-expiry="${pe.expiry}" data-ltp="${pe.ltp}">B</button>
                  <button class="btn-micro bg-rose-600 text-white" data-action="SELL" data-strike="${row.strike}" data-type="PE" data-symbol="${pe.symbol}" data-expiry="${pe.expiry}" data-ltp="${pe.ltp}">S</button>
                  <button class="btn-micro bg-slate-700 text-slate-200" data-action="CHART" data-symbol="${pe.symbol}" title="Open PE Chart">C</button>
                </div>
              </div>
            </td>
            <td class="greek-col text-slate-400 ${peItm}" ${greekDisplay}>${Number(pe.theta || 0).toFixed(1)}</td>
            <td class="greek-col text-slate-400 ${peItm}" ${greekDisplay}>${Number(pe.delta || 0).toFixed(2)}</td>
            <td class="greek-col text-slate-400 ${peItm}" ${greekDisplay}>${Number(pe.iv || 0).toFixed(1)}%</td>
            <td class="oi-cell text-slate-200 ${peItm}">
              <div class="oi-bar-pe" style="width:${peOiPct}%"></div>
              <span class="oi-val">${peSupBadge}${fmtOI(pe.oi)}</span>
            </td>
            <td class="text-xs ${peItm}">${fmtOIChg(pe.oi_change)}</td>
          </tr>
        `;
      })
      .join("");

    this.tbody.innerHTML = html;
  }
}
