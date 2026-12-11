import { apiFetch, fmtINR, showToast } from "./api.js";

export class OrderPanelController {
  constructor({ onOrderPlaced }) {
    this.onOrderPlaced = onOrderPlaced;
    this.selected = null;
    this.side = "BUY";
    this.lotSize = 75;

    this.symDisplay = document.getElementById("ord-symbol-display");
    this.ltpDisplay = document.getElementById("ord-ltp-display");
    this.btnBuy = document.getElementById("btn-side-buy");
    this.btnSell = document.getElementById("btn-side-sell");
    this.ordType = document.getElementById("ord-type");
    this.lotsInput = document.getElementById("ord-lots");
    this.qtyLabel = document.getElementById("ord-qty-label");
    this.priceRow = document.getElementById("ord-price-row");
    this.wrapLimit = document.getElementById("wrap-limit-px");
    this.wrapTrig = document.getElementById("wrap-trig-px");
    this.wrapTrail = document.getElementById("wrap-trail-off");
    this.priceInput = document.getElementById("ord-price");
    this.trigInput = document.getElementById("ord-trigger");
    this.trailInput = document.getElementById("ord-trail");
    this.attachSl = document.getElementById("ord-attach-sl");
    this.attachTgt = document.getElementById("ord-attach-tgt");
    this.attachTsl = document.getElementById("ord-attach-tsl");
    this.estMargin = document.getElementById("ord-est-margin");
    this.submitBtn = document.getElementById("btn-submit-order");

    this._bindEvents();
  }

  _bindEvents() {
    this.btnBuy?.addEventListener("click", () => this.setSide("BUY"));
    this.btnSell?.addEventListener("click", () => this.setSide("SELL"));

    document.getElementById("btn-lots-dec")?.addEventListener("click", () => {
      const v = Math.max(1, Number(this.lotsInput.value || 1) - 1);
      this.lotsInput.value = v;
      this._updateQtyAndMargin();
    });
    document.getElementById("btn-lots-inc")?.addEventListener("click", () => {
      const v = Math.min(200, Number(this.lotsInput.value || 1) + 1);
      this.lotsInput.value = v;
      this._updateQtyAndMargin();
    });
    document.querySelectorAll(".quick-lot-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        this.lotsInput.value = btn.dataset.quickLot;
        this._updateQtyAndMargin();
      });
    });

    this.lotsInput?.addEventListener("input", () => this._updateQtyAndMargin());
    this.priceInput?.addEventListener("input", () => this._updateQtyAndMargin());
    this.ordType?.addEventListener("change", () => this._updateOrderTypeFields());

    document.getElementById("order-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      await this.submitOrder();
    });
  }

  setSide(side) {
    this.side = side;
    if (side === "BUY") {
      this.btnBuy.className = "py-1.5 rounded-md font-bold text-xs bg-emerald-600 text-white shadow";
      this.btnSell.className = "py-1.5 rounded-md font-bold text-xs text-slate-400 hover:text-white";
      this.submitBtn.className = "px-5 py-2.5 rounded-md bg-emerald-600 hover:bg-emerald-500 text-white font-bold text-xs shadow-lg shadow-emerald-600/20 transition";
      this.submitBtn.textContent = "PLACE BUY ORDER";
    } else {
      this.btnSell.className = "py-1.5 rounded-md font-bold text-xs bg-red-600 text-white shadow";
      this.btnBuy.className = "py-1.5 rounded-md font-bold text-xs text-slate-400 hover:text-white";
      this.submitBtn.className = "px-5 py-2.5 rounded-md bg-red-600 hover:bg-red-500 text-white font-bold text-xs shadow-lg shadow-red-600/20 transition";
      this.submitBtn.textContent = "PLACE SELL ORDER";
    }
    this._updateQtyAndMargin();
  }

  _updateOrderTypeFields() {
    const t = this.ordType.value;
    if (t === "MARKET") {
      this.priceRow.classList.add("hidden");
      return;
    }
    this.priceRow.classList.remove("hidden");
    this.wrapLimit.classList.toggle("hidden", t !== "LIMIT");
    this.wrapTrig.classList.toggle("hidden", t !== "SL" && t !== "TSL");
    this.wrapTrail.classList.toggle("hidden", t !== "TSL");
  }

  selectContract(contract) {
    this.selected = contract;
    if (contract.side) this.setSide(contract.side);
    this.symDisplay.textContent = `NIFTY ${contract.strike} ${contract.option_type} (${contract.expiry})`;
    this.ltpDisplay.textContent = Number(contract.ltp).toFixed(2);
    if (this.priceInput) this.priceInput.value = Number(contract.ltp).toFixed(2);
    if (this.trigInput) this.trigInput.value = Number(contract.ltp).toFixed(2);
    this._updateQtyAndMargin();
  }

  onSnapshot(snap) {
    if (snap.lot_size) this.lotSize = snap.lot_size;
    if (!snap.connected || !Array.isArray(snap.chain)) return;

    if (!this.selected) {
      const atmRow = snap.chain.find((r) => r.is_atm);
      if (atmRow?.CE) {
        this.selectContract({
          strike: atmRow.strike,
          option_type: "CE",
          expiry: atmRow.CE.expiry,
          symbol: atmRow.CE.symbol,
          ltp: atmRow.CE.ltp,
        });
      }
    } else {
      for (const row of snap.chain) {
        const leg = this.selected.option_type === "CE" ? row.CE : row.PE;
        if (leg && leg.symbol === this.selected.symbol) {
          this.selected.ltp = leg.ltp;
          this.ltpDisplay.textContent = Number(leg.ltp).toFixed(2);
          break;
        }
      }
    }
    this._updateQtyAndMargin();
  }

  _updateQtyAndMargin() {
    const lots = Math.max(1, Number(this.lotsInput?.value || 1));
    const qty = lots * this.lotSize;
    if (this.qtyLabel) this.qtyLabel.textContent = String(qty);
    if (!this.selected) {
      this.estMargin.textContent = "--";
      return;
    }
    const px = this.ordType.value === "LIMIT" && Number(this.priceInput.value) > 0
      ? Number(this.priceInput.value)
      : Number(this.selected.ltp || 0);
    const margin = this.side === "BUY" ? px * qty : lots * 125000;
    this.estMargin.textContent = fmtINR(margin);
  }

  async submitOrder() {
    if (!this.selected) {
      showToast("Select a contract from the live Option Chain first", "error");
      return;
    }
    const lots = Math.max(1, Number(this.lotsInput.value || 1));
    const otype = this.ordType.value;
    const payload = {
      strike: this.selected.strike,
      option_type: this.selected.option_type,
      expiry: this.selected.expiry,
      symbol: this.selected.symbol,
      side: this.side,
      order_type: otype,
      lots,
      price: otype === "LIMIT" ? Number(this.priceInput.value) : null,
      trigger_price: (otype === "SL" || otype === "TSL") ? Number(this.trigInput.value) : null,
      trail_offset: otype === "TSL" ? Number(this.trailInput.value) : null,
      sl_price: Number(this.attachSl.value) > 0 ? Number(this.attachSl.value) : null,
      target_price: Number(this.attachTgt.value) > 0 ? Number(this.attachTgt.value) : null,
      tsl_offset: Number(this.attachTsl.value) > 0 ? Number(this.attachTsl.value) : null,
    };

    try {
      const order = await apiFetch("/api/trading/orders", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (order.status === "REJECTED") {
        showToast(`Order Rejected: ${order.rejection_reason}`, "error");
      } else {
        showToast(`${order.side} ${order.symbol} (${order.status})`, "success");
      }
      this.onOrderPlaced?.();
    } catch (err) {
      showToast(err.message, "error");
    }
  }
}
