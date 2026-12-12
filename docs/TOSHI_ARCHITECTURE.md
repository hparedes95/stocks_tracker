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

El complemento `integrations/openclaw-toshi` registra una ruta autenticada del Gateway. Recibe `BUY`, `SELL` o `CLOSE` de Stocks Tracker y devuelve el acuse con la referencia original. Usa rutas eToro Demo y valida el instrumento, la exposición y las opciones de producto autorizadas. El complemento comparte la instalación de OpenClaw y el motor de Stocks Tracker conserva el diario. [Rutas de complementos en OpenClaw](https://docs.openclaw.ai/plugins/architecture-internals/gateway-routes)

`stocks_tracker.toshi.demo_dispatch` reutiliza `orders` y `bot_state` con modo `toshi_etoro_demo`. Graba el reclamo antes de iniciar la conexión HTTP, identifica la orden de forma estable por intención y conserva el reclamo si se pierde el acuse. Una orden reclamada o acusada bloquea nuevos envíos hasta la conciliación. El lector `demo_lookup` consulta evidencia de ejecución completa vinculada a la orden, la cuenta, el instrumento y la posición. La conciliación guarda el fill y actualiza la orden en la misma transacción de DuckDB. Las comisiones que no figuran en la evidencia conciliada quedan sin valor.

El comando `stocks_tracker.toshi.run_demo` se ejecuta en segundo plano desde systemd. Cada ciclo atiende primero las órdenes reclamadas. Después comprueba el Gateway, consulta la cartera Demo y lee cotizaciones recientes del bróker para admitir órdenes. El ciclo no llama a Codex ni consume su cuota. Reutiliza la estrategia de impulso y compra solo si hay efectivo, margen de riesgo y acuerdo entre la cotización de señal y el precio de eToro. Elimina las entradas en las que el diferencial observado absorbe el impulso y prioriza cierres y, entre compras, el mayor impulso después del diferencial. La reserva de costes y los presupuestos opcionales se configuran localmente. Puede gestionar una posición propia por activo y solo despacha una orden mientras se espera su conciliación. Antes de cerrar exige que la posición y las unidades del bróker coincidan con el diario. Ante posiciones ajenas, una desaparición o una ejecución ambigua, el motor bloquea el despacho. El panel permite la parada de emergencia Demo y la CLI controla su activación.

La cuenta dedicada sin órdenes pendientes utiliza el efectivo, el importe invertido y el PnL no realizado del bróker para calcular el patrimonio. Cada lectura válida registra una observación en `portfolio_snapshots`. El máximo del proyecto, la referencia diaria y el bloqueo de aperturas se guardan en `bot_state`. El capital aprobado delimita la posición, el riesgo por orden y la pérdida diaria. El drawdown se calcula sobre el capital del proyecto ajustado por los cambios observados en el patrimonio de la cuenta. Las caídas del día consumen margen aunque luego se recupere el patrimonio. Una cartera sin patrimonio verificable impide nuevas aperturas. Las cotizaciones válidas y la posición propia todavía permiten evaluar cierres.

La política Demo puede autorizar productos por dirección y multiplicador. El motor usa el mismo impulso en ambos sentidos y compara el movimiento, el diferencial observado y los costes estimados. Para una apertura apalancada, el diario guarda el margen, el multiplicador, la exposición y las protecciones. El Gateway admite `BUY` y `SELL` para aperturas mientras que `CLOSE` conserva el ID y las unidades de la posición. La reconciliación contrasta la dirección, la liquidación y el multiplicador del producto. La exposición, incluidos los efectos del multiplicador, consume el margen de riesgo aprobado.

El panel muestra el cambio de patrimonio comunicado por el bróker desde la primera lectura. En una cuenta dedicada sin aportes o retiros, esa diferencia mide el resultado acumulado, con las comisiones que eToro ya haya aplicado. El historial conserva el diferencial observado al tomar la decisión. Un filtro por diferencial sirve para descartar entradas de margen pequeño. La eficacia de la estrategia y las comisiones de ejecución se siguen verificando con datos de pruebas y de Demo.

El nominal de una compra puede calcularse con la menor capacidad disponible entre el efectivo, el riesgo por operación, el límite por posición, la pérdida diaria restante, el drawdown restante y los presupuestos opcionales. El cálculo descuenta una reserva fija y proporcional y redondea hacia abajo. En modo de saldo Demo el Gateway consulta la cartera justo antes del envío y aplica el porcentaje autorizado sobre el patrimonio que acaba de verificar. En el modo de capital fijo el Gateway admite un tope en USD. El diario queda ligado a la base elegida para que cambiarla no reinicie los controles sobre un historial de otra política.

La apertura usa la referencia de la orden v3 para recuperar resultados. Un cierre v1 necesita el ID numérico del acuse para el lookup documentado. Sin ese ID no se puede atribuir el cierre mediante el endpoint de consulta de cierres y se mantiene el estado pendiente. [Aperturas Demo](https://api-portal.etoro.com/api-reference/trading--demo/submit-an-order-for-asynchronous-processing.md) · [Cierres Demo](https://api-portal.etoro.com/api-reference/trading--demo/close-demo-position-by-units.md)

### Capital asignado y riesgo editable en Demo

La política privada del operador conserva la identidad, los productos, los
máximos de riesgo y la validación del Gateway. En el modo `demo_equity`, el
panel puede guardar un capital asignado y porcentajes iguales o inferiores a
esos máximos. DuckDB guarda las revisiones por identidad del diario. El motor
confirma la revisión durante una evaluación con la cartera conciliada.

La primera evaluación con capital asignado fija la referencia de patrimonio
del bróker. Los cambios posteriores conservan las ganancias y pérdidas desde
esa referencia. El capital reutilizable se limita al menor entre la asignación
y el patrimonio del ensayo. El motor resta la exposición de posiciones
abiertas y sus reservas, y limita la entrada por efectivo y por ambos juegos
de límites de riesgo. Una orden en conciliación bloquea nuevos envíos. El
panel suma la reserva de entradas pendientes a la última exposición observada
y muestra la hora de cálculo.

El cambio de política cancela las entradas en cola para que vuelvan a
evaluarse. El despacho comprueba la revisión dentro de la transacción que
reclama la orden. El panel espera a que se aclare un envío `claimed` antes de
aceptar otra revisión. Los cierres y sus protecciones conservan su flujo.
