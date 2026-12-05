import { createHmac, randomUUID, timingSafeEqual } from "node:crypto";

const route = "/toshi/demo/orders";
const etoro = "https://public-api.etoro.com";
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const positive = (value) => Number.isFinite(value) && value > 0;
const id = (value) => Number.isSafeInteger(value) && value > 0;
const commonFields = ["account", "action", "instrument_id", "reference_id", "expires_at"];

function permittedFields(order, actionFields) {
  const keys = [...commonFields, ...actionFields];
  return Object.keys(order).length === keys.length && keys.every((key) => Object.hasOwn(order, key));
}

function send(res, status, data) {
  res.writeHead(status, { "content-type": "application/json", "cache-control": "no-store" });
  res.end(JSON.stringify(data));
  return true;
}

function matchingSecret(header, secret) {
  const given = Buffer.from(header ?? "");
  const expected = Buffer.from("Bearer " + secret);
  return given.length === expected.length && timingSafeEqual(given, expected);
}

async function readOrder(req) {
  const chunks = [];
  let size = 0;
  for await (const chunk of req) {
    size += chunk.length;
    if (size > 4096) throw new Error("body_limit");
    chunks.push(chunk);
  }
  return JSON.parse(Buffer.concat(chunks).toString("utf8"));
}

function brokerRequest(order, env, maxUsd) {
  if (
    !order || order.account !== "demo" || typeof order.reference_id !== "string"
    || !uuid.test(order.reference_id)
    || !id(order.instrument_id) || order.instrument_id > 2147483647
    || typeof order.expires_at !== "string" || !order.expires_at.endsWith("+00:00")
    || !(Date.parse(order.expires_at) > Date.now())
  ) return null;

  const eligible = JSON.parse(env.TOSHI_DEMO_INSTRUMENTS ?? "{}");
  const settlement = Object.hasOwn(eligible, String(order.instrument_id))
    ? eligible[order.instrument_id]
    : null;
  if (!["real", "cfd"].includes(settlement)) return null;

  if (order.action === "BUY") {
    if (!permittedFields(order, ["usd", "stop_loss", "take_profit"])
        || !positive(order.usd) || (positive(maxUsd) && order.usd > maxUsd)
        || !positive(order.stop_loss) || !positive(order.take_profit)
        || order.stop_loss >= order.take_profit) return null;
    return {
      path: "/api/v3/trading/execution/demo/orders",
      status: 202,
      body: {
        action: "open", transaction: "buy", instrumentId: order.instrument_id,
        settlementType: settlement, orderType: "mkt", leverage: 1,
        amount: order.usd, orderCurrency: "usd",
        stopLossRate: order.stop_loss, takeProfitRate: order.take_profit,
      },
      verify: (ack) => ack.referenceId === order.reference_id ? ack.orderId : null,
    };
  }
  if (order.action === "CLOSE" && permittedFields(order, ["position_id", "units"])
      && id(order.position_id) && positive(order.units)) {
    return {
      path: "/api/v1/trading/execution/demo/market-close-orders/positions/" + order.position_id,
      status: 200,
      body: { InstrumentID: order.instrument_id, UnitsToDeduct: order.units },
      verify: ({ orderForClose: ack }) => (
        ack?.positionID === order.position_id && ack.instrumentID === order.instrument_id
          ? ack.orderID : null
      ),
    };
  }
  return null;
}

function etoroHeaders(env, reference) {
  return {
    "x-api-key": env.TOSHI_ETORO_APP_KEY,
    "x-user-key": env.TOSHI_ETORO_USER_KEY,
    "x-request-id": reference,
  };
}

async function accountRiskAllows(http, env, order, riskPct, costUsd, costPct) {
  try {
    const reply = await http(etoro + "/api/v1/trading/info/demo/pnl", {
      method: "GET", headers: etoroHeaders(env, randomUUID()), redirect: "error", signal: AbortSignal.timeout(3000),
    });
    if (reply.status !== 200) return false;
    const { clientPortfolio: portfolio } = await reply.json();
    if (!Array.isArray(portfolio.positions)
        || !["orders", "ordersForOpen", "ordersForClose"].every(
          (field) => Array.isArray(portfolio[field]) && portfolio[field].length === 0,
        )
        || (portfolio.mirrors !== undefined
          && (!Array.isArray(portfolio.mirrors) || portfolio.mirrors.length > 0))) return false;
    const reserve = order.usd + costUsd + order.usd * costPct / 100;
    if (!Number.isFinite(portfolio.credit) || portfolio.credit < reserve) return false;
    let equity = portfolio.credit;
    for (const position of portfolio.positions) {
      if (!Number.isFinite(position.amount) || position.amount < 0
          || !Number.isFinite(position.unrealizedPnL?.pnL)) return false;
      equity += position.amount + position.unrealizedPnL.pnL;
    }
    return positive(equity) && reserve <= equity * riskPct / 100;
  } catch {
    return false;
  }
}

export function demoHandler(env = process.env, http = fetch) {
  return async (req, res) => {
    if (!["GET", "POST"].includes(req.method)) return send(res, 405, { error: "method" });
    if (env.TOSHI_DEMO_GATEWAY_ENABLED !== "1" || !env.TOSHI_DEMO_GATEWAY_SECRET
        || !env.TOSHI_ETORO_APP_KEY || !env.TOSHI_ETORO_USER_KEY) {
      return send(res, 503, { error: "disabled" });
    }
    if (!matchingSecret(req.headers.authorization, env.TOSHI_DEMO_GATEWAY_SECRET)) {
      return send(res, 401, { error: "unauthorized" });
    }
    const writeEnabled = env.TOSHI_DEMO_GATEWAY_WRITE_ENABLED === "1";
    const maxUsd = Number(env.TOSHI_DEMO_MAX_USD);
    const riskPct = Number(env.TOSHI_DEMO_GATEWAY_MAX_RISK_PCT);
    const costUsd = Number(env.TOSHI_DEMO_GATEWAY_COST_RESERVE_USD);
    const costPct = Number(env.TOSHI_DEMO_GATEWAY_COST_RESERVE_PCT ?? 0);
    const accountRisk = positive(riskPct) && riskPct <= 100 && positive(costUsd)
      && Number.isFinite(costPct) && costPct >= 0 && costPct < 100;
    const accountConfig = env.TOSHI_DEMO_GATEWAY_MAX_RISK_PCT !== undefined
      || env.TOSHI_DEMO_GATEWAY_COST_RESERVE_USD !== undefined
      || env.TOSHI_DEMO_GATEWAY_COST_RESERVE_PCT !== undefined;
    if ((accountConfig && !accountRisk) || (writeEnabled && !positive(maxUsd) && !accountRisk)) {
      return send(res, 503, { error: "policy_unavailable" });
    }
    if (req.method === "GET") {
      try {
        const instruments = JSON.parse(env.TOSHI_DEMO_INSTRUMENTS ?? "{}");
        const binding = createHmac("sha256", env.TOSHI_DEMO_GATEWAY_SECRET)
          .update(env.TOSHI_ETORO_APP_KEY + "\0" + env.TOSHI_ETORO_USER_KEY).digest("hex");
        if (!Object.keys(instruments).length) {
          return send(res, 503, { error: "policy_unavailable" });
        }
        return send(res, 200, {
          account: "demo", binding, instruments, max_usd: positive(maxUsd) ? maxUsd : null,
          max_risk_pct: accountRisk ? riskPct : null, cost_reserve_usd: accountRisk ? costUsd : null,
          cost_reserve_pct: accountRisk ? costPct : null,
          write_enabled: writeEnabled,
        });
      } catch {
        return send(res, 503, { error: "policy_unavailable" });
      }
    }
    if (!writeEnabled) return send(res, 403, { error: "write_disabled" });
    let order, request;
    try {
      order = await readOrder(req);
      request = brokerRequest(order, env, maxUsd);
    } catch {
      return send(res, 400, { error: "invalid_request" });
    }
    if (!request) return send(res, 400, { error: "invalid_order" });
    if (accountRisk && order.action === "BUY"
        && (!await accountRiskAllows(http, env, order, riskPct, costUsd, costPct)
          || Date.parse(order.expires_at) <= Date.now())) {
      return send(res, 409, {
        account: "demo", reference_id: order.reference_id, error: "account_risk_rejected",
      });
    }

    try {
      const result = await http(etoro + request.path, {
        method: "POST",
        headers: {
          "content-type": "application/json",
          ...etoroHeaders(env, order.reference_id),
        },
        body: JSON.stringify(request.body),
        redirect: "error",
        signal: AbortSignal.timeout(8000),
      });
      if (result.status !== request.status) return send(res, 502, { error: "uncertain" });
      const orderId = request.verify(await result.json());
      if (!id(orderId)) return send(res, 502, { error: "uncertain" });
      return send(res, 202, {
        account: "demo", reference_id: order.reference_id, broker_order_id: orderId,
      });
    } catch {
      return send(res, 502, { error: "uncertain" });
    }
  };
}

export default {
  id: "toshi-demo",
  register(api) {
    api.registerHttpRoute({ path: route, auth: "plugin", match: "exact", handler: demoHandler() });
  },
};
