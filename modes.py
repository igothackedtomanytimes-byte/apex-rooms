import math
import secrets

FORMS = {"starter_monster": 0, "og_monster": 12000, "brute_monster": 8000, "listener_monster": 10000, "hollowjaw_monster": 11000}
FORM_IDS = ("", "starter_monster", "og_monster", "brute_monster", "listener_monster", "hollowjaw_monster")
MAPS = ("backrooms", "facility")
NORMAL, SHAPESHIFTER, INFECTION, TWO_MONSTERS = 1, 2, 3, 4
DURATIONS = (120, 300, 600)
VOTING_SECONDS = 20
WIN_REWARD = 500


class Hunt:
    """One map, mode and time vote and round per lobby. Only the room host assigns roles."""

    def __init__(self):
        self.hunters = {}
        self.survivors = set()
        self.votes = {}
        self.defeated = {}
        self.ballots = [0] * 9
        self.end = self.number = self.mode = self.map_index = 0
        self.result = "Vote to start"

    def playing(self, player):
        return player in self.hunters or player in self.survivors

    def phase(self, player):
        return self.number, self.playing(player), self.hunters.get(player, 0)

    def vote(self, player, mode, seconds, map_name):
        if self.mode:
            raise ValueError("Wait for the next vote")
        if (type(mode) is not int or not NORMAL <= mode <= TWO_MONSTERS
                or type(seconds) is not int or seconds not in DURATIONS
                or map_name not in MAPS):
            raise ValueError("Select a map, a mode and a time")
        self.votes[player] = (mode, seconds, MAPS.index(map_name))
        self.result = ""

    def tick(self, members, monsters, now, volunteers):
        if self.mode:
            return self.advance(set(members), monsters, now, volunteers)

        self.ballots = [0] * 9
        for player in list(self.votes):
            if player not in members:
                del self.votes[player]
                continue
            mode, duration, map_index = self.votes[player]
            self.ballots[7 + map_index] += 1
            self.ballots[mode - 1] += 1
            self.ballots[4 + DURATIONS.index(duration)] += 1
        if not self.votes:
            if self.end or not self.result:
                self.result = "Vote to start"
            self.end = 0
            return
        mode = 1 + self.ballots[:4].index(max(self.ballots[:4]))
        duration = DURATIONS[self.ballots[4:7].index(max(self.ballots[4:7]))]
        count = 2 if mode == TWO_MONSTERS else 1
        if len(members) <= count:
            self.result = f"Need {count + 1} players"
            self.end = 0
            return
        self.result = ""
        if not self.end:
            self.end = now + VOTING_SECONDS
        if now < self.end:
            return

        # Draw without replacement. The preferred skin only applies after selection.
        candidates = set(members)
        for _ in range(count):
            hunter = secrets.choice(sorted(candidates))
            self.hunters[hunter] = volunteers.get(hunter, 1)
            candidates.remove(hunter)
        self.entrants = set(members)
        self.survivors = candidates
        self.mode = mode
        self.map_index = 1 if self.ballots[8] > self.ballots[7] else 0
        self.number += 1
        self.end = now + duration
        self.votes.clear()
        self.ballots = [0] * 9

    def advance(self, members, monsters, now, volunteers):
        self.entrants.intersection_update(members)
        self.survivors.intersection_update(members)
        for p in self.hunters.keys() - members:
            del self.hunters[p]
        if not self.survivors or not self.hunters:
            return self.finish("Round cancelled", set())

        # Let the lethal reaction play before changing someone's role or
        # sending them back to the lobby. A knockout is temporary.
        for p in self.survivors | self.hunters.keys():
            if (monsters.snapshot(p, now) or {}).get("dead"):
                self.defeated.setdefault(p, now + 1.5)
        dead = {p for p, at in self.defeated.items() if at <= now or now >= self.end}
        caught = self.survivors & dead
        self.survivors.difference_update(caught)
        for p in dead:
            self.hunters.pop(p, None)
            self.defeated.pop(p, None)

        live_survivors = self.survivors - self.defeated.keys()
        live_hunters = self.hunters.keys() - self.defeated.keys()
        if not self.survivors or not self.hunters or now >= self.end:
            if live_survivors:
                return self.finish("Survivors win", live_survivors)
            if live_hunters:
                return self.finish("Monsters win", live_hunters)
            return self.finish("No survivors", set())

        if self.mode == INFECTION:
            for p in caught:
                self.hunters[p] = volunteers.get(p, 1)

    def finish(self, result, winners):
        self.hunters = {}
        self.survivors.clear()
        self.defeated.clear()
        self.mode = self.end = self.map_index = 0
        self.result = result
        if winners and len(self.entrants) < 8:
            self.result += " / Practice"
            return set()
        if winners:
            self.result += " / 500 pool"
        return winners

    def state(self, player, now):
        mode, seconds, chosen_map = self.votes.get(player, (0, 0, 0))
        return dict(mode="hunt", roundNumber=self.number, roundMode=self.mode,
                    roundMap=self.map_index, votedMap=chosen_map,
                    assigned=self.hunters.get(player, 0),
                    spectator=bool(self.mode and not self.playing(player)),
                    remaining=max(0, math.ceil(self.end - now)),
                    living=len(self.survivors), result=self.result,
                    ballots=self.ballots, votedMode=mode, votedSeconds=seconds)


BITS = {"og_top_hat":1,"og_flag":2,"tide_hat":4,"tide_flag":8,"og_glasses":16,"aurora_glasses":32,
        "og_shirt":64,"trail_cap":128,"ember_glasses":256,"trail_jersey":512,"bow_tie":1024}
CARRY = ["","og_flag","tide_flag","kick_hammer","ban_hammer","firefly_lantern","pocket_compass"]
PAID = set(FORMS) | {k for k in BITS if not k.startswith("og_")} | {"firefly_lantern","pocket_compass","sprout_pin"}
FREE = {k for k in BITS if k.startswith("og_")} | {"og_badge"}
