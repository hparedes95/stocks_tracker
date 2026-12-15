import { createHmac, randomUUID, timingSafeEqual } from "node:crypto";
import { mkdir, open, readFile, rename } from "node:fs/promises";
import { homedir } from "node:os";
import { isAbsolute, join } from "node:path";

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
  const defaultSettlement = Object.hasOwn(eligible, String(order.instrument_id))
    ? eligible[order.instrument_id]
    : null;
  if (!["real", "cfd"].includes(defaultSettlement)) return null;

  if (order.action === "BUY" || order.action === "SELL") {
    const short = order.action === "SELL";
    const fields = ["usd", "stop_loss", "take_profit"];
    const explicit = Object.hasOwn(order, "leverage");
    const products = JSON.parse(env.TOSHI_DEMO_PRODUCTS ?? "{}");
    const venue = products[order.instrument_id];
    const settlement = explicit ? order.settlement : defaultSettlement;
    const leverage = explicit ? order.leverage : 1;
    const exposure = order.usd * leverage;
    if (!id(leverage) || leverage > 2147483647 || !["real", "cfd"].includes(settlement)
        || (settlement === "real" && (short || leverage !== 1))
        || (!explicit && (short || venue !== undefined))
        || (explicit && (!Array.isArray(venue?.[order.action]?.[settlement])
          || !venue[order.action][settlement].includes(leverage) || !positive(order.cost_limit_usd)))
        || !permittedFields(order, explicit ? [...fields, "leverage", "settlement", "cost_limit_usd"] : fields)
        || !positive(order.usd) || !positive(exposure) || (positive(maxUsd) && exposure > maxUsd)
        || !positive(order.stop_loss) || !positive(order.take_profit)
        || (short ? order.stop_loss <= order.take_profit : order.stop_loss >= order.take_profit)) return null;
    return {
      path: "/api/v3/trading/execution/demo/orders",
      status: 202,
      body: {
        action: "open", transaction: short ? "sellShort" : "buy", instrumentId: order.instrument_id,
        settlementType: settlement, orderType: "mkt", leverage,
        amount: order.usd, orderCurrency: "usd",
        stopLossRate: order.stop_loss, takeProfitRate: order.take_profit,
      },
      explicit,
      verify: (ack) => ack.referenceId === order.reference_id ? ack.orderId : null,
    };
  }
  const closeFields = order.position_side === "short" ? ["position_id", "units", "position_side"] : ["position_id", "units"];
  if (order.action === "CLOSE" && permittedFields(order, closeFields)
      && id(order.position_id) && positive(order.units)) {
    return {
      path: "/api/v1/trading/execution/demo/market-close-orders/positions/" + order.position_id,
      status: 200,
      body: { InstrumentID: order.instrument_id, UnitsToDeduct: null },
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

async function cashEntryAsk(http, env, instrumentId) {
  const response = await http(etoro + "/api/v2/market-data/rates?instrumentIds=" + instrumentId, {
    method: "GET", headers: etoroHeaders(env, randomUUID()), redirect: "error", signal: AbortSignal.timeout(3000),
  });
  if (response.status !== 200) return null;
  const { results } = await response.json();
  const matches = results.filter((row) => row.instrumentId === instrumentId);
  if (matches.length !== 1) return null;
  const [quote] = matches;
  if (typeof quote.date !== "string"
      || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?$/.test(quote.date)) return null;
  // eToro puede omitir la zona en las cotizaciones UTC.
  const timestamp = /(?:Z|[+-]\d{2}:\d{2})$/.test(quote.date) ? quote.date : quote.date + "Z";
  const age = Date.now() - Date.parse(timestamp);
  if (quote.quoteType !== "realtime" || !Number.isFinite(age) || age < 0 || age > 60_000
      || !positive(quote.bid) || !positive(quote.ask) || quote.ask < quote.bid) return null;
  return quote.ask;
}

function cashProtectionFits(order, product, ask) {
  if (ask === null || order.stop_loss >= ask || order.take_profit <= ask) return false;
  const within = (value, min, max) => Number.isFinite(min) && Number.isFinite(max)
    && min >= 0 && max >= min && value >= min - 1e-8 && value <= max + 1e-8;
  return within((1 - order.stop_loss / ask) * 100,
    product.minStopLossPercentage, product.maxStopLossPercentage)
    && within((order.take_profit / ask - 1) * 100,
      product.minTakeProfitPercentage, product.maxTakeProfitPercentage);
}

async function productAllows(http, env, order, body, costLimit) {
  async function preview(endpoint, input) {
    const response = await http(etoro + "/api/v2/trading/info/demo/" + endpoint, {
      method: "POST",
      headers: { "content-type": "application/json", ...etoroHeaders(env, randomUUID()) },
      body: JSON.stringify(input), redirect: "error", signal: AbortSignal.timeout(3000),
    });
    if (response.status !== 200) throw new Error("preview_unavailable");
    return response.json();
  }

  try {
    const cash = order.settlement === "real";
    const [eligibility, estimate, ask] = await Promise.all([
      preview("eligibility", { instrumentIds: [order.instrument_id], currency: "USD" }),
      preview("costs", body),
      cash ? cashEntryAsk(http, env, order.instrument_id) : null,
    ]);
    if (eligibility.currency?.toUpperCase() !== "USD" || eligibility.eligibilities.length !== 1) return false;
    const [instrument] = eligibility.eligibilities;
    if (instrument.instrumentId !== order.instrument_id
        || instrument.allowOpenPosition !== true || instrument.allowClosePosition !== true
        || !["all", "amountonly", "both", "amount"].includes(instrument.allowedOrderQuantityType?.toLowerCase())
        || !Number.isFinite(instrument.minPositionExposure) || instrument.minPositionExposure < 0
        || order.usd * order.leverage < instrument.minPositionExposure) return false;
    const direction = order.action === "SELL" ? "SHORT" : "LONG";
    const supported = instrument.leverageConfigs.some((product) => (
      product.direction?.toUpperCase() === direction && product.settlementType.toLowerCase() === order.settlement
      && product.isPotential === false && product.allowStopLossTakeProfit === true
      && product.leverageValues.includes(order.leverage)
      && Number.isFinite(product.minPositionAmount) && product.minPositionAmount >= 0
      && order.usd >= product.minPositionAmount
      && (!cash || cashProtectionFits(order, product, ask))
    ));
    if (!supported || estimate.instrumentId !== order.instrument_id || !Array.isArray(estimate.costs)
        || !estimate.costs.length || !estimate.costs.every(
          (cost) => cost.currency?.toUpperCase() === "USD" && Number.isFinite(cost.value),
        )) return false;
    return estimate.costs.reduce((sum, cost) => sum + Math.abs(cost.value), 0) <= costLimit;
  } catch {
    return false;
  }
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
    const exposure = order.usd * (order.leverage ?? 1);
    const reserve = exposure + costUsd + exposure * costPct / 100;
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

async function syncDirectory(path) {
  const directory = await open(path, "r");
  try {
    await directory.sync();
  } finally {
    await directory.close();
  }
}

async function writeReceipt(path, data) {
  const handle = await open(path, "wx", 0o600);
  try {
    await handle.writeFile(JSON.stringify(data));
    await handle.sync();
  } finally {
    await handle.close();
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
    const binding = createHmac("sha256", env.TOSHI_DEMO_GATEWAY_SECRET)
      .update(env.TOSHI_ETORO_APP_KEY + "\0" + env.TOSHI_ETORO_USER_KEY).digest("hex");
    const directory = env.TOSHI_DEMO_RECEIPT_DIR ?? join(homedir(), ".openclaw", "toshi-demo-receipts");
    if (!isAbsolute(directory)) return send(res, 503, { error: "receipt_storage_unavailable" });
    const receiptPath = (ref) => join(directory, binding + "-" + ref.toLowerCase() + ".json");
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
        const products = JSON.parse(env.TOSHI_DEMO_PRODUCTS ?? "{}");
        const reference = new URL(req.url ?? route, "http://localhost").searchParams.get("reference_id");
        if (reference !== null) {
          if (!uuid.test(reference)) return send(res, 400, { error: "invalid_reference" });
          try {
            const receipt = JSON.parse(await readFile(receiptPath(reference), "utf8"));
            if (!id(receipt.broker_order_id)) return send(res, 404, { error: "receipt_not_found" });
            return send(res, 200, { binding, receipt });
          } catch (error) {
            if (error.code === "ENOENT") return send(res, 404, { error: "receipt_not_found" });
            return send(res, 503, { error: "receipt_storage_unavailable" });
          }
        }
        if (!Object.keys(instruments).length) {
          return send(res, 503, { error: "policy_unavailable" });
        }
        return send(res, 200, {
          account: "demo", binding, instruments, max_usd: positive(maxUsd) ? maxUsd : null,
          max_risk_pct: accountRisk ? riskPct : null, cost_reserve_usd: accountRisk ? costUsd : null,
          cost_reserve_pct: accountRisk ? costPct : null,
          write_enabled: writeEnabled, products,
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
    if (request.explicit) {
      const reserve = accountRisk ? costUsd + order.usd * order.leverage * costPct / 100 : Infinity;
      const costLimit = Math.min(order.cost_limit_usd, reserve);
      if (!await productAllows(http, env, order, request.body, costLimit)
          || Date.parse(order.expires_at) <= Date.now()) {
        return send(res, 409, {
          account: "demo", reference_id: order.reference_id, error: "product_unavailable",
        });
      }
    }
    if (accountRisk && order.action !== "CLOSE"
        && (!await accountRiskAllows(http, env, order, riskPct, costUsd, costPct)
          || Date.parse(order.expires_at) <= Date.now())) {
      return send(res, 409, {
        account: "demo", reference_id: order.reference_id, error: "account_risk_rejected",
      });
    }

    const stored = receiptPath(order.reference_id);
    try {
      await mkdir(directory, { recursive: true, mode: 0o700 });
      await syncDirectory(join(directory, ".."));
      // Una intención con un resultado incierto queda reservada tras reiniciar.
      await writeReceipt(stored, {});
      await syncDirectory(directory);
    } catch (error) {
      return send(res, error.code === "EEXIST" ? 409 : 503, { error: "receipt_claim_unavailable" });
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
      const receipt = { account: "demo", reference_id: order.reference_id, broker_order_id: orderId };
      const temporary = stored + "." + randomUUID();
      await writeReceipt(temporary, receipt);
      await rename(temporary, stored);
      await syncDirectory(directory);
      return send(res, 202, receipt);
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
