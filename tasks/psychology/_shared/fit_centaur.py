"""Offline, pooled Fit-only likelihoods for the six Centaur comparators.

The evaluation path in cognitive_baselines.py requires only the standard library.
Here each objective returns the mean loss of the complete Fit set in a single step.
"""
from collections import Counter

import torch
import torch.nn.functional as F

import cognitive_baselines as cognitive


def train(initial, objective):
    from schedulefree import AdamWScheduleFree

    parameter = torch.nn.Parameter(initial)
    optimizer = AdamWScheduleFree([parameter], lr=0.1)
    optimizer.train()
    for _ in range(1000):
        optimizer.zero_grad()
        loss = objective(parameter)
        if not torch.isfinite(loss):
            raise ValueError("Non-finite Fit likelihood")
        loss.backward()
        optimizer.step()
    optimizer.eval()
    return parameter.detach()


def observations(sequences, cls):
    for sequence in sequences:
        for _, legal, action, state in cognitive.states(sequence, cls()):
            yield state, legal.index(action)


def rational(sequences, cls):
    counts = torch.zeros((2, 2), dtype=torch.float64)
    # Group identical logits to compute the exact full-batch cross entropy.
    for (ideal, action), count in Counter(observations(sequences, cls)).items():
        counts[ideal, action] = count

    def objective(theta):
        return -(counts * theta.log_softmax(1)).sum() / counts.sum()

    return {"theta": train(torch.zeros_like(counts), objective).tolist()}


def exemplars(sequences):
    data = torch.tensor(list(observations(sequences, cognitive.Exemplars)), dtype=torch.float64)
    evidence, second = data.T

    def objective(beta):
        return F.binary_cross_entropy_with_logits(beta * evidence, 1 - second)

    return {"beta": train(torch.zeros((), dtype=torch.float64), objective).item()}


def objects(sequences):
    names = {}

    def pairs():
        for words, choice in observations(sequences, cognitive.OddOneOut):
            # Relabel the odd item as the first index only in this Fit likelihood.
            indices = [names.setdefault(word, len(names)) for word in words]
            yield indices[choice:] + indices[:choice]

    i, j, k = torch.tensor(list(pairs()), dtype=torch.long).T
    n = len(names)
    offsets = torch.stack([j * n + k, k * n + i, i * n + j]).flatten()

    def objective(vectors):
        # Evaluate all pairs via the Gram matrix without expanding trial x 3 x 16.
        similarities = (vectors @ vectors.T).flatten()
        logits = similarities.index_select(0, offsets).view(3, -1)
        return (logits.logsumexp(0) - logits[0]).mean()

    vectors = train(0.1 * torch.randn(n, 16, dtype=torch.float64), objective)
    return {"vectors": dict(zip(names, vectors.tolist(), strict=True))}


def batches(episodes):
    """At step t only the first n episodes are active. Never pad missed actions."""
    if not episodes or any(not episode for episode in episodes):
        raise ValueError("Expected nonempty Fit histories")
    episodes.sort(key=len, reverse=True)
    for t in range(len(episodes[0])):
        rows = []
        for episode in episodes:
            if len(episode) <= t:
                break
            rows.append(episode[t])
        yield torch.tensor(rows, dtype=torch.float64).T


def two_step_trials(sequences):
    journeys = []
    for sequence in sequences:
        trials = []
        for phase, legal, action, (_, reward), _ in sequence:
            if phase == "rocket":
                rocket = legal.index(action)
                previous_reward = reward or 0
            else:
                partner = 2 * int(phase == "red") + legal.index(action)
                trials.append((rocket, partner, previous_reward))
        journeys.append(trials)
    for rocket, partner, reward in batches(journeys):
        yield (F.one_hot(rocket.long(), 2), F.one_hot(partner.long(), 4), reward[:, None])


def dual_loss(params, trials):
    mix, alpha, eligibility, stickiness, beta = params
    n = len(trials[0][0])
    rockets, aliens = beta.new_zeros((n, 2)), beta.new_zeros((n, 4))
    repeat = torch.zeros_like(rockets)
    scores, targets = [], []
    for step, (rocket, partner, reward) in enumerate(trials):
        n = len(rocket)
        if step:
            # Feedback for the previous trade is revealed at this step.
            repeat, traded = repeat[:n], traded[:n]
            rockets, aliens = rockets[:n], aliens[:n]
            before = (aliens * traded).sum(1, keepdim=True)
            error = reward - before
            rockets = rockets + repeat * alpha * (before - rockets + eligibility * error)
            aliens = aliens + traded * alpha * error

        blue, red = aliens.view(n, 2, 2).max(2).values.T
        planned = 0.4 * (blue - red)
        first = (1 - mix) * (rockets[:, 0] - rockets[:, 1]) + mix * planned
        first = first + stickiness * (repeat[:, 0] - repeat[:, 1])
        on_blue = partner[:, :2].sum(1).bool()
        second = torch.where(on_blue, aliens[:, 0] - aliens[:, 1], aliens[:, 2] - aliens[:, 3])
        scores.extend((first, second))
        targets.extend((rocket[:, 0], partner[:, 0] + partner[:, 2]))
        repeat, traded = rocket, partner
    return F.binary_cross_entropy_with_logits(beta * torch.cat(scores), torch.cat(targets).to(beta))


def dual_systems(sequences):
    trials = list(two_step_trials(sequences))

    def transform(raw):
        return (*raw[:3].sigmoid(), raw[3].tanh(), raw[4])

    initial = torch.randn(5, dtype=torch.float64)
    initial[4] *= 0.01
    raw = train(initial, lambda vector: dual_loss(transform(vector), trials))
    names = ("mix", "alpha", "eligibility", "stickiness", "beta")
    return {name: value.item() for name, value in zip(names, transform(raw), strict=True)}


def lottery_trials(sequences):
    problems = []
    for sequence in sequences:
        for phase, legal, action, context, _ in sequence:
            start, reward = cognitive.lottery_observation(context)
            if start:
                problems.append([])
            problems[-1].append((legal.index(action), phase == "sample_free", reward or 0,
                                 reward is not None))
    for choice, free, reward, observed in batches(problems):
        yield choice.long(), free.bool(), reward[:, None], observed[:, None]


def rw_loss(params, trials):
    positive, negative, initial, weights = params
    n = len(trials[0][0])
    values = initial.expand(n, 3)
    previous = torch.zeros_like(values)
    counts = torch.zeros_like(values)
    history, repetitions, frequencies, targets, available = [], [], [], [], []
    for choice, free, reward, observed in trials:
        n = len(choice)
        values, previous = values[:n], previous[:n]
        counts = counts[:n] + previous
        # Stop has no reward. Its value stays at the common starting value.
        delta = reward - values
        values = values + previous * observed * torch.where(delta >= 0, positive, negative) * delta
        history.append(values)
        repetitions.append(previous)
        frequencies.append(counts)
        targets.append(choice)
        available.append(free)
        previous = F.one_hot(choice, 3)

    a, b, c = weights
    scores = a * torch.cat(history) + b * torch.cat(repetitions) + c * torch.cat(frequencies)
    scores[:, 2] = scores[:, 2].masked_fill(~torch.cat(available), -torch.inf)
    return F.cross_entropy(scores, torch.cat(targets))


def lotteries(sequences):
    trials = list(lottery_trials(sequences))

    def transform(raw):
        return (*raw[:2].sigmoid(), 100 * raw[2].tanh(), raw[3:])

    initial = 0.01 * torch.randn(6, dtype=torch.float64)
    raw = train(initial, lambda vector: rw_loss(transform(vector), trials))
    positive, negative, start, weights = transform(raw)
    return {"alpha_positive": positive.item(), "alpha_negative": negative.item(),
            "initial": start.item(), "weights": weights.tolist()}


def fit(experiment, sequences):
    torch.set_num_threads(1)
    torch.manual_seed(42)
    name = cognitive.MODELS[experiment]
    if name == "Rational":
        return rational(sequences, cognitive.RATIONAL_TASKS[experiment])
    if name == "GCM1":
        return exemplars(sequences)
    if name == "OOO16":
        return objects(sequences)
    if name == "DualSystems":
        return dual_systems(sequences)
    if name == "RescorlaWagner":
        return lotteries(sequences)
    raise ValueError(f"Unknown Centaur comparator: {name}")
