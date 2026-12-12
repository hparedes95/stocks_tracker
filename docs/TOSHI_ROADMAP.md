# Toshi en Stocks Tracker

Rama de desarrollo `feature/toshi-integration`, basada en la rama predeterminada de Stocks Tracker en `6c9347b`. La revisión del historial del prototipo se hizo en el repositorio privado.

| Fase | Estado | Entrega |
| --- | --- | --- |
| Auditoría | Completada para el MVP | Revisados el esquema, la ingesta, los indicadores, la interfaz y los puntos de ejecución. Identificada la incompatibilidad entre el productor de observaciones y el consumidor de señales. |
| Integración nativa | Primera entrega | Módulo Python, página Streamlit, control de estado y diario persistente en DuckDB. |
| Motor | Simulación local | Impulso BTC/ETH en largo, BUY/CLOSE/HOLD, una posición, límite de efectivo y nominal, stops, objetivos y comisiones modeladas. |
| eToro Demo | Gateway de lectura verificado en el VPS | Ciclo autónomo probado con bróker simulado, incluida la admisión con cartera, cotizaciones y límites de pérdida. El tamaño de cada compra puede seguir el patrimonio y efectivo que informa eToro. Pendientes aplicar esa política en el VPS, comprobar la cuenta virtual y observar operaciones naturales en Demo. |
| Interfaz | Primera entrega | Estado, efectivo, rentabilidad simulada, posiciones, órdenes y decisiones, con controles de activación y emergencia. |
| Operación continua | Unidades preparadas | Temporizador systemd de cinco minutos. Pendiente instalarlo tras revisión, validar la convivencia con ETL y medir CPU, RAM y disco. |
| Validación | Local | Pruebas sobre DuckDB temporal, sin órdenes al bróker. Consultar [el registro de pruebas](TOSHI_TESTING.md). |

Completar la política aprobada y ejecutar la comprobación de solo lectura contra la cuenta virtual. Validar apertura, gestión, cierre y recuperación con señales que se produzcan naturalmente, y después medir estabilidad. Ante cierres con acuse perdido o fuera del ciclo, la conciliación automática queda bloqueada hasta revisar la evidencia del bróker.

El motor Demo admite aperturas largas y cortas y compara multiplicadores cuando la política autoriza los productos. Quedan por verificar en la cuenta Demo la elegibilidad y los costes de cada combinación y observar sus primeras ejecuciones naturales.

Quedan para incrementos posteriores ampliar el backtesting intradía con costes para estos productos, integrar los indicadores existentes con estrategias adicionales, ampliar la configuración de riesgo y las operaciones cerradas agrupadas e incorporar noticias con consumo de tokens visible.

### Capital asignado y riesgo

Implementados el formulario de Riesgo Demo, el historial y confirmación de
revisiones, el capital comprometido reutilizable y la validación de la revisión
al despachar. Pendientes el ensayo sobre la revisión operativa y la medición
de resultados en Demo con cada asignación. El presupuesto bruto acumulado
configurable desde el panel queda para una fase posterior.
