import { apiFetch, fmtPrice, fmtINR, showToast, syncOptions } from "./api.js";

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

    this.contracts = document.getElementById("order-contract");
    this.contracts.addEventListener("change", () => {
      const leg = this.legs.find((item) => item.symbol === this.contracts.value);
      if (leg) this.selectContract(leg);
    });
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
      const v = Math.min(Number(this.lotsInput.max), Number(this.lotsInput.value || 1) + 1);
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
    this._updateQtyAndMargin();
    if (t === "MARKET") {
      this.priceRow.classList.add("hidden");
      return;
    }
    this.priceRow.classList.remove("hidden");
    this.wrapLimit.classList.toggle("hidden", !["LIMIT", "SL-LIMIT"].includes(t));
    this.wrapTrig.classList.toggle("hidden", !["SL", "SL-LIMIT", "TSL"].includes(t));
    this.wrapTrail.classList.toggle("hidden", t !== "TSL");
  }

  selectContract(contract) {
    if (contract.symbol !== this.selected?.symbol) {
      this.attachSl.value = this.attachTgt.value = this.attachTsl.value = this.trailInput.value = "";
    }
    this.selected = contract;
    this.lotSize = contract.units || this.lotSize;
    const share = contract.option_type === "EQ";
    this.lotsInput.max = share ? 1000000 : 200;
    if (Number(this.lotsInput.value) > Number(this.lotsInput.max)) this.lotsInput.value = 1;
    document.getElementById("lot-label").textContent = share && this.lotSize === 1 ? "Shares" : "Lots";
    for (const field of [this.priceInput,this.trigInput,this.trailInput,this.attachSl,this.attachTgt,this.attachTsl]) {
      field.step = contract.tick_size || 0.05;
      field.min = field.step;
    }
    this.contracts.value = contract.symbol;
    if (contract.side) this.setSide(contract.side);
    this.symDisplay.textContent = `${contract.symbol} · ${contract.expiry}`;
    this.ltpDisplay.textContent = fmtPrice(contract.ltp);
    if (this.priceInput) this.priceInput.value = fmtPrice(contract.ltp);
    if (this.trigInput) this.trigInput.value = fmtPrice(contract.ltp);
    this._updateQtyAndMargin();
  }

  onSnapshot(snap) {
    if (snap.lot_size) this.lotSize = snap.lot_size;
    this.legs = snap.connected && snap.direct && snap.spot ? [{...snap.direct,...snap.spot}] : snap.connected ? snap.chain.flatMap((row) => [row.CE, row.PE]).filter((leg) => leg?.ltp > 0) : [];
    const existing = this.legs.find((leg) => leg.symbol === this.selected?.symbol);
    const chosen = existing || this.legs.find((leg) => leg.strike === snap.atm_strike) || this.legs[0];
    if (!existing && this.selected) document.querySelector("#modal-order:not(.hidden)")?.classList.add("hidden");
    syncOptions(this.contracts, this.legs.map((leg) => [leg.symbol, snap.direct ? leg.symbol : `${leg.strike} ${leg.option_type} · ${leg.expiry}`]), chosen?.symbol);
    this.paused = !chosen || snap.stale;
    this.submitBtn.disabled = this.paused || this.submitting;
    if (!chosen) {
      this.selected = null;
      return;
    }
    if (!existing) this.selectContract(chosen);
    else {
      this.selected = chosen;
      this.ltpDisplay.textContent = fmtPrice(chosen.ltp);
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
    const px = ["LIMIT", "SL-LIMIT"].includes(this.ordType.value) && Number(this.priceInput.value) > 0
      ? Number(this.priceInput.value)
      : Number(this.selected.ltp || 0);
    const margin = this.selected.option_type === "FUT" ? px * qty * (this.marginConfig?.futures_fraction ?? 0.15)
      : this.selected.option_type === "EQ" ? px * qty : this.side === "BUY"
      ? px * qty * (this.marginConfig?.buy_multiplier ?? 1)
      : lots * (this.marginConfig?.sell_per_lot ?? 125000);
    this.estMargin.textContent = fmtINR(margin);
  }

  async submitOrder() {
    if (this.submitting) return;
    if (this.paused || !this.selected) {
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
      price: ["LIMIT", "SL-LIMIT"].includes(otype) ? Number(this.priceInput.value) : null,
      trigger_price: ["SL", "SL-LIMIT", "TSL"].includes(otype) ? Number(this.trigInput.value) : null,
      trail_offset: otype === "TSL" ? Number(this.trailInput.value) : null,
      sl_price: Number(this.attachSl.value) > 0 ? Number(this.attachSl.value) : null,
      target_price: Number(this.attachTgt.value) > 0 ? Number(this.attachTgt.value) : null,
      tsl_offset: Number(this.attachTsl.value) > 0 ? Number(this.attachTsl.value) : null,
    };

    this.submitting = this.submitBtn.disabled = true;
    try {
      const order = await apiFetch("/api/trading/orders", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      if (order.status === "REJECTED") {
        showToast(`Order Rejected: ${order.rejection_reason}`, "error");
      } else {
        showToast(`${order.side} ${order.symbol} (${order.status})`, "success");
        this.onOrderPlaced?.(order);
      }
    } catch (err) {
      const outdated = otype === "SL-LIMIT" && err.message.includes("MARKET|LIMIT|SL|TSL");
      showToast(outdated ? "Restart the paper trading server to enable SL-Limit." : err.message, "error");
    } finally {
      this.submitting = false;
      this.submitBtn.disabled = this.paused;
    }
  }
}
