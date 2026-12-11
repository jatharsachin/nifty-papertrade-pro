import { fmtINR } from "./api.js";

export function renderPayoffChart(canvasId, legs, spot) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  const w = canvas.width = canvas.clientWidth || 720;
  const h = canvas.height = canvas.clientHeight || 260;

  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = "#0e0f13";
  ctx.fillRect(0, 0, w, h);

  if (!legs || legs.length === 0 || !spot) {
    ctx.fillStyle = "#71717a";
    ctx.font = "12px Inter, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText("Add basket legs or open positions to view live expiry payoff", w / 2, h / 2);
    return;
  }

  const strikes = legs.map((l) => Number(l.strike));
  const minS = Math.min(...strikes, spot) - 500;
  const maxS = Math.max(...strikes, spot) + 500;
  const steps = 120;
  const points = [];

  for (let i = 0; i <= steps; i++) {
    const px = minS + ((maxS - minS) * i) / steps;
    let pnl = 0;
    for (const leg of legs) {
      const qty = Number(leg.qty || (leg.lots || 1) * 75);
      const prem = Number(leg.avg_price ?? leg.ltp ?? 0);
      const intrinsic = leg.option_type === "CE" ? Math.max(0, px - leg.strike) : Math.max(0, leg.strike - px);
      pnl += leg.side === "BUY" ? (intrinsic - prem) * qty : (prem - intrinsic) * qty;
    }
    points.push({ x: px, y: pnl });
  }

  const ys = points.map((p) => p.y);
  const minY = Math.min(...ys, -1000);
  const maxY = Math.max(...ys, 1000);
  const pad = 28;
  const toX = (val) => pad + ((val - minS) / (maxS - minS)) * (w - pad * 2);
  const toY = (val) => h - pad - ((val - minY) / (maxY - minY || 1)) * (h - pad * 2);

  // Zero line
  const y0 = toY(0);
  ctx.strokeStyle = "rgba(255,255,255,0.2)";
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

  // Max Profit / Max Loss / Breakevens
  const breakevens = [];
  for (let i = 1; i < points.length; i++) {
    if ((points[i - 1].y <= 0 && points[i].y > 0) || (points[i - 1].y >= 0 && points[i].y < 0)) {
      breakevens.push(Math.round(points[i].x));
    }
  }
  const mpEl = document.getElementById("payoff-max-profit");
  const mlEl = document.getElementById("payoff-max-loss");
  const beEl = document.getElementById("payoff-breakeven");
  if (mpEl) mpEl.textContent = maxY > 5e6 ? "Unlimited" : fmtINR(Math.max(...ys));
  if (mlEl) mlEl.textContent = minY < -5e6 ? "Unlimited" : fmtINR(Math.min(...ys));
  if (beEl) beEl.textContent = breakevens.length ? breakevens.join(", ") : "--";
}
