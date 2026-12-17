# Modeling Human Choices on a Hidden Binary Grid

[Task collection](../../../README.md#task-suite) · [Psychology tasks](../README.md) · [Data lock](data.lock)

Participants are instructed to select unrevealed locations on a 7×7 grid and find ones while avoiding zeros; some recorded choices revisit revealed cells. The agent predicts participants' recorded responses from the information available before each response.

> [!NOTE]
> **Agent benchmark results: not yet available.**
> A task-level reference pipeline is not an accepted Agent result or an official Test score.

## Standalone diagnostic

The six-domain panel now uses [Zorowitz](../psych101-zorowitz2023data-exp1/README.md) for MDP. The 707 public records contain just 16 distinct complete histories. All 113 holdout and 142 validation histories also occur in Fit, despite disjoint participant IDs. Scores here measure prediction on repeated histories.

The frozen **NeighborMix** comparator adapts the [Kumar et al. neighborhood heuristic](https://journals.plos.org/ploscompbiol/article?id=10.1371/journal.pcbi.1011316). It mixes uniform choices over unrevealed orthogonal neighbors of known ones, all unrevealed cells and all 49 cells. If the first set is empty, it falls back to the second.

| Split | Chance NLL | Frequency NLL | NeighborMix NLL |
| --- | ---: | ---: | ---: |
| Holdout | 3.656210 | 3.567032 | 2.698605 |
| Public validation | 3.651975 | 3.563460 | 2.749978 |

## Task at a glance

| Field | Details |
| --- | --- |
| Task ID | `psych101-kumar2023disentangling-exp1` |
| Source experiment | `kumar2023disentangling/exp1.csv` |
| Public data | 565 train and 142 valid participants |
| Agent output | `report.md` and three `submission/seed-N/` model bundles |
| Prediction protocol | `byte_next_v1`: next UTF-8 byte or EOS for marked responses |
| Public metric | `mean_response_nll` ↓, nats per response · public validation only |

## Run this task

For this task, `data.lock` pins public `train.jsonl` and `valid.jsonl` at one immutable Hugging Face commit. It records the size and SHA-256 of each file.

From the repository root, run:

```sh
node dist/cli.js fetch psych101-kumar2023disentangling-exp1 --public
node dist/cli.js prepare psych101-kumar2023disentangling-exp1 --workspace /absolute/new-workspace
```

The fetch command checks both file sizes and SHA-256 hashes. Prepare reads the content-addressed cached splits and creates `public_data/`. It does not download or rebuild the original 859,179,475-byte source.

If you have an existing verified public package, set `BPB_PSYCH101_PUBLIC_TASK_DIR` to its task directory. That directory must contain `train.jsonl` and `valid.jsonl`. The setup helper checks both hashes.

The task helpers need Python 3.11–3.13 and the standard library only. No package installation is required. The package does not contain official private Test data.

## Submission and evaluation

Each seed bundle must declare its parameter count and saved numeric state. The limits are 100,000 fitted or pretrained parameters and 1,000,000 saved numeric elements. The three seeds form one Agent research episode, not three independent repetitions.

Submit `report.md` and three `submission/seed-N/` bundles, each with `model.py`, `config.json`, and `weights.json`. `Model.predict_next(prefix, response_prefix_bytes)` returns a normalized 257-element list for 256 raw UTF-8 bytes plus EOS 256. The controller sends one causal query at a time; current target bytes and future feedback remain outside the Docker worker. The per-response loss includes the EOS probability and is averaged over only `<<...>>` marked source responses. No class set, numeric grid, rounding rule or output mapping is learned from public valid or Test.

Use fitting participants and fitting-group baseline scores to develop and revise one cognitive model. Freeze the three seed bundles and record a numerical behavioral prediction before viewing internal holdout data or scores. Compare the frozen model with chance, the human action base rate and the **NeighborMix** cognitive baseline on the holdout. Report any failed prediction and use the same bundles for public validation. See the [six-domain protocol and commands](../README.md#six-domain-cognitive-modeling-experiment).

The task refuses `BPB_OFFICIAL_SCORING=1`. A task-scoped controller stages exactly nine frozen files and uses a pinned, network-disabled Docker worker with no current targets or private data mounted. See `../README.md` for the standalone inference image build and immutable-ID scoring command. A deterministic train-only byte-unigram pipeline reference is available at `reference/run_reference.sh`; it has not been fitted for this experiment in this integration.

## Handling revisits

Starting with task version `0.7-byte-next-v1`, both chance and human frequency use `revisit-mle-v1`. At a given step, the base policy assigns probability only to unrevealed cells. Chance is uniform there. Frequency uses fitting-group coordinate counts plus one per cell, normalized on that set. Each policy mixes in a uniform draw over all 49 cells. For base probability `p`, the scored probability is `(1 − ε) p + ε/49`.

With `r` cells already revealed, the revisit probability under either mixture is `ε r/49`. The evaluator maximizes the Bernoulli likelihood of the fitting participants' revisit indicators conditional on their pre-choice boards, with one shared ε in [0, 1]. The fitting group has 7,817 revisits among 204,266 decisions (3.827%). The fitted mixture weight is 0.144577963. A uniform draw can also select an unrevealed cell, so these two quantities differ. The weight is a model parameter and does not establish what motivated a participant's choice.

The frozen rate and fitting counts are stored under `grid_lapse` in `behavior_baselines/frozen.json`. Report the full-sample NLL, revisit count and the separate unrevealed-only NLL. For that diagnostic, average the same losses on the subset without conditioning the probabilities again. Earlier contracts without a lapse component retain their original zero mass on revisits.

## Source and provenance

Source experiment: `kumar2023disentangling/exp1.csv`; published public package `published-20261002-v1`. BPB profile `byte_next_v1` / metric version `utf8-byte-eos-v1` is new and distinct from the original historical model-token and closed-option protocols.

The original public source is `marcelbinz/Psych-101` at revision `611565c66395e2787cd7e3305149bb75dc138024`.
Its `prompts_training.jsonl` has SHA-256 `7a370a94084acd6f73f20d6559214683cfadcab8a1f69e369df285ba75ccef01`.
The current `data.lock` fetches only the public train and valid splits for this task.
