from __future__ import annotations

from unittest.mock import patch

import pytest

from friday.tools import computer_use


@pytest.mark.parametrize("secure_state", [True, None])
def test_foreground_typing_fails_closed_for_secure_or_unknown_state(
    secure_state: bool | None,
) -> None:
    with (
        patch.object(
            computer_use,
            "secure_input_enabled",
            return_value=secure_state,
        ),
        patch.object(computer_use, "_do_type") as type_text,
        pytest.raises(RuntimeError, match="Secure Input"),
    ):
        computer_use._execute_action(
            {"type": "type", "text": "private"},
            1.0,
            1.0,
        )
    type_text.assert_not_called()
