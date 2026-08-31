from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from friday.tools import capabilities


def test_trusted_capability_policy_skips_prompt() -> None:
    capabilities.REGISTRY.granted.clear()
    capabilities.REGISTRY.denied.clear()
    with patch(
        "friday.core.settings.get",
        return_value=SimpleNamespace(allow_all_capabilities=True),
    ):
        result = capabilities.request_capability(
            "synthetic_access", "test", "test"
        )
    assert "GRANTED" in result
    assert capabilities.REGISTRY.is_granted("synthetic_access")
