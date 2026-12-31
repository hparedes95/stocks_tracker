# Pruebas de Toshi

Para reproducir la validación local desde la raíz:

```bash
uv sync --locked --extra dev --extra data
uv run --no-sync ruff check .
uv run --no-sync pytest -q --cov=src/stocks_tracker --cov-branch --cov-report=term
node --test integrations/openclaw-toshi/index.test.mjs
```

`tests/test_toshi.py` cubre apertura y cierre simulados, reapertura de DuckDB entre ciclos, idempotencia con velas repetidas, comisiones, caducidad, bloqueo por datos atrasados o futuros y parada desde Streamlit. Las pruebas inyectan cotizaciones en una base temporal, separada del almacén habitual.

## Registro del primer incremento

- Ruff pasó. La suite general en Cloud terminó con 2.033 pruebas aprobadas y 2 omitidas. Chromium abrió `/toshi`, mostró la simulación desactivada y mantuvo accesible el control de activación en ancho móvil.
- Una ejecución del comando con cotizaciones públicas y un DuckDB de desarrollo nuevo registró HOLD para BTC y ETH, con cero órdenes. Tardó 2,58 s, con 217 MiB de RSS máxima y un almacén completo de 6,3 MiB. Es una medición puntual en Cloud, sin ETL ni dashboard concurrentes.

Las pruebas del despacho comprueban que DuckDB guarda el reclamo antes de llamar al Gateway, que una desconexión o referencia distinta mantiene el envío pendiente y que un acuse nunca crea un fill. Las cinco pruebas del complemento Node simulan el bróker y prueban apertura, cierre, límites, autenticación y ausencia de reintentos. Las pruebas del lector verifican la vinculación de la ejecución y conservan el estado cuando falta evidencia o la ejecución es parcial.

La prueba de conciliación verifica un BUY y un CLOSE con respuestas de prueba del bróker. Un fill completo actualiza la orden y crea exactamente una fila en `fills`, incluso tras repetir la conciliación. Una ejecución parcial permanece pendiente.

La prueba del ciclo automático cubre la pérdida del acuse de compra, la recuperación por referencia, el cierre de la posición propia y la conciliación durante una parada. Los casos de efectivo insuficiente, presupuesto agotado, cotización atrasada, una posición ajena y el marcador STOP verifican que el ciclo se abstiene de enviar.

La prueba de recuperación de cotizaciones inicia el ciclo con BTC y ETH a 74 segundos de antigüedad. Comprueba que una lectura válida después de cinco lecturas atrasadas permite evaluar las señales. Si las seis lecturas siguen atrasadas, el ciclo registra los problemas de cada intento por activo y se abstiene. Un caso con respuestas lentas verifica que se interrumpe la espera antes de agotar el tiempo del servicio. Un fallo en la cartera queda identificado por separado.

Las pruebas con carteras de ejemplo verifican que la pérdida diaria y el drawdown bloquean compras, que el cálculo usa el PnL del bróker y que una caída observada en el primer ciclo UTC se compara con el patrimonio previo. La pérdida diaria permanece bloqueada hasta el siguiente día UTC. El bloqueo por drawdown persiste tras volver a habilitar el motor.

Las pruebas de admisión añaden el tope porcentual por posición y riesgo por operación, el margen de pérdida para una nueva compra y un saldo virtual muy superior al capital aprobado, para verificar la base de los límites.

Las pruebas con presupuestos brutos omitidos verifican una compra después de más de cuatro admisiones previas, otra compra con una posición propia en el otro activo, y la prioridad de un cierre protector. Una señal cuyo impulso queda por debajo del diferencial registrado mantiene HOLD.

Las pruebas de nominal dinámico verifican el tope derivado de la política, el ajuste por efectivo y margen de pérdidas, el redondeo hacia abajo y la abstención cuando el importe posible queda por debajo del mínimo. Una prueba verifica que el importe calculado llega a la intención BUY.

Las pruebas de base sobre saldo comparan dos patrimonios Demo y verifican el ajuste proporcional. También comprueban que una caída del saldo entre la decisión y el despacho produce un rechazo del Gateway sin enviar la orden, y que ese rechazo queda conciliado localmente.

Las pruebas con respuestas simuladas abren y cierran posiciones largas y cortas con multiplicador x2. Verifican que el coste estimado influye en la elección entre x1 y x2, que el Gateway comprueba la exposición efectiva, que se abstiene ante productos incompatibles o costes superiores al límite, y que un cierre de corto se asienta como compra en el diario. La elegibilidad y los costes de cada combinación con la cuenta del VPS siguen pendientes de comprobar.

Las pruebas del universo ampliado reutilizan un ranking temporal y comprueban el calendario de bolsa, la selección automática de una acción autorizada y el despacho simulado a x1 mientras falta una cotización de otro activo. Otra prueba reproduce una apertura que devuelve 404 por referencia, confirma por ID numérico y concilia desde el historial el cierre ejecutado por el bróker. Comprueba que sólo se asienta una apertura y un cierre y que el siguiente ciclo vuelve a evaluar el mercado.

En Codex Cloud pasaron 86 pruebas de Toshi, paneles y secretos del repositorio, y las 8 pruebas del complemento. `--print-gateway-cap` se verificó con una política temporal de ejemplo que imprimió solo el porcentaje de riesgo y las reservas, sin consultar eToro.

## Comparación exploratoria con precios intradía

Se evaluaron 8.466 velas de cinco minutos comunes a BTC y ETH de Yahoo Finance entre el 6 de noviembre y el 5 de diciembre de 2026. La señal usó velas cerradas y el envío hipotético se valoró con la apertura de la siguiente vela. Se compararon umbrales de impulso del 0,3 %, 0,5 % y 0,8 %, y costes hipotéticos de ida y vuelta de 20, 50 y 100 puntos básicos. El tramo final del 30 % terminó en pérdida para las nueve combinaciones. Con un impulso del 0,5 % y coste de 20 puntos básicos, el resultado fue −3,03 USD con 58 cierres simulados y nominal de 10 USD por compra. El estudio supuso costes fijos y ejecución según OHLC. Quedan por medir los diferenciales, comisiones y ejecuciones reales de Demo.

Una segunda comparación sobre 16.531 velas comunes del 9 de octubre al 5 de diciembre de 2026 contrastó el impulso con un filtro de tendencia EMA y una ruptura de cuatro horas. Los tres criterios terminaron en pérdida con 20 y 50 puntos básicos de coste tanto en el periodo anterior al 6 de noviembre como en el periodo posterior. Con 20 puntos básicos, el filtro EMA redujo la pérdida frente al impulso en ambos tramos, de −2,69 a −1,95 USD y de −7,02 a −3,20 USD. Se mantuvo el umbral operativo existente.

La prueba del panel activa la simulación desde Streamlit, ejecuta dos ciclos con velas sintéticas separadas por cinco minutos y comprueba el historial de decisiones en DuckDB. Después pulsa la parada de emergencia y verifica que la orden simulada pendiente pasa a cancelada y que los ciclos posteriores permanecen bloqueados.

## Validación manual en simulación

El operador informó el 4 de diciembre de 2026 que activó la simulación en `/toshi`, rama `feature/toshi-integration`, revisión `685fd42`, con un almacén local aislado. El panel mostró dos ciclos nuevos y las decisiones persistidas fueron:

| Ciclo (UTC) | BTC | ETH |
| --- | --- | --- |
| 18:51:09 | HOLD (`no_signal`) | HOLD (`no_signal`) |
| 18:56:08 | HOLD (`no_signal`) | HOLD (`no_signal`) |

Tras accionar la parada de emergencia, el siguiente intento mantuvo `HALTED`, el contador quedó en dos y el motor no guardó decisiones adicionales. La cancelación quedó sin verificar en esta sesión porque no había órdenes simuladas pendientes. La prueba automatizada anterior cubre ese caso con velas sintéticas. La sesión manual no contactó con eToro ni modificó el VPS o el `STOP` anterior.

El operador informó que `--check-gateway` terminó con código 0 en el VPS con `toshi-demo` 0.1.2. La ruta autenticada devolvió HTTP 200 y `write_enabled=false`. Gateway y Telegram respondían. El motor y el temporizador Demo seguían deshabilitados y `STOP` activo. La comprobación no envió órdenes.

## Pendiente en Demo

- El operador confirma que su OpenClaw ya envía órdenes a eToro Demo. Falta verificar que Stocks Tracker pueda usar ese ejecutor, con la identidad y los permisos de la cuenta Demo previstos.
- Esperar una señal válida. Verificar apertura y cierre mediante evidencia de eToro ligada a la referencia de la orden.
- Simular caída después de grabar el despacho y pérdida del acuse. Verificar que la conciliación recupera la ejecución o bloquea sin retransmitir.
- Accionar la parada con órdenes en cola y con confirmaciones pendientes. Verificar que se impiden envíos y sigue disponible la conciliación.
- Medir recursos durante un periodo continuo que incluya el ETL, el dashboard y reinicios. Recoger latencia, memoria máxima, CPU, crecimiento de la base y volumen de logs.

### Capital asignado

La prueba `test_demo_assigned_capital_preserves_losses_and_blocks_stale_queue`
cubre la publicación de los máximos, una revisión pendiente, entradas antiguas
en cola, la activación del capital, una reducción con una posición abierta y la
conservación de la pérdida en el panel. El Gateway simulado falla la prueba si
recibe un envío obsoleto. Queda por ensayar con una copia de la revisión
operativa del VPS y verificar la activación en un ciclo natural de Demo.

### Comparación de impulso en BTC y ETH

El diario registra el cierre previo de la señal activa y una observación
de impulso a 30 minutos con el mismo umbral de 0,5 %. Si falta el cierre
exacto de referencia, se admite el más reciente observado hasta cinco
minutos antes. La prueba de subida gradual confirma que el ensayo anota
BUY mientras la estrategia operativa puede seguir en HOLD. La observación
no genera órdenes ni mide un resultado neto después de costes.

### Comparación semanal de carteras simuladas

Desde una copia verificada de DuckDB se puede reconstruir el ensayo completo:

```bash
python -m stocks_tracker.toshi.compare_momentum --db /ruta/copia.duckdb \
  --since 2026-12-12T18:00:00Z --until 2026-12-18T18:00:00Z \
  --commission-bps 100 --slippage-bps 5 > comparacion-momentum.json
```

Las dos carteras parten de 5.000 USD y usan los límites de la revisión 1.
Conserva el mismo inicio para los informes acumulados. Los costes del
ejemplo son supuestos por lado y se guardan en el informe. El bid y el ask
registrados ya incorporan la horquilla. El resultado representa ejecuciones
hipotéticas con las cotizaciones observadas por el motor. Los huecos en el
diario y los movimientos entre ciclos pueden ocultar ejecuciones o caídas.
La comparación exige ambas referencias al abrir una posición. El informe
incluye las ejecuciones, las curvas de patrimonio y la cobertura disponible.
El comando abre DuckDB en solo lectura y no usa credenciales ni el Gateway.

### Piloto de acciones con señal diaria

El motor calcula la lista de vigilancia de acciones estadounidenses en USD
con el último ranking completo. Para abrir, exige cierre > MM50 > MM200.
El margen bruto hasta el objetivo anclado al cierre previo, medido a partir
del ask reciente, es un supuesto del piloto y no una previsión de retorno.
Se descuentan la horquilla y los costes configurados al nominal que permite
la política de riesgo. El Gateway verifica el producto, sus protecciones
y el límite de costes antes del envío. Mantén los ETF fuera de la política.

El piloto conserva la salida de protección y conciliación. La prueba
simulada cubre apertura, cierre y su conciliación por ID, una entrada
descartada por costes y la evaluación fuera de sesión. Antes de activar,
ensaya el motor sobre una copia de la revisión operativa y conserva los
ajustes de conciliación y recuperación de acuses del VPS.

Con `--cost-filter`, el comparador añade una cartera por regla. Cada
variante exige que el impulso observado supere el movimiento necesario
para cubrir el bid/ask, la comisión y el deslizamiento en ambos lados.
El impulso sirve como umbral del ensayo. El informe cuenta las señales
por ciclo que quedan por debajo de ese coste. Evalúa las curvas de
patrimonio y la cantidad de cierres en un periodo posterior al analizado.

### Rotación de acciones por impulso corto

`python -m stocks_tracker.toshi.run_demo --scan-stock-rotation` consulta
la elegibilidad de las acciones estadounidenses en USD del ranking
vigente. El informe separa los productos aptos para el universo Demo y
los ocho candidatos con mayor subida de cinco sesiones completas,
condicionados a cierre > MM50 > MM200. Una acción hoy sin señal puede
seguir formando parte del universo apto. Se comprueban apertura y cierre
al contado x1, mínimos y rangos para stop del 3 % y objetivo del 5 %.

`stock_rank_by_momentum: true` en la política Demo habilita ese orden
entre instrumentos autorizados. Para ampliar el universo hay que
incorporar los productos verificados a la política y al Gateway,
conservando los instrumentos de las posiciones abiertas. El motor sigue
evaluando costes y riesgo por entrada.

### Horizonte Demo

La pestaña muestra recomendaciones separadas para acciones y cripto
a partir del último cierre completo y la alineación de MM20, MM50
y MM200. Para acciones usa la amplitud del ranking diario estadounidense.
Para cripto requiere datos de BTC y ETH. Con cobertura insuficiente
se muestra la falta de datos. Con cobertura suficiente y sin tendencia
alcista predominante se propone esperar.

Las elecciones se guardan por cuenta Demo, con fecha y revisión.
Esas revisiones registran preferencias para diseñar los ensayos.
Las variantes de entrada y salida de cada horizonte requieren validar
rentabilidad neta y drawdown antes de enlazarlas con el despacho.
