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
3. Instalar el complemento en la instancia existente con `openclaw plugins install "$HOME/stocks_tracker/integrations/openclaw-toshi"`, adaptando la ruta a la instalación. La versión instalada debe admitir `registerHttpRoute`. Mantener el Gateway en loopback o con HTTPS autorizado. [Instalación de complementos de OpenClaw](https://docs.openclaw.ai/cli/plugins/install)
4. Crear el archivo privado de configuración del temporizador en `~/.config/stocks-tracker/toshi-demo.env` con permisos 0600. Apuntar `TOSHI_DEMO_POLICY` a un JSON privado como el ejemplo de abajo. Usar la misma pareja de credenciales eToro Demo en el Gateway y el temporizador. El Gateway prueba su coincidencia mediante un HMAC al iniciar cada ciclo.

| Variable | Dónde | Función |
| --- | --- | --- |
| `TOSHI_DEMO_GATEWAY_SECRET` | Gateway y temporizador | Secreto dedicado de la ruta del complemento |
| `TOSHI_ETORO_APP_KEY`, `TOSHI_ETORO_USER_KEY` | Gateway y temporizador | Credenciales de la cuenta virtual eToro |
| `TOSHI_DEMO_GATEWAY_ENABLED=1` | Gateway | Habilita la comprobación autenticada de la ruta |
| `TOSHI_DEMO_GATEWAY_WRITE_ENABLED=1` | Gateway | Autoriza el POST Demo. Mantener sin definir o en `0` durante las comprobaciones |
| `TOSHI_DEMO_INSTRUMENTS` | Gateway | Mapa JSON de ID eToro a modo de liquidación aprobado a x1 |
| `TOSHI_DEMO_MAX_USD` | Gateway | Tope técnico por compra. En modo dinámico se obtiene con `--print-gateway-cap`. Se puede omitir en solo lectura |
| `TOSHI_DEMO_POLICY` | Temporizador | Ruta absoluta al JSON privado |
| `TOSHI_DEMO_GATEWAY_URL` | Temporizador | Opcional. Usa `http://127.0.0.1:18789` por defecto. Se admite HTTPS para otra dirección |

Configurar el modo de liquidación publicado por eToro Demo para cada instrumento. El valor `real` de ese campo describe el tipo de instrumento. Las rutas de trading del complemento están fijadas a Demo.

Ejemplo de estructura. Sustituir los IDs de ejemplo por los IDs comprobados y aprobar los límites con la política de la cuenta virtual antes de habilitar.

```json
{
  "account_id": 0,
  "customer_id": 0,
  "instruments": {"BTC-USD": 0, "ETH-USD": 0},
  "min_order_usd": 10,
  "cost_reserve_usd": 2,
  "experimental_capital_usd": 0,
  "max_position_pct": 0,
  "max_risk_per_trade_pct": 0,
  "max_daily_loss_pct": 0,
  "max_drawdown_pct": 0,
  "stop_file": "/ruta/privada/STOP"
}
```

Usar en `stop_file` la ruta absoluta del marcador operativo existente. La activación y los nuevos envíos se bloquean mientras exista. El módulo nunca quita el marcador. `daily_budget_usd` y `total_budget_usd` son opcionales. Si se usan, limitan el nominal bruto acumulado más una reserva de costes y los cierres no reponen el presupuesto. Con ambos omitidos, el motor evalúa nuevas compras en cada ciclo sujeto al saldo, la señal, la reconciliación y los límites de riesgo. Los valores anteriores son ilustrativos.

Para dimensionar las compras automáticamente, omitir `order_usd` y usar en `min_order_usd` el mínimo común comprobado en USD para los instrumentos elegibles. Si se indica `order_usd`, el motor sigue usando ese importe fijo. En modo dinámico el motor calcula el importe con el saldo verificable y el margen de riesgo restante, descuenta la reserva de costes y redondea hacia abajo al centavo. Se abstiene si el importe resultante queda por debajo del mínimo. La reserva de costes debe cubrir el tamaño máximo calculado. El comando `python -m stocks_tracker.toshi.run_demo --print-gateway-cap` lee la política e imprime el valor de `TOSHI_DEMO_MAX_USD` para el Gateway sin acceder al bróker. Ese tope se deriva de la política por orden. La cuenta fuente y el capital aprobado siguen siendo datos distintos.

Completar `experimental_capital_usd` y los cuatro porcentajes con la política aprobada. Los porcentajes se expresan en puntos porcentuales mayores que cero. La suma del nominal de la orden y su reserva de costes debe caber en el límite por posición y el riesgo por operación. La pérdida máxima de las posiciones abiertas, con su reserva, y la de la nueva compra deben caber dentro del margen restante de pérdida diaria y drawdown. El límite por posición usa el menor entre el capital aprobado y el patrimonio Demo comprobado. El riesgo por operación usa el capital aprobado.

La pérdida diaria suma las caídas observadas de patrimonio durante el día UTC, empezando en la última lectura válida anterior al cambio de día cuando existe. Las subidas no reponen ese margen. Para el drawdown, el diario suma la variación del patrimonio de la cuenta Demo al capital del proyecto. Se guarda el máximo observado del proyecto. Ambos límites bloquean nuevas compras y permiten los cierres de posiciones propias. El bloqueo diario dura hasta el siguiente día UTC. El bloqueo por drawdown queda persistido y requiere revisar el diario y la política. Reactivar el motor no borra el máximo ni el bloqueo. El diario queda asociado a la cuenta y al capital. [Cálculo de patrimonio eToro](https://api-portal.etoro.com/guides/calculate-equity)

Si el asistente de OpenClaw se detiene por la verificación del propietario de inferencia, comprobar primero si el cambio llegó a instalarse. Revisar la instalación del complemento local en la versión instalada de OpenClaw y el estado del Gateway. El complemento declara que debe cargar al iniciar el Gateway, con un manifiesto que carece de proveedores de inferencia. Mantener intactas las comprobaciones de confianza y la configuración del proveedor existente. [Activación desde el manifiesto](https://docs.openclaw.ai/plugins/manifest/capabilities)

## Comprobar y habilitar

Los ejemplos usan `$HOME/stocks_tracker`. Adaptar `WorkingDirectory` y `ExecStart` de la unidad a la instalación actual antes de copiarla. Mantener el mismo usuario de servicio que abre DuckDB.

```bash
systemd-run --user --wait --collect --pipe \
  --property="WorkingDirectory=$HOME/stocks_tracker" \
  --property="EnvironmentFile=$HOME/.config/stocks-tracker/toshi-demo.env" \
  "$HOME/stocks_tracker/.venv/bin/python" -m stocks_tracker.toshi.run_demo --check
```

`--check` comprueba la ruta autenticada de OpenClaw, el tope, los instrumentos y las lecturas eToro con cotizaciones recientes. Realiza únicamente solicitudes GET. La comprobación no acredita una ejecución de órdenes.

Para comprobar solo la ruta del complemento antes de completar la política, usar `--check-gateway` en el mismo comando. Para esa prueba Stocks Tracker necesita el secreto dedicado del Gateway y su URL si difiere del valor local por defecto. El Gateway debe tener sus credenciales e instrumentos configurados. Con la escritura desactivada, el complemento admite la comprobación sin tope nominal y rechaza los POST antes de contactar con eToro. La comprobación completa `--check` sigue validando el tope. Ambas comprobaciones omiten los valores privados del diagnóstico y no abren DuckDB.

Tras revisar la configuración y autorizar el envío Demo, establecer `TOSHI_DEMO_GATEWAY_WRITE_ENABLED=1` en el Gateway. Repetir el comando anterior con `--enable`, que comprueba también el permiso de envío. Copiar las unidades de `deploy/systemd/` a las unidades de usuario, recargar y habilitar el temporizador:

```bash
systemctl --user daemon-reload
systemctl --user enable --now stocks-tracker-toshi-demo.timer
systemctl --user list-timers stocks-tracker-toshi-demo.timer
journalctl --user -u stocks-tracker-toshi-demo.service -n 30 --no-pager
```

Verificar que el gestor del usuario se mantiene activo tras cerrar sesión de acuerdo con la configuración del VPS. Medir CPU, RAM, disco y convivencia con el ETL durante un periodo de Demo. La sección **eToro Demo** de `/toshi` muestra el estado, los pendientes y las ejecuciones confirmadas.

## Parada, incidentes y reversión

La **Parada de emergencia Demo** del panel o `python -m stocks_tracker.toshi.run_demo --halt` bloquea nuevos envíos y cancela las órdenes locales sin reclamar. Los envíos ya iniciados siguen sujetos a conciliación. Conservar el temporizador si se quiere seguir consultando esos envíos durante la parada. Para detener también las consultas, deshabilitar el temporizador tras revisar los pendientes.

Un cierre con acuse perdido sin ID, una ejecución parcial, una posición no reconocida o una posición que desaparece de la cartera por un cierre externo requieren revisión. El motor bloquea nuevos envíos ante esas discrepancias. Conservar los UUID y el diario. Verificar el estado en eToro antes de cualquier reactivación.

Para revertir el código, detener los ciclos y volver a la revisión anterior. Conservar las tablas y filas `toshi_simulated` y `toshi_etoro_demo` para auditoría. El comando `--verify-backups` de `core.db` comprueba las copias de migración antes de plantear una restauración completa.
