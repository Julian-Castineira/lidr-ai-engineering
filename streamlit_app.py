"""Interfaz de estimación: `uv run streamlit run streamlit_app.py`.

Una conversación con el estimador sobre un mismo proyecto. Al abrirse crea una sesión en el
servicio (levántalo antes con `uv run uvicorn app.main:app`) y cada envío es un turno de esa
sesión: el mensaje, sus adjuntos (PDF o Word) y los tres parámetros de la estimación, que se
pinta a medida que llega. El panel lateral muestra la memoria del proyecto que mantiene el
servicio y las métricas del último turno.

No importa la pasarela ni los servicios ni necesita API keys: la interfaz es un cliente más de
la API. Streamlit vuelve a ejecutar este script en cada interacción, así que la conversación
vive en `st.session_state` (un `Conversation`) y se pinta siempre desde ahí; de los adjuntos
solo se guarda el nombre. Al recargar la página se pierde ese estado y se empieza otra sesión.

El texto que no escribe la interfaz se pinta sin darle ocasión de hacer nada: el mensaje del
usuario y la memoria, como texto; la estimación, como Markdown sin HTML, sin imágenes y sin
diagramas, porque un recurso remoto se pide solo y su URL puede llevarse datos de la
conversación.
"""

from collections.abc import Iterator, Sequence
from itertools import chain
from typing import cast

import streamlit as st

from app import config
from app.logging_config import new_request_id
from app.schemas.estimation import DetailLevel, OutputFormat, ProjectType
from app.schemas.session import ProjectMetadata
from app.ui.conversation import Conversation
from app.ui.estimation_client import (
    DETAIL_LEVEL_LABELS,
    OUTPUT_FORMAT_LABELS,
    PROJECT_TYPE_LABELS,
    Attachment,
    EstimationClient,
    EstimationFailure,
    EstimationSuccess,
)
from app.ui.markdown import inert_markdown

NEW_CONVERSATION = "Nueva conversación"
ATTACHMENT_TYPES = ["pdf", "docx"]
TRUNCATED_NOTICE = (
    "La respuesta se ha cortado al alcanzar el límite de tokens de salida: la estimación puede "
    "estar incompleta."
)
OUT_OF_SYNC_NOTICE = (
    "El servicio ha registrado un turno que esta conversación no ha recibido entero: lo que ves "
    f"aquí ya no coincide con lo que recuerda el servicio. Empieza otra con «{NEW_CONVERSATION}»."
)
EXPIRED_HINT = (
    f"Pulsa «{NEW_CONVERSATION}» en el panel lateral para empezar otra. El mensaje que has "
    "escrito se conserva en el formulario."
)
# Fallos que el usuario corrige o espera: se muestran como aviso y no como error.
WARNING_KINDS = ("validation", "session_busy")

st.set_page_config(page_title="Estimador de proyectos", page_icon="📋")


@st.cache_resource
def get_client() -> EstimationClient:
    """Un único cliente HTTP por proceso, con la URL y el plazo de la configuración."""
    return EstimationClient.from_settings(config.get_settings())


def start_conversation() -> None:
    """Olvida la conversación: la ejecución siguiente crea otra sesión. Lo escrito en el
    formulario se conserva, para poder reenviarlo si la sesión anterior había caducado."""
    st.session_state.conversation = Conversation()


def thousands(value: int) -> str:
    return f"{value:,}".replace(",", ".")


def with_spinner(fragments: Iterator[str]) -> Iterator[str]:
    """Muestra un spinner hasta el primer fragmento y después deja pintar el resto."""
    with st.spinner("Estimando…"):
        first = next(fragments, None)
    return iter(()) if first is None else chain([first], fragments)


def show_user_message(message: str, attachment_names: Sequence[str]) -> None:
    """Mensaje del usuario, como texto: ni el mensaje ni un nombre de fichero se interpretan."""
    with st.chat_message("user"):
        st.text(message)
        if attachment_names:
            st.text("Adjuntos: " + ", ".join(attachment_names))


def show_failure(failure: EstimationFailure) -> None:
    """Aviso de un fallo. Su texto puede citar el nombre de un adjunto, que elige el usuario:
    se pinta como el resto del Markdown ajeno, y cada error de validación va en su línea."""
    body = inert_markdown(failure.message).replace("\n", "  \n")
    if failure.kind in WARNING_KINDS:
        st.warning(body)
    else:
        st.error(body)
    if failure.kind == "session_expired":
        st.info(EXPIRED_HINT)


def show_memory(memory: ProjectMetadata) -> None:
    """Memoria del proyecto: cada campo con su etiqueta y su valor como texto."""
    if memory.is_empty():
        st.caption("La memoria del proyecto aún no tiene hechos.")
        return
    team = memory.assumed_team_size
    fields = {
        "Nombre": memory.project_name,
        "Equipo": None if team is None else f"{team} persona{'' if team == 1 else 's'}",
        "Tecnologías": "\n".join(memory.mentioned_technologies),
        "Alcance": memory.agreed_scope,
        "Restricciones": "\n".join(memory.explicit_constraints),
        "Opciones descartadas": "\n".join(memory.rejected_options),
    }
    for label, value in fields.items():
        st.caption(label)
        st.text(value or "Sin datos")


def show_field(label: str, value: object) -> None:
    """Dato que devuelve el servicio, como código en línea. Pasa por el mismo filtro que el resto
    del Markdown ajeno: un valor no puede cerrar su código y cargar una imagen."""
    st.markdown(inert_markdown(f"**{label}:** `{value}`"))


def show_metrics(conversation: Conversation) -> None:
    """Métricas del último turno, o por qué no las hay."""
    last = conversation.last
    if not isinstance(last, EstimationSuccess):
        if conversation.turns or last is not None:
            st.caption("El último envío no se ha completado: no hay métricas que mostrar.")
        else:
            st.caption("Aún no hay estimaciones.")
        return
    response = last.response
    st.markdown(f"**Turno:** {response.turn}")
    show_field("Proveedor", response.provider)
    show_field("Modelo", response.model)
    if response.fallback_used:
        st.caption("Respondió el proveedor de respaldo: el principal falló.")
    if response.cache_hit:
        st.caption("Respuesta servida desde la caché: no se ha llamado al proveedor.")
    show_field("Versión del prompt", response.prompt_version)
    show_field("Motivo de finalización", response.finish_reason)
    inputs, outputs = st.columns(2)
    inputs.metric("Tokens de entrada", thousands(response.usage.input_tokens))
    outputs.metric("Tokens de salida", thousands(response.usage.output_tokens))
    latency, cost = st.columns(2)
    latency.metric("Latencia", f"{response.latency_ms / 1000:.1f} s")
    cost.metric("Coste", "n/d" if response.cost_usd is None else f"{response.cost_usd:.4f} USD")
    show_field("Request ID", last.request_id)
    st.caption("Búscalo en los registros del servicio para seguir la petición.")


if "conversation" not in st.session_state:
    st.session_state.conversation = Conversation()
if "form_generation" not in st.session_state:
    st.session_state.form_generation = 0
conversation = cast(Conversation, st.session_state.conversation)
generation = cast(int, st.session_state.form_generation)
client = get_client()

# Sin sesión (al abrir, tras «Nueva conversación» o si el servicio no respondía) se crea una.
session_failure: EstimationFailure | None = None
if conversation.session_id is None:
    created = client.create_session()
    if isinstance(created, EstimationFailure):
        session_failure = created
    else:
        conversation.open(created)

# Un envío que no terminó con su evento final (falló, o Streamlit detuvo el script a mitad)
# puede haber dejado un turno guardado en el servicio: se le pregunta antes de seguir.
if conversation.pending and conversation.session_id is not None:
    conversation.resync(client.session_state(conversation.session_id))

st.title("Estimador de proyectos")
st.caption(
    "Pega la transcripción de una reunión con un cliente y recibe la estimación. Después puedes "
    "afinarla en la misma conversación: cambia el equipo, el alcance o el formato, o adjunta "
    "documentos."
)

for turn in conversation.turns:
    show_user_message(turn.message, turn.attachment_names)
    with st.chat_message("assistant"):
        st.markdown(inert_markdown(turn.result.response.estimation))
        if turn.result.response.finish_reason == "length":
            st.warning(TRUNCATED_NOTICE)

live = st.empty()  # aquí se pinta el turno en curso, encima del formulario
notices = st.container()

with st.form("turn_form"):
    # Las claves del mensaje y de los adjuntos cambian tras cada turno completado, y con ellas
    # se vacían los dos controles; los selectores conservan su valor entre turnos.
    message = st.text_area(
        "Mensaje",
        height=180,
        key=f"message_{generation}",
        placeholder=(
            "En el primer mensaje, la transcripción de la reunión. En los siguientes, lo que "
            "quieras cambiar o añadir."
        ),
    )
    uploads = st.file_uploader(
        "Adjuntos (PDF o Word)",
        type=ATTACHMENT_TYPES,
        accept_multiple_files=True,
        key=f"attachments_{generation}",
    )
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
    submitted = st.form_submit_button("Enviar", type="primary")

empty_message = False
if submitted and conversation.session_id is not None:
    if not message.strip():
        empty_message = True
    elif project_type is not None and detail_level is not None and output_format is not None:
        # Sin validar aquí tamaños ni tipos: el servicio es la fuente de las reglas.
        attachments = [Attachment(upload.name, upload.getvalue()) for upload in uploads]
        names = tuple(attachment.filename for attachment in attachments)
        conversation.begin_send()
        stream = client.stream_turn(
            conversation.session_id,
            transcript=message,
            project_type=project_type,
            detail_level=detail_level,
            output_format=output_format,
            attachments=attachments,
            request_id=new_request_id(),
        )
        with live.container():
            show_user_message(message, names)
            with st.chat_message("assistant"):
                slot = st.empty()
                text = ""
                for fragment in with_spinner(iter(stream)):
                    # Se repinta el texto acumulado: una imagen o el principio de un bloque
                    # pueden llegar partidos entre dos fragmentos.
                    text += fragment
                    slot.markdown(inert_markdown(text))
        outcome = stream.outcome or EstimationFailure(
            kind="unexpected", message="El servicio no ha devuelto ninguna estimación."
        )
        if isinstance(outcome, EstimationSuccess):
            conversation.complete(message, names, outcome)
            st.session_state.form_generation = generation + 1
        else:
            conversation.fail(outcome)
        # La conversación se pinta siempre desde el estado: se relanza el script.
        st.rerun()

with notices:
    if conversation.out_of_sync:
        st.warning(OUT_OF_SYNC_NOTICE)
    if session_failure is not None:
        show_failure(session_failure)
    elif isinstance(conversation.last, EstimationFailure):
        show_failure(conversation.last)
    if empty_message:
        st.warning("Escribe el mensaje antes de enviar.")

# La barra lateral se pinta al final para reflejar el turno recién terminado.
with st.sidebar:
    st.header("Conversación")
    if conversation.session_id is None:
        st.caption("Sin sesión: el servicio no responde.")
    else:
        # El identificador es la credencial de la sesión: solo se muestra su principio.
        st.caption(f"Sesión `{conversation.session_id[:8]}`")
    st.button(NEW_CONVERSATION, on_click=start_conversation)
    st.header("Memoria del proyecto")
    show_memory(conversation.memory)
    st.header("Última estimación")
    show_metrics(conversation)
