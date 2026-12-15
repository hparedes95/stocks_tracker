# Despliegue de Toshi

## Validación en Codex Cloud

Usar la misma instalación de Stocks Tracker con los extras `dev` y `data`. Migrar el almacén de desarrollo mediante `python -m stocks_tracker.core.db --migrate` o al arrancar Streamlit. La pantalla `/toshi` empieza desactivada. Activar la simulación allí y ejecutar un ciclo manual:

```bash
uv run --no-sync python -m stocks_tracker.toshi.run
```

Cada invocación termina al completar el ciclo. Usa la configuración y el DuckDB de Stocks Tracker. Si la base está ocupada se devuelve el código temporal 75 del proyecto. Los eventos pasan por el registro JSONL diario existente.

## Instalar Demo en el VPS

El temporizador ejecuta Stocks Tracker cada cinco minutos y el complemento del Gateway de OpenClaw solo envía órdenes aprobadas a eToro Demo. Telegram y Codex pueden seguir conectados al OpenClaw existente.

Si el VPS ejecuta una rama local o tiene cambios propios, registrar su revisión y el estado del árbol de trabajo antes de actualizar. Comparar desde el VPS ese historial con la rama del PR. Preparar una copia de revisión fuera de la ruta activa y probar allí la migración con un DuckDB de desarrollo aislado. Si divergen las ramas, revisar los cambios del VPS antes de decidir cómo integrarlos. La ruta de instalación de las unidades systemd debe apuntar al checkout aprobado tras esa revisión.

1. Revisar e integrar el PR. Confirmar que no hay otro ejecutor automático enviando órdenes en la misma cuenta virtual. Pausar su temporizador tras revisar sus órdenes pendientes y conservar su diario y el marcador `STOP`. Este módulo espera una cuenta Demo dedicada, con la cartera vacía para la primera activación y sin órdenes de entrada o de salida pendientes.
2. Actualizar la instalación actual de Stocks Tracker. Ejecutar su migración de DuckDB con `.venv/bin/python -m stocks_tracker.core.db --migrate`. La migración añade las tablas de observaciones para simulación y Demo dentro de la base existente.
3. Instalar el complemento en la instancia existente con `openclaw plugins install "$HOME/stocks_tracker/integrations/openclaw-toshi"`, adaptando la ruta a la instalación. El modo de saldo Demo requiere `toshi-demo` 0.1.3 o posterior y las opciones de producto requieren 0.2.0 o posterior. OpenClaw debe admitir `registerHttpRoute`. Mantener el Gateway en loopback o con HTTPS autorizado. [Instalación de complementos de OpenClaw](https://docs.openclaw.ai/cli/plugins/install)
4. Crear el archivo privado de configuración del temporizador en `~/.config/stocks-tracker/toshi-demo.env` con permisos 0600. Apuntar `TOSHI_DEMO_POLICY` a un JSON privado como el ejemplo de abajo. Usar la misma pareja de credenciales eToro Demo en el Gateway y el temporizador. El Gateway prueba su coincidencia mediante un HMAC al iniciar cada ciclo.

| Variable | Dónde | Función |
| --- | --- | --- |
| `TOSHI_DEMO_GATEWAY_SECRET` | Gateway y temporizador | Secreto dedicado de la ruta del complemento |
| `TOSHI_ETORO_APP_KEY`, `TOSHI_ETORO_USER_KEY` | Gateway y temporizador | Credenciales de la cuenta virtual eToro |
| `TOSHI_DEMO_GATEWAY_ENABLED=1` | Gateway | Habilita la comprobación autenticada de la ruta |
| `TOSHI_DEMO_GATEWAY_WRITE_ENABLED=1` | Gateway | Autoriza el POST Demo. Mantener sin definir o en `0` durante las comprobaciones |
| `TOSHI_DEMO_INSTRUMENTS` | Gateway | Mapa JSON de ID eToro a modo de liquidación aprobado a x1 |
| `TOSHI_DEMO_PRODUCTS` | Gateway | Mapa opcional de instrumentos, direcciones, liquidaciones y multiplicadores. Obtenerlo con `--print-gateway-cap` |
| `TOSHI_DEMO_MAX_USD` | Gateway | Tope técnico solo para la política con base fija. Omitir cuando la base sea el saldo Demo |
| `TOSHI_DEMO_GATEWAY_MAX_RISK_PCT` | Gateway | Riesgo por operación con base en el patrimonio Demo |
| `TOSHI_DEMO_GATEWAY_COST_RESERVE_USD`, `TOSHI_DEMO_GATEWAY_COST_RESERVE_PCT` | Gateway | Reserva fija y proporcional para el modo de saldo Demo |
| `TOSHI_DEMO_POLICY` | Temporizador | Ruta absoluta al JSON privado |
| `TOSHI_DEMO_GATEWAY_URL` | Temporizador | Opcional. Usa `http://127.0.0.1:18789` por defecto. Se admite HTTPS para otra dirección |

Configurar el modo de liquidación publicado por eToro Demo para cada instrumento. El valor `real` de ese campo describe el tipo de instrumento. Las rutas de trading del complemento están fijadas a Demo.

Ejemplo de estructura. Sustituir los IDs de ejemplo por los IDs comprobados y aprobar los límites con la política de la cuenta virtual antes de habilitar.

```json
{
  "account_id": 0,
  "customer_id": 0,
  "instruments": {"BTC-USD": 0, "ETH-USD": 0},
  "capital_basis": "demo_equity",
  "min_order_usd": 10,
  "cost_reserve_usd": 2,
  "cost_reserve_pct": 0,
  "max_position_pct": 0,
  "max_risk_per_trade_pct": 0,
  "max_daily_loss_pct": 0,
  "max_drawdown_pct": 0,
  "stop_file": "/ruta/privada/STOP"
}
```

Usar en `stop_file` la ruta absoluta del marcador operativo existente. La activación y los nuevos envíos se bloquean mientras exista. El módulo nunca quita el marcador. `daily_budget_usd` y `total_budget_usd` son opcionales. Si se usan, limitan el nominal bruto acumulado más una reserva de costes y los cierres no reponen el presupuesto. Con ambos omitidos, el motor evalúa nuevas compras en cada ciclo sujeto al saldo, la señal, la reconciliación y los límites de riesgo. Los valores anteriores son ilustrativos.

Para dimensionar las compras automáticamente, usar `capital_basis=demo_equity`, omitir `order_usd` y `experimental_capital_usd` y usar en `min_order_usd` el mínimo común comprobado en USD. El motor calcula el importe con el efectivo disponible y el margen de riesgo restante, descuenta la reserva de costes y redondea hacia abajo al centavo. La reserva puede combinar un importe fijo en USD y un porcentaje del nominal. El motor se abstiene si queda por debajo del mínimo. El Gateway vuelve a comprobar efectivo, patrimonio y riesgo por operación justo antes de una compra.

El comando `python -m stocks_tracker.toshi.run_demo --print-gateway-cap` lee la política sin acceder al bróker. En modo de saldo Demo imprime el porcentaje de riesgo y las reservas para el Gateway. Si se eligió una base fija, muestra `TOSHI_DEMO_MAX_USD` derivado de `experimental_capital_usd` y de los porcentajes. La base fija también admite `order_usd` para reproducir un nominal constante.

Completar los cuatro porcentajes con la política aprobada. La suma del nominal y su reserva debe caber en el límite por posición y el riesgo por operación. La pérdida máxima de las posiciones abiertas y la de la nueva compra deben caber dentro del margen restante de pérdida diaria y drawdown. En modo de saldo Demo, el riesgo por orden y el límite por posición se calculan sobre el patrimonio actual, mientras que la pérdida diaria se limita con el valor observado al inicio del día UTC. La base fija usa el capital aprobado según la política.

La pérdida diaria suma las caídas observadas de patrimonio durante el día UTC, empezando en la última lectura válida anterior al cambio de día cuando existe. Las subidas no reponen ese margen. El drawdown se mide desde el máximo observado del patrimonio Demo en modo de saldo. Con base fija, el diario suma la variación de ese patrimonio al capital del proyecto y guarda su máximo. Ambos límites bloquean nuevas compras y permiten los cierres de posiciones propias. El bloqueo diario dura hasta el siguiente día UTC. El bloqueo por drawdown queda persistido y requiere revisar el diario y la política. Reactivar el motor no borra el máximo ni el bloqueo. El diario queda asociado a la cuenta y a la base de capital. [Cálculo de patrimonio eToro](https://api-portal.etoro.com/guides/calculate-equity)

### Largos, cortos y multiplicadores

Con `trade_options` omitido rige la política existente de largos a x1. Si se configura un activo, la lista define qué opciones puede comparar para ese activo. Incluir también su largo a x1 si está permitido y se quiere conservar. Los cortos y otros multiplicadores usan `cfd`. Cada combinación debe estar disponible para la cuenta Demo concreta. Consultar los mínimos en USD, el sentido, los multiplicadores, el permiso de cierre y las protecciones mediante la consulta informativa de elegibilidad. [Elegibilidad de eToro Demo](https://api-portal.etoro.com/api-reference/trading--demo/check-instrument-trading-eligibility)

Cada objeto contiene `action` (`BUY` para largo, `SELL` para corto), `settlement` (`real` para contado, `cfd` para CFD), `leverage`, `minimum_margin_usd`, `minimum_exposure_usd`, `stop_loss_pct`, `take_profit_pct`, `roundtrip_cost_pct` y `roundtrip_cost_usd`. Los porcentajes de protección son distancias sobre el precio del activo. Estimar apertura, cierre y financiación con las condiciones del producto y la consulta informativa de costes. La estimación configurable excluye el diferencial porque el motor lo estima con bid y ask. [Estimación de costes Demo](https://api-portal.etoro.com/api-reference/trading--demo/get-what-if-trading-cost-breakdown)

El motor dimensiona la exposición en USD y redondea hacia abajo el margen que envía a eToro. Los límites de riesgo, posición y presupuesto reservan el nominal expuesto más costes. Un stop más lejano reduce el tamaño. El Gateway vuelve a consultar elegibilidad y una estimación de costes antes de enviar una apertura configurada. Los stops pueden ejecutarse a un precio distinto del solicitado y una estimación no garantiza el coste final.

Generar `TOSHI_DEMO_PRODUCTS` a partir del mismo archivo de política con `--print-gateway-cap`. Verificar `--check` con ambos entornos, comprobar en solo lectura las combinaciones nuevas y sus costes, y probarlas primero en Demo. Las posiciones existentes conservan en el diario el sentido, el multiplicador y los niveles usados al abrirlas.

### Acciones y ETF

`--check-ranked-equities` toma hasta los primeros 100 candidatos del último ranking completo de la sesión estadounidense y consulta su elegibilidad Demo sin enviar órdenes. Devuelve símbolo, ID, mínimos y protecciones admitidas, además de los motivos de exclusión. La primera versión admite acciones y ETF estadounidenses en USD con largos al contado a x1. Para este despliegue, usar el complemento 0.2.2 o posterior, que admite `usd` y `USD` y los métodos por importe `all` y `amountOnly`. Preparar `instruments` y `trade_options` a partir de las coincidencias que eToro confirme y de sus costes y protecciones comprobados. Generar los mapas del Gateway con la misma política. La autorización del universo se hace al preparar la política. Toshi decide qué activos vigilar y cuáles operar.

Cada ciclo de sesión regular vigila hasta ocho de los candidatos autorizados con mayor puntuación y conserva en vigilancia las posiciones propias. Aplica la señal de entrada y los límites de la cartera. Una cotización inválida se registra para ese activo sin impedir evaluar el resto del universo ampliado. Si falta un ranking calculado para la última sesión completa, puede gestionar posiciones existentes y seguir evaluando cripto. Antes de activar la ampliación, comprobar la elegibilidad y observar el código con la cuenta Demo y datos del VPS.

Si el asistente de OpenClaw se detiene por la verificación del propietario de inferencia, comprobar primero si el cambio llegó a instalarse. Revisar la instalación del complemento local en la versión instalada de OpenClaw y el estado del Gateway. El complemento declara que debe cargar al iniciar el Gateway, con un manifiesto que carece de proveedores de inferencia. Mantener intactas las comprobaciones de confianza y la configuración del proveedor existente. [Activación desde el manifiesto](https://docs.openclaw.ai/plugins/manifest/capabilities)

## Comprobar y habilitar

Los ejemplos usan `$HOME/stocks_tracker`. Adaptar `WorkingDirectory` y `ExecStart` de la unidad a la instalación actual antes de copiarla. Mantener el mismo usuario de servicio que abre DuckDB.

```bash
systemd-run --user --wait --collect --pipe \
  --property="WorkingDirectory=$HOME/stocks_tracker" \
  --property="EnvironmentFile=$HOME/.config/stocks-tracker/toshi-demo.env" \
  "$HOME/stocks_tracker/.venv/bin/python" -m stocks_tracker.toshi.run_demo --check
```

`--check` comprueba la ruta autenticada de OpenClaw, los límites del Gateway, los instrumentos y las lecturas eToro con cotizaciones recientes. Realiza únicamente solicitudes GET. La comprobación no acredita una ejecución de órdenes.

Si un ciclo termina con `broker_data_unavailable`, el evento `toshi.demo_broker_data_unavailable` de `data/logs/` distingue la lectura de cartera de la lectura de cotizaciones. Si ninguna cotización es utilizable, se consulta de nuevo hasta cinco veces con diez segundos de espera entre intentos. El motor deja de programar reintentos si la siguiente espera alcanzaría los 65 segundos de ciclo, reservando tiempo para evaluar y despachar. El registro contiene la hora y el problema de cada intento. Si se recuperan cotizaciones, se vuelve a leer la cartera y se comprueba de nuevo que cada cotización utilizada tenga como máximo 60 segundos de antigüedad antes de evaluar.

Para comprobar solo la ruta del complemento antes de completar la política, usar `--check-gateway` en el mismo comando. Para esa prueba Stocks Tracker necesita el secreto dedicado del Gateway y su URL si difiere del valor local por defecto. El Gateway debe tener sus credenciales e instrumentos configurados. Con la escritura desactivada, el complemento admite la comprobación sin límite por orden configurado y rechaza los POST antes de contactar con eToro. La comprobación completa `--check` también verifica que los límites coincidan con la política. Ambas comprobaciones omiten los valores privados del diagnóstico y no abren DuckDB.

Tras revisar la configuración y autorizar el envío Demo, establecer `TOSHI_DEMO_GATEWAY_WRITE_ENABLED=1` en el Gateway. Repetir el comando anterior con `--enable`, que comprueba también el permiso de envío. Copiar las unidades de `deploy/systemd/` a las unidades de usuario, recargar y habilitar el temporizador:

```bash
systemctl --user daemon-reload
systemctl --user enable --now stocks-tracker-toshi-demo.timer
systemctl --user list-timers stocks-tracker-toshi-demo.timer
journalctl --user -u stocks-tracker-toshi-demo.service -n 30 --no-pager
```

Verificar que el gestor del usuario se mantiene activo tras cerrar sesión de acuerdo con la configuración del VPS. Medir CPU, RAM, disco y convivencia con el ETL durante un periodo de Demo. La sección **eToro Demo** de `/toshi` muestra el estado, los pendientes y las ejecuciones confirmadas.

## Parada, incidentes y reversión

La conciliación de una apertura admite hasta cinco céntimos de USD menos en el importe informado cuando el ID de orden de eToro coincide con el acuse guardado. Siguen siendo necesarias la identidad de cuenta y producto y la evidencia de ejecución completa.

En el servicio diario de actualización de datos, `Environment=STOCKS_TRACKER_DB_WAIT_ON_LOCK=1` permite esperar hasta 30 segundos al abrir DuckDB si otra tarea lo tiene ocupado. Solo se reintenta la apertura antes de ejecutar consultas o escrituras. Si el bloqueo sigue activo, el servicio conserva el código temporal 75. Verificarlo con el panel abierto antes de habilitar el temporizador diario.

La **Parada de emergencia Demo** del panel o `python -m stocks_tracker.toshi.run_demo --halt` bloquea nuevos envíos y cancela las órdenes locales sin reclamar. Los envíos ya iniciados siguen sujetos a conciliación. Conservar el temporizador si se quiere seguir consultando esos envíos durante la parada. Para detener también las consultas, deshabilitar el temporizador tras revisar los pendientes.

Cuando una posición propia deja de figurar en la cartera, el motor consulta el historial autenticado y asienta el cierre si coinciden la apertura, la posición, el instrumento, la dirección, las unidades y el precio de apertura. Usa una clave local estable y deja vacío el ID de orden de cierre si el historial solo informa el de apertura. Si faltan pruebas, hay una ejecución parcial o una posición ajena, el motor bloquea nuevos envíos. Conservar los UUID y el diario. [Historial de eToro Demo](https://api-portal.etoro.com/api-reference/trading--demo/list-trading-history)

Para revertir el código, detener los ciclos y conciliar los pendientes. Si la revisión anterior carece de soporte para una posición corta o apalancada que sigue abierta, revisarla y cerrarla con la revisión compatible antes de volver a la anterior. Conservar las tablas y filas `toshi_simulated` y `toshi_etoro_demo` para auditoría. El comando `--verify-backups` de `core.db` comprueba las copias de migración antes de plantear una restauración completa.

### Consulta de posiciones desde el panel

El botón **Consultar cartera de eToro Demo** hace un GET al endpoint de cartera
Demo usando `TOSHI_DEMO_POLICY`, `TOSHI_ETORO_APP_KEY` y `TOSHI_ETORO_USER_KEY`
del entorno privado del servicio web. Usa las credenciales de lectura de la
misma cuenta Demo y conserva el resultado y su hora en la sesión del navegador.
El botón no requiere el secreto de OpenClaw ni permisos de envío. La tabla
**Diario local de Toshi** sigue mostrando lo registrado por el motor.

### Riesgo Demo en Stocks Tracker

Ensaya el parche junto con los cambios locales de conciliación antes de
desplegarlo. Con una copia DuckDB restaurable y los escritores detenidos,
aplica la migración con `make migrate`. Instala juntos el motor y la página
actualizados. La política del Gateway, los instrumentos habilitados y las
credenciales se conservan. Tras reanudar el temporizador, comprueba que un ciclo
con cartera conciliada publica los máximos en **Toshi → Riesgo Demo**.

El formulario requiere `capital_basis=demo_equity` en la política activa.
Mientras no se guarde un capital, se mantiene el cálculo previo. La primera
activación fija la referencia en el siguiente ciclo con cartera conciliada.
Si el historial de la cuenta incluye operaciones ajenas al bot, reconcilia la
cartera antes de interpretar el resultado como propio del ensayo.

### Paquete del complemento 0.2.3

El manifiesto npm declara `./dist/index.js` como entrada de OpenClaw. Para
comprobar exactamente ese archivo, ejecuta
`node --test integrations/openclaw-toshi/index.test.mjs`. El comando
`npm pack ./integrations/openclaw-toshi` empaqueta la entrada y el manifiesto.
Las órdenes CLOSE de Toshi cierran la posición completa y envían
`UnitsToDeduct: null`. El diario conserva las unidades esperadas para la
conciliación.

### Recuperación del acuse en 0.2.4

Instala el complemento y el motor compatible durante la misma pausa del
temporizador. El Gateway reserva cada referencia antes de enviar a eToro
y guarda el acuse validado antes de contestar al motor. Conserva el
directorio privado `~/.openclaw/toshi-demo-receipts` del usuario del Gateway
o la ruta absoluta de `TOSHI_DEMO_RECEIPT_DIR` entre reinicios y despliegues.
Las referencias pendientes deben conciliarse con la misma vinculación de
credenciales. El Gateway rechaza un segundo envío de la misma referencia.

El motor usa una consulta autenticada de solo lectura para recuperar un
acuse perdido y luego verifica la ejecución en eToro. Una reserva
sin acuse conserva la incertidumbre. No contiene un ID de eToro ni
se reenvía automáticamente.

En 0.2.5, las aperturas explícitas al contado x1 requieren un bid/ask de
eToro de hasta 60 segundos y rangos de stop y objetivo completos. El
Gateway calcula las distancias desde el ask y rechaza el producto antes
del envío cuando algún nivel queda fuera de rango. El precio ejecutado
puede diferir del ask observado.
