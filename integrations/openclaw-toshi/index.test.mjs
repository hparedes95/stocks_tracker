import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { Readable } from "node:stream";
import test from "node:test";

import plugin, { demoHandler } from "./index.mjs";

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

async function invoke(transport, order, env = environment, authorization = "Bearer test-secret", method = "POST") {
  const request = Object.assign(Readable.from([Buffer.from(JSON.stringify(order))]), {
    method,
    headers: { authorization },
  });
  const reply = {};
  const handled = await demoHandler(env, transport)(request, {
    writeHead(status) { reply.status = status; },
    end(payload) { reply.body = JSON.parse(payload); },
  });
  assert.equal(handled, true);
  return reply;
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

test("close sends explicit units and rejects a different position in the acknowledgement", async () => {
  const { account, instrument_id, reference_id, expires_at } = purchase();
  const order = { account, action: "CLOSE", instrument_id, reference_id, expires_at,
    units: 0.1, position_id: 123 };
  const transport = (positionID) => async (url, options) => {
    assert.equal(url, "https://public-api.etoro.com/api/v1/trading/execution/demo/market-close-orders/positions/123");
    assert.deepEqual(JSON.parse(options.body), { InstrumentID: 101, UnitsToDeduct: 0.1 });
    return { status: 200, json: async () => ({
      orderForClose: { positionID, instrumentID: 101, orderID: 42 },
    }) };
  };
  assert.equal((await invoke(transport(123), order)).status, 202);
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
