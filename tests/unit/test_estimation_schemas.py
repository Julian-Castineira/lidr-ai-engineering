"""Contratos HTTP del estimador: validación de la petición y forma de la respuesta."""

from datetime import UTC
from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas.estimation import (
    DetailLevel,
    EstimationRequest,
    EstimationResponse,
    OutputFormat,
    ProjectType,
    TokenUsage,
)

# El máximo de longitud depende de la configuración y se prueba en el endpoint.

PARAMS: dict[str, Any] = {
    "project_type": "web_saas",
    "detail_level": "medium",
    "output_format": "line_items",
}


def make_request(**overrides: Any) -> EstimationRequest:
    return EstimationRequest(**{"transcription": "a" * 60, **PARAMS, **overrides})


def make_response(**overrides: Any) -> EstimationResponse:
    fields: dict[str, Any] = {
        "estimation": "## Estimación",
        "model": "claude-haiku-5-5",
        "provider": "anthropic",
        "prompt_version": "v3",
        "usage": TokenUsage(input_tokens=4_000, output_tokens=1_000),
        "finish_reason": "stop",
        "latency_ms": 1234.5,
        "cost_usd": 0.0009,
    }
    return EstimationResponse(**{**fields, **overrides})


def test_enum_values_match_the_contract() -> None:
    assert [item.value for item in ProjectType] == [
        "mobile_app",
        "web_saas",
        "internal_tool",
        "data_pipeline",
    ]
    assert [item.value for item in DetailLevel] == ["summary", "medium", "detailed"]
    assert [item.value for item in OutputFormat] == ["phases_table", "line_items", "narrative"]


def test_valid_request_with_parameters() -> None:
    request = make_request(
        project_type="data_pipeline", detail_level="summary", output_format="narrative"
    )

    assert request.project_type is ProjectType.DATA_PIPELINE
    assert request.detail_level is DetailLevel.SUMMARY
    assert request.output_format is OutputFormat.NARRATIVE


def test_valid_request_is_stripped() -> None:
    request = make_request(transcription="  " + "a" * 50 + "  ")

    assert request.transcription == "a" * 50


@pytest.mark.parametrize("transcription", ["a" * 49, " " * 80, "  " + "a" * 49 + "  "])
def test_too_short_transcription(transcription: str) -> None:
    with pytest.raises(ValidationError, match="transcription"):
        make_request(transcription=transcription)


def test_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError, match="extra"):
        make_request(model="otro")


@pytest.mark.parametrize("missing", ["project_type", "detail_level", "output_format"])
def test_missing_parameter_is_rejected(missing: str) -> None:
    body = {"transcription": "a" * 60, **PARAMS}
    del body[missing]

    with pytest.raises(ValidationError, match=missing):
        EstimationRequest(**body)


def test_transcription_alone_is_rejected() -> None:
    with pytest.raises(ValidationError) as excinfo:
        EstimationRequest(transcription="a" * 60)  # type: ignore[call-arg]

    missing = {error["loc"][0] for error in excinfo.value.errors()}
    assert missing == {"project_type", "detail_level", "output_format"}


@pytest.mark.parametrize(
    ("field", "value", "allowed"),
    [
        ("project_type", "MOBILE_APP", "'mobile_app'"),
        ("detail_level", "extreme", "'detailed'"),
        ("output_format", "pdf", "'narrative'"),
    ],
)
def test_value_outside_the_list_is_rejected(field: str, value: str, allowed: str) -> None:
    with pytest.raises(ValidationError) as excinfo:
        make_request(**{field: value})

    message = str(excinfo.value)
    assert field in message
    assert allowed in message


def test_enums_serialize_as_strings() -> None:
    body = make_request(project_type="mobile_app").model_dump(mode="json")

    assert body["project_type"] == "mobile_app"
    assert body["detail_level"] == "medium"
    assert body["output_format"] == "line_items"


def test_response_computes_total_tokens_and_utc_timestamp() -> None:
    response = make_response()

    body = response.model_dump(mode="json")
    assert body["usage"] == {"input_tokens": 4_000, "output_tokens": 1_000, "total_tokens": 5_000}
    assert body["prompt_version"] == "v3"
    assert response.created_at.tzinfo is UTC
    assert body["created_at"].endswith("Z")


def test_response_requires_prompt_version() -> None:
    fields = make_response().model_dump()
    del fields["prompt_version"]

    with pytest.raises(ValidationError, match="prompt_version"):
        EstimationResponse(**fields)


def test_response_rejects_unknown_finish_reason() -> None:
    with pytest.raises(ValidationError, match="finish_reason"):
        make_response(finish_reason="end_turn")
