"""Markdown que la interfaz pinta sin pedir nada a terceros.

La estimación la escribe el modelo, y con adjuntos parte de lo que lee la ha escrito un
tercero. Si ese texto consigue que el navegador pida un recurso remoto, la URL puede llevarse
datos de la conversación en cuanto se pinta, sin que el usuario haga nada. La interfaz pinta el
Markdown sin HTML y, con `inert_markdown`, sin las dos construcciones que piden recursos por su
cuenta en Streamlit: las imágenes y los diagramas Mermaid, cuyos nodos pueden llevar una
imagen. Los enlaces se conservan: exigen un clic.
"""

import re

_IMAGE_OPENING = "!["
# Con las dos barras, el `!` y el `[` son texto. Con una sola delante del `!` quedaría un
# enlace con el texto alternativo.
_NEUTRALIZED_OPENING = "\\!\\["
# La primera serie de tres o más acentos graves o virgulillas de una línea y lo que la sigue.
# El punto no casa con el salto de línea: el corte nunca pasa de la línea del bloque.
_FENCE_AND_REST_OF_LINE = re.compile(r"(`{3,}|~{3,}).*")


def inert_markdown(markdown: str) -> str:
    """Markdown que se puede pintar sin que pida nada: sin imágenes ni lenguajes de código.

    Es idempotente y se aplica al texto entero, no fragmento a fragmento: en un stream, el
    principio de una imagen o de un bloque puede llegar partido entre dos fragmentos.
    """
    return neutralize_images(strip_code_languages(markdown))


def neutralize_images(markdown: str) -> str:
    """Convierte en texto las imágenes de un Markdown, en línea o por referencia.

    Toda imagen empieza por `![`. El resultado no contiene esa secuencia, así que aplicarla
    otra vez no cambia nada.
    """
    return markdown.replace(_IMAGE_OPENING, _NEUTRALIZED_OPENING)


def strip_code_languages(markdown: str) -> str:
    """Deja sin lenguaje los bloques de código, que se siguen viendo como código.

    Streamlit dibuja como diagrama Mermaid todo bloque cuyo lenguaje sea `mermaid`. En lugar de
    reconocer ese nombre, que admite mayúsculas, entidades y sufijos, o los contenedores que
    pueden preceder a un bloque (citas, listas, notas), se corta cada línea justo después de su
    primera serie de tres o más acentos graves o virgulillas: un bloque empieza siempre por una
    serie así, y su lenguaje es lo que la sigue en esa línea. Los bloques pierden el resaltado,
    y un código en línea escrito con tres acentos pierde lo que le siga en su línea.
    """
    return _FENCE_AND_REST_OF_LINE.sub(r"\1", markdown)
