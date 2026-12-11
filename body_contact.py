"""Body-relative descriptions shared by the blade, fists and thrown actors."""
import math

def sub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def dot(a, b):
    return sum(x*y for x, y in zip(a, b))


def local(p, front):
    x, y, z = p
    return x*front[2]-z*front[0], y, x*front[0]+z*front[2]


def middle(a, b):
    return tuple((x+y)*.5 for x, y in zip(a, b))


def packet(vector):
    return {axis: round(value, 3) for axis, value in zip("xyz", vector)}


def along(a, b, t):
    return tuple(p+(q-p)*t for p, q in zip(a, b))


def cross(a, b):
    return (a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0])


def cut_frame(a, b, front, limb):
    # Columns match the Unity frame used to reconstruct a contact on a moving rig.
    up = unit(sub(b,a)) if limb else (0.,1.,0.)
    if dot(up,up)<.5:
        up=(0.,1.,0.)
    forward = sub(front,tuple(dot(front,up)*x for x in up))
    if dot(forward,forward)<.001:
        side = (front[2],0.,-front[0])
        forward=sub(side,tuple(dot(side,up)*x for x in up))
    forward=unit(forward)
    return cross(up,forward),up,forward


def cut_descriptor(link, a, b, fraction, point, axis, sweep, front, seq):
    frame=cut_frame(a,b,front,link>=2)
    center=along(a,b,fraction)
    offset=sub(point,center)
    # A near-axial stroke still has a stable cut orientation.
    outward=frame[1] if link>=2 else unit(offset)
    if dot(outward,outward)<.5:
        outward=(0.,1.,0.)
    swipe=cross(axis,sweep)
    if dot(swipe,swipe)>.000025:
        swipe=unit(swipe)
        sign=1 if dot(swipe,outward)>=0 else -1
        normal=unit(tuple(v*.64+w*.76*sign for v,w in zip(outward,swipe)))
    else:
        normal=outward
    return dict(serial=seq,link=link,t=round(fraction,4),
                offset=packet(tuple(dot(offset,v) for v in frame)),
                normal=packet(tuple(dot(normal,v) for v in frame)))


def unit(direction):
    length = max(.001, math.sqrt(dot(direction, direction)))
    return tuple(x / length for x in direction)


