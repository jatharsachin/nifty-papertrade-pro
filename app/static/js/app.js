import { apiFetch, fmtINR, loadPrefs, savePref, showToast } from "./api.js";
import { ChartController } from "./chart.js";
import { JournalController } from "./journal.js";
import { OptionChainController } from "./option_chain.js";
import { OrderPanelController } from "./order_panel.js";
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
      journal: document.getElementById("view-journal"),
      storage: document.getElementById("view-storage"),
    };
    const navs = {
      terminal: document.getElementById("nav-terminal"),
      chain: document.getElementById("nav-chain"),
      positions: document.getElementById("nav-positions"),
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
      const s = await apiFetch("/api/trading/storage-info");
      document.getElementById("st-db-path").textContent = s.db_path;
      document.getElementById("st-db-size").textContent = `${s.size_kb} KB`;
      document.getElementById("st-orders").textContent = String(s.orders_count);
      document.getElementById("st-trades").textContent = String(s.closed_trades_count);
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

    document.getElementById("btn-reset-acct")?.addEventListener("click", async () => {
      try {
        await apiFetch("/api/trading/reset-account", { method: "POST" });
        showToast("Paper account reset to ₹10,00,000", "success");
        await Promise.all([
          this.positions.refresh(),
          this.refreshPortfolio(),
          this.journal.refresh(),
        ]);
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
      document.getElementById("risk-max-lots").value = r.max_open_lots ?? 50;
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
            max_open_lots: Number(document.getElementById("risk-max-lots").value),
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
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        document.getElementById("modal-instruments")?.classList.add("hidden");
        document.getElementById("modal-order")?.classList.add("hidden");
        document.getElementById("modal-fyers")?.classList.add("hidden");
        document.getElementById("modal-risk")?.classList.add("hidden");
        document.getElementById("modal-sl")?.classList.add("hidden");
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
      pill.className = "flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-semibold bg-emerald-500/15 text-emerald-300 border border-emerald-500/30";
      dot.className = "w-2 h-2 rounded-full bg-emerald-400 animate-pulse";
      badge.textContent = "FYERS LIVE";
      banner?.classList.add("hidden");
    } else {
      pill.className = "flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-semibold bg-amber-500/15 text-amber-300 border border-amber-500/30 hover:bg-amber-500/25 transition";
      dot.className = "w-2 h-2 rounded-full bg-amber-400";
      badge.textContent = snap.configured ? "CONNECT FYERS" : "SETUP FYERS .ENV";
      banner?.classList.remove("hidden");
      if (bannerMsg && snap.error) {
        bannerMsg.textContent = `${snap.error}. Real-time NIFTY Spot, Option Chain & Charts stream directly from Fyers API v3 (no mock data).`;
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
