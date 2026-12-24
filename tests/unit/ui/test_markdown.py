"""Neutralización de las imágenes del Markdown que pinta la interfaz."""

import pytest

from app.ui.markdown import neutralize_images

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
