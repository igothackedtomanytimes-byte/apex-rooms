"""Validate the poses a hosted Fern room distributes to other players."""
import math

class PoseGuard:
    def __init__(self):
        self.position = None
        self.updated = 0.
        self.credit = 1.25

    def accepts(self, p, now, reach=1.05, speed=1):
        if not isinstance(p, list) or len(p) != 33:
            return False
        if any(type(x) not in (float, int) or abs(x) > 10000 or not math.isfinite(x) for x in p):
            return False
        if any(x < 0 or x > 1 for x in p[21:]):
            return False
        for i in (0, 7, 14):
            if not .85 <= sum(x*x for x in p[i+3:i+7]) <= 1.15:
                return False
        if any(math.dist(p[:3], p[i:i+3]) > reach for i in (7,14)):
            return False
        if self.position is not None:
            budget = min(2.5*speed, self.credit + max(0, now-self.updated)*10.*speed)
            travel = math.dist(self.position, p[:3])
            if travel > budget:
                return False
            self.credit = budget-travel
        self.position = p[:3]
        self.updated = now
        return True
