# Design

## Context

Motivación y alcance: ver `proposal.md`. Requisitos: ver las specs delta de `estimation-sessions` y `estimation-form`.

Estado actual que condiciona el diseño:

- **Turno sin streaming** (`app/routers/sessions.py`, `app/services/session_service.py`). El endpoint reserva la sesión en su cuerpo (`try_begin_turn()` / `end_turn()`, que no es idempotente) y llama a `run_turn`, que hace todo seguido: compone el prompt, consulta la estimación, extrae la memoria (una consulta, o dos con adjuntos) y guarda en un único punto.
- **Streaming sin sesión** (`app/routers/estimations.py`, `app/services/estimation_service.py`). El endpoint es un generador síncrono que FastAPI itera en el threadpool. `LLMGateway.stream` es síncrono; `EstimationStream` registra `estimation_completed`, `estimation_failed` o, si se deja de consumir, `estimation_cancelled`. La dependencia `stream_closer` cierra el generador al terminar la petición, porque FastAPI lo abandona sin cerrarlo cuando el cliente corta.
- **Extracción de la memoria**: asíncrona (`extract_update` usa `LLMGateway.acomplete`).
- **Interfaz** (`streamlit_app.py`, `app/ui/estimation_client.py`): un formulario que llama a `POST /api/v1/estimate/stream`, pinta con `st.write_stream` y guarda el último resultado en `st.session_state`. No importa `app.services`.
- **Validación del turno**: `validated_turn` es una dependencia, así que la extracción de los adjuntos y todos sus 422 ocurren antes de entrar en el endpoint. Sirve tal cual para el streaming.
- **Registro**: el middleware vincula `request_id` y, a partir de la ruta `/sessions/<id>`, el campo `session`. La ruta nueva cumple el patrón sin tocar nada.

Restricciones: un solo worker (sesiones en la memoria del proceso); LiteLLM solo en `llm_gateway.py`; la interfaz no importa `app.services`; ningún prompt entregado se edita; el presupuesto de contexto no cambia porque no cambia ningún prompt.

## Goals / Non-Goals

**Goals:**

- Que el turno en streaming sea el mismo turno: mismas consultas, misma clave de caché, mismo único punto de guardado y la misma respuesta final.
- Que un corte del cliente deje la sesión en un estado definido y libre, sin depender del recolector de basura.
- Que la interfaz no pueda quedar desfasada del servicio sin avisar.
- Que lo que escribe el modelo, que ahora puede venir influido por documentos de terceros, no cargue recursos externos en el navegador.

**Non-Goals:**

- Un `stream` asíncrono en la pasarela.
- Un evento intermedio que separe el fin de la estimación de la actualización de la memoria.
- Paralelizar las dos extracciones de un turno con adjuntos.
- Persistir la conversación de la interfaz o recuperarla tras recargar la página.

## Decisions

### 1. El endpoint es un generador asíncrono que itera el stream síncrono en el threadpool

El turno en streaming necesita las dos cosas: iterar un stream síncrono (la pasarela) y esperar corrutinas (la extracción de la memoria). El endpoint será `async def` con `yield`: recorre los fragmentos con `starlette.concurrency.iterate_in_threadpool`, que es lo que el propio framework usa para los generadores síncronos, y después espera la fase final con `await`.

Alternativas descartadas:

- Generador síncrono, como el endpoint sin sesión, y `anyio.from_thread.run` para la extracción: mezcla dos sentidos de puente entre hilo y bucle en la misma función, y la cancelación de una corrutina lanzada desde un hilo es más difícil de razonar y de probar que un `await`.
- Añadir un `astream` a la pasarela: duplica la lógica de caché, reintentos y respaldo del stream en el módulo más delicado del servicio, para un solo consumidor.
- Bloquear el bucle iterando el stream síncrono en el endpoint asíncrono: detiene todas las peticiones del worker durante la estimación.

Comprobado antes de proponerlo, con un experimento aislado fuera del repositorio (FastAPI 0.165.0, Starlette 1.10.0), en las dos formas en que Starlette detecta el corte (cancelación de la tarea con ASGI anterior a 2.4 y `OSError` en `send` desde 2.4): el generador síncrono se cierra, la fase final no se ejecuta si el corte llega durante los fragmentos, y las variables de contexto de la petición se ven en el hilo que itera.

### 2. El turno se parte en fases y el streaming reutiliza la de guardado

`session_service.py` pasa a tener tres piezas, y `run_turn` las encadena sin cambiar su comportamiento:

- **preparar**: estado de la sesión, system prompt con la memoria vigente y lista de mensajes;
- **consultar**: `query_estimation` (sin streaming) o un `EstimationStream` (con streaming). `estimation_service.py` gana la función gemela de `query_estimation` para el stream, que también usará `stream_estimate`;
- **completar**: memoria (`_updated_memory`), guardado en el único punto y `session_turn_completed`.

El turno en streaming es un objeto con los fragmentos y una corrutina de cierre, que devuelve lo mismo que `run_turn`: `TurnOutcome` o `QueryError`. El router traduce el primero a `done` con `_turn_response`, la función del turno sin streaming, y el segundo a `error`.

Alternativa descartada: una segunda función que repita `run_turn` con un stream en medio. Dos copias del guardado y de la política de memoria acabarían divergiendo, y la política de los adjuntos (decisión 16 del cambio anterior) es de seguridad.

### 3. La reserva del turno es una dependencia con `yield`, compartida por los dos endpoints

El 409 tiene que salir antes de abrir el stream, y en un endpoint generador el cuerpo se ejecuta cuando la respuesta 200 ya ha empezado. La reserva pasa a una dependencia que depende de `current_session` y de `validated_turn`: así conserva el orden actual (413, 400, 404, 422 y, al final, 409) y su salida libera la sesión pase lo que pase, también si el cliente corta.

La dependencia entrega una reserva que se libera una sola vez (`end_turn()` no es idempotente). Los dos endpoints la liberan de forma explícita en cuanto el turno termina, y la salida de la dependencia queda como red: libera solo si nadie lo ha hecho.

La reserva entrega también el turno validado, y los endpoints lo toman de ella en lugar de declarar `validated_turn` por su cuenta. Visto al implementar: con esa dependencia dos veces en el árbol, FastAPI repite en el 422 los errores de los campos del formulario, porque una dependencia que termina con errores de validación no se cachea y se resuelve otra vez.

Por qué liberar antes de `done` y antes de responder: FastAPI ejecuta la salida de una dependencia con `yield` después de enviar la respuesta. Un cliente que encadenase otro turno nada más recibir `done` podría encontrarse un 409 espurio.

Alternativas descartadas:

- Reservar en el cuerpo del endpoint en streaming: el 409 llegaría como un evento dentro de una respuesta 200.
- Dejar la liberación solo a la salida de la dependencia: el 409 espurio anterior.
- `Depends(..., scope="function")`: libera antes de enviar la respuesta, es decir, antes de que el stream empiece.
- Una reserva distinta en cada endpoint: dos implementaciones de la misma regla.

### 4. Qué se guarda cuando el cliente corta

Regla: **el turno se guarda si y solo si la estimación ha terminado.**

- Corte durante los fragmentos: no se guarda nada, no se consulta la extracción y la estimación parcial no entra en la caché (ya es así en la pasarela).
- Corte después del último fragmento: la fase de completar se ejecuta entera, protegida de la cancelación con `anyio.CancelScope(shield=True)`, y el turno queda guardado.

Por qué: es lo que ya hace el turno sin streaming, cuyo endpoint no se cancela si el cliente se va, y coincide con lo que el cliente ha recibido, que es toda la estimación. Sin la protección, el resultado dependería del servidor: con ASGI 2.4 el corte solo se detecta al enviar, y el turno se guardaría; con la detección por cancelación, no. La fase protegida está acotada por los plazos y reintentos de la pasarela.

No se emite ningún evento dentro del ámbito protegido: `done` se emite después.

Alternativas descartadas:

- Cancelar siempre: el turno se perdería aunque el cliente tenga la estimación completa, y el comportamiento dependería del servidor ASGI.
- Guardar también la estimación parcial: el historial contendría una respuesta que nadie ha visto entera, y los turnos siguientes se construirían sobre ella.

### 5. Orden de cierre: primero el stream del proveedor, después la sesión

El endpoint reutiliza `stream_closer`. La reserva se declara antes que el cierre, así que, al salir en orden inverso, la llamada al proveedor se abandona antes de que la sesión quede libre. Un turno nuevo no puede empezar mientras el anterior sigue consumiendo al proveedor. El experimento confirma ese orden.

Cuándo se atiende el corte: cada fragmento se lee en un hilo del threadpool, y un hilo no se puede interrumpir. La cancelación espera a que esa lectura vuelva, es decir, a que el proveedor entregue el siguiente fragmento o venza su plazo (`LLM_TIMEOUT_S`, 60 s por defecto). Lo normal son milisegundos, lo que separa dos fragmentos. Hasta entonces la sesión sigue reservada, y un reenvío inmediato recibe 409: la interfaz lo presenta como sesión ocupada y el usuario reintenta. Es el mismo retraso que ya tiene el endpoint sin sesión al abandonar la llamada; aquí se nota además en la reserva.

Alternativa descartada: abandonar el hilo al cancelar (`abandon_on_cancel`). El generador de la pasarela seguiría ejecutándose en ese hilo mientras `stream_closer` intenta cerrarlo desde otro, y la sesión quedaría libre con la llamada anterior todavía abierta, que es lo que esta decisión evita.

Alternativa descartada: cerrar el stream en un `finally` del generador. No se ejecuta cuando FastAPI abandona el generador sin cerrarlo, que es el motivo por el que existe `stream_closer`.

### 6. Errores: HTTP antes del stream, evento `error` después, y un único evento final

- Todo lo que hoy es una dependencia sigue respondiendo con su código HTTP, sin abrir el stream.
- Un fallo o una negativa del LLM, antes o después del primer fragmento, termina con un evento `error` (`ErrorDetail`), como en el endpoint sin sesión. La sesión no se toca.
- `done` lleva `SessionEstimationResponse`, el cuerpo del turno sin streaming.

Alternativa descartada: emitir un evento al terminar la estimación y otro, más tarde, con la memoria. La interfaz podría dar la respuesta por terminada entre 1 y 3 s antes, pero habría dos estados finales posibles, y un cliente que cortase entre ambos se quedaría con un turno sin saber si se guardó. Los `delta` ya entregan el texto; la interfaz indica debajo que la memoria se actualiza al terminar.

### 7. Caché y contexto

Nada nuevo: el stream de la pasarela ya consulta la caché con la misma clave que `acomplete` y la reproduce por fragmentos, así que un turno pedido por un endpoint sirve al otro. El prompt es el mismo, de modo que el presupuesto de contexto y su test no cambian.

### 8. Cliente de la interfaz: una sola clase, con las sesiones

`EstimationClient` gana tres operaciones y pierde `stream_estimate`, que deja de tener quien lo use:

| Operación | Llamada | Resultado |
|---|---|---|
| crear sesión | `POST /api/v1/sessions` | `SessionStateResponse` o un fallo |
| leer estado | `GET /api/v1/sessions/{id}` | `SessionStateResponse` o un fallo |
| enviar turno | `POST /api/v1/sessions/{id}/estimate/stream`, multipart | fragmentos y, al agotarse, `SessionEstimationResponse` o un fallo |

- El envío reutiliza `_events`, el plazo total medido por el cliente y la traducción de errores.
- Tipos de fallo nuevos: `session_expired` (404), `session_busy` (409) y `too_large` (413). Los dos primeros muestran el mensaje del servicio; el 413, uno propio, porque su cuerpo no forma parte del contrato.
- Adjunto rechazado: el servicio señala el fichero por su posición, para no devolver su nombre. El cliente, que sí conoce los nombres que ha enviado, antepone el del fichero al mensaje.
- El tipo MIME de cada parte se deduce de la extensión; el servicio no lo usa (decide por firma y extensión).

Alternativas descartadas:

- Una clase aparte para las sesiones: duplicaría la conexión, el plazo y la traducción de errores.
- Mantener `stream_estimate` «por si acaso»: código sin uso y con tests que no protegen nada. El endpoint sin sesión conserva los suyos.

### 9. Interfaz: estado, disposición y reinicio del formulario

Estado en `st.session_state`: la sesión, los turnos completados (mensaje, nombres de los adjuntos y respuesta), la memoria, el último resultado, el último número de turno conocido del servicio, si hay un envío pendiente, si la conversación está desfasada y una generación del formulario. Todo salvo la generación vive en un objeto `Conversation` de `app/ui/conversation.py`, con sus transiciones (abrir, enviar, completar, fallar y resincronizar) como métodos: el script solo pinta, y las transiciones se prueban sin Streamlit. La generación va aparte porque sobrevive a «Nueva conversación», que sustituye el objeto y conserva lo escrito en el formulario.

Disposición, en el orden del script: título; conversación con `st.chat_message`; un contenedor vacío donde se pinta el turno en curso; un contenedor para los avisos; el formulario; y, al final, el panel lateral, para que refleje el turno recién terminado.

- **Sesión**: se crea si no hay ninguna en el estado, que es lo que ocurre al abrir. Si falla, se muestra el aviso y la siguiente ejecución lo vuelve a intentar. «Nueva conversación» borra el estado y crea otra.
- **Reinicio del formulario**: las claves del área de texto y del control de adjuntos incluyen la generación, que aumenta tras un turno completado. Los selectores tienen clave fija.
- **Tras cada envío**: se guarda el resultado y se relanza el script, de modo que la conversación se pinta siempre desde el estado.

Alternativas descartadas:

- `st.form(clear_on_submit=True)`: vacía también los selectores, y vacía el mensaje y los adjuntos cuando el servicio rechaza el envío, justo cuando hay que reenviarlos.
- `st.chat_input` con ficheros: no admite los tres selectores por turno, que forman parte del contrato del turno.
- Mantener dos páginas, la del formulario antiguo y la conversación: un primer turno ya es una estimación suelta.

### 10. Presentación segura del texto

- **Estimación**: Markdown sin HTML, como hoy, y además sin imágenes. Una función pura en `app/ui/markdown.py` antepone una barra al `!` y otra al `[` de cada `![`, con lo que la referencia deja de ser una imagen y se ve como texto. Cubre también las imágenes por referencia. Hacen falta las dos barras: con una sola delante del `!`, lo que queda es un `!` seguido de un enlace con el texto alternativo, no texto.
- **Diagramas**: el Markdown de Streamlit 1.67 dibuja como diagrama Mermaid todo bloque de código cuyo lenguaje sea `mermaid`, y Mermaid pide la imagen de un nodo en cuanto lo dibuja (comprobado en el paquete instalado). Es otra salida sin clic, y no empieza por `![`. La misma función deja sin lenguaje todos los bloques de código: corta cada línea justo después de su primera serie de tres o más acentos graves o virgulillas. Así no depende de reconocer `mermaid` (el lenguaje admite mayúsculas, entidades y sufijos) ni los contenedores que pueden preceder a un bloque (citas, listas, notas al pie). Coste: los bloques de código pierden el resaltado, y un código en línea escrito con tres acentos pierde lo que le siga en su línea.
- **Pintado progresivo**: en lugar de `st.write_stream`, un contenedor que se repinta con el texto acumulado ya neutralizado. Neutralizar fragmento a fragmento fallaría cuando `!` y `[` llegan en fragmentos distintos.
- **Mensaje del usuario y valores de la memoria**: como texto, con `st.text`.
- **Avisos y métricas**: el texto de un aviso puede citar el nombre de un adjunto rechazado, que elige el usuario, y el panel de métricas muestra datos que devuelve el servicio (proveedor, modelo, versión del prompt, motivo de finalización e identificador de la petición). Van como Markdown sin HTML y pasan por la misma función: no cargan imágenes ni dibujan diagramas, aunque sí interpretan el resto del formato (una negrita en el nombre de un fichero, por ejemplo).
- **Contenido de los adjuntos**: del estado de la interfaz solo forman parte los nombres.

Por qué ahora: con adjuntos, un tercero puede escribir parte de lo que lee el modelo. Una imagen cuya URL lleve datos de la conversación los envía a ese tercero en cuanto se pinta, sin que el usuario haga nada.

Supuesto por comprobar en la verificación manual: que Streamlit 1.67 carga las imágenes remotas del Markdown y las de un diagrama Mermaid. Si no las cargara, la neutralización sería inocua.

Alternativas descartadas:

- Mostrar la estimación como texto plano: se pierden las tablas y los títulos, que son su formato.
- Reconocer solo el lenguaje `mermaid` con una expresión regular: una lista negra sobre un texto que el analizador de Markdown lee de más formas de las que la expresión prevé.
- Neutralizar también los enlaces: un enlace exige un clic del usuario, y las estimaciones pueden citar documentación. Queda como riesgo anotado.
- Filtrar las imágenes en el servicio: el servicio entrega texto, y el riesgo es de quien lo pinta; otros clientes de la API pueden querer otra política.

### 11. Resincronización tras un envío incompleto

La decisión 4 deja un caso en el que el servicio guarda un turno y la interfaz no recibe `done`: plazo de la interfaz agotado durante la memoria, conexión caída o un envío interrumpido porque el usuario interactúa y Streamlit relanza el script.

- Antes de enviar, la interfaz marca el envío como pendiente; lo desmarca al procesar su resultado.
- Si un envío no termina con `done`, o si al empezar una ejecución hay uno pendiente, consulta el estado de la sesión, que no llama al LLM.
- Si `turn_count` es mayor que el último conocido, muestra un aviso fijo de que la conversación ya no coincide con la del servicio, recomienda «Nueva conversación» y actualiza la memoria mostrada. Si la consulta falla, se muestra solo el error del envío.
- La consulta puede llegar antes de que el servicio guarde el turno: tras un corte, la fase de completar sigue hasta el final (decisión 4), y el turno pendiente puede ser el de otra pestaña (409). Por eso la interfaz compara además el número de turno de cada evento final con el último conocido: si se salta alguno, muestra el mismo aviso.

Alternativas descartadas:

- No hacer nada: el usuario seguiría una conversación en la que el modelo recuerda un turno que él no ha visto.
- Devolver el historial en el estado de la sesión, para recuperar el turno perdido: el estado no devuelve contenido por diseño, porque el identificador es la única credencial.

### 12. Registro

Sin eventos nuevos. Un turno en streaming emite los del turno sin streaming, con `streaming` verdadero en el de estimación, más `estimation_cancelled` si se corta. Todos llevan `request_id` y `session`, también los que se emiten desde el hilo que itera y al cerrar tras un corte. La interfaz no registra contenido.

### 13. Sin variables nuevas

`ESTIMATION_API_TIMEOUT_S` (180 s) sigue siendo el plazo total de un envío y cubre la subida, la extracción de los adjuntos (10 s como máximo), la estimación y la memoria. La interfaz no valida tamaños ni tipos: el servicio es la fuente de las reglas, y el filtro de extensiones del control de adjuntos es solo una ayuda.

El plazo no es un corte exacto. El cliente lo comprueba cada vez que recibe una línea del stream, y el comentario de `ping` que el servicio envía cada 15 s cuenta como línea; antes de la primera, mientras sube el formulario y espera la cabecera, rigen los timeouts por operación de httpx, con el mismo valor. Puede excederse, por tanto, en lo que tarde en llegar la línea siguiente.

### 14. Tests

- **Endpoint**: con el cliente de `tests/session_api.py` y `FakeLiteLLM`. Los cortes, con el arnés ASGI de `test_estimate_stream_endpoint.py` (`http.disconnect` tras el primer `delta`, y durante la extracción con una llamada retenida).
- **Cliente**: `httpx.MockTransport`, como hoy; el cuerpo multipart se comprueba decodificándolo.
- **Interfaz**: `AppTest`, que en la versión instalada admite `file_uploader` con varios ficheros y `chat_message` (comprobado).
- **Documentos de prueba**: generados en memoria con `tests/documents.py`.

### Contrato de las consultas al LLM de un turno en streaming

| | Estimación | Extracción de memoria |
|---|---|---|
| Entrada | La del turno sin streaming: system prompt de `estimation/v4` con la memoria vigente, historial y mensaje nuevo | La del turno sin streaming: una consulta para el mensaje y, con adjuntos, otra para lo que aportan |
| Salida | Fragmentos de Markdown; al terminar, el texto completo y sus métricas | JSON de `MemoryUpdate`, validado y fusionado por código |
| Modelo y parámetros | Sin cambios | Sin cambios |
| Reintentos y respaldo | Política de la pasarela, hasta el primer fragmento | Política de la pasarela |
| Caché | Sí, con la clave del turno sin streaming; un corte no guarda nada | Sí |
| Si falla | Evento `error`; la sesión no cambia | `done` igualmente; la memoria no incorpora los hechos de esa consulta |
| Si el cliente corta | Se abandona la llamada; no se guarda el turno | Termina, y el turno se guarda |
| Registro por llamada | `prompt_rendered`, `llm_call_*`, y `estimation_completed`, `estimation_failed` o `estimation_cancelled` | `prompt_rendered`, `llm_call_*`, y `session_memory_extracted` o `session_memory_extraction_failed` |

## Risks / Trade-offs

- [La interfaz queda desfasada del servicio] → Resincronización de la decisión 11 y aviso fijo. No recupera el texto del turno perdido.
- [Espera sin texto nuevo entre el último fragmento y `done`, de 1 a 3 s] → La interfaz lo indica bajo la respuesta en curso. Paralelizar las extracciones la reduciría; queda fuera.
- [Con ASGI 2.4, un corte hace que la aplicación lance `ClientDisconnect`, que el servidor podría registrar como error] → Ya ocurre en el endpoint sin sesión. Se observa en la verificación manual con uvicorn y, si ensucia el registro, se anota como mejora aparte.
- [Un enlace del Markdown puede llevar a una URL de un tercero] → Requiere un clic. Solo se neutralizan las imágenes.
- [La barra añadida ante `![` se ve dentro de un bloque de código] → Efecto solo visual, en un caso raro en una estimación.
- [Las sesiones abandonadas con «Nueva conversación» siguen ocupando memoria] → Caducan por inactividad, y el máximo de sesiones descarta las más antiguas.
- [Una recarga de la página empieza otra conversación] → Documentado. Persistirla exige guardar contenido fuera del proceso.
- [El turno partido en fases toca código entregado y con política de seguridad] → `run_turn` conserva su firma y sus tests, que deben pasar sin cambios antes de añadir el streaming.

## Migration Plan

1. Refactor del turno en fases, con los tests actuales en verde y sin tocarlos.
2. Reserva compartida y endpoint en streaming.
3. Cliente e interfaz.
4. Verificación con el servicio y la interfaz levantados.

Rollback: el endpoint es aditivo, y la interfaz se revierte con `streamlit_app.py` y `app/ui/`. No hay datos persistidos.

## Open Questions

- ¿Se muestra el tiempo hasta el primer fragmento entre las métricas del panel? No está en el contrato de `done`; se mediría en la interfaz. No cambia las specs ni las tareas: por defecto, no.
