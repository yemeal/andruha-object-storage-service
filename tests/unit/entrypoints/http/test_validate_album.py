from uuid import UUID

import pytest
from pydantic import ValidationError

from app.entrypoints.http.routers.objects import ValidateUseRequest


def test_validate_use_accepts_ten_ordered_objects_and_rejects_eleven() -> None:
    ids = [str(UUID(int=index)) for index in range(1, 11)]
    body = {
        "ownerId": str(UUID(int=20)),
        "purpose": "message_attachment",
        "objectIds": ids,
    }
    request = ValidateUseRequest.model_validate(body)
    assert [str(value) for value in request.ids] == ids

    with pytest.raises(ValidationError):
        ValidateUseRequest.model_validate(
            body | {"objectIds": [*ids, str(UUID(int=11))]}
        )
