from __future__ import annotations

from types import SimpleNamespace

from friday.core.push_to_talk import PushToTalkListener


def test_right_option_accepts_native_and_normalized_option_keycodes() -> None:
    listener = PushToTalkListener(lambda: None, lambda: None, "right_option")
    target = object()
    assert listener._matches_key(
        SimpleNamespace(value=SimpleNamespace(vk=61)), target
    )
    assert listener._matches_key(
        SimpleNamespace(value=SimpleNamespace(vk=58)), target
    )
    assert not listener._matches_key(
        SimpleNamespace(value=SimpleNamespace(vk=55)), target
    )
