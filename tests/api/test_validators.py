"""Shared edge validator tests (O5)."""

from __future__ import annotations

import pytest

from api.validators import require_valid_real_id
from services.agent_sessions import InvalidSessionIdError


def test_accepts_a_well_formed_real_id() -> None:
    require_valid_real_id("ses_abc123")


@pytest.mark.parametrize("bad", ["", "NOT_A_SES_ID", "ses", "ses_abc-1", "telegram:42"])
def test_rejects_a_malformed_real_id(bad: str) -> None:
    with pytest.raises(InvalidSessionIdError):
        require_valid_real_id(bad)
