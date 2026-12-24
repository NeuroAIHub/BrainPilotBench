# Predicting Human Balloon Pumping and Stopping · Open modeling

[Task collection](../../../README.md#task-suite) · [Psychology tasks](../README.md) · [Data lock](data.lock)

Participants pump a balloon for points or stop to collect the accumulated points. The agent predicts participants' recorded responses from the information available before each response.

> [!NOTE]
> **Agent benchmark results: not yet available.**
> A task-level reference pipeline is not an accepted Agent result or an official Test score.

**Open modeling** · Choose any modeling approach. The [cognitive task](../psych101-frey2017risk-exp1/README.md) uses the same data and scoring rules.

## Task at a glance

| Field | Details |
| --- | --- |
| Task ID | `psych101-frey2017risk-exp1-open` |
| Source experiment | `frey2017risk/exp1.csv` |
| Public data | 1064 train and 267 valid participants |
| Agent output | `report.md` and three `submission/seed-N/` model bundles |
| Prediction protocol | `byte_next_v1`: next UTF-8 byte or EOS for marked responses |
| Public metric | `mean_response_nll` ↓, nats per response · public validation only |

## Run this task

See the [paired protocol](../panel-prompts.md) for the shared parameter budget and submission requirements.

```sh
node dist/cli.js fetch psych101-frey2017risk-exp1-open --public
node dist/cli.js prepare psych101-frey2017risk-exp1-open --workspace /absolute/new-workspace
```

Follow `.bpb/TASK_PROMPT.md` in the new workspace. Submit `report.md` and the three model bundles under `submission/`. Lower `mean_response_nll` is better. [Private Test](../local-data-isolation.md#private-test-scoring) is evaluated separately by the owner.
