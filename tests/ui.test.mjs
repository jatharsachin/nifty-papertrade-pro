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

import { maxPainStrike } from "../app/static/js/option_chain.js";

test("Max Pain follows OI across the full unsorted chain and picks the lower tie", () => {
  const row = (strike, ce, pe) => ({strike, CE:{oi:ce}, PE:{oi:pe}});
  const snap = {connected:true, chain:[row(110,1,4),row(100,3,1),row(105.5,5,3)]};
  assert.equal(maxPainStrike(snap),105.5);
  snap.chain[0].PE.oi = 9;
  assert.equal(maxPainStrike(snap),110);
  snap.chain[0].PE.oi = 8;
  assert.equal(maxPainStrike(snap),105.5);
  for (const state of [{stale:true},{connected:false},{direct:true},{history:true},
    {chain:[]},{chain:[row(1,0,0),row(2,0,0)]},{chain:[row(1,2,0),row(2,4,0)]},
    {chain:[row(1,2,3),row(2,undefined,4)]}]) {
    assert.equal(maxPainStrike({...snap,...state}),null);
  }
});

import { journalExits } from "../app/static/js/positions.js";

test("legacy positions use journal fills inside IST day, separating re-entries", () => {
  const t = {symbol:"ABC",side:"BUY",entry_time:"2026-12-14T18:20:00",qty:2,
    exit_time:"2026-12-14T18:30:00", entry_price:100,exit_price:105,charges:1,net_pnl:9};
  const rows = journalExits([t,{...t,exit_time:"2026-12-14T18:29:59Z"},
    {...t,exit_time:"2026-12-15T18:30:00Z"},
    {...t,qty:1,exit_price:108,net_pnl:7},
    {...t,entry_time:"2026-12-15T01:00:00Z",exit_time:"2026-12-15T02:00:00Z"}],
    [{...t,created_at:t.entry_time}], "2026-12-15");
  assert.equal(rows.length,2);
  assert.equal(rows[0].partial,false);
  assert.equal(rows[1].partial,true);
  assert.equal(rows[1].exit_price,106);
  assert.equal(rows[1].net_pnl,16);
});
