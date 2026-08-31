"""Provider-neutral data types for local computer interaction."""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class PermissionState(str, Enum):
    GRANTED = "granted"
    DENIED = "denied"
    NOT_DETERMINED = "not_determined"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class PermissionSnapshot:
    screen_recording: PermissionState
    accessibility: PermissionState
    post_events: PermissionState
    checked_at: float = field(default_factory=time.time)

    @property
    def ready_for_visual_control(self) -> bool:
        return (
            self.screen_recording == PermissionState.GRANTED
            and self.accessibility == PermissionState.GRANTED
            and self.post_events == PermissionState.GRANTED
        )


@dataclass(frozen=True)
class DisplayInfo:
    display_id: int
    x: float
    y: float
    width_points: float
    height_points: float
    width_pixels: int
    height_pixels: int
    is_main: bool = False

    @property
    def scale_x(self) -> float:
        return self.width_pixels / self.width_points if self.width_points else 1.0

    @property
    def scale_y(self) -> float:
        return self.height_pixels / self.height_points if self.height_points else 1.0


@dataclass(frozen=True)
class ScreenshotObservation:
    observation_id: str
    image_url: str
    width_pixels: int
    height_pixels: int
    display_id: int = 0
    origin_x: float = 0.0
    origin_y: float = 0.0
    scale_x: float = 1.0
    scale_y: float = 1.0
    captured_at: float = field(default_factory=time.time)

    @classmethod
    def create(cls, image_url: str, width: int, height: int, **kwargs: Any) -> "ScreenshotObservation":
        return cls(
            observation_id=uuid.uuid4().hex,
            image_url=image_url,
            width_pixels=width,
            height_pixels=height,
            **kwargs,
        )


@dataclass(frozen=True)
class ComputerAction:
    action_id: str
    action_type: str
    arguments: dict[str, Any]

    @classmethod
    def from_raw(cls, raw: dict[str, Any]) -> "ComputerAction":
        action_type = str(raw.get("type") or "").strip().lower()
        if not action_type:
            raise ValueError("Computer action requires a type.")
        allowed = {
            "screenshot",
            "click",
            "double_click",
            "doubleclick",
            "move",
            "scroll",
            "drag",
            "type",
            "key",
            "keypress",
            "wait",
        }
        if action_type not in allowed:
            raise ValueError(f"Unsupported computer action: {action_type}")
        return cls(
            action_id=uuid.uuid4().hex,
            action_type=action_type,
            arguments={key: value for key, value in raw.items() if key != "type"},
        )

    def to_raw(self) -> dict[str, Any]:
        return {"type": self.action_type, **self.arguments}


@dataclass(frozen=True)
class ActionResult:
    action_id: str
    status: str
    summary: str
    duration_ms: int
    error: str = ""


@dataclass(frozen=True)
class ComputerEvent:
    event_type: str
    session_id: str
    payload: dict[str, Any]
    timestamp: float = field(default_factory=time.time)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


__all__ = [
    "ActionResult",
    "ComputerAction",
    "ComputerEvent",
    "DisplayInfo",
    "PermissionSnapshot",
    "PermissionState",
    "ScreenshotObservation",
]
