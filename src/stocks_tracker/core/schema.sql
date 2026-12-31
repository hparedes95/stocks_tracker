-- Esquema del almacen analitico (DuckDB).
-- Un solo escritor (el ETL) y muchos lectores (la UI, en read_only).

-- ============ MAESTROS ============
CREATE TABLE IF NOT EXISTS instruments (
  ticker          VARCHAR PRIMARY KEY,
  name            VARCHAR,
  asset_class     VARCHAR,          -- equity|etf|index|crypto|commodity|fx|macro
  exchange        VARCHAR,
  currency        VARCHAR,
  country         VARCHAR,
  gics_sector     VARCHAR,
  gics_industry   VARCHAR,
  investment_type VARCHAR,          -- growth|value|dividend|etf|index|crypto|commodity
  market_cap      DOUBLE,
  is_active       BOOLEAN DEFAULT TRUE,
  first_seen      DATE,
  last_seen       DATE,
  tv_symbol       VARCHAR,          -- 'NASDAQ:AAPL'
  tv_exchange     VARCHAR,
  tv_verified     BOOLEAN DEFAULT FALSE,
  tv_source       VARCHAR,          -- rule|override|manual
  updated_at      TIMESTAMP
);

CREATE TABLE IF NOT EXISTS universe_membership (
  universe   VARCHAR,
  ticker     VARCHAR,
  valid_from DATE,
  valid_to   DATE,                  -- NULL = vigente
  PRIMARY KEY (universe, ticker, valid_from)
);

-- ============ PRECIOS ============
CREATE TABLE IF NOT EXISTS prices_daily (
  ticker      VARCHAR,
  date        DATE,
  open        DOUBLE,
  high        DOUBLE,
  low         DOUBLE,
  close       DOUBLE,
  adj_close   DOUBLE,               -- canonico para retornos e indicadores
  volume      BIGINT,
  source      VARCHAR,
  ingested_at TIMESTAMP,
  PRIMARY KEY (ticker, date)
);

CREATE TABLE IF NOT EXISTS corporate_actions (
  ticker      VARCHAR,
  date        DATE,
  action_type VARCHAR,              -- dividend|split
  value       DOUBLE,
  PRIMARY KEY (ticker, date, action_type)
);

-- ============ FUNDAMENTALES ============
-- Snapshot con fecha, NO serie point-in-time. Ver docs/00 seccion 6 punto 3:
-- esto invalida el backtest de factores fundamentales hasta acumular historico.
CREATE TABLE IF NOT EXISTS fundamentals_snapshot (
  ticker              VARCHAR,
  as_of               DATE,
  trailing_pe         DOUBLE,
  forward_pe          DOUBLE,
  peg_ratio           DOUBLE,
  price_to_book       DOUBLE,
  price_to_sales      DOUBLE,
  ev_to_ebitda        DOUBLE,
  ev_to_revenue       DOUBLE,
  fcf_yield           DOUBLE,
  earnings_yield      DOUBLE,
  gross_margin        DOUBLE,
  operating_margin    DOUBLE,
  profit_margin       DOUBLE,
  roe                 DOUBLE,
  roa                 DOUBLE,
  revenue_growth_yoy  DOUBLE,
  earnings_growth_yoy DOUBLE,
  debt_to_equity      DOUBLE,
  net_debt_to_ebitda  DOUBLE,
  current_ratio       DOUBLE,
  dividend_yield      DOUBLE,
  payout_ratio        DOUBLE,
  shares_outstanding  DOUBLE,
  beta                DOUBLE,
  market_cap          DOUBLE,
  currency            VARCHAR,
  source              VARCHAR,
  completeness        DOUBLE,       -- fraccion de campos no nulos
  PRIMARY KEY (ticker, as_of)
);

CREATE TABLE IF NOT EXISTS earnings_events (
  ticker       VARCHAR,
  report_date  DATE,
  period       VARCHAR,
  eps_estimate DOUBLE,
  eps_actual   DOUBLE,
  surprise_pct DOUBLE,
  PRIMARY KEY (ticker, report_date)
);

-- ============ MACRO ============
CREATE TABLE IF NOT EXISTS macro_series (
  series_id VARCHAR,
  date      DATE,
  value     DOUBLE,
  source    VARCHAR,
  PRIMARY KEY (series_id, date)
);

-- ============ CALCULADOS ============
CREATE TABLE IF NOT EXISTS indicators_daily (
  ticker           VARCHAR,
  date             DATE,
  close            DOUBLE,
  sma20            DOUBLE,
  sma50            DOUBLE,
  sma200           DOUBLE,
  ema12            DOUBLE,
  ema26            DOUBLE,
  macd             DOUBLE,
  macd_signal      DOUBLE,
  macd_hist        DOUBLE,
  rsi14            DOUBLE,
  adx14            DOUBLE,
  plus_di          DOUBLE,
  minus_di         DOUBLE,
  atr14            DOUBLE,
  atr_pct          DOUBLE,
  bb_upper         DOUBLE,
  bb_lower         DOUBLE,
  bb_width         DOUBLE,
  bb_pctb          DOUBLE,
  realized_vol_20  DOUBLE,
  realized_vol_60  DOUBLE,
  realized_vol_252 DOUBLE,
  obv              DOUBLE,
  rel_volume_20    DOUBLE,
  roc_1m           DOUBLE,
  roc_3m           DOUBLE,
  roc_6m           DOUBLE,
  roc_12m          DOUBLE,
  mom_12_1         DOUBLE,
  ret_1d           DOUBLE,
  ret_5d           DOUBLE,
  dist_52w_high    DOUBLE,
  dist_52w_low     DOUBLE,
  drawdown         DOUBLE,
  max_dd_1y        DOUBLE,
  above_sma200     BOOLEAN,
  above_sma50      BOOLEAN,
  golden_cross     BOOLEAN,
  death_cross      BOOLEAN,
  days_above_sma200 INTEGER,
  rs_vs_bench_3m   DOUBLE,
  support_near     DOUBLE,        -- soporte inmediatamente por debajo del precio
  resistance_near  DOUBLE,        -- resistencia inmediatamente por encima
  PRIMARY KEY (ticker, date)
);

CREATE TABLE IF NOT EXISTS factor_scores (
  ticker                VARCHAR,
  date                  DATE,
  weights_hash          VARCHAR,
  peer_group            VARCHAR,
  value_z               DOUBLE,
  growth_z              DOUBLE,
  quality_z             DOUBLE,
  momentum_z            DOUBLE,
  lowvol_z              DOUBLE,
  dividend_z            DOUBLE,
  technical_z           DOUBLE,
  composite             DOUBLE,
  composite_rank_sector INTEGER,
  composite_pctile      DOUBLE,
  coverage              DOUBLE,
  PRIMARY KEY (ticker, date, weights_hash)
);

CREATE TABLE IF NOT EXISTS factor_contributions (
  ticker       VARCHAR,
  date         DATE,
  weights_hash VARCHAR,
  factor       VARCHAR,
  zscore       DOUBLE,
  weight       DOUBLE,
  contribution DOUBLE,
  PRIMARY KEY (ticker, date, weights_hash, factor)
);

CREATE TABLE IF NOT EXISTS signals (
  ticker    VARCHAR,
  date      DATE,
  signal_id VARCHAR,
  direction VARCHAR,                -- bullish|bearish|neutral
  strength  DOUBLE,                 -- 0..1
  detail    VARCHAR,
  PRIMARY KEY (ticker, date, signal_id)
);

-- Evidencia historica por senal Y ambito. Una senal validada en acciones NO
-- esta validada en cripto: los regimenes y la microestructura no se parecen.
CREATE TABLE IF NOT EXISTS signal_evidence (
  signal_id         VARCHAR,
  scope             VARCHAR,        -- equity_us|equity_eu|crypto
  horizon_days      INTEGER,
  evidence          VARCHAR,        -- validada|debil|no_validada|sin_datos
  ic_ir             DOUBLE,
  hit_rate          DOUBLE,
  avg_excess_ret    DOUBLE,
  n_obs             INTEGER,        -- eventos
  n_dates           INTEGER,        -- fechas distintas: el n que sostiene el t
  t_stat            DOUBLE,         -- HAC agrupado por fecha
  p_value           DOUBLE,
  q_value           DOUBLE,         -- Benjamini-Hochberg sobre toda la familia
  n_tests           INTEGER,        -- pruebas hechas en la tanda
  ci_low            DOUBLE,         -- intervalo del exceso medio al 95 %
  ci_high           DOUBLE,
  git_commit        VARCHAR,        -- trazabilidad: ver core/lineage.py
  config_hash       VARCHAR,
  data_from         VARCHAR,
  data_to           VARCHAR,
  n_rows            INTEGER,
  oos_from          DATE,
  oos_to            DATE,
  costs_bps_assumed DOUBLE,
  updated_at        TIMESTAMP,
  PRIMARY KEY (signal_id, scope, horizon_days)
);

CREATE TABLE IF NOT EXISTS breadth_daily (
  date                DATE,
  scope               VARCHAR,      -- 'SP100'|'IBEX35'|'GICS:Energy'
  n_constituents      INTEGER,
  pct_above_sma50     DOUBLE,
  pct_above_sma200    DOUBLE,
  advances            INTEGER,
  declines            INTEGER,
  ad_line             DOUBLE,
  new_highs_52w       INTEGER,
  new_lows_52w        INTEGER,
  pct_rsi_overbought  DOUBLE,
  pct_rsi_oversold    DOUBLE,
  median_ret_1d       DOUBLE,
  median_ret_1m       DOUBLE,
  avg_pairwise_corr   DOUBLE,     -- correlacion media entre pares (60 sesiones)
  PRIMARY KEY (date, scope)
);

-- Posicion de cada sector en el grafico de rotacion. Describe donde esta cada
-- sector AHORA; los cuadrantes ordenan lo que ya ha pasado, no lo que vendra.
CREATE TABLE IF NOT EXISTS sector_rotation (
  date             DATE,
  etf              VARCHAR,
  sector           VARCHAR,
  ratio            DOUBLE,        -- fuerza relativa normalizada (100 = como el indice)
  momentum         DOUBLE,        -- momentum de esa fuerza relativa
  cuadrante        VARCHAR,       -- Lidera|Se debilita|Rezagado|Mejora
  estela_ratio     VARCHAR,       -- JSON con el recorrido de las ultimas semanas
  estela_momentum  VARCHAR,
  PRIMARY KEY (date, etf)
);

CREATE TABLE IF NOT EXISTS regime_daily (
  date              DATE PRIMARY KEY,
  vix               DOUBLE,
  vix_percentile_1y DOUBLE,
  copper_gold_ratio DOUBLE,
  dxy_ret_3m        DOUBLE,
  gold_ret_3m       DOUBLE,
  oil_ret_3m        DOUBLE,
  pct_above_sma200  DOUBLE,
  spy_vs_ief_3m     DOUBLE,
  xly_vs_xlp_3m     DOUBLE,
  risk_score        DOUBLE,         -- -100 (risk-off) .. +100 (risk-on)
  regime            VARCHAR,
  components        VARCHAR         -- JSON con el desglose, para explicabilidad
);

-- ============ USUARIO ============
CREATE TABLE IF NOT EXISTS watchlist (
  ticker       VARCHAR,
  list_name    VARCHAR DEFAULT 'default',
  added_at     TIMESTAMP,
  added_price  DOUBLE,
  note         VARCHAR,
  target_price DOUBLE,
  PRIMARY KEY (ticker, list_name)
);

-- Posiciones reales del usuario, introducidas a mano. No se conecta con ningun
-- broker: sirve para ver la cartera junto al analisis y para que las alertas de
-- ambito `portfolio` sepan que se tiene en cartera.
CREATE TABLE IF NOT EXISTS positions (
  id         VARCHAR PRIMARY KEY,
  ticker     VARCHAR,
  qty        DOUBLE,
  avg_cost   DOUBLE,
  currency   VARCHAR,
  opened_at  DATE,
  closed_at  DATE,
  note       VARCHAR,
  updated_at TIMESTAMP
);

-- Alertas disparadas. `triggered_at` sirve tambien para el periodo de espera:
-- sin el, la misma alerta se repetiria cada dia mientras la condicion siga
-- siendo cierta, y en una semana dejarian de leerse.
CREATE TABLE IF NOT EXISTS alerts (
  id           VARCHAR PRIMARY KEY,
  rule_id      VARCHAR,
  ticker       VARCHAR,           -- NULL en las reglas de ambito 'market'
  triggered_at TIMESTAMP,
  message      VARCHAR,
  payload      VARCHAR,           -- JSON con los valores que dispararon la regla
  delivered    BOOLEAN DEFAULT FALSE,
  channel      VARCHAR,
  acknowledged BOOLEAN DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS idx_alerts_rule ON alerts(rule_id, triggered_at);

-- Titulares opcionales. El sentimiento es lexico y orientativo, no una señal
-- predictiva; se guarda el metodo para que nunca parezca una cifra de la API.
CREATE TABLE IF NOT EXISTS news_items (
  source       VARCHAR,
  external_id  VARCHAR,
  ticker       VARCHAR,
  published_at TIMESTAMP,
  headline     VARCHAR,
  summary      VARCHAR,
  url          VARCHAR,
  sentiment    DOUBLE,
  sentiment_method VARCHAR,
  ingested_at  TIMESTAMP,
  PRIMARY KEY (source, external_id)
);
CREATE INDEX IF NOT EXISTS idx_news_ticker ON news_items(ticker, published_at);

-- ============ OPERACION ============
CREATE TABLE IF NOT EXISTS ingest_log (
  run_id       VARCHAR,
  started_at   TIMESTAMP,
  finished_at  TIMESTAMP,
  task         VARCHAR,
  target       VARCHAR,
  status       VARCHAR,             -- OK|PARTIAL|FAILED|RATE_LIMITED
  rows_written INTEGER,
  requests_used INTEGER,
  error        VARCHAR
);

-- Que problemas tienen los datos, comprobado ANTES de calcular con ellos.
-- Se guarda historico y no solo el estado de hoy: la pregunta que hay que
-- poder contestar es "¿desde cuando pasa esto?", y con una foto del ultimo
-- momento no se contesta.
CREATE TABLE IF NOT EXISTS data_quality (
  date       DATE,                  -- a que fecha se refiere el problema
  ticker     VARCHAR,               -- NULL si afecta al conjunto
  check_name VARCHAR,
  passed     BOOLEAN,
  detail     VARCHAR,
  severity   VARCHAR,               -- info|aviso|bloquea
  checked_at TIMESTAMP,
  run_id     VARCHAR
);

-- Resultado de contrastar el mismo precio entre proveedores. NO se guarda una
-- fila por cada precio del almacen: solo por los que se han cruzado de verdad
-- (cartera, senales y muestra aleatoria). Marcar 800.000 filas con un
-- "verificado" que nadie ha comprobado seria peor que no marcarlas.
--
-- `por_fuente` guarda el JSON con lo que dijo cada proveedor, tambien cuando
-- todos concuerdan: sin los numeros de partida el veredicto es una opinion que
-- no se puede revisar despues.
CREATE TABLE IF NOT EXISTS price_consensus (
  ticker       VARCHAR,
  date         DATE,
  valor        DOUBLE,               -- NULL si no hay consenso
  veredicto    VARCHAR,              -- verificado|aviso|degradado|invalido|desconocido
  dispersion   DOUBLE,               -- (max-min)/mediana, en fraccion
  n_fuentes    INTEGER,
  por_fuente   VARCHAR,              -- JSON {proveedor: precio}
  discrepantes VARCHAR,
  checked_at   TIMESTAMP,
  run_id       VARCHAR,
  PRIMARY KEY (ticker, date)
);
CREATE INDEX IF NOT EXISTS idx_consensus_veredicto
  ON price_consensus(veredicto, date);

-- Contraste entre lo que dice el broker y lo que cree el programa. Se guarda
-- cada revision, tambien las que cuadran: sin el historico no se distingue "hoy
-- cuadra" de "hace tres meses que nadie mira".
CREATE TABLE IF NOT EXISTS reconciliation (
  checked_at TIMESTAMP,
  venue      VARCHAR,
  ticker     VARCHAR,               -- NULL en las diferencias de efectivo
  campo      VARCHAR,               -- qty|avg_cost|cash|posicion_ausente|...
  broker     DOUBLE,
  propio     DOUBLE,
  diferencia DOUBLE,
  estado     VARCHAR,               -- cuadra|difiere
  detalle    VARCHAR,
  run_id     VARCHAR
);
CREATE INDEX IF NOT EXISTS idx_reconciliation_fecha
  ON reconciliation(checked_at, estado);

-- Registro unico de calculos: que entro, que salio y con que version del
-- codigo. No sustituye a `data_quality`, `ingest_log` ni `bot_decisions`, que
-- responden a preguntas propias; contesta a la unica que hasta ahora no tenia
-- respuesta: "¿como se llego a ESTE numero?".
--
-- No se guarda una fila por dato calculado —serian millones y nadie las
-- leeria—: una por EJECUCION de cada paso, con el resumen de lo que entro y lo
-- que salio. Con eso y el `git_commit` un resultado se puede reproducir.
CREATE TABLE IF NOT EXISTS audit_log (
  run_id      VARCHAR,
  paso        VARCHAR,               -- ingest|compute|scores|backtest|audit|bot
  empezado    TIMESTAMP,
  terminado   TIMESTAMP,
  entrada     VARCHAR,               -- JSON: que se leyo y cuanto
  salida      VARCHAR,               -- JSON: que se escribio y cuanto
  git_commit  VARCHAR,
  config_hash VARCHAR,
  estado      VARCHAR,               -- ok|error|rechazado
  detalle     VARCHAR
);
CREATE INDEX IF NOT EXISTS idx_audit_paso ON audit_log(paso, empezado);

-- Barras concretas cuyo OHLC no puede ser cierto (maximo por debajo del
-- minimo, cierre fuera del rango). No se borran de `prices_daily`: borrarlas
-- destruiria la prueba y ademas el proveedor las volveria a mandar identicas en
-- la siguiente descarga. Se apuntan aqui y el calculo las trata como si el
-- rango del dia no existiera, que es lo unico honesto que se puede hacer cuando
-- no se sabe cual de los cuatro numeros es el equivocado.
CREATE TABLE IF NOT EXISTS prices_quarantine (
  ticker      VARCHAR,
  date        DATE,
  motivo      VARCHAR,
  detected_at TIMESTAMP,
  run_id      VARCHAR,
  PRIMARY KEY (ticker, date)
);

-- ============ BOT DE TRADING (fase 6) ============
-- Herramienta personal de experimentacion. El usuario opera su propio dinero
-- bajo su exclusiva responsabilidad. Ninguna metrica pasada garantiza
-- resultados futuros. Esto no es asesoramiento financiero ni fiscal.

CREATE TABLE IF NOT EXISTS strategies (
  strategy_id    VARCHAR PRIMARY KEY,   -- 'momentum_multifactor_v1'
  name           VARCHAR,
  version        VARCHAR,
  enabled        BOOLEAN DEFAULT FALSE,
  mode           VARCHAR,               -- simulated|paper|live
  params         VARCHAR,               -- JSON: copia congelada del YAML al activar
  params_hash    VARCHAR,               -- detecta cambios de parametros a posteriori
  activated_at   TIMESTAMP,
  deactivated_at TIMESTAMP,
  note           VARCHAR
);

CREATE TABLE IF NOT EXISTS bot_runs (
  run_id      VARCHAR PRIMARY KEY,      -- ULID
  strategy_id VARCHAR,
  mode        VARCHAR,
  phase       VARCHAR,                  -- propose|execute|monitor|reconcile|eod
  started_at  TIMESTAMP,
  finished_at TIMESTAMP,
  status      VARCHAR,                  -- OK|PARTIAL|FAILED|HALTED
  market_open BOOLEAN,
  equity_start DOUBLE,
  equity_end   DOUBLE,
  n_intents   INTEGER,
  n_approved  INTEGER,
  n_submitted INTEGER,
  n_filled    INTEGER,
  error       VARCHAR
);

CREATE TABLE IF NOT EXISTS intents (
  intent_id          VARCHAR PRIMARY KEY,   -- ULID
  run_id             VARCHAR,
  strategy_id        VARCHAR,
  created_at         TIMESTAMP,
  ticker             VARCHAR,
  tv_symbol          VARCHAR,
  side               VARCHAR,               -- buy|sell
  intent_type        VARCHAR,               -- open|add|trim|close|stop_exit|rebalance
  qty_requested      DOUBLE,
  notional_requested DOUBLE,
  qty_approved       DOUBLE,                -- tras RESIZE del riesgo
  notional_approved  DOUBLE,
  ref_price          DOUBLE,
  stop_price         DOUBLE,
  stop_atr_mult      DOUBLE,
  risk_amount        DOUBLE,                -- dinero en riesgo hasta el stop
  rationale          VARCHAR,               -- JSON
  score_pctile       DOUBLE,
  regime             VARCHAR,
  risk_verdict       VARCHAR,               -- APPROVE|RESIZE|VETO
  risk_notes         VARCHAR,               -- JSON: reglas evaluadas y su holgura
  status             VARCHAR,               -- PENDING|APPROVED|...|FILLED|FAILED
  expires_at         TIMESTAMP,
  decided_by         VARCHAR,
  decided_at         TIMESTAMP,
  decision_note      VARCHAR
);
CREATE INDEX IF NOT EXISTS idx_intents_status ON intents(status, expires_at);

CREATE TABLE IF NOT EXISTS orders (
  client_order_id  VARCHAR PRIMARY KEY,  -- DETERMINISTA: 'st-{intent_id}' -> idempotencia
  broker_order_id  VARCHAR,
  intent_id        VARCHAR,
  run_id           VARCHAR,
  mode             VARCHAR,
  broker           VARCHAR,
  ticker           VARCHAR,
  side             VARCHAR,
  order_type       VARCHAR,
  tif              VARCHAR,
  qty              DOUBLE,
  notional         DOUBLE,
  limit_price      DOUBLE,
  stop_price       DOUBLE,
  status           VARCHAR,
  filled_qty       DOUBLE DEFAULT 0,
  filled_avg_price DOUBLE,
  submitted_at     TIMESTAMP,
  updated_at       TIMESTAMP,
  filled_at        TIMESTAMP,
  reject_reason    VARCHAR,
  raw              VARCHAR                -- JSON
);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(mode, status);

CREATE TABLE IF NOT EXISTS fills (
  fill_id         VARCHAR PRIMARY KEY,
  client_order_id VARCHAR,
  broker_order_id VARCHAR,
  ticker          VARCHAR,
  side            VARCHAR,
  qty             DOUBLE,
  price           DOUBLE,
  filled_at       TIMESTAMP,
  commission      DOUBLE DEFAULT 0,
  slippage_bps    DOUBLE,                -- frente al ref_price del intent
  mode            VARCHAR
);

CREATE TABLE IF NOT EXISTS portfolio_snapshots (
  snapshot_at        TIMESTAMP,
  mode               VARCHAR,
  strategy_id        VARCHAR,
  cash               DOUBLE,
  equity             DOUBLE,
  long_market_value  DOUBLE,
  buying_power       DOUBLE,
  n_positions        INTEGER,
  gross_exposure_pct DOUBLE,
  daytrade_count     INTEGER,
  peak_equity        DOUBLE,
  drawdown_pct       DOUBLE,
  pnl_day            DOUBLE,
  pnl_total          DOUBLE,
  benchmark_equity   DOUBLE,
  positions          VARCHAR,            -- JSON: foto completa para auditoria
  PRIMARY KEY (snapshot_at, mode)
);

-- Estado gestionado por NOSOTROS, no por el broker: Alpaca rechaza bracket y
-- OCO en ordenes fraccionadas, asi que los stops son sinteticos y viven aqui.
CREATE TABLE IF NOT EXISTS bot_positions (
  ticker                    VARCHAR,
  mode                      VARCHAR,
  strategy_id               VARCHAR,
  qty                       DOUBLE,
  avg_entry_price           DOUBLE,
  opened_at                 TIMESTAMP,
  stop_price                DOUBLE,
  stop_type                 VARCHAR,     -- atr_fixed|atr_trailing
  highest_close_since_entry DOUBLE,
  target_weight             DOUBLE,
  entry_intent_id           VARCHAR,
  max_hold_until            DATE,
  last_reviewed_at          TIMESTAMP,
  PRIMARY KEY (ticker, mode)
);

-- Invariante de auditoria: cualquier ticker candidato de cualquier ciclo deja
-- AL MENOS una fila aqui, incluidos los descartados. Sin eso, la pregunta
-- "por que no compro X el dia Y" no tiene respuesta.
CREATE TABLE IF NOT EXISTS decision_log (
  decision_id VARCHAR PRIMARY KEY,
  run_id      VARCHAR,
  -- 'at' a secas es palabra reservada en DuckDB: obligaria a entrecomillarla
  -- en cada consulta, incluidas las que se escriben a mano para investigar.
  logged_at   TIMESTAMP,
  mode        VARCHAR,
  strategy_id VARCHAR,
  ticker      VARCHAR,
  decision    VARCHAR,
  reason_code VARCHAR,                   -- enum estable, apto para filtrar en SQL
  reason_text VARCHAR,                   -- frase legible
  context     VARCHAR                    -- JSON
);
CREATE INDEX IF NOT EXISTS idx_decision_ticker_date ON decision_log(ticker, logged_at);

CREATE TABLE IF NOT EXISTS risk_violations (
  id           VARCHAR PRIMARY KEY,
  logged_at    TIMESTAMP,
  run_id       VARCHAR,
  mode         VARCHAR,
  rule_id      VARCHAR,
  severity     VARCHAR,                  -- info|warn|block|kill
  ticker       VARCHAR,
  observed     DOUBLE,
  limit_value  DOUBLE,
  headroom     DOUBLE,
  action_taken VARCHAR,                  -- resize|veto|halt_new|flatten
  detail       VARCHAR                   -- JSON
);

CREATE TABLE IF NOT EXISTS bot_state (
  mode             VARCHAR PRIMARY KEY,
  state            VARCHAR,              -- RUNNING|HALT_NEW|FLATTEN_PENDING|HALTED
  autonomy         VARCHAR,              -- semi|auto
  halted_at        TIMESTAMP,
  halt_rule        VARCHAR,
  halt_detail      VARCHAR,
  rearmed_at       TIMESTAMP,
  rearmed_by       VARCHAR,
  rearm_note       VARCHAR,
  peak_equity      DOUBLE,
  day_start_equity DOUBLE,
  day_start_date   DATE,
  updated_at       TIMESTAMP
);

-- ============ SESION VIGENTE ============
-- La fecha sobre la que se muestra y se calcula TODO. Es una vista y no una
-- consulta repetida en cada sitio porque el dia que dejaron de coincidir el
-- dashboard se vacio: unas consultas miraban el ultimo dia de indicadores
-- (donde habia un solo valor, el que acabo de descargarse antes que los demas)
-- y otras el ultimo dia de scores, y los JOIN entre ambas no devolvian nada.
--
-- "Vigente" no es "la mas reciente": es la mas reciente que reune al menos al
-- 60 % de los valores del dia mas poblado. Asi ni el bitcoin cotizando un
-- domingo ni un ticker que va por delante arrastran a los seiscientos.
CREATE OR REPLACE VIEW current_session AS
WITH counts AS (
  SELECT i.date AS date, COUNT(*) AS n
  FROM indicators_daily i
  JOIN instruments inst USING (ticker)
  WHERE inst.asset_class IN ('equity', 'etf')
  GROUP BY i.date
  ORDER BY i.date DESC
  LIMIT 30
)
SELECT date, n
FROM counts
WHERE n >= (SELECT MAX(n) FROM counts) * 0.6
ORDER BY date DESC
LIMIT 1;

-- Informes de la puerta 1. Se guardan para que el veredicto no dependa de que
-- alguien mire una consola: la validacion se ejecuta sola y el resultado se lee
-- en el dashboard.
CREATE TABLE IF NOT EXISTS gate_reports (
  report_id   VARCHAR PRIMARY KEY,
  logged_at   TIMESTAMP,
  strategy_id VARCHAR,
  preset      VARCHAR,
  passed      BOOLEAN,
  blockers    VARCHAR,               -- JSON
  checks      VARCHAR,               -- JSON
  sessions    INTEGER,
  trades      INTEGER,
  equity_start DOUBLE,
  equity_end   DOUBLE,
  data_from   DATE,
  data_to     DATE
);

-- ============ DIARIO DE DECISIONES ============
-- Por que compraste, ESCRITO ANTES de saber si salio bien.
--
-- Existe para corregir el sesgo retrospectivo, que no se corrige con buena
-- intencion: cuando algo sale bien, el recuerdo del motivo se reescribe solo
-- para que encaje, y se aprende una leccion que nunca ocurrio. La unica defensa
-- conocida es dejarlo por escrito antes y releerlo despues sin retocarlo.
--
-- La foto del momento (precio, percentil, RSI, regimen) se guarda AUTOMATICA y
-- no se teclea: es lo que de verdad se sabia ese dia, no lo que se recuerda
-- haber sabido.
--
-- Se registran tambien las decisiones de NO comprar y de esperar. Son la mitad
-- de las decisiones que se toman y no dejan rastro en ningun sitio: sin ellas
-- el diario solo guarda los aciertos posibles.
CREATE TABLE IF NOT EXISTS decision_journal (
  id                VARCHAR PRIMARY KEY,
  created_at        TIMESTAMP,
  ticker            VARCHAR,
  accion            VARCHAR,        -- comprar | vender | no_comprar | esperar
  tesis             VARCHAR,        -- por que, con tus palabras
  que_me_haria_salir VARCHAR,       -- que tendria que pasar para cambiar de idea
  horizonte_dias    INTEGER,
  conviccion        INTEGER,        -- 1 a 5
  -- Foto del momento, automatica
  precio            DOUBLE,
  precio_mercado    DOUBLE,         -- el proxy de mercado ese dia
  composite_pctile  DOUBLE,
  rsi14             DOUBLE,
  drawdown          DOUBLE,
  above_sma200      BOOLEAN,
  -- Revision posterior
  revisado_at       TIMESTAMP,
  veredicto         VARCHAR,        -- acierto | suerte | mala_suerte | error
  nota_revision     VARCHAR
);

-- ============ REGISTRO DE EXPERIMENTOS ============
-- Que se probo, no solo lo que acabo funcionando. Ver backtest/experiments.py:
-- la correccion por multiples hipotesis solo cuenta las pruebas que se
-- REGISTRAN, asi que sin esta tabla el contador dice lo que uno recuerde.
CREATE TABLE IF NOT EXISTS experiments (
  experiment_id VARCHAR PRIMARY KEY,   -- ULID de ESTA ejecucion
  spec_hash     VARCHAR,               -- identidad de la ESTRATEGIA
  created_at    TIMESTAMP,
  fase          VARCHAR,               -- descubrimiento | confirmacion
  signal_id     VARCHAR,
  scope         VARCHAR,
  horizon_days  INTEGER,
  benchmark     VARCHAR,
  cost_bps      DOUBLE,
  universe      VARCHAR,
  params        VARCHAR,               -- JSON
  split_at      DATE,                  -- frontera descubrimiento/confirmacion
  data_from     DATE,
  data_to       DATE,
  n_obs         INTEGER,
  n_dates       INTEGER,
  avg_excess    DOUBLE,
  t_stat        DOUBLE,
  p_value       DOUBLE,
  q_value       DOUBLE,
  estado        VARCHAR,               -- la escalera
  motivo        VARCHAR
);

-- Congelar una especificacion ANTES de mirar el tramo reservado. Sin esto se
-- podria mirar primero y decidir despues, y entonces ese tramo deja de estar
-- fuera de muestra en el mismo momento en que se mira.
CREATE TABLE IF NOT EXISTS strategy_freezes (
  spec_hash  VARCHAR PRIMARY KEY,
  frozen_at  TIMESTAMP,
  spec       VARCHAR,                  -- JSON congelado: que se fijo exactamente
  git_commit VARCHAR,
  note       VARCHAR
);

-- ============ MIGRACIONES DE COLUMNAS ============
-- `CREATE TABLE IF NOT EXISTS` no anade columnas a una tabla que ya existe, asi
-- que un almacen creado con una version anterior se quedaria sin ellas. Y no
-- daria error: `upsert_df` recorta el payload a las columnas de la tabla, de
-- modo que los valores nuevos se perderian en silencio, que es peor.
--
-- `ADD COLUMN IF NOT EXISTS` es idempotente, asi que esto puede ejecutarse en
-- cada arranque sin comprobar nada.
-- Identificacion del instrumento mas alla del ticker. Un ticker NO identifica
-- una empresa: se reutiliza cuando una sale de bolsa, cambia con las fusiones y
-- significa cosas distintas en mercados distintos (BMW cotiza como BMW.DE aqui
-- y el ticker BMW en NYSE es otra empresa). El ISIN si es unico y no se
-- reutiliza, y el MIC dice en que mercado se cruzo el precio.
--
-- Se rellenan cuando el proveedor los da. No inventarlos es parte del trato:
-- una columna con un ISIN adivinado es peor que una vacia.
ALTER TABLE instruments ADD COLUMN IF NOT EXISTS isin VARCHAR;
ALTER TABLE instruments ADD COLUMN IF NOT EXISTS mic VARCHAR;

ALTER TABLE signal_evidence ADD COLUMN IF NOT EXISTS n_dates INTEGER;
ALTER TABLE signal_evidence ADD COLUMN IF NOT EXISTS t_stat DOUBLE;
ALTER TABLE signal_evidence ADD COLUMN IF NOT EXISTS p_value DOUBLE;
ALTER TABLE signal_evidence ADD COLUMN IF NOT EXISTS q_value DOUBLE;
ALTER TABLE signal_evidence ADD COLUMN IF NOT EXISTS n_tests INTEGER;
ALTER TABLE signal_evidence ADD COLUMN IF NOT EXISTS ci_low DOUBLE;
ALTER TABLE signal_evidence ADD COLUMN IF NOT EXISTS ci_high DOUBLE;
ALTER TABLE data_quality ADD COLUMN IF NOT EXISTS severity VARCHAR;
ALTER TABLE data_quality ADD COLUMN IF NOT EXISTS checked_at TIMESTAMP;
ALTER TABLE data_quality ADD COLUMN IF NOT EXISTS run_id VARCHAR;

-- Trazabilidad: con que codigo, que configuracion y que datos se calculo cada
-- numero. Ver core/lineage.py para el porque.
ALTER TABLE signal_evidence ADD COLUMN IF NOT EXISTS git_commit VARCHAR;
ALTER TABLE signal_evidence ADD COLUMN IF NOT EXISTS config_hash VARCHAR;
ALTER TABLE signal_evidence ADD COLUMN IF NOT EXISTS data_from VARCHAR;
ALTER TABLE signal_evidence ADD COLUMN IF NOT EXISTS data_to VARCHAR;
ALTER TABLE signal_evidence ADD COLUMN IF NOT EXISTS n_rows INTEGER;
ALTER TABLE gate_reports ADD COLUMN IF NOT EXISTS git_commit VARCHAR;
ALTER TABLE gate_reports ADD COLUMN IF NOT EXISTS config_hash VARCHAR;
ALTER TABLE gate_reports ADD COLUMN IF NOT EXISTS n_rows INTEGER;
ALTER TABLE signal_evidence ADD COLUMN IF NOT EXISTS estado VARCHAR;
ALTER TABLE signal_evidence ADD COLUMN IF NOT EXISTS spec_hash VARCHAR;
ALTER TABLE signal_evidence ADD COLUMN IF NOT EXISTS fase VARCHAR;
ALTER TABLE signal_evidence ADD COLUMN IF NOT EXISTS intentos INTEGER;

-- El precio al que se vendio de verdad. Sin el, el resultado de cada venta se
-- ESTIMABA con el cierre del dia, y esa estimacion alimenta la regla de los dos
-- meses: una venta con perdida real puede parecer ganancia —o al reves— porque
-- el cierre no es el precio de ejecucion. Es NULL cuando no se sabe (cierres
-- automaticos al reimportar el extracto), y ahi se sigue estimando, pero ahora
-- se puede distinguir un dato de una aproximacion.
ALTER TABLE positions ADD COLUMN IF NOT EXISTS close_price DOUBLE;

-- POR QUE se cerro una posicion. No todo cierre es una venta.
--
-- `replace_positions` cierra filas por dos motivos que no se parecen en nada:
--
--   'venta'         el valor ya no sale en el extracto: lo vendiste.
--   'consolidacion' el valor SIGUE en el extracto, pero tenias varios lotes y
--                   el extracto trae una sola linea agregada. Se conserva el
--                   lote mas antiguo y los demas se cierran. No has vendido
--                   nada: es una fusion contable.
--
-- Sin distinguirlas, una consolidacion aparecia en `get_closed_sales` como una
-- venta con perdida y disparaba la regla de los dos meses sobre una posicion
-- que sigue intacta. NULL en las filas antiguas se lee como 'venta', que es lo
-- que eran antes de que existiera la consolidacion.
ALTER TABLE positions ADD COLUMN IF NOT EXISTS closed_reason VARCHAR;

-- Contra QUE universo se calculo cada ranking.
--
-- El score de un valor es transversal: su z-score sale de la mediana y la MAD
-- de los demas valores presentes, y su percentil es su puesto entre ellos. Eso
-- convierte al universo en una entrada del calculo tan importante como los
-- precios, y no se guardaba en ningun sitio.
--
-- Medido: 620 valores frente a los mismos menos 380 —el tamano del respaldo
-- manual cuando la descarga de constituyentes falla— dejan 7 nombres comunes
-- en el Top-20. Dos instalaciones ensenaban trece oportunidades distintas de
-- veinte, el mismo dia, sin ningun error a la vista.
--
-- Con esto, comparar dos instalaciones es comparar `universe_hash`.
CREATE TABLE IF NOT EXISTS scoring_runs (
  date          DATE,
  weights_hash  VARCHAR,
  n_tickers     INTEGER,
  universe_hash VARCHAR,          -- huella del conjunto exacto de tickers
  n_sectores    INTEGER,
  computed_at   TIMESTAMP,
  git_commit    VARCHAR,
  PRIMARY KEY (date, weights_hash)
);

-- Cada recomendacion, guardada EL DIA QUE SE EMITE y no reescrita nunca.
--
-- Es la misma disciplina de `decision_journal`: contra el sesgo retrospectivo
-- no vale la buena intencion. Cuando algo sale bien, el recuerdo del motivo se
-- reescribe solo para que encaje, y se aprende una leccion que nunca ocurrio.
--
-- Sin esta tabla, la seccion de recomendaciones seria un horoscopo: convincente
-- cada manana e imposible de comprobar. Con ella, dentro de seis meses se puede
-- decir cuantas veces acerto y cuantas no.
--
-- `precio` y `stop` son los de ESE dia: sin ellos no hay forma de puntuar
-- despues, porque el precio de hoy ya no dice a que se recomendo comprar.
CREATE TABLE IF NOT EXISTS recommendations (
  fecha           DATE,
  ticker          VARCHAR,
  weights_hash    VARCHAR,       -- con que perfil de pesos se decidio
  veredicto       VARCHAR,
  conviccion      VARCHAR,
  precio          DOUBLE,        -- el del dia de la recomendacion
  stop            DOUBLE,
  importe_eur     DOUBLE,
  titulos         DOUBLE,
  riesgo_eur      DOUBLE,
  motivos         VARCHAR,       -- JSON
  desmentiria     VARCHAR,       -- JSON
  aviso_fiscal    VARCHAR,
  horizonte_meses INTEGER,
  universe_hash   VARCHAR,       -- contra que universo se puntuo ese dia
  git_commit      VARCHAR,
  emitida_at      TIMESTAMP,
  PRIMARY KEY (fecha, ticker, weights_hash)
);

-- Última consulta explícita, incluso si no produjo propuestas. El historial
-- no se borra; esta marca evita mostrar como actuales consejos de otra consulta.
CREATE TABLE IF NOT EXISTS advisor_runs (
  weights_hash VARCHAR PRIMARY KEY,
  evaluated_at TIMESTAMP,
  session_date DATE
);

-- Versiones y supuestos de evaluación: no mezclar estrategias ni inventar costes.
ALTER TABLE recommendations ADD COLUMN IF NOT EXISTS model_version VARCHAR;
ALTER TABLE recommendations ADD COLUMN IF NOT EXISTS benchmark VARCHAR;
ALTER TABLE recommendations ADD COLUMN IF NOT EXISTS roundtrip_cost DOUBLE;
CREATE TABLE IF NOT EXISTS recommendation_ledger (
  observation_id VARCHAR PRIMARY KEY,
  recorded_at TIMESTAMP,
  payload VARCHAR
);
CREATE TABLE IF NOT EXISTS advisor_diagnostics (
  ticker VARCHAR PRIMARY KEY,
  evaluated_at TIMESTAMP,
  reason VARCHAR
);
CREATE TABLE IF NOT EXISTS market_bundle_state (
  singleton INTEGER PRIMARY KEY,
  manifest VARCHAR,
  imported_at TIMESTAMP,
  frozen BOOLEAN
);
CREATE TABLE IF NOT EXISTS sec_facts (
  cik VARCHAR,
  ticker VARCHAR,
  concept VARCHAR,
  unit VARCHAR,
  period_start DATE,
  period_end DATE,
  filed DATE,
  accession VARCHAR,
  form VARCHAR,
  value DOUBLE,
  source_url VARCHAR,
  PRIMARY KEY (cik, concept, unit, period_start, period_end, accession)
);
CREATE TABLE IF NOT EXISTS investor_preferences (
  singleton INTEGER PRIMARY KEY,
  preferences VARCHAR
);

ALTER TABLE recommendations ADD COLUMN IF NOT EXISTS horizon_sessions INTEGER;
ALTER TABLE recommendations ADD COLUMN IF NOT EXISTS calendar_name VARCHAR;
ALTER TABLE recommendations ADD COLUMN IF NOT EXISTS assessment VARCHAR;
CREATE TABLE IF NOT EXISTS evaluation_ledger (
  observation_key VARCHAR PRIMARY KEY,
  evaluated_at TIMESTAMP,
  payload VARCHAR
);
CREATE TABLE IF NOT EXISTS price_revisions (
  revision_id VARCHAR PRIMARY KEY,
  recorded_at TIMESTAMP,
  ticker VARCHAR,
  date DATE,
  old_payload VARCHAR,
  new_payload VARCHAR
);
-- Recuperación local, NO incluida en las copias portables de mercado.
CREATE TABLE IF NOT EXISTS market_restore_points (
  point_id VARCHAR PRIMARY KEY,
  created_at TIMESTAMP,
  schema_hash VARCHAR,
  checksum VARCHAR,
  payload BLOB
);
CREATE TABLE IF NOT EXISTS advisor_replay_runs (
  attempt_id VARCHAR PRIMARY KEY,
  started_at TIMESTAMP,
  spec VARCHAR,
  status VARCHAR,
  report VARCHAR
);
CREATE TABLE IF NOT EXISTS prediction_plans (
  plan_id VARCHAR PRIMARY KEY,
  created_at TIMESTAMP,
  holdout_start DATE,
  status VARCHAR,
  protocol VARCHAR,
  outcome VARCHAR
);
ALTER TABLE prediction_plans ADD COLUMN IF NOT EXISTS decided_at TIMESTAMP;

-- Private read-only broker snapshot; deliberately excluded from market exports.
CREATE TABLE IF NOT EXISTS snaptrade_state (
  singleton INTEGER PRIMARY KEY CHECK(singleton=1), account_id VARCHAR,
  active BOOLEAN DEFAULT FALSE, auto_sync BOOLEAN DEFAULT FALSE,
  last_attempt TIMESTAMP, last_success TIMESTAMP, error VARCHAR,
  snapshot VARCHAR, previous_snapshot VARCHAR
);

-- Ultima vela aceptada por activo para el motor intradia de Toshi.
CREATE TABLE IF NOT EXISTS toshi_last_bar (
  ticker    VARCHAR PRIMARY KEY,
  closed_at TIMESTAMP NOT NULL,
  price     DOUBLE NOT NULL CHECK (isfinite(price) AND price > 0)
);

CREATE TABLE IF NOT EXISTS toshi_demo_last_bar (
  ticker    VARCHAR PRIMARY KEY,
  closed_at TIMESTAMP NOT NULL,
  price     DOUBLE NOT NULL CHECK (isfinite(price) AND price > 0)
);

CREATE TABLE IF NOT EXISTS toshi_demo_risk_history (
  binding VARCHAR NOT NULL,
  revision BIGINT NOT NULL,
  changed_at TIMESTAMP NOT NULL,
  limits VARCHAR NOT NULL,
  PRIMARY KEY (binding, revision)
);

CREATE TABLE IF NOT EXISTS toshi_demo_risk_runtime (
  binding VARCHAR PRIMARY KEY,
  ceiling VARCHAR NOT NULL,
  applied_revision BIGINT NOT NULL,
  anchor_equity DOUBLE,
  anchor_at TIMESTAMP,
  allocated_equity DOUBLE,
  committed_usd DOUBLE,
  available_usd DOUBLE,
  observed_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS toshi_demo_horizon_history (
  binding VARCHAR NOT NULL,
  revision BIGINT NOT NULL,
  selected_at TIMESTAMP NOT NULL,
  stock_horizon VARCHAR CHECK (stock_horizon IN ('short', 'medium', 'long')),
  crypto_horizon VARCHAR CHECK (crypto_horizon IN ('short', 'medium', 'long')),
  PRIMARY KEY (binding, revision)
);
