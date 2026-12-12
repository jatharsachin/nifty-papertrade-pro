import { fmtINR } from "./api.js";

// Expiry payoff is linear between strikes. Only calls have a slope above the last strike.
export function expiryPayoff(legs, lotSize) {
  const quantities = legs.map((leg) => (leg.side === "BUY" ? 1 : -1) * (leg.qty ?? leg.lots * (leg.units ?? lotSize)));
  const profit = (price) => legs.reduce((sum, leg, i) => {
    if (["EQ","FUT"].includes(leg.option_type)) return sum + quantities[i] * (price - (leg.avg_price ?? leg.ltp));
    const diff = (price - leg.strike) * (leg.option_type === "CE" ? 1 : -1);
    return sum + quantities[i] * (Math.max(0, diff) - (leg.avg_price ?? leg.ltp));
  }, 0);
  const slope = legs.reduce((sum, leg, i) => leg.option_type !== "PE" ? sum + quantities[i] : sum, 0);
  const knots = [...new Set([0, ...legs.map((leg) => leg.strike)])].sort((a, b) => a - b);
  const values = knots.map(profit);
  const roots = new Set();
  for (let i = 0; i < knots.length; i++) {
    const x = knots[i], y = values[i];
    if (Math.abs(y) < 1e-8) roots.add(x);
    if (i && y * values[i - 1] < 0) {
      roots.add(x - (x - knots[i - 1]) * y / (y - values[i - 1]));
    }
  }
  if (values.at(-1) * slope < 0) roots.add(knots.at(-1) - values.at(-1) / slope);
  return {
    profit,
    maxProfit: slope > 0 ? Infinity : Math.max(0, ...values),
    maxLoss: slope < 0 ? -Infinity : Math.min(0, ...values),
    breakevens: [...new Set([...roots].map((value) => Number(value.toFixed(2))))],
  };
}

export function renderPayoffChart(canvasId, legs, spot, lotSize, isSpot=true) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const w = canvas.clientWidth || 720;
  const h = canvas.clientHeight || 260;
  const scale = window.devicePixelRatio || 1;
  canvas.width = w * scale;
  canvas.height = h * scale;
  ctx.scale(scale, scale);
  const light = document.documentElement.dataset.theme === "light";
  ctx.fillStyle = light ? "#fafbff" : "#0f121b";
  ctx.fillRect(0, 0, w, h);
  ctx.font = "12px Segoe UI, sans-serif";
  ctx.textAlign = "center";
  ctx.fillStyle = light ? "#405270" : "#a3aec8";
  const mpEl = document.getElementById("payoff-max-profit");
  const mlEl = document.getElementById("payoff-max-loss");
  const beEl = document.getElementById("payoff-breakeven");
  const mixed = new Set(legs.map((leg) => [leg.group,leg.expiry].join(":"))).size > 1;
  if (!legs.length || !spot || mixed) {
    mpEl.textContent = mlEl.textContent = beEl.textContent = "—";
    ctx.fillText(mixed ? "Payoff needs one underlying and expiry" : "Choose a strategy and connect a feed", w / 2, h / 2, w - 20);
    return;
  }

  const { profit, maxProfit, maxLoss, breakevens } = expiryPayoff(legs, lotSize);
  mpEl.textContent = Number.isFinite(maxProfit) ? fmtINR(maxProfit) : "Unlimited";
  mlEl.textContent = Number.isFinite(maxLoss) ? fmtINR(maxLoss) : "Unlimited";
  beEl.textContent = breakevens.join(", ") || "—";

  const strikes = legs.map((leg) => leg.strike).filter(x => x > 0);
  const span = Math.max(spot * 0.02, 1);
  const minS = Math.max(0, Math.floor(Math.min(...strikes, ...breakevens, spot) - span));
  const maxS = Math.ceil(Math.max(...strikes, ...breakevens, spot) + span);
  const points = [...new Set([minS, ...strikes, ...breakevens, maxS])]
    .sort((a, b) => a - b).map((x) => ({ x, y: profit(x) }));

  const ys = points.map((p) => p.y);
  const minY = Math.min(...ys, -1000);
  const maxY = Math.max(...ys, 1000);
  const pad = 28;
  const toX = (val) => pad + ((val - minS) / (maxS - minS)) * (w - pad * 2);
  const toY = (val) => h - pad - ((val - minY) / (maxY - minY || 1)) * (h - pad * 2);

  // Zero line
  const y0 = toY(0);
  ctx.strokeStyle = light ? "#b6bed4" : "rgba(255,255,255,0.2)";
  ctx.setLineDash([4, 4]);
  ctx.beginPath();
  ctx.moveTo(pad, y0);
  ctx.lineTo(w - pad, y0);
  ctx.stroke();
  ctx.setLineDash([]);

  // Spot vertical line
  const xSpot = toX(spot);
  ctx.strokeStyle = "rgba(59,130,246,0.5)";
  ctx.beginPath();
  ctx.moveTo(xSpot, pad);
  ctx.lineTo(xSpot, h - pad);
  ctx.stroke();

  // Payoff curve
  ctx.lineWidth = 2.2;
  for (let i = 1; i < points.length; i++) {
    const p1 = points[i - 1];
    const p2 = points[i];
    ctx.strokeStyle = (p1.y + p2.y) >= 0 ? "#10b981" : "#ef4444";
    ctx.beginPath();
    ctx.moveTo(toX(p1.x), toY(p1.y));
    ctx.lineTo(toX(p2.x), toY(p2.y));
    ctx.stroke();
  }

  ctx.fillStyle = light ? "#465778" : "#9ca6bf";
  ctx.fillText(minS, pad, h - 8);
  ctx.fillText(maxS, w - pad, h - 8);
  ctx.fillText(`${isSpot ? "Spot" : "Ref"} ${spot.toFixed(2)}`, Math.max(70, Math.min(w - 70, xSpot)), h - 8);
  for (const x of breakevens) {
    ctx.beginPath();
    ctx.arc(toX(x), y0, 3, 0, Math.PI * 2);
    ctx.fill();
  }
}
