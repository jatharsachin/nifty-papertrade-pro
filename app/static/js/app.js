import { apiFetch, fmtINR, loadPrefs, savePref, showToast } from "./api.js";
import { audioAlerts } from "./audio.js";
import { ChartController } from "./chart.js";
import { JournalController } from "./journal.js";
import { OptionChainController } from "./option_chain.js";
import { OrderPanelController } from "./order_panel.js";
import { renderPayoffChart } from "./payoff.js";
import { PositionsController } from "./positions.js";
import { MarketWebSocket } from "./ws.js";

class TerminalApp {
  constructor() {
    this.chart = new ChartController();
    this.journal = new JournalController();
    this.positions = new PositionsController({
      onChanged: () => {
        this.refreshPortfolio();
        this.journal.refresh();
      },
    });
    this.orderPanel = new OrderPanelController({
      onOrderPlaced: () => {
        audioAlerts.playOrderFill();
        document.getElementById("modal-order")?.classList.add("hidden");
        this.positions.refresh();
        this.refreshPortfolio();
        this.journal.refresh();
      },
    });
    this.optionChain = new OptionChainController({
      onSelectOrder: (contract) => {
        this.orderPanel.selectContract(contract);
        document.getElementById("modal-order")?.classList.remove("hidden");
      },
      onSelectChart: (symbol) => {
        this.switchMainTab("terminal");
        this.chart.loadSymbol(symbol);
      },
    });
    this.ws = new MarketWebSocket(
      (snap) => this.onMarketSnapshot(snap),
      (connected) => this.onWsStatus(connected)
    );
  }

  async init() {
    try {
      await apiFetch("/api/auth/me");
    } catch {
      return;
    }

    this._bindTabs();
    this._bindHeaderActions();
    this._bindInstrumentPicker();
    this._bindBasket();
    this._bindScalper();
    this._bindKeyboardShortcuts();
    this.chart.init();

    const prefs = loadPrefs();
    if (prefs.activeTab && prefs.activeTab !== "terminal") {
      this.switchMainTab(prefs.activeTab);
      if (prefs.activeTab === "journal") this.journal.refresh();
      if (prefs.activeTab === "storage") this.refreshStorage();
    }

    window.addEventListener("message", async (evt) => {
      if (evt.data?.type === "fyers_connected") {
        showToast("Fyers API Connected! Streaming live NIFTY data...", "success");
        const snap = await apiFetch("/api/market/snapshot");
        this.onMarketSnapshot(snap);
        this.chart.loadSymbol(this.chart.activeSymbol);
      }
    });

    await Promise.all([
      this.refreshPortfolio(),
      this.positions.refresh(),
      this.journal.refresh(),
    ]);

    try {
      const snap = await apiFetch("/api/market/snapshot");
      this.onMarketSnapshot(snap);
    } catch {
      // Snapshot will arrive via WS
    }

    this.ws.connect();
    setInterval(() => this.refreshPortfolio(), 3000);
  }

  _bindTabs() {
    document.getElementById("nav-terminal")?.addEventListener("click", () => this.switchMainTab("terminal"));
    document.getElementById("nav-chain")?.addEventListener("click", () => this.switchMainTab("chain"));
    document.getElementById("nav-positions")?.addEventListener("click", () => {
      this.switchMainTab("positions");
      this.positions.refresh();
    });
    document.getElementById("nav-basket")?.addEventListener("click", () => {
      this.switchMainTab("basket");
      this._renderBasketAndPayoff();
    });
    document.getElementById("nav-journal")?.addEventListener("click", () => {
      this.switchMainTab("journal");
      this.journal.refresh();
    });
    document.getElementById("nav-storage")?.addEventListener("click", () => {
      this.switchMainTab("storage");
      this.refreshStorage();
    });

    const posTab = document.getElementById("pos-tab-active");
    const ordTab = document.getElementById("pos-tab-orders");
    const posPanel = document.getElementById("panel-positions");
    const ordPanel = document.getElementById("panel-orders");

    posTab?.addEventListener("click", () => {
      posTab.className = "px-2.5 py-1 rounded text-xs font-semibold bg-blue-600 text-white";
      ordTab.className = "px-2.5 py-1 rounded text-xs font-semibold text-slate-300 hover:bg-[#1b253a]";
      posPanel.classList.remove("hidden");
      ordPanel.classList.add("hidden");
    });

    ordTab?.addEventListener("click", () => {
      ordTab.className = "px-2.5 py-1 rounded text-xs font-semibold bg-blue-600 text-white";
      posTab.className = "px-2.5 py-1 rounded text-xs font-semibold text-slate-300 hover:bg-[#1b253a]";
      ordPanel.classList.remove("hidden");
      posPanel.classList.add("hidden");
    });
  }

  switchMainTab(tab) {
    savePref("activeTab", tab);
    const views = {
      terminal: document.getElementById("view-terminal"),
      chain: document.getElementById("view-chain"),
      basket: document.getElementById("view-basket"),
      journal: document.getElementById("view-journal"),
      storage: document.getElementById("view-storage"),
    };
    const navs = {
      terminal: document.getElementById("nav-terminal"),
      chain: document.getElementById("nav-chain"),
      positions: document.getElementById("nav-positions"),
      basket: document.getElementById("nav-basket"),
      journal: document.getElementById("nav-journal"),
      storage: document.getElementById("nav-storage"),
    };
    for (const k of Object.keys(views)) {
      views[k]?.classList.toggle("hidden", k !== tab);
    }
    for (const k of Object.keys(navs)) {
      navs[k]?.classList.toggle("active", k === tab);
    }
    const posCard = document.getElementById("positions-orders-card");
    if (posCard) {
      posCard.classList.toggle("hidden", tab !== "terminal" && tab !== "chain" && tab !== "positions");
    }
    if (tab === "terminal") {
      requestAnimationFrame(() => this.chart.chart?.timeScale().fitContent());
    }
  }

  async refreshStorage() {
    try {
      const [s, m] = await Promise.all([
        apiFetch("/api/trading/storage-info"),
        apiFetch("/api/trading/masters"),
      ]);
      document.getElementById("st-db-path").textContent = s.db_path;
      document.getElementById("st-db-size").textContent = `${s.size_kb} KB`;
      document.getElementById("st-orders").textContent = String(s.orders_count);
      document.getElementById("st-trades").textContent = String(s.closed_trades_count);
      const engEl = document.getElementById("st-db-engine");
      if (engEl && m.db_engine) engEl.textContent = m.db_engine;

      document.getElementById("m-capital").value = m.custom_virtual_capital;
      document.getElementById("m-sell-margin").value = m.option_sell_margin_per_lot;
      document.getElementById("m-hedge-pct").value = m.hedge_margin_benefit_pct;
      document.getElementById("m-buy-mult").value = m.buy_margin_multiplier;
      document.getElementById("m-brokerage").value = m.brokerage_per_order;
      document.getElementById("m-reset-pin").placeholder = m.has_reset_pin
        ? "PIN configured (enter new PIN to change)"
        : "Leave blank to require typing RESET";
    } catch {
      // Ignore
    }
  }

  async _connectFyers() {
    try {
      const status = await apiFetch("/api/market/fyers/status");
      if (status.connected) {
        showToast("Fyers API v3 is connected for today", "success");
        return;
      }
      if (status.configured) {
        const data = await apiFetch("/api/market/fyers/login-url");
        window.open(data.url, "_blank", "width=520,height=680");
        return;
      }
      // Not configured yet: open GUI setup modal
      document.getElementById("fyers-redirect-uri").value =
        status.redirect_uri || `${window.location.origin}/api/market/fyers/callback`;
      document.getElementById("modal-fyers").classList.remove("hidden");
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  _bindHeaderActions() {
    document.getElementById("btn-open-order")?.addEventListener("click", () => {
      document.getElementById("modal-order")?.classList.remove("hidden");
    });
    document.getElementById("close-order-modal")?.addEventListener("click", () => {
      document.getElementById("modal-order")?.classList.add("hidden");
    });
    document.getElementById("btn-fyers-pill")?.addEventListener("click", () => this._connectFyers());
    document.getElementById("btn-connect-fyers-main")?.addEventListener("click", () => this._connectFyers());

    document.getElementById("close-fyers-modal")?.addEventListener("click", () => {
      document.getElementById("modal-fyers").classList.add("hidden");
    });

    document.getElementById("fyers-config-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const res = await apiFetch("/api/market/fyers/config", {
          method: "POST",
          body: JSON.stringify({
            app_id: document.getElementById("fyers-app-id").value.trim(),
            secret_id: document.getElementById("fyers-secret-id").value.trim(),
            redirect_uri: document.getElementById("fyers-redirect-uri").value.trim(),
          }),
        });
        document.getElementById("modal-fyers").classList.add("hidden");
        showToast("Fyers credentials saved! Opening Fyers login...", "success");
        if (res.url) {
          window.open(res.url, "_blank", "width=520,height=680");
        }
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("expiry-select")?.addEventListener("change", async (e) => {
      try {
        await apiFetch("/api/market/expiry", {
          method: "POST",
          body: JSON.stringify({ expiry: e.target.value }),
        });
        showToast(`Switched expiry`, "info");
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("btn-exit-all")?.addEventListener("click", async () => {
      try {
        const res = await apiFetch("/api/trading/exit-all", { method: "POST" });
        showToast(
          `Exit All: ${res.closed_positions} closed, ${res.cancelled_orders} cancelled`,
          "info"
        );
        await Promise.all([
          this.positions.refresh(),
          this.refreshPortfolio(),
          this.journal.refresh(),
        ]);
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("btn-reset-acct")?.addEventListener("click", () => {
      document.getElementById("reset-confirm-input").value = "";
      document.getElementById("modal-reset-confirm")?.classList.remove("hidden");
    });
    document.getElementById("close-reset-modal")?.addEventListener("click", () => {
      document.getElementById("modal-reset-confirm")?.classList.add("hidden");
    });
    document.getElementById("reset-confirm-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const val = document.getElementById("reset-confirm-input").value.trim();
      try {
        const res = await apiFetch("/api/trading/reset-account", {
          method: "POST",
          body: JSON.stringify({ confirm_text: val, pin: val }),
        });
        document.getElementById("modal-reset-confirm")?.classList.add("hidden");
        showToast(`Account reset to ${fmtINR(res.virtual_capital)}`, "success");
        await Promise.all([
          this.positions.refresh(),
          this.refreshPortfolio(),
          this.journal.refresh(),
        ]);
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("btn-master-fyers")?.addEventListener("click", () => {
      document.getElementById("modal-fyers")?.classList.remove("hidden");
    });

    document.getElementById("masters-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const pinVal = document.getElementById("m-reset-pin").value;
      try {
        await apiFetch("/api/trading/masters", {
          method: "PUT",
          body: JSON.stringify({
            custom_virtual_capital: Number(document.getElementById("m-capital").value),
            option_sell_margin_per_lot: Number(document.getElementById("m-sell-margin").value),
            hedge_margin_benefit_pct: Number(document.getElementById("m-hedge-pct").value),
            buy_margin_multiplier: Number(document.getElementById("m-buy-mult").value),
            brokerage_per_order: Number(document.getElementById("m-brokerage").value),
            reset_pin: pinVal ? pinVal : null,
          }),
        });
        showToast("Master settings & custom margins saved", "success");
        await this.refreshPortfolio();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    // Audio Toggle
    const audioBtn = document.getElementById("btn-audio-toggle");
    if (audioBtn) audioBtn.textContent = audioAlerts.enabled ? "🔊" : "🔇";
    audioBtn?.addEventListener("click", () => {
      const on = audioAlerts.toggle();
      audioBtn.textContent = on ? "🔊" : "🔇";
      showToast(on ? "Audio alerts enabled" : "Audio alerts muted", "info");
    });

    // Replay Mode Toggle (OFF -> 1x -> 5x -> OFF)
    let replaySpeed = 0;
    const replayBtn = document.getElementById("btn-replay-toggle");
    replayBtn?.addEventListener("click", async () => {
      try {
        if (replaySpeed === 0) replaySpeed = 1;
        else if (replaySpeed === 1) replaySpeed = 5;
        else replaySpeed = 0;

        if (replaySpeed === 0) {
          await apiFetch("/api/market/replay/stop", { method: "POST" });
          replayBtn.textContent = "Replay: OFF";
          replayBtn.className = "px-2.5 py-1.5 rounded-xl bg-zinc-800 hover:bg-zinc-700 border border-zinc-700 text-xs font-medium text-zinc-200";
          showToast("Switched back to Live Fyers mode", "info");
        } else {
          await apiFetch("/api/market/replay/start", {
            method: "POST",
            body: JSON.stringify({ speed: replaySpeed }),
          });
          replayBtn.textContent = `Replay: ${replaySpeed}x`;
          replayBtn.className = "px-2.5 py-1.5 rounded-xl bg-amber-600/25 border border-amber-500/40 text-xs font-bold text-amber-300";
          showToast(`Off-Market Replay active (${replaySpeed}x)`, "success");
        }
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("btn-logout")?.addEventListener("click", async () => {
      await apiFetch("/api/auth/logout", { method: "POST" });
      window.location.href = "/login";
    });

    document.getElementById("btn-risk")?.addEventListener("click", async () => {
      const p = await apiFetch("/api/trading/portfolio");
      const r = p.risk || {};
      document.getElementById("risk-max-loss").value = r.daily_max_loss ?? 25000;
      document.getElementById("risk-profit-lock").value = r.daily_profit_lock ?? 0;
      document.getElementById("risk-max-lots").value = r.max_open_lots ?? 50;
      document.getElementById("risk-max-trades").value = r.max_trades_per_day ?? 50;
      document.getElementById("risk-slippage").value = r.slippage_pct ?? 0;
      document.getElementById("risk-cooldown").value = r.cooldown_minutes ?? 0;
      document.getElementById("risk-sqoff-time").value = r.auto_square_off_time ?? "15:15";
      document.getElementById("risk-bid-ask").checked = Boolean(r.use_bid_ask_fill);
      document.getElementById("risk-scale-out").checked = Boolean(r.auto_scale_out);
      document.getElementById("risk-auto-exit").checked = Boolean(r.auto_exit_on_max_loss);
      document.getElementById("risk-reset-kill").checked = false;
      document.getElementById("modal-risk").classList.remove("hidden");
    });

    document.getElementById("close-risk-modal")?.addEventListener("click", () => {
      document.getElementById("modal-risk").classList.add("hidden");
    });

    document.getElementById("risk-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await apiFetch("/api/trading/risk", {
          method: "PUT",
          body: JSON.stringify({
            daily_max_loss: Number(document.getElementById("risk-max-loss").value),
            daily_profit_lock: Number(document.getElementById("risk-profit-lock").value || 0),
            max_open_lots: Number(document.getElementById("risk-max-lots").value),
            max_trades_per_day: Number(document.getElementById("risk-max-trades").value || 50),
            slippage_pct: Number(document.getElementById("risk-slippage").value || 0),
            cooldown_minutes: Number(document.getElementById("risk-cooldown").value || 0),
            auto_square_off_time: document.getElementById("risk-sqoff-time").value.trim() || "15:15",
            use_bid_ask_fill: document.getElementById("risk-bid-ask").checked,
            auto_scale_out: document.getElementById("risk-scale-out").checked,
            auto_exit_on_max_loss: document.getElementById("risk-auto-exit").checked,
            reset_kill_switch: document.getElementById("risk-reset-kill").checked,
          }),
        });
        document.getElementById("modal-risk").classList.add("hidden");
        showToast("Risk settings saved", "success");
        await this.refreshPortfolio();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  }

  _bindInstrumentPicker() {
    let activeSeg = "ALL";
    const modal = document.getElementById("modal-instruments");
    const searchInput = document.getElementById("inst-search-input");
    const listEl = document.getElementById("inst-list");

    const loadList = async () => {
      try {
        const q = searchInput?.value || "";
        const res = await apiFetch(`/api/market/instruments?q=${encodeURIComponent(q)}&segment=${encodeURIComponent(activeSeg)}`);
        const items = res.items || [];
        listEl.innerHTML = items
          .map((it) => `
            <button type="button" data-underlying="${it.underlying}" data-name="${it.name}" class="w-full py-2.5 px-3 flex items-center justify-between hover:bg-slate-800/70 text-left transition">
              <div>
                <div class="text-xs font-bold text-white">${it.name}</div>
                <div class="text-[10px] text-slate-400 mono">${it.underlying}</div>
              </div>
              <div class="text-right">
                <span class="px-2 py-0.5 rounded bg-slate-800 text-[10px] text-blue-300 font-semibold">${it.segment}</span>
                <div class="text-[10px] text-slate-400 mt-0.5">Lot: ${it.lot_size}</div>
              </div>
            </button>
          `)
          .join("");
      } catch {}
    };

    document.getElementById("card-instrument-picker")?.addEventListener("click", () => {
      modal?.classList.remove("hidden");
      loadList();
      searchInput?.focus();
    });
    document.getElementById("close-inst-modal")?.addEventListener("click", () => modal?.classList.add("hidden"));
    searchInput?.addEventListener("input", () => loadList());

    document.querySelectorAll(".seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        activeSeg = btn.dataset.seg;
        document.querySelectorAll(".seg-btn").forEach((b) => {
          b.className = b === btn
            ? "seg-btn px-2.5 py-1 rounded-lg text-xs font-semibold bg-blue-600 text-white"
            : "seg-btn px-2.5 py-1 rounded-lg text-xs font-semibold bg-slate-800 text-slate-300";
        });
        loadList();
      });
    });

    listEl?.addEventListener("click", async (e) => {
      const btn = e.target.closest("button[data-underlying]");
      if (!btn) return;
      const underlying = btn.dataset.underlying;
      const name = btn.dataset.name;
      modal?.classList.add("hidden");
      try {
        const res = await apiFetch("/api/market/underlying", {
          method: "POST",
          body: JSON.stringify({ underlying }),
        });
        document.getElementById("hdr-underlying-name").textContent = name;
        document.getElementById("expiry-select").innerHTML = "";
        document.getElementById("scalp-ce-select").innerHTML = "";
        document.getElementById("scalp-pe-select").innerHTML = "";
        document.getElementById("chart-symbol-select").innerHTML = `<option value="${res.query_symbol}">${name}</option>`;
        this.scalpCeStrike = null;
        this.scalpPeStrike = null;
        this.chart.primary.loadSymbol(res.query_symbol, this.chart.resolution);
        showToast(`Switched market to ${name} (Lot: ${res.lot_size})`, "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  }

  _bindBasket() {
    this.basketLegs = [];

    const buildTemplate = (type) => {
      const chain = this.lastSnap?.chain;
      const atm = this.lastSnap?.atm_strike;
      if (!chain || !atm) return showToast("Connect Fyers or start Replay to load Option Chain", "info");
      const findLeg = (strike, optType) => {
        const r = chain.find((x) => x.strike === strike);
        return r ? r[optType] : null;
      };
      const legs = [];
      if (type === "STRADDLE") {
        const ce = findLeg(atm, "CE");
        const pe = findLeg(atm, "PE");
        if (ce) legs.push({ ...ce, side: "SELL", lots: 1 });
        if (pe) legs.push({ ...pe, side: "SELL", lots: 1 });
      } else if (type === "CONDOR") {
        const sc = findLeg(atm + 100, "CE");
        const bc = findLeg(atm + 250, "CE");
        const sp = findLeg(atm - 100, "PE");
        const bp = findLeg(atm - 250, "PE");
        if (bc) legs.push({ ...bc, side: "BUY", lots: 1 });
        if (bp) legs.push({ ...bp, side: "BUY", lots: 1 });
        if (sc) legs.push({ ...sc, side: "SELL", lots: 1 });
        if (sp) legs.push({ ...sp, side: "SELL", lots: 1 });
      } else if (type === "BULLCALL") {
        const lc = findLeg(atm, "CE");
        const sc = findLeg(atm + 150, "CE");
        if (lc) legs.push({ ...lc, side: "BUY", lots: 1 });
        if (sc) legs.push({ ...sc, side: "SELL", lots: 1 });
      }
      this.basketLegs = legs;
      this._renderBasketAndPayoff();
    };

    document.getElementById("tpl-straddle")?.addEventListener("click", () => buildTemplate("STRADDLE"));
    document.getElementById("tpl-condor")?.addEventListener("click", () => buildTemplate("CONDOR"));
    document.getElementById("tpl-bullcall")?.addEventListener("click", () => buildTemplate("BULLCALL"));

    document.getElementById("btn-exec-basket")?.addEventListener("click", async () => {
      if (!this.basketLegs.length) return showToast("Select a strategy template first", "info");
      try {
        const res = await apiFetch("/api/trading/basket", {
          method: "POST",
          body: JSON.stringify({
            legs: this.basketLegs.map((l) => ({
              strike: l.strike,
              option_type: l.option_type,
              expiry: l.expiry,
              side: l.side,
              lots: l.lots,
              symbol: l.symbol,
            })),
          }),
        });
        audioAlerts.playOrderFill();
        showToast(`Executed ${res.executed_count} basket legs`, "success");
        await Promise.all([this.positions.refresh(), this.refreshPortfolio(), this.journal.refresh()]);
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  }

  async _renderBasketAndPayoff() {
    const listEl = document.getElementById("basket-legs-list");
    if (listEl) {
      if (this.basketLegs.length === 0) {
        listEl.innerHTML = '<div class="text-zinc-500 py-4 text-center">Click Straddle, Iron Condor, or Bull Call above to build legs.</div>';
      } else {
        listEl.innerHTML = this.basketLegs
          .map((l) => `
            <div class="flex items-center justify-between p-2.5 rounded-lg bg-[#0b0b0e] border border-zinc-800">
              <div>
                <span class="px-1.5 py-0.5 rounded text-[10px] font-bold ${l.side === "BUY" ? "bg-emerald-600/20 text-emerald-400" : "bg-rose-600/20 text-rose-400"}">${l.side}</span>
                <strong class="text-white ml-1.5">${l.strike} ${l.option_type}</strong>
              </div>
              <div class="tabular-nums text-zinc-300">${l.lots}L @ ₹${Number(l.ltp || 0).toFixed(2)}</div>
            </div>
          `)
          .join("");
      }
    }
    if (this.basketLegs.length > 0) {
      try {
        const prev = await apiFetch("/api/trading/basket/preview", {
          method: "POST",
          body: JSON.stringify({
            legs: this.basketLegs.map((l) => ({
              strike: l.strike, option_type: l.option_type, expiry: l.expiry, side: l.side, lots: l.lots, symbol: l.symbol,
            })),
          }),
        });
        document.getElementById("basket-margin").textContent = fmtINR(prev.total_margin);
        document.getElementById("basket-hedge-badge")?.classList.toggle("hidden", !prev.hedge_applied);
      } catch {}
    }
    const legsForPayoff = this.basketLegs.length > 0 ? this.basketLegs : this.positions.positions;
    renderPayoffChart("payoff-canvas", legsForPayoff, this.lastSnap?.spot?.ltp || 0);
  }

  _bindScalper() {
    const prefs = loadPrefs();
    this.scalpLots = Number(prefs.scalpLots || 1);
    this.scalpLotSize = 75;
    this.scalpCeStrike = prefs.scalpCeStrike ? Number(prefs.scalpCeStrike) : null;
    this.scalpPeStrike = prefs.scalpPeStrike ? Number(prefs.scalpPeStrike) : null;
    this.atmCe = null;
    this.atmPe = null;

    const bar = document.getElementById("power-scalper-bar");
    const chartCol = document.getElementById("terminal-chart-col");
    const applyScalperLayout = (hidden) => {
      bar?.classList.toggle("hidden", hidden);
      if (chartCol) {
        chartCol.className = hidden
          ? "lg:col-span-12 pro-card overflow-hidden"
          : "lg:col-span-8 pro-card overflow-hidden";
      }
      requestAnimationFrame(() => this.chart.chart?.timeScale().fitContent());
    };
    if (prefs.scalperHidden) applyScalperLayout(true);

    const slInput = document.getElementById("scalp-sl-pts");
    const tgtInput = document.getElementById("scalp-tgt-pts");
    const tslInput = document.getElementById("scalp-tsl-pts");
    if (slInput && prefs.scalpSlPts) slInput.value = prefs.scalpSlPts;
    if (tgtInput && prefs.scalpTgtPts) tgtInput.value = prefs.scalpTgtPts;
    if (tslInput && prefs.scalpTslPts) tslInput.value = prefs.scalpTslPts;
    slInput?.addEventListener("input", () => savePref("scalpSlPts", slInput.value));
    tgtInput?.addEventListener("input", () => savePref("scalpTgtPts", tgtInput.value));
    tslInput?.addEventListener("input", () => savePref("scalpTslPts", tslInput.value));

    const ceLotsIn = document.getElementById("scalp-ce-lots");
    const peLotsIn = document.getElementById("scalp-pe-lots");
    if (ceLotsIn && prefs.scalpCeLots) ceLotsIn.value = prefs.scalpCeLots;
    if (peLotsIn && prefs.scalpPeLots) peLotsIn.value = prefs.scalpPeLots;

    const syncLotSteppers = () => {
      const ceL = Math.max(1, Number(ceLotsIn?.value || 1));
      const peL = Math.max(1, Number(peLotsIn?.value || 1));
      savePref("scalpCeLots", ceL);
      savePref("scalpPeLots", peL);
      const ceQ = document.getElementById("scalp-ce-qty");
      const peQ = document.getElementById("scalp-pe-qty");
      if (ceQ) ceQ.textContent = String(ceL * this.scalpLotSize);
      if (peQ) peQ.textContent = String(peL * this.scalpLotSize);
      const ceM = document.getElementById("scalp-ce-margin");
      const peM = document.getElementById("scalp-pe-margin");
      if (ceM && this.atmCe) ceM.textContent = fmtINR(this.atmCe.ltp * ceL * this.scalpLotSize);
      if (peM && this.atmPe) peM.textContent = fmtINR(this.atmPe.ltp * peL * this.scalpLotSize);
    };
    this._syncScalpLots = syncLotSteppers;

    document.getElementById("scalp-ce-dec")?.addEventListener("click", () => {
      if (ceLotsIn) ceLotsIn.value = Math.max(1, Number(ceLotsIn.value || 1) - 1);
      syncLotSteppers();
    });
    document.getElementById("scalp-ce-inc")?.addEventListener("click", () => {
      if (ceLotsIn) ceLotsIn.value = Math.min(200, Number(ceLotsIn.value || 1) + 1);
      syncLotSteppers();
    });
    document.getElementById("scalp-pe-dec")?.addEventListener("click", () => {
      if (peLotsIn) peLotsIn.value = Math.max(1, Number(peLotsIn.value || 1) - 1);
      syncLotSteppers();
    });
    document.getElementById("scalp-pe-inc")?.addEventListener("click", () => {
      if (peLotsIn) peLotsIn.value = Math.min(200, Number(peLotsIn.value || 1) + 1);
      syncLotSteppers();
    });
    ceLotsIn?.addEventListener("input", syncLotSteppers);
    peLotsIn?.addEventListener("input", syncLotSteppers);

    document.getElementById("btn-toggle-scalper")?.addEventListener("click", () => {
      const hidden = !bar?.classList.contains("hidden");
      applyScalperLayout(hidden);
      savePref("scalperHidden", hidden);
    });

    document.getElementById("scalp-ce-select")?.addEventListener("change", (e) => {
      this.scalpCeStrike = Number(e.target.value);
      savePref("scalpCeStrike", this.scalpCeStrike);
      if (this.chart.layoutMode !== "1x" && this.lastSnap?.chain) {
        const r = this.lastSnap.chain.find((x) => x.strike === this.scalpCeStrike);
        if (r?.CE?.symbol) this.chart.secondary.loadSymbol(r.CE.symbol, this.chart.resolution);
      }
    });
    document.getElementById("scalp-pe-select")?.addEventListener("change", (e) => {
      this.scalpPeStrike = Number(e.target.value);
      savePref("scalpPeStrike", this.scalpPeStrike);
      if (this.chart.layoutMode === "3x" && this.lastSnap?.chain) {
        const r = this.lastSnap.chain.find((x) => x.strike === this.scalpPeStrike);
        if (r?.PE?.symbol) this.chart.tertiary.loadSymbol(r.PE.symbol, this.chart.resolution);
      }
    });

    document.getElementById("btn-scalp-exit-all")?.addEventListener("click", async () => {
      document.getElementById("btn-exit-all")?.click();
    });

    const fireScalp = async (leg, side, lots) => {
      if (!leg) return showToast("Wait for live Fyers option data", "error");
      const slPts = Number(slInput?.value || 0);
      const tgtPts = Number(tgtInput?.value || 0);
      const tslPts = Number(tslInput?.value || 0);
      const ltp = Number(leg.ltp || 0);
      const sl_price = slPts > 0 ? (side === "BUY" ? Math.max(0.05, ltp - slPts) : ltp + slPts) : null;
      const target_price = tgtPts > 0 ? (side === "BUY" ? ltp + tgtPts : Math.max(0.05, ltp - tgtPts)) : null;
      const tsl_offset = tslPts > 0 ? tslPts : null;

      try {
        const order = await apiFetch("/api/trading/orders", {
          method: "POST",
          body: JSON.stringify({
            strike: leg.strike,
            option_type: leg.option_type,
            expiry: leg.expiry,
            symbol: leg.symbol,
            side,
            order_type: "MARKET",
            lots,
            sl_price,
            target_price,
            tsl_offset,
          }),
        });
        showToast(`Scalp ${order.side} ${order.strike} ${order.option_type} (${order.status})`, "success");
        this.positions.refresh();
        this.refreshPortfolio();
        this.journal.refresh();
      } catch (err) {
        showToast(err.message, "error");
      }
    };

    document.getElementById("btn-scalp-buy-ce")?.addEventListener("click", () => fireScalp(this.atmCe, "BUY", Math.max(1, Number(ceLotsIn?.value || 1))));
    document.getElementById("btn-scalp-sell-ce")?.addEventListener("click", () => fireScalp(this.atmCe, "SELL", Math.max(1, Number(ceLotsIn?.value || 1))));
    document.getElementById("btn-scalp-buy-pe")?.addEventListener("click", () => fireScalp(this.atmPe, "BUY", Math.max(1, Number(peLotsIn?.value || 1))));
    document.getElementById("btn-scalp-sell-pe")?.addEventListener("click", () => fireScalp(this.atmPe, "SELL", Math.max(1, Number(peLotsIn?.value || 1))));
  }

  _bindKeyboardShortcuts() {
    document.addEventListener("keydown", async (e) => {
      if (e.key === "Escape") {
        const modals = ["modal-instruments", "modal-order", "modal-fyers", "modal-risk", "modal-sl", "modal-reset-confirm"];
        const anyOpen = modals.some((id) => !document.getElementById(id)?.classList.contains("hidden"));
        if (anyOpen) {
          modals.forEach((id) => document.getElementById(id)?.classList.add("hidden"));
        } else {
          try {
            const res = await apiFetch("/api/trading/orders/cancel-all", { method: "POST" });
            if (res.cancelled_orders > 0) {
              showToast(`Cancelled ${res.cancelled_orders} pending orders (Esc)`, "info");
              this.positions.refresh();
            }
          } catch {}
        }
        return;
      }
      const tag = (e.target?.tagName || "").toUpperCase();
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      if (e.key === "b" || e.key === "B") this.orderPanel.setSide("BUY");
      if (e.key === "s" || e.key === "S") this.orderPanel.setSide("SELL");
    });
  }

  onWsStatus(connected) {
    const dot = document.getElementById("ws-status-dot");
    if (!dot) return;
    if (!connected) {
      dot.className = "w-2 h-2 rounded-full bg-red-500 animate-pulse";
    }
  }

  onMarketSnapshot(snap) {
    if (!snap) return;

    const pill = document.getElementById("btn-fyers-pill");
    const dot = document.getElementById("ws-status-dot");
    const badge = document.getElementById("feed-badge");
    const banner = document.getElementById("fyers-connect-banner");
    const bannerMsg = document.getElementById("fyers-banner-msg");

    if (snap.connected) {
      const isReplay = snap.mode === "replay";
      pill.className = isReplay
        ? "flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-semibold bg-amber-500/15 text-amber-300 border border-amber-500/30"
        : "flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-semibold bg-emerald-500/15 text-emerald-300 border border-emerald-500/30";
      dot.className = isReplay
        ? "w-2 h-2 rounded-full bg-amber-400 animate-pulse"
        : "w-2 h-2 rounded-full bg-emerald-400 animate-pulse";
      badge.textContent = isReplay ? "REPLAY MODE" : "FYERS LIVE";
      banner?.classList.add("hidden");
      document.getElementById("stale-badge")?.classList.toggle("hidden", !snap.stale);
    } else {
      pill.className = "flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-semibold bg-amber-500/15 text-amber-300 border border-amber-500/30 hover:bg-amber-500/25 transition";
      dot.className = "w-2 h-2 rounded-full bg-amber-400";
      const isExpired = Boolean(snap.error && String(snap.error).toLowerCase().includes("expir"));
      badge.textContent = isExpired ? "TOKEN EXPIRED — RECONNECT" : (snap.configured ? "CONNECT FYERS" : "SETUP FYERS");
      banner?.classList.remove("hidden");
      document.getElementById("stale-badge")?.classList.add("hidden");
      if (bannerMsg && snap.error) {
        bannerMsg.textContent = isExpired
          ? "Fyers Token Expired — click Connect Fyers OAuth to reconnect for today."
          : `${snap.error}. Real-time Spot, Option Chain & Charts stream directly from Fyers API v3.`;
      }
    }

    if (snap.spot) {
      const spotEl = document.getElementById("hdr-spot");
      const chgEl = document.getElementById("hdr-spot-chg");
      spotEl.textContent = Number(snap.spot.ltp).toFixed(2);
      const chg = Number(snap.spot.change || 0);
      const pct = Number(snap.spot.change_pct || 0);
      chgEl.textContent = `${chg >= 0 ? "+" : ""}${chg.toFixed(2)} (${pct.toFixed(2)}%)`;
      chgEl.className = `text-[11px] font-semibold ${chg >= 0 ? "text-up" : "text-down"}`;
    }
    if (snap.atm_strike) document.getElementById("hdr-atm").textContent = String(snap.atm_strike);
    if (snap.pcr != null) document.getElementById("hdr-pcr").textContent = String(snap.pcr);
    const stradEl = document.getElementById("hdr-straddle");
    const vixEl = document.getElementById("hdr-vix");
    if (stradEl) stradEl.textContent = snap.atm_straddle != null ? `₹${Number(snap.atm_straddle).toFixed(1)}` : "--";
    if (vixEl) vixEl.textContent = snap.india_vix != null ? String(snap.india_vix) : "--";

    this.lastSnap = snap;
    if (snap.lot_size) this.scalpLotSize = snap.lot_size;
    if (Array.isArray(snap.chain) && snap.chain.length > 0) {
      const ceSel = document.getElementById("scalp-ce-select");
      const peSel = document.getElementById("scalp-pe-select");
      const atmStrike = snap.atm_strike || snap.chain[0].strike;
      if (ceSel && ceSel.options.length === 0) {
        ceSel.innerHTML = snap.chain.map((r) => `<option value="${r.strike}">${r.strike} CE</option>`).join("");
        ceSel.value = String(this.scalpCeStrike || atmStrike);
      }
      if (peSel && peSel.options.length === 0) {
        peSel.innerHTML = snap.chain.map((r) => `<option value="${r.strike}">${r.strike} PE</option>`).join("");
        peSel.value = String(this.scalpPeStrike || atmStrike);
      }
      const ceTargetStrike = Number(ceSel?.value || atmStrike);
      const peTargetStrike = Number(peSel?.value || atmStrike);
      const ceRow = snap.chain.find((r) => r.strike === ceTargetStrike) || snap.chain.find((r) => r.is_atm);
      const peRow = snap.chain.find((r) => r.strike === peTargetStrike) || snap.chain.find((r) => r.is_atm);
      if (ceRow?.CE) {
        this.atmCe = ceRow.CE;
        const ceLbl = document.getElementById("scalp-ce-label");
        const ceBid = document.getElementById("scalp-ce-bid");
        const ceAsk = document.getElementById("scalp-ce-ask");
        if (ceLbl) ceLbl.textContent = `₹${Number(ceRow.CE.ltp).toFixed(2)}`;
        if (ceBid) ceBid.textContent = Number(ceRow.CE.bid || ceRow.CE.ltp).toFixed(2);
        if (ceAsk) ceAsk.textContent = Number(ceRow.CE.ask || ceRow.CE.ltp).toFixed(2);
      }
      if (peRow?.PE) {
        this.atmPe = peRow.PE;
        const peLbl = document.getElementById("scalp-pe-label");
        const peBid = document.getElementById("scalp-pe-bid");
        const peAsk = document.getElementById("scalp-pe-ask");
        if (peLbl) peLbl.textContent = `₹${Number(peRow.PE.ltp).toFixed(2)}`;
        if (peBid) peBid.textContent = Number(peRow.PE.bid || peRow.PE.ltp).toFixed(2);
        if (peAsk) peAsk.textContent = Number(peRow.PE.ask || peRow.PE.ltp).toFixed(2);
      }
      this._syncScalpLots?.();
    }

    const totalOi = (snap.total_ce_oi || 0) + (snap.total_pe_oi || 0);
    if (totalOi > 0) {
      const cePct = Math.round((snap.total_ce_oi / totalOi) * 100);
      const ceBar = document.getElementById("oi-bar-ce-pct");
      const peBar = document.getElementById("oi-bar-pe-pct");
      if (ceBar) ceBar.style.width = `${cePct}%`;
      if (peBar) peBar.style.width = `${100 - cePct}%`;
    }

    const expSel = document.getElementById("expiry-select");
    if (expSel && Array.isArray(snap.expiries) && snap.expiries.length > 0 && expSel.options.length === 0) {
      expSel.innerHTML = snap.expiries
        .map((ex) => `<option value="${ex.expiry}" ${ex.expiry === snap.expiry_ts ? "selected" : ""}>${ex.date}</option>`)
        .join("");
    }

    this.optionChain.render(snap);
    this.orderPanel.onSnapshot(snap);
    this.positions.onSnapshot(snap);
    const liveMtmEl = document.getElementById("scalp-live-mtm");
    const posMtmEl = document.getElementById("pos-total-mtm");
    if (liveMtmEl && posMtmEl) {
      liveMtmEl.textContent = posMtmEl.textContent;
      liveMtmEl.className = posMtmEl.className;
    }
    this.chart.onSnapshot(snap, this.atmCe, this.atmPe);
  }

  async refreshPortfolio() {
    try {
      const p = await apiFetch("/api/trading/portfolio");
      document.getElementById("hdr-avail-margin").textContent = fmtINR(p.available_margin);
      document.getElementById("hdr-blocked-margin").textContent = fmtINR(p.blocked_margin);
      document.getElementById("hdr-charges").textContent = fmtINR(p.total_charges);
      const pnlEl = document.getElementById("hdr-day-pnl");
      pnlEl.textContent = fmtINR(p.net_day_pnl);
      pnlEl.className = `text-xs font-bold mt-0.5 block ${p.net_day_pnl >= 0 ? "text-up" : "text-down"}`;

      const ksBadge = document.getElementById("kill-switch-badge");
      if (ksBadge) {
        ksBadge.classList.toggle("hidden", !p.risk?.kill_switch_triggered);
      }
    } catch {
      // Handled by apiFetch
    }
  }
}

document.addEventListener("DOMContentLoaded", () => {
  const app = new TerminalApp();
  app.init();
});
