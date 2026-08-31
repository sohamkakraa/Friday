from __future__ import annotations

import unittest

from friday.core.telemetry import TelemetryBuffer


class TelemetryTests(unittest.TestCase):
    def test_accepts_only_content_free_fields(self) -> None:
        telemetry = TelemetryBuffer()
        telemetry.emit(
            "tool.lifecycle",
            tool="read_file",
            status="ok",
            duration_ms=12,
        )
        event = telemetry.snapshot()[0]
        self.assertEqual(event["name"], "tool.lifecycle")
        self.assertEqual(event["fields"]["tool"], "read_file")

        with self.assertRaisesRegex(ValueError, "forbidden"):
            telemetry.emit("unsafe", prompt="private content")

    def test_buffer_is_bounded(self) -> None:
        telemetry = TelemetryBuffer(max_events=100)
        for index in range(130):
            telemetry.emit("turn.lifecycle", generation=index)
        snapshot = telemetry.snapshot()
        self.assertEqual(len(snapshot), 100)
        self.assertEqual(snapshot[0]["fields"]["generation"], 30)


if __name__ == "__main__":
    unittest.main()
