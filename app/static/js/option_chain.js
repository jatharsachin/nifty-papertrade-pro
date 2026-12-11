function fmtLakh(val) {
  return (Number(val || 0) / 100000).toFixed(1);
}

function fmtChgPct(oi, oich) {
  const cur = Number(oi || 0);
  const chg = Number(oich || 0);
  const prev = cur - chg;
  if (prev <= 0 || chg === 0) return '<span class="text-slate-500">0%</span>';
  const pct = (chg / prev) * 100;
  const cls = pct >= 0 ? "text-emerald-400" : "text-rose-400";
  return `<span class="${cls}">${pct >= 0 ? "" : ""}${pct.toFixed(0)}%</span>`;
}

export class OptionChainController {
  constructor({ onSelectOrder, onSelectChart }) {
    this.tbody = document.getElementById("oc-tbody");
    this.onSelectOrder = onSelectOrder;
    this.onSelectChart = onSelectChart;
    this.strikeRange = 12;
    this.searchStrike = "";
    this.lastChain = null;
    this.prevPrices = new Map();

    document.getElementById("strike-range-select")?.addEventListener("change", (e) => {
      this.strikeRange = Number(e.target.value || 12);
      if (this.lastChain) this.render(this.lastChain);
    });

    document.getElementById("oc-search-strike")?.addEventListener("input", (e) => {
      this.searchStrike = e.target.value.trim();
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

  _daysToExpiry(expStr) {
    if (!expStr) return "--";
    const parts = expStr.split("-");
    let dt;
    if (parts.length === 3 && parts[0].length === 2) {
      dt = new Date(`${parts[2]}-${parts[1]}-${parts[0]}`);
    } else {
      dt = new Date(expStr);
    }
    if (isNaN(dt.getTime())) return "--";
    const diff = Math.ceil((dt.getTime() - Date.now()) / (1000 * 60 * 60 * 24));
    return Math.max(0, diff);
  }

  render(snap) {
    if (!this.tbody || !snap) return;
    if (!snap.connected || !Array.isArray(snap.chain) || snap.chain.length === 0) {
      this.tbody.innerHTML = "";
      return;
    }

    this.lastChain = snap;
    const spot = snap.spot?.ltp || 0;

    // Top Sensibull metrics bar
    const maxPain = this._computeMaxPain(snap.chain);
    const mpEl = document.getElementById("oc-max-pain");
    if (mpEl && maxPain) mpEl.textContent = String(maxPain);

    const atmFull = snap.chain.find((r) => r.is_atm);
    const ivEl = document.getElementById("oc-atm-iv");
    if (ivEl && atmFull?.CE) ivEl.textContent = Number(atmFull.CE.iv || 0).toFixed(2);

    const pcrEl = document.getElementById("oc-pcr");
    if (pcrEl && snap.pcr != null) pcrEl.textContent = String(snap.pcr);

    const lotEl = document.getElementById("oc-lot-size");
    if (lotEl && snap.lot_size) lotEl.textContent = String(snap.lot_size);

    const dteEl = document.getElementById("oc-dte");
    if (dteEl) dteEl.textContent = String(this._daysToExpiry(snap.expiry));

    let rows = snap.chain;
    if (this.searchStrike) {
      rows = rows.filter((r) => String(r.strike).includes(this.searchStrike));
    } else if (this.strikeRange < 50) {
      const atmIdx = rows.findIndex((r) => r.is_atm);
      if (atmIdx >= 0) {
        rows = rows.slice(
          Math.max(0, atmIdx - this.strikeRange),
          Math.min(rows.length, atmIdx + this.strikeRange + 1)
        );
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

        const strikePill = row.is_atm
          ? `<span class="px-2 py-0.5 rounded bg-[#334e68] text-white font-bold">${row.strike}</span>`
          : `<span class="px-2 py-0.5 rounded bg-[#1d2432] text-slate-200 font-semibold">${row.strike}</span>`;

        return `
          <tr class="oc-row group ${atmCls}">
            <td class="text-center text-slate-300 ${ceItm}">${Number(ce.delta || 0).toFixed(2)}</td>
            <td class="text-right text-slate-300 ${ceItm}">${fmtLakh(ce.oi_change)}</td>
            <td class="text-right ${ceItm}">${fmtChgPct(ce.oi, ce.oi_change)}</td>
            <td class="text-right text-slate-200 font-medium ${ceItm}">${fmtLakh(ce.oi)}</td>
            <td class="${ceItm}">
              <div class="oi-bar-wrap-ce ml-auto"><div class="oi-bar-pill-ce" style="width:${ceOiPct}%"></div></div>
            </td>
            <td class="${ceItm} ${ceFlash}">
              <div class="flex items-center justify-end gap-1.5">
                <div class="hidden group-hover:flex items-center gap-0.5">
                  <button class="btn-micro bg-emerald-600 text-white !py-0 !px-1.5" data-action="BUY" data-strike="${row.strike}" data-type="CE" data-symbol="${ce.symbol}" data-expiry="${ce.expiry}" data-ltp="${ce.ltp}">B</button>
                  <button class="btn-micro bg-rose-600 text-white !py-0 !px-1.5" data-action="SELL" data-strike="${row.strike}" data-type="CE" data-symbol="${ce.symbol}" data-expiry="${ce.expiry}" data-ltp="${ce.ltp}">S</button>
                  <button class="btn-micro bg-slate-700 text-slate-200 !py-0 !px-1.5" data-action="CHART" data-symbol="${ce.symbol}">C</button>
                </div>
                <span class="font-semibold text-white">${Number(ce.ltp || 0).toFixed(2)}</span>
              </div>
            </td>
            <td class="text-center bg-[#141a26] border-x border-slate-800/80">${strikePill}</td>
            <td class="text-left ${peItm} ${peFlash}">
              <div class="flex items-center justify-start gap-1.5">
                <span class="font-semibold text-white">${Number(pe.ltp || 0).toFixed(2)}</span>
                <div class="hidden group-hover:flex items-center gap-0.5">
                  <button class="btn-micro bg-emerald-600 text-white !py-0 !px-1.5" data-action="BUY" data-strike="${row.strike}" data-type="PE" data-symbol="${pe.symbol}" data-expiry="${pe.expiry}" data-ltp="${pe.ltp}">B</button>
                  <button class="btn-micro bg-rose-600 text-white !py-0 !px-1.5" data-action="SELL" data-strike="${row.strike}" data-type="PE" data-symbol="${pe.symbol}" data-expiry="${pe.expiry}" data-ltp="${pe.ltp}">S</button>
                  <button class="btn-micro bg-slate-700 text-slate-200 !py-0 !px-1.5" data-action="CHART" data-symbol="${pe.symbol}">C</button>
                </div>
              </div>
            </td>
            <td class="${peItm}">
              <div class="oi-bar-wrap-pe"><div class="oi-bar-pill-pe" style="width:${peOiPct}%"></div></div>
            </td>
            <td class="text-right text-slate-200 font-medium ${peItm}">${fmtLakh(pe.oi)}</td>
            <td class="text-right ${peItm}">${fmtChgPct(pe.oi, pe.oi_change)}</td>
            <td class="text-right text-slate-300 ${peItm}">${fmtLakh(pe.oi_change)}</td>
            <td class="text-center text-slate-300 ${peItm}">${Number(pe.delta || 0).toFixed(2)}</td>
          </tr>
        `;
      })
      .join("");

    this.tbody.innerHTML = html;
  }
}
