"""Resolve injuries from accepted room poses. Comfort effects are local only."""
import math
from dataclasses import dataclass


def sub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def segment(p, a, b):
    direction = sub(b, a)
    t = sum(x * y for x, y in zip(sub(p, a), direction))
    t = min(1, max(0, t / max(.00001, sum(x * x for x in direction))))
    return math.dist(p, [x + t * y for x, y in zip(a, direction)])


@dataclass
class Pull:
    target: str
    part: int
    hand: int
    at: float
    relative: tuple
    contact: tuple
    spent: bool = False


class MonsterRoom:
    def __init__(self, public_id=None):
        self.public_id = public_id
        self.vitals = {}
        self.forms = {}
        self.wounds = {}
        self.live = {}
        self.grabs = {}
        self.fists = {}

    def forget(self, who):
        self.pause(who)
        self.vitals.pop(who, None)
        self.forms.pop(who, None)
        self.wounds.pop(who, None)

    def pause(self, who):
        self.live.pop(who, None)
        self.fists.pop(who, None)
        self.grabs.pop(who, None)
        for owner, g in list(self.grabs.items()):
            if g.target == who:
                self.grabs.pop(owner, None)

    def damage(self, who, now):
        bits, end = self.wounds.get(who, (0, 0))
        if now >= end:
            self.wounds.pop(who, None)
            return 0
        return bits

    def _state(self, target, now):
        if target not in self.vitals:
            self.vitals[target] = dict(values=[0] * 4, blood=100., stability=100.,
                leak=0., bleed_end=0., updated=now, wake=0., fatal=False, seq=0, region=0,
                force=0., stretch=0., touch=now, hit=-10.)
        return self.vitals[target]

    def _advance(self, who, now):
        v = self.vitals.get(who)
        if not v:
            return
        previous = v['updated']
        # Integrate by wall clock, regardless of the number of peers taking snapshots.
        flowing = max(0, min(now, v['bleed_end']) - previous)
        if flowing and not v['wake'] and v['blood'] - flowing * v['leak'] <= 35:
            down_at = previous + max(0., v['blood'] - 35) / v['leak']
            v.update(wake=down_at + 8, stability=0., force=0.)
        if v['wake']:
            flowing = min(flowing, max(0, v['wake'] - previous))
        v['blood'] = max(0., v['blood'] - flowing * v['leak'])
        v['updated'] = now
        if now >= v['bleed_end']:
            v['leak'] = 0.
        if v['blood'] <= 15:
            v['fatal'] = True
        if v['wake'] and now >= v['wake']:
            self.wounds.pop(who, None)
            if v['fatal']:
                self.vitals.pop(who)
                return
            # A knockout wears off in place. Keep a fraction of the injuries.
            v.update(values=[n // 2 for n in v['values']], blood=max(65., v['blood']),
                     stability=75., leak=0., bleed_end=0., wake=0., stretch=0.,
                     force=0., hit=now, seq=v['seq'] + 1)
        if not v['wake']:
            rest = max(0, now - max(previous, v['hit'] + 2))
            v['stability'] = min(100., v['stability'] + rest * 16)
            if not v['leak'] and now - max(v['hit'], v['touch']) >= 30:
                self.vitals.pop(who)
                self.wounds.pop(who, None)

    def snapshot(self, who, now):
        self._advance(who, now)
        v = self.vitals.get(who)
        if not v:
            return None
        state = dict(values=v['values'][:], blood=math.ceil(v['blood']),
                    stability=round(v['stability']), down=bool(v['wake']), dead=v['fatal'],
                    seq=v['seq'], region=v['region'], force=v['force'],
                    stretch=v['stretch'] if now - v['touch'] < .28 else 0)
        if "contact" in v:
            state.update(localized=True, contact=v["contact"])
        if "tear" in v and self.damage(who, now) & v["tear"]["part"]:
            state.update(v["tear"])
        return state

    @staticmethod
    def region(bit):
        if bit == 1:
            return 0
        if bit in (2, 64, 256):
            return 2
        if bit in (4, 128, 512):
            return 3
        return 1

    def _injure(self, target, region, strength, now, torn=0):
        v = self._state(target, now)
        v.pop("contact", None)
        v.update(hit=now, region=region, force=min(1., strength / 24),
                 seq=v['seq'] + 1, stretch=0.)
        trauma = max(1, round(strength * (1.25 if region == 0 else 1)))
        v['values'][region] = min(100, v['values'][region] + trauma)
        weight = (2.2, 1.5, .85, .85)[region]
        v['stability'] = max(0., v['stability'] - weight * strength)
        if torn or v['values'][region] >= 32:
            rate = 1.8 if torn else .6
            v.update(leak=min(4., v['leak'] + rate), bleed_end=now + 24)
        total = sum(v['values'])
        if torn & 9 or total >= 160 or v['values'][0] >= 85:
            v['fatal'] = True
        if torn:
            self.wounds[target] = (self.damage(target, now) | torn, now + 8)
        if v['fatal'] or v['stability'] <= 0 or total >= 95 or v['values'][0] >= 65:
            v.update(wake=now + 8, stability=0.)
        return v

    def hit(self, target, region, velocity, form, now):
        self._advance(target, now)
        v = self._state(target, now)
        if now - v['hit'] < .20 or v['wake']:
            return False
        mass = (.88, 1.30, 1.45)[form]
        resistance = 1.38 if self.forms.get(target) else 1.
        strength = min(40., .5 * mass * velocity**2 / resistance)
        self._injure(target, region, strength, now)
        return True

    def anchors(self, who, p):
        # Match FernMonsterBody.Pose: the camera tracks the eyes, not the
        # centre of the skull. Only the neck uses the full view rotation.
        x, y, z, w = p[3:7]
        look = (2*(x*z+w*y), 2*(y*z-w*x), 1-2*(x*x+y*y))
        norm = math.hypot(look[0], look[2])
        front = (look[0]/norm, 0., look[2]/norm) if norm > .001 else (0., 0., 1.)
        right = (front[2], 0., -front[0])
        large = bool(self.forms.get(who))
        if large:
            up = (2*(x*y-w*z), 1-2*(x*x+z*z), 2*(y*z+w*x))
            head = [a-.18*f-.085*u for a, f, u in zip(p, look, up)]
            neck = [a-.293*f-.307*u for a, f, u in zip(p, look, up)]
            chest = [a-.025*f for a, f in zip(neck, front)]
            chest[1] -= .28
            shoulder = [a-.105*f for a, f in zip(neck, front)]
            shoulder[1] -= .067
        else:
            head = p[:3]
            chest = (p[0], p[1]-.24, p[2])
            shoulder = [a-.086*f for a, f in zip(p, front)]
            shoulder[1] -= .145
        width = .365 if large else .155
        shoulders = [[a+s*width*b for a, b in zip(shoulder, right)] for s in (-1, 1)]
        return large, head, chest, shoulders, front

    @staticmethod
    def _swing_path(last, p, form, now, swings):
        """Accept short, ordered hand paths. The host still selects contact and damage."""
        if not last or not isinstance(swings, list) or len(swings) > 64 or len(swings) % 8:
            return []
        gap = now - last[2]
        if gap < .04 or gap > .45:
            return []
        path = []
        previous_age = .46
        for at in range(0, len(swings), 8):
            row = swings[at:at+8]
            if any(type(v) not in (float, int) or not -64 <= v <= 64 for v in row):
                return []
            age, flags = row[0], int(row[7])
            if not 0 <= age < previous_age or not 0 <= flags <= 63 or flags != row[7]:
                return []
            previous_age = age
            # Packet transit times fluctuate. Use the part inside this pose interval.
            if age > gap - .012:
                continue
            frame = list(p)
            for j in range(3):
                frame[j] += (last[1][j] - p[j]) * (age / gap)
            for side in range(2):
                offset = row[1+3*side:4+3*side]
                if math.hypot(*offset) > (1.85 if form else 1.05):
                    return []
                frame[31+side] = int(bool(flags & (1 << side)))
                frame[21+3*side] = int(bool(flags & (4 << side)))
                frame[22+3*side] = int(bool(flags & (20 << side)))
                for j in range(3):
                    frame[7+7*side+j] = frame[j] + offset[j]
            path.append((now - age, frame))
        return path

    @staticmethod
    def _fist(p, i, missing):
        return (p[31+i] >= .5 and p[22+3*i] >= .46 and p[21+3*i] >= .45
                and not missing & (258 << i))

    @staticmethod
    def local_contact(hit, shoulders, front):
        x, y, z = (h - (l+r)*.5 for h,l,r in zip(hit,*shoulders))
        return dict(x=round(x*front[2]-z*front[0], 3), y=round(y, 3),
                    z=round(x*front[0]+z*front[2], 3))

    def _strike(self, targets, old, p, missing_hand, dt, now):
        best = None
        for i in range(2):
            if not self._fist(p, i, missing_hand) or old[31 + i] < .5:
                continue
            hand = p[7 + 7*i:10 + 7*i]
            prev = old[7 + 7*i:10 + 7*i]
            # Running, teleports and tracking jumps must not count as punches.
            travel = math.dist(prev, hand)
            motion = math.dist(sub(hand, p[:3]), sub(prev, old[:3]))
            speed = min(travel, motion) / dt
            if speed < 1.40 or motion > 14 * dt or travel > 1.65:
                continue
            for target, v in targets.items():
                if math.dist(hand, v[:3]) > travel + (2.0 if self.forms.get(target) else 1.2):
                    continue
                missing = self.damage(target, now)
                large, head, chest, shoulders, front = self.anchors(target, v)
                near_front = sum(a*b for a, b in zip(sub(prev, chest), front)) >= 0
                zones = [(1, head, .30 if large else .16),
                         (16 if near_front else 32, chest, .35 if large else .19)]
                for side in range(2):
                    if v[31 + side] >= .5 and not missing & (2 << side):
                        shoulder = shoulders[side]
                        wrist = v[7 + 7*side:10 + 7*side]
                        steps = max(1, math.ceil(math.dist(shoulder, wrist) / .15))
                        for step in range(steps+1):
                            arm = tuple(a + (b-a)*step/steps for a, b in zip(shoulder, wrist))
                            zones.append((64 << side, arm, .16 if large else .12))
                for bit, centre, radius in zones:
                    dist = segment(centre, prev, hand)
                    if dist > radius or math.dist(prev, centre) - dist <= .035:
                        continue
                    if best is None or dist < best[0]:
                        direction = [d/travel for d in sub(hand, prev)]
                        along = sum(a*b for a,b in zip(sub(centre, prev), direction))
                        edge = along - math.sqrt(max(0, radius*radius-dist*dist))
                        hit = (a + d*min(travel, max(0, edge)) for a,d in zip(prev, direction))
                        best = (dist, target, bit, i, speed, self.local_contact(hit, shoulders, front))
        return best

    def observe(self, who, room, p, form, now, enabled=True, immune=frozenset(), swings=None):
        last = self.live.get(who)
        if last and last[0] != room:
            self.forget(who)
            last = None
        if last and (now - last[2] > .45 or math.dist(last[1][:3], p[:3]) > 1.65
                     or self.forms.get(who) != form):
            self.pause(who)
            last = None
        self.forms[who] = form
        self.live[who] = (room, p, now)
        if not enabled or who in immune:
            self.vitals.pop(who, None)
            self.wounds.pop(who, None)
        self._advance(who, now)
        missing = self.damage(who, now)
        g = self.grabs.get(who)
        closed = [p[31+i] >= .5 and p[22+3*i] >= (.35 if g and i == g.hand else .46)
                  and not missing & (258 << i) for i in range(2)]
        if not enabled or (self.vitals.get(who) or {}).get("wake"):
            self.fists.pop(who, None)
            self.grabs.pop(who, None)
            return
        path = self._swing_path(last, p, form, now, swings) if swings else []
        path.append((now, p))
        # Release grip after a fist before this hand can grab. Letting go of
        # trigger first while withdrawing should never pull the target apart.
        fists = self.fists.get(who, 0)
        for i in range(2):
            if not closed[i]:
                fists &= ~(1 << i)
            elif any(self._fist(frame, i, missing) for _, frame in path):
                fists |= 1 << i
        self.fists[who] = fists
        if len(path) == 1 and not any(closed):
            self.grabs.pop(who, None)
            return
        targets = {}
        for target, (lobby, v, seen) in self.live.items():
            if target == who or target in immune or lobby != room or now - seen > .45:
                continue
            self._advance(target, now)
            if not (self.vitals.get(target) or {}).get("wake"):
                targets[target] = v
        palms = (p[7:10], p[14:17])
        pulling = [closed[i] and not fists & (1 << i) for i in range(2)]
        interrupted = g and any(frame[31+g.hand] < .5 or frame[22+3*g.hand] < .35
                                for _, frame in path[:-1])
        if g and (interrupted or not pulling[g.hand]):
            self.grabs.pop(who, None)
            pulling[g.hand] = pulling[g.hand] and p[22+3*g.hand] >= .46
            g = None
        if last:
            old, stamp = last[1], last[2]
            impact = None
            for t, frame in path:
                dt = t - stamp
                if dt < .012:
                    continue
                if dt <= .34:
                    strike = self._strike(targets, old, frame, missing, dt, now)
                    if strike and (impact is None or strike[0] < impact[0]):
                        impact = strike
                old, stamp = frame, t
            if impact:
                _, target, bit, i, speed, point = impact
                region = self.region(bit)
                if self.hit(target, region, speed, form, now):
                    self.vitals[target]["contact"] = point
                    if bit != 1 and self.vitals[target]['values'][region] >= 32:
                        self.wounds[target] = (self.damage(target, now) | bit, now + 8)
                return
        # A long round trip can hide the instant the grip closed. Check
        # consecutive tracked samples ending at this pose, up to 240 ms.
        if not g and any(pulling):
            held = pulling[:]
            for t, frame in reversed(path[:-1]):
                if now - t > .24:
                    break
                for side in range(2):
                    pos = frame[7+7*side:10+7*side]
                    held[side] = (held[side] and frame[31+side] >= .5 and frame[22+3*side] >= .46
                                  and math.dist(pos, palms[side]) <= .04 + 8*(now-t))
                if not any(held):
                    break
                candidate = self._acquire(frame, targets, held, now)
                if candidate:
                    candidate.at = t
                    g = candidate
            if g:
                self.grabs[who] = g
        if g:
            if g.spent:
                return
            v = targets.get(g.target)
            required = g.part | (2 if g.part == 256 else 4 if g.part == 512 else 0)
            if v is None or now - g.at > 4.0 or self.damage(g.target, now) & required:
                g.spent = True
                return
            hand, off = palms[g.hand], 1 - g.hand
            large, head, chest, shoulders, front = self.anchors(g.target, v)
            braced = pulling[off] and math.dist(palms[off], chest) <= (.60 if large else .45)
            # Player motion and the victim walking away cannot supply pull force.
            separation = sub(sub(hand, v[:3]), g.contact)
            movement = sub(sub(hand, p[:3]), g.relative)
            distance = math.hypot(*separation)
            if distance > 1.45 or math.hypot(*movement) > 1.45:
                g.spent = True
                return
            alignment = sum(a*b for a,b in zip(movement, separation)) / max(.001, distance)
            travel = min(distance, max(0., alignment))
            region = self.region(g.part)
            vhit = self._state(g.target, now)
            threshold = .075 if braced else .115
            vhit.update(stretch=min(1, travel/threshold), touch=now, region=region)
            if now - g.at < .07 or travel < threshold:
                return
            if g.part in (1, 8):
                centre = head if g.part == 1 else chest
                if math.dist(hand, centre) <= math.dist(g.contact, sub(centre, v[:3])) + .035:
                    return
            bits = g.part
            self._injure(g.target, region, 19 if bits >= 256 else 32, now, torn=bits)
            hit = (x+y for x,y in zip(v[:3], g.contact))
            vhit["contact"] = self.local_contact(hit, shoulders, front)
            if self.public_id:
                vhit["tear"] = dict(actor=self.public_id(who), hand=g.hand, part=bits,
                                    rear=bits == 8 and sum(a*b for a,b in zip(sub(hand,chest), front)) < 0)
            g.spent = True
            return

        if any(pulling):
            chosen = self._acquire(p, targets, pulling, now)
            if chosen:
                self.grabs[who] = chosen

    def _acquire(self, p, targets, pulling, now):
        palms = (p[7:10], p[14:17])
        best = .24
        chosen = None
        for target, v in targets.items():
            if math.dist(p[:3], v[:3]) > 4.0:
                continue
            missing = self.damage(target, now)
            large, head, chest, shoulders, _ = self.anchors(target, v)
            for i, hand in enumerate(palms):
                if not pulling[i]:
                    continue
                for bit in (256, 512, 1, 2, 4, 8):
                    if missing & bit:
                        continue
                    if bit == 1:
                        distance = math.dist(hand, head) - (.10 if large else 0.)
                    elif bit >= 256:
                        k = int(bit == 512)
                        if missing & (2 << k) or v[31+k] < .5:
                            continue
                        distance = math.dist(hand, v[7+7*k:10+7*k])
                        if distance > (.145 if large else .10):
                            continue
                        distance -= .055
                    elif bit == 8:
                        distance = math.dist(hand, chest) + (-.13 if large else .012)
                    else:
                        k = int(bit == 4)
                        if v[31+k] < .5:
                            continue
                        distance = segment(hand, shoulders[k], v[7+7*k:10+7*k])
                        if distance > (.20 if large else .15):
                            continue
                    if distance < best:
                        best = distance
                        chosen = Pull(target, bit, i, now, sub(hand, p[:3]), sub(hand, v[:3]))
        return chosen
