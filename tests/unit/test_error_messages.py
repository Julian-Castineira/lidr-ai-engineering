from typing import get_args

from app.services.schemas import ERROR_MESSAGES, ErrorType


def test_every_error_type_has_a_generic_message() -> None:
    assert set(ERROR_MESSAGES) == set(get_args(ErrorType))
    assert all(message.strip() for message in ERROR_MESSAGES.values())
