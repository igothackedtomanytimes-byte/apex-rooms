import math
import secrets

class Hunt:
    def __init__(self):
        self.hunter = None
        self.survivors = set()
        self.end = self.next_round = 0
        self.result = "Waiting for two players"
        self.form = 0

    def tick(self, members, monsters, now, preferred):
        if self.hunter:
            self.survivors.intersection_update(members)
            self.survivors = {p for p in self.survivors if not monsters.damage(p, now) & 9}
            if self.hunter not in members or now >= self.end:
                self.result = "Survivors win"
            elif not self.survivors:
                self.result = "Monster wins"
            else:
                return
            self.hunter = None
            self.form = 0
            self.next_round = now + 8
        if now >= self.next_round and len(members) >= 2:
            for p in members:
                monsters.forget(p)
            self.hunter = secrets.choice(sorted(members))
            self.form = preferred.get(self.hunter, 1) or 1
            self.survivors = set(members) - {self.hunter}
            self.end = now + 300
            self.result = ""

    def state(self, player, now):
        return dict(mode="hunt", assigned=self.form if player == self.hunter else 0,
                    spectator=bool(self.hunter and player != self.hunter and player not in self.survivors),
                    remaining=max(0, math.ceil(self.end-now)) if self.hunter else 0,
                    living=len(self.survivors) if self.hunter else 0, result=self.result)

BITS = {"og_top_hat":1,"og_flag":2,"tide_hat":4,"tide_flag":8,"og_glasses":16,"aurora_glasses":32,
        "og_shirt":64,"trail_cap":128,"ember_glasses":256,"trail_jersey":512,"bow_tie":1024}
CARRY = ["","og_flag","tide_flag","kick_hammer","ban_hammer","firefly_lantern","pocket_compass"]
PAID = {k for k in BITS if not k.startswith("og_")} | {"firefly_lantern","pocket_compass","sprout_pin"}
FREE = {k for k in BITS if k.startswith("og_")} | {"og_badge","starter_monster","og_monster"}
