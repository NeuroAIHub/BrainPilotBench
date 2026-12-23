# Predicting Human Rocket and Alien Choices for Treasure · Open modeling

[Task collection](../../../README.md#task-suite) · [Psychology tasks](../README.md) · [Data lock](data.lock)

Participants choose rockets to reach planets, then choose aliens to trade with for treasure. The agent predicts participants' recorded responses from the information available before each response.

> [!NOTE]
> **Agent benchmark results: not yet available.**
> A task-level reference pipeline is not an accepted Agent result or an official Test score.

**Open modeling** · Choose any modeling approach. The [cognitive task](../psych101-zorowitz2023data-exp1/README.md) uses the same data and scoring rules.

## Task at a glance

| Field | Details |
| --- | --- |
| Task ID | `psych101-zorowitz2023data-exp1-open` |
| Source experiment | `zorowitz2023data/exp1.csv` |
| Public data | 111 train and 28 valid participants |
| Agent output | `report.md` and three `submission/seed-N/` model bundles |
| Prediction protocol | `byte_next_v1`: next UTF-8 byte or EOS for marked responses |
| Public metric | `mean_response_nll` ↓, nats per response · public validation only |

## Two decisions per trial

This is the MDP task in the [six-domain panel](../six-domain-selection.csv). Over 201 trials a rocket usually lands on its associated planet and sometimes goes to the other planet. The chances of finding treasure change gradually. Predict the first action before the planet is revealed and the second after the landing but before feedback. Score both literal responses.

The [Zorowitz and Niv pilot release](https://doi.org/10.17605/OSF.IO/2TGJD) combines three screen-layout conditions in this single Psych-101 experiment ID. The displayed names identify stimuli. Their text order does not encode left and right key positions. The [source check](../local-data-isolation.md#trajectory-audit) matched each public history against one original sequence of rocket choices, planets, alien choices and rewards. The full trial table is for maintainer auditing only. It includes held-out participants and must stay outside Agent inputs.

## Run this task

See the [paired protocol](../panel-prompts.md) for the shared parameter budget and submission requirements.

```sh
node dist/cli.js fetch psych101-zorowitz2023data-exp1-open --public
node dist/cli.js prepare psych101-zorowitz2023data-exp1-open --workspace /absolute/new-workspace
```

Follow `.bpb/TASK_PROMPT.md` in the new workspace. Submit `report.md` and the three model bundles under `submission/`. Lower `mean_response_nll` is better. [Private Test](../local-data-isolation.md#private-test-scoring) is evaluated separately by the owner.
