"""Contact visibility for the round maps. Units are Unity world metres."""
from collections import defaultdict
from pathlib import Path
import json
import math
import time


def cells(x1, z1, x2, z2):
    for x in range(math.floor(x1 / 3), math.floor(x2 / 3) + 1):
        for z in range(math.floor(z1 / 3), math.floor(z2 / 3) + 1):
            yield x, z


walls = defaultdict(list)
# [minX, minZ, maxX, maxZ, minY, maxY, optional moving leaf]
for box in json.loads(Path(__file__).with_name("chase_walls.json").read_text()):
    for tile in cells(*box[:4]):
        walls[tile].append(box)

release_times = {}
buttons = ((-46, 1.13, -58.333), (-50, 1.13, -57.667))


def near_release(pose, room):
    if pose is None:
        return False
    return any(pose[31 + side] and math.dist(pose[start:start + 3], button) < .52
               and clear(pose[:3], button, room)
               for button in buttons for side, start in enumerate((7, 14)))


def intersects(x, z, dx, dz, box, height=1.5, rise=0., offset=0.):
    low, high = 0., 1.
    axes = [(x, dx, box[0], box[2]), (z, dz, box[1], box[3])]
    if len(box) >= 6:
        axes.append((height, rise, box[4] + offset, box[5] + offset))
    for start, delta, first, last in axes:
        if abs(delta) < 1.e-7:
            if not first <= start <= last:
                return False
            continue
        a, b = (first - start) / delta, (last - start) / delta
        low = max(low, min(a, b))
        high = min(high, max(a, b))
        if low > high:
            return False
    return True


def clear(actor, target, room=None):
    x, z = actor[0], actor[2]
    u, v = target[0], target[2]
    dx, dz = u - x, v - z
    # Reject distant peers before scanning the few tiles within arm reach.
    if dx * dx + dz * dz > 25:
        return False
    for tile in cells(min(x, u), min(z, v), max(x, u), max(z, v)):
        for box in walls.get(tile, ()):
            lift = 0.
            if len(box) > 6 and box[6] == "bypass" and room in release_times:
                lift = min(2.73, (time.monotonic() - release_times[room]) * 3.4)
            if intersects(x, z, dx, dz, box, actor[1], target[1] - actor[1], lift):
                return False
    return True
