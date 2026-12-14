let PREFS_KEY = "papertrade_ui_prefs_v1";
let accountId;
export function scopePreferences(id) { accountId = String(id); PREFS_KEY += "_" + id; }

export function loadPrefs() {
  try {
    return JSON.parse(localStorage.getItem(PREFS_KEY) || "{}") || {};
  } catch {
    return {};
  }
}

export function savePref(key, value) {
  try {
    const prefs = loadPrefs();
    prefs[key] = value;
    localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
  } catch {}
}

export async function apiFetch(url, options = {}) {
  const opts = {
    credentials: "same-origin",
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  };
  const feed = document.body?.dataset.mode;
  if (feed && url.startsWith("/api/trading/")) opts.headers["X-Paper-Feed"] = feed;
  if (accountId && url.startsWith("/api/")) opts.headers["X-Paper-Account"] = accountId;
  const res = await fetch(url, opts);
  if (res.status === 401) {
    window.location.href = "/login";
    throw new Error("Unauthorized");
  }
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = text;
  }
  if (!res.ok) {
    const msg = (data && data.detail) || `Request failed (${res.status})`;
    if (Array.isArray(msg)) {
      throw new Error(msg.map(({ loc, msg }) => [loc?.at(-1), msg].join(" · ")).join(", "));
    }
    throw new Error(msg);
  }
  return data;
}

export function fmtINR(val) {
  const num = Number(val || 0);
  const sign = num < 0 ? "-" : "";
  return `${sign}₹${Math.abs(num).toLocaleString("en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

export function fmtOI(val) {
  const n = Number(val || 0);
  if (n >= 10000000) return `${(n / 10000000).toFixed(2)}Cr`;
  if (n >= 100000) return `${(n / 100000).toFixed(2)}L`;
  if (n >= 1000) return `${(n / 1000).toFixed(1)}K`;
  return String(n);
}

export function showToast(message, type = "info") {
  const container = document.getElementById("toast-container");
  if (!container) return;
  const el = document.createElement("div");
  el.className = `toast toast-${type}`;
  el.textContent = message;
  while (container.childElementCount >= 3) container.firstElementChild.remove();
  container.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, 3500);
}

// Preserve the native dropdown and keyboard focus while prices are ticking.
export function syncOptions(select, items, selected, placeholder = "—") {
  const key = JSON.stringify(items);
  if (select.dataset.options !== key) {
    select.replaceChildren(...(items.length ? items.map(([value, label]) => new Option(label, value)) : [new Option(placeholder, "")]));
    select.dataset.options = key;
  }
  select.disabled = !items.length;
  if (selected != null && select.value !== String(selected)) select.value = String(selected);
}

export const escapeHTML = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
export const fmtPrice = (value) => Number(value).toLocaleString("en-IN", {minimumFractionDigits: 2, maximumFractionDigits: 6, useGrouping: false});
export const istDay = () => new Date(Date.now() + 19800000).toISOString().slice(0, 10);
