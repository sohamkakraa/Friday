#!/usr/bin/env python3
"""Non-mutating latency benchmark for Python and native Mac observation paths."""

from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from friday.tools.macos_displays import list_displays  # noqa: E402
from friday.tools.macos_permissions import permission_snapshot  # noqa: E402
from friday.tools.native_computer_helper import NativeComputerHelper  # noqa: E402


def measure(callback, iterations: int = 20) -> dict[str, float]:
    samples = []
    for _ in range(iterations):
        started = time.perf_counter()
        callback()
        samples.append((time.perf_counter() - started) * 1000)
    ordered = sorted(samples)
    return {
        "median_ms": round(statistics.median(samples), 3),
        "p95_ms": round(ordered[max(0, int(len(ordered) * 0.95) - 1)], 3),
    }


def main() -> int:
    results: dict[str, object] = {
        "iterations": 20,
        "python_permissions": measure(permission_snapshot),
        "python_displays": measure(list_displays),
    }
    helper = NativeComputerHelper()
    if helper.available:
        try:
            results["native_health"] = measure(lambda: helper.call("health"))
            results["native_displays"] = measure(
                lambda: helper.call("listDisplays")
            )
        finally:
            helper.close()
    else:
        results["native_error"] = "helper binary unavailable"
    print(json.dumps(results, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
