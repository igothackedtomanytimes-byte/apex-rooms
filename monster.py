"""Resolve grip-and-pull gestures from accepted poses in the same room."""
import math
from dataclasses import dataclass

def sub(a,b):return tuple(x-y for x,y in zip(a,b))
def segment(p,a,b):
    direction=sub(b,a)
    t=min(1,max(0,sum(x*y for x,y in zip(sub(p,a),direction))/max(.00001,sum(x*x for x in direction))))
    return math.dist(p,[x+t*y for x,y in zip(a,direction)])

@dataclass
class Pull:
    target:str
    part:int
    hand:int
    at:float
    relative:tuple
    contact:tuple
    spent:bool=False
    span:float=0.0

class MonsterRoom:
    def __init__(self):
        self.forms={};self.wounds={};self.live={};self.grabs={}
    def forget(self,who):
        self.pause(who)
        self.forms.pop(who,None);self.wounds.pop(who,None)
    def pause(self,who):
        self.live.pop(who,None);self.grabs.pop(who,None)
        for owner,g in list(self.grabs.items()):
            if g.target==who:self.grabs.pop(owner,None)
    def damage(self,who,now):
        bits,end=self.wounds.get(who,(0,0))
        if now>=end:self.wounds.pop(who,None);return 0
        return bits
    def chest(self,who,p):return (p[0],p[1]-(.34 if self.forms.get(who) else .24),p[2])
    def observe(self,who,room,p,form,now):
        last=self.live.get(who)
        if self.forms.get(who,0)!=form or (last and now-last[2]>.45):self.grabs.pop(who,None)
        self.forms[who]=form;self.live[who]=(room,p,now)
        closed=[p[31+i]>=.5 and p[22+3*i]>=.46 for i in range(2)]
        if not form or not any(closed):
            self.grabs.pop(who,None);return
        palms=(p[7:10],p[14:17]);g=self.grabs.get(who)
        if last and last[0]==room and .015<=now-last[2]<=.22:
            old=last[1];dt=now-last[2]
            strikes=[]
            for i,hand in enumerate(palms):
                if not closed[i] or p[21+3*i]<.45 or old[31+i]<.5:continue
                prev=old[7+7*i:10+7*i]
                speed=math.dist(sub(hand,p[:3]),sub(prev,old[:3]))/dt
                if not 1.65<=speed<=14:continue
                for target,(lobby,v,seen) in self.live.items():
                    if target==who or lobby!=room or now-seen>.45:continue
                    chest=self.chest(target,v);x,y,z,w=v[3:7]
                    front=(2*(x*z+w*y),0,1-2*(x*x+y*y))
                    near_front=sum(a*b for a,b in zip(sub(prev,chest),front))>=0
                    zones=[(16 if near_front else 32,chest,.19)]
                    for side in range(2):
                        if v[31+side]>=.5:zones.append((64<<side,tuple((a+b)/2 for a,b in zip(chest,v[7+7*side:10+7*side])),.105))
                    for bit,centre,radius in zones:
                        if self.damage(target,now)&bit:continue
                        dist=segment(centre,prev,hand)
                        if dist<=radius and math.dist(prev,centre)-math.dist(hand,centre)>.045:
                            strikes.append((dist,target,bit,i))
            if strikes:
                _,target,bit,i=min(strikes)
                self.wounds[target]=(self.damage(target,now)|(15 if bit==16 else bit),now+8)
                self.grabs[who]=Pull(target,bit,i,now,(),(),True)
                return
        if g and not closed[g.hand]:self.grabs.pop(who,None);g=None
        if g:
            if g.spent:return
            other=self.live.get(g.target)
            if not other or other[0]!=room or now-other[2]>.45 or now-g.at>2.0 or self.damage(g.target,now)&g.part:
                g.spent=True;return
            v=other[1];hand=palms[g.hand];off=1-g.hand
            braced=closed[off] and math.dist(palms[off],self.chest(g.target,v))<=.45
            travel=math.dist(sub(hand,p[:3]),g.relative)
            away=math.dist(sub(hand,v[:3]),g.contact)
            if now-g.at>=.07 and travel>=(.075 if braced else .115) and away>=.062 and (g.part not in (1,8) or math.dist(hand,v[:3] if g.part==1 else self.chest(g.target,v))>math.dist(g.contact,(0,0,0) if g.part==1 else sub(self.chest(g.target,v),v[:3]))+.035):
                self.wounds[g.target]=(self.damage(g.target,now)|(15 if g.part==8 else g.part),now+8);g.spent=True
            return
        best=.24;chosen=None
        for target,(lobby,v,seen) in self.live.items():
            if target==who or lobby!=room or now-seen>.45:continue
            missing=self.damage(target,now);chest=self.chest(target,v);x,y,z,w=v[3:7]
            right=(1-2*(y*y+z*z),0,2*(x*z-y*w));norm=max(.001,math.hypot(right[0],right[2]))
            for i,hand in enumerate(palms):
                if not closed[i]:continue
                for bit in (256,512,1,2,4,8):
                    if missing&bit:continue
                    if bit==1:distance=math.dist(hand,v[:3])
                    elif bit>=256:
                        k=int(bit==512)
                        if missing&(2<<k) or v[31+k]<.5:continue
                        distance=math.dist(hand,v[7+7*k:10+7*k])
                        if distance>.10:continue
                        distance-=.055
                    elif bit==8:distance=math.dist(hand,chest)+.035
                    else:
                        k=int(bit==4)
                        if v[31+k]<.5:continue
                        width=(.26 if self.forms.get(target) else .17)*(1 if k else -1)
                        sh=[a+width*b/norm for a,b in zip(chest,right)]
                        distance=segment(hand,sh,v[7+k*7:10+k*7])
                    if distance<best:
                        best=distance;chosen=Pull(target,bit,i,now,sub(hand,p[:3]),sub(hand,v[:3]))
        if chosen:
            chosen.span=math.dist(*palms);self.grabs[who]=chosen
