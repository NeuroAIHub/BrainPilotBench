# Predicting Human Lottery Sampling and Final Choice · Open modeling

[Task collection](../../../README.md#task-suite) · [Psychology tasks](../README.md) · [Data lock](data.lock)

Participants sample two lotteries to learn their outcomes and probabilities before making rewarded choices. The agent predicts participants' recorded responses from the information available before each response.

> [!NOTE]
> **Agent benchmark results: not yet available.**
> A task-level reference pipeline is not an accepted Agent result or an official Test score.

**Open modeling** · Choose any modeling approach. The [cognitive task](../psych101-wulff2018sampling-exp1/README.md) uses the same data and scoring rules.

## Task at a glance

| Field | Details |
| --- | --- |
| Task ID | `psych101-wulff2018sampling-exp1-open` |
| Source experiment | `wulff2018sampling/exp1.csv` |
| Public data | 3153 train and 789 valid participants |
| Agent output | `report.md` and three `submission/seed-N/` model bundles |
| Prediction protocol | `byte_next_v1`: next UTF-8 byte or EOS for marked responses |
| Public metric | `mean_response_nll` ↓, nats per response · public validation only |

## Overlap between public splits

One Fit transcript occurs twice verbatim. After replacing randomized keys with lottery 1, lottery 2 and stop, 42 of 630 holdout histories and 55 of 789 validation histories match Fit, including the feedback. These cover 575 of 169,123 holdout responses and 1,879 of 190,570 validation responses. Short histories can coincide independently. Keep the published split intact and distinguish these overlaps from a match of actions alone.

## Run this task

See the [paired protocol](../panel-prompts.md) for the shared parameter budget and submission requirements.

```sh
node dist/cli.js fetch psych101-wulff2018sampling-exp1-open --public
node dist/cli.js prepare psych101-wulff2018sampling-exp1-open --workspace /absolute/new-workspace
```

Follow `.bpb/TASK_PROMPT.md` in the new workspace. Submit `report.md` and the three model bundles under `submission/`. Lower `mean_response_nll` is better. [Private Test](../local-data-isolation.md#private-test-scoring) is evaluated separately by the owner.
