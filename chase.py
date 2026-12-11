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

def sweep_body(probes, velocity, room):
    """First contact of the released pose with the arena, including the moving shutter."""
    dt=1/45
    offset=(0.,0.,0.)
    vx,vy,vz=velocity

    def entry(p, delta, low, high):
        near=-math.inf
        far=1.
        normal=(0.,0.,0.)
        for axis in range(3):
            d=delta[axis]
            if abs(d)<1.e-9:
                if not low[axis]<=p[axis]<=high[axis]:return None
                continue
            a,b=(low[axis]-p[axis])/d,(high[axis]-p[axis])/d
            if a>b:a,b=b,a
            if a>near:
                near=a
                normal=tuple((-1. if d>0 else 1.) if i==axis else 0. for i in range(3))
            far=min(far,b)
            if near>far:return None
        return (max(0.,near),normal) if -.003<=near<=1. else None

    for step in range(45):
        delta=(vx*dt,vy*dt-.5*9.81*dt*dt,vz*dt)
        first=None
        for start,radius,region in probes:
            p=tuple(a+b for a,b in zip(start,offset))
            ends=tuple(a+b for a,b in zip(p,delta))
            possible=set()
            for tile in cells(min(p[0],ends[0])-radius,min(p[2],ends[2])-radius,
                              max(p[0],ends[0])+radius,max(p[2],ends[2])+radius):
                possible.update(tuple(box) for box in walls.get(tile,()))
            hits=[]
            if p[1]>=radius and ends[1]<=radius:
                hits.append(((radius-p[1])/delta[1],(0.,1.,0.)))
            for box in possible:
                lift=0.
                if len(box)>6 and box[6]=="bypass" and room in release_times:
                    lift=min(2.73,(time.monotonic()-release_times[room])*3.4)
                hit=entry(p,delta,(box[0]-radius,box[4]+lift-radius,box[1]-radius),
                                   (box[2]+radius,box[5]+lift+radius,box[3]+radius))
                if hit:hits.append(hit)
            for fraction,normal in hits:
                if first is not None and fraction>=first[0]:continue
                speed=max(0.,-(vx*normal[0]+(vy-9.81*dt*fraction)*normal[1]+vz*normal[2]))
                if speed<=.01:continue
                # Convert the wall contact back into the released avatar's frame.
                point=tuple(a-b*radius for a,b in zip(start,normal))
                first=fraction,point,region,tuple(-n for n in normal),speed
        if first:
            f,point,region,n,speed=first
            return (step+f)*dt,point,region,n,speed
        offset=tuple(a+b for a,b in zip(offset,delta));vy-=9.81*dt
    return None

