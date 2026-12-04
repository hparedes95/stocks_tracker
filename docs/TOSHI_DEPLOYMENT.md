# Despliegue de Toshi

## Validación en Codex Cloud

Usar la misma instalación de Stocks Tracker con los extras `dev` y `data`. Migrar el almacén de desarrollo mediante `python -m stocks_tracker.core.db --migrate` o al arrancar Streamlit. La pantalla `/toshi` empieza desactivada. Activar la simulación allí y ejecutar un ciclo manual:

```bash
uv run --no-sync python -m stocks_tracker.toshi.run
```

Cada invocación termina al completar el ciclo. Usa la configuración y el DuckDB de Stocks Tracker. Si la base está ocupada se devuelve el código temporal 75 del proyecto. Los eventos operativos pasan por el registro JSONL diario existente.

## VPS y reversión

La rama es un incremento de revisión. Para la entrega 24/7, usar una tarea programada del servicio existente de Stocks Tracker, con el mismo entorno Python y almacén. Validar primero la convivencia con el ETL y configurar la retención de los eventos y del diario. Los límites de CPU, RAM y disco del VPS siguen pendientes de una medición conjunta con el dashboard.

La migración añade `toshi_last_bar` de forma transaccional e idempotente mediante `core.db.migrate`. Para revertir el código, desactivar los ciclos y volver a la revisión anterior. Las filas etiquetadas con el modo `toshi_simulated` y la tabla nueva se pueden conservar para auditoría. Si se necesita retirar esos datos, exportarlos primero y eliminar en una transacción solo la tabla añadida y las filas de ese modo en `bot_state`, `bot_positions`, `orders`, `fills` y `decision_log`. El comando `--verify-backups` de `core.db` permite comprobar las copias de migración antes de plantear una restauración completa.

Para eToro Demo se requiere una vía operativa al OpenClaw existente y acceso verificado a la cuenta virtual mediante las credenciales gestionadas del entorno. La configuración de Cloud utilizada para este incremento carece de esas conexiones. La cola de simulación carece de permisos de despacho y no se importará a Demo.

El complemento del Gateway vive en `integrations/openclaw-toshi`. Para probarlo en una instancia aislada se necesita una versión de OpenClaw que admita `registerHttpRoute`, TLS y un secreto dedicado para la ruta `/toshi/demo/orders`. El proceso del Gateway requiere `TOSHI_DEMO_GATEWAY_SECRET`, `TOSHI_ETORO_APP_KEY` y `TOSHI_ETORO_USER_KEY`. Se configura `TOSHI_DEMO_INSTRUMENTS` como mapa JSON de ID de instrumento a tipo de liquidación aprobado por eToro Demo a x1, y `TOSHI_DEMO_MAX_USD` como tope aprobado por orden. La ruta queda cerrada hasta establecer `TOSHI_DEMO_GATEWAY_ENABLED=1`. Mantenerla cerrada mientras se valida la admisión y conciliación de Demo.
