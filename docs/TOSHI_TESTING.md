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

La prueba del panel activa la simulación desde Streamlit, ejecuta dos ciclos con velas sintéticas separadas por cinco minutos y comprueba el historial de decisiones en DuckDB. Después pulsa la parada de emergencia y verifica que la orden simulada pendiente pasa a cancelada y que los ciclos posteriores permanecen bloqueados.

## Pendiente en Demo

- Verificar identidad y permiso de la cuenta Demo y contrato del ejecutor OpenClaw.
- Esperar una señal válida. Verificar apertura y cierre mediante evidencia de eToro ligada a la referencia de la orden.
- Simular caída después de grabar el despacho y pérdida del acuse. Verificar que la conciliación recupera la ejecución o bloquea sin retransmitir.
- Accionar la parada con órdenes en cola y con confirmaciones pendientes. Verificar que se impiden envíos y sigue disponible la conciliación.
- Medir recursos durante un periodo continuo que incluya el ETL, el dashboard y reinicios. Recoger latencia, memoria máxima, CPU, crecimiento de la base y volumen de logs.
