# Six-domain experiment prompts

Each task has one English turn. Its `send` field describes the experiment, the response being predicted and what is observable at each decision. The [common template](_shared/prompts/cognitive-modeling-v1.md) defines the modeling objective, Fit and evaluation sequence, frozen submissions, scoring and deliverables. Edit the experiment in its own `prompt/turns.yaml` or the protocol once in the template.

The [task loader](../../src/loader.ts) reads `template: cognitive-modeling-v1` and replaces the single `{{task}}` slot with the turn text. The runner and the generated `.bpb/TASK_PROMPT.md` use that expanded turn. The Markdown file also includes the task ID and summary. Turns without a template retain their existing behavior.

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

After building the CLI, use [public preparation](README.md#run-a-public-task) with a fresh workspace and read `.bpb/TASK_PROMPT.md`. The six tasks omit the cognitive reference identity from the workspace copy of `public_data/spec.json` and the Fit, Holdout and Valid reports. The scorer still uses the original contract and frozen reference. Reports retain `cognitive_responses` so the submission can use the same denominator for each comparison.

Use a fresh workspace if a previous setup wrote named references. The public repository contains implementation details for reproducibility. An Agent with access to that repository could still find those details. For experiments that require separation, expose only the intended workspace or the [restricted Fit view](local-data-isolation.md).
