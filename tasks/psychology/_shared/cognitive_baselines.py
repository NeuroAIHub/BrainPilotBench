"""Causal action references for the Psych-101 panel and historical tasks."""
from collections import deque
import hashlib
import json
import math
import re

MODELS = {
    "frey2017risk/exp1.csv": "Rational",
    "enkavi2019adaptivenback/exp1.csv": "Rational",
    "badham2017deficits/exp1.csv": "GCM1",
    "wulff2018sampling/exp1.csv": "RescorlaWagner",
    "kumar2023disentangling/exp1.csv": "NeighborMix",
    "tomov2020discovery/exp2.csv": "Map+stick",
    "zorowitz2023data/exp1.csv": "DualSystems",
    "hebart2023things/exp1.csv": "OOO16",
}
VERSION = "centaur-psych101-v2"
LEGACY = {"NeighborMix", "Map+stick"}


def version_for(experiment):
    return "cognitive-baselines-v1" if MODELS[experiment] in LEGACY else VERSION


def provenance(spec, fit_ids):
    exp = spec["experiment_id"]
    ids = json.dumps(sorted(fit_ids), separators=(",", ":")).encode()
    return {"version": version_for(exp), "id": MODELS[exp], "experiment": exp,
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


class Rational:
    """Softmax over the response columns available in this evaluation."""
    @classmethod
    def loss(cls, params, state, phase, action, legal=None):
        logits = params["theta"][state]
        support = cls.actions if legal is None else legal
        values = [logits[cls.actions.index(a)] for a in support]
        peak = max(values)
        return peak + math.log(sum(math.exp(v - peak) for v in values)) - values[support.index(action)]


class Balloon(Rational):
    actions = ("pump", "collect")

    # The released Frey losses have one probability per action at every
    # pump count. Use one effective row, estimated from Fit only.
    def observe(self, context, keys, previous):
        return 0


class Memory(Rational):
    actions = ("match", "nonmatch", "nothing")

    def observe(self, context, keys, previous):
        # Every displayed letter occupies a position, even without a marked key.
        for load, letter in re.findall(r"Block \d+, N = (\d+):|You see the letter ([A-Za-z])", context):
            if load:
                self.lag, self.history = int(load), []
            else:
                letter = letter.lower()
                match = len(self.history) >= self.lag and self.history[-self.lag] == letter
                self.history.append(letter)
        return int(not match)


RATIONAL_TASKS = {"frey2017risk/exp1.csv": Balloon, "enkavi2019adaptivenback/exp1.csv": Memory}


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


LOTTERY_ACTIONS = ("lottery1", "lottery2")


def lottery_events(events):
    """Project the transcript onto Centaur's two lotteries, retaining stop rows for coverage."""
    pending = None
    for phase, legal, action, context, keys in events:
        if pending is not None:
            if phase != "final" or "new choice problem" in context:
                raise ValueError("Expected a paying choice immediately after stop")
            # The last sample outcome precedes the stop prompt. Carry it forward
            # once, with the previous lottery still the most recent choice.
            context = pending + context
            pending = None
        if action == "stop":
            pending = context
            yield phase, legal, action, None, keys
            continue
        reward = re.search(r"and observe (.*?) points", context)
        observation = ("new choice problem" in context, float(reward[1]) if reward else None)
        yield phase, legal, action, observation, keys
    if pending is not None:
        raise ValueError("Missing paying choice after stop")


class Lotteries:
    """Binary RW policy for both samples and paying choices."""
    def __init__(self, params):
        self.params = params

    def observe(self, observation, keys, previous):
        start, reward = observation
        if start:
            self.values = [self.params["initial"]] * 2
            self.counts = [0] * 2
            last = None
        else:
            last = LOTTERY_ACTIONS.index(previous)
            self.counts[last] += 1
            if reward is not None:
                delta = reward - self.values[last]
                alpha = self.params["alpha_positive" if delta >= 0 else "alpha_negative"]
                self.values[last] += alpha * delta
        a, b, c = self.params["weights"]
        return tuple(a * v + b * (last == i) + c * self.counts[i] for i, v in enumerate(self.values))

    @staticmethod
    def loss(params, state, phase, action):
        return binary_loss(state[0] - state[1], LOTTERY_ACTIONS.index(action) == 0)


class TwoStep:
    """Dual systems with fixed 70/30 transitions and first-stage perseveration."""
    def __init__(self, params):
        self.alpha = params["alpha"]
        self.eligibility = params["eligibility"]
        self.rockets = [0.0, 0.0]
        self.aliens = {"blue": [0.0, 0.0], "red": [0.0, 0.0]}

    def observe(self, context, keys, previous):
        phase, reward = context
        if phase != "rocket":
            self.rocket = int(previous[-1])
            self.planet = phase
            values = self.aliens[phase]
            return values[0] - values[1]

        repeat = 0
        if previous is not None:
            alien = int(previous[-1])
            values = self.aliens[self.planet]
            delta = reward - values[alien]
            target = values[alien] + self.eligibility * delta
            self.rockets[self.rocket] += self.alpha * (target - self.rockets[self.rocket])
            values[alien] += self.alpha * delta
            repeat = 1 - 2 * self.rocket

        # Rocket 0 usually reaches blue. Rocket 1 usually reaches red.
        planned = 0.4 * (max(self.aliens["blue"]) - max(self.aliens["red"]))
        return self.rockets[0] - self.rockets[1], planned, repeat

    @staticmethod
    def loss(params, state, phase, action):
        if phase == "rocket":
            learned, planned, repeat = state
            weight = params["mix"]
            state = (1 - weight) * learned + weight * planned + params["stickiness"] * repeat
        return binary_loss(params["beta"] * state, action.endswith("0"))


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
    if isinstance(model, Lotteries):
        events = lottery_events(events)
    for phase, legal, action, context, keys in events:
        if context is None:
            yield phase, legal, action, None
            continue
        state = model.observe(context, keys, previous)
        if isinstance(model, Grid):
            state = state, legal
        yield phase, legal, action, state
        previous = action


def scored_events(events, reference):
    params = reference["parameters"]
    name = reference["id"]
    if name == "Rational":
        model = RATIONAL_TASKS[reference["experiment"]]()
    elif name in ("RescorlaWagner", "DualSystems"):
        model = {"RescorlaWagner": Lotteries, "DualSystems": TwoStep}[name](params)
    else:
        model = {"GCM1": Exemplars, "OOO16": OddOneOut, "NeighborMix": Grid, "Map+stick": Navigation}[name]()
    for phase, legal, action, state in states(events, model):
        if isinstance(model, Rational):
            # Marked N-back responses condition on a key being pressed.
            loss = model.loss(params, state, phase, action, legal)
        else:
            loss = None if state is None else model.loss(params, state, phase, action)
        yield phase, legal, action, loss
