"""Interfaz de estimación: `uv run streamlit run streamlit_app.py`.

Formulario con la transcripción y los tres parámetros de la estimación, que llama por HTTP a
`POST /api/v1/estimate/stream` del servicio (levántalo antes con `uv run uvicorn app.main:app`)
y pinta la estimación a medida que llega. No importa la pasarela ni los servicios ni necesita
API keys: la interfaz es un cliente más de la API. Cada envío lleva su propio `X-Request-ID`,
que el servicio usa en todos sus registros. Streamlit vuelve a ejecutar este script en cada
interacción: el último resultado vive en `st.session_state`.
"""

from collections.abc import Iterator
from itertools import chain

import streamlit as st

from app import config
from app.logging_config import new_request_id
from app.schemas.estimation import DetailLevel, EstimationRequest, OutputFormat, ProjectType
from app.ui.estimation_client import (
    DETAIL_LEVEL_LABELS,
    OUTPUT_FORMAT_LABELS,
    PROJECT_TYPE_LABELS,
    EstimationClient,
    EstimationFailure,
    EstimationOutcome,
    EstimationSuccess,
)

st.set_page_config(page_title="Estimador de proyectos", page_icon="📋")


@st.cache_resource
def get_client() -> EstimationClient:
    """Un único cliente HTTP por proceso, con la URL y el plazo de la configuración."""
    return EstimationClient.from_settings(config.get_settings())


def thousands(value: int) -> str:
    return f"{value:,}".replace(",", ".")


def with_spinner(fragments: Iterator[str]) -> Iterator[str]:
    """Muestra un spinner hasta el primer fragmento y después deja pintar el resto."""
    with st.spinner("Estimando…"):
        first = next(fragments, None)
    return iter(()) if first is None else chain([first], fragments)


if "last" not in st.session_state:
    st.session_state.last = None

st.title("Estimador de proyectos")
st.caption(
    "Pega la transcripción de una reunión con un cliente, elige el tipo de proyecto, el nivel "
    "de detalle y el formato, y recibe la estimación."
)

with st.form("estimation_form"):
    transcription = st.text_area("Transcripción de la reunión", height=220, key="transcription")
    left, middle, right = st.columns(3)
    project_type = left.selectbox(
        "Tipo de proyecto",
        list(ProjectType),
        index=list(ProjectType).index(ProjectType.WEB_SAAS),
        format_func=PROJECT_TYPE_LABELS.__getitem__,
        key="project_type",
    )
    detail_level = middle.selectbox(
        "Nivel de detalle",
        list(DetailLevel),
        index=list(DetailLevel).index(DetailLevel.MEDIUM),
        format_func=DETAIL_LEVEL_LABELS.__getitem__,
        key="detail_level",
    )
    output_format = right.selectbox(
        "Formato de salida",
        list(OutputFormat),
        index=list(OutputFormat).index(OutputFormat.LINE_ITEMS),
        format_func=OUTPUT_FORMAT_LABELS.__getitem__,
        key="output_format",
    )
    submitted = st.form_submit_button("Estimar", type="primary")

if submitted:
    if not transcription.strip():
        st.warning("Pega la transcripción de la reunión antes de estimar.")
    elif project_type is None or detail_level is None or output_format is None:
        # Solo si un selector se quedara sin opciones; los tres tienen valor por defecto.
        st.warning("Elige el tipo de proyecto, el nivel de detalle y el formato de salida.")
    else:
        # Sin validar aquí: el servicio es la fuente de las reglas y devuelve su 422.
        request = EstimationRequest.model_construct(
            transcription=transcription,
            project_type=project_type,
            detail_level=detail_level,
            output_format=output_format,
        )
        st.session_state.last = None  # un fallo no debe dejar visible la estimación anterior
        stream = get_client().stream_estimate(request, request_id=new_request_id())
        live = st.empty()
        with live.container():
            st.write_stream(with_spinner(iter(stream)))
        live.empty()  # se sustituye por la estimación final (o por el error) de abajo
        st.session_state.last = stream.outcome or EstimationFailure(
            kind="unexpected", message="El servicio no ha devuelto ninguna estimación."
        )

last: EstimationOutcome | None = st.session_state.last
if isinstance(last, EstimationSuccess):
    st.markdown(last.response.estimation)
    if last.response.finish_reason == "length":
        st.warning(
            "La respuesta se ha cortado al alcanzar el límite de tokens de salida: la "
            "estimación puede estar incompleta."
        )
elif isinstance(last, EstimationFailure):
    if last.kind == "validation":
        st.warning(last.message)
    else:
        st.error(last.message)

# La barra lateral se pinta al final para mostrar las métricas del envío recién terminado.
with st.sidebar:
    st.header("Última estimación")
    if not isinstance(last, EstimationSuccess):
        st.caption("Aún no hay estimaciones.")
    else:
        response = last.response
        st.markdown(f"**Proveedor:** `{response.provider}`")
        st.markdown(f"**Modelo:** `{response.model}`")
        if response.fallback_used:
            st.caption("Respondió el proveedor de respaldo: el principal falló.")
        if response.cache_hit:
            st.caption("Respuesta servida desde la caché: no se ha llamado al proveedor.")
        st.markdown(f"**Versión del prompt:** `{response.prompt_version}`")
        st.markdown(f"**Motivo de finalización:** `{response.finish_reason}`")
        inputs, outputs = st.columns(2)
        inputs.metric("Tokens de entrada", thousands(response.usage.input_tokens))
        outputs.metric("Tokens de salida", thousands(response.usage.output_tokens))
        latency, cost = st.columns(2)
        latency.metric("Latencia", f"{response.latency_ms / 1000:.1f} s")
        cost.metric("Coste", "n/d" if response.cost_usd is None else f"{response.cost_usd:.4f} USD")
        st.markdown(f"**Request ID:** `{last.request_id}`")
        st.caption("Búscalo en los registros del servicio para seguir la petición.")
