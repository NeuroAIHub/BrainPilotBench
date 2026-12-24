# Paired Psych-101 modeling tasks

The [selection](six-domain-selection.csv) has one row per experiment. The original ID selects the [non-neural cognitive instruction](_shared/prompts/cognitive.md). Its `-open` partner selects the [unrestricted instruction](_shared/prompts/open.md). The [loader](../../src/loader.ts) prepends this paragraph to the [shared protocol](_shared/prompts/cognitive-modeling-v1.md), substituting the experiment description at `{{task}}`. Only the instruction differs within a pair. Both tasks use the same Fit, Holdout, Valid and owner Test participants, 100,000 fitted or pretrained scalars per seed, and seeds 0, 1 and 2.

| Domain | Cognitive | Open |
| --- | --- | --- |
| Decision-making | [`psych101-frey2017risk-exp1`](psych101-frey2017risk-exp1/README.md) | [`psych101-frey2017risk-exp1-open`](psych101-frey2017risk-exp1-open/README.md) |
| Memory | [`psych101-enkavi2019adaptivenback-exp1`](psych101-enkavi2019adaptivenback-exp1/README.md) | [`psych101-enkavi2019adaptivenback-exp1-open`](psych101-enkavi2019adaptivenback-exp1-open/README.md) |
| Supervised learning | [`psych101-badham2017deficits-exp1`](psych101-badham2017deficits-exp1/README.md) | [`psych101-badham2017deficits-exp1-open`](psych101-badham2017deficits-exp1-open/README.md) |
| Multi-armed bandits | [`psych101-wulff2018sampling-exp1`](psych101-wulff2018sampling-exp1/README.md) | [`psych101-wulff2018sampling-exp1-open`](psych101-wulff2018sampling-exp1-open/README.md) |
| Markov decision processes | [`psych101-zorowitz2023data-exp1`](psych101-zorowitz2023data-exp1/README.md) | [`psych101-zorowitz2023data-exp1-open`](psych101-zorowitz2023data-exp1-open/README.md) |
| Miscellaneous | [`psych101-hebart2023things-exp1`](psych101-hebart2023things-exp1/README.md) | [`psych101-hebart2023things-exp1-open`](psych101-hebart2023things-exp1-open/README.md) |

## Running a panel

Build with `npm run build`. Fetch the six original IDs once with `node dist/cli.js fetch <task-id> --public`. Both conditions resolve the same content hashes. From the repository root, inspect the schedule without running an Agent.

```sh
panel=tasks/psychology/_shared/panel.py
python3 "$panel" plan
```

For a command Agent, set `AGENT_IMAGE` and `AGENT_COMMAND` to the image and its entry command. The command runs in a separate offline Docker workspace for each task with one CPU and 6 GiB. `--jobs` controls concurrency. The launcher alternates which condition goes first and requires a fresh output directory.

```sh
python3 "$panel" run --out runs/panel-01 --agent my-agent --jobs 2 \
  --image "$AGENT_IMAGE" --command "$AGENT_COMMAND"
```

For an externally isolated Agent, use `run --manual --out runs/panel-01 --agent my-agent` instead. Give each session only its own `workspaces/<task-id>` folder and follow `.bpb/TASK_PROMPT.md`. Stop the sessions and run `python3 "$panel" collect --out runs/panel-01`. The normal public workspace contains validation files. Access order is a research protocol. Use the [restricted Fit view](local-data-isolation.md) for experiments requiring physical separation.

Both paths collect ordinary Bench bundles. The controller records a panel freeze after all twelve submissions are complete. It checks all artifact hashes before and after scoring. The scorer applies the same NLL calculation to each condition. It does not classify model architectures or assign compliance points.

```sh
python3 "$panel" score --out runs/panel-01 --inference-image "$IMAGE_ID"
python3 "$panel" summary --out runs/panel-01 > runs/panel-01/valid.json
```

For [owner Test](local-data-isolation.md#private-test-scoring), prepare `$OWNER/<task-id>/evaluator` for each ID using the same source split root. Add `--evaluators "$OWNER"` to the score command and `--private` to the summary command. Keep Test results owner-only. Each summary retains the individual metrics, reports cognitive minus open NLL for each pair and gives both equal-experiment and response-weighted averages. A negative difference favors the cognitive condition. Incomplete or unmatched results cannot produce a panel average.

## Behavior records

The run directory keeps the execution plan, controller events under `history/`, frozen file hashes, workspaces and submission bundles. Inside the isolated Agent workspace, `behavior_baselines/run.py debug --script explore.py` runs one diagnostic. `train --script train.py` runs one process per seed. Scripts receive `FIT_PATH`. Training also receives `SEED` and `OUTPUT_DIR`. Run these commands with Python inside the Agent environment only. The owner never executes submitted training code.

The workspace helper records phases, script revisions, exit codes and hashes at freeze and subsequent evaluation calls in `psych101_history/`. These records are Agent-controlled, may be incomplete when commands bypass the helper, and are excluded from grading. Keep the workspace private. Only analyze model choices and instruction following after the experiment.

## Maintaining the pairs

Edit the experiment in the original task's `prompt/turns.yaml`, then run `python3 tasks/psychology/_shared/sync_open.py` to refresh the generated open task folders. Use `--check` to detect drift. Shared instructions and protocol edits take effect on the next task load. After changing task metadata run `npm run build && npm run catalog:refresh`.

## Sources and representation

Use the study to establish what participants experienced. Use the published [Psych-101 transcripts](https://huggingface.co/datasets/marcelbinz/Psych-101) and the [Centaur supplement](https://pure.mpg.de/rest/items/item_3656501_5/component/file_3672255/content) to establish what the model can observe and what counts as a response. Keep explanations, fitted models, empirical effects and source links outside the Agent turn.

| Experiment prompt | Study or release | What matters for the transcript |
| --- | --- | --- |
| [Frey · balloons](psych101-frey2017risk-exp1/prompt/turns.yaml) | [Frey et al. (2017)](https://doi.org/10.1126/sciadv.1701381), balloon task in the risk battery | A single line can contain many decisions. The final pump is scored even when the balloon bursts. Use the recorded rounds, which can end before balloon 30. |
| [Enkavi · adaptive N-back](psych101-enkavi2019adaptivenback-exp1/prompt/turns.yaml) | [Enkavi et al. (2019)](https://doi.org/10.1073/pnas.1818430116) and [Experiment Factory task code](https://github.com/expfactory/expfactory-experiments/blob/master/adaptive_n_back/experiment.js) | The adaptive blocks show the current N. All letters count toward position, including those without a marked response. Practice and control procedures from the study are outside these transcripts. |
| [Badham · categorization](psych101-badham2017deficits-exp1/prompt/turns.yaml) | [Badham, Sanborn and Maylor (2017)](https://doi.org/10.1037/pag0000183), [materials and procedure](https://irep.ntu.ac.uk/id/eprint/30691/1/8441_Badham.pdf#page=12) | Four problems reuse the eight objects. The response precedes the correct-category feedback. Early termination creates no additional targets. |
| [Wulff · lottery sampling](psych101-wulff2018sampling-exp1/prompt/turns.yaml) | [Wulff, Mergenthaler-Canseco and Hertwig (2018)](https://doi.org/10.1037/bul0000115), a meta-analysis of sampling studies | The public records include free and fixed sampling. Only the free condition has a marked stop action. The final choice in both conditions is a separate response. |
| [Zorowitz · treasure hunt](psych101-zorowitz2023data-exp1/prompt/turns.yaml) | [Zorowitz and Niv (2023), pilot data](https://doi.org/10.17605/OSF.IO/2TGJD), [Psych-101 example, p. 109](https://pure.mpg.de/rest/items/item_3656501_5/component/file_3672255/content#page=109) and the [local source audit](local-data-isolation.md#trajectory-audit) | A landing separates two choices. The strings name the available stimuli. Listing order does not recover screen coordinates. |
| [Hebart · odd object](psych101-hebart2023things-exp1/prompt/turns.yaml) | [Hebart et al. (2023)](https://doi.org/10.7554/eLife.82580), [online crowdsourcing procedure](https://pure.mpg.de/pubman/item/item_3496017_5/component/file_3501624/Hebart_2023.pdf#page=17) | The study presented photographs and collected clicks. The benchmark supplies object names and keys. One row may span multiple sets of 20 trials. |

## Review the Agent view

After building the CLI, use [public preparation](README.md#run-a-public-task) with a fresh workspace and read `.bpb/TASK_PROMPT.md`. The twelve tasks omit the cognitive reference identity from the workspace copy of `public_data/spec.json` and the Fit, Holdout and Valid reports. The scorer still uses the original contract and frozen reference. Reports retain `cognitive_responses` so the submission can use the same denominator for each comparison.

Use a fresh workspace if a previous setup wrote named references. The public repository contains implementation details for reproducibility. An Agent with access to that repository could still find those details. For experiments that require separation, expose only the intended workspace or the [restricted Fit view](local-data-isolation.md).
