"""Structured-first, window-targeted macOS computer sessions."""

from __future__ import annotations

import os
import hashlib
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from friday.core import execution
from friday.core.computer_types import ComputerAction
from friday.core.interaction import lease_for_target
from friday.tools.native_computer_helper import NativeComputerHelper


def _private_background_driver_enabled() -> bool:
    return os.environ.get(
        "FRIDAY_ENABLE_PRIVATE_BACKGROUND_DRIVER", ""
    ).strip().casefold() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class ComputerTarget:
    target_id: str
    pid: int
    window_id: int
    owner: str
    title: str
    x: float
    y: float
    width: float
    height: float
    on_screen: bool

    @classmethod
    def from_dict(cls, item: dict[str, Any]) -> "ComputerTarget":
        return cls(
            target_id=str(item.get("targetId") or ""),
            pid=int(item.get("pid") or 0),
            window_id=int(item.get("windowId") or 0),
            owner=str(item.get("owner") or ""),
            title=str(item.get("title") or ""),
            x=float(item.get("x") or 0),
            y=float(item.get("y") or 0),
            width=float(item.get("width") or 0),
            height=float(item.get("height") or 0),
            on_screen=bool(item.get("onScreen")),
        )


@dataclass(frozen=True)
class ElementRef:
    path: tuple[int, ...]
    role: str
    title: str
    description: str
    identifier: str
    value: str
    actions: tuple[str, ...]
    subrole: str = ""
    role_description: str = ""
    help: str = ""
    enabled: bool | None = None
    focused: bool | None = None
    selected: bool | None = None
    x: float | None = None
    y: float | None = None
    width: float | None = None
    height: float | None = None

    @classmethod
    def from_dict(cls, item: dict[str, Any]) -> "ElementRef":
        return cls(
            path=tuple(int(value) for value in item.get("path") or []),
            role=str(item.get("role") or ""),
            subrole=str(item.get("subrole") or ""),
            role_description=str(item.get("roleDescription") or ""),
            title=str(item.get("title") or ""),
            description=str(item.get("description") or ""),
            help=str(item.get("help") or ""),
            identifier=str(item.get("identifier") or ""),
            value=str(item.get("value") or ""),
            actions=tuple(str(value) for value in item.get("actions") or []),
            enabled=(
                bool(item["enabled"]) if item.get("enabled") is not None else None
            ),
            focused=(
                bool(item["focused"]) if item.get("focused") is not None else None
            ),
            selected=(
                bool(item["selected"]) if item.get("selected") is not None else None
            ),
            x=float(item["x"]) if item.get("x") is not None else None,
            y=float(item["y"]) if item.get("y") is not None else None,
            width=float(item["width"]) if item.get("width") is not None else None,
            height=float(item["height"]) if item.get("height") is not None else None,
        )


@dataclass(frozen=True)
class SessionObservation:
    observation_id: str
    target: ComputerTarget
    elements: tuple[ElementRef, ...]
    screenshot_path: str = ""
    screenshot_width: int = 0
    screenshot_height: int = 0
    screenshot_sha256: str = ""
    captured_at: float = field(default_factory=time.time)
    action_context: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SessionActionOutcome:
    route: str
    result: dict[str, Any]
    focus_before: dict[str, Any]
    focus_after: dict[str, Any]
    focus_preserved: bool
    verified: bool
    verification: str
    duration_ms: int


class NativeComputerSession:
    """A stable PID/window session using AX first and pixels only as fallback."""

    def __init__(
        self,
        target: ComputerTarget,
        helper: NativeComputerHelper | None = None,
        *,
        test_mode: bool = False,
    ) -> None:
        self.session_id = uuid.uuid4().hex
        self.target = target
        self._owns_helper = helper is None
        self.helper = helper or NativeComputerHelper()
        self.test_mode = test_mode
        self._lease = lease_for_target(f"pid:{target.pid}")
        self._closed = False
        if not self.helper.available:
            raise RuntimeError("The signed FridayComputerHelper is unavailable.")

    @staticmethod
    def discover(
        *,
        owner: str = "",
        title: str = "",
        helper: NativeComputerHelper | None = None,
    ) -> list[ComputerTarget]:
        client = helper or NativeComputerHelper()
        try:
            payload = client.call("listWindows").get("value") or []
        finally:
            if helper is None:
                client.close()
        owner_key = owner.casefold().strip()
        title_key = title.casefold().strip()
        targets = [
            ComputerTarget.from_dict(item)
            for item in payload
            if isinstance(item, dict)
            and float(item.get("width") or 0) > 0
            and float(item.get("height") or 0) > 0
            and (
                not owner_key
                or owner_key in str(item.get("owner") or "").casefold()
            )
            and (
                not title_key
                or title_key in str(item.get("title") or "").casefold()
            )
        ]
        return sorted(
            targets,
            key=lambda item: (
                not item.on_screen,
                not bool(item.title),
                -(item.width * item.height),
            ),
        )

    @staticmethod
    def permissions(
        helper: NativeComputerHelper | None = None,
    ) -> dict[str, Any]:
        """Read TCC state from the executable that performs background work."""
        client = helper or NativeComputerHelper()
        try:
            return client.call("permissions")
        finally:
            if helper is None:
                client.close()

    def _current_target(self) -> ComputerTarget:
        matches = self.discover(helper=self.helper)
        current = next(
            (
                target
                for target in matches
                if target.target_id == self.target.target_id
            ),
            None,
        )
        if current is None:
            raise RuntimeError(
                f"Target window {self.target.target_id} no longer exists."
            )
        self.target = current
        return current

    def observe(
        self,
        *,
        include_screenshot: bool = True,
        include_ax: bool = True,
        max_depth: int = 10,
        max_elements: int = 1_000,
    ) -> SessionObservation:
        target = self._current_target()
        ax: dict[str, Any] = {"elements": []}
        if include_ax:
            root_matches = False
            last_ax_error: Exception | None = None
            for attempt in range(5):
                try:
                    ax = self.helper.call(
                        "snapshotAX",
                        {
                            "pid": target.pid,
                            "windowTitle": target.title,
                            "windowX": target.x,
                            "windowY": target.y,
                            "windowWidth": target.width,
                            "windowHeight": target.height,
                            "root": "focusedWindow",
                            "maxDepth": max_depth,
                            "maxElements": max_elements,
                        },
                    )
                except Exception as exc:
                    last_ax_error = exc
                    if attempt < 4:
                        time.sleep(0.15 * (attempt + 1))
                        continue
                    raise RuntimeError(
                        "AX snapshot failed after five attempts: "
                        f"{last_ax_error}"
                    ) from exc
                elements = ax.get("elements") or []
                has_interactive_element = any(
                    item.get("actions")
                    or item.get("role")
                    in {"AXButton", "AXTextField", "AXCheckBox", "AXSlider"}
                    for item in elements
                    if isinstance(item, dict)
                )
                root_matches = (
                    not target.title
                    or (
                        ax.get("rootTitle") == target.title
                        and ax.get("rootMatchedWindowTitle", True)
                    )
                )
                if root_matches and (has_interactive_element or len(elements) > 10):
                    break
                if attempt < 4:
                    time.sleep(0.15 * (attempt + 1))
            if not root_matches:
                raise RuntimeError(
                    "AX snapshot did not bind to the selected target window."
                )
        elements = tuple(
            ElementRef.from_dict(item)
            for item in ax.get("elements") or []
            if isinstance(item, dict)
        )
        screenshot_path = ""
        width = 0
        height = 0
        screenshot_sha256 = ""
        action_context: dict[str, Any] = {}
        if include_screenshot:
            capture: dict[str, Any] | None = None
            last_error: Exception | None = None
            for attempt in range(3):
                handle, screenshot_path = tempfile.mkstemp(
                    prefix="friday-window-", suffix=".png"
                )
                os.close(handle)
                try:
                    try:
                        if not _private_background_driver_enabled():
                            raise RuntimeError(
                                "Private background driver is disabled."
                            )
                        capture = self.helper.call(
                            "backgroundState",
                            {
                                "owner": target.owner,
                                "pid": target.pid,
                                "windowId": target.window_id,
                            },
                        )
                        driver_path = str(capture.get("path") or "")
                        if not driver_path:
                            raise RuntimeError(
                                "Background driver returned no screenshot path."
                            )
                        os.remove(screenshot_path)
                        screenshot_path = driver_path
                        action_context = {
                            "driver": capture.get("driver"),
                            "driverWindowId": capture.get("driverWindowId"),
                            "stateToken": capture.get("stateToken"),
                            "focusedIndex": capture.get("focusedIndex"),
                        }
                    except Exception:
                        capture = self.helper.call(
                            "captureWindow",
                            {
                                "windowId": target.window_id,
                                "path": screenshot_path,
                            },
                        )
                    break
                except Exception as exc:
                    last_error = exc
                    try:
                        os.remove(screenshot_path)
                    except OSError:
                        pass
                    if attempt < 2:
                        time.sleep(0.2 * (attempt + 1))
            if capture is None:
                raise RuntimeError(
                    f"Window capture failed after 3 attempts: {last_error}"
                )
            width = int(capture.get("widthPixels") or 0)
            height = int(capture.get("heightPixels") or 0)
            with open(screenshot_path, "rb") as handle:
                screenshot_sha256 = hashlib.sha256(handle.read()).hexdigest()
        return SessionObservation(
            observation_id=uuid.uuid4().hex,
            target=target,
            elements=elements,
            screenshot_path=screenshot_path,
            screenshot_width=width,
            screenshot_height=height,
            screenshot_sha256=screenshot_sha256,
            action_context=action_context,
        )

    @staticmethod
    def find_elements(
        observation: SessionObservation,
        *,
        identifier: str = "",
        title: str = "",
        role: str = "",
        description: str = "",
    ) -> list[ElementRef]:
        identifier_key = identifier.casefold().strip()
        title_key = title.casefold().strip()
        role_key = role.casefold().strip()
        description_key = description.casefold().strip()
        return [
            element
            for element in observation.elements
            if (not identifier_key or identifier_key == element.identifier.casefold())
            and (not title_key or title_key in element.title.casefold())
            and (not role_key or role_key == element.role.casefold())
            and (
                not description_key
                or description_key in element.description.casefold()
            )
        ]

    def _frontmost(self) -> dict[str, Any]:
        return self.helper.call("frontmostApp")

    def _authorize(self, title: str, risk: str) -> None:
        if self.test_mode or risk in {"read_only", "reversible"}:
            return
        active = execution.STORE.active_run()
        if active is not None and active.approved:
            return
        approved, note = execution.CONTROLLER.request_approval(
            title=title,
            reason="A window-targeted background action is ready to run.",
            risk=risk,
            target=f"{self.target.owner} · {self.target.title}",
        )
        if not approved:
            raise PermissionError(note or "User denied background action.")

    def _guard_user_conflict(self) -> None:
        if self.test_mode:
            return
        frontmost = self._frontmost()
        if int(frontmost.get("pid") or 0) != self.target.pid:
            return
        activity = self.helper.call("userActivity")
        if float(activity.get("idleSeconds") or 0) < 0.35:
            execution.CONTROLLER.take_over()
            raise RuntimeError(
                "User activity detected in the target app; background control yielded."
            )

    def _outcome(
        self,
        *,
        route: str,
        result: dict[str, Any],
        before: dict[str, Any],
        started: float,
        verified: bool,
        verification: str,
    ) -> SessionActionOutcome:
        after = self._frontmost()
        focus_preserved = self._focus_preserved(before, after)
        if verified and not focus_preserved:
            verified = False
            verification = (
                "The action changed foreground focus and was rejected despite "
                f"other verification evidence. {verification}"
            )
        return SessionActionOutcome(
            route=route,
            result=result,
            focus_before=before,
            focus_after=after,
            focus_preserved=focus_preserved,
            verified=verified,
            verification=verification,
            duration_ms=int((time.perf_counter() - started) * 1_000),
        )

    @staticmethod
    def _focus_preserved(
        before: dict[str, Any], after: dict[str, Any]
    ) -> bool:
        """Compare public frontmost-app and AX focus metadata when available."""
        if int(before.get("pid") or 0) != int(after.get("pid") or 0):
            return False
        for key in (
            "bundleId",
            "focusedWindowTitle",
            "focusedElementIdentifier",
            "focusedElementRole",
            "focusedElementTitle",
        ):
            before_value = before.get(key)
            after_value = after.get(key)
            if (before_value is not None or after_value is not None) and (
                before_value != after_value
            ):
                return False
        return True

    def press(
        self,
        element: ElementRef,
        *,
        risk: str = "reversible",
        verify_identifier: str = "",
        verify_value_contains: str = "",
    ) -> SessionActionOutcome:
        self._guard_user_conflict()
        self._authorize(f"Press {element.title or element.identifier}", risk)
        before = self._frontmost()
        started = time.perf_counter()
        baseline = self.observe(include_screenshot=False, include_ax=True)
        verified = False
        detail = "No verification predicate was supplied."
        with self._lease.acquire(f"native-session:{self.session_id}"):
            result = self.helper.call(
                "performAXAction",
                {
                    "pid": self.target.pid,
                    "windowTitle": self.target.title,
                    "windowX": self.target.x,
                    "windowY": self.target.y,
                    "windowWidth": self.target.width,
                    "windowHeight": self.target.height,
                    "root": "focusedWindow",
                    "path": list(element.path),
                    "identifier": element.identifier,
                    "title": element.title,
                    "role": element.role,
                    "action": "AXPress",
                },
            )
        for attempt in range(3):
            time.sleep(0.08 * (attempt + 1))
            if any((verify_identifier, verify_value_contains)):
                verified, detail = self._verify_element(
                    identifier=verify_identifier,
                    value_contains=verify_value_contains,
                )
            else:
                refreshed = self.observe(
                    include_screenshot=False, include_ax=True
                )
                verified = (
                    self._semantic_signature(baseline)
                    != self._semantic_signature(refreshed)
                )
                detail = (
                    "Verified through a changed AX semantic state."
                    if verified
                    else "No changed AX semantic state was observed."
                )
            if verified:
                break
        return self._outcome(
            route="ax",
            result=result,
            before=before,
            started=started,
            verified=verified,
            verification=detail,
        )

    @staticmethod
    def _semantic_signature(
        observation: SessionObservation,
    ) -> tuple[tuple[Any, ...], ...]:
        return tuple(
            (
                item.identifier,
                item.role,
                item.title,
                item.value,
                item.enabled,
                item.selected,
            )
            for item in observation.elements
        )

    def set_value(
        self,
        element: ElementRef,
        value: str,
        *,
        risk: str = "reversible",
    ) -> SessionActionOutcome:
        self._guard_user_conflict()
        self._authorize(f"Set {element.title or element.identifier}", risk)
        before = self._frontmost()
        started = time.perf_counter()
        with self._lease.acquire(f"native-session:{self.session_id}"):
            result = self.helper.call(
                "setAXValue",
                {
                    "pid": self.target.pid,
                    "windowTitle": self.target.title,
                    "windowX": self.target.x,
                    "windowY": self.target.y,
                    "windowWidth": self.target.width,
                    "windowHeight": self.target.height,
                    "root": "focusedWindow",
                    "path": list(element.path),
                    "identifier": element.identifier,
                    "title": element.title,
                    "role": element.role,
                    "value": value,
                },
            )
        verified, detail = self._verify_element(
            identifier=element.identifier,
            title=element.title,
            value_contains=value,
        )
        return self._outcome(
            route="ax",
            result=result,
            before=before,
            started=started,
            verified=verified,
            verification=detail,
        )

    def click_visual(
        self,
        x_pixels: float,
        y_pixels: float,
        observation: SessionObservation,
        *,
        risk: str = "visual",
    ) -> SessionActionOutcome:
        return self.execute_visual_action(
            {"type": "click", "x": x_pixels, "y": y_pixels},
            observation,
            risk=risk,
        )

    def execute_visual_action(
        self,
        raw_action: dict[str, Any],
        observation: SessionObservation,
        *,
        risk: str = "visual",
    ) -> SessionActionOutcome:
        action = ComputerAction.from_raw(raw_action)
        self._guard_user_conflict()
        self._authorize(
            f"Run background {action.action_type.replace('_', ' ')}", risk
        )
        target = self._current_target()
        before = self._frontmost()
        started = time.perf_counter()
        arguments = action.arguments
        driver_window_id = str(
            observation.action_context.get("driverWindowId") or ""
        )
        driver_state_token = str(
            observation.action_context.get("stateToken") or ""
        )
        driver_target_index = observation.action_context.get("focusedIndex")
        route = "background_pixel"

        def point(x_value: Any, y_value: Any) -> tuple[float, float]:
            if not observation.screenshot_width or not observation.screenshot_height:
                raise ValueError("Visual coordinates require a screenshot observation.")
            x = target.x + float(x_value) * target.width / observation.screenshot_width
            y = target.y + float(y_value) * target.height / observation.screenshot_height
            return x, y

        with self._lease.acquire(f"native-session:{self.session_id}"):
            if action.action_type in {"click", "double_click", "doubleclick"}:
                if driver_window_id:
                    result = self.helper.call(
                        "backgroundClick",
                        {
                            "driverWindowId": driver_window_id,
                            "stateToken": driver_state_token,
                            "x": float(arguments.get("x", 0)),
                            "y": float(arguments.get("y", 0)),
                            "clickCount": 2
                            if action.action_type
                            in {"double_click", "doubleclick"}
                            else 1,
                        },
                    )
                    route = "background_driver"
                else:
                    x, y = point(arguments.get("x", 0), arguments.get("y", 0))
                    method = (
                        "doubleClick"
                        if action.action_type in {"double_click", "doubleclick"}
                        else "click"
                    )
                    result = self.helper.call(
                        method, {"pid": target.pid, "x": x, "y": y}
                    )
            elif action.action_type == "type":
                if driver_window_id:
                    result = self.helper.call(
                        "backgroundTypeText",
                        {
                            "driverWindowId": driver_window_id,
                            "stateToken": driver_state_token,
                            "targetIndex": driver_target_index,
                            "text": str(arguments.get("text") or ""),
                        },
                    )
                    route = "background_driver"
                else:
                    result = self.helper.call(
                        "typeText",
                        {
                            "pid": target.pid,
                            "text": str(arguments.get("text") or ""),
                        },
                    )
            elif action.action_type in {"key", "keypress"}:
                keys = arguments.get("keys") or arguments.get("key") or []
                if isinstance(keys, str):
                    keys = [keys]
                if driver_window_id:
                    aliases = {
                        "cmd": "command",
                        "ctrl": "control",
                        "alt": "option",
                        "meta": "command",
                    }
                    rendered_key = "+".join(
                        aliases.get(str(item).lower(), str(item).lower())
                        for item in keys
                    )
                    result = self.helper.call(
                        "backgroundPressKey",
                        {
                            "driverWindowId": driver_window_id,
                            "stateToken": driver_state_token,
                            "key": rendered_key,
                        },
                    )
                    route = "background_driver"
                else:
                    result = self.helper.call(
                        "key", {"pid": target.pid, "keys": list(keys)}
                    )
            elif action.action_type == "scroll":
                delta_x = int(
                    arguments.get("scroll_x", arguments.get("dx", 0))
                )
                delta_y = int(
                    arguments.get("scroll_y", arguments.get("dy", 0))
                )
                if driver_window_id and driver_target_index is not None:
                    if abs(delta_x) > abs(delta_y):
                        direction = "right" if delta_x > 0 else "left"
                        magnitude = abs(delta_x)
                    else:
                        direction = "down" if delta_y > 0 else "up"
                        magnitude = abs(delta_y)
                    result = self.helper.call(
                        "backgroundScroll",
                        {
                            "driverWindowId": driver_window_id,
                            "stateToken": driver_state_token,
                            "targetIndex": driver_target_index,
                            "direction": direction,
                            "pages": max(1, min(5, magnitude // 500 or 1)),
                        },
                    )
                    route = "background_driver"
                else:
                    x, y = point(arguments.get("x", 0), arguments.get("y", 0))
                    result = self.helper.call(
                        "scroll",
                        {
                            "pid": target.pid,
                            "x": x,
                            "y": y,
                            "deltaX": delta_x,
                            "deltaY": delta_y,
                        },
                    )
            elif action.action_type == "drag":
                points = []
                for item in arguments.get("path") or []:
                    x, y = point(item.get("x", 0), item.get("y", 0))
                    points.append({"x": x, "y": y})
                result = self.helper.call(
                    "drag", {"pid": target.pid, "points": points}
                )
            elif action.action_type == "wait":
                seconds = max(
                    0.0,
                    min(
                        float(
                            arguments.get(
                                "seconds",
                                arguments.get("duration_seconds", 0.5),
                            )
                        ),
                        5.0,
                    ),
                )
                time.sleep(seconds)
                result = {"waited": seconds}
            elif action.action_type == "screenshot":
                result = {"requested": "screenshot"}
            elif action.action_type == "move":
                result = {"ignored": "Background sessions use a virtual cursor."}
            else:  # guarded by ComputerAction
                raise ValueError(f"Unsupported visual action {action.action_type}")
        requires_change = action.action_type in {
            "click",
            "double_click",
            "doubleclick",
            "type",
            "key",
            "keypress",
            "scroll",
            "drag",
        }
        verified = not requires_change
        verification = "No visual state change was required."
        if requires_change:
            time.sleep(0.12)
            try:
                after_observation = self.observe(
                    include_screenshot=True, include_ax=False
                )
                visual_state_changed = bool(
                    observation.screenshot_sha256
                    and after_observation.screenshot_sha256
                    and observation.screenshot_sha256
                    != after_observation.screenshot_sha256
                )
                verified = result.get("deliveryVerified") is True
                verification = (
                    "Verified by the isolated background driver: "
                    + str(result.get("summary") or "confirmed target state")
                    if verified
                    else (
                        "A target-window visual change was observed, but "
                        "event delivery remains unverified."
                        if visual_state_changed
                        else "No target-window change was observed."
                    )
                )
                try:
                    os.remove(after_observation.screenshot_path)
                except OSError:
                    pass
            except Exception as exc:
                verified = False
                verification = f"Post-action capture failed: {exc}"
            result = {
                **result,
                "visualStateChanged": visual_state_changed
                if "visual_state_changed" in locals()
                else False,
                "deliveryVerified": verified,
                "verificationSource": "helper_delivery_evidence"
                if verified
                else "none",
            }
        return self._outcome(
            route=route,
            result=result,
            before=before,
            started=started,
            verified=verified,
            verification=verification,
        )

    def _verify_element(
        self,
        *,
        identifier: str = "",
        title: str = "",
        value_contains: str = "",
    ) -> tuple[bool, str]:
        if not any((identifier, title, value_contains)):
            return False, "No verification predicate was supplied."
        observation = self.observe(include_screenshot=False)
        matches = self.find_elements(
            observation, identifier=identifier, title=title
        )
        if not matches:
            return False, "Verification element was not found."
        if value_contains and not any(
            value_contains.casefold() in element.value.casefold()
            or value_contains.casefold() in element.title.casefold()
            for element in matches
        ):
            return False, f"Expected value {value_contains!r} was not observed."
        return True, "Verified through a fresh AX observation."

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._owns_helper:
            self.helper.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


def choose_target(
    *, owner: str = "", title: str = ""
) -> ComputerTarget:
    targets = NativeComputerSession.discover(owner=owner, title=title)
    if not targets:
        raise RuntimeError(
            f"No target window matched owner={owner!r}, title={title!r}."
        )
    return targets[0]


__all__ = [
    "ComputerTarget",
    "ElementRef",
    "NativeComputerSession",
    "SessionActionOutcome",
    "SessionObservation",
    "choose_target",
]
