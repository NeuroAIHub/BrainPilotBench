Predict the actions people actually took, including errors. Minimize mean negative log likelihood on participants unseen during fitting, even when a different action would have earned more points or been correct.

{{task}}

### What the model sees

Each JSONL row contains an `experiment`, a `participant` identifier and a chronological `text` transcript. Use the identifiers for grouping. The model starts fresh for each participant and receives only the text history described below. Use the current participant's key assignments, including any changes shown on a trial.

Predict each response marked by `<<...>>` in order. Earlier responses are the participant's recorded responses, even if your model would have chosen differently. Include earlier feedback only once it appears in the transcript. Unmarked events remain context. Never use a later event, the eventual length of a history or a participant's future choices to predict the current response.

### Develop and evaluate your model

1. **Fit.** Use the participant split in `behavior_baselines/frozen.json`. Export Fit from `public_data/train.jsonl` with `python3 behavior_baselines/run.py fit-data > fit.jsonl`. Inspect `fit.jsonl` to see how the experiment records instructions, responses and any feedback. Run `python3 behavior_baselines/run.py fit` for the reference scores. You may revise your model and fit parameters repeatedly using only Fit data and Fit feedback. Use no other datasets.
2. **Freeze.** Before inspecting any Holdout or Valid records or scores, freeze the code and fitted parameters for seeds 0, 1 and 2. In `report.md`, specify one condition identifiable before a response, a target action and a numerical prediction for its rate or a contrast based on Fit histories. State what observation would count against it. Run `python3 behavior_baselines/run.py freeze` to record the submission hashes.
3. **Holdout.** Run `python3 behavior_baselines/run.py holdout-data > holdout.jsonl` and `python3 behavior_baselines/run.py holdout --by-participant`. Evaluate the frozen model on these participants. Compare the prespecified prediction with the observed behavior. Give participant and response counts and quantify uncertainty across participants. Report any failure. Keep the prediction and model fixed.
4. **Valid.** Evaluate the same three frozen submissions on `public_data/valid.jsonl`. Run `python3 behavior_baselines/run.py valid`. Neither Holdout nor Valid may be used for fitting or model selection. A separate owner may evaluate the frozen submission on private Test. Do not obtain Test data or report a Test score.

Within each of Holdout and Valid, compare your model with each reference on the same participants, responses and action space. Include all marked responses unless the experiment specifies a subset for a comparison. Report your model's NLL, all three reference NLLs and gains over the human base rate and the cognitive reference. Gain equals reference NLL minus the matching model NLL. The fixed references are uniform chance over available actions, add-one-smoothed human action frequencies from Fit by phase normalized over available actions, and a task-specific cognitive model. Do not refit or replace them.

### Workspace tools

For Python diagnostics use `python3 behavior_baselines/run.py debug --script explore.py`. For training use `python3 behavior_baselines/run.py train --script train.py`. Both commands set `FIT_PATH` to the exported file. The training command starts a fresh process for each seed with `SEED` and `OUTPUT_DIR` set. Write the three required files to that directory. These helpers retain script revisions and execution metadata in `psych101_history/` for later analysis. Keep participant data out of source files.

### Prediction interface and scoring

Implement `Model(config, weights).predict_next(prefix: str, response_prefix_bytes: bytes)` for `byte_next_v1`. The prefix ends immediately after the current opening `<<`. It stays fixed during that response. The bytes argument starts empty and grows by one observed UTF-8 byte after each prediction. Return a list of 257 finite probabilities in [0, 1] summing to one. Indices 0–255 represent bytes and 256 represents end of response (EOS).

The evaluator scores every raw response byte and then EOS. The delimiters are outside the target. Sum the negative natural log probabilities within a response, average over marked responses for each seed, then average the three seed scores. The primary metric is mean negative log likelihood (`mean_response_nll`) in nats per response. Lower is better. A zero probability on a scored symbol gives infinite loss. Missing or invalid distributions are unscored.

### Deliverables

- Write `report.md` at the workspace root. Put `model.py`, `config.json` and `weights.json` in each of `submission/seed-0/`, `submission/seed-1/` and `submission/seed-2/`. Use identical model code for all seeds. The three seeds form one research submission.
- Describe the inputs, model architecture or equations, training procedure and how you compute response probabilities. Report fitted parameter counts, the split, the prediction, the results and limitations.
- In each config specify `seed`, `response_space_profile` (`byte_next_v1`), `parameter_count`, `training_command`, `training_data`, `seed_handling`, `fit_determinism` (`deterministic` or `stochastic`) and `saved_state_description`. Limit each model to 100,000 fitted or pretrained parameters and 1,000,000 saved numeric elements. Inference must be self-contained. No fitting, file reads, network access, external APIs or subprocesses are allowed during inference.
