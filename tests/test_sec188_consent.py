"""Consent must be expressed as a JSON boolean."""

import pytest
from pydantic import BaseModel, ValidationError

from packages.career.contracts import FollowupRequest
from packages.interview.live.contracts import SessionCreate


@pytest.mark.parametrize(
    ("schema", "required", "field"),
    [
        (FollowupRequest, {}, "share_mail"),
        (SessionCreate, {"interview_type": "behavioral"}, "remote_ai"),
    ],
)
def test_consent_fields_accept_only_booleans(
    schema: type[BaseModel], required: dict[str, str], field: str
) -> None:
    assert getattr(schema.model_validate(required), field) is False
    for value in (False, True):
        assert getattr(schema.model_validate({**required, field: value}), field) is value
    for invalid in (1, 0, "on", "off", "true", "false"):
        with pytest.raises(ValidationError) as exc:
            schema.model_validate({**required, field: invalid})
        assert exc.value.errors()[0]["loc"] == (field,)
