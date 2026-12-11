"""Resolve injuries from accepted room poses. Comfort effects are local only."""
import math
from body_contact import sub, dot, local, middle, packet, unit, along, cut_descriptor
from chase import sweep_body
from dataclasses import dataclass
from chase import clear


# Matching offline/LAN tuning lives in FernVital.
CRUSH_ENERGY = 42.
CRUSH_SECONDS = .70
CRUSH_COOLDOWN = 3.
CRUSH_TRAVEL = .11

HEAD, LEFT, RIGHT, CHEST = 1, 2, 4, 8
WAIST, RIB_L, RIB_R, HEART, LUNG_L, LUNG_R = 1024, 2048, 4096, 8192, 16384, 32768
CRUSH = 65536                   # active gesture only, never a missing section
BODY = 131072                    # moving, non-damaging torso grip
SEVERE = LEFT | RIGHT | LUNG_L | LUNG_R
FATAL = HEAD | WAIST | HEART
CHEST_PARTS = {
    RIB_L: (-.053, -.110, .097), RIB_R: (.053, -.110, .097),
    HEART: (0, -.160, .070),
    LUNG_L: (-.054, -.106, .060), LUNG_R: (.054, -.106, .060)
}
ENERGY = {CHEST: 16, RIB_L: 6, RIB_R: 6, LUNG_L: 18, LUNG_R: 18}


def pose_reach(form):
    if form == 4:
        return 2.60
    return 1.85 if form else 1.05


def wrist_offset(pose, hand, vector, inverse=False):
    start = 10 + hand * 7
    x, y, z, w = pose[start:start+4]
    norm = math.sqrt(x*x + y*y + z*z + w*w)
    if norm < .001:
        return vector
    sign = -1 if inverse else 1
    x, y, z, w = x*sign/norm, y*sign/norm, z*sign/norm, w/norm
    a, b, c = vector
    u, v, t = 2*(y*c-z*b), 2*(z*a-x*c), 2*(x*b-y*a)
    return (a+w*u+y*t-z*v, b+w*v+z*u-x*t, c+w*t+x*v-y*u)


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
    span: float = 0.
    pressure_since: float = None
    region: int = 1
    carry_offset: tuple = (0., 0., 0.)
    launch: tuple = ()
    launch_at: float = 0.


class MonsterRoom:
    def __init__(self, public_id=None):
        self.public_id = public_id
        self.vitals = {}
        self.forms = {}
        self.joints = {}
        self.wounds = {}
        self.live = {}
        self.grabs = {}
        self.reach_until = {}
        self.fists = {}
        self.crush_ready = {}
        self.throws = {}
        self.launch_seq = 0

    def forget(self, who):
        self.pause(who)
        self.vitals.pop(who, None)
        self.forms.pop(who, None)
        self.wounds.pop(who, None)
        self.crush_ready.pop(who, None)

    def _release(self, who):
        self.grabs.pop(who, None)
        for owner, g in list(self.grabs.items()):
            if g.target == who:
                self.grabs.pop(owner, None)

    def pause(self, who):
        self.throws.pop(who,None)
        self.vitals.get(who,{}).pop("launch_at",None)
        for target,event in list(self.throws.items()):
            if event[1]==who:
                self.throws.pop(target,None)
                self.vitals.get(target,{}).pop("launch_at",None)
        self.reach_until.pop(who, None)
        self.live.pop(who, None)
        self.joints.pop(who, None)
        self.fists.pop(who, None)
        self._release(who)

    def suspend(self, who, until):
        # Release transient input, but leave a stationary, vulnerable target
        # during a short, authenticated reconnect window. pause clears it on return.
        entry = self.live.get(who)
        self.pause(who)
        if entry:
            room, p, _ = entry
            still = p[:]
            still[21:27] = [0] * 6
            self.live[who] = (room, still, until)

    def damage(self, who, now):
        bits, end = self.wounds.get(who, (0, 0))
        if now >= end:
            self.wounds.pop(who, None)
            return self.vitals.get(who, {}).get("cut_mask", 0)
        return bits | self.vitals.get(who, {}).get("cut_mask", 0)

    def _state(self, target, now):
        if target not in self.vitals:
            self.vitals[target] = dict(values=[0] * 4, blood=100., stability=100.,
                leak=0., bleed_end=0., updated=now, wake=0., fatal=False, seq=0, region=0,
                force=0., stretch=0., touch=now, hit=-10.,
                blows=0, chest_energy=0.)
        return self.vitals[target]

    def _advance(self, who, now):
        v = self.vitals.get(who)
        if not v:
            return
        event=self.throws.get(who)
        if event and now>=event[0]:
            self.throws.pop(who,None)
            _,owner,pose,contact,region,normal,speed,form=event
            if not v['wake'] and who in self.live:
                self._injure(who,region,min(40.,speed*speed*.75),now)
                self.impact(who,pose,contact,region,normal,speed,form,now)
        previous = v['updated']
        # Integrate by wall clock, regardless of the number of peers taking snapshots.
        flowing = max(0, min(now, v['bleed_end']) - previous)
        if flowing and not v['wake'] and v['blood'] - flowing * v['leak'] <= 35:
            down_at = previous + max(0., v['blood'] - 35) / v['leak']
            v.update(wake=down_at + 8, stability=0., force=0.)
            self._release(who)
        if v['wake']:
            flowing = min(flowing, max(0, v['wake'] - previous))
        v['blood'] = max(0., v['blood'] - flowing * v['leak'])
        v['updated'] = now
        if now >= v['bleed_end']:
            v['leak'] = 0.
        if v['blood'] <= 15 and not v['fatal']:
            v['fatal'] = True
            v['wake'] = max(v['wake'], now + 4)
        if v['wake'] and now >= v['wake']:
            if v['fatal']:
                self.wounds.pop(who, None)
                self.vitals.pop(who)
                return
            # A knockout is not a respawn. Keep the opened chest and limb injuries.
            if not v.get('cuts') and not self.damage(who, now) & (SEVERE | CHEST):
                self.wounds.pop(who, None)
                v.update(blood=max(65., v['blood']), leak=0., bleed_end=0.)
            v.update(values=[n // 2 for n in v['values']],
                     stability=75., wake=0., stretch=0.,
                     force=0., hit=now, seq=v['seq'] + 1)
        if not v['wake']:
            rest = max(0, now - max(previous, v['hit'] + 2))
            v['stability'] = min(100., v['stability'] + rest * 16)
            if not v.get('cuts') and not v['leak'] and now - max(v['hit'], v['touch']) >= 30:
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
                    stretch=0, eaten=v.get("eaten",0), eater=v.get("eater",""), burst=v.get("burst",False), puncture=v.get("puncture",False))
        if "launch_at" in v and 0<=now-v["launch_at"]<1.1:
            state.update(tossSeq=v["launch_seq"],tossVelocity=packet(v["launch_velocity"]),tossAge=round(now-v["launch_at"],3),tossOrigin=packet(v["launch_origin"]),
                         tossDuration=v["launch_duration"],tossStops=v["launch_stops"])
        if v.get("cuts"):
            state["cuts"] = list(v["cuts"])
            state["cutMask"] = v.get("cut_mask", 0)
        if "contact" in v:
            state.update(localized=True, contact=v["contact"])
        if "tear" in v and self.damage(who, now) & v["tear"]["part"]:
            state.update(v["tear"])
        if now - v["touch"] < .40:
            holder = v.get("held_by")
            grab = self.grabs.get(holder)
            if grab and grab.target == who and not grab.spent and not v['wake']:
                state.update(holder=self.public_id(holder) if self.public_id else holder,
                             holdHand=grab.hand, holdPart=grab.part, grip=packet(grab.contact),
                             carryOffset=packet(wrist_offset(self.live[holder][1], grab.hand, grab.carry_offset)),
                             wristOffset=packet(grab.carry_offset), wristCarry=grab.part == BODY,
                             direction=v["direction"], stretch=v["stretch"])
        if "crusher" in v and now < self.crush_ready.get(v["crusher"], 0):
            crusher = v["crusher"]
            state.update(crusher=self.public_id(crusher) if self.public_id else crusher,
                         crushLeft=round(self.crush_ready[crusher]-now, 2))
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
        v.pop("puncture", None)
        v.pop("eaten", None)
        v.pop("eater", None)
        v.update(hit=now, region=region, force=min(1., strength / 24),
                 seq=v['seq'] + 1, stretch=0.)
        trauma = max(1, round(strength * (1.25 if region == 0 else 1)))
        v['values'][region] = min(100, v['values'][region] + trauma)
        weight = (2.2, 1.5, .85, .85)[region]
        v['stability'] = max(0., v['stability'] - weight * strength)
        if torn or v['values'][region] >= 32:
            rate = 3. if torn & SEVERE else .5 if torn else .6
            v.update(leak=min(4., v['leak'] + rate),
                     bleed_end=max(v['bleed_end'], now + (32 if torn & SEVERE else 24)))
        total = sum(v['values'])
        if torn & FATAL or total >= 160 or v['values'][0] >= 85:
            v['fatal'] = True
        if torn:
            self._mark(target, torn, now)
        if v['fatal'] or v['stability'] <= 0 or total >= 95 or v['values'][0] >= 65:
            v.update(wake=now + 8, stability=0.)
            self._release(target)
        return v

    def _mark(self, target, bits, now):
        combined = self.damage(target, now) | bits
        self.wounds[target] = (combined, math.inf if combined & (SEVERE | CHEST) else now + 8)

    def hit(self, target, region, velocity, form, now, bit=0):
        self._advance(target, now)
        v = self._state(target, now)
        if now - v['hit'] < .20 or v['wake']:
            return False
        mass = (.88, 1.30, 1.45, 1.82, 1.30, 1.60)[form]
        resistance = 1.38 if self.forms.get(target) else 1.
        strength = min(40., .5 * mass * velocity**2 / resistance)
        if self.forms.get(target) == 3:
            strength *= .75
        strength = max(11. if not self.forms.get(target) else 4., strength)
        if not self.forms.get(target):
            v['punches'] = v.get('punches', 0) + 1
            if v['punches'] >= 3:
                v['fatal'] = True
        opening = 0
        if form and bit == 16 and strength >= 10 and not self.damage(target, now) & CHEST:
            v['blows'] += 1
            v['chest_energy'] += strength
            if v['blows'] >= 2 and v['chest_energy'] >= 32:
                opening = CHEST
        self._injure(target, region, strength, now, opening)
        return True

    @staticmethod
    def crush_speed(form):
        return 3.65 if form==5 else 4.8

    def segments(self,who,p):
        _,head,chest,shoulders,_=self.anchors(who,p)
        yield 0,head,head,.155
        yield 1,(chest[0],chest[1]-.12,chest[2]),middle(*shoulders),.17
        for side in range(2):
            if p[31+side]<.5 or self.damage(who,self.live.get(who,(None,None,0))[2])&(2<<side):continue
            wrist=p[7+7*side:10+7*side]
            arm=self._arm(who,side,shoulders[side],wrist)
            if len(arm)==1:
                elbow=middle(shoulders[side],wrist)
                arm=((shoulders[side],elbow),(elbow,wrist))
            for j,(a,b) in enumerate(arm):yield 2+side*2+j,a,b,.083

    def impact(self,who,pose,point,region,normal,speed,form,now):
        v=self.vitals[who];cuts=v.setdefault("cuts",[])
        if len(cuts)>=6:return
        candidates=[]
        for link,a,b,r in self.segments(who,pose):
            if (0,1,2,2,3,3)[link]!=region:continue
            d=sub(b,a);u=max(0.,min(1.,dot(sub(point,a),d)/max(1.e-8,dot(d,d))))
            candidates.append((math.dist(point,along(a,b,u)),link,a,b,u))
        if not candidates:return
        _,link,a,b,u=min(candidates,key=lambda entry:entry[0])
        _,_,_,shoulders,front=self.anchors(who,pose)
        from body_contact import cut_frame
        frame=cut_frame(a,b,front,link>=2)
        cut=cut_descriptor(link,a,b,u,point,normal,(0,0,0),front,v['seq'])
        cut.update(crush=True,radius=round(min(.14,.072+.013*max(0,speed-self.crush_speed(form))),3),
                   normal=packet(tuple(dot(normal,axis) for axis in frame)))
        cuts.append(cut);v["contact"]=self.local_contact(point,shoulders,front)
        v.update(leak=min(4.,v['leak']+.8),bleed_end=max(v['bleed_end'],now+18))

    @staticmethod
    def hand_velocity(last,pose,hand,now):
        dt=now-last[2];i=7+hand*7;old=last[1]
        if not .012<=dt<=.16 or old[31+hand]<.5 or pose[31+hand]<.5:return None
        motion=sub(pose[i:i+3],old[i:i+3]);relative=sub(motion,sub(pose[:3],old[:3]))
        speed=min(math.hypot(*motion),math.hypot(*relative))/dt
        if speed>12.5:return None
        return tuple(x*min(8.,speed) for x in unit(motion))

    def start_throw(self,who,g,last,p,pose,room,now):
        velocity=self.hand_velocity(last,p,g.hand,now)
        if (not velocity or math.hypot(*velocity)<1.6) and now-g.launch_at<.12:velocity=g.launch
        if not velocity or math.hypot(*velocity)<1.6:return
        v=self._state(g.target,now);self.launch_seq+=1
        v.update(launch_seq=self.launch_seq,launch_at=now,launch_velocity=velocity,launch_origin=pose[:3],
                 launch_duration=1.,launch_stops=False,held_by=None)
        probes=[]
        for link,a,b,r in self.segments(g.target,pose):
            for u in ((.5,) if link==0 else (.12,.55,.95)):
                probes.append((along(a,b,u),r,(0,1,2,2,3,3)[link]))
        result=sweep_body(probes,velocity,room)
        if result:
            dt,point,region,normal,speed=result
            v.update(launch_duration=round(dt,4),launch_stops=True)
            if speed>=self.crush_speed(self.forms.get(who)):
                self.throws[g.target]=(now+dt,who,pose[:],point,region,normal,speed,self.forms.get(who,0))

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
            if self.forms.get(who)==4:
                neck = [a-.145*f for a,f in zip(neck,front)]
                neck[1] -= .768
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
        if who in self.joints:
            shoulders = self.joints[who][:2]
            offset = sub(middle(*shoulders), shoulder)
            chest = tuple(x+y for x, y in zip(chest, offset))
        return large, head, chest, shoulders, front

    def _pose_joints(self, who, p, joints):
        # Optional millimetre offsets from the eyes. A crouched, reaching
        # avatar can move the shoulders and bend the elbows substantially.
        self.joints.pop(who, None)
        if not isinstance(joints, list) or len(joints) != 12:
            return
        limit = pose_reach(self.forms.get(who)) * 1000
        if any(type(x) is not int or abs(x) > limit for x in joints):
            return
        large, _, _, expected, _ = self.anchors(who, p)
        size = 1.8 if large else 1.
        points = [tuple(p[k] + joints[i+k]*.001 for k in range(3)) for i in range(0, 12, 3)]
        if not .20*size <= math.dist(*points[:2]) <= .53*size:
            return
        for i in range(2):
            if (math.dist(points[i], expected[i]) > .20*size
                    or not .10*size <= math.dist(points[i], points[2+i]) <= .57*size
                    or p[31+i] >= .5 and math.dist(points[2+i], p[7+7*i:10+7*i]) > .66*size):
                return
        self.joints[who] = points

    def _arm(self, who, side, shoulder, wrist):
        if who in self.joints:
            elbow = self.joints[who][2+side]
            return ((shoulder, elbow), (elbow, wrist))
        return ((shoulder, wrist),)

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
                if math.hypot(*offset) > pose_reach(form):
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
        return packet(local(sub(hit, middle(*shoulders)), front))

    def _strike(self, targets, old, p, missing_hand, dt, now, room, form):
        best = None
        for i in range(2):
            if p[31+i]<.5 or old[31+i]<.5 or missing_hand & (258<<i):
                continue
            hand = p[7 + 7*i:10 + 7*i]
            prev = old[7 + 7*i:10 + 7*i]
            # Running, teleports and tracking jumps must not count as punches.
            travel = math.dist(prev, hand)
            motion = math.dist(sub(hand, p[:3]), sub(prev, old[:3]))
            speed = min(travel, motion) / dt
            if not self._fist(p,i,missing_hand) and (not form or speed<self.crush_speed(form)):
                continue
            if speed < .90 or motion > 14 * dt or travel > 1.65:
                continue
            if room.startswith("hunt/") and (not clear(prev, hand, room) or not clear(p[:3], hand, room)):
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
                        for start, end in self._arm(target, side, shoulder, wrist):
                            steps = max(1, math.ceil(math.dist(start, end) / .15))
                            for step in range(steps+1):
                                arm = tuple(a + (b-a)*step/steps for a, b in zip(start, end))
                                zones.append((64 << side, arm, .16 if large else .12))
                for bit, centre, radius in zones:
                    dist = segment(centre, prev, hand)
                    if dist > radius or math.dist(prev, centre) - dist <= .019:
                        continue
                    if best is None or dist < best[0]:
                        if room.startswith("hunt/") and not clear(hand, v[:3], room):
                            continue
                        direction = [d/travel for d in sub(hand, prev)]
                        along = sum(a*b for a,b in zip(sub(centre, prev), direction))
                        edge = along - math.sqrt(max(0, radius*radius-dist*dist))
                        hit = (a + d*min(travel, max(0, edge)) for a,d in zip(prev, direction))
                        best = (dist, target, bit, i, speed, tuple(hit), tuple(-d for d in direction))
        return best

    def observe(self, who, room, p, form, now, enabled=True, immune=frozenset(), swings=None, joints=None):
        last = self.live.get(who)
        if last and last[0] != room:
            self.forget(who)
            last = None
        if last and (now - last[2] > .45 or math.dist(last[1][:3], p[:3]) > 1.65
                     or self.forms.get(who) != form):
            self.pause(who)
            last = None
        self.forms[who] = form
        self._pose_joints(who, p, joints if enabled else None)
        self.live[who] = (room, p, now)
        if not enabled or who in immune:
            self.throws.pop(who,None)
            self.vitals.pop(who, None)
            self.wounds.pop(who, None)
        self._advance(who, now)
        missing = self.damage(who, now)
        g = self.grabs.get(who)
        closed = [p[31+i] >= .5 and p[22+3*i] >= (.35 if g and i == g.hand else .46)
                  and not missing & (258 << i) for i in range(2)]
        if form in (3, 4) and p[26] > .5:
            self.reach_until.pop(who, None)
            self.grabs.pop(who, None)
            return
        if not enabled or (self.vitals.get(who) or {}).get("wake"):
            self.reach_until.pop(who, None)
            self.fists.pop(who, None)
            self._release(who)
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
        targets = {}
        for target, (lobby, v, seen) in self.live.items():
            if target == who or target in immune or lobby != room or now - seen > .45:
                continue
            if math.dist(p[:3], v[:3]) > 5 or room.startswith("hunt/") and not clear(p[:3], v[:3], room):
                continue
            self._advance(target, now)
            if not (self.vitals.get(target) or {}).get("wake"):
                targets[target] = v
        palms = (p[7:10], p[14:17])
        pulling = [bool(form) and closed[i] and not fists & (1 << i) for i in range(2)]
        required = (0, 1) if g and g.part in (CRUSH, WAIST) else (g.hand,) if g else ()
        if g and any(not pulling[i] or any(frame[31+i] < .5 or frame[22+3*i] < .35
                                            for _, frame in path[:-1]) for i in required):
            if (g.part==BODY and last and p[31+g.hand]>=.5 and p[22+3*g.hand]<.35
                    and p[21+3*g.hand]<.45 and g.target in targets and now-g.at>=.12):
                self.start_throw(who,g,last,p,targets[g.target],room,now)
            self.grabs.pop(who, None)
            g = None
            # The releasing hand cannot also punch the carried player this frame.
            return
        if last and not g:
            old, stamp = last[1], last[2]
            impact = None
            for t, frame in path:
                dt = t - stamp
                if dt < .012:
                    continue
                if dt <= .34:
                    strike = self._strike(targets, old, frame, missing, dt, now, room, form)
                    if strike and (impact is None or strike[0] < impact[0]):
                        impact = strike
                old, stamp = frame, t
            if impact:
                _, target, bit, i, speed, point, normal = impact
                region = self.region(bit)
                if self.hit(target, region, speed, form, now, bit):
                    pose=targets[target];_,_,_,shoulders,front=self.anchors(target,pose)
                    self.vitals[target]["contact"]=self.local_contact(point,shoulders,front)
                    if form and speed>=self.crush_speed(form):self.impact(target,pose,point,region,normal,speed,form,now)
                    if form and bit != 1 and self.vitals[target]['values'][region] >= 32:
                        self._mark(target, bit, now)
                return
        # Keep the initial squeeze armed briefly, so contact can arrive a
        # few network samples later. Fists never arm this window.
        pending = self.reach_until.setdefault(who, [0., 0.])
        for i in range(2):
            if not pulling[i]:
                pending[i] = 0.
            elif (not last or last[1][31+i] < .5 or last[1][22+3*i] < .46
                  or any(frame[22+3*i] < .35 for _, frame in path[:-1])):
                pending[i] = now + .50
        fresh = [pulling[i] and now < pending[i] for i in range(2)]
        if any(fresh) and (not g or not g.spent and g.part not in (CRUSH, WAIST)):
            # Recover the closing sample across a long round trip, never
            # rewinding across an open hand or a tracking discontinuity.
            eligible = pulling[:]
            best = None
            for t, frame in reversed(path):
                if now - t > .24:
                    break
                for i in range(2):
                    pos = frame[7+7*i:10+7*i]
                    eligible[i] = (eligible[i] and frame[31+i] >= .5 and frame[22+3*i] >= .46
                                   and math.dist(pos, palms[i]) <= .04 + 8*(now-t))
                if not any(eligible):
                    break
                candidate = self._acquire(who, room, frame, targets, eligible, fresh, now)
                if candidate and (not g or candidate.target == g.target and (candidate.part in (CRUSH, WAIST) or g.part == BODY and candidate.part != BODY)):
                    if best and best.part in (CRUSH, WAIST) and candidate.part not in (CRUSH, WAIST):
                        continue
                    best = candidate
                    best.at = t
            if best:
                pending[:] = [0., 0.]
                self.grabs[who] = g = best
                self.throws.pop(g.target,None)
                if g.target in self.vitals:self.vitals[g.target].pop("launch_at",None)
        if not g or g.spent:
            return
        v = targets.get(g.target)
        if v is None or (g.part != BODY and now-g.at > max(4., CRUSH_SECONDS+2)) or self.damage(g.target, now) & g.part:
            self.grabs.pop(who, None)
            return
        hands = (0, 1) if g.part in (CRUSH, WAIST) else (g.hand,)
        for i in hands:
            if not self._visible(room, p, v, palms[i]):
                self.grabs.pop(who, None)
                return
            if last and last[2] >= g.at:
                prev = last[1][7+7*i:10+7*i]
                if math.dist(sub(palms[i], p[:3]), sub(prev, last[1][:3])) > .10 + 9*(now-last[2]):
                    self.grabs.pop(who, None)
                    return
        large, head, chest, shoulders, front = self.anchors(g.target, v)
        origin = middle(*shoulders)
        hand, off = palms[g.hand], palms[1-g.hand]
        size = 1.8 if large else 1.
        if (g.part == CHEST and not large and now-g.at >= .55
                and math.dist(sub(hand,p[:3]),g.relative)<.07 and math.dist(hand,chest)<.31):
            g.part=BODY
            g.carry_offset=wrist_offset(p, g.hand, sub(v[:3],hand), True)
        if g.part == BODY:
            if last:
                measured=self.hand_velocity(last,p,g.hand,now)
                if measured is not None and math.hypot(*measured)>.65:
                    g.launch=measured;g.launch_at=now
            goal=tuple(a+b for a,b in zip(hand,wrist_offset(p, g.hand, g.carry_offset)))
            if math.dist(v[:3],goal)>1.15 or (room.startswith("hunt/") and not clear(v[:3],goal,room)):
                self.grabs.pop(who,None)
                return
            self._state(g.target,now).update(stretch=0.,touch=now,held_by=who,region=1,
                                              direction=packet((0.,0.,0.)))
            return
        if g.part == CRUSH:
            centre = head if g.region == 0 else chest
            span = math.dist(hand, off)
            if not self._enclosing(hand, off, centre, size, False):
                self.grabs.pop(who, None)
                return
            compression = max(0., min(1., (g.span-span)/CRUSH_TRAVEL))
            if compression >= 1 and g.pressure_since is None:
                g.pressure_since = now
            if compression < .85:
                g.pressure_since = None
            pressure = 0 if g.pressure_since is None else (now-g.pressure_since)/CRUSH_SECONDS
            progress = min(1., pressure*.55 + compression*.45)
            direction = local(tuple(x/span for x in sub(off, hand)), front)
            complete = pressure >= 1
        else:
            # Contact is locked in victim space; the pull also needs positive
            # motion relative to the attacker's eyes along the very same axis.
            pos = local(sub(hand, origin), front)
            delta = sub(pos, g.contact)
            motion = local(sub(sub(hand, p[:3]), g.relative), front)
            distance = math.hypot(*delta)
            if distance > 1.15 or math.hypot(*motion) > 1.15:
                self.grabs.pop(who, None)
                return
            direction = tuple(x/max(.001, distance) for x in delta)
            travel = min(distance, dot(motion, direction))
            braced = pulling[1-g.hand] and math.dist(off, chest) < .24*size
            if not pulling[1-g.hand] or not self._brace(off, head, chest, size) or not self._visible(room, p, v, off):
                g.part = BODY
                g.carry_offset = wrist_offset(p, g.hand, sub(v[:3], hand), True)
                self._state(g.target, now).update(stretch=0., touch=now, held_by=who)
                return
            threshold = .13 if braced else .165
            if g.part == WAIST:
                if not self._brace(off, head, chest, size):
                    self.grabs.pop(who, None)
                    return
                threshold = .21
                # Both the lower hand and the span between grips must change.
                outward = min(-delta[1]/.15, (math.dist(hand, off)-g.span)/.16)
            elif g.part == CHEST or g.part in CHEST_PARTS:
                threshold = .15 if g.part == CHEST else .12
                outward = delta[2]/.055
            else:
                centre = head if g.part == HEAD else shoulders[int(g.part == RIGHT)]
                centre = local(sub(centre, origin), front)
                outward = (math.dist(pos, centre)-math.dist(g.contact, centre))/.055
                # Crossing through the part and out the opposite side is a
                # push, even if the final radius exceeds the starting one.
                if dot(sub(g.contact, centre), direction) < -.035:
                    outward = 0
            progress = min(1., max(0., min(travel/threshold, outward)))
            complete = progress >= 1 and now-g.at >= .18
        dest = self._state(g.target, now)
        dest.update(stretch=progress, touch=now, held_by=who,
                    region=g.region, direction=packet(direction))
        if not complete or now-dest['hit'] < .20:
            return
        g.spent = True
        if g.part == CRUSH:
            self.crush_ready[who] = now+CRUSH_COOLDOWN
            self._injure(g.target, g.region, CRUSH_ENERGY, now)
            # The complete, held two-palm squeeze is a single finishing action.
            dest.update(crusher=who)
            self._release(g.target)
        else:
            self._injure(g.target, g.region, ENERGY.get(g.part, 32), now, torn=g.part)
            if self.public_id:
                dest["tear"] = dict(actor=self.public_id(who), hand=g.hand, part=g.part, rear=False,
                                    direction=packet(direction))
        dest["contact"] = packet(g.contact)

    @staticmethod
    def _visible(room, p, v, hand):
        return not room.startswith("hunt/") or clear(p[:3], hand, room) and clear(hand, v[:3], room)

    @staticmethod
    def _enclosing(a, b, centre, scale, starting):
        span = math.dist(a, b)
        low = .22*scale if starting else .045
        return (low <= span <= .53*scale and abs(a[1]-b[1]) < .12*scale
                and math.dist(middle(a, b), centre) < .105*scale
                and (not starting or dot(sub(a, centre), sub(b, centre)) < 0))

    @staticmethod
    def _brace(pos, head, chest, scale):
        return pos[1] >= chest[1]-.015*scale and min(math.dist(pos, head), math.dist(pos, chest)) < .20*scale

    def _acquire(self, who, room, p, targets, held, fresh, now):
        palms = (p[7:10], p[14:17])
        best = math.inf
        chosen = None
        for target, v in targets.items():
            if math.dist(p[:3], v[:3]) > 4.0:
                continue
            # The victim only has one active tension field. Never let two
            # attackers race to drive it in incompatible directions.
            active = self.vitals.get(target) or {}
            other = active.get("held_by")
            current = self.grabs.get(other)
            if (other != who and current and not current.spent and current.target == target
                    and now-active["touch"] < .45):
                continue
            missing = self.damage(target, now)
            large, head, chest, shoulders, front = self.anchors(target, v)
            size = 1.8 if large else 1.
            origin = middle(*shoulders)
            dual = all(held) and all(self._visible(room, p, v, palm) for palm in palms)
            for i, hand in enumerate(palms):
                if not held[i] or not self._visible(room, p, v, hand):
                    continue
                contact = local(sub(hand, origin), front)
                x, y, z = pos = tuple(a/size for a in contact)
                if (dual and -.33 <= y <= -.18 and abs(x) <= .13 and -.06 <= z <= .215
                        and self._brace(palms[1-i], head, chest, size)):
                    return Pull(target, WAIST, i, now, sub(hand, p[:3]), contact, span=math.dist(*palms))
                if not fresh[i]:
                    continue
                sites = []
                # Allow a non-damaging body hold through the centre or from
                # behind. The front panel and exposed parts keep priority.
                if (not large and -.33 <= y <= .03 and abs(x)<=.205
                        and -.19 <= z <= .285):
                    core = abs(x)<=.12 and y<=-.041 and z<=.102
                    sites.append((BODY, .012 if core else .212))
                if missing & CHEST:
                    sites.extend((part, math.dist(pos, anchor)-.1) for part, anchor in CHEST_PARTS.items()
                                 if math.dist(pos, anchor) <= .065)
                elif z >= .012 and -.23 < y <= .005 and abs(x) <= .15:
                    sites.append((CHEST, math.dist(pos, (0, -.117, .136))))
                dist = math.dist(hand, head)/size
                if dist <= .245:
                    sites.append((HEAD, dist))
                for side in range(2):
                    if v[31+side] < .5:
                        continue
                    segments = self._arm(target, side, shoulders[side], v[7+7*side:10+7*side])
                    dist = min(segment(hand, a, b) for a, b in segments)/size
                    if dist <= .17:
                        sites.append((LEFT << side, dist))
                for part, distance in sites:
                    if missing & part or distance >= best or distance > .245:
                        continue
                    best = distance
                    if not dual or not self._brace(palms[1-i], head, chest, size):
                        part = BODY
                    chosen = Pull(target, part, i, now, sub(hand, p[:3]), contact, region=self.region(part),
                                  carry_offset=wrist_offset(p, i, sub(v[:3],hand), True) if part==BODY else (0.,0.,0.))
        return chosen
