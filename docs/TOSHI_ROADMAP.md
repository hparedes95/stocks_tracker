# Toshi en Stocks Tracker

Rama de desarrollo `feature/toshi-integration`, basada en la rama predeterminada de Stocks Tracker en `6c9347b`. La revisión del historial del prototipo se hizo en el repositorio privado.

| Fase | Estado | Entrega |
| --- | --- | --- |
| Auditoría | Completada para el MVP | Revisados el esquema, la ingesta, los indicadores, la interfaz y los puntos de ejecución. Identificada la incompatibilidad entre el productor de observaciones y el consumidor de señales. |
| Integración nativa | Primera entrega | Módulo Python, página Streamlit, control de estado y diario persistente en DuckDB. |
| Motor | Simulación local | Impulso BTC/ETH en largo, BUY/CLOSE/HOLD, una posición, límite de efectivo y nominal, stops, objetivos y comisiones modeladas. |
| eToro Demo | Ciclo autónomo probado con bróker simulado | Detección de señal, admisión con cartera y cotizaciones Demo, órdenes mediante OpenClaw y conciliación transaccional. Pendientes la prueba con las conexiones del VPS y la observación de operaciones naturales en Demo. |
| Interfaz | Primera entrega | Estado, efectivo, rentabilidad simulada, posiciones, órdenes y decisiones, con controles de activación y emergencia. |
| Operación continua | Unidades preparadas | Temporizador systemd de cinco minutos. Pendiente instalarlo tras revisión, validar la convivencia con ETL y medir CPU, RAM y disco. |
| Validación | Local | Pruebas sobre DuckDB temporal, sin órdenes al bróker. Consultar [el registro de pruebas](TOSHI_TESTING.md). |

Verificar el complemento en el OpenClaw existente y usar la comprobación de solo lectura contra la cuenta virtual. Validar apertura, gestión, cierre y recuperación con señales que se produzcan naturalmente, y después medir estabilidad. Ante cierres con acuse perdido o fuera del ciclo, la conciliación automática queda bloqueada hasta revisar la evidencia del bróker.

Quedan para incrementos posteriores el backtesting intradía con costes, la integración de los indicadores existentes con estrategias adicionales, SELL para cortos si se autoriza esa estrategia, límites de pérdida diaria y drawdown, configuración de riesgo, operaciones cerradas agrupadas y noticias con consumo de tokens visible.
