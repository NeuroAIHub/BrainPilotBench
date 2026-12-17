"""Compare complete participant histories within each MDP experiment and panel task.

Only aggregate counts leave memory. The optional Test input is the original owner-only
download, independent of the train/holdout partition and local staging tools.
"""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
from itertools import combinations
import json
from pathlib import Path
import re

import behavior_baselines as b
from cognitive_baselines import STATION, TRIP
from responses import parse_transcript
from stage_local_splits import private_path, read_row, task_ids
from stage_public_packet import INDEX, digest, load_index

EXPERIMENTS_SHA256 = "8b6a93f8a18ddcd4c73dbdba1a91dcc2d99d8d6ef877c1c48974f90b3f76bdb8"
MDP = "Markov decision processes"
PUBLIC = ("fit", "holdout", "valid")
# Only replace assigned keys. N-back letters in the stimuli must remain untouched.
LETTER_KEY = re.compile(r"(?<=press )[A-Z]\b|(?<=<<)[A-Z](?=>>)")
STANDALONE = re.compile(r"\b[A-Z]\b")
DISPLAY = re.compile(STATION.pattern.removesuffix("$") + r"<<([^>]+)>>")
TWO_STEP_SHA256 = "c016cfff787483100fba763e9a59d001e7ddf4e325d1e55bddd8d4289486d9f4"


def fingerprint(value):
    if not isinstance(value, str):
        value = json.dumps(value, separators=(",", ":"))
    return hashlib.sha256(value.encode()).digest()


def navigation(text, mapping):
    """Audit only. Never use the following station to predict or replace a label."""
    rounds = TRIP.split(text)
    route, moves = [], []
    checked = matched = 0
    for start, goal, body in zip(rounds[1::3], rounds[2::3], rounds[3::3], strict=True):
        visits = DISPLAY.findall(body)
        if len(visits) != body.count("<<"):
            raise ValueError("Unexpected navigation display")
        route.append((start, goal, [v[0] for v in visits]))
        steps = []
        for current, following in zip(visits, visits[1:]):
            exits = current[1:5]
            if following[0] in exits:
                direction = ("north", "east", "south", "west")[exits.index(following[0])]
                checked += 1
                matched += mapping.get(current[-1]) == direction
            else:
                direction = "stay" if following[0] == current[0] else "unknown"
            steps.append(direction)
        moves.append(steps)
    if not route or sum(len(r[2]) for r in route) != text.count("<<"):
        raise ValueError("Incomplete navigation route")
    return route, moves, checked, matched


def original_two_step(path):
    """Read the authors' OSF data.csv. Compare stimulus identities, never left/right keys."""
    if digest(path) != TWO_STEP_SHA256:
        raise ValueError("Unexpected Zorowitz and Niv data.csv")
    subjects = defaultdict(dict)
    with path.open() as f:
        for row in csv.DictReader(f):
            i, rocket, planet, alien, reward, common = (
                int(row[k]) for k in ("trial", "state_1_choice", "state_2", "state_2_choice",
                                      "outcome", "transition"))
            trials = subjects[row["subject"]]
            if (i in trials or common != int(rocket == planet) or alien // 2 != planet
                    or any(x not in (0, 1) for x in (rocket, planet, reward))):
                raise ValueError("Inconsistent original two-step event")
            trials[i] = (rocket, planet, alien, reward)
    histories = set()
    for trials in subjects.values():
        if sorted(trials) != list(range(1, 202)):
            raise ValueError("Incomplete two-step sequence")
        histories.add(fingerprint([trials[i] for i in sorted(trials)]))
    if len(histories) != len(subjects) or len(subjects) != 149:
        raise ValueError("Missing or repeated original two-step history")
    return histories


def two_step_history(transcript):
    """Decode a complete trajectory for auditing. Include the outcome after the final choice."""
    events = list(b.two_step_events(transcript))
    rewards = [context[1] for _, _, _, context, _ in events[2::2]]
    tail = transcript.raw[transcript.responses[-1].marker_end:]
    last = re.fullmatch(r"\. You find (junk|treasure)\.\s*", tail)
    if not last:
        raise ValueError("Missing final two-step reward")
    rewards.append(int(last[1] == "treasure"))
    history, mapping = [], {}
    for rocket, alien, reward in zip(events[::2], events[1::2], rewards, strict=True):
        for event in (rocket, alien):
            for key, value in event[4].items():
                if mapping.setdefault(key, value) != value:
                    raise ValueError("Inconsistent two-step stimulus names")
        planet = int(alien[0] == "red")
        history.append((rocket[1].index(rocket[2]), planet, 2 * planet + alien[1].index(alien[2]), reward))
    return history, mapping


def signatures(exp, pid, text):
    transcript = parse_transcript(text)
    raw = [s.raw for s in transcript.responses]
    if not raw:
        raise ValueError("Empty action sequence")
    names = {}
    # Any one-to-one relabeling of keys preserves this equality pattern. A collision
    # can arise from a simple repeated strategy, even on quite different stimuli.
    pattern = [names.setdefault(x, len(names)) for x in raw]
    sig = dict(participant=pid, text=text, raw=raw, pattern=pattern)
    stats = Counter(rows=1, responses=len(raw))
    subway = exp.startswith("tomov2020discovery/")
    if exp == b.TWO_STEP:
        history, mapping = two_step_history(transcript)
        sig["canonical_text"] = STANDALONE.sub(lambda m: mapping.get(m[0], m[0]), text)
        sig["actions"] = [mapping[key] for key in raw]
        sig["trials"] = history
    elif subway or exp in b.PROFILES:
        intro = text[:transcript.responses[0].marker_start]
        mapping = b.key_assignment(b.NAV if subway else exp, intro)
        regex = LETTER_KEY if exp.startswith("enkavi") else STANDALONE
        sig["canonical_text"] = regex.sub(lambda m: mapping.get(m[0], m[0]), text)
        sig["actions"] = [mapping.get(x, x) for x in raw]
        if subway:
            route, moves, checked, matched = navigation(text, mapping)
            sig.update(route=route, moves=moves)
            stats.update(comparable_steps=checked, key_matches_move=matched,
                         numeric_codes=sum(x.isdecimal() for x in raw))
    return {k: fingerprint(v) for k, v in sig.items()}, stats


class Audit:
    def __init__(self, task):
        self.task = task
        self.counts = defaultdict(Counter)
        self.hist = defaultdict(lambda: defaultdict(Counter))
        self.lengths = {}

    def add(self, part, pid, text):
        hashes, counts = signatures(self.task["experiment_id"], pid, text)
        self.counts[part].update(counts)
        for name, key in hashes.items():
            self.hist[part][name][key] += 1
        if "canonical_text" in hashes:
            self.lengths[hashes["canonical_text"]] = counts["responses"]

    def public(self, cache):
        def rows(split):
            path = cache / self.task["splits"][split]["sha256"] / "data"
            return b.rows(path, self.task, split)

        fit = set(b.partition(self.task["experiment_id"], (p for p, _ in rows("train")))["fit"])
        for p, text in rows("train"):
            self.add("fit" if p in fit else "holdout", p, text)
        for p, text in rows("valid"):
            self.add("valid", p, text)
        for split, parts in (("train", PUBLIC[:2]), ("valid", ("valid",))):
            if sum(self.counts[k]["responses"] for k in parts) != self.task["splits"][split]["responses"]:
                raise ValueError("Public response count mismatch")

    def summary(self, parts):
        row = {"task_id": self.task["task_id"]}
        if any(not self.counts[p]["rows"] for p in parts):
            raise ValueError(f"Incomplete coverage for {row['task_id']}")
        for part in parts:
            row.update({f"{part}_{k}": n for k, n in self.counts[part].items()})
        row["public_responses"] = sum(self.counts[p]["responses"] for p in PUBLIC)
        n = sum(self.counts[p]["rows"] for p in parts)
        for name in self.hist["fit"]:
            pools = [self.hist[p][name] for p in parts]
            row[f"{name}_extra"] = n - len(set().union(*pools))
            if parts[-1] == "test":
                public = set().union(*pools[:-1])
                row[f"test_in_public_{name}"] = sum(v for k, v in pools[-1].items() if k in public)
                if name == "canonical_text":
                    row["test_in_public_canonical_responses"] = sum(
                        v * self.lengths[k] for k, v in pools[-1].items() if k in public)
        return row

    def pairs(self, parts):
        for left, right in [(p, p) for p in parts] + list(combinations(parts, 2)):
            row = dict(task_id=self.task["task_id"], left=left, right=right)
            for name, counts in self.hist[right].items():
                row[name] = (counts.total() - len(counts) if left == right else
                             sum(n for k, n in counts.items() if k in self.hist[left][name]))
                if name == "canonical_text":
                    row["canonical_responses"] = sum(
                        (n - 1 if left == right else n) * self.lengths[k]
                        for k, n in counts.items() if k in self.hist[left][name])
            yield row


def check_two_step(audit, path, parts):
    originals = original_two_step(path)
    observed = Counter()
    for part in parts:
        observed.update(audit.hist[part]["trials"])
    if (not observed or any(n != 1 for n in observed.values()) or not originals.issuperset(observed)
            or ("test" in parts and len(observed) != len(originals))):
        raise ValueError("Two-step trajectories do not match the original trial sequences one-to-one")
    print("Two-step histories matched to original CSV:", len(observed))


def mdp_candidate(rows):
    """Hold out the four unreliable subway experiments in this pinned release."""
    candidates = (r for r in rows if not r["task_id"].startswith("psych101-tomov2020discovery-")
                  and not any(int(v or 0) for k, v in r.items() if k.endswith("_extra")))
    return max(candidates, key=lambda row: int(row["public_responses"]))


def write(path, rows):
    fields = dict.fromkeys(k for row in rows for k in row)
    with path.open("x") as f:
        writer = csv.DictWriter(f, fieldnames=list(fields), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--experiments", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--source", type=Path, help="Optional original local Test JSONL")
    parser.add_argument("--two-step-csv", type=Path, help="Optional original Zorowitz and Niv OSF data.csv")
    parser.add_argument("--output", type=Path, required=True, help="New owner-only directory")
    args = parser.parse_args()
    if digest(args.experiments) != EXPERIMENTS_SHA256:
        raise ValueError("Expected the pinned Centaur experiments.csv")
    with args.experiments.open() as stream:
        domains = {r["path"]: r["task_type"] for r in csv.DictReader(stream, delimiter=";")}
    tasks = load_index(INDEX)["tasks"]
    mdp = [t for t in tasks if domains[t["experiment_id"].split("/")[0] + "/"] == MDP]
    mdp.sort(key=lambda t: -sum(s["responses"] for s in t["splits"].values()))
    panel = set(task_ids())
    other = [t for t in tasks if t["task_id"] in panel and t not in mdp]
    if len(mdp) != 15 or len(other) != 5:
        raise ValueError("Unexpected audit coverage")
    audits = {t["experiment_id"]: Audit(t) for t in mdp + other}
    parts = PUBLIC
    if args.source:
        private_path(args.source)
        parts += ("test",)
        with args.source.open("rb") as stream:
            for line in stream:
                row = read_row(line)
                if row["experiment"] in audits:
                    audits[row["experiment"]].add("test", row["participant"], row["text"])
    for audit in audits.values():
        audit.public(args.cache)
    public = [audits[t["experiment_id"]].summary(PUBLIC) for t in mdp]
    if args.two_step_csv:
        check_two_step(audits[b.TWO_STEP], args.two_step_csv, parts)
    args.output.mkdir(mode=0o700)
    write(args.output / "mdp-public.csv", public)
    write(args.output / "coverage.csv", [a.summary(parts) for a in audits.values()])
    write(args.output / "pairs.csv", [r for a in audits.values() for r in a.pairs(parts)])
    winner = mdp_candidate(public)
    print("Largest remaining MDP by public responses:", winner["task_id"], winner["public_responses"])


if __name__ == "__main__":
    main()
