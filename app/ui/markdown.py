"""Markdown que la interfaz pinta sin cargar recursos de terceros.

La estimación la escribe el modelo, y con adjuntos parte de lo que lee la ha escrito un
tercero. Una imagen cuya URL lleve datos de la conversación los enviaría a su servidor en
cuanto se pintase, sin que el usuario hiciera nada. La interfaz pinta el Markdown sin HTML y,
con esta función, sin imágenes.
"""

_IMAGE_OPENING = "!["
# Con las dos barras, el `!` y el `[` son texto. Con una sola delante del `!` quedaría un
# enlace con el texto alternativo.
_NEUTRALIZED_OPENING = "\\!\\["


def neutralize_images(markdown: str) -> str:
    """Convierte en texto las imágenes de un Markdown, en línea o por referencia.

    Toda imagen empieza por `![`. El resultado no contiene esa secuencia, así que aplicarla
    otra vez no cambia nada. Se aplica al texto entero y no fragmento a fragmento: en un
    stream, el `!` y el `[` pueden llegar en fragmentos distintos.
    """
    return markdown.replace(_IMAGE_OPENING, _NEUTRALIZED_OPENING)
