"""Interfaz de chat del estimador CAG: `uv run streamlit run streamlit_app.py`.

Reutiliza los servicios de la aplicación (mismo system prompt y misma pasarela multiproveedor,
con fallback, que `POST /api/v1/estimate`); no llama al endpoint HTTP. Las API keys se leen de
`.env` con la configuración del proyecto. Streamlit vuelve a ejecutar este script en cada
interacción: lo que debe persistir vive en `st.session_state`. Cada mensaje enviado lleva su
propio `request_id`, que comparten todos sus eventos de registro.
"""

import streamlit as st
import structlog

from app import config
from app.context.examples import load_examples, render_example
from app.logging_config import configure_logging, new_request_id
from app.services.estimation_service import (
    CHAT_PROMPT_VERSION,
    ChatInputError,
    build_chat_request,
    build_system_prompt,
    log_chat_turn,
    to_finish_reason,
)
from app.services.llm_gateway import LLMGateway
from app.services.schemas import ERROR_MESSAGES, ChatMessage, QueryError, QueryResult

st.set_page_config(page_title="Estimador CAG", page_icon="📋")


@st.cache_resource
def setup_logging() -> bool:
    """Registro estructurado una vez por proceso (mismo formato que el servicio HTTP)."""
    configure_logging(config.get_settings())
    return True


@st.cache_resource
def get_gateway() -> LLMGateway:
    """Una única pasarela por proceso: la cadena de modelos de la configuración."""
    return LLMGateway.from_settings(config.get_settings())


def thousands(value: int) -> str:
    return f"{value:,}".replace(",", ".")


settings = config.get_settings()
setup_logging()
if "messages" not in st.session_state:
    st.session_state.messages = []
if "last_result" not in st.session_state:
    st.session_state.last_result = None
history: list[ChatMessage] = st.session_state.messages

st.title("Estimador de proyectos")
st.caption(
    "Pega la transcripción de una reunión con un cliente y recibe la estimación. "
    "Después puedes hacer repreguntas sobre ella."
)

api_key_missing = settings.api_key_for(settings.provider) is None
if api_key_missing:
    variable = config.api_key_variable(settings.provider)
    st.warning(f"Falta la variable {variable}. Configúrala en el fichero .env y reinicia la app.")

for message in history:
    with st.chat_message(message["role"]):
        st.markdown(message["content"])

placeholder = (
    "Haz una repregunta sobre la estimación"
    if history
    else "Pega aquí la transcripción de la reunión"
)
if prompt := st.chat_input(placeholder, key="chat_input"):
    candidate: list[ChatMessage] = [*history, {"role": "user", "content": prompt}]
    try:
        request = build_chat_request(candidate, settings=settings)
    except ChatInputError as exc:
        st.warning(str(exc))
    else:
        with st.chat_message("user"):
            st.markdown(prompt)
        if not api_key_missing:
            # Un request_id por turno: lo comparten la pasarela, la caché y el registro del turno.
            with (
                structlog.contextvars.bound_contextvars(request_id=new_request_id()),
                st.chat_message("assistant"),
            ):
                text_stream = get_gateway().stream(request.messages, system=request.system)
                st.write_stream(text_stream)
                # write_stream consume el stream entero; sin resultado sería un fallo interno.
                result = text_stream.result or QueryError(
                    error="El stream terminó sin resultado.", error_type="api"
                )
                turn = sum(1 for message in candidate if message["role"] == "user")
                log_chat_turn(result, prompt_version=request.prompt_version, turn=turn)
                if isinstance(result, QueryResult):
                    # El turno solo se guarda si la llamada fue bien: un fallo no lo altera.
                    st.session_state.messages = [
                        *candidate,
                        {"role": "assistant", "content": result.content},
                    ]
                    st.session_state.last_result = result
                    if to_finish_reason(result.stop_reason) == "length":
                        st.warning(
                            "La respuesta se ha cortado al alcanzar el límite de tokens de "
                            "salida: la estimación puede estar incompleta."
                        )
                else:
                    st.error(ERROR_MESSAGES[result.error_type])

# La barra lateral se pinta al final para mostrar las métricas de la llamada recién terminada.
with st.sidebar:
    if st.button("Nueva estimación", use_container_width=True):
        st.session_state.messages = []
        st.session_state.last_result = None
        st.rerun()

    st.header("Última llamada")
    last: QueryResult | None = st.session_state.last_result
    if last is None:
        st.caption("Aún no hay llamadas.")
    else:
        st.markdown(f"**Proveedor:** `{last.provider}`")
        st.markdown(f"**Modelo:** `{last.model}`")
        if last.fallback_used:
            st.caption(
                "Respondió el proveedor de respaldo: el principal falló "
                f"({last.attempts} intentos en total)."
            )
        if last.cache_hit:
            st.caption("Respuesta servida desde la caché: no se ha llamado al proveedor.")
        st.markdown(f"**Motivo de finalización:** `{to_finish_reason(last.stop_reason)}`")
        inputs, outputs = st.columns(2)
        inputs.metric("Tokens de entrada", thousands(last.input_tokens))
        outputs.metric("Tokens de salida", thousands(last.output_tokens))
        latency, cost = st.columns(2)
        latency.metric("Latencia", f"{last.latency_ms / 1000:.1f} s")
        cost.metric("Coste", "n/d" if last.cost_usd is None else f"{last.cost_usd:.4f} USD")

    st.header("Contexto del modelo")
    with st.expander(f"System prompt ({CHAT_PROMPT_VERSION})"):
        st.code(build_system_prompt(settings=settings), language="markdown", wrap_lines=True)
    examples = load_examples(settings.estimation_hourly_rates)
    with st.expander(f"Estimaciones de ejemplo ({len(examples)})"):
        for index, example in enumerate(examples, start=1):
            st.markdown(f"#### Ejemplo {index}")
            st.markdown(render_example(example, settings.estimation_hourly_rates))
