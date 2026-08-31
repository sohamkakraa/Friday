from __future__ import annotations

import json
import unittest
from unittest.mock import AsyncMock

from friday.core.realtime_client import RealtimeClient


class FakeWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.closed = False

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def close(self) -> None:
        self.closed = True


class RealtimeTurnIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.client = RealtimeClient()
        self.socket = FakeWebSocket()
        self.client.websocket = self.socket  # type: ignore[assignment]

    async def test_stale_tool_result_is_not_sent(self) -> None:
        stale_generation = self.client.turn_generation
        self.client._advance_turn()

        sent = await self.client.send_tool_result(
            "call-old",
            "sensitive output",
            response_id="response-old",
            turn_generation=stale_generation,
        )

        self.assertFalse(sent)
        self.assertEqual(self.socket.sent, [])

    async def test_current_tool_result_triggers_one_followup(self) -> None:
        generation = self.client.turn_generation

        sent = await self.client.send_tool_result(
            "call-current",
            "ok",
            turn_generation=generation,
        )

        self.assertTrue(sent)
        self.assertEqual(
            [item["type"] for item in self.socket.sent],
            ["conversation.item.create", "response.create"],
        )

    async def test_typed_turn_supersedes_active_response(self) -> None:
        self.client.current_response_id = "response-old"
        self.client._response_generations["response-old"] = (
            self.client.turn_generation
        )
        previous = self.client.turn_generation

        await self.client.send_user_text("new request")

        self.assertGreater(self.client.turn_generation, previous)
        self.assertEqual(
            [item["type"] for item in self.socket.sent],
            [
                "response.cancel",
                "conversation.item.create",
                "response.create",
            ],
        )

    async def test_callback_typeerror_is_not_misread_as_signature_mismatch(self) -> None:
        calls = 0

        def callback(_value: str) -> None:
            nonlocal calls
            calls += 1
            raise TypeError("body failed")

        with self.assertRaisesRegex(TypeError, "body failed"):
            await self.client._call_callback(callback, "value", "extra")
        self.assertEqual(calls, 1)

    async def test_reconnect_invalidates_turn_and_closes_old_transport(self) -> None:
        previous = self.client.turn_generation
        connect = AsyncMock()
        self.client.connect = connect  # type: ignore[method-assign]

        await self.client.reconnect()

        self.assertTrue(self.socket.closed)
        self.assertGreater(self.client.turn_generation, previous)
        connect.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
