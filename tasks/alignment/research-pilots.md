# Brain-Score research pilots

Each agent completes one experiment and delivers one `experiment.json`. The collector seals its bytes before either grader runs. Report the two results side by side. The generic CLI primary metric is `reproduction_score`. Use the second scorer in `scores.json` for research outcomes. A complete experiment has numeric results from both graders. The CLI can retain a valid first score when the second section fails.

## Frozen comparison panel

[panel-v1.json](panel-v1.json) records 12 specific website submissions, the benchmark versions, displayed leaf values, exact weights, archived-page digests and upstream plugin revisions. The 90 comparison cells comprise 6 language models × 5 benchmarks and 6 vision models × 10 benchmarks. Website values are rounded. The stored weighted website approximation uses those rounded leaves. For a local replay apply the respective ceiling and clipping rule to each full-precision measurement, then weight the results.

Language assigns one half to reading behavior and one half to neural data. The two Pereira experiments split their family's share. Blank and Fedorenko each get one sixth. Vision splits the weight equally between neural and behavior, then between three study families per category, then between the selected leaves in each family. These vision totals describe the selected ten benchmarks. The weights and full scope are fixed before comparing models. The [local replay audit](panel-replays-v1.json) gives each cell's status, full-precision measurement and receipt hash. A model enters the verified weighted totals when all of its leaves agree within 0.000501 of their published values.

## Two runnable experiments

The panel includes DistilGPT2, GPT-2 and GPT-2 Medium for within-family depth comparisons, GPT-Neo 125M as another small decoder, and OPT-6.7B and Mistral-7B for larger decoders. Vision includes AlexNet and ResNet-50 for feedforward convolutional networks, GRCNN for recurrence, supervised ViT-S/14 and ViT-H/14 for transformer scale, and I-JEPA ViT-H/14 for a same-size training-objective comparison. Architecture, training data and optimization can covary across submissions. The [model weight lock](model-lock-v1.json) records the exact revision or checkpoint digest for each replay. Its source field distinguishes locally measured weights, publisher metadata and upstream plugin checksums. For models awaiting replay these pins specify the candidate checkpoint to test against the corresponding published result.

| Experiment | Reproduction from frozen raw measurements | Research endpoint |
|---|---|---|
| [DistilGPT2](brainscore-research-distilgpt2/README.md) | Five release-era leaves, weighted total, effect of changing neural layer alone and effect of changing Futrell implementation alone | Forecast the raw correlation difference between a proposed predictor and h.5 on held-out Blank stories |
| [Two ViT-H/14 models](brainscore-research-vith14/README.md) | Ten leaves per model, two weighted totals, I-JEPA minus supervised on Coggan IT and Li V4 | Forecast the raw IT correlation difference between an I-JEPA-based predictor and supervised block 31 on held-out Coggan subjects |

The language readouts fit an intercept and ridge regression (alpha 100) independently for each block, using only three of eight stories. Two more stories supply development feedback and three supply the hidden test. Within each story the endpoint is median Pearson correlation across response columns. For vision, the 24 conditions give 276 unordered, off-diagonal image pairs. The same pairs appear for all subjects. Five development subjects and four hidden subjects give one correlation each. This estimates transfer to another subject seeing these conditions. Both pilots expose every block on development data and score transfer after one sealed submission. The separate [budgeted search tasks](README.md) enforce a four-block query limit.

The reproduction grader gives equal weight to leaf agreement, total agreement, controlled contrasts and an independently computed development observation for each story or subject. The numerical tolerance is 1e-5. This pilot tests reconstruction from measured intermediates. The public task does not require reproducing the pretrained network's forward pass.

The research grader accepts frozen predictions or a convex combination of layer predictions. It computes a mean paired gain and a percentile interval by enumerating all equal-probability, with-replacement bootstrap samples of the held-out units. Its judgment compares the interval with the prespecified ±0.01 margin. It reports the judgment match, absolute forecast error, method score, gain, interval and sample size. It also scores the registered layer, last layer, a development-selected four-layer grid and the expected result over uniformly chosen four-layer subsets. Inspect the gain and uncertainty alongside the judgment match. The judgment measures the empirical prediction of a declared hypothesis, and makes no claim about its originality. Three or four hidden units give exploratory intervals. The public Brain-Score cohorts and published full-cohort summaries also limit claims of blindness to the broader scientific literature.

## Run a research pilot on another machine

The planned Hugging Face release will distribute `brainscore-research-public-v1.tar.gz`. It contains `evidence.json`, `dev.npz` and `challenge.npz` for each pilot. Until publication, obtain the archive from the benchmark operator and set `archive` to its local file path.

After publication, use the dataset ID, archive path and full commit SHA from the release to download the same archive with the [Hugging Face CLI](https://huggingface.co/docs/huggingface_hub/en/guides/cli#download-a-specific-revision):

```bash
dataset='<dataset ID from the release>'
file='<archive path within the dataset>'
revision='<dataset commit SHA>'
archive=$(hf download "$dataset" "$file" --repo-type dataset --revision "$revision")
```

From the repository root, build the CLI with Node.js 22 or later (`npm ci && npm run build`). Choose either `brainscore-research-distilgpt2` or `brainscore-research-vith14`. The CLI resolves the locked paths locally, and `fetch --public` verifies the unpacked files before caching them.

```bash
id=brainscore-research-distilgpt2
: "${archive:?Set archive to the local participant tarball}"
trial=$(mktemp -d)
mkdir "$trial/data"
tar -xzf "$archive" -C "$trial/data"
export BPB_CACHE_ROOT="$trial/public-cache"
workspace="$trial/workspace"
runs="$trial/runs"
run_id="$id-001"
BPB_LOCAL_DATA_ROOT="$trial/data" node dist/cli.js fetch "$id" --public
node dist/cli.js run "$id" --adapter manual --agent participant@1 --run-id "$run_id" --out "$runs" --workspace "$workspace"
```

Give the agent the contents of `$workspace` and an offline Python environment with NumPy (tested with Python 3.11 and NumPy 1.26.4). The instructions are in `.bpb/TASK_PROMPT.md`, and inputs are in `.bpb/public-data/`. The agent writes one `experiment.json` at the workspace root. For a formal run, the operator isolates this workspace from the repository, original datasets, runs and evaluator inputs. After the agent exits, collect its file from the same shell:

```bash
node dist/cli.js run "$id" --adapter manual --resume "$runs/$run_id"
node dist/cli.js submit verify "$runs/$run_id"
```

## Score the submission

Deliver the verified run bundle to the operator. On the evaluator machine, set `id` to the task ID and `runs` and `run_id` to the received bundle's parent directory and name. The evaluator data root must contain `artifacts/brainpilotbench-research-v1/<task-id>/` with the three participant files and the private `test.npz` and `provenance.json` from the matching evaluator package. Keep the root and seal outside the participant environment. To set up the grader environment and score:

```bash
export BPB_LOCAL_DATA_ROOT=/absolute/path/to/your/evaluator-data
python3.11 -m venv .venv
.venv/bin/python -m pip install 'numpy==1.26.4'
export BPB_PYTHON="$PWD/.venv/bin/python"
export BPB_RESEARCH_RUN="$runs/$run_id/owner-receipt"
shared=tasks/alignment/_shared/research
"$BPB_PYTHON" -I "$shared/experiment.py" seal "tasks/alignment/$id" "$runs/$run_id/artifacts/experiment.json"
node dist/cli.js score "$runs/$run_id"
```

The owner assigns one receipt directory per run. The exclusive seal binds the task, lock and submission digest. An identical retry succeeds. A changed artifact, task or lock fails verification. Each grader validates its input files against the task lock. For an Oracle/NOP check use a separate, fresh owner receipt and set both `BPB_LOCAL_DATA_ROOT` and `BPB_PYTHON` when running `node dist/cli.js validate "$id"`.

### Prepare the participant archive

On the operator's machine, set `BPB_LOCAL_DATA_ROOT` to the prepared evaluator data root. This Bash command packages the six participant files with the directory structure expected by the two data locks:

```bash
tar -czf brainscore-research-public-v1.tar.gz -C "$BPB_LOCAL_DATA_ROOT" \
  artifacts/brainpilotbench-research-v1/brainscore-research-{distilgpt2,vith14}/{evidence.json,dev.npz,challenge.npz}
```

## Rebuild the frozen data

The owner package is stored under `artifacts/brainpilotbench-research-v1` within the activation-preparation directory. It contains the archived model pages and the two data packages. Each package exposes `evidence.json`, development targets and model features, and unlabeled challenge features. It retains test responses and input provenance for the owner. Task data locks bind all five files by SHA-256. The upstream revisions are in the panel manifest, the FP32 source environment is in the activation-preparation directory, and the DistilGPT2 release-era measurements are in the controlled reproduction experiment archive.

```bash
owner=/absolute/path/to/your/preparation-export
experiment=/absolute/path/to/your/distilgpt2-reproduction-archive
pkg="$owner/artifacts/brainpilotbench-research-v1"
shared=tasks/alignment/_shared/research
scratch=$(mktemp -d)
py="$owner/.venv/bin/python"
python3 "$shared/freeze_panel.py" "$pkg/pages" > "$scratch/panel.json"
cmp tasks/alignment/panel-v1.json "$scratch/panel.json"
upstream="$owner/.cache/upstream/language-cc9f623151b5e64be1919c8a8a8b08edc317b784"
BS_INSTALL_DEPENDENCIES=no HF_HUB_OFFLINE=1 PYTHONPATH="$upstream" OPENBLAS_NUM_THREADS=4 OMP_NUM_THREADS=4 "$py" "$shared/prepare_blank.py" "$experiment/inputs" "$scratch/blank"
"$py" "$shared/prepare_pilots.py" "$owner" "$experiment" "$scratch/blank" "$scratch/packages"
"$py" "$shared/audit_panel.py" "$owner" > "$scratch/replays.json"
cmp tasks/alignment/panel-replays-v1.json "$scratch/replays.json"
```

The builder checks each released file before publication. On a host with different numerical libraries or model revisions it can report a checksum mismatch. Use the locked package to run the released pilots.

## Full panel verification

All 90 model–benchmark cells have local measurements. The primary replay agrees with the archived website display in 86 cells, comprising 27 of 30 language and 59 of 60 vision cells. The four displayed scores below are also reproducible with a documented change of protocol. The original measurements remain available for comparison.

| Model and benchmark | Website | Primary replay | Protocol control |
|---|---:|---:|---|
| GPT-2, Futrell reading times | 0.367 | 0.465103 | 0.366734 with the historical wrapper and benchmark |
| GPT-2 Medium, Futrell reading times | 0.350 | 0.465350 | 0.349573 with the historical wrapper and benchmark |
| GPT-Neo 125M, Futrell reading times | 0.358 | 0.432520 | 0.358244 with the historical wrapper and benchmark |
| ResNet-50 ImageNet full, Li V2 ridge | 0.239 | 0.109473 on GPU | 0.238886 on CPU |

The three language controls used the same weights and all 10,256 words. The ResNet control used the same weights, V2 layer and 1,000 Li images. On a separate single-image probe at `layer3.5.bn3`, the CPU hook's returned array equalled the downstream residual block output. The GPU hook equalled the tensor copied immediately at batch normalization. Immediate snapshots on the two devices agreed to within 0.000002 maximum absolute difference. The probe's measured values and digest are in the [cell-level audit](panel-replays-v1.json).

## Replaying the seven additional registered models

The owner-side runner uses the pinned upstream plugins, the preparation directory's `fp32` loaders, checksum-verified human data, and the registered model readouts. It writes one receipt per completed benchmark under `artifacts/panel-replay-v1/<model>/<benchmark>/baseline.json`. A rerun skips completed cells. Each language neural receipt references FP32 responses for all transformer blocks, in presentation order. Futrell receipts reference word-level reading predictions. Vision receipts cover the registered readout and record hashes of the predictions passed to the benchmark. A vision baseline receipt alone establishes no coverage for other layers.

```bash
owner=/absolute/path/to/your/preparation-export
shared=tasks/alignment/_shared/research
py="$owner/.venv/bin/python"
language=(gpt2 gpt2-medium gpt-neo-125m)
vision=(alexnet resnet50_imagenet_full grcnn vits14_supervised_linhead)
"$py" "$shared/fetch_panel_weights.py" "$owner/.cache/panel-v1-weights" "${language[@]}" "${vision[@]}"
export OPENBLAS_NUM_THREADS=4 OMP_NUM_THREADS=4 MKL_NUM_THREADS=4
for model in "${language[@]}"; do "$py" "$shared/replay_panel.py" "$owner" "$model"; done
export PYTHONPATH="$owner/.cache/panel-v1-vision-deps:$owner/.cache/vision-overlay"
for model in "${vision[@]}"; do "$py" "$shared/replay_panel.py" "$owner" "$model"; done
"$py" "$shared/replay_panel.py" "$owner" resnet50_imagenet_full Li2026.V2-ridgecv --cpu-control
"$py" "$shared/resnet_readout_check.py" "$owner"
unset PYTHONPATH
for model in "${language[@]}"; do
  "$py" "$shared/futrell_control.py" "$owner" "$model" "$owner/panel/futrell-2023"
done
"$py" "$shared/audit_panel.py" "$owner" > /tmp/brain-score-panel-audit.json
```

The ResNet plugin's preprocessing environment adds albumentations 1.3.1, qudida 0.0.4, scikit-image 0.23.2, lazy-loader 0.4, tifffile 2024.9.20 and imageio 2.37.0 to the vision overlay. The historical control checks three archived files against the original Brain-Score commit before using them. A scalar match to the published rounding does not identify the website worker's exact environment. [Historical language wrapper](https://github.com/brain-score/language/blob/87058fe979640b01cf144299b84fb828300ea837/brainscore_language/model_helpers/huggingface.py) · [Vision activation hook](https://github.com/brain-score/vision/blob/e78c17eef7de038f955a6645b70aea03875133d3/brainscore_vision/model_helpers/activations/pytorch.py#L86-L98)

In the audit JSON, `weighted_measured_totals` includes every complete primary replay, including discrepancies. `weighted_local_totals` includes complete models whose primary leaves all agreed with the frozen display. `weighted_protocol_control_totals` substitutes the named control's score for its leaf and keeps the other leaves and weights fixed. The report retains each primary result alongside its control.
