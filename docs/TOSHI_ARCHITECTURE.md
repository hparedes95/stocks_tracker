# Arquitectura de Toshi

Stocks Tracker es un paquete Python con interfaz Streamlit, DuckDB y procesos de ingesta y cálculo independientes. El ETL diario alimenta `prices_daily`, `indicators_daily`, `signals` y `signal_evidence`. Las señales técnicas de investigación se mantienen en ese flujo. En la aplicación también existen importación de extractos eToro y conectividad SnapTrade de cartera. Los módulos de automatización retirados están en `archive/retired-automation`.

El incidente `no_execution_signals_observation_only` se producía antes de hablar con el bróker. El productor publicaba datos observacionales y el consumidor requería acciones explícitas. El motor local de esta rama calcula BUY/CLOSE/HOLD y decide sobre la propia señal dentro de la misma transacción; elimina el intercambio por informes para este recorrido. La rama aún no sustituye al ejecutor que emitía el estado en producción.

1. `stocks_tracker.toshi.run` solicita al adaptador YFinance existente las últimas velas completadas de los dos activos. El proveedor conserva la hora de consulta para sus consumidores y expone la hora de cierre de la vela por separado.
2. El motor exige velas con zona horaria, de hasta cinco minutos de antigüedad y posteriores a la última admitida. Usa dos muestras consecutivas admitidas con separación de uno a diez minutos. El cálculo de impulso es determinista. Las decisiones se registran con el motivo y la vela.
3. En simulación cada ciclo puede mantener una orden pendiente y una posición larga como máximo. Una orden pasa de pendiente a ejecutada localmente cuando llega una vela válida posterior a la creación de la orden. Pasados diez minutos, la orden caduca. La parada cancela las pendientes y deja las posiciones registradas.
4. DuckDB aplica la decisión, la cola y la liquidación local de forma atómica. Se reutilizan `bot_state`, `orders`, `fills`, `bot_positions` y `decision_log` con modo `toshi_simulated`. La única tabla nueva, `toshi_last_bar`, guarda la última muestra de cada activo.
5. La página `/toshi` usa las conexiones breves y el diseño de Stocks Tracker. La rentabilidad simulada usa efectivo más posiciones al último precio observado, con comisiones de los fills ya descontadas.

El MVP usa el proveedor actual sin una fuente paralela. La estrategia intradía emplea variación entre muestras. Los indicadores diarios y su evidencia podrán incorporarse como contexto en un incremento posterior. Los parámetros de simulación están fijados en código, son ilustrativos y requieren una política aprobada para Demo.

## Contrato pendiente de ejecución Demo

Stocks Tracker conservará posiciones propias, decisiones, límites, referencias, cola y reconciliación. OpenClaw solo recibirá instrucciones de ejecución Demo aprobadas. El ciclo deberá persistir el UUID y la transición de despacho antes de cualquier envío, y deberá confirmar mediante evidencia del bróker por referencia u orden vinculada. Ante un envío ambiguo conservará la orden y bloqueará entradas hasta resolverla. Los acuses y el estado de la cartera por sí solos son insuficientes para atribuir un fill. La configuración de riesgo permanecerá bajo control de Stocks Tracker.

La vía propuesta para el ejecutor es una ruta autenticada del Gateway, registrada por un complemento pequeño versionado en este repositorio. La ruta recibiría una orden tipada de Stocks Tracker, admitiría exclusivamente la cuenta Demo y devolvería el acuse con la referencia original. Este flujo puede funcionar sin agente ni inferencia. Queda por verificar el soporte de registro de rutas en la versión instalada de OpenClaw y el acceso de prueba al Gateway. [Rutas de complementos en OpenClaw](https://docs.openclaw.ai/plugins/architecture-internals/gateway-routes)
