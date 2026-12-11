import { apiFetch, fmtINR } from "./api.js";

export class JournalController {
  constructor() {
    this.tbody = document.getElementById("journal-tbody");
    this.totalEl = document.getElementById("j-total");
    this.winrateEl = document.getElementById("j-winrate");
    this.pfEl = document.getElementById("j-pf");
    this.netPnlEl = document.getElementById("j-netpnl");
  }

  async refresh() {
    try {
      const data = await apiFetch("/api/trading/journal");
      const s = data.summary || {};
      this.totalEl.textContent = String(s.total_trades || 0);
      this.winrateEl.textContent = `${s.win_rate || 0}%`;
      this.pfEl.textContent = String(s.profit_factor || 0);
      this.netPnlEl.textContent = fmtINR(s.total_net_pnl || 0);
      this.netPnlEl.className = (s.total_net_pnl || 0) >= 0 ? "text-up" : "text-down";

      const trades = data.trades || [];
      if (trades.length === 0) {
        this.tbody.innerHTML = '<tr><td colspan="8" class="text-center py-6 text-slate-500">No closed trades yet</td></tr>';
        return;
      }
      this.tbody.innerHTML = trades
        .map((t) => {
          const pnlCls = t.net_pnl >= 0 ? "text-up" : "text-down";
          return `
            <tr class="oc-row">
              <td class="font-semibold text-white">${t.strike} ${t.option_type}</td>
              <td>${t.side}</td>
              <td>${t.qty}</td>
              <td>${t.entry_price.toFixed(2)}</td>
              <td>${t.exit_price.toFixed(2)}</td>
              <td class="text-slate-400">${fmtINR(t.charges)}</td>
              <td class="font-bold ${pnlCls}">${fmtINR(t.net_pnl)}</td>
              <td class="text-[11px] text-slate-400">${t.exit_reason}</td>
            </tr>
          `;
        })
        .join("");
    } catch {
      // Handled by apiFetch
    }
  }
}
