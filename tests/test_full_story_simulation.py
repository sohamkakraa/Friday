from __future__ import annotations

import asyncio
import base64
import json
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from friday.core import execution
from friday.core.realtime_client import RealtimeClient
from friday.core.tool_executor import ToolExecutor


class ScriptedWebSocket:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._events: asyncio.Queue[str | None] = asyncio.Queue()

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def close(self) -> None:
        await self._events.put(None)

    def __aiter__(self) -> "ScriptedWebSocket":
        return self

    async def __anext__(self) -> str:
        item = await self._events.get()
        if item is None:
            raise StopAsyncIteration
        return item

    async def feed(self, event: dict[str, Any]) -> None:
        await self._events.put(json.dumps(event))


async def wait_until(predicate: Any, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError("Condition did not become true.")
        await asyncio.sleep(0.01)


class FullStorySimulationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        execution.STORE.clear()
        execution.CONTROLLER.reset()
        self.socket = ScriptedWebSocket()
        self.client = RealtimeClient()
        self.client.websocket = self.socket  # type: ignore[assignment]

    async def asyncTearDown(self) -> None:
        await self.socket.close()
        execution.CONTROLLER.set_approval_prompt(None)
        execution.STORE.clear()

    async def test_text_to_tool_to_verified_followup(self) -> None:
        executor = ToolExecutor()
        transcripts: list[str] = []

        async def on_tool_call(
            call_id: str,
            name: str,
            arguments: dict[str, Any],
            response_id: str,
            turn_generation: int,
        ) -> None:
            result = await asyncio.to_thread(
                executor.execute, name, arguments
            )
            await self.client.send_tool_result(
                call_id,
                result,
                response_id=response_id,
                turn_generation=turn_generation,
            )

        async def on_transcript(text: str, speaker: str) -> None:
            if speaker == "friday":
                transcripts.append(text)

        listener = asyncio.create_task(
            self.client.listen(
                on_tool_call=on_tool_call,
                on_transcript_delta=on_transcript,
            )
        )
        await self.client.send_user_text("What time is it?")
        await self.socket.feed(
            {"type": "response.created", "response": {"id": "r1"}}
        )
        await self.socket.feed(
            {
                "type": "response.function_call_arguments.done",
                "response_id": "r1",
                "call_id": "c1",
                "name": "get_current_datetime",
                "arguments": "{}",
            }
        )
        await self.socket.feed(
            {
                "type": "response.done",
                "response": {"id": "r1", "status": "completed"},
            }
        )
        await wait_until(
            lambda: any(
                item.get("item", {}).get("type")
                == "function_call_output"
                for item in self.socket.sent
            )
            and sum(
                item.get("type") == "response.create"
                for item in self.socket.sent
            )
            == 2
        )

        await self.socket.feed(
            {"type": "response.created", "response": {"id": "r2"}}
        )
        await self.socket.feed(
            {
                "type": "response.output_audio_transcript.delta",
                "response_id": "r2",
                "delta": "It is verified.",
            }
        )
        await self.socket.feed(
            {
                "type": "response.done",
                "response": {"id": "r2", "status": "completed"},
            }
        )
        await wait_until(lambda: self.client.current_response_id is None)
        await self.socket.close()
        await listener

        outputs = [
            item["item"]["output"]
            for item in self.socket.sent
            if item.get("item", {}).get("type")
            == "function_call_output"
        ]
        self.assertEqual(len(outputs), 1)
        self.assertIn("Current date/time:", outputs[0])
        self.assertEqual("".join(transcripts), "It is verified.")

    async def test_new_text_turn_discards_old_tool_result(self) -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_tool(
            call_id: str,
            _name: str,
            _arguments: dict[str, Any],
            response_id: str,
            turn_generation: int,
        ) -> None:
            started.set()
            await release.wait()
            await self.client.send_tool_result(
                call_id,
                "old result",
                response_id=response_id,
                turn_generation=turn_generation,
            )

        listener = asyncio.create_task(
            self.client.listen(on_tool_call=slow_tool)
        )
        await self.client.send_user_text("old request")
        await self.socket.feed(
            {"type": "response.created", "response": {"id": "old"}}
        )
        await self.socket.feed(
            {
                "type": "response.function_call_arguments.done",
                "response_id": "old",
                "call_id": "old-call",
                "name": "get_current_datetime",
                "arguments": "{}",
            }
        )
        await asyncio.wait_for(started.wait(), timeout=1)

        await self.client.send_user_text("replacement request")
        release.set()
        await asyncio.sleep(0.05)
        await self.socket.close()
        await listener

        stale_outputs = [
            item
            for item in self.socket.sent
            if item.get("item", {}).get("call_id") == "old-call"
        ]
        self.assertEqual(stale_outputs, [])

    async def test_stale_audio_is_not_played_after_turn_supersession(self) -> None:
        heard: list[bytes] = []
        self.client._response_generations["old-response"] = (
            self.client.turn_generation
        )
        self.client._advance_turn()
        listener = asyncio.create_task(
            self.client.listen(
                on_audio_delta=lambda value: heard.append(value)
            )
        )
        await self.socket.feed(
            {
                "type": "response.output_audio.delta",
                "response_id": "old-response",
                "delta": base64.b64encode(b"old audio").decode("ascii"),
            }
        )
        await self.socket.close()
        await listener

        self.assertEqual(heard, [])

    async def test_memory_mode_transcription_failure_still_requests_one_response(
        self,
    ) -> None:
        listener = asyncio.create_task(self.client.listen())
        with patch(
            "friday.core.realtime_client._settings.get",
            return_value=SimpleNamespace(
                memory_enabled=True,
                memory_auto_retrieve=True,
            ),
        ):
            await self.socket.feed(
                {
                    "type": (
                        "conversation.item."
                        "input_audio_transcription.failed"
                    ),
                    "error": {"code": "transcription_failed"},
                }
            )
            await wait_until(
                lambda: any(
                    item.get("type") == "response.create"
                    for item in self.socket.sent
                )
            )
        await self.socket.close()
        await listener

        self.assertEqual(
            sum(
                item.get("type") == "response.create"
                for item in self.socket.sent
            ),
            1,
        )


if __name__ == "__main__":
    unittest.main()
