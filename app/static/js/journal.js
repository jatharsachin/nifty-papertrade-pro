import {apiFetch, escapeHTML as esc, fmtINR, fmtPrice, istDay, showToast} from "./api.js";

const el = id => document.getElementById(id);
const color = n => n < 0 ? "text-down" : n > 0 ? "text-up" : "";
const compact = new Intl.NumberFormat("en-IN",{notation:"compact", maximumFractionDigits:1});

function curve(data) {
  if (data.length < 2) return "<p>Close a paper position to start your equity curve.</p>";
  const values = data.map(d => d.equity);
  const lo = Math.min(...values), hi = Math.max(...values);
  const dd = Math.max(...data.map(d => d.drawdown));
  const x = i => 10 + 580 * i / (values.length-1);
  const y = v => 140 - (v-lo)*120 / (hi-lo || 1);
  const line = data.map((v,i) => `${x(i)},${y(v.equity)}`).join(" ");
  const draw = data.map((v,i) => `${x(i)},${177+50*v.drawdown/(dd || 1)}`).join(" ");
  return `<div class="row-tools"><small>Start ${fmtINR(values[0])}</small><b>${fmtINR(values.at(-1))}</b></div>
    <svg viewBox="0 0 600 240" role="img" aria-label="Equity by closed trade and drawdown below the baseline">
      <defs><linearGradient id="equity-fill" x2="0" y2="1"><stop stop-color="var(--accent)" stop-opacity=".35"/><stop offset="1" stop-color="var(--accent)" stop-opacity="0"/></linearGradient></defs>
      <path d="M10 20H590 M10 80H590 M10 140H590 M10 177H590" stroke="var(--border)"/>
      <polygon points="10,150 ${line} 590,150" fill="url(#equity-fill)"/>
      <polyline points="${line}" fill="none" stroke="var(--accent)" stroke-width="3" stroke-linejoin="round"/>
      <polygon points="10,177 ${draw} 590,177" fill="var(--red-bright)" opacity=".22"/>
      <polyline points="${draw}" fill="none" stroke="var(--red-bright)" stroke-width="2"/>
      ${data.map((v,i) => `<circle cx="${x(i)}" cy="${y(v.equity)}" r="${data.length < 50 ? 4 : 2}" fill="var(--accent)"><title>${v.time || "Start"} · ${fmtINR(v.equity)} · DD ${fmtINR(v.drawdown)}</title></circle>`).join("")}
      <text x="10" y="166" fill="var(--text-secondary)" font-size="13">Drawdown</text>
    </svg>`;
}

function csv(day, rows) {
  const fields = Object.keys(rows[0]);
  const quote = v => '"' + String(v).replaceAll('"','""') + '"';
  const text = [fields.join(","), ...rows.map(row => fields.map(k => quote(row[k])).join(","))].join("\r\n");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text],{type:"text/csv;charset=utf-8"}));
  a.download = "paper-trades-"+day+".csv";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href),1000);
}

export class JournalController {
  constructor() {
    this.day = istDay();
    for (const [id,n] of [["month-next",1],["month-prev",-1]]) el(id).onclick = () => {
      const date = new Date(this.day.slice(0,7)+"-01T00:00:00Z");
      date.setUTCMonth(date.getUTCMonth()+n);
      this.day = date.toISOString().slice(0,10);
      this.renderCalendar();
    };
    el("calendar").onclick = e => {
      const day = e.target.closest("button")?.dataset.day;
      if (day) {this.day = day; this.renderCalendar();}
    };
  }

  renderCalendar() {
    const month = this.day.slice(0,7);
    const [y,m] = month.split("-").map(Number);
    const offset = (new Date(y,m-1,1).getDay()+6)%7;
    el("month").textContent = new Date(y,m-1,1).toLocaleDateString("en-GB",{month:"short",year:"numeric"});
    let html = ["Mo","Tu","We","Th","Fr","Sa","Su"].map(d => `<small>${d}</small>`).join("")+"<i></i>".repeat(offset);
    for (let d=1; d<=new Date(y,m,0).getDate(); d++) {
      const key = month+"-"+String(d).padStart(2,"0");
      const day = this.data?.days[key];
      html += `<button data-day="${key}" aria-pressed="${key===this.day}" class="${color(day?.net)}" title="${day ? fmtINR(day.net) : "No exits"}">${d}
        <small>${day ? compact.format(day.net) : ""}</small></button>`;
    }
    el("calendar").innerHTML = html;
    const day = this.data?.days[this.day];
    el("daily").innerHTML = `<div class="row-tools"><b>${this.day} · IST</b>${day ? '<button id="daily-csv" class="control">Day CSV</button>' : ""}</div>` +
      (day ? `<p>${day.trades.length} exits · Gross ${fmtINR(day.gross)} · Fees ${fmtINR(day.charges)} · <b class="${color(day.net)}">Net ${fmtINR(day.net)}</b></p>` : "<small>No closed trades on this day</small>");
    if (day) el("daily-csv").onclick = () => csv(this.day, day.trades);
    el("journal-tbody").innerHTML = day ? [...day.trades].reverse().map(t => `<tr class="oc-row">
      <td>${esc(t.symbol)}<small>${t.exit.slice(11,19)} IST</small></td><td>${t.side}</td><td>${t.qty}</td>
      <td>${fmtPrice(t.entry_price)}</td><td>${fmtPrice(t.exit_price)}</td><td>${fmtINR(t.charges)}</td>
      <td class="${color(t.net)}">${fmtINR(t.net)}</td><td>${esc(t.reason)}</td></tr>`).join("")
      : '<tr><td colspan="8" class="text-center py-6 text-slate-500">Select a trading day to see exits</td></tr>';
  }

  async refresh() {
    const version = this.version = (this.version || 0)+1;
    try {
      const s = await apiFetch("/api/trading/analytics");
      if (version !== this.version) return;
      const key = JSON.stringify(s);
      if (key === this.key) return;
      if (!this.data && !s.days[this.day]) this.day = Object.keys(s.days).at(-1) || this.day;
      this.data = s;
      el("j-total").textContent = s.total_trades;
      el("j-winrate").textContent = s.win_rate+"%";
      el("j-pf").textContent = s.profit_factor ?? "∞";
      el("j-netpnl").textContent = fmtINR(s.total_net_pnl);
      el("j-netpnl").className = color(s.total_net_pnl);
      el("equity-curve").innerHTML = curve(s.curve);
      const stats = {"Max drawdown":fmtINR(s.max_drawdown)+" · "+s.max_drawdown_pct+"%", "Per exit":fmtINR(s.expectancy),
        "Avg. win":fmtINR(s.average_win),"Avg. loss":fmtINR(s.average_loss),"Wins / losses":s.wins+" / "+s.losses,"Total fees":fmtINR(s.charges)};
      el("advanced-stats").innerHTML = Object.entries(stats).map(([k,v]) => `<div><small>${k}</small><b>${v}</b></div>`).join("");
      this.renderCalendar();
      this.key = key;
    } catch(err) {showToast(err.message,"error");}
  }
}
