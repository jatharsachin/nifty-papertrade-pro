import {orderEvents} from "./workspace.js";
import {escapeHTML, fmtPrice} from "./api.js";
import { apiFetch, fmtINR, istDay, showToast } from "./api.js";

// SQLite timestamps from older servers omit the UTC offset.
const utcStamp = value => Date.parse(/(Z|[+-]\d\d:\d\d)$/.test(value) ? value : value + "Z");

export function journalExits(trades, positions, day) {
  const start = Date.parse(day + "T00:00:00+05:30");
  const key = (row, stamp) => JSON.stringify([row.symbol, row.side, utcStamp(stamp)]);
  const open = new Set(positions.map(p => key(p, p.created_at)));
  const groups = new Map();
  for (const trade of trades) {
    const time = utcStamp(trade.exit_time);
    if (!(time >= start && time < start + 86400000 && trade.qty > 0)) continue;
    const id = key(trade, trade.entry_time);
    const row = groups.get(id) ?? {symbol: trade.symbol, side: trade.side, partial: open.has(id),
      qty: 0, entry_price: 0, exit_price: 0, charges: 0, net_pnl: 0, exit_time: time};
    row.qty += trade.qty;
    row.entry_price += trade.entry_price * trade.qty;
    row.exit_price += trade.exit_price * trade.qty;
    row.charges += trade.charges;
    row.net_pnl += trade.net_pnl;
    row.exit_time = Math.max(time, row.exit_time);
    groups.set(id, row);
  }
  return [...groups.values()].map(row => ({...row, entry_price: row.entry_price / row.qty,
    exit_price: row.exit_price / row.qty})).sort((a,b) => b.exit_time - a.exit_time);
}

export class PositionsController {
  constructor({ onChanged }) {
    this.onChanged = onChanged;
    this.positions = [];
    this.orders = [];
    this._renderedPosKey = "";
    this.posTbody = document.getElementById("positions-tbody");
    this.ordTbody = document.getElementById("orders-tbody");
    this.posCount = document.getElementById("pos-count");
    this.ordCount = document.getElementById("ord-count");
    this.totalMtmEl = document.getElementById("pos-total-mtm");

    this._bindEvents();
  }

  _bindEvents() {
    this.posTbody?.addEventListener("click", async (e) => {
      const btn = e.target.closest("button[data-pos-action]");
      if (!btn) return;
      const id = Number(btn.dataset.id);
      const action = btn.dataset.posAction;
      if (action === "EXIT") {
        await this.exitPosition(id);
      } else if (action === "HALF") {
        await this.exitHalfPosition(id);
      } else if (action === "NUDGE_SL") {
        const delta = Number(btn.dataset.delta || 0);
        await this.nudgeSl(id, delta);
      } else if (action === "MODIFY") {
        this.openSlModal(id);
      }
    });

    this.ordTbody?.addEventListener("click", async (e) => {
      const btn = e.target.closest("button[data-ord-cancel]");
      if (!btn) return;
      const id = Number(btn.dataset.ordCancel);
      await this.cancelOrder(id);
    });

    document.getElementById("close-sl-modal")?.addEventListener("click", () => {
      document.getElementById("modal-sl").classList.add("hidden");
    });

    document.getElementById("sl-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const id = Number(document.getElementById("sl-pos-id").value);
      const slVal = Number(document.getElementById("sl-price-input").value);
      const tgtVal = Number(document.getElementById("tgt-price-input").value);
      const tslVal = Number(document.getElementById("tsl-offset-input").value);
      try {
        await apiFetch(`/api/trading/positions/${id}/sl-target`, {
          method: "PATCH",
          body: JSON.stringify({
            sl_price: slVal > 0 ? slVal : null,
            target_price: tgtVal > 0 ? tgtVal : null,
            tsl_offset: tslVal > 0 ? tslVal : null,
          }),
        });
        document.getElementById("modal-sl").classList.add("hidden");
        showToast("Position SL/Target updated", "success");
        await this.refresh();
        this.onChanged?.();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  }

  openSlModal(posId) {
    const pos = this.positions.find((p) => p.id === posId);
    if (!pos) return;
    for (const field of document.querySelectorAll("#sl-form input[type=number]")) {field.step = pos.tick_size || .05; field.min = field.step;}
    document.getElementById("sl-pos-id").value = String(pos.id);
    document.getElementById("sl-price-input").value = pos.sl_price ?? "";
    document.getElementById("tgt-price-input").value = pos.target_price ?? "";
    document.getElementById("tsl-offset-input").value = pos.tsl_offset ?? "";
    document.getElementById("modal-sl").classList.remove("hidden");
  }

  async refresh() {
    const version = this.version = (this.version || 0) + 1;
    try {
      const [book, orders] = await Promise.all([
        apiFetch("/api/trading/positions?with_today=true"),
        apiFetch("/api/trading/orders"),
      ]);
      if (version !== this.version) return;
      this.positions = book.positions ?? book;
      if (!Array.isArray(book)) this.renderExits(book.exits);
      if (this.ordersKey) orderEvents(this.orders, orders || []);
      this.orders = orders || [];
      this.renderPositions();
      const key = JSON.stringify(this.orders);
      if (this.ordersKey !== key) this.renderOrders();
      this.ordersKey = key;
      const quick = document.getElementById("scalp-live-mtm");
      quick.textContent = this.totalMtmEl.textContent;
      quick.className = this.totalMtmEl.className;
      if (Array.isArray(book)) {
        const day = istDay();
        const journalKey = JSON.stringify([document.body.dataset.mode, day, key, book.map(p => [p.id, p.qty])]);
        if (journalKey !== this.journalKey) {
          try {
            const journal = await apiFetch("/api/trading/journal?limit=1000");
            if (version !== this.version) return;
            this.renderExits(journalExits(journal.trades, book, day));
            this.journalKey = journalKey;
          } catch {
            if (version === this.version) this.renderExits(null);
          }
        }
      }
    } catch {
      // Handled by apiFetch
    }
  }

  onSnapshot(snap) {
    if (!snap || !Array.isArray(snap.chain) || this.positions.length === 0) return;
    const priceMap = new Map();
    if (snap.direct && snap.spot) priceMap.set(snap.direct.symbol,snap.spot.ltp);
    for (const row of snap.chain) {
      if (row.CE) priceMap.set(row.CE.symbol, row.CE.ltp);
      if (row.PE) priceMap.set(row.PE.symbol, row.PE.ltp);
    }
    let changed = false;
    for (const p of this.positions) {
      const ltp = priceMap.get(p.symbol);
      if (ltp != null && ltp > 0) {
        p.ltp = ltp;
        p.unrealized_pnl =
          p.side === "BUY" ? (ltp - p.avg_price) * p.qty : (p.avg_price - ltp) * p.qty;
        changed = true;
      }
    }
    if (changed) this.renderPositions();
  }

  renderExits(exits) {
    const key = JSON.stringify(exits);
    if (this.exitsKey === key) return;
    const tbody = document.getElementById("closed-tbody");
    if (!exits?.length) {
      document.getElementById("closed-count").textContent = exits ? "0" : "–";
      document.getElementById("closed-net").textContent = exits ? fmtINR(0) : "–";
      document.getElementById("closed-net").className = "";
      tbody.innerHTML = `<tr><td colspan="7" class="text-center">${exits ? "No positions closed today" : "Unable to load closed positions. Retrying…"}</td></tr>`;
      this.exitsKey = key;
      return;
    }
    const total = exits.reduce((sum, row) => sum + Math.round(row.net_pnl * 100), 0) / 100;
    const color = value => value > 0 ? "text-up" : value < 0 ? "text-down" : "";
    const net = document.getElementById("closed-net");
    net.textContent = fmtINR(total);
    net.className = color(total);
    document.getElementById("closed-count").textContent = String(exits.length);
    const clock = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Kolkata", timeStyle: "medium" });
    tbody.innerHTML = exits.map(row => `
      <tr class="oc-row">
        <td><strong>${escapeHTML(row.symbol)}</strong><small>${escapeHTML(row.side)}${row.partial ? " · Partial" : ""}</small></td>
        <td>${row.qty}</td>
        <td>${fmtPrice(+row.entry_price.toFixed(4))}</td>
        <td>${fmtPrice(+row.exit_price.toFixed(4))}</td>
        <td>${fmtINR(row.charges)}</td>
        <td class="font-semibold ${color(row.net_pnl)}">${fmtINR(row.net_pnl)}</td>
        <td>${clock.format(new Date(row.exit_time))}</td>
      </tr>`).join("");
    this.exitsKey = key;
  }

  renderPositions() {
    if (!this.posTbody) return;
    this.posCount.textContent = String(this.positions.length);
    let totalMtm = 0;

    if (this.positions.length === 0) {
      this._renderedPosKey = "";
      this.posTbody.innerHTML = '<tr><td colspan="7" class="text-center py-6 text-slate-500">No active positions</td></tr>';
      this.totalMtmEl.textContent = "MTM: ₹0.00";
      this.totalMtmEl.className = "text-xs font-bold tabular-nums text-slate-300";
      return;
    }

    const key = this.positions
      .map((p) => `${p.id}:${p.qty}:${p.avg_price}:${p.sl_price ?? ""}:${p.target_price ?? ""}`)
      .join("|");

    if (key !== this._renderedPosKey) {
      this._renderedPosKey = key;
      this.posTbody.innerHTML = this.positions
        .map((p) => {
          const mtmCls = p.unrealized_pnl >= 0 ? "text-up" : "text-down";
          const sideCls = p.side === "BUY" ? "text-emerald-400" : "text-red-400";
          const slTxt = p.sl_price ? fmtPrice(p.sl_price) : "-";
          const tgtTxt = p.target_price ? fmtPrice(p.target_price) : "-";
          return `
            <tr class="oc-row" data-pos-id="${p.id}">
              <td>
                <span class="font-semibold text-white">${escapeHTML(p.symbol)}</span>
                <span class="text-[10px] ${sideCls} font-bold ml-1">${p.side}</span>
              </td>
              <td>${p.qty} <span class="text-[10px] text-slate-400">(${p.lots}L)</span></td>
              <td>${fmtPrice(p.avg_price)}</td>
              <td class="font-semibold text-white" data-f="pos-ltp">${fmtPrice(p.ltp)}</td>
              <td class="text-[11px] text-slate-300">${slTxt} / ${tgtTxt}</td>
              <td class="font-bold ${mtmCls}" data-f="pos-mtm">${fmtINR(p.unrealized_pnl)}</td>
              <td class="text-right space-x-1">
                <button class="btn-micro bg-zinc-800 text-zinc-200" data-pos-action="NUDGE_SL" data-delta="-5" data-id="${p.id}" title="SL −5 ticks">-5</button>
                <button class="btn-micro bg-zinc-800 text-zinc-200" data-pos-action="NUDGE_SL" data-delta="5" data-id="${p.id}" title="SL +5 ticks">+5</button>
                <button class="btn-micro bg-[#262c3d] text-slate-200" data-pos-action="MODIFY" data-id="${p.id}">SL/Tgt</button>
                ${p.lots >= 2 ? `<button class="btn-micro bg-amber-600/80 text-white" data-pos-action="HALF" data-id="${p.id}" title="Exit 50% Lots">50%</button>` : ""}
                <button class="btn-micro bg-red-600/80 text-white" data-pos-action="EXIT" data-id="${p.id}">Exit</button>
              </td>
            </tr>
          `;
        })
        .join("");
    }

    for (const p of this.positions) {
      totalMtm += Number(p.unrealized_pnl || 0);
      const tr = this.posTbody.querySelector(`tr[data-pos-id="${p.id}"]`);
      if (!tr) continue;
      const ltpEl = tr.querySelector('[data-f="pos-ltp"]');
      const mtmEl = tr.querySelector('[data-f="pos-mtm"]');
      if (ltpEl) ltpEl.textContent = fmtPrice(p.ltp);
      if (mtmEl) {
        mtmEl.textContent = fmtINR(p.unrealized_pnl);
        mtmEl.className = `font-bold ${p.unrealized_pnl >= 0 ? "text-up" : "text-down"}`;
      }
    }

    this.totalMtmEl.textContent = `MTM: ${fmtINR(totalMtm)}`;
    this.totalMtmEl.className = `text-xs font-bold tabular-nums ${totalMtm >= 0 ? "text-up" : "text-down"}`;
  }

  renderOrders() {
    if (!this.ordTbody) return;
    const openOrders = this.orders.filter((o) => o.status === "OPEN");
    this.ordCount.textContent = String(this.orders.length);
    this.ordCount.title = `${openOrders.length} pending`;
    if (this.orders.length === 0) {
      this.ordTbody.innerHTML = '<tr><td colspan="6" class="text-center py-6 text-slate-500">No orders yet</td></tr>';
      return;
    }
    this.ordTbody.innerHTML = this.orders
      .map((o) => {
        const px = o.filled_price ?? o.trigger_price ?? o.price;
        const stCls =
          o.status === "FILLED"
            ? "text-emerald-400"
            : o.status === "OPEN"
            ? "text-amber-400"
            : "text-red-400";
        return `
          <tr class="oc-row">
            <td><span class="font-semibold text-white">${escapeHTML(o.symbol)}</span> <span class="text-[10px] text-slate-400">${o.side}</span></td>
            <td>${o.order_type}${o.order_type === "SL-LIMIT" ? `<br><small>Trigger ${fmtPrice(o.trigger_price)} · Limit ${fmtPrice(o.price)}</small>` : ""}</td>
            <td>${o.qty}</td>
            <td>${fmtPrice(Number(px || 0))}</td>
            <td class="font-semibold ${stCls}">${o.status === "OPEN" && o.order_type === "SL-LIMIT" ? (o.triggered ? "LIMIT OPEN" : "TRIGGER PENDING") : o.status}</td>
            <td class="text-right">
              ${o.status === "OPEN" ? `<button class="btn-micro bg-red-600/80 text-white" data-ord-cancel="${o.id}">Cancel</button>` : "-"}
            </td>
          </tr>
        `;
      })
      .join("");
  }

  async exitPosition(id) {
    const btn = this.posTbody?.querySelector(`button[data-pos-action="EXIT"][data-id="${id}"]`);
    if (btn) {
      btn.disabled = true;
      btn.textContent = "...";
    }
    try {
      await apiFetch(`/api/trading/positions/${id}/exit`, { method: "POST", body: JSON.stringify({}) });
      this.positions = this.positions.filter((p) => p.id !== id);
      this.renderPositions();
      showToast("Position exited", "success");
      await Promise.all([this.refresh(), Promise.resolve(this.onChanged?.())]);
    } catch (err) {
      if (btn) {
        btn.disabled = false;
        btn.textContent = "Exit";
      }
      showToast(err.message, "error");
    }
  }

  async exitHalfPosition(id) {
    const pos = this.positions.find((p) => p.id === id);
    if (!pos || pos.lots < 2) return;
    const halfLots = Math.max(1, Math.floor(pos.lots / 2));
    try {
      await apiFetch(`/api/trading/positions/${id}/exit`, {
        method: "POST",
        body: JSON.stringify({ lots: halfLots }),
      });
      showToast(`Booked 50% (${halfLots}L)`, "success");
      await Promise.all([this.refresh(), Promise.resolve(this.onChanged?.())]);
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async nudgeSl(id, delta) {
    const pos = this.positions.find((p) => p.id === id);
    if (!pos) return;
    const baseSl = pos.sl_price ?? pos.ltp;
    const tick = pos.tick_size || .05;
    const nextSl = Math.max(tick, Math.round(baseSl / tick + delta) * tick);
    try {
      await apiFetch(`/api/trading/positions/${id}/sl-target`, {
        method: "PATCH",
        body: JSON.stringify({
          sl_price: nextSl,
        }),
      });
      showToast(`SL nudged to ₹${fmtPrice(nextSl)}`, "info");
      await this.refresh();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async cancelOrder(id) {
    try {
      await apiFetch(`/api/trading/orders/${id}`, { method: "DELETE" });
      showToast("Order cancelled", "info");
      await this.refresh();
      this.onChanged?.();
    } catch (err) {
      showToast(err.message, "error");
    }
  }
}
