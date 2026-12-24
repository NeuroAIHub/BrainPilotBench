"""Fixed action-level references for the six-domain panel. Standard library only."""
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import re

import cognitive_baselines as cognitive
from cognitive_baselines import CELLS, NAV_KEYS
from responses import parse_transcript

VERSION = "behavior-baselines-v1"
GRID_LAPSE = "revisit-mle-v1"
NAV = "tomov2020discovery/exp2.csv"
TWO_STEP = "zorowitz2023data/exp1.csv"
NBACK = "enkavi2019adaptivenback/exp1.csv"
ROCKET = re.compile(r"You are presented with two spaceships called ([A-Z]) and ([A-Z])\. You press $")
ALIEN = re.compile(r"\. You end up on the (blue|red) planet\. You see a \1 alien named ([A-Z]) "
                   r"and a \1 alien named ([A-Z])\. You press $")
OUTCOME = re.compile(r"\. You find (treasure|junk)\.\n")
NAV_CODES = tuple(map(str, range(256)))
NAV_RESPONSES = NAV_KEYS + NAV_CODES
NAV_INTRO = (r"north by pressing ([A-Z]), west by pressing ([A-Z]), south by pressing ([A-Z]), "
             r"and east by pressing ([A-Z])\.\nWhen you reach the goal station, press ([A-Z])")
# Keys are assigned separately per participant; counts are by action, not key.
PROFILES = {
    NAV: (NAV_INTRO, NAV_KEYS),
    "frey2017risk/exp1.csv": (r"pump up the balloon by pressing ([A-Z]).*?stop pumping up the balloon by pressing ([A-Z])", ("pump", "collect")),
    NBACK: (r"N trials ago, press ([A-Z]), otherwise press ([A-Z])", ("match", "nonmatch")),
    "badham2017deficits/exp1.csv": (r"belongs to the ([A-Z]) or ([A-Z]) category", ("category1", "category2")),
    "hebart2023things/exp1.csv": (r"assigned to the keys ([A-Z]), ([A-Z]), and ([A-Z])", ("position1", "position2", "position3")),
    "wulff2018sampling/exp1.csv": (r"lotteries by pressing ([A-Z]) or ([A-Z])", ("lottery1", "lottery2")),
}
GRID = "kumar2023disentangling/exp1.csv"
WULFF = "wulff2018sampling/exp1.csv"
BOARD = re.compile(r"The board state is now:\n((?:[X01]{7}\n){7})You choose $")


def decisions(experiment, text):
    """Yield phase, legal canonical actions, observed action. Only the last is a label."""
    for phase, legal, action, _, _ in events(experiment, text):
        yield phase, legal, action


def key_assignment(experiment, intro):
    pattern, actions = PROFILES[experiment]
    match = re.search(pattern, intro, re.DOTALL)
    if not match or len(set(match.groups())) != len(actions):
        raise ValueError(f"Invalid key assignment in {experiment}")
    mapping = dict(zip(match.groups(), actions))
    if experiment == WULFF:
        stop = re.search(r"stop sampling by pressing ([A-Z])", intro)
        if stop and stop[1] not in mapping:
            mapping[stop[1]] = "stop"
        elif stop or not re.search(r"After sampling \d+ times, you have to choose", intro):
            raise ValueError("Unknown lottery sampling instructions")
    return mapping


def two_step_events(transcript):
    """Each pair is revealed locally. Reward becomes visible at the next rocket choice."""
    end = 0
    for i, span in enumerate(transcript.responses):
        context = transcript.raw[end:span.marker_start]
        reward = None
        if i % 2 == 0:
            rockets = ROCKET.search(context)
            if not rockets:
                raise ValueError("Missing two-step rocket display")
            if i:
                outcome = OUTCOME.fullmatch(context[:rockets.start()])
                if not outcome:
                    raise ValueError("Missing previous two-step reward")
                reward = int(outcome[1] == "treasure")
            phase = "rocket"
            first, second = rockets.groups()
        else:
            aliens = ALIEN.fullmatch(context)
            if not aliens:
                raise ValueError("Missing or inconsistent two-step planet display")
            phase, first, second = aliens.groups()
        legal = (phase + "0", phase + "1")
        keys = {first: legal[0], second: legal[1]}
        if first == second or span.raw not in keys:
            raise ValueError("Invalid two-step response or display")
        yield phase, legal, keys[span.raw], (phase, reward), keys
        end = span.marker_end
    if len(transcript.responses) % 2:
        raise ValueError("Incomplete two-step trial")


def events(experiment, text):
    """Include the newly visible context (current board for Kumar) and key map."""
    transcript = parse_transcript(text)
    if experiment == TWO_STEP:
        yield from two_step_events(transcript)
        return
    mapping = {}
    if experiment != GRID:
        mapping = key_assignment(experiment, text[:transcript.responses[0].marker_start])
        actions = tuple(mapping.values())
    end = 0
    for span in transcript.responses:
        context = text[end:span.marker_start]
        phase = "choice"
        if experiment == GRID:
            match = BOARD.search(context)
            if not match:
                raise ValueError("Missing board before tile choice")
            context = match[1].replace("\n", "")
            legal = tuple(cell for cell, shown in zip(CELLS, context) if shown == "X")
            action = span.raw
        else:
            legal = actions
            if experiment == WULFF:
                if context.endswith(("to stop sampling and then press ", "choose one lottery for real and you press ")):
                    phase, legal = "final", actions[:2]
                elif context.endswith("You press "):
                    phase = "sample_free" if len(actions) == 3 else "sample_fixed"
                else:
                    raise ValueError("Unknown lottery phase")
            action = mapping.get(span.raw)
            if experiment == NAV:
                legal = NAV_RESPONSES
                if span.raw in NAV_CODES:
                    action = span.raw
        # Keep revisits for both the lapse fit and the all-response likelihood.
        if not legal or (action not in legal and not (experiment == GRID and action in CELLS)):
            raise ValueError(f"Unexpected marked response {span.raw!r} in {experiment} ({phase})")
        yield phase, legal, action, context, mapping
        end = span.marker_end


def reference_events(experiment, text):
    """Use all N-back displays for the original likelihood, including trailing omissions."""
    if experiment != NBACK:
        yield from events(experiment, text)
        return
    keys = key_assignment(experiment, text.split("Block ", 1)[0])
    end = marked = displays = 0
    for trial in re.finditer(r"(You see the letter [A-Za-z])(?: and press <<([A-Z])>>)?\.", text):
        key = trial[2]
        action = keys[key] if key else "nothing"
        marked += int(key is not None)
        displays += 1
        yield "choice", cognitive.Memory.actions, action, text[end:trial.end(1)], keys
        end = trial.end()
    if marked != text.count("<<") or displays != text.count("You see the letter "):
        raise ValueError("Incomplete N-back transcript")


def rows(path, spec, split):
    """Verify the exact published split, even when invoked outside prepare."""
    digest = hashlib.sha256()
    seen = set()
    with path.open("rb") as src:
        for line in src:
            digest.update(line)
            row = json.loads(line)
            pid = str(row["participant"])
            if row["experiment"] != spec["experiment_id"] or pid in seen:
                raise ValueError("Wrong experiment or repeated participant")
            seen.add(pid)
            yield pid, row["text"]
    expected = spec["splits"][split]
    if digest.hexdigest() != expected["sha256"] or len(seen) != expected["rows"]:
        raise ValueError(f"{split} does not match its public contract")


def partition(experiment, ids):
    ids = sorted(ids, key=lambda pid: (hashlib.sha256(f"{VERSION}:{experiment}:{pid}".encode()).digest(), pid))
    if len(ids) < 2:
        raise ValueError("Need at least two participants")
    n = max(1, len(ids) // 5)
    return {"fit": sorted(ids[n:]), "holdout": sorted(ids[:n])}


def fit_grid_lapse(revisits, unrevealed_choices):
    """MLE from revisit indicators. Key each non-revisit by the revealed count."""
    # With r revealed cells, both base policies have P(revisit) = epsilon*r/49.
    # The log likelihood derivative times epsilon is decreasing on (0, 1].
    if not revisits:
        return 0.0

    def score(rate):
        return revisits - math.fsum(n * rate * r / (len(CELLS) - rate * r)
                                    for r, n in unrevealed_choices.items())

    if score(1.0) >= 0:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if score(mid) > 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def fit(data, spec, *, train_path=None):
    exp = spec["experiment_id"]
    use_lapse = "grid_lapse" in spec
    if use_lapse and (exp != GRID or spec["grid_lapse"] != GRID_LAPSE):
        raise ValueError("Invalid grid lapse specification")
    train = train_path if train_path is not None else data / "train.jsonl"
    split = partition(exp, (pid for pid, _ in rows(train, spec, "train")))
    fit_ids = set(split["fit"])
    counts = defaultdict(Counter)
    unrevealed_choices = Counter()
    revisits = 0
    for pid, text in rows(train, spec, "train"):
        if pid in fit_ids:
            for phase, legal, action in decisions(exp, text):
                counts[phase][action] += 1
                if use_lapse:
                    if action in legal:
                        unrevealed_choices[len(CELLS) - len(legal)] += 1
                    else:
                        revisits += 1
    frozen = {"version": VERSION, "experiment": exp, "train_sha256": spec["splits"]["train"]["sha256"],
              "participants": split, "counts": dict(counts)}
    if use_lapse:
        frozen["grid_lapse"] = {"version": GRID_LAPSE, "rate": fit_grid_lapse(revisits, unrevealed_choices),
                                "fit_revisits": revisits, "fit_responses": revisits + unrevealed_choices.total()}
    return frozen


def losses(legal, action, counts, lapse=0.0):
    # Each legal action maps one-to-one to an exact marked string. Its full-string
    # probability equals the product of conditional byte probabilities through EOS.
    if action not in legal:
        if lapse and action in CELLS:
            loss = -math.log(lapse / len(CELLS))
            return loss, loss
        return math.inf, math.inf
    weight = counts.get(action, 0) + 1
    denominator = sum(counts.get(key, 0) + 1 for key in legal)
    if lapse:
        noise = lapse / len(CELLS)
        return (-math.log((1 - lapse) / len(legal) + noise),
                -math.log((1 - lapse) * weight / denominator + noise))
    return math.log(len(legal)), math.log(denominator / weight)


def navigation_losses(action, counts, cognitive_loss):
    """Score the exact spelling. Split mass between the five keys and decimal key codes."""
    regular = sum(counts.get(key, 0) for key in NAV_KEYS)
    total = sum(counts.values())
    numeric = total - regular
    q = (numeric + 1) / (total + 2)
    if action in NAV_CODES:
        loss = -math.log(q * (counts.get(action, 0) + 1) / (numeric + len(NAV_CODES)))
        return loss, loss, loss
    chance, frequency = losses(NAV_KEYS, action, counts)
    return tuple(loss - math.log1p(-q) for loss in (chance, frequency, cognitive_loss))


def cognitive_reference(spec, fit_ids):
    expected = cognitive.provenance(spec, fit_ids)
    pin = spec["cognitive_baseline"]
    from prepare_public import panel_sources
    source = panel_sources().get(spec["task_id"], spec["task_id"])
    raw = (Path(__file__).with_name("cognitive") / (source + ".json")).read_bytes()
    if pin["id"] != expected["id"] or hashlib.sha256(raw).hexdigest() != pin["sha256"]:
        raise ValueError("Wrong cognitive baseline or weights")
    model = json.loads(raw)
    if any(model[key] != value for key, value in expected.items()):
        raise ValueError("Cognitive baseline fitted on a different split or version")
    return model


def participant_losses(experiment, text, frozen, reference):
    """Accumulate each reference over its own response support."""
    stream = events(experiment, text)
    if reference:
        scores = cognitive.scored_events(stream, reference)
    else:
        scores = ((phase, legal, action, 0.0) for phase, legal, action, _, _ in stream)
    rate = frozen.get("grid_lapse", {}).get("rate", 0.0)
    chance_sum = frequency_sum = cognitive_sum = 0.0
    legal_chance = legal_frequency = legal_cognitive = 0.0
    n = revisits = cognitive_n = 0
    for phase, legal, action, loss in scores:
        n += 1
        counts = frozen["counts"].get(phase, {})
        if experiment == NAV:
            chance, frequency, loss = navigation_losses(action, counts, loss)
        else:
            chance, frequency = losses(legal, action, counts, rate)
        chance_sum += chance
        frequency_sum += frequency
        if action in legal:
            legal_chance += chance
            legal_frequency += frequency
        else:
            revisits += 1
        if loss is None:
            if experiment != WULFF or action != "stop":
                raise ValueError("Missing cognitive loss")
            continue
        cognitive_sum += loss
        cognitive_n += 1
        if action in legal:
            legal_cognitive += loss
    outside = 0 if rate else revisits
    record = {"responses": n, "outside_support": outside,
              "legal_chance_sum_nll": legal_chance, "legal_base_rate_sum_nll": legal_frequency}
    if "grid_lapse" in frozen:
        record.update(revisits=revisits, chance_sum_nll=None if outside else chance_sum,
                      base_rate_sum_nll=None if outside else frequency_sum)
    if reference:
        record.update(cognitive_responses=cognitive_n, cognitive_sum_nll=cognitive_sum,
                      legal_cognitive_sum_nll=legal_cognitive)
        if experiment == NBACK:
            # The submission is queried only at marked keys. Keep the original
            # three-outcome likelihood separate from the conditional comparison.
            full = cognitive.scored_events(reference_events(experiment, text), reference)
            losses_by_display = [loss for *_, loss in full]
            record.update(nback_displays=len(losses_by_display), nback_display_sum_nll=math.fsum(losses_by_display))
    return record


def evaluate(data, spec, frozen, split, by_participant=False):
    if split not in ("fit", "holdout", "valid", "test") or frozen["version"] != VERSION or frozen["experiment"] != spec["experiment_id"] or frozen["train_sha256"] != spec["splits"]["train"]["sha256"]:
        raise ValueError("Invalid split or mismatched frozen baseline")
    lapse = frozen.get("grid_lapse")
    if spec.get("grid_lapse") != frozen.get("grid_lapse", {}).get("version"):
        raise ValueError("Mismatched frozen grid lapse")
    if lapse and (spec["experiment_id"] != GRID or lapse["version"] != GRID_LAPSE or not 0 <= lapse["rate"] <= 1):
        raise ValueError("Invalid frozen grid lapse")
    source = split if split in ("valid", "test") else "train"
    selected = None if source != "train" else set(frozen["participants"][split])
    train_ids = set(frozen["participants"]["fit"]) | set(frozen["participants"]["holdout"])
    reference = cognitive_reference(spec, frozen["participants"]["fit"]) if "cognitive_baseline" in spec else None
    result = []
    for pid, text in rows(data / f"{source}.jsonl", spec, source):
        if selected is not None and pid not in selected:
            continue
        if source != "train" and pid in train_ids:
            raise ValueError(f"{split} participant overlaps training")
        result.append({"participant": pid, **participant_losses(spec["experiment_id"], text, frozen, reference)})
    total = sum(r["responses"] for r in result)
    if source != "train":
        expected = spec["splits"][source]["responses"]
    else:
        fit_count = sum(sum(c.values()) for c in frozen["counts"].values())
        expected = fit_count if split == "fit" else spec["splits"]["train"]["responses"] - fit_count
    if total != expected or total == 0 or (selected is not None and len(result) != len(selected)):
        raise ValueError(f"Incomplete {split} response coverage")
    outside = sum(r["outside_support"] for r in result)
    revisits = sum(r["revisits"] for r in result) if lapse else outside
    legal_n = total - revisits
    summary = {"version": VERSION, "task_id": spec["task_id"], "split": split,
               "participants": len(result), "responses": total, "outside_support": outside,
               "legal_responses": legal_n, "infinite_nll": bool(outside)}
    if lapse:
        summary.update(grid_lapse=lapse, revisits=revisits)
    for name in ("chance", "base_rate"):
        subtotal = math.fsum(r[f"legal_{name}_sum_nll"] for r in result)
        summary[f"legal_{name}_nll"] = subtotal / legal_n if legal_n else None
        if lapse and not outside:
            subtotal = math.fsum(r[f"{name}_sum_nll"] for r in result)
        summary[f"{name}_nll"] = None if outside else subtotal / total
    if reference:
        cognitive_n = sum(r["cognitive_responses"] for r in result)
        if not cognitive_n:
            raise ValueError("No responses covered by the cognitive model")
        legal_cognitive_n = cognitive_n - revisits
        summary.update(cognitive_model=reference["id"], cognitive_version=reference["version"],
                       cognitive_responses=cognitive_n,
                       cognitive_nll=math.fsum(r["cognitive_sum_nll"] for r in result) / cognitive_n,
                       legal_cognitive_nll=(math.fsum(r["legal_cognitive_sum_nll"] for r in result) / legal_cognitive_n
                                            if legal_cognitive_n else None))
        if spec["experiment_id"] == NBACK:
            displays = sum(r["nback_displays"] for r in result)
            summary.update(nback_displays=displays, nback_display_nll=math.fsum(
                r["nback_display_sum_nll"] for r in result) / displays)
    if by_participant:
        summary["by_participant"] = result
    return summary
