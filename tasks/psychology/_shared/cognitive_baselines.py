"""Causal action references for the Psych-101 panel and historical tasks."""
from collections import deque
import hashlib
import json
import math
import re

MODELS = {
    "frey2017risk/exp1.csv": "BART4",
    "enkavi2019adaptivenback/exp1.csv": "Load3",
    "badham2017deficits/exp1.csv": "GCM1",
    "wulff2018sampling/exp1.csv": "RW+stop",
    "kumar2023disentangling/exp1.csv": "NeighborMix",
    "tomov2020discovery/exp2.csv": "Map+stick",
    "zorowitz2023data/exp1.csv": "DawHybrid",
    "hebart2023things/exp1.csv": "OOO16",
}
VERSION = "cognitive-baselines-v1"


def provenance(spec, fit_ids):
    exp = spec["experiment_id"]
    ids = json.dumps(sorted(fit_ids), separators=(",", ":")).encode()
    return {"version": VERSION, "id": MODELS[exp], "experiment": exp,
            "train_sha256": spec["splits"]["train"]["sha256"],
            "fit_ids_sha256": hashlib.sha256(ids).hexdigest()}


TRIPLE = re.compile(r"^([A-Z]): (.+?), ([A-Z]): (.+?), and ([A-Z]): (.+?)\. You press $", re.M)


def objects(context, mapping):
    a, x, b, y, c, z = TRIPLE.search(context).groups()
    if (mapping[a], mapping[b], mapping[c]) != ("position1", "position2", "position3"):
        raise ValueError("Unexpected THINGS display order")
    return x, y, z


def dot(x, y):
    return sum(a * b for a, b in zip(x, y, strict=True))


def binary_loss(logit, positive):
    z = -logit if positive else logit
    return max(0.0, z) + math.log1p(math.exp(-abs(z)))


class Balloon:
    def __init__(self):
        self.successes = self.total = self.pumps = 0

    def observe(self, context, keys, previous):
        if previous == "pump":
            self.pumps += 1
        if "Balloon " in context:
            # Freeze beliefs throughout a balloon. A burst ends on a pump.
            self.total += self.pumps
            self.successes += self.pumps - int(previous == "pump" and "explodes" in context)
            self.pumps = 0
        return self.successes, self.total, self.pumps + 1

    @staticmethod
    def loss(params, state, phase, action):
        successes, total, step = state
        belief = (params["phi"] + params["eta"] * successes) / (1 + params["eta"] * total)
        threshold = -params["gamma"] / math.log(belief)
        return binary_loss(params["tau"] * (threshold - step), action == "pump")


class Memory:
    def observe(self, context, keys, previous):
        # A gap between marked responses can contain whole blocks or unscored letters.
        for load, letter in re.findall(r"Block \d+, N = (\d+):|You see the letter ([A-Za-z])", context):
            if load:
                self.lag, self.history = int(load), []
            else:
                letter = letter.lower()
                truth = 2 if len(self.history) < self.lag else int(self.history[-self.lag] == letter)
                self.history.append(letter)
        return 3 * min(self.lag, 5) + truth

    @staticmethod
    def loss(params, state, phase, action):
        probability = params["match"][state]
        return -math.log(probability if action == "match" else 1 - probability)


class Exemplars:
    def observe(self, context, keys, previous):
        if "new problem with a new rule" in context:
            self.past = []
        else:
            feedback = re.search(r"The correct category is ([A-Z])\.", context)[1]
            self.past.append((self.item, 1 if keys[feedback] == "category1" else -1))
        self.item = re.search(r"You see a (big|small) (black|white) (square|triangle)\.", context).groups()
        return sum(sign * math.exp(-math.sqrt(sum(a != b for a, b in zip(self.item, item))))
                   for item, sign in self.past)

    @staticmethod
    def loss(params, state, phase, action):
        return binary_loss(params["beta"] * state, action == "category1")


class Lotteries:
    def __init__(self, params):
        self.params = params

    def observe(self, context, keys, previous):
        if "new choice problem" in context:
            self.counts, self.values, self.sticky = [0, 0], [0.0, 0.0], 0
        elif "and observe" in context:
            index = ("lottery1", "lottery2").index(previous)
            reward = float(re.search(r"and observe (.*?) points", context)[1])
            delta = math.asinh(reward) - self.values[index]
            alpha = self.params["alpha_positive" if delta >= 0 else "alpha_negative"]
            self.values[index] += alpha * delta
            self.counts[index] += 1
            self.sticky = 1 - 2 * index
        a, b = self.counts
        diff = self.values[0] - self.values[1]
        choice = (self.sticky, math.log1p(a) - math.log1p(b), diff)
        stop = (1, math.log1p(a + b), int(min(a, b) > 0), abs(diff))
        return choice, stop

    @staticmethod
    def loss(params, state, phase, action):
        choice, stop = state
        loss = 0.0
        if phase == "sample_free":
            loss = binary_loss(dot(params["stop"], stop), action == "stop")
            if action == "stop":
                return loss
        weights = params["final" if phase == "final" else "sample"]
        return loss + binary_loss(dot(weights, choice), action == "lottery1")


class TwoStep:
    """Daw-style SARSA(lambda) and planning with learned transition probabilities."""
    def __init__(self, params):
        self.alpha = params["alpha"]
        self.eligibility = params["eligibility"]
        self.rockets = [0.5, 0.5]
        self.aliens = {"blue": [0.5, 0.5], "red": [0.5, 0.5]}
        self.landings = [[1, 1], [1, 1]]
        self.repeat = {"rocket": 0, "blue": 0, "red": 0}

    def observe(self, context, keys, previous):
        phase, reward = context
        if phase != "rocket":
            self.rocket = int(previous[-1])
            self.planet = phase
            self.landings[self.rocket][int(phase == "red")] += 1
            self.repeat["rocket"] = 1 - 2 * self.rocket
            values = self.aliens[phase]
            return values[0] - values[1], self.repeat[phase]

        if previous is not None:
            # The second-stage value is the estimate before seeing the outcome.
            alien = int(previous[-1])
            values = self.aliens[self.planet]
            delta = reward - values[alien]
            target = values[alien] + self.eligibility * delta
            self.rockets[self.rocket] += self.alpha * (target - self.rockets[self.rocket])
            values[alien] += self.alpha * delta
            self.repeat[self.planet] = 1 - 2 * alien

        p, q = (counts[0] / sum(counts) for counts in self.landings)
        planned = (p - q) * (max(self.aliens["blue"]) - max(self.aliens["red"]))
        return self.rockets[0] - self.rockets[1], planned, self.repeat["rocket"]

    @staticmethod
    def loss(params, state, phase, action):
        weights = params["rocket" if phase == "rocket" else "alien"]
        return binary_loss(dot(weights, state), action.endswith("0"))


NAV_KEYS = ("north", "west", "south", "east", "end")
TRIP = re.compile(r"The new starting station is (-?\d+) and the goal station is (-?\d+)\.")
STATION = re.compile(r"Your station: (\d+)\. Neighboring stations: (circle|\d+) on the north, "
                     r"(circle|\d+) on the east, (circle|\d+) on the south, and (circle|\d+) on the west\. You press $")


class Navigation:
    """Shortest paths on the map seen so far plus a tendency to repeat a key."""
    def __init__(self):
        self.graph = {}
        self.goal = None

    def observe(self, context, keys, previous):
        trip = TRIP.search(context)
        if trip:
            self.goal = trip[2]
        display = STATION.search(context)
        if not display or self.goal is None:
            raise ValueError("Missing navigation display or goal")
        here, north, east, south, west = display.groups()
        exits = (north, west, south, east)
        for station in exits:
            if station != "circle":
                self.graph.setdefault(here, set()).add(station)
                self.graph.setdefault(station, set()).add(here)
        # Breadth-first search from the goal, using only visible undirected edges.
        distance = {self.goal: 0}
        queue = deque([self.goal])
        while queue:
            node = queue.popleft()
            for other in self.graph.get(node, ()):
                if other not in distance:
                    distance[other] = distance[node] + 1
                    queue.append(other)
        shortest = [distance.get(station) == distance.get(here, 0) - 1 for station in exits]
        shortest.append(here == self.goal)
        available = [s != "circle" for s in exits] + [here == self.goal]
        return [(shortest[i], available[i], key == previous, *(i == j for j in range(4)))
                for i, key in enumerate(NAV_KEYS)]

    @staticmethod
    def loss(params, state, phase, action):
        # All three references use the same separately fitted numeric-code channel.
        if action not in NAV_KEYS:
            return 0.0
        logits = [dot(params["weights"], row) for row in state]
        peak = max(logits)
        return peak + math.log(sum(math.exp(x - peak) for x in logits)) - logits[NAV_KEYS.index(action)]


CELLS = tuple(f"[{i}, {j}]" for i in range(7) for j in range(7))
NEIGHBORS = tuple(tuple(j for j in (i - 7, i + 7, i - 1, i + 1)
                        if 0 <= j < 49 and abs(i // 7 - j // 7) + abs(i % 7 - j % 7) == 1)
                  for i in range(49))


class Grid:
    @staticmethod
    def observe(board, keys, previous):
        return {CELLS[j] for i, value in enumerate(board) if value == "1"
                for j in NEIGHBORS[i] if board[j] == "X"}

    @staticmethod
    def components(frontier, legal, action):
        near = frontier or legal
        return (action in near) / len(near), (action in legal) / len(legal), 1 / 49

    @staticmethod
    def loss(params, state, phase, action):
        frontier, legal = state
        return -math.log(dot(params["weights"], Grid.components(frontier, legal, action)))


class OddOneOut:
    @staticmethod
    def observe(context, keys, previous):
        return objects(context, keys)

    @staticmethod
    def loss(params, state, phase, action):
        x, y, z = (params["vectors"].get(word, (0.0,) * 16) for word in state)
        logits = (dot(y, z), dot(x, z), dot(x, y))
        peak = max(logits)
        return peak + math.log(sum(math.exp(a - peak) for a in logits)) - logits[int(action[-1]) - 1]


def states(events, model):
    """Predictor sees only pre-response context, key assignment and the last action."""
    previous = None
    for phase, legal, action, context, keys in events:
        state = model.observe(context, keys, previous)
        if isinstance(model, Grid):
            state = state, legal
        yield phase, legal, action, state
        previous = action


def scored_events(events, reference):
    params = reference["parameters"]
    name = reference["id"]
    models = {"BART4": Balloon, "Load3": Memory, "GCM1": Exemplars,
              "OOO16": OddOneOut, "NeighborMix": Grid, "Map+stick": Navigation}
    parameterized = {"RW+stop": Lotteries, "DawHybrid": TwoStep}
    model = parameterized[name](params) if name in parameterized else models[name]()
    for phase, legal, action, state in states(events, model):
        yield phase, legal, action, model.loss(params, state, phase, action)
