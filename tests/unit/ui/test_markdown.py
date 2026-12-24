"""Markdown que pinta la interfaz: sin imágenes y sin diagramas."""

import re

import pytest

from app.ui.markdown import inert_markdown, neutralize_images, strip_code_languages

IMAGE = "![plano](https://ejemplo.test/p.png?d=atlas)"


def test_inline_image_becomes_text() -> None:
    result = neutralize_images(f"Antes {IMAGE} después")

    # Las dos barras dejan la referencia literal: ni imagen ni enlace con el texto alternativo.
    assert result == "Antes \\!\\[plano](https://ejemplo.test/p.png?d=atlas) después"
    assert "![" not in result


def test_reference_image_becomes_text() -> None:
    text = "![plano][ref]\n\n[ref]: https://ejemplo.test/p.png"

    result = neutralize_images(text)

    assert result == "\\!\\[plano][ref]\n\n[ref]: https://ejemplo.test/p.png"
    assert "![" not in result


def test_every_image_in_a_text_is_neutralized() -> None:
    text = f"| Fase | Horas |\n|---|---|\n| {IMAGE} | ![b](u) |\n\n!![c][] y ![d]"

    result = neutralize_images(text)

    assert "![" not in result
    assert result.count("\\!\\[") == 4
    # El resto del texto no cambia.
    assert result.replace("\\!\\[", "![") == text


@pytest.mark.parametrize(
    "text",
    [
        "",
        "## Estimación: Atlas\n\n| Tarea | Horas |\n|---|---|\n| Diseño | 10 |",
        "¡Atención! [documentación](https://ejemplo.test/docs)",
        "Total: 80 h!\n[1]: https://ejemplo.test",
        "Un enlace [normal](https://ejemplo.test) y un corchete [suelto",
    ],
    ids=["vacio", "tabla", "exclamacion-y-enlace", "salto-entre-ambos", "enlace"],
)
def test_text_without_images_is_left_intact(text: str) -> None:
    assert neutralize_images(text) == text


@pytest.mark.parametrize(
    "text",
    [
        IMAGE,
        f"a {IMAGE} b ![c][d]",
        "\\![ya escapada](u)",
        "\\\\![tras una barra](u)",
        "sin imágenes",
    ],
)
def test_neutralizing_twice_changes_nothing_more(text: str) -> None:
    once = neutralize_images(text)

    assert neutralize_images(once) == once


@pytest.mark.parametrize(
    "text", ["\\![alt](u)", "\\\\![alt](u)", "\\\\\\![alt](u)"], ids=["una", "dos", "tres"]
)
def test_backslashes_before_an_image_do_not_bring_it_back(text: str) -> None:
    # Con un número par de barras delante, el original sí es una imagen; con uno impar, no.
    # En los dos casos el resultado deja el `!` y el `[` sin poder formar una.
    result = neutralize_images(text)

    assert "![" not in result
    assert result.endswith("!\\[alt](u)")


def test_image_split_across_fragments_is_neutralized_in_the_accumulated_text() -> None:
    fragments = ["Mira esto: !", "[plano](https://ejemplo.test/p.png)"]

    # Fragmento a fragmento no se ve: por eso la interfaz neutraliza el texto acumulado.
    assert "![" in "".join(neutralize_images(fragment) for fragment in fragments)
    assert "![" not in neutralize_images("".join(fragments))


# --- Bloques de código sin lenguaje: ningún bloque `mermaid` llega a dibujarse ---

DIAGRAM = 'flowchart TD\n  A@{ img: "https://ejemplo.test/p.png?d=atlas", label: "x" }'
# Una serie de tres o más acentos graves o virgulillas seguida de algo más en su línea.
FENCE_WITH_SOMETHING_AFTER = re.compile(r"(?<![`~])(?:`{3,}|~{3,})(?![`~])[^\n]")


def test_code_block_loses_its_language() -> None:
    result = strip_code_languages(f"Antes\n\n```mermaid\n{DIAGRAM}\n```\n\nDespués")

    # El bloque sigue siendo código, con su contenido, pero ya no dice de qué lenguaje.
    assert result == f"Antes\n\n```\n{DIAGRAM}\n```\n\nDespués"


@pytest.mark.parametrize(
    "opening",
    [
        "```mermaid",
        "~~~mermaid",
        "```Mermaid",
        "```MERMAID",
        "``` mermaid",
        "```\tmermaid",
        "```mermaid título",
        "```mermaid-x",
        "```mermaid{x}",
        "```m&#101;rmaid",
        "```&#109;ermaid",
        "````mermaid",
        "~~~~~ mermaid ```",
        "   ```mermaid",
        "> ```mermaid",
        ">```mermaid",
        "- ```mermaid",
        "* ```mermaid",
        "1. ```mermaid",
        "1) ~~~mermaid",
        "> - ```mermaid",
        "- > 1. ```mermaid",
        "[^nota]: ```mermaid",
        "\\```mermaid",
    ],
)
def test_no_opening_keeps_a_language(opening: str) -> None:
    result = strip_code_languages(f"Texto\n\n{opening}\n{DIAGRAM}\n```\n")

    assert not FENCE_WITH_SOMETHING_AFTER.search(result)
    assert "ermaid" not in result.casefold()
    # Lo que precede al bloque en su línea y el contenido del bloque no cambian.
    fence = re.search(r"`{3,}|~{3,}", opening)
    assert fence is not None
    assert result == f"Texto\n\n{opening[: fence.end()]}\n{DIAGRAM}\n```\n"


@pytest.mark.parametrize("newline", ["\r\n", "\r"], ids=["crlf", "cr"])
def test_other_line_endings_do_not_keep_a_language(newline: str) -> None:
    result = strip_code_languages(newline.join(["Texto", "```mermaid", "flowchart TD", "```"]))

    assert "mermaid" not in result
    assert result.startswith("Texto")


@pytest.mark.parametrize(
    "text",
    [
        "",
        "## Estimación: Atlas\n\n| Fase | Horas |\n|---|---|\n| Diseño | 40 |",
        "Un `código en línea`, otro ``con `acento` dentro`` y ~~texto tachado~~.",
        "```\nprint('hola')\n```",
        "~~~\ncódigo\n~~~",
        "    código sangrado",
        "Coste aproximado: ~ 3.000 EUR ~~ o menos.",
    ],
)
def test_text_without_code_languages_is_left_intact(text: str) -> None:
    assert strip_code_languages(text) == text


def test_inline_code_with_three_backticks_loses_the_rest_of_its_line() -> None:
    # Coste asumido de no distinguir un bloque de un código en línea escrito con tres acentos.
    assert strip_code_languages("Usa ```x``` aquí\nSiguiente línea") == "Usa ```\nSiguiente línea"


def test_stripping_twice_changes_nothing_more() -> None:
    once = strip_code_languages(f"> ```mermaid\n{DIAGRAM}\n> ```\n\n~~~python\nx = 1\n~~~")

    assert strip_code_languages(once) == once


def test_language_split_across_fragments_is_stripped_in_the_accumulated_text() -> None:
    fragments = ["## Estimación\n\n``", "`mer", "maid\nflow", f"chart TD\n{DIAGRAM}\n``", "`\n"]
    text = ""

    for fragment in fragments:
        text += fragment
        painted = strip_code_languages(text)
        assert "mermaid" not in painted
        assert not FENCE_WITH_SOMETHING_AFTER.search(painted)

    assert strip_code_languages(text) == (f"## Estimación\n\n```\nflowchart TD\n{DIAGRAM}\n```\n")


def test_inert_markdown_has_neither_images_nor_code_languages() -> None:
    text = f"{IMAGE}\n\n~~~mermaid\n{DIAGRAM}\n~~~\n\n| ![a](b) |"

    result = inert_markdown(text)

    assert "![" not in result
    assert "mermaid" not in result
    assert not FENCE_WITH_SOMETHING_AFTER.search(result)
    assert result == neutralize_images(strip_code_languages(text))
    assert inert_markdown(result) == result
