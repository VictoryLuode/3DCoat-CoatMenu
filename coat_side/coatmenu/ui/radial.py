"""Geometry shared by the editor and the popup. Angles run clockwise from up."""
from __future__ import annotations

import math

from coatmenu.core.menu_model import POSITION_ANGLES


def directions(items) -> list[float]:
    """Reserve pinned angles first. Resolve collisions without changing the config."""
    angles = [None] * len(items)
    taken = set()
    for index, item in enumerate(items):
        angle = POSITION_ANGLES.get(item.position)
        if angle is not None and angle not in taken:
            angles[index] = angle
            taken.add(angle)
    if not items:
        return []
    # Keep the usual even order wherever possible. Defer collisions so they
    # cannot take an angle that an unaffected auto slot would have used.
    step = 360.0 / len(items)
    for i in range(len(items)):
        if angles[i] is not None:
            continue
        angle = i * step
        if all(abs((a - angle + 180) % 360 - 180) >= min(step * .24, 20) for a in taken):
            angles[i] = angle
            taken.add(angle)
    for i in range(len(items)):
        if angles[i] is not None:
            continue
        ordered = sorted(taken)
        gap, start = max((b - a, a) for a, b in zip(ordered, ordered[1:] + [ordered[0] + 360]))
        angles[i] = (start + gap / 2) % 360
        taken.add(angles[i])
    return angles


def geometry(angles, widths, heights, distance, centre, padding):
    """Smallest common radius separating every pair of axis-aligned slots.

    Two rectangles stop intersecting as soon as either axis clears. Solve for
    that radius directly, including the centre ring and each full inline stack.
    """
    unit = [(math.sin(math.radians(a)), -math.cos(math.radians(a))) for a in angles]
    seen = [(0, 0, centre, centre)]
    for (x, y), w, h in zip(unit, widths, heights):
        for px, py, pw, ph in seen:
            gap_x = ((w + pw) / 2 + padding) / max(1e-8, abs(x - px))
            gap_y = ((h + ph) / 2 + padding) / max(1e-8, abs(y - py))
            distance = max(distance, min(gap_x, gap_y))
        seen.append((x, y, w, h))
    width = max(abs(x * distance) + w / 2 for x, _, w, _ in seen)
    height = max(abs(y * distance) + h / 2 for _, y, _, h in seen)
    return distance, 2 * math.ceil(width + padding), 2 * math.ceil(height + padding)
