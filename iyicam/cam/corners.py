"""Where a toolpath that stops at its corners stops (:attr:`~iyicam.core.document.ToolpathDef.corner_stop`).

A controller that runs with constant velocity (Mach3: G64) begins the next line before it has reached the end of the one it is on: a
corner taken at speed comes out round, and a groove cut to it is too short there. Between lines that go on in nearly the same
direction (a curve written as short lines) that is just what is wanted. So the tool stops only where the path turns, and runs
through everywhere else. Nothing of the path is changed by it, only how the controller goes from one line to the next.
"""
from __future__ import annotations

import math

CORNER_ANGLE = 20.0      # degrees: a turn of at least this is a corner
NEAR = 0.5               # mm: a turn made in several small steps within this length is one corner (a tiny rounding)
TINY = 0.01              # mm: a line this short has no direction to go by (the rounding of its ends is as long)

_COS = math.cos(math.radians(CORNER_ANGLE)) + 1e-9


def corner_stops(segs) -> list[bool]:
    """``segs``: the cutting moves of one stretch without a rapid, as ``(length, direction at its start, direction at its end)``.
    Whether the tool stops at the end of each: at every corner, and at the end of the stretch."""
    n = len(segs)
    out = [False] * n
    if n:
        out[-1] = True
    j = n - 1                                    # (the next move that is long enough to have a direction)
    ahead = [n] * n
    for i in range(n - 2, -1, -1):
        if segs[i + 1][0] >= TINY:
            j = i + 1
            ahead[i] = j
        else:
            ahead[i] = ahead[i + 1]
    for i in range(n - 1):
        if ahead[i] == n:                        # (only specks up to the end)
            out[i] = True
            continue
        if segs[i][0] < TINY:                    # (a speck in a corner: the corner is at both of its ends)
            out[i] = i > 0 and out[i - 1]
            continue
        u = segs[ahead[i]][1]
        back, k = 0.0, i
        while True:
            L, a, b = segs[k]
            if L >= TINY and b[0] * u[0] + b[1] * u[1] + b[2] * u[2] <= _COS:
                out[i] = True
                break
            back += L
            if back > NEAR:
                break
            if L >= TINY and a[0] * u[0] + a[1] * u[1] + a[2] * u[2] <= _COS:
                out[i] = True
                break
            k -= 1
            if k < 0 or out[k]:                  # (the tool stood still there: what is before it does not count)
                break
    return out
