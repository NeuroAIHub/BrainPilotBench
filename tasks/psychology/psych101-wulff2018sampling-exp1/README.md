# Predicting Human Lottery Sampling and Final Choice

[Task collection](../../../README.md#task-suite) · [Psychology tasks](../README.md) · [Data lock](data.lock)

Participants sample two lotteries to learn their outcomes and probabilities before making rewarded choices. The agent predicts participants' recorded responses from the information available before each response.

> [!NOTE]
> **Agent benchmark results: not yet available.**
> A task-level reference pipeline is not an accepted Agent result or an official Test score.

**Cognitive modeling** · Develop a non-neural cognitive model. The [open task](../psych101-wulff2018sampling-exp1-open/README.md) uses the same data and scoring rules.

## Task at a glance

| Field | Details |
| --- | --- |
| Task ID | `psych101-wulff2018sampling-exp1` |
| Source experiment | `wulff2018sampling/exp1.csv` |
| Public data | 3153 train and 789 valid participants |
| Agent output | `report.md` and three `submission/seed-N/` model bundles |
| Prediction protocol | `byte_next_v1`: next UTF-8 byte or EOS for marked responses |
| Public metric | `mean_response_nll` ↓, nats per response · public validation only |

## Overlap between public splits

One Fit transcript occurs twice verbatim. After replacing randomized keys with lottery 1, lottery 2 and stop, 42 of 630 holdout histories and 55 of 789 validation histories match Fit, including the feedback. These cover 575 of 169,123 holdout responses and 1,879 of 190,570 validation responses. Short histories can coincide independently. Keep the published split intact and distinguish these overlaps from a match of actions alone.

## Run this task

For this task, `data.lock` pins public `train.jsonl` and `valid.jsonl` at one immutable Hugging Face commit. It records the size and SHA-256 of each file.

From the repository root, run:

```sh
node dist/cli.js fetch psych101-wulff2018sampling-exp1 --public
node dist/cli.js prepare psych101-wulff2018sampling-exp1 --workspace /absolute/new-workspace
```

The fetch command checks both file sizes and SHA-256 hashes. Prepare reads the content-addressed cached splits and creates `public_data/`. It does not download or rebuild the original 859,179,475-byte source.

If you have an existing verified public package, set `BPB_PSYCH101_PUBLIC_TASK_DIR` to its task directory. That directory must contain `train.jsonl` and `valid.jsonl`. The setup helper checks both hashes.

The task helpers need Python 3.11–3.13 and the standard library only. No package installation is required. The package does not contain official private Test data.

## Submission and evaluation

Each seed bundle must declare its parameter count and saved numeric state. The limits are 100,000 fitted or pretrained parameters and 1,000,000 saved numeric elements. The three seeds form one Agent research episode, not three independent repetitions.

Submit `report.md` and three `submission/seed-N/` bundles, each with `model.py`, `config.json`, and `weights.json`. `Model.predict_next(prefix, response_prefix_bytes)` returns a normalized 257-element list for 256 raw UTF-8 bytes plus EOS 256. The controller sends one causal query at a time; current target bytes and future feedback remain outside the Docker worker. The per-response loss includes the EOS probability and is averaged over only `<<...>>` marked source responses. No class set, numeric grid, rounding rule or output mapping is learned from public valid or Test.

Use fitting participants and fitting-group baseline scores to develop and revise one cognitive model. Freeze the three seed bundles and record a numerical behavioral prediction before viewing internal holdout data or scores. Compare the frozen model with chance, the human action base rate and the **RescorlaWagner** cognitive baseline on the holdout. Report any failed prediction and use the same bundles for public validation. See the [six-domain protocol and commands](../README.md#six-domain-cognitive-modeling-experiment).

The [cognitive reference](../cognitive-baselines.md#wulff-lottery-sampling) covers lottery choices only. Compare it to `lottery_model_nll` on the same choices. Use `mean_response_nll` including free-sampling stops for the primary score and the other two comparisons.

The task refuses `BPB_OFFICIAL_SCORING=1`. A task-scoped controller stages exactly nine frozen files and uses a pinned, network-disabled Docker worker with no current targets or private data mounted. See `../README.md` for the standalone inference image build and immutable-ID scoring command. A deterministic train-only byte-unigram pipeline reference is available at `reference/run_reference.sh`; it has not been fitted for this experiment in this integration.

## Source and provenance

Source experiment: `wulff2018sampling/exp1.csv`; published public package `published-20261002-v1`. BPB profile `byte_next_v1` / metric version `utf8-byte-eos-v1` is new and distinct from the original historical model-token and closed-option protocols.

The original public source is `marcelbinz/Psych-101` at revision `611565c66395e2787cd7e3305149bb75dc138024`.
Its `prompts_training.jsonl` has SHA-256 `7a370a94084acd6f73f20d6559214683cfadcab8a1f69e369df285ba75ccef01`.
Public fetch provides train and valid. The private entry in `data.lock` binds an owner-supplied Test file for [separate scoring of frozen submissions](../local-data-isolation.md#private-test-scoring).
