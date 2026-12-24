"""Loader de plantillas: versiones, errores, espacios, valores literales y evento de render.

Usa plantillas mínimas en un directorio temporal: el comportamiento del loader no depende del
contenido de las plantillas reales, que se prueban en `test_estimation_v3.py`.
"""

import hashlib
import re
from pathlib import Path
from typing import Any

import jinja2
import pytest
from structlog.testing import capture_logs

from app.prompts.loader import PromptLoader, UnknownPromptVersionError

SYSTEM = "Sistema {{ name }}.\n{% include 'demo/' ~ version ~ '/examples.j2' %}"
USER = "<dato>\n{{ text }}\n</dato>"
EXAMPLES = "Ejemplos de {{ name }}."


def write_version(
    root: Path,
    version: str,
    *,
    system: str = SYSTEM,
    user: str = USER,
    examples: str | None = EXAMPLES,
    use_case: str = "demo",
) -> None:
    folder = root / use_case / version
    folder.mkdir(parents=True)
    (folder / "system.j2").write_text(system, encoding="utf-8")
    (folder / "user.j2").write_text(user, encoding="utf-8")
    if examples is not None:
        (folder / "examples.j2").write_text(examples, encoding="utf-8")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    prompts = tmp_path / "prompts"
    for version in ("v1", "v2", "v10"):
        write_version(prompts, version)
    return prompts


def context(**overrides: Any) -> dict[str, Any]:
    return {"name": "demo", "text": "hola", "version": "v1", **overrides}


def test_versions_are_discovered_in_numeric_order(root: Path) -> None:
    assert PromptLoader(root).available_versions("demo") == ("v1", "v2", "v10")


def test_incomplete_and_misnamed_folders_are_ignored(root: Path) -> None:
    write_version(root, "v9", examples=None)
    write_version(root, "v0")
    write_version(root, "v03")
    write_version(root, "draft")
    (root / "demo" / "v11").write_text("no soy una carpeta", encoding="utf-8")

    assert PromptLoader(root).available_versions("demo") == ("v1", "v2", "v10")


def test_unknown_use_case_has_no_versions(root: Path) -> None:
    assert PromptLoader(root).available_versions("otro") == ()


def test_render_returns_system_and_user(root: Path) -> None:
    system, user = PromptLoader(root).render("demo", "v1", context())

    assert system == "Sistema demo.\nEjemplos de demo."
    assert user == "<dato>\nhola\n</dato>"


def test_each_version_uses_its_own_templates(root: Path) -> None:
    write_version(root, "v4", system="Versión cuatro {{ name }}.")

    system, _ = PromptLoader(root).render("demo", "v4", context())

    assert system == "Versión cuatro demo."


@pytest.mark.parametrize("version", ["v99", "", "V1", "v1 ", "../../config", "v1/../v2", "v1\\x"])
def test_unknown_version_lists_available(root: Path, version: str) -> None:
    with pytest.raises(UnknownPromptVersionError) as excinfo:
        PromptLoader(root).render("demo", version, context())

    assert excinfo.value.available == ("v1", "v2", "v10")
    assert "v1, v2, v10" in str(excinfo.value)


def test_traversal_never_reads_a_file(
    tmp_path: Path, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_version(tmp_path, "secret", use_case="fuera")
    reads: list[str] = []
    original = jinja2.FileSystemLoader.get_source

    def spy(self: jinja2.FileSystemLoader, env: jinja2.Environment, name: str) -> Any:
        reads.append(name)
        return original(self, env, name)

    monkeypatch.setattr(jinja2.FileSystemLoader, "get_source", spy)

    with pytest.raises(UnknownPromptVersionError):
        PromptLoader(root).render("demo", "../../fuera/secret", context())

    assert reads == []


def test_missing_variable_names_it(root: Path) -> None:
    write_version(root, "v5", system="Tono {{ tone }}.")

    with pytest.raises(jinja2.UndefinedError, match="tone"):
        PromptLoader(root).render("demo", "v5", context())


def test_missing_variable_in_a_condition_also_fails(root: Path) -> None:
    write_version(root, "v5", system="{% if formal %}Usted{% endif %}")

    with pytest.raises(jinja2.UndefinedError, match="formal"):
        PromptLoader(root).render("demo", "v5", context())


def test_false_block_leaves_no_blank_lines(root: Path) -> None:
    template = (
        "Uno\n{% if flag %}\nDos\n{% endif %}\n"
        "Tres\n    {% if flag %}\n    Cuatro\n    {% endif %}\nCinco"
    )
    write_version(root, "v5", system=template)

    hidden, _ = PromptLoader(root).render("demo", "v5", context(flag=False))
    shown, _ = PromptLoader(root).render("demo", "v5", context(flag=True))

    assert hidden == "Uno\nTres\nCinco"
    assert shown == "Uno\nDos\nTres\n    Cuatro\nCinco"


def test_values_are_inserted_literally(root: Path) -> None:
    text = 'a < b & "c" > \'d\' {{ name }} {% include "x" %} {# nota #}'

    _, user = PromptLoader(root).render("demo", "v1", context(text=text))

    assert user == f"<dato>\n{text}\n</dato>"


def test_render_is_deterministic(root: Path) -> None:
    loader = PromptLoader(root)

    first = loader.render("demo", "v2", context(version="v2"))
    second = PromptLoader(root).render("demo", "v2", context(version="v2"))

    assert first == second


def test_render_event_has_hash_and_no_content(root: Path) -> None:
    secret = "Texto privado del usuario"
    with capture_logs() as events:
        system, _ = PromptLoader(root).render("demo", "v1", context(text=secret))

    rendered = [event for event in events if event["event"] == "prompt_rendered"]
    assert len(rendered) == 1
    event = rendered[0]
    assert event["template"] == "demo"
    assert event["prompt_version"] == "v1"
    assert event["system_sha256"] == hashlib.sha256(system.encode("utf-8")).hexdigest()
    assert re.fullmatch(r"[0-9a-f]{64}", event["system_sha256"])
    assert event["log_level"] == "info"
    assert secret not in repr(event)
    user_hash = hashlib.sha256(f"<dato>\n{secret}\n</dato>".encode()).hexdigest()
    assert user_hash not in repr(event)


def test_hash_depends_only_on_the_system_prompt(root: Path) -> None:
    loader = PromptLoader(root)
    with capture_logs() as events:
        loader.render("demo", "v1", context(text="una transcripción"))
        loader.render("demo", "v1", context(text="otra transcripción"))
        loader.render("demo", "v1", context(name="otro sistema"))

    hashes = [event["system_sha256"] for event in events if event["event"] == "prompt_rendered"]
    assert hashes[0] == hashes[1]
    assert hashes[2] != hashes[0]


# --- Huella con otro contexto y variables de una plantilla ----------------------------------


def test_fingerprint_context_sets_the_hash_and_not_the_prompt(root: Path) -> None:
    private = "Ana Pérez"
    with capture_logs() as events:
        system, user = PromptLoader(root).render(
            "demo", "v1", context(name=private), fingerprint_context=context(name="nadie")
        )

    assert system == f"Sistema {private}.\nEjemplos de {private}."
    assert user == "<dato>\nhola\n</dato>"
    event = next(event for event in events if event["event"] == "prompt_rendered")
    expected = hashlib.sha256(b"Sistema nadie.\nEjemplos de nadie.").hexdigest()
    assert event["system_sha256"] == expected
    assert event["system_sha256"] != hashlib.sha256(system.encode("utf-8")).hexdigest()
    assert private not in repr(event)


def test_without_fingerprint_context_the_hash_is_the_one_of_the_system(root: Path) -> None:
    with capture_logs() as events:
        system, _ = PromptLoader(root).render("demo", "v1", context(), fingerprint_context=None)

    event = next(event for event in events if event["event"] == "prompt_rendered")
    assert event["system_sha256"] == hashlib.sha256(system.encode("utf-8")).hexdigest()


def test_fingerprint_context_needs_the_same_variables(root: Path) -> None:
    with pytest.raises(jinja2.UndefinedError, match="name"):
        PromptLoader(root).render("demo", "v1", context(), fingerprint_context={"version": "v1"})


def test_template_variables_are_the_ones_the_template_expects(root: Path) -> None:
    write_version(
        root, "v5", system="{% set local = 1 %}{{ local }} {{ tone }}{% if formal %}.{% endif %}"
    )
    loader = PromptLoader(root)

    assert loader.template_variables("demo", "v1") == {"name", "version"}
    assert loader.template_variables("demo", "v1", "user.j2") == {"text"}
    assert loader.template_variables("demo", "v5") == {"tone", "formal"}


@pytest.mark.parametrize("version", ["v99", "../../config", ""])
def test_template_variables_of_an_unknown_version(root: Path, version: str) -> None:
    with pytest.raises(UnknownPromptVersionError):
        PromptLoader(root).template_variables("demo", version)


@pytest.mark.parametrize("template", ["otro.j2", "../v2/system.j2", "system"])
def test_template_variables_only_reads_the_three_templates(root: Path, template: str) -> None:
    with pytest.raises(ValueError, match=re.escape("system.j2")):
        PromptLoader(root).template_variables("demo", "v1", template)
