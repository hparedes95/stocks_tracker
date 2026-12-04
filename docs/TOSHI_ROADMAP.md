# Toshi en Stocks Tracker

Rama de desarrollo `feature/toshi-integration`, basada en la rama predeterminada de Stocks Tracker en `6c9347b`. La revisión del historial del prototipo se hizo en el repositorio privado.

| Fase | Estado | Entrega |
| --- | --- | --- |
| Auditoría | Completada para el MVP | Revisados el esquema, la ingesta, los indicadores, la interfaz y los puntos de ejecución. Identificada la incompatibilidad entre el productor de observaciones y el consumidor de señales. |
| Integración nativa | Primera entrega | Módulo Python, página Streamlit, control de estado y diario persistente en DuckDB. |
| Motor | Simulación local | Impulso BTC/ETH en largo, BUY/CLOSE/HOLD, una posición, límite de efectivo y nominal, stops, objetivos y comisiones modeladas. |
| eToro Demo | Componentes probados sin red | Cola, acuses, complemento OpenClaw para BUY y CLOSE y lector de evidencia de eToro. Pendientes el control operativo del bróker, la conciliación persistente y la prueba con una cuenta Demo. |
| Interfaz | Primera entrega | Estado, efectivo, rentabilidad simulada, posiciones, órdenes y decisiones, con controles de activación y emergencia. |
| Operación continua | Pendiente | Programar el comando en el mismo VPS tras revisión, validar el arbitraje con ETL y medir CPU, RAM y disco. |
| Validación | Local | Pruebas sobre DuckDB temporal, sin órdenes al bróker. Consultar [el registro de pruebas](TOSHI_TESTING.md). |

El siguiente incremento debe conectar la cola Demo a la admisión de riesgo y a la conciliación de solo lectura de eToro. Verificar el complemento en la versión instalada de OpenClaw y el acceso a la cuenta virtual desde Cloud. Resolver la recuperación de cierres con acuse perdido antes de habilitar envíos recurrentes. Validar apertura, gestión, cierre y recuperación con señales que se produzcan naturalmente, y después medir estabilidad.

Quedan para incrementos posteriores el backtesting intradía con costes, la integración de los indicadores existentes con estrategias adicionales, SELL para cortos si se autoriza esa estrategia, límites de pérdida diaria y drawdown, configuración de riesgo, operaciones cerradas agrupadas y noticias con consumo de tokens visible.
