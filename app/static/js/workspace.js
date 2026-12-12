import {apiFetch, escapeHTML as esc, fmtPrice, istDay, loadPrefs, savePref, showToast, syncOptions} from "./api.js";
import {audioAlerts} from "./audio.js";

const el = id => document.getElementById(id);
const dialog = (name, open) => el("modal-" + name).classList.toggle("hidden", !open);
const post = (url, data) => apiFetch(url, {method:"POST", body:JSON.stringify(data)});
const error = err => showToast(err.message, "error");
const desktop = () => "Notification" in window && Notification.permission === "granted" && loadPrefs().desktop;
function notify(message, type = "info", toast = true) {
  if (toast) showToast(message, type);
  if (desktop()) {
    try { new Notification("PaperTrade · Paper only", {body:message}); } catch {}
  }
}

export function orderEvents(previous, current) {
  const old = new Map(previous.map(o => [o.id, o.status]));
  for (const o of current) {
    if (old.get(o.id) === o.status || o.status === "OPEN") continue;
    const info = o.status === "FILLED" ? " @ ₹" + fmtPrice(o.filled_price) + (o.exit_reason ? " · "+o.exit_reason : "") : " " + (o.rejection_reason || "");
    notify(`${o.symbol} · ${o.side} ${o.lots} · ${o.status}${info}`, o.status === "REJECTED" ? "error" : "info", old.has(o.id) || o.status === "REJECTED" || !!o.exit_reason);
    if (o.status === "FILLED" && (old.get(o.id) === "OPEN" || o.exit_reason)) audioAlerts.playOrderFill();
  }
}

function bindDisplay(app) {
  const prefs = loadPrefs();
  el("customize").onclick = () => dialog("display", true);
  for (const [key, fallback] of Object.entries({theme:"dark", "show-metrics":true, "show-book":true, compact:false})) {
    const node = el(key), prop = key === "theme" ? "value" : "checked";
    node[prop] = prefs[key] ?? fallback;
    const apply = () => {
      if (key === "theme") {
        document.documentElement.dataset.theme = node.value;
        const light = node.value === "light";
        const line = {color:light ? "#e7eaf3" : "#202534"};
        for (const pane of [app.chart.primary, app.chart.secondary, app.chart.tertiary]) {
          pane.chart?.applyOptions({layout:{background:{color:light ? "#ffffff" : "#0f121b"},
            textColor:light ? "#485472" : "#9ca6bf"}, grid:{vertLines:line, horzLines:line}});
        }
        if (app.activeTab === "basket") app._renderBasketAndPayoff();
      } else document.body.classList.toggle(key, node.checked);
    };
    node.onchange = () => {savePref(key, node[prop]); apply();};
    apply();
  }
}

function bindSearch(app, historical) {
  const input = el(historical ? "history-find" : "inst-search-input");
  const select = el("history-contract");
  let version = 0, debounce;
  const run = async () => {
    const id = ++version;
    const params = new URLSearchParams({q:input.value.trim(), segment:historical ? "ALL" : el("inst-segment").value,
      kind:historical ? "ALL" : el("inst-kind").value});
    if (!historical) el("inst-state").textContent = "Looking up contracts…";
    try {
      const result = await apiFetch("/api/market/instruments?" + params);
      if (id !== version) return;
      if (historical) {
        const list = result.items.filter(c => c.option_type !== "CHAIN").map(c => [c.symbol, c.symbol + " · " + c.name]);
        syncOptions(select, list, list[0]?.[0], "No contracts found");
        return;
      }
      const issues = Object.entries(result.segments).filter(([,v]) => v !== "ready").map(([k,v]) => k+" "+v);
      el("inst-state").textContent = [result.count.toLocaleString("en-IN")+" listed · showing "+result.items.length,...issues].join(" · ");
      el("inst-list").replaceChildren(...result.items.map(c => {
        const btn = document.createElement("button");
        btn.className = "market-item";
        const chain = c.option_type === "CHAIN";
        btn.innerHTML = `<span><b>${esc(chain ? c.name : c.symbol)}</b><small>${esc(c.segment)} · ${esc(chain ? "Option chain" : c.name)}</small></span>
          <span>${esc(c.option_type)}<small>${chain ? "View" : "Lot "+c.lot_size+(c.multiplier > 1 ? " × "+c.multiplier : "")}</small></span>`;
        btn.onclick = async () => {
          btn.disabled = true;
          try {
            await post("/api/market/underlying", {underlying:c.symbol, direct:!chain});
            dialog("instruments", false);
            app.switchMainTab(app.activeTab === "basket" ? "basket" : chain ? "chain" : "terminal");
            app.onMarketSnapshot(await apiFetch("/api/market/snapshot"));
          } catch (err) {error(err);} finally {btn.disabled = false;}
        };
        return btn;
      }));
    } catch(err) {error(err);}
  };
  input.oninput = () => {
    ++version;
    if (historical) select.disabled = true;
    else el("inst-list").replaceChildren();
    clearTimeout(debounce);
    debounce = setTimeout(run, 240);
  };
  if (!historical) {
    el("inst-kind").onchange = el("inst-segment").onchange = run;
    el("markets").onclick = el("card-instrument-picker").onclick = () => {
      dialog("instruments", true);
      run();
      requestAnimationFrame(() => input.select());
    };
    el("close-inst-modal").onclick = () => dialog("instruments", false);
  }
  return run;
}

export function readBars(text, day) {
  const [header, ...lines] = text.trim().split(/\r?\n/);
  const fields = header.toLowerCase().split(",").map(k => k.trim());
  if (!["time","open","high","low","close"].every(k => fields.includes(k))) throw Error("Expected time,open,high,low,close,volume");
  return lines.map((line, i) => {
    const values = line.split(",").map(v => v.trim());
    const bar = {};
    for (const k of ["time","open","high","low","close","volume"]) {
      const value = values[fields.indexOf(k)];
      if (k === "volume" && !value) continue;
      bar[k] = k === "time" && /^\d\d:\d\d$/.test(value) ? Date.parse(day+"T"+value+":00+05:30") / 1000 : Number(value);
      if (!value || !Number.isFinite(bar[k])) throw Error(`Invalid ${k} on CSV line ${i+2}`);
    }
    return bar;
  });
}

function bindHistory(app) {
  const lookup = bindSearch(app, true);
  el("history-open").onclick = () => {
    dialog("history", true);
    el("history-day").max = istDay();
    el("history-day").value ||= new Date(Date.parse(istDay()) - 86400000).toISOString().slice(0,10);
    el("history-find").value = app.lastSnap?.direct?.symbol || "RELIANCE";
    el("history-contract").disabled = true;
    lookup();
  };
  el("history-form").onsubmit = async e => {
    e.preventDefault();
    if (el("history-contract").disabled) return showToast("Choose a listed symbol first");
    const day = el("history-day").value, file = el("history-file").files[0];
    const button = e.currentTarget.querySelector("button");
    button.disabled = true;
    try {
      if (file?.size > 1000000) throw Error("Select a one-day CSV under 1 MB");
      const candles = file ? readBars(await file.text(),day) : undefined;
      const snap = await post("/api/market/history/start", {symbol:el("history-contract").value, day, candles});
      dialog("history",false);
      app.switchMainTab("terminal");
      app.onMarketSnapshot(snap);
    } catch(err) {error(err);} finally {button.disabled = false;}
  };
  const control = action => post("/api/market/history/control",{action,speed:Number(el("history-speed").value)}).catch(error);
  el("history-play").onclick = () => control(app.lastSnap.history.paused ? "play" : "pause");
  el("history-step").onclick = () => control("step");
  el("history-speed").onchange = () => control(app.lastSnap.history.paused ? "pause" : "play");
  el("history-stop").onclick = () => post("/api/market/replay/stop",{}).catch(error);
}

function bindAlerts(app) {
  let previous, version = 0, key;
  const poll = async () => {
    const id = ++version;
    try {
      const alerts = await apiFetch("/api/trading/alerts");
      if (id !== version) return;
      if (previous) for (const a of alerts) {
        if (a.fired_at && !previous.has(a.id)) {
          notify(`Price alert · ${a.symbol} at ₹${fmtPrice(a.fired_price)}`, "success");
          audioAlerts.playOrderFill();
        }
      }
      previous = new Set(alerts.filter(a => a.fired_at).map(a => a.id));
      if (key === JSON.stringify(alerts)) return;
      key = JSON.stringify(alerts);
      el("alert-count").textContent = alerts.length - previous.size || "";
      el("alerts-list").innerHTML = alerts.map(a => `<div class="row-tools">
        <span>${esc(a.symbol)} ${a.direction === "above" ? "≥" : "≤"} ₹${fmtPrice(a.threshold)}
        <small>${a.fired_at ? "Fired at ₹"+fmtPrice(a.fired_price)+" · "+a.fired_at.slice(0,19).replace("T"," ")+" IST" : "Waiting for quote"}</small></span>
        <button class="control" data-remove="${a.id}" aria-label="Delete alert">×</button></div>`).join("") || "<small>No alerts in this account</small>";
    } catch (err) {if (!el("modal-alerts").classList.contains("hidden")) error(err);}
  };
  app.resetAlerts = () => {previous = null; poll();};
  setInterval(poll, 3000);
  el("alerts-open").onclick = () => {dialog("alerts", true); poll();};
  el("alerts-form").onsubmit = async e => {
    e.preventDefault();
    try {
      await post("/api/trading/alerts",{symbol:el("alert-symbol").value,threshold:Number(el("alert-price").value),direction:el("alert-side").value});
      el("alert-price").value = "";
      await poll();
    } catch (err) {error(err);}
  };
  el("alerts-list").onclick = async e => {
    const id = e.target.dataset.remove;
    if (id) await apiFetch("/api/trading/alerts/"+id,{method:"DELETE"}).then(poll).catch(error);
  };
  const update = () => el("desktop-enable").textContent = desktop() ? "Disable desktop notifications" : "Enable desktop notifications";
  update();
  el("desktop-enable").onclick = async () => {
    if (desktop()) savePref("desktop",false);
    else if ("Notification" in window && await Notification.requestPermission() === "granted") savePref("desktop",true);
    else showToast("Desktop alerts unavailable. In-app alerts remain active.");
    update();
  };
}

export function bindWorkspace(app) {
  document.querySelectorAll("[data-close]").forEach(btn => btn.onclick = () => dialog(btn.dataset.close,false));
  bindSearch(app,false);
  bindDisplay(app);
  bindHistory(app);
  bindAlerts(app);
  for (const side of ["buy","sell"]) el("direct-"+side).onclick = () => {
    app.orderPanel.setSide(side.toUpperCase());
    el("btn-open-order").click();
  };
}

export function updateWorkspace(app, snap) {
  const h = snap.history, d = snap.direct, live = snap.mode === "fyers";
  el("markets").disabled = el("history-open").disabled = !live;
  el("history-open").title = live ? "Replay one session" : "End replay first";
  el("btn-replay-toggle").disabled = !!h;
  el("curve-caption").textContent = live ? "All exits · after fees · IST" : "Practice dates · all exits after fees · IST";
  el("book-name").textContent = live ? "Paper only · FYERS" : h ? "Practice · Historical" : "Practice · Simulated";
  document.body.classList.toggle("historical",!!h);
  el("history-bar").classList.toggle("hidden", !h);
  if (h) {
    const time = new Date(h.bar.time*1000).toLocaleTimeString("en-GB",{timeZone:"Asia/Kolkata",hour:"2-digit",minute:"2-digit"});
    el("history-time").textContent = `${h.source} · ${h.day} · ${time} IST · ${h.number}/${h.total}`;
    el("history-progress").max = h.total;
    el("history-progress").value = h.number;
    el("history-step").disabled = el("history-play").disabled = h.number === h.total;
    el("history-play").textContent = h.paused ? "Play" : "Pause";
    el("history-speed").value = h.speed;
  }
  document.body.classList.toggle("direct",!!d);
  el("direct-panel").classList.toggle("hidden",!d);
  if (d) {
    el("direct-ticker").textContent = d.symbol;
    el("direct-price").textContent = snap.spot?.ltp ? "₹"+fmtPrice(snap.spot.ltp) : "—";
    el("direct-segment").textContent = d.segment + " · " + d.option_type;
    el("direct-buy").disabled = el("direct-sell").disabled = el("btn-open-order").disabled;
    const specs = {Expiry:d.expiry || "Cash", "Lot size":d.lot_size, Multiplier:d.multiplier, "Tick size":d.tick_size,
      Bid:snap.spot?.bid ?? "—", Ask:snap.spot?.ask ?? "—"};
    el("direct-spec").innerHTML = Object.entries(specs).map(([k,v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("");
    el("hdr-lot").textContent = d.lot_size;
    el("expiry-select").options[0].textContent = d.expiry || "Cash";
  }
  const legs = app.orderPanel.legs || [];
  const options = legs.map(l => [l.symbol,l.symbol]);
  const alertOptions = options.slice();
  if (!d && snap.spot?.symbol) alertOptions.unshift([snap.spot.symbol,snap.spot.symbol]);
  if (d && !options.length) alertOptions.push([d.symbol,d.symbol]);
  for (const [id,list] of [["leg-contract",options],["alert-symbol",alertOptions]]) {
    const node = el(id);
    const selected = list.some(([s]) => s === node.value) ? node.value : (id === "leg-contract" ? app.orderPanel.selected?.symbol : list[0]?.[0]);
    syncOptions(node,list,selected,"Choose a market first");
  }
}
