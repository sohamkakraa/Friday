"""Public CoreGraphics display enumeration and coordinate metadata."""

from __future__ import annotations

import ctypes
import ctypes.util
import sys

from friday.core.computer_types import DisplayInfo


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class _CGSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class _CGRect(ctypes.Structure):
    _fields_ = [("origin", _CGPoint), ("size", _CGSize)]


def list_displays() -> list[DisplayInfo]:
    """Return active displays with global point bounds and native pixel sizes."""
    if sys.platform != "darwin":
        return []
    path = ctypes.util.find_library("CoreGraphics")
    if not path:
        return []
    try:
        cg = ctypes.CDLL(path)
        cg.CGGetActiveDisplayList.argtypes = [
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        cg.CGGetActiveDisplayList.restype = ctypes.c_int32
        cg.CGDisplayBounds.argtypes = [ctypes.c_uint32]
        cg.CGDisplayBounds.restype = _CGRect
        cg.CGDisplayPixelsWide.argtypes = [ctypes.c_uint32]
        cg.CGDisplayPixelsWide.restype = ctypes.c_size_t
        cg.CGDisplayPixelsHigh.argtypes = [ctypes.c_uint32]
        cg.CGDisplayPixelsHigh.restype = ctypes.c_size_t
        cg.CGMainDisplayID.argtypes = []
        cg.CGMainDisplayID.restype = ctypes.c_uint32

        capacity = 32
        ids = (ctypes.c_uint32 * capacity)()
        count = ctypes.c_uint32(0)
        error = cg.CGGetActiveDisplayList(capacity, ids, ctypes.byref(count))
        if error != 0:
            return []
        main_id = int(cg.CGMainDisplayID())
        displays = []
        for index in range(int(count.value)):
            display_id = int(ids[index])
            bounds = cg.CGDisplayBounds(display_id)
            displays.append(
                DisplayInfo(
                    display_id=display_id,
                    x=float(bounds.origin.x),
                    y=float(bounds.origin.y),
                    width_points=float(bounds.size.width),
                    height_points=float(bounds.size.height),
                    width_pixels=int(cg.CGDisplayPixelsWide(display_id)),
                    height_pixels=int(cg.CGDisplayPixelsHigh(display_id)),
                    is_main=display_id == main_id,
                )
            )
        return displays
    except (AttributeError, OSError, ValueError):
        return []


def main_display() -> DisplayInfo | None:
    displays = list_displays()
    return next((display for display in displays if display.is_main), None) or (
        displays[0] if displays else None
    )


__all__ = ["list_displays", "main_display"]
