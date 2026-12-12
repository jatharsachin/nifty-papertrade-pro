// Run with node --test tests/ui.test.mjs
import test from "node:test";
import assert from "node:assert/strict";
import { ChartInstance } from "../app/static/js/chart.js";
import * as payoff from "../app/static/js/payoff.js";

test("EMA 9 and EMA 21 are distinct and removed together", () => {
  globalThis.document = { getElementById() {} };
  const pane = new ChartInstance({});
  const lines = new Set();
  pane.chart = {
    addLineSeries() {
      const line = { setData(data) { this.data = data; } };
      lines.add(line);
      return line;
    },
    removeSeries(line) { lines.delete(line); },
  };
  pane.candles = Array.from({ length: 30 }, (_, i) => ({ time: i, close: 10 + i }));
  pane.toggleEma(true);
  assert.equal(lines.size, 2);
  assert.equal(pane.emaSeries.data[1].value, 10.2);
  assert.equal(pane.ema21Series.data[1].value, 10.09);
  pane.toggleEma(false);
  assert.equal(lines.size, 0);
});

test("expiry payoff uses lot size and the unbounded call tail", () => {
  const call = { strike: 1000, option_type: "CE", side: "SELL", lots: 2, ltp: 15 };
  const put = { ...call, option_type: "PE", ltp: 20 };
  const short = payoff.expiryPayoff([call, put], 30);
  assert.equal(short.maxProfit, 2100);
  assert.equal(short.maxLoss, -Infinity);
  assert.deepEqual(short.breakevens, [965, 1035]);
  const spread = payoff.expiryPayoff([{ ...call, side: "BUY" }, { ...call, strike: 1050, ltp: 5 }], 30);
  assert.equal(spread.maxProfit, 2400);
  assert.equal(spread.maxLoss, -600);
  assert.deepEqual(spread.breakevens, [1010]);
});

test("CSV sessions accept IST minutes and reject bad OHLC fields", async () => {
  const {readBars} = await import("../app/static/js/workspace.js");
  const rows = readBars("time,open,high,low,close,volume\n09:15,9,13,8,11,120", "2025-01-06");
  assert.equal(rows[0].time, Date.parse("2025-01-06T03:45:00Z") / 1000);
  assert.equal(rows[0].close, 11);
  assert.throws(() => readBars("time,open,high,low,close\n09:15,1,4,,2","2025-01-06"), /Invalid low/);
});

test("future and stock payoff use contract units", () => {
  const future = {option_type:"FUT", strike:0, side:"BUY", units:100, lots:2, ltp:5300};
  const result = payoff.expiryPayoff([future], 75);
  assert.equal(result.profit(5301), 200);
  assert.deepEqual(result.breakevens, [5300]);
  assert.equal(payoff.expiryPayoff([{...future,option_type:"EQ",side:"SELL",units:1}],75).profit(5299),2);
});
