"""Round-only projectiles. The host owns flight, contact and retrieval."""
import math
from dataclasses import dataclass
from monster import sub, dot, packet
from chase import clear


from body_contact import along, cross, unit, cut_descriptor


@dataclass
class Flight:
    form: int
    p: tuple
    velocity: tuple
    at: float
    expires: float
    stage: int = 1            # flying, grounded, lodged, detonation, cooldown, cut
    target: str = ""
    link: int = 0
    fraction: float = 0.
    offset: tuple = (0.,0.,0.)


class Projectiles:
    def __init__(self, host):
        self.host = host
        self.combat = host.monsters
        self.items = {}
        self.held = {}
        self.cooldown = {}

    def reset(self, who):
        for table in (self.items, self.held, self.cooldown):
            table.pop(who, None)
        for owner, shot in list(self.items.items()):
            if shot.target == who:
                self.items.pop(owner)

    def view(self, who):
        shot = self.items.get(who)
        if not shot:
            return None
        return dict(stage=shot.stage, point=packet(shot.p), direction=packet(unit(shot.velocity)),
                    target=self.host.public_id(shot.target) if shot.target else "",
                    origin=packet(shot.offset),link=shot.link, fraction=round(shot.fraction,3))

    def input(self, who, form, p, room, now, aim):
        hand = p[14:17]
        if (form not in (2,3,4) or p[32]<.5 or self.combat.damage(who,now)&516
                or (self.combat.snapshot(who, now) or {}).get("down")):
            self.held.pop(who,None)
            return
        if form==3:
            self.pin(who,p,room,now)
            return
        if form==4:
            self.bite(who,p,room,now)
            return
        shot = self.items.get(who)
        if p[26]>.5:
            if shot:
                self.held[who] = None
            elif who not in self.held:
                self.held[who] = (now,form)
            return
        prior = self.held.pop(who,None)
        if not prior or prior[1]!=form or now-prior[0]<.12 or shot or now<self.cooldown.get(who,0):
            return
        if not clear(p[:3],hand,room) or not isinstance(aim,list) or len(aim)!=3:
            return
        if not all(type(t) in (float,int) and abs(t)<=1.01 for t in aim) or not .9<dot(aim,aim)<1.1:
            return
        v = tuple(x*8 for x in unit(aim))
        self.items[who] = Flight(form,tuple(hand),v,now,now+5)
        self.cooldown[who] = now+7

    def pin(self, who, p, room, now):
        """The welded spike follows the tracked right wrist. A release always unpins."""
        x,y,z,w=p[17:21]
        axis=unit((2*(x*z+w*y),2*(y*z-w*x),1-2*(x*x+y*y)))
        tip=tuple(a+.70*b for a,b in zip(p[14:17],axis))
        if (p[26]<.5 or not clear(p[:3],p[14:17],room)
                or not clear(p[14:17],tip,room)):
            self.held.pop(who,None)
            self.items.pop(who,None)
            return
        shot=self.items.get(who)
        if shot:
            if now-shot.at>.45 or now>=shot.expires or math.dist(shot.p,tip)>.85:
                self.items.pop(who,None)
            else:
                shot.p,shot.at,shot.velocity=tip,now,axis
            return
        if who in self.held and self.held[who] is None or now<self.cooldown.get(who,0):
            return
        last=self.held.get(who)
        self.held[who]=(now,3,tip)
        start=last[2] if last and last[1]==3 and now-last[0]<.20 and math.dist(last[2],tip)<.65 else tip
        count=max(1,math.ceil(math.dist(tip,start)/.05))
        occupied={s.target for s in self.items.values() if s.stage==3}
        candidates=[]
        for name in sorted(self.host.hunts[room].survivors-occupied):
            v=self.host.poses.get(name)
            if (not v or math.dist(tip,v[:3])>1.80 or self.host.console.flag(name,"god")
                    or (self.combat.snapshot(name,now) or {}).get("down") or not clear(p[:3],v[:3],room)):
                continue
            candidates.append((name,v,list(self.links(name,v,now))))
        for step in range(count+1):
            point=along(start,tip,step/count)
            if not clear(p[14:17],point,room):
                continue
            nearest=None
            for name,v,links in candidates:
                if not clear(point,v[:3],room):
                    continue
                for link,a,b,radius in links:
                    line=sub(b,a)
                    u=max(0.,min(1.,dot(sub(point,a),line)/max(.00001,dot(line,line))))
                    if link>=2 and u>=self.remaining_link(name,link):
                        continue
                    distance=math.dist(point,along(a,b,u))
                    if distance>radius+.018:
                        continue
                    score=distance/radius
                    if nearest is None or score<nearest[0]:
                        nearest=(score,name,v,link,a,b,u)
            if nearest is None:
                continue
            _,name,v,link,a,b,u=nearest
            slicing=p[24]>=.45
            stage,duration,energy=(6,.36,24) if slicing else (3,2.4,36)
            self.items[who]=Flight(3,tip,axis,now,now+duration,stage,name,link,u,sub(v[:3],point))
            self.injure(name,v,point,(0,1,2,2,3,3)[link],energy,now)
            if slicing:
                state=self.combat.vitals[name]
                cuts=state.setdefault("cuts",[])
                if len(cuts)<6:
                    front=self.combat.anchors(name,v)[4]
                    cuts.append(cut_descriptor(link,a,b,u,point,axis,sub(tip,start),front,state["seq"]))
                    if link>=2:
                        bit=256 if link<4 else 512
                        state["cut_mask"]=state.get("cut_mask",0)|bit
                        self.combat._mark(name,bit,now)
                        self.combat._release(name)
                    state.update(leak=min(4.,state["leak"]+1.),bleed_end=max(state["bleed_end"],now+24))
            self.held[who]=None
            self.cooldown[who]=now+1.2
            return

    def food(self, who, p, room, now):
        """Offer a bite only on visible contact. A two-handed hold takes precedence."""
        palm=p[14:17]
        if not clear(p[:3],palm,room):
            return
        for name in sorted(self.host.hunts[room].survivors):
            v=self.host.poses.get(name)
            if (not v or math.dist(p[:3],v[:3])>2.85 or self.host.console.flag(name,"god")
                    or (self.combat.snapshot(name,now) or {}).get("dead")
                    or not clear(p[:3],v[:3],room)):
                continue
            _,head,chest,shoulders,front=self.combat.anchors(name,v)
            missing=self.combat.damage(name,now)
            if (p[31]>.5 and p[22]>.45 and p[25]>.45 and not self.combat.damage(who,now)&258
                    and math.dist(palm,chest)<.47 and math.dist(p[7:10],chest)<.47
                    and clear(p[7:10],chest,room) and clear(palm,chest,room)):
                return name,-1,chest
            if missing&8 and not missing&8192 and math.dist(palm,chest)<.255 and clear(palm,chest,room):
                return name,8192,chest
            for i in range(2):
                wrist=v[7+i*7:10+i*7]
                if (v[31+i]>.5 and not missing & (258<<i) and math.dist(palm,wrist)<.23
                        and clear(palm,wrist,room)):
                    return name,256<<i,wrist

    def bite(self, who, p, room, now):
        if p[26]<.5:
            self.held.pop(who,None)
            return
        if now<self.cooldown.get(who,0) or who in self.held and self.held[who] is None:
            return
        target=self.food(who,p,room,now)
        if target is None:
            self.held.pop(who,None)
            return
        name,bit,point=target
        prior=self.held.get(who)
        if not prior or prior[1:4]!=(4,name,bit) or now-prior[4]>.32:
            since=now
        else:
            since=prior[0]
        self.held[who]=(since,4,name,bit,now)
        if now-since < (.78 if bit<0 else .28):
            return
        self.held[who]=None
        self.cooldown[who]=now+3
        self.combat._release(who)
        region=self.combat.region(bit) if bit>0 else 1
        v=self.combat._injure(name,region,32,now,torn=max(0,bit))
        if bit<0:
            self.combat._release(name)
            v.update(fatal=True,wake=now+8,stability=0)
        v.update(eater=self.host.public_id(who),eaten=bit)

    def remaining_link(self, who, link):
        end=1.001
        for cut in self.combat.vitals.get(who,{}).get("cuts",()):
            prior=cut["link"]
            if cut.get("crush"):continue
            if prior==link:
                end=min(end,cut["t"])
            elif link in (3,5) and prior==link-1:
                return 0.
        return end

    def links(self, who, p, now):
        _,head,chest,shoulders,front = self.combat.anchors(who,p)
        yield 0,head,head,.17
        yield 1,(chest[0],chest[1]-.12,chest[2]),along(*shoulders,.5),.185
        missing=self.combat.damage(who,now)
        for i in range(2):
            if p[31+i]<.5 or missing & (2<<i):
                continue
            wrist=p[7+i*7:10+i*7]
            segments=self.combat._arm(who,i,shoulders[i],wrist)
            if len(segments)==1:
                elbow=along(shoulders[i],wrist,.5)
                segments=((shoulders[i],elbow),(elbow,wrist))
            for j,(a,b) in enumerate(segments):
                link=2+2*i+j
                limit=self.remaining_link(who,link)
                if limit<=0:
                    continue
                # Keep the full segment for fractions in the stored cut frame.
                yield link,a,b,.085

    def injure(self, who, pose, point, region, energy, now, burst=False):
        _,_,_,shoulders,front=self.combat.anchors(who,pose)
        state=self.combat._injure(who,region,energy,now)
        state.update(contact=self.combat.local_contact(point,shoulders,front), puncture=energy==36)
        if burst:
            self.combat._release(who)
            state.update(fatal=True,burst=True,wake=now+8,stability=0)

    def advance(self, room, hunt, now):
        if not hunt or not hunt.mode:
            return
        for who,shot in list(self.items.items()):
            if self.host.lobbies.get(who)!=room:
                continue
            if (self.combat.forms.get(who)!=shot.form or who not in hunt.hunters or
                    (self.combat.snapshot(who,now) or {}).get("down")):
                self.items.pop(who,None)
                self.held.pop(who,None)
                continue
            if shot.form==2 and shot.stage<5 and now>=shot.expires:
                shot.stage,shot.expires=5,self.cooldown[who]
            if now>=shot.expires:
                self.items.pop(who,None)
                continue
            if shot.stage>=4:
                continue
            if shot.form==3:
                v=self.host.poses.get(shot.target)
                goal=tuple(a+b for a,b in zip(shot.p,shot.offset))
                if (now-shot.at>.4 or not v or shot.target not in hunt.survivors
                        or self.host.console.flag(shot.target,"god")
                        or (self.combat.snapshot(shot.target,now) or {}).get("down")
                        or math.dist(goal,v[:3])>1.2 or not clear(goal,v[:3],room)
                        or not clear(shot.p,v[:3],room)):
                    self.items.pop(who,None)
                continue
            if now-shot.at < .022:
                continue
            targets={}
            for name in hunt.survivors:
                pose=self.host.poses.get(name)
                if (not pose or self.host.console.flag(name,"god") or
                        (self.combat.snapshot(name,now) or {}).get("dead") or
                        math.dist(pose[:3],shot.p)>5):
                    continue
                targets[name]=(pose,list(self.links(name,pose,now)))
            elapsed=min(.20,now-shot.at)
            shot.at=now
            while elapsed>0:
                step=min(.008,elapsed)
                elapsed-=step
                if shot.stage==1:
                    x,y,z=shot.velocity
                    shot.velocity=x,y-7*step,z
                    nxt=tuple(x+d*step for x,d in zip(shot.p,shot.velocity))
                    if not .09<nxt[1]<(3.72 if hunt.map_index else 3.18) or not clear(shot.p,nxt,room):
                        shot.stage=2
                    else:
                        shot.p=nxt
                if shot.form==2:
                    near={}
                    for name,(pose,links) in targets.items():
                        chest=self.combat.anchors(name,pose)[2]
                        if clear(shot.p,chest,room):near[name]=(pose,chest,math.dist(chest,shot.p))
                    if any(d<1.45 for _,_,d in near.values()):
                        shot.stage=4
                        shot.expires=now+.66
                        for name,(v,chest,d) in near.items():
                            if d<2.45:
                                self.injure(name,v,chest,1,45,now,d<1.45)
                if shot.stage!=1:
                    break
