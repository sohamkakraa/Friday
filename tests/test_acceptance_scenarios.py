from __future__ import annotations

import json
from pathlib import Path


def test_acceptance_scenario_manifest_is_complete_and_generic() -> None:
    path = Path(__file__).with_name("acceptance_scenarios.json")
    scenarios = json.loads(path.read_text(encoding="utf-8"))

    assert len(scenarios) >= 10
    ids = [item["id"] for item in scenarios]
    assert len(ids) == len(set(ids))
    assert {"hermetic", "fixture", "safe_simulation"} <= {
        item["mode"] for item in scenarios
    }
    for item in scenarios:
        assert item["prompt"].strip()
        assert len(item["assertions"]) >= 2
        rendered = json.dumps(item).casefold()
        for forbidden in (
            "send_email_via_",
            "create_calendar_event",
            "flight_search",
            "spotify_play",
            "slack_reply",
        ):
            assert forbidden not in rendered
