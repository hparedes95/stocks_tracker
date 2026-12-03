# Toshi Demo · fase offline

No conecta con eToro, no transmite órdenes, no usa el bot archivado y no
requiere credenciales. La decisión Toshi es una regla Python versionada,
no una llamada al modelo. El resultado actual no certifica rentabilidad.

## Circuito y prueba

Usa una copia de pruebas del almacén, no la base operativa. El replay
proyecta solo las tablas de investigación y reconstruye una cartera
temporal a partir del libro simulado; no hereda posiciones personales
ni preferencias de riesgo personales. El asesor y sus controles calculan
las señales; Python registra abstenciones, limita nuevas compras y
deduplica. El replay de Tracker aplica costes y ejecuta en una sesión
posterior. El resultado se publica mediante reemplazo atómico en
`data/toshi-demo/latest.json`, separado de la cartera y del DuckDB.
Es una proyección del último experimento, no un diario histórico de órdenes.

    PYTHONPATH=src .venv/bin/python -m pytest -q
    PYTHONPATH=src .venv/bin/python -m stocks_tracker.backtest.toshi \
      --warehouse-copy /ruta/privada/pruebas.duckdb --start AAAA-MM-DD \
      --end AAAA-MM-DD --weights-hash HASH --max-order-eur 100

## Preparación VPS (no activar todavía)

1. Fijar commit, instalar lock en entorno aislado con Python 3.12 y repetir
   suite. Usar usuario sin privilegios y directorio privado persistente.
2. Mantener el marcador STOP del motor eToro activo; no instalar
   credenciales ni un proceso de envío en este despliegue. Este replay no
   es un adaptador del motor REST y no debe escribir en su SQLite.
3. Preparar Streamlit como servicio en localhost (acceso por túnel SSH),
   con reinicio supervisado. Mantener el flujo normal de Tracker.
4. En una segunda prueba, programar por separado el flujo de mercado
   existente bajo su bloqueo y el replay tras una copia coherente. Arrancar
   con ventana corta y medir RAM, tiempo y contención. No copiar una base
   activa con WAL sin coordinar el snapshot.
5. Validar reinicio, copias, restauración, límites y separación de datos
   antes de instalar unidades permanentes. Para revertir, detener unidades
   nuevas y conservar la base original.

## Almacén nuevo en VPS

Con el histórico anterior perdido, el arranque en el VPS usa la migración
nativa, carga el universo y prioriza un backfill del grupo MACRO (incluye
BTC-USD y ETH-USD) antes de la ingesta general. Usa la cadena de proveedores
y los límites de `config/settings.yaml`, sin introducir datos sintéticos.
Una base vacía no garantiza cobertura: medir fechas, filas, cuarentena y
procedencia al terminar. Las series MACRO no constituyen señales cripto.

Unidades systemd de usuario en el VPS (zona Europe/Madrid, persistentes):
`stocks-tracker-update.timer` a las 22:40, con el flujo nativo
`scripts/daily_update.sh`, y `stocks-tracker-backup.timer` a las 06:15.
El backup ejecuta `scripts/vps_backup.py`: toma el bloqueo de Tracker y
un bloqueo compartido de DuckDB, rechaza WAL y almacenes vacíos, verifica
una restauración aislada antes de publicar y guarda 14 copias rotativas.
Son copias locales en el VPS, no un respaldo contra pérdida del VPS.
Ninguna de estas unidades envía órdenes ni requiere Codex. Las unidades
se pueden detener con `systemctl --user disable --now` sin borrar datos.
