import {bindWorkspace, updateWorkspace} from "./workspace.js";
import { scopePreferences, apiFetch, escapeHTML, fmtPrice, fmtINR, loadPrefs, savePref, showToast, syncOptions } from "./api.js";
import { audioAlerts } from "./audio.js";
import { ChartController } from "./chart.js";
import { JournalController } from "./journal.js";
import { OptionChainController } from "./option_chain.js?v=20261215d";
import { OrderPanelController } from "./order_panel.js?v=20261215c";
import { renderPayoffChart } from "./payoff.js";
import { PositionsController } from "./positions.js?v=20261215c";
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
      onOrderPlaced: (order) => {
        if (order.status === "FILLED") audioAlerts.playOrderFill();
        document.getElementById("modal-order")?.classList.add("hidden");
        this.positions.refresh();
        this.refreshPortfolio();
        this.journal.refresh();
      },
    });
    this.optionChain = new OptionChainController({
      onSelectOrder: (contract) => {
        if (this.lastSnap?.stale || !contract.ltp) return showToast("Wait for a fresh quote", "error");
        this.orderPanel.selectContract({ ...this.orderPanel.legs.find(l => l.symbol === contract.symbol), ...contract });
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

  async init(account) {
    document.getElementById("account-name").textContent = account.username + " · " + (account.plan === "pro" ? "Pro" : "Standard");
    audioAlerts.enabled = loadPrefs().audioEnabled !== false;
    this.activeTab = "terminal";
    this._bindDialogs();
    this._bindTabs();
    this._bindHeaderActions();

    this._bindBasket();
    this._bindScalper();
    this._bindKeyboardShortcuts();
    this.chart.init();
    bindWorkspace(this);

    const prefs = loadPrefs();
    if (prefs.activeTab && prefs.activeTab !== "terminal") {
      this.switchMainTab(prefs.activeTab);
      if (prefs.activeTab === "journal") this.journal.refresh();
      if (prefs.activeTab === "storage") this.refreshStorage();
    }

    window.addEventListener("message", async (evt) => {
      if (evt.origin === location.origin && evt.data?.type === "fyers_connected") {
        document.getElementById("modal-fyers")?.classList.add("hidden");
        showToast("Fyers API Connected! Waiting for live quotes…", "success");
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
    const reconcile = async () => {
      if (this.refreshing) return;
      if (document.hidden) return this.positions.refresh();
      this.refreshing = true;
      try {
        await Promise.all([this.refreshPortfolio(), this.positions.refresh()]);
        if (this.activeTab === "journal") await this.journal.refresh();
      } finally {
        this.refreshing = false;
      }
    };
    setInterval(reconcile, 3000);
    document.addEventListener("visibilitychange", reconcile);
    setInterval(() => {
      if (this.lastSnap?.connected && !this.lastSnap.history && !this.lastSnap.stale &&
          performance.now() - this.receivedAt > (this.lastSnap.stale_after ?? 5) * 1000) {
        this.onMarketSnapshot({ ...this.lastSnap, stale: true });
      }
    }, 1000);
  }

  _bindDialogs() {
    for (const modal of document.querySelectorAll('[id^="modal-"]')) {
      modal.setAttribute("role", "dialog");
      modal.setAttribute("aria-modal", "true");
      modal.setAttribute("aria-label", modal.querySelector("h3")?.textContent || "Order ticket");
      let previous;
      new MutationObserver(() => {
        const open = !modal.classList.contains("hidden");
        for (const el of document.querySelectorAll(".topbar, .workspace")) el.inert = open;
        if (open) {
          previous = document.activeElement;
          modal.querySelector('input:not([type="hidden"]), select, button[type="submit"]')?.focus();
        } else previous?.focus();
      }).observe(modal, { attributes: true, attributeFilter: ["class"] });
      modal.addEventListener("click", (e) => {
        if (e.target === modal) modal.classList.add("hidden");
      });
    }
  }

  _bindTabs() {
    document.getElementById("nav-terminal")?.addEventListener("click", () => this.switchMainTab("terminal"));
    document.getElementById("nav-chain")?.addEventListener("click", () => this.switchMainTab("chain"));
    for (const tab of ["positions", "orders"]) {
      document.getElementById("nav-" + tab)?.addEventListener("click", () => {
        this.switchMainTab(tab);
        this.positions.refresh();
      });
    }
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

    for (const [id, tab] of [["pos-tab-active", "positions"], ["pos-tab-orders", "orders"]]) {
      document.getElementById(id)?.addEventListener("click", () => {
        if (["positions", "orders"].includes(this.activeTab)) this.switchMainTab(tab);
        else this.showBookPanel(tab);
      });
    }
  }

  showBookPanel(tab) {
    for (const [id, panel] of [["pos-tab-active", "positions"], ["pos-tab-orders", "orders"]]) {
      const selected = panel === tab;
      const button = document.getElementById(id);
      button.className = "px-3 py-1.5 rounded-lg text-xs font-semibold " +
        (selected ? "bg-blue-600 text-white" : "text-slate-300 hover:bg-slate-800");
      button.setAttribute("aria-pressed", String(selected));
      document.getElementById("panel-" + panel).classList.toggle("hidden", !selected);
    }
  }

  switchMainTab(tab) {
    if (!["terminal", "positions", "orders", "chain", "basket", "storage", "journal"].includes(tab)) tab = "terminal";
    if (tab !== this.activeTab) window.scrollTo(0, 0);
    this.activeTab = tab;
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
      orders: document.getElementById("nav-orders"),
      basket: document.getElementById("nav-basket"),
      journal: document.getElementById("nav-journal"),
      storage: document.getElementById("nav-storage"),
    };
    for (const k of Object.keys(views)) {
      views[k]?.classList.toggle("hidden", k !== tab);
    }
    for (const k of Object.keys(navs)) {
      navs[k]?.classList.toggle("active", k === tab);
      if (k === tab) navs[k]?.setAttribute("aria-current", "page");
      else navs[k]?.removeAttribute("aria-current");
    }
    if (tab === "chain" && this.lastSnap) this.optionChain.render(this.lastSnap);
    const posCard = document.getElementById("positions-orders-card");
    if (posCard) {
      const bookTab = tab === "positions" || tab === "orders";
      posCard.classList.toggle("hidden", !bookTab && tab !== "terminal" && tab !== "chain");
      if (bookTab) this.showBookPanel(tab);
    }
    if (tab === "terminal") {
      requestAnimationFrame(() => this.chart.chart?.timeScale().fitContent());
    }
  }

  async refreshStorage() {
    const remove = document.getElementById("remove-fyers");
    const broker = await apiFetch("/api/market/fyers/status");
    remove.classList.toggle("hidden", !broker.configured);
    remove.onclick = async () => {
      if (!confirm("Remove your saved FYERS connection from PaperTrade?")) return;
      try {
        await apiFetch("/api/market/fyers/config",{method:"DELETE"});
        remove.classList.add("hidden");
        showToast("FYERS disconnected");
      } catch (err) {showToast(err.message,"error");}
    };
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
    const modal = document.getElementById("modal-fyers");
    const badge = document.getElementById("fyers-modal-badge");
    const detail = document.getElementById("fyers-modal-detail");
    const dailyBox = document.getElementById("fyers-daily-connect-box");
    const dailyBtn = document.getElementById("btn-fyers-daily-connect");
    const credsSection = document.getElementById("fyers-credentials-section");
    const redirectInput = document.getElementById("fyers-redirect-uri");

    modal?.classList.remove("hidden");
    badge.textContent = "Checking…";
    badge.className = "px-2 py-0.5 rounded-full text-[11px] font-semibold bg-slate-800 text-slate-300";
    detail.textContent = "Checking Fyers API status…";

    try {
      const status = await apiFetch("/api/market/fyers/status");
      redirectInput.value =
        status.redirect_uri || `${window.location.origin}/api/market/fyers/callback`;

      if (!status.enabled) {
        badge.textContent = "Disabled on Server";
        badge.className = "px-2 py-0.5 rounded-full text-[11px] font-semibold bg-amber-950/70 text-amber-300 border border-amber-700/50";
        detail.textContent = "Set ENABLE_FYERS=true and a valid BROKER_KEY in .env, then restart the server to enable Fyers API.";
        dailyBox.classList.add("hidden");
        credsSection.classList.add("hidden");
        return;
      }

      if (status.configured) {
        dailyBox.classList.remove("hidden");
        credsSection.classList.add("hidden");
        const expText = status.expires_at
          ? new Date(status.expires_at).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" })
          : "";

        if (status.connected) {
          badge.textContent = "Connected Today";
          badge.className = "px-2 py-0.5 rounded-full text-[11px] font-semibold bg-emerald-950/70 text-emerald-300 border border-emerald-700/50";
          detail.textContent = `App ID ${status.app_id_masked || "saved"} is active.${expText ? ` Valid until ${expText}.` : ""}`;
          dailyBtn.textContent = "Re-authorize Fyers";
        } else if (status.expired) {
          badge.textContent = "Token Expired";
          badge.className = "px-2 py-0.5 rounded-full text-[11px] font-semibold bg-amber-950/70 text-amber-300 border border-amber-700/50";
          detail.textContent = `App ID ${status.app_id_masked || "saved"} needs today's Fyers login to resume live market data.`;
          dailyBtn.textContent = "Reconnect Fyers Today";
        } else {
          badge.textContent = "Ready to Connect";
          badge.className = "px-2 py-0.5 rounded-full text-[11px] font-semibold bg-blue-950/70 text-blue-300 border border-blue-700/50";
          detail.textContent = `App ID ${status.app_id_masked || "saved"} is configured. Click below to sign in to Fyers for today.`;
          dailyBtn.textContent = "Connect Fyers for Today";
        }
      } else {
        badge.textContent = "Not Configured";
        badge.className = "px-2 py-0.5 rounded-full text-[11px] font-semibold bg-slate-800 text-slate-300";
        detail.textContent = "Save your Fyers App ID and Secret ID once, then connect daily with one click.";
        dailyBox.classList.add("hidden");
        credsSection.classList.remove("hidden");
      }
    } catch (err) {
      badge.textContent = "Error";
      badge.className = "px-2 py-0.5 rounded-full text-[11px] font-semibold bg-red-950/70 text-red-300";
      detail.textContent = err.message || "Unable to load Fyers status.";
    }
  }

  async _launchFyersOAuth(credentials = null) {
    // Reserve the popup during the click, before awaiting network requests.
    const popup = window.open("about:blank", "_blank", "width=520,height=680");
    try {
      if (this.lastSnap && this.lastSnap.mode !== "fyers") {
        await apiFetch("/api/market/replay/stop", { method: "POST" });
      }
      const data = credentials
        ? await apiFetch("/api/market/fyers/config", {method:"POST", body:JSON.stringify(credentials)})
        : await apiFetch("/api/market/fyers/login-url");
      if (!data.url) throw Error("FYERS login URL unavailable. Check the API setup.");
      document.getElementById("fyers-secret-id").value = "";
      if (!popup || popup.closed) {
        window.location.assign(data.url);
        return;
      }
      popup.location.replace(data.url);
      await this._connectFyers();
    } catch (err) {
      popup?.close();
      document.getElementById("fyers-modal-detail").textContent = err.message;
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
    document.getElementById("btn-fyers-api")?.addEventListener("click", () => this._connectFyers());
    document.getElementById("btn-connect-fyers-main")?.addEventListener("click", () => this._connectFyers());
    document.getElementById("btn-fyers-daily-connect")?.addEventListener("click", () => this._launchFyersOAuth());
    document.getElementById("btn-fyers-toggle-edit")?.addEventListener("click", () => {
      document.getElementById("fyers-credentials-section")?.classList.toggle("hidden");
    });
    document.getElementById("btn-copy-fyers-redirect")?.addEventListener("click", async () => {
      const val = document.getElementById("fyers-redirect-uri")?.value || "";
      if (!val) return;
      try {
        await navigator.clipboard.writeText(val);
        showToast("Redirect URI copied!", "success");
      } catch {
        showToast("Copy failed — select and copy manually", "error");
      }
    });
    document.getElementById("btn-fyers-modal-disconnect")?.addEventListener("click", async () => {
      if (!confirm("Remove your saved FYERS connection from PaperTrade?")) return;
      try {
        await apiFetch("/api/market/fyers/config", { method: "DELETE" });
        showToast("FYERS disconnected", "info");
        await this._connectFyers();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("close-fyers-modal")?.addEventListener("click", () => {
      document.getElementById("modal-fyers").classList.add("hidden");
    });

    document.getElementById("fyers-config-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      await this._launchFyersOAuth({
        app_id: document.getElementById("fyers-app-id").value.trim(),
        secret_id: document.getElementById("fyers-secret-id").value.trim(),
        redirect_uri: document.getElementById("fyers-redirect-uri").value.trim(),
      });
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

    const exitAll = async () => {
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
    };
    document.getElementById("btn-exit-all").addEventListener("click", exitAll);
    document.getElementById("btn-scalp-exit-all").addEventListener("click", exitAll);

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
        document.getElementById("reset-confirm-input").value = "";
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

    document.getElementById("btn-master-fyers").onclick = () => this._connectFyers();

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
        document.getElementById("m-reset-pin").value = "";
        showToast("Master settings & custom margins saved", "success");
        await this.refreshPortfolio();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    // Audio Toggle
    const audioBtn = document.getElementById("btn-audio-toggle");
    audioBtn.setAttribute("aria-pressed", audioAlerts.enabled);
    audioBtn.addEventListener("click", () => {
      const on = audioAlerts.toggle();
      audioBtn.setAttribute("aria-pressed", on);
      showToast(on ? "Audio alerts enabled" : "Audio alerts muted", "info");
    });

    const replayBtn = document.getElementById("btn-replay-toggle");
    document.getElementById("btn-start-practice").onclick = () => replayBtn.click();
    replayBtn.addEventListener("click", async () => {
      const current = this.lastSnap?.mode === "replay" ? this.lastSnap.speed || 1 : 0;
      const speed = current === 0 ? 1 : current === 1 ? 5 : 0;
      replayBtn.disabled = true;
      try {
        await apiFetch(`/api/market/replay/${speed ? "start" : "stop"}`, {
          method: "POST", body: speed ? JSON.stringify({ speed }) : undefined,
        });
        this.onMarketSnapshot(await apiFetch("/api/market/snapshot"));
        showToast(speed ? `Simulated NIFTY replay · ${speed}×` : "Replay stopped", "info");
      } catch (err) {
        showToast(err.message, "error");
      } finally {
        replayBtn.disabled = false;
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
      document.getElementById("commodity-close").value = r.commodity_close;
      document.getElementById("currency-close").value = r.currency_close;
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
            commodity_close: document.getElementById("commodity-close").value,
            currency_close: document.getElementById("currency-close").value,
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

  _bindBasket() {
    this.basketLegs = [];

    const el = id => document.getElementById(id);
    const render = legs => {
      this.basketLegs = legs;
      this._renderBasketAndPayoff();
    };
    el("leg-add").onclick = () => {
      const leg = this.orderPanel.legs?.find(l => l.symbol === el("leg-contract").value);
      const lots = Number(el("leg-size").value);
      if (!leg || this.basketLegs.length >= 6) return showToast("Choose a quoted contract · maximum 6 legs");
      if (!Number.isInteger(lots) || lots < 1 || lots > (leg.option_type === "EQ" ? 1000000 : 200)) return showToast("Check quantity");
      if (this.basketLegs.some(l => l.symbol === leg.symbol)) return showToast("Edit this contract in the list below");
      render([...this.basketLegs, {...leg, side:el("leg-side").value, lots}]);
    };
    el("leg-clear").onclick = () => render([]);
    el("leg-save").onclick = () => {
      if (!this.basketLegs.length) return showToast("Add a leg first");
      savePref("strategy",this.basketLegs.map(({symbol,side,lots,option_type,strike,expiry}) => ({symbol,side,lots,option_type,strike,expiry})));
      showToast("Saved on this device");
    };
    el("leg-load").onclick = () => {
      const saved = loadPrefs().strategy || [];
      if (!saved.length) return showToast("Save a strategy first");
      const legs = saved.map(l => ({...l, ...this.orderPanel.legs?.find(q => q.symbol === l.symbol)}));
      if (legs.some(l => !l.option_type)) return showToast("Select the saved market to refresh the strategy");
      render(legs);
    };
    el("basket-legs-list").onclick = e => {
      const i = Number(e.target.dataset.index);
      if (!Number.isInteger(i)) return;
      const legs = this.basketLegs.map(l => ({...l}));
      if (e.target.dataset.action === "remove") legs.splice(i,1);
      else legs[i].side = legs[i].side === "BUY" ? "SELL" : "BUY";
      render(legs);
    };
    el("basket-legs-list").onchange = e => {
      const lots = Number(e.target.value), i = Number(e.target.dataset.leg);
      if (!Number.isInteger(lots) || !e.target.validity.valid || lots < 1) {
        e.target.value = this.basketLegs[i].lots;
        return showToast("Check quantity");
      }
      render(this.basketLegs.map((l,index) => index === i ? {...l,lots} : l));
    };
    const buildTemplate = (type) => {
      const chain = this.lastSnap?.chain;
      const atm = this.lastSnap?.atm_strike;
      if (!chain || !atm) return showToast("Connect Fyers or start Replay to load Option Chain", "info");
      const findLeg = (strike, optType) => {
        const r = chain.find((x) => x.strike === strike);
        return r ? r[optType] : null;
      };
      const legs = [];
      const at = n => chain[chain.findIndex(r => r.is_atm) + n]?.strike;
      if (type === "STRADDLE") {
        const ce = findLeg(atm, "CE");
        const pe = findLeg(atm, "PE");
        if (ce) legs.push({ ...ce, side: "SELL", lots: 1 });
        if (pe) legs.push({ ...pe, side: "SELL", lots: 1 });
      } else if (type === "CONDOR") {
        const sc = findLeg(at(2), "CE");
        const bc = findLeg(at(5), "CE");
        const sp = findLeg(at(-2), "PE");
        const bp = findLeg(at(-5), "PE");
        if (bc) legs.push({ ...bc, side: "BUY", lots: 1 });
        if (bp) legs.push({ ...bp, side: "BUY", lots: 1 });
        if (sc) legs.push({ ...sc, side: "SELL", lots: 1 });
        if (sp) legs.push({ ...sp, side: "SELL", lots: 1 });
      } else if (type === "BULLCALL") {
        const lc = findLeg(atm, "CE");
        const sc = findLeg(at(3), "CE");
        if (lc) legs.push({ ...lc, side: "BUY", lots: 1 });
        if (sc) legs.push({ ...sc, side: "SELL", lots: 1 });
      }
      if (legs.length !== (type === "CONDOR" ? 4 : 2)) {
        return showToast("Some strikes are unavailable for this strategy", "error");
      }
      this.basketLegs = legs;
      this._renderBasketAndPayoff();
    };

    document.getElementById("tpl-straddle")?.addEventListener("click", () => buildTemplate("STRADDLE"));
    document.getElementById("tpl-condor")?.addEventListener("click", () => buildTemplate("CONDOR"));
    document.getElementById("tpl-bullcall")?.addEventListener("click", () => buildTemplate("BULLCALL"));

    document.getElementById("btn-exec-basket")?.addEventListener("click", async () => {
      if (!this.basketLegs.length) return showToast("Add a leg or choose a template first", "info");
      const execute = document.getElementById("btn-exec-basket");
      this.executingBasket = execute.disabled = true;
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
      } finally {
        this.executingBasket = false;
        execute.disabled = this.lastSnap?.stale;
      }
    });
  }

  async _renderBasketAndPayoff() {
    const selection = this.basketLegs;
    if (!selection.length) {
      document.getElementById("basket-margin").textContent = "—";
      document.getElementById("basket-hedge-badge").classList.add("hidden");
    }
    const listEl = document.getElementById("basket-legs-list");
    if (listEl && this.renderedLegs !== selection) {
      this.renderedLegs = selection;
      if (this.basketLegs.length === 0) {
        listEl.innerHTML = '<div class="text-zinc-500 py-4 text-center">Click Straddle, Iron Condor, or Bull Call above to build legs.</div>';
      } else {
        listEl.innerHTML = this.basketLegs
          .map((l,i) => `<div class="row-tools leg">
            <button class="control ${l.side === "BUY" ? "text-up" : "text-down"}" data-index="${i}">${l.side}</button>
            <span>${escapeHTML(l.symbol)}<small id="leg-price-${i}">${l.ltp ? "₹"+fmtPrice(l.ltp) : "—"}</small></span>
            <input aria-label="Quantity for leg ${i+1}" data-leg="${i}" type="number" min="1" max="${l.option_type === "EQ" ? 1000000 : 200}" value="${l.lots}">
            <button class="control" data-action="remove" data-index="${i}" aria-label="Remove leg">×</button></div>`)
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
        if (selection !== this.basketLegs) return;
        prev.legs.forEach((leg,i) => {
          Object.assign(selection[i], {ltp:leg.ltp,units:leg.units,group:leg.group.join("/"),expiry:leg.expiry});
          document.getElementById("leg-price-"+i).textContent = "₹"+fmtPrice(leg.ltp);
        });
        document.getElementById("basket-margin").textContent = fmtINR(prev.total_margin)+" · fees "+fmtINR(prev.total_charges);
        document.getElementById("basket-hedge-badge")?.classList.toggle("hidden", !prev.hedge_applied);
      } catch {
        if (selection !== this.basketLegs) return;
        renderPayoffChart("payoff-canvas", [], 0, 1);
        document.getElementById("basket-margin").textContent = "Waiting for fresh leg quotes";
        document.getElementById("basket-hedge-badge").classList.add("hidden");
        return;
      }
    }
    const first = selection[0];
    const onChain = first && this.lastSnap?.chain?.some(row => row[first.option_type]?.symbol === first.symbol);
    const reference = onChain ? this.lastSnap?.spot?.ltp : first?.strike || first?.ltp;
    renderPayoffChart("payoff-canvas", selection, reference || 0, this.scalpLotSize, !!onChain);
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
    const applyScalperLayout = (hidden) => {
      bar?.classList.toggle("hidden", hidden);
      document.getElementById("btn-toggle-scalper").setAttribute("aria-pressed", !hidden);
      requestAnimationFrame(() => this.chart.chart?.timeScale().fitContent());
    };
    applyScalperLayout(Boolean(prefs.scalperHidden));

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
      if (this.savedLots !== `${ceL}:${peL}`) {
        this.savedLots = `${ceL}:${peL}`;
        savePref("scalpCeLots", ceL);
        savePref("scalpPeLots", peL);
      }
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
      this._syncContracts(this.lastSnap);
      if (this.atmCe) this.chart.secondary.loadSymbol(this.atmCe.symbol, this.chart.resolution);
    });
    document.getElementById("scalp-pe-select")?.addEventListener("change", (e) => {
      this.scalpPeStrike = Number(e.target.value);
      savePref("scalpPeStrike", this.scalpPeStrike);
      this._syncContracts(this.lastSnap);
      if (this.atmPe) this.chart.tertiary.loadSymbol(this.atmPe.symbol, this.chart.resolution);
    });

    const fireScalp = async (leg, side, lots) => {
      if (!Number.isInteger(lots) || lots > 200) return showToast("Enter 1 to 200 whole lots", "error");
      if (this.lastSnap?.stale || !leg) return showToast("Wait for live Fyers option data", "error");
      if (![slInput, tgtInput, tslInput].every((input) => input.reportValidity())) return;
      const slPts = Number(slInput?.value || 0);
      const tgtPts = Number(tgtInput?.value || 0);
      const tslPts = Number(tslInput?.value || 0);
      const ltp = Number(leg.ltp || 0);
      const sl_price = slPts > 0 ? (side === "BUY" ? Math.max(leg.tick_size || .05, ltp - slPts) : ltp + slPts) : null;
      const target_price = tgtPts > 0 ? (side === "BUY" ? ltp + tgtPts : Math.max(leg.tick_size || .05, ltp - tgtPts)) : null;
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
        if (order.status === "REJECTED") showToast(order.rejection_reason, "error");
        else {
          audioAlerts.playOrderFill();
          showToast(`${order.side} ${order.strike} ${order.option_type} · ${order.status}`, "success");
        }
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
      if (e.repeat || e.ctrlKey || e.altKey || e.metaKey) return;
      if (e.key === "Escape") {
        const anyOpen = document.querySelector("[role=dialog]:not(.hidden)");
        if (anyOpen) {
          document.querySelector("[role=dialog]:not(.hidden)")?.classList.add("hidden");
        } else if (!e.target.matches("input, textarea, select")) {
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
    if (!connected && this.lastSnap) this.onMarketSnapshot({ ...this.lastSnap, stale: true });
  }

  _syncContracts(snap) {
    const chain = snap.connected ? snap.chain || [] : [];
    for (const type of ["CE", "PE"]) {
      const prefix = `scalp-${type.toLowerCase()}-`;
      const key = type === "CE" ? "Ce" : "Pe";
      const preferred = this[`scalp${key}Strike`];
      const rows = chain.filter((row) => row[type]);
      const row = rows.find((r) => r.strike === preferred) || rows.find((r) => r.is_atm) || rows[0];
      const leg = row?.[type];
      this[`atm${key}`] = leg;
      if (leg) this[`scalp${key}Strike`] = row.strike;
      syncOptions(document.getElementById(prefix + "select"),
        rows.map((r) => [r.strike, `${r.strike} ${type}`]), row?.strike, "Strike");
      for (const side of ["buy", "sell"]) {
        document.getElementById(`btn-scalp-${side}-${type.toLowerCase()}`).disabled = !(leg?.ltp > 0) || snap.stale;
      }
      for (const field of ["label", "bid", "ask"]) {
        const value = leg?.[field === "label" ? "ltp" : field];
        document.getElementById(prefix + field).textContent = value > 0
          ? (field === "label" ? "₹" : "") + fmtPrice(value) : "—";
      }
      if (!leg) document.getElementById(prefix + "margin").textContent = "—";
    }
    this._syncScalpLots?.();
  }

  onMarketSnapshot(snap) {
    if (!snap) return;
    const replay = snap.mode !== "fyers";
    document.body.dataset.mode = snap.mode;
    if (this.lastSnap?.mode !== snap.mode) {
      this.resetAlerts();
      if (this.activeTab === "storage") this.refreshStorage();
      if (this.lastSnap) {
        this.positions.ordersKey = null;
        this.positions.refresh();
        this.journal.refresh();
        this.refreshPortfolio();
      }
    }
    const modeChanged = this.lastSnap && (this.lastSnap.mode !== snap.mode ||
      this.lastSnap.underlying !== snap.underlying || this.lastSnap.expiry !== snap.expiry);
    if (modeChanged) {
      if (this.lastSnap.mode !== snap.mode) this.basketLegs = [];
      this.scalpCeStrike = this.scalpPeStrike = null;
      document.querySelector("#modal-order:not(.hidden)")?.classList.add("hidden");
    }
    this.lastSnap = snap;
    this.receivedAt = performance.now();
    this.scalpLotSize = snap.lot_size || this.scalpLotSize;
    const el = (id) => document.getElementById(id);
    document.body.dataset.feed = !snap.connected ? "offline" : replay ? "replay" : "live";
    el("feed-badge").textContent = !snap.connected ? "Offline" : snap.stale ? "Paused" : snap.history ? "History" : replay ? "Simulated" : "Fyers live";
    el("btn-replay-toggle").querySelector("span").textContent = snap.history ? "Replay" : replay
      ? (snap.speed === 5 ? "Stop 5×" : "Replay 1×") : "Replay";
    el("fyers-connect-banner").classList.toggle("hidden", snap.connected);
    el("fyers-banner-msg").textContent = /expir/i.test(snap.error || "")
      ? "Your Fyers session expired. Reconnect to resume live quotes."
      : "Use live Fyers quotes or practise with simulated NIFTY prices.";
    el("stale-badge").classList.toggle("hidden", !snap.connected || !snap.stale);
    el("btn-open-order").disabled = !snap.connected || snap.stale || (!snap.direct && !snap.chain?.length);
    el("card-instrument-picker").disabled = replay;
    if (snap.underlying) {
      el("hdr-underlying-name").textContent = snap.underlying === "NSE:NIFTY50-INDEX"
        ? "NIFTY 50" : snap.underlying.split(":").pop().replace(/-(INDEX|EQ)$/, "");
    }
    else el("hdr-underlying-name").textContent = "Choose market";
    const spot = snap.spot;
    const change = Number(spot?.change || 0);
    el("hdr-spot").textContent = spot ? Number(spot.ltp).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 6 }) : "—";
    el("hdr-spot-chg").textContent = spot && spot.change != null
      ? `${change >= 0 ? "+" : ""}${change.toFixed(2)} (${Number(spot.change_pct || 0).toFixed(2)}%)` : spot ? "Last quote" : "No feed";
    el("hdr-spot-chg").className = !spot ? "" : change >= 0 ? "text-up" : "text-down";
    el("hdr-atm").textContent = snap.atm_strike || "—";
    el("hdr-lot").textContent = snap.lot_size || "—";
    el("hdr-pcr").textContent = snap.pcr ?? "—";
    el("hdr-straddle").textContent = snap.atm_straddle != null ? fmtINR(snap.atm_straddle) : "—";
    el("hdr-vix").textContent = snap.india_vix ?? "—";
    syncOptions(el("expiry-select"), (snap.expiries || []).map((ex) => [ex.expiry, ex.date]), snap.expiry_ts);
    if (replay) el("expiry-select").disabled = true;
    for (const input of document.querySelectorAll(".protect input")) input.step = snap.chain?.[0]?.CE?.tick_size || .05;
    this._syncContracts(snap);
    this.optionChain.updateMaxPain(snap);
    if (this.activeTab === "chain") this.optionChain.render(snap);
    if (this.activeTab === "basket" && (modeChanged || !this.lastPreview || this.receivedAt - this.lastPreview > 2000)) {
      this.lastPreview = this.receivedAt;
      const quotes = new Map(snap.chain.flatMap((row) => [row.CE, row.PE]).map((leg) => [leg.symbol, leg.ltp]));
      for (const leg of this.basketLegs) leg.ltp = quotes.get(leg.symbol) ?? leg.ltp;
      this._renderBasketAndPayoff();
    }
    document.getElementById("btn-exec-basket").disabled = !snap.connected || snap.stale || this.executingBasket;
    this.orderPanel.onSnapshot(snap);
    updateWorkspace(this, snap);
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
    const version = this.portfolioVersion = (this.portfolioVersion || 0)+1;
    try {
      const p = await apiFetch("/api/trading/portfolio");
      if (version !== this.portfolioVersion) return;
      this.orderPanel.marginConfig = p.margin_config;
      document.getElementById("hdr-avail-margin").textContent = fmtINR(p.available_margin);
      document.getElementById("hdr-blocked-margin").textContent = fmtINR(p.blocked_margin);
      document.getElementById("hdr-charges").textContent = fmtINR(p.total_charges);
      const pnlEl = document.getElementById("hdr-day-pnl");
      pnlEl.textContent = fmtINR(p.net_day_pnl);
      pnlEl.className = p.net_day_pnl >= 0 ? "text-up" : "text-down";

      const ksBadge = document.getElementById("kill-switch-badge");
      if (ksBadge) {
        ksBadge.classList.toggle("hidden", !p.risk?.kill_switch_triggered);
      }
    } catch {
      // Handled by apiFetch
    }
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  try {
    const account = await apiFetch("/api/auth/me");
    scopePreferences(account.id);
    if (!loadPrefs().layoutMode) savePref("layoutMode", account.plan === "pro" && innerWidth >= 710 ? "3x" : "1x");
    await new TerminalApp().init(account);
  } catch (err) {
    showToast(err.message, "error");
  }
});
