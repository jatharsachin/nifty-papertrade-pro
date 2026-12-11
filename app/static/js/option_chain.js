import { loadPrefs, savePref } from "./api.js";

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
  return `<span class="${cls}">${pct.toFixed(0)}%</span>`;
}

export class OptionChainController {
  constructor({ onSelectOrder, onSelectChart }) {
    this.tbody = document.getElementById("oc-tbody");
    this.onSelectOrder = onSelectOrder;
    this.onSelectChart = onSelectChart;
    const prefs = loadPrefs();
    this.strikeRange = Number(prefs.strikeRange || 12);
    const rangeSel = document.getElementById("strike-range-select");
    if (rangeSel) rangeSel.value = String(this.strikeRange);
    this.searchStrike = "";
    this.lastChain = null;
    this._renderedKey = "";

    rangeSel?.addEventListener("change", (e) => {
      this.strikeRange = Number(e.target.value || 12);
      savePref("strikeRange", this.strikeRange);
      this._renderedKey = "";
      if (this.lastChain) this.render(this.lastChain);
    });

    document.getElementById("oc-search-strike")?.addEventListener("input", (e) => {
      this.searchStrike = e.target.value.trim();
      this._renderedKey = "";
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

    this._initColumnResizers();
  }

  _initColumnResizers() {
    const headerRow = document.getElementById("oc-col-headers");
    const table = document.getElementById("oc-table");
    if (!headerRow || !table) return;

    const prefs = loadPrefs();
    const savedWidths = prefs.ocColWidths || {};
    headerRow.querySelectorAll("th[data-col]").forEach((th) => {
      const col = th.dataset.col;
      if (savedWidths[col]) {
        th.style.width = `${savedWidths[col]}px`;
        th.style.minWidth = `${savedWidths[col]}px`;
      }
      const handle = th.querySelector(".col-resizer");
      if (!handle) return;

      handle.addEventListener("mousedown", (e) => {
        e.preventDefault();
        table.style.tableLayout = "fixed";
        const startX = e.pageX;
        const startW = th.getBoundingClientRect().width;
        handle.classList.add("active");

        const onMove = (ev) => {
          const newW = Math.max(48, Math.round(startW + (ev.pageX - startX)));
          th.style.width = `${newW}px`;
          th.style.minWidth = `${newW}px`;
        };
        const onUp = () => {
          handle.classList.remove("active");
          document.removeEventListener("mousemove", onMove);
          document.removeEventListener("mouseup", onUp);
          const curWidths = loadPrefs().ocColWidths || {};
          curWidths[col] = Math.round(th.getBoundingClientRect().width);
          savePref("ocColWidths", curWidths);
        };
        document.addEventListener("mousemove", onMove);
        document.addEventListener("mouseup", onUp);
      });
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
    const dt = (parts.length === 3 && parts[0].length === 2)
      ? new Date(`${parts[2]}-${parts[1]}-${parts[0]}`)
      : new Date(expStr);
    if (isNaN(dt.getTime())) return "--";
    return Math.max(0, Math.ceil((dt.getTime() - Date.now()) / (1000 * 60 * 60 * 24)));
  }

  render(snap) {
    if (!this.tbody || !snap) return;
    if (!snap.connected || !Array.isArray(snap.chain) || snap.chain.length === 0) {
      this.tbody.innerHTML = "";
      this._renderedKey = "";
      return;
    }

    this.lastChain = snap;
    const spot = snap.spot?.ltp || 0;

    const mpEl = document.getElementById("oc-max-pain");
    const maxPain = this._computeMaxPain(snap.chain);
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

    const key = `${snap.expiry}|${snap.atm_strike}|${rows.map((r) => r.strike).join(",")}`;
    if (key !== this._renderedKey) {
      this._renderedKey = key;
      this.tbody.innerHTML = rows
        .map((row) => {
          const ce = row.CE;
          const pe = row.PE;
          const atmCls = row.is_atm ? "oc-atm-row" : "";
          const ceItm = row.strike < spot ? "oc-itm-ce" : "";
          const peItm = row.strike > spot ? "oc-itm-pe" : "";
          const ceOiPct = Math.min(100, Math.round(((ce.oi || 0) / maxOi) * 100));
          const peOiPct = Math.min(100, Math.round(((pe.oi || 0) / maxOi) * 100));

          const strikePill = row.is_atm
            ? `<span class="px-2.5 py-0.5 rounded bg-[#334e68] text-white font-bold">${row.strike}</span>`
            : `<span class="px-2.5 py-0.5 rounded bg-[#1d2432] text-slate-200 font-semibold">${row.strike}</span>`;

          return `
            <tr class="oc-row group ${atmCls}" data-strike="${row.strike}">
              <td class="text-center text-slate-300 ${ceItm}" data-f="ce-delta">${Number(ce.delta || 0).toFixed(2)}</td>
              <td class="text-right text-slate-300 ${ceItm}" data-f="ce-oichg">${fmtLakh(ce.oi_change)}</td>
              <td class="text-right ${ceItm}" data-f="ce-oipct">${fmtChgPct(ce.oi, ce.oi_change)}</td>
              <td class="${ceItm}">
                <div class="flex items-center justify-end gap-2">
                  <span class="text-slate-200 font-medium" data-f="ce-oi">${fmtLakh(ce.oi)}</span>
                  <div class="oi-bar-wrap-ce"><div class="oi-bar-pill-ce" data-f="ce-bar" style="width:${ceOiPct}%"></div></div>
                </div>
              </td>
              <td class="${ceItm}">
                <div class="flex items-center justify-end gap-2">
                  <div class="flex items-center gap-0.5 opacity-0 group-hover:opacity-100 transition-opacity">
                    <button class="btn-micro bg-emerald-600 text-white !py-0 !px-1.5" data-action="BUY" data-strike="${row.strike}" data-type="CE" data-symbol="${ce.symbol}" data-expiry="${ce.expiry}" data-ltp="${ce.ltp}">B</button>
                    <button class="btn-micro bg-rose-600 text-white !py-0 !px-1.5" data-action="SELL" data-strike="${row.strike}" data-type="CE" data-symbol="${ce.symbol}" data-expiry="${ce.expiry}" data-ltp="${ce.ltp}">S</button>
                    <button class="btn-micro bg-slate-700 text-slate-200 !py-0.5 !px-1.5 flex items-center justify-center" data-action="CHART" data-symbol="${ce.symbol}" title="Open CE Chart"><svg class="w-3 h-3" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" d="M3 17l6-6 4 4 8-8"/></svg></button>
                  </div>
                  <span class="font-semibold text-white min-w-[54px] text-right" data-f="ce-ltp">${Number(ce.ltp || 0).toFixed(2)}</span>
                </div>
              </td>
              <td class="text-center bg-[#141a26] border-x border-slate-800/80">${strikePill}</td>
              <td class="text-left ${peItm}">
                <div class="flex items-center justify-start gap-2">
                  <span class="font-semibold text-white min-w-[54px]" data-f="pe-ltp">${Number(pe.ltp || 0).toFixed(2)}</span>
                  <div class="flex items-center gap-0.5 opacity-0 group-hover:opacity-100 transition-opacity">
                    <button class="btn-micro bg-emerald-600 text-white !py-0 !px-1.5" data-action="BUY" data-strike="${row.strike}" data-type="PE" data-symbol="${pe.symbol}" data-expiry="${pe.expiry}" data-ltp="${pe.ltp}">B</button>
                    <button class="btn-micro bg-rose-600 text-white !py-0 !px-1.5" data-action="SELL" data-strike="${row.strike}" data-type="PE" data-symbol="${pe.symbol}" data-expiry="${pe.expiry}" data-ltp="${pe.ltp}">S</button>
                    <button class="btn-micro bg-slate-700 text-slate-200 !py-0.5 !px-1.5 flex items-center justify-center" data-action="CHART" data-symbol="${pe.symbol}" title="Open PE Chart"><svg class="w-3 h-3" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" d="M3 17l6-6 4 4 8-8"/></svg></button>
                  </div>
                </div>
              </td>
              <td class="${peItm}">
                <div class="flex items-center justify-start gap-2">
                  <div class="oi-bar-wrap-pe"><div class="oi-bar-pill-pe" data-f="pe-bar" style="width:${peOiPct}%"></div></div>
                  <span class="text-slate-200 font-medium" data-f="pe-oi">${fmtLakh(pe.oi)}</span>
                </div>
              </td>
              <td class="text-right ${peItm}" data-f="pe-oipct">${fmtChgPct(pe.oi, pe.oi_change)}</td>
              <td class="text-right text-slate-300 ${peItm}" data-f="pe-oichg">${fmtLakh(pe.oi_change)}</td>
              <td class="text-center text-slate-300 ${peItm}" data-f="pe-delta">${Number(pe.delta || 0).toFixed(2)}</td>
            </tr>
          `;
        })
        .join("");
      return;
    }

    for (const row of rows) {
      const tr = this.tbody.querySelector(`tr[data-strike="${row.strike}"]`);
      if (!tr) continue;
      const ce = row.CE;
      const pe = row.PE;
      const ceOiPct = Math.min(100, Math.round(((ce.oi || 0) / maxOi) * 100));
      const peOiPct = Math.min(100, Math.round(((pe.oi || 0) / maxOi) * 100));

      tr.querySelector('[data-f="ce-delta"]').textContent = Number(ce.delta || 0).toFixed(2);
      tr.querySelector('[data-f="ce-oichg"]').textContent = fmtLakh(ce.oi_change);
      tr.querySelector('[data-f="ce-oipct"]').innerHTML = fmtChgPct(ce.oi, ce.oi_change);
      tr.querySelector('[data-f="ce-oi"]').textContent = fmtLakh(ce.oi);
      tr.querySelector('[data-f="ce-bar"]').style.width = `${ceOiPct}%`;
      tr.querySelector('[data-f="ce-ltp"]').textContent = Number(ce.ltp || 0).toFixed(2);

      tr.querySelector('[data-f="pe-ltp"]').textContent = Number(pe.ltp || 0).toFixed(2);
      tr.querySelector('[data-f="pe-bar"]').style.width = `${peOiPct}%`;
      tr.querySelector('[data-f="pe-oi"]').textContent = fmtLakh(pe.oi);
      tr.querySelector('[data-f="pe-oipct"]').innerHTML = fmtChgPct(pe.oi, pe.oi_change);
      tr.querySelector('[data-f="pe-oichg"]').textContent = fmtLakh(pe.oi_change);
      tr.querySelector('[data-f="pe-delta"]').textContent = Number(pe.delta || 0).toFixed(2);

      tr.querySelectorAll('button[data-type="CE"]').forEach((b) => { b.dataset.ltp = ce.ltp; });
      tr.querySelectorAll('button[data-type="PE"]').forEach((b) => { b.dataset.ltp = pe.ltp; });
    }
  }
}
