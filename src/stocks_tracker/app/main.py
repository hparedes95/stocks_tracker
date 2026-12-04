"""Punto de entrada del dashboard.

Se arranca con `make run`, que fija `--server.address 127.0.0.1` de forma
deliberada: Streamlit no tiene autenticación, así que exponerlo en 0.0.0.0
dejaría la aplicación abierta a cualquiera en la red. Para acceso remoto, tunel
SSH o Tailscale.
"""

from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

# Permite ejecutar `streamlit run src/stocks_tracker/app/main.py` sin instalar.
_SRC = Path(__file__).resolve().parents[2]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from stocks_tracker.app.components import tv_widgets  # noqa: E402
from stocks_tracker.app.components.common import (  # noqa: E402
    render_data_origin_banner,
    render_freshness_badge,
    render_integrity_badge,
)
from stocks_tracker.app.components.design import (  # noqa: E402
    appearance_help,
    apply_design,
    sidebar_brand,
)

st.set_page_config(
    page_title="Stocks Tracker",
    page_icon=":material/monitoring:",
    layout="wide",
    initial_sidebar_state="expanded",
)
apply_design()


from stocks_tracker.app.runtime_reads import prepare_schema  # noqa: E402

try:
    prepare_schema()
except Exception as exc:  # noqa: BLE001 — frontera de arranque, reintento posterior
    _fallo_esquema = type(exc).__name__
else:
    _fallo_esquema = ""

# Cinta de cotizaciones: pulso permanente, fuera de la navegacion para que
# aparezca en todas las paginas.
tv_widgets.ticker_tape(compact=True)

# Se guarda aparte porque el aviso de la barra lateral enlaza con ella, y
# `st.page_link` necesita el objeto de pagina, no su ruta.
estado_page = st.Page("pages/8_estado.py", title="Estado de los datos",
                      icon=":material/database:", url_path="estado")

pages = {
    # El asesor va PRIMERO y en su propio grupo. Es la pantalla que responde a
    # la pregunta con la que se abre el programa —qué hago hoy— y el resto
    # existe para sostenerla: los datos, la calidad, los factores y el deterioro
    # acaban aquí, en una decisión por valor.
    "Análisis y decisiones": [
        st.Page("pages/12_asesor.py", title="Asesor de acciones",
                icon=":material/lightbulb:", url_path="asesor", default=True),
        st.Page("pages/13_prediccion.py", title="Predicción y escenarios",
                icon=":material/query_stats:", url_path="prediccion"),
        st.Page("pages/16_toshi.py", title="Toshi",
                icon=":material/monitoring:", url_path="toshi"),
    ],
    "Mercado": [
        st.Page("pages/1_que_se_mueve_hoy.py", title="Qué se mueve hoy",
                icon=":material/trending_up:", url_path="hoy"),
        st.Page("pages/2_sectores.py", title="Sectores y rotación",
                icon=":material/donut_large:", url_path="sectores"),
        st.Page("pages/6_macro.py", title="Macro y riesgo",
                icon=":material/public:", url_path="macro"),
    ],
    "Selección": [
        st.Page("pages/3_oportunidades.py", title="Oportunidades",
                icon=":material/filter_alt:", url_path="oportunidades"),
        st.Page("pages/4_ficha_valor.py", title="Ficha de valor",
                icon=":material/search:", url_path="valor"),
    ],
    "Análisis": [
        st.Page("pages/7_validacion.py", title="Validación de señales",
                icon=":material/science:", url_path="validacion"),
    ],
    "Investigación": [
        st.Page("pages/16_toshi_demo.py", title="Investigación BTC/ETH y replay",
                icon=":material/science:", url_path="toshi-demo"),
    ],
    "Mi cartera": [
        st.Page("pages/15_snaptrade.py", title="Conexión SnapTrade",
                icon=":material/link:", url_path="snaptrade"),
        st.Page("pages/5_watchlist.py", title="Cartera y watchlist",
                icon=":material/bookmark:", url_path="watchlist"),
        st.Page("pages/11_diario.py", title="Diario de decisiones",
                icon=":material/history_edu:", url_path="diario"),
    ],
    "Sistema": [
        estado_page,
        st.Page("pages/14_datos_compartidos.py", title="Base de mercado compartida",
                icon=":material/sync:", url_path="datos-compartidos"),
    ],
}

navigation = st.navigation(pages, position='hidden')

# Antes que nada: si los precios no son reales, hay que decirlo antes de que
# el usuario lea una sola cifra.
render_data_origin_banner()

if _fallo_esquema:
    st.warning(
        "No se ha podido poner al dia el esquema de la base de datos "
        f"(`{_fallo_esquema}`). Si la descarga esta corriendo ahora mismo es "
        "normal y se arregla solo; si no, alguna pantalla puede fallar al "
        "buscar una tabla que todavia no existe.",
        icon=":material/database_off:",
    )

with st.sidebar:
    sidebar_brand()
    appearance_help()
    for section, entries in pages.items():
        st.caption(section)
        for entry in entries:
            st.page_link(entry, icon=entry.icon, width='stretch')
    from stocks_tracker.core.db import connect
    from stocks_tracker.core.market_bundle import engine_fingerprint, state
    with connect(read_only=True) as conn:
        bundle = state(conn)
    if bundle.get("frozen"):
        st.info(f"Base común {bundle['bundle_id'][:12]} · {bundle['as_of']}")
        if bundle.get('engine') != engine_fingerprint():
            st.warning("Copia de otra versión del motor: importa una copia actualizada antes de usar el asesor.")
    else:
        st.caption("Base local · no sincronizada entre equipos")
    render_freshness_badge()
    # El semaforo va ANTES que los avisos: si los datos no son fiables, lo
    # demas que diga la pantalla importa menos.
    render_integrity_badge(estado_page)

from stocks_tracker.app.components.snaptrade_panel import background_sync  # noqa: E402

if not _fallo_esquema:
    background_sync()
navigation.run()
