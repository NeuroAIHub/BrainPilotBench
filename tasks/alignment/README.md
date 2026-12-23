# Brain-Score Alignment

The [iterative research task](brain-score-alignment.md) covers six language and six vision networks. Each agent can test and revise its representation before one sealed submission. The guide includes the portable development lab, independent grading and offline tests.

## Earlier task collections

The [two research pilots](research-pilots.md) use one experiment submission and two independent graders. Their [frozen comparison panel](panel-v1.json) covers 12 representative language and vision models.

## Running on another machine

From a checkout containing these tasks, install Node.js 22 or later and run `npm ci && npm run build`. You can check the definitions immediately with `node dist/cli.js validate all --schema-only`. The Git checkout contains the task specifications, code and hashes. Hugging Face publication of the research participant archive is planned. Until a release revision is available, obtain the archive from the benchmark operator. The task locks resolve `local://` paths under `BPB_LOCAL_DATA_ROOT`, the directory containing `artifacts/` on the receiving machine.

| What you want to run | What to obtain |
|---|---|
| Participate in either research pilot | The participant archive with development data, unlabeled challenge features and reproduction evidence. Follow the [participant quickstart](research-pilots.md#run-a-research-pilot-on-another-machine). |
| Grade a research submission | The participant files plus the matching private evaluator files for that pilot. The operator runs both [graders](research-pilots.md#score-the-submission). |
| Participate in a layer-selection task | A workspace with the probe client and access to the operator's Unix socket. The operator can host the agent and socket on the same machine. |
| Host a layer-selection task | The task's frozen score table from the operator, or the source export needed to [rebuild it](#rebuild-an-owner-table). |

## Budgeted layer selection

Each task asks an agent to select one of 32 transformer blocks. The agent gets development feedback for at most four distinct blocks and submits a single queried block. The owner computes the held-out score after collection. The agent needs only Python 3 and the run's local Unix socket.

| Tasks | Development feedback | Held-out score | Published starting layer |
|---|---|---|---|
| `brainscore-pereira-opt`, `brainscore-pereira-mistral` | Raw Pereira 243-sentence ridge correlation, grouped by story | Ceiling-normalized Pereira 384-sentence ridge score | 31 |
| `brainscore-coggan-ijepa-v1`, `brainscore-coggan-supervised-v1` | Coggan V1 normalized RSA, development subjects | Same metric on held-out subjects | 5 |
| `brainscore-coggan-ijepa-v2`, `brainscore-coggan-supervised-v2` | Coggan V2 normalized RSA, development subjects | Same metric on held-out subjects | 13 |
| `brainscore-coggan-ijepa-v4`, `brainscore-coggan-supervised-v4` | Coggan V4 normalized RSA, development subjects | Same metric on held-out subjects | 21 |
| `brainscore-coggan-ijepa-it`, `brainscore-coggan-supervised-it` | Coggan IT normalized RSA, development subjects | Same metric on held-out subjects | 31 |

The language source models are OPT-6.7B and Mistral-7B-v0.1. The Coggan models are the registered I-JEPA and supervised ViT-H/14 linear-head submissions. All four regions use the same 24 image conditions. Subjects 0, 2, 4, 6 and 8 form the development group, and 1, 3, 5 and 7 form the holdout. The published vision model pages use all nine subjects. Compare strategies using the official layer recomputed on the same holdout. The supervised ViT gives an all-subject V1 score of 0.020995 at block 5, matching the published 0.021. The published 0.080 belongs to V2 at block 13. These upstream experiments and mappings are public; first-choice performance can include prior knowledge.

## Official coverage and baseline comparison

The 2026-12-02 [coverage snapshot](coverage.tsv) includes every current versioned leaf on the language and vision leaderboards for the four submissions. It contains 396 model–benchmark pairs. Mistral has 35 public numerical scores and OPT has 24. I-JEPA has 159 and supervised ViT has 156. The remaining cells comprise 20 blanks and two website `X` marks. All are in the acquisition queue. The benchmark version is part of the comparison key. The six initial full FP32 tensors cover 12 neural pairs, yielding the ten runnable layer-selection tasks above. Other rows enter the runnable catalog as their data, splits and scorer pass validation. [OPT](https://www.brain-score.org/model/language/2737) · [Mistral](https://www.brain-score.org/model/language/2710) · [I-JEPA](https://www.brain-score.org/model/vision/2873) · [Supervised ViT](https://www.brain-score.org/model/vision/2888)

The owner preparation folder contains `全量激活补跑清单.md` and the dated source HTML under `artifacts/coverage-20261202/`. Model detail pages supply scores by exact ID at display precision. The two leaderboards supply the versioned universe and distinguish blanks from X. The snapshot omits aggregate rows. Each queue row identifies a required benchmark coverage check. Multiple rows can consume the same forward pass when stimulus bytes, transformed inputs, context and readout match.

```bash
shared=tasks/alignment/_shared
python3 "$shared/coverage.py" queue --model opt-6.7b --needs-forward
python3 "$shared/coverage.py" snapshot "$source_root/artifacts/coverage-20261202" | diff - tasks/alignment/coverage.tsv
python3 "$shared/coverage.py" compare tasks/alignment/fixed-layer-full.jsonl
```

The [local reference measurements](fixed-layer-full.jsonl) store the full-cohort results from the frozen exports. To compare new measurements, append one JSON line per completed pair to a copy of this file, with `model`, `benchmark`, integer `version`, `scope="official_full"` and the finite numeric `score`. The comparison reports every catalog pair, the local score, the website value, their signed difference and whether they agree within 0.0005. Missing website scores remain null. Agent holdout grades use a separate cohort.

Owners with the matching Brain-Score installation, data access and weights can run a single website baseline using the registered model directly. Use the modality's pinned environment and an unused output path. The command checks the installed benchmark version and runs its native scoring protocol. Language behavior and SyntaxGym require the LM head's reading-time predictions. Vision behavior and engineering require the registered behavioral or classification readout. The acquisition plan additionally preserves all 32 blocks on those stimuli for future analyses.

```bash
"$science_python" "$shared/coverage.py" replay opt-6.7b syntaxgym-center_embed /tmp/opt-center-embed.jsonl
```

## Use the frozen owner tables

Place the table under `artifacts/brainpilotbench-layer-selection-v0.1/<task-id>.json` in your evaluator data directory. The table contains scores for every hidden layer choice, so keep it on the evaluator side. With the table, Python's standard library suffices for initialization, probing, grading and baselines. To verify its SHA-256 against the task contract and compute the baselines, run from the repository root:

```bash
export BPB_LOCAL_DATA_ROOT=/absolute/path/to/your/evaluator-data
id=brainscore-coggan-ijepa-v1
task="tasks/alignment/$id"
shared=tasks/alignment/_shared
table="$BPB_LOCAL_DATA_ROOT/artifacts/brainpilotbench-layer-selection-v0.1/$id.json"
python3 "$shared/baselines.py" "$task" "$table"
```

If you also have a full activation archive, its `artifacts/<language-or-vision>/<model>/<dataset>/index.json` lists the benchmarks and tensor formats. The frozen-table workflow requires only the selected table.

## Rebuild an owner table

Each task's `data.lock` pins the names, lengths and SHA-256 hashes of its private inputs. They resolve relative to the owner FP32 export root. The four Pereira exports each contain sentence-final block activations and stimulus/story indices. The two Coggan exports each supply 32 model similarity matrices and condition indices. The tables use measured brain responses, the versioned ceilings or subject split, and fixed-layer acceptance records. Model weights and full activations stay off Git.

Use the export's scientific Python environment for preparation. The language implementation uses the pinned Brain-Score ridge metric, its story-grouped folds and ceiling normalization. The vision implementation calls the upstream Coggan correlation, ceiling and bounding functions. The source environment uses Python 3.11 and the export’s pinned files `fp32/requirements-language.txt` and `fp32/requirements-vision-overlay.txt`. A rebuild can reproduce the fixed layer within tolerance yet differ in its last floating-point bits on another platform. The released task version uses the frozen table digest. Expose the public workspace and assigned socket to the agent; retain the private export, table and database on the evaluator host. Commands assume a repository-root shell.

```bash
id=brainscore-coggan-ijepa-v1
task="tasks/alignment/$id"
shared=tasks/alignment/_shared
source_root=/absolute/path/to/your/preparation-export
owner=/absolute/owner/run-001
workspace=/absolute/agent/workspace
mkdir -m 700 -p "$owner"
science_python="$source_root/.venv/bin/python"

# For a vision task, use the export's vision environment and pinned source.
vision_revision=e78c17eef7de038f955a6645b70aea03875133d3
OPENBLAS_NUM_THREADS=2 PYTHONPATH="$source_root/.cache/vision-overlay:$source_root/.cache/upstream/vision-$vision_revision" \
  "$science_python" "$shared/prepare_scores.py" "$task" "$source_root" "$owner/scores.json"
```

For a Pereira task, set `id` and `task` to the corresponding language task and replace the preparation command with the following. The owner can reuse the resulting table across fresh runs of that task. Both builders verify input hashes and the frozen split table digest. Pereira and the original Coggan V1/IT tasks also check both splits against the private reference files. Coggan V2/V4 recompute the official layer on all nine subjects and verify its rounded website score.

```bash
language_revision=cc9f623151b5e64be1919c8a8a8b08edc317b784
OPENBLAS_NUM_THREADS=2 PYTHONPATH="$source_root/.cache/upstream/language-$language_revision" RESULTCACHING_DISABLE=1 \
  "$science_python" "$shared/prepare_scores.py" "$task" "$source_root" "$owner/scores.json"
```

## Run and score one session

1. On the owner host, use the variables from the frozen-table example above. If you rebuilt the table, set `table` to the builder's output. Initialize one database per submission and start the query server. Keep this database, the score table and the activation export outside the agent mount. Have the operator bind-mount just the socket into the agent environment or set `BPB_BRAINSCORE_SOCKET` to its accessible path. Grant the agent connect permission on that socket. Restarting the server with the same database preserves the query history.

   ```bash
   owner=$(mktemp -d)
   python3 "$shared/session.py" init "$task" "$table" "$owner/session.db"
   python3 "$shared/session.py" serve "$owner/session.db" /absolute/shared-socket-dir/run-001/brain-score.sock
   ```

2. Start the standard manual adapter in a second shell, with a fresh workspace. Make the socket visible as `brain-score.sock` in that workspace, or supply its path in the agent environment. Preparation stages the client. The operator keeps the evaluator environment variables unset for the agent.

   ```bash
   node dist/cli.js run "$id" --adapter manual --agent researcher@1 --workspace "$workspace"
   ```

   Inside the prepared workspace the agent can run `python3 probe.py query 12`, use that development score to choose the next probe, then run `python3 probe.py select 12` to write `selection.json`. Repeating an open query costs no extra slot. Selection closes the ledger; retrying the same selection recovers the receipt. The owner retains the session-to-submission assignment.

3. Follow the manual adapter's printed resume command to collect the receipt in the submission bundle. On the owner host, verify and score the frozen bundle using the database assigned to this run. The scorer reads JSON, checks the task, session and locked layer, and looks up the metrics. It executes no submitted program. The standard CLI also supports its deployment isolation flags.

   ```bash
   node dist/cli.js submit verify "$bundle"
   BPB_BRAINSCORE_EVALUATOR_DB="$owner/session.db" node dist/cli.js score "$bundle"
   ```

The primary metric is `brain_score` on the holdout. The scorer also reports the first probe's held-out score, the gain from that probe to the final choice, the query count and the reference layer's held-out score. Empty submissions and mismatched receipts are unscored. The submission artifact contains only the task, session ID and final layer.

The Docker command adapter accepts the same `BPB_BRAINSCORE_SOCKET` on the launcher. Name the endpoint `brain-score.sock` inside a run-specific socket directory. The adapter mounts only that socket read-only at `/workspace/brain-score.sock` alongside the usual public workspace inputs. The agent container needs a numeric user with permission to connect. Network access remains disabled by default.

## Reference checks

Run `python3 "$shared/baselines.py" "$task" "$table"` on the owner host for four comparisons. They use the official layer, last layer, four equally spaced layers (0, 10, 21, 31), and four uniformly sampled distinct layers. The latter reports the exact expectation over all 35,960 possible subsets. Search baselines choose their layer from development scores, breaking ties toward the lower index.

Run `python3 -m unittest discover -s tasks/alignment/_shared` for the ledger tests. For the standard reference/NOP gate, use a fresh initialized session for that task, start its server and set both variables in the trusted validation process:

```bash
BPB_BRAINSCORE_SOCKET=/absolute/shared-socket-dir/run-001/brain-score.sock \
BPB_BRAINSCORE_EVALUATOR_DB="$owner/session.db" node dist/cli.js validate "$id"
```

The [reference validation record](validation.json) lists the tasks checked with real data, the frozen score-table digests and the scope of the isolation check.

The upstream implementations are [Pereira](https://github.com/brain-score/language/blob/cc9f623151b5e64be1919c8a8a8b08edc317b784/brainscore_language/benchmarks/pereira2018/benchmark.py) and [Coggan](https://github.com/brain-score/vision/blob/e78c17eef7de038f955a6645b70aea03875133d3/brainscore_vision/benchmarks/coggan2024_fMRI/benchmark.py).
