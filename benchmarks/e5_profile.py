"""Summarize an E5 cProfile file by phase.

    python benchmarks/e5_profile.py /tmp/e5.prof

The profile is written by ``benchmarks/e5_extension.py`` when
``E5_PROFILE_OUT`` is set.  The percentages are from cProfile, so they are
approximate; the wall-clock numbers come from ``benchmarks/e5_live.py``.
"""

from __future__ import annotations

import pstats
import sys

PUSH = {
    "push",
    "push_many",
    "_as_arrays",
    "_append",
    "_append_many",
    "_push",
    "_push_many",
    "_account_pending",
    "_coerce_value",
    "_take_pending",
    "take",
    "extend",
    "pending_count",
    "_drop_oldest",
    "__len__",
    "len",
    "isfinite",
    "getattr",
    "append",
    "__exit__",
}
BUILD = {
    "_collect",
    "_pump",
    "_build_blocks",
    "_encode_blocks",
    "encode_live_into",
    "encode_live",
    "_copy_doubles",
    "_same_doubles",
    "_prune_one_second",
    "_prune_until",
    "_worst_size",
    "_sync_signals",
    "max",
    "min",
    "get",
}
SEND = {"_send_bytes", "_send_text", "_send_json", "send", "drain", "write_frame", "flush"}


def category(filename: str, function: str) -> str | None:
    if function == "produce" or function == "<genexpr>" or "e5_extension.py" in filename:
        return "make samples"
    if function in PUSH or filename.endswith("signals.py") and "push" in function:
        return "push & store"
    if function in BUILD or filename.endswith("protocol.py"):
        return "build frames"
    if function in SEND or "websockets/" in filename:
        return "websocket send"
    if "asyncio/" in filename:
        return "asyncio"
    return None


def main() -> int:
    stats = pstats.Stats(sys.argv[1])
    rows = stats.stats
    total = sum(row[2] for row in rows.values())
    groups: dict[str, float] = {}

    def caller_category(key) -> str:
        best = None
        for caller, data in rows[key][4].items():
            name = category(caller[0], caller[2])
            if name is not None and (best is None or data[2] > best[0]):
                best = (data[2], name)
        return best[1] if best else "other"

    for key, row in rows.items():
        name = category(key[0], key[2])
        if name is None:
            name = caller_category(key)
        groups[name] = groups.get(name, 0.0) + row[2]

    print(f"total profiled CPU: {total:.3f} s")
    for name, value in sorted(groups.items(), key=lambda item: -item[1]):
        print(f"{name:18s} {value:8.3f} s {100.0 * value / total:5.1f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
