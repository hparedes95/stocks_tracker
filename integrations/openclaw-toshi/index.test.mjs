import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { Readable } from "node:stream";
import test from "node:test";

import plugin, { demoHandler } from "./dist/index.js";

const environment = {
  TOSHI_DEMO_GATEWAY_ENABLED: "1",
  TOSHI_DEMO_GATEWAY_WRITE_ENABLED: "1",
  TOSHI_DEMO_GATEWAY_SECRET: "test-secret",
  TOSHI_ETORO_APP_KEY: "test-app",
  TOSHI_ETORO_USER_KEY: "test-user",
  TOSHI_DEMO_INSTRUMENTS: '{"101":"real"}',
  TOSHI_DEMO_MAX_USD: "25",
};

const reference = "cc368a6d-691a-4c3a-a65f-34983d463f08";

function purchase() {
  return {
    account: "demo", action: "BUY", instrument_id: 101, usd: 10,
    reference_id: reference,
    expires_at: new Date(Date.now() + 60_000).toISOString().replace("Z", "+00:00"),
    stop_loss: 99, take_profit: 105,
  };
}

async function invoke(transport, order, env = environment, authorization = "Bearer test-secret", method = "POST", url = "/toshi/demo/orders") {
  const request = Object.assign(Readable.from([Buffer.from(JSON.stringify(order))]), {
    method,
    url,
    headers: { authorization },
  });
  const reply = {};
  const temp = env.TOSHI_DEMO_RECEIPT_DIR ? null : await mkdtemp(join(tmpdir(), "toshi-test-"));
  const effective = temp ? { ...env, TOSHI_DEMO_RECEIPT_DIR: temp } : env;
  try {
    const handled = await demoHandler(effective, transport)(request, {
      writeHead(status) { reply.status = status; },
      end(payload) { reply.body = JSON.parse(payload); },
    });
    assert.equal(handled, true);
    return reply;
  } finally {
    if (temp) await rm(temp, { recursive: true, force: true });
  }
}

test("registers only an exact plugin route", () => {
  const manifest = JSON.parse(readFileSync(new URL("./openclaw.plugin.json", import.meta.url), "utf8"));
  assert.equal(manifest.id, plugin.id);
  assert.equal(manifest.activation.onStartup, true);
  plugin.register({
    registerHttpRoute(route) {
      assert.equal(route.path, "/toshi/demo/orders");
      assert.equal(route.auth, "plugin");
      assert.equal(route.match, "exact");
    },
  });
});

test("authenticated readiness advertises limits and a credential binding without sending an order", async () => {
  const transport = () => { throw new Error("unexpected network operation"); };
  const reply = await invoke(transport, null, environment, "Bearer test-secret", "GET");
  assert.equal(reply.status, 200);
  assert.equal(reply.body.account, "demo");
  assert.equal(reply.body.max_usd, 25);
  assert.equal(reply.body.write_enabled, true);
  assert.deepEqual(reply.body.instruments, { 101: "real" });
  assert.match(reply.body.binding, /^[a-f0-9]{64}$/);
  assert.equal((await invoke(transport, null, environment, "Bearer wrong", "GET")).status, 401);
});

test("the read-only gateway responds without a cap and rejects POST before contacting eToro", async () => {
  const { TOSHI_DEMO_GATEWAY_WRITE_ENABLED, TOSHI_DEMO_MAX_USD, ...readOnly } = environment;
  const transport = () => { throw new Error("unexpected network operation"); };
  const reply = await invoke(transport, null, readOnly, "Bearer test-secret", "GET");
  assert.equal(reply.status, 200);
  assert.equal(reply.body.write_enabled, false);
  assert.equal(reply.body.max_usd, null);
  assert.deepEqual(await invoke(transport, purchase(), readOnly), {
    status: 403, body: { error: "write_disabled" },
  });
  assert.deepEqual(await invoke(transport, purchase(), { ...readOnly, TOSHI_DEMO_GATEWAY_WRITE_ENABLED }), {
    status: 503, body: { error: "policy_unavailable" },
  });
});

test("buy applies the Demo-only path and returns an acknowledgement", async () => {
  const result = await invoke(async (url, options) => {
    assert.equal(url, "https://public-api.etoro.com/api/v3/trading/execution/demo/orders");
    assert.equal(options.headers["x-request-id"], reference);
    assert.equal(options.redirect, "error");
    assert.deepEqual(JSON.parse(options.body), {
      action: "open", transaction: "buy", instrumentId: 101,
      settlementType: "real", orderType: "mkt", leverage: 1,
      amount: 10, orderCurrency: "usd", stopLossRate: 99, takeProfitRate: 105,
    });
    return { status: 202, json: async () => ({ referenceId: reference, orderId: 42 }) };
  }, purchase());
  assert.deepEqual(result, { status: 202, body: {
    account: "demo", broker_order_id: 42, reference_id: reference,
  } });
});

test("account risk sizes against fresh broker equity and rejects before any POST", async () => {
  const { TOSHI_DEMO_MAX_USD, ...settings } = environment;
  const env = {
    ...settings,
    TOSHI_DEMO_GATEWAY_MAX_RISK_PCT: "2",
    TOSHI_DEMO_GATEWAY_COST_RESERVE_USD: "2",
    TOSHI_DEMO_GATEWAY_COST_RESERVE_PCT: "3",
  };
  const calls = [];
  let balance = 10_000;
  const transport = async (url, options) => {
    calls.push(options.method);
    if (options.method === "GET") {
      assert.equal(url, "https://public-api.etoro.com/api/v1/trading/info/demo/pnl");
      return { status: 200, json: async () => ({ clientPortfolio: {
        credit: balance, positions: [], orders: [], ordersForOpen: [], ordersForClose: [],
      } }) };
    }
    assert.equal(url, "https://public-api.etoro.com/api/v3/trading/execution/demo/orders");
    return { status: 202, json: async () => ({ referenceId: reference, orderId: 42 }) };
  };
  const request = { ...purchase(), usd: 100 };
  const health = await invoke(transport, null, env, "Bearer test-secret", "GET");
  assert.equal(health.body.max_usd, null);
  assert.equal(health.body.max_risk_pct, 2);
  assert.equal(health.body.cost_reserve_pct, 3);
  assert.equal((await invoke(transport, request, env)).status, 202);
  // 195 + 2 + 5.85 is greater than the approved percentage.
  const refused = await invoke(transport, { ...request, usd: 195 }, env);
  assert.deepEqual(refused, { status: 409, body: {
    account: "demo", reference_id: reference, error: "account_risk_rejected",
  } });
  balance = 400;
  assert.equal((await invoke(transport, request, env)).status, 409);
  assert.deepEqual(calls, ["GET", "POST", "GET", "GET"]);
});

test("shorts and leveraged longs require eligible Demo products and a cost preview", async () => {
  const { TOSHI_DEMO_MAX_USD, ...settings } = environment;
  const env = {
    ...settings,
    TOSHI_DEMO_PRODUCTS: '{"101":{"BUY":{"cfd":[2]},"SELL":{"cfd":[2]}}}',
    TOSHI_DEMO_GATEWAY_MAX_RISK_PCT: "2",
    TOSHI_DEMO_GATEWAY_COST_RESERVE_USD: "1",
    TOSHI_DEMO_GATEWAY_COST_RESERVE_PCT: "0",
  };
  let cost = 0.1;
  let credit = 2000;
  let direction = "SHORT";
  let quantityType = "all";
  const orders = [];
  const transport = async (url, options) => {
    if (url.endsWith("/eligibility")) {
      assert.deepEqual(JSON.parse(options.body), { instrumentIds: [101], currency: "USD" });
      return { status: 200, json: async () => ({ currency: "usd", eligibilities: [{
        instrumentId: 101, minPositionExposure: 10, allowOpenPosition: true, allowClosePosition: true,
        allowedOrderQuantityType: quantityType, leverageConfigs: [{
          direction, settlementType: "CFD", isPotential: false, allowStopLossTakeProfit: true,
          leverageValues: [2], minPositionAmount: 10,
        }],
      }] }) };
    }
    if (url.endsWith("/costs")) {
      assert.equal(JSON.parse(options.body).leverage, 2);
      return { status: 200, json: async () => ({ instrumentId: 101, costs: [{ currency: "usd", value: cost }] }) };
    }
    if (url.endsWith("/pnl")) {
      return { status: 200, json: async () => ({ clientPortfolio: {
        credit, positions: [], orders: [], ordersForOpen: [], ordersForClose: [],
      } }) };
    }
    assert.equal(url, "https://public-api.etoro.com/api/v3/trading/execution/demo/orders");
    assert.equal(options.headers["x-request-id"], reference);
    orders.push(JSON.parse(options.body));
    return { status: 202, json: async () => ({ referenceId: reference, orderId: 42 }) };
  };
  const short = { ...purchase(), action: "SELL", leverage: 2, settlement: "cfd",
    cost_limit_usd: 0.5, stop_loss: 103, take_profit: 95 };
  assert.equal((await invoke(transport, short, environment)).status, 400);
  assert.equal((await invoke(transport, { ...short, leverage: 3 }, env)).status, 400);
  assert.equal((await invoke(transport, short, env)).status, 202);
  assert.deepEqual(orders[0], {
    action: "open", transaction: "sellShort", instrumentId: 101, settlementType: "cfd", orderType: "mkt",
    leverage: 2, amount: 10, orderCurrency: "usd", stopLossRate: 103, takeProfitRate: 95,
  });
  credit = 900; // x2 exposes 20 USD, above the 18 USD ceiling even though the margin is 10 USD.
  assert.equal((await invoke(transport, short, env)).body.error, "account_risk_rejected");
  credit = 2000;
  cost = 0.6;
  assert.equal((await invoke(transport, short, env)).body.error, "product_unavailable");
  cost = 0.1;
  direction = "LONG";
  assert.equal((await invoke(transport, short, env)).body.error, "product_unavailable");
  const long = { ...short, action: "BUY", stop_loss: 97, take_profit: 105 };
  quantityType = "unitsOnly";
  assert.equal((await invoke(transport, long, env)).body.error, "product_unavailable");
  quantityType = "amountOnly";
  assert.equal((await invoke(transport, long, env)).status, 202);
  assert.equal(orders[1].transaction, "buy");
  assert.equal(orders.length, 2);
});

test("close requests full liquidation and rejects a different position in the acknowledgement", async () => {
  const { account, instrument_id, reference_id, expires_at } = purchase();
  const order = { account, action: "CLOSE", instrument_id, reference_id, expires_at,
    units: 0.1, position_id: 123 };
  const transport = (positionID) => async (url, options) => {
    assert.equal(url, "https://public-api.etoro.com/api/v1/trading/execution/demo/market-close-orders/positions/123");
    assert.deepEqual(JSON.parse(options.body), { InstrumentID: 101, UnitsToDeduct: null });
    return { status: 200, json: async () => ({
      orderForClose: { positionID, instrumentID: 101, orderID: 42 },
    }) };
  };
  assert.equal((await invoke(transport(123), order)).status, 202);
  assert.equal((await invoke(transport(123), { ...order, position_side: "short" })).status, 202);
  assert.equal((await invoke(transport(999), order)).status, 502);
});

test("rejects orders outside configured authority without contacting the broker", async () => {
  let count = 0;
  const transport = () => { count += 1; };
  for (const change of [
    { account: "real" }, { usd: 30 }, { instrument_id: 5 }, { expires_at: "2020-01-01T00:00:00+00:00" },
    { action: "CLOSE", position_id: 123 }, { action: "SELL" }, { leverage: 10 },
  ]) assert.equal((await invoke(transport, { ...purchase(), ...change })).status, 400);
  assert.equal((await invoke(transport, purchase(), {}, "Bearer test-secret")).status, 503);
  assert.equal((await invoke(transport, purchase(), environment, "Bearer wrong")).status, 401);
  assert.equal(count, 0);
});

test("upstream connection failure remains uncertain and is never retried", async () => {
  let calls = 0;
  const transport = () => {
    calls += 1;
    throw new Error("upstream unreachable");
  };
  assert.equal((await invoke(transport, purchase())).status, 502);
  assert.equal(calls, 1);
});

test("recovers a durable receipt and never posts the same reference again", async (t) => {
  const directory = await mkdtemp(join(tmpdir(), "toshi-receipt-"));
  t.after(() => rm(directory, { recursive: true, force: true }));
  const env = { ...environment, TOSHI_DEMO_RECEIPT_DIR: directory };
  let posts = 0;
  const transport = async () => {
    posts += 1;
    return { status: 202, json: async () => ({ referenceId: reference, orderId: 42 }) };
  };
  const order = purchase();
  const reply = await invoke(transport, order, env);
  assert.equal(reply.status, 202);
  assert.equal((await invoke(transport, order, env)).status, 409);
  const url = "/toshi/demo/orders?reference_id=" + reference;
  assert.equal((await invoke(transport, {}, env, "Bearer wrong", "GET", url)).status, 401);
  const recovered = await invoke(transport, {}, env, "Bearer test-secret", "GET", url);
  assert.equal(recovered.status, 200);
  assert.deepEqual(recovered.body.receipt, reply.body);
  assert.equal(posts, 1);
});

test("cash orders require fresh quotes and stops and targets within broker ranges", async () => {
  const env = { ...environment, TOSHI_DEMO_PRODUCTS: '{"101":{"BUY":{"real":[1]}}}' };
  const order = { ...purchase(), leverage: 1, settlement: "real",
    stop_loss: 97, take_profit: 105, cost_limit_usd: 2.25 };
  let posts = 0;
  let age = 0;
  let includeZone = true;
  const ranges = { minStopLossPercentage: 10, maxStopLossPercentage: 100,
    minTakeProfitPercentage: 0, maxTakeProfitPercentage: 100 };
  const transport = async (url) => {
    if (url.includes("/market-data/rates?")) {
      return { status: 200, json: async () => ({ results: [{
        instrumentId: 101, quoteType: "realtime",
        date: new Date(Date.now() - age).toISOString().slice(0, includeZone ? undefined : -1),
        bid: 99.99, ask: 100,
      }] }) };
    }
    if (url.endsWith("/eligibility")) {
      return { status: 200, json: async () => ({ currency: "USD", eligibilities: [{
        instrumentId: 101, minPositionExposure: 10, allowOpenPosition: true, allowClosePosition: true,
        allowedOrderQuantityType: "all", leverageConfigs: [{
          direction: "LONG", settlementType: "real", isPotential: false, allowStopLossTakeProfit: true,
          leverageValues: [1], minPositionAmount: 10, ...ranges,
        }],
      }] }) };
    }
    if (url.endsWith("/costs")) {
      return { status: 200, json: async () => ({ instrumentId: 101, costs: [{ currency: "USD", value: 1 }] }) };
    }
    assert.ok(url.endsWith("/execution/demo/orders"));
    posts += 1;
    return { status: 202, json: async () => ({ referenceId: reference, orderId: 42 }) };
  };
  assert.equal((await invoke(transport, order, env)).status, 409);
  ranges.minStopLossPercentage = 3;
  ranges.maxTakeProfitPercentage = 4;
  assert.equal((await invoke(transport, order, env)).status, 409);
  ranges.maxTakeProfitPercentage = 5;
  age = 61_000;
  assert.equal((await invoke(transport, order, env)).status, 409);
  age = 0;
  delete ranges.maxTakeProfitPercentage;
  assert.equal((await invoke(transport, order, env)).status, 409);
  assert.equal(posts, 0);
  ranges.maxTakeProfitPercentage = 5;
  assert.equal((await invoke(transport, order, env)).status, 202);
  includeZone = false;
  assert.equal((await invoke(transport, order, env)).status, 202);
  age = 61_000;
  assert.equal((await invoke(transport, order, env)).status, 409);
  assert.equal(posts, 2);
});
