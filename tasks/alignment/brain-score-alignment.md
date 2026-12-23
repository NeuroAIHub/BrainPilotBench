# Brain-Score Alignment

One agent studies one frozen network. It can run experiments, revise a candidate and compare alternatives in the same development session. It submits one Python module and one report. A separate process checks reproduction and measures the signed improvement on three held-out readouts. A negative gain is a valid result.

```sh
python3 scripts/alignment_run.py plan
python3 scripts/alignment_run.py prompt mistral-7b
python3 scripts/alignment_run.py prompt alexnet
```

The [panel](panel-v1.json) contains six language and six vision networks. The two [language](_shared/brain_alignment/language.md) and [vision](_shared/brain_alignment/vision.md) templates describe the same iterative protocol. The tool schemas are in [session.py](_shared/brain_alignment/session.py).

## Set up a host

Use an isolated Linux host or disposable VM with CPython 3.11, NumPy 1.26.4, libseccomp.so.2 and a local filesystem with space and quotas for the workspace and readouts. The controller requires root inside that environment to create a chroot, clear supplementary groups, drop capabilities and switch to reserved non-root UIDs. Allocate different unused numeric UID/GID pairs for concurrent labs and evaluators. The worker fails closed when these operations are unavailable. Review the [worker](_shared/brain_alignment/worker.py) and the host isolation boundary before running untrusted submissions.

Run from the repository root. In these examples `LAB_PY` and `GRADE_PY` name Python executables. Set `WORK` to a new private directory outside the checkout. Set `LAB_UID` and `GRADE_UID` to your reserved IDs. A quick test needs no provider, participant data or network.

```sh
umask 077
mkdir -m 700 "$WORK"
"$LAB_PY" -m pip install numpy==1.26.4
ALIGNMENT_TEST_UIDS="$LAB_UID,$GRADE_UID" "$LAB_PY" -B -m unittest discover -s tasks/alignment/_shared
```

Leaving the test UIDs unset runs the unprivileged cases. The integration cases use both numerical workers and synthetic inputs with a stub for the official metric. They cover a changed seal, excess width, missing report, call limit and batch-dependent output.

For independent grading, make **two separate Python environments**. Install the corresponding requirements from this directory and make the matching Brain-Score source tree importable in each environment. The exact upstream revisions are in `panel-v1.json` under `upstream`. For language, preinstall the CPU build of PyTorch 2.6.0 from your approved distribution if available. Use an editable install of an already checked-out and reviewed tree, or install its dependencies offline from your approved wheelhouse. The adapter checks package versions and source digests before the official readout.

```sh
"$LANGUAGE_PY" -m pip install -r tasks/alignment/requirements-language.txt
"$LANGUAGE_PY" -m pip install --no-deps -e "$LANGUAGE_SOURCE"
"$VISION_PY" -m pip install -r tasks/alignment/requirements-vision.txt
"$VISION_PY" -m pip install --no-deps -e "$VISION_SOURCE"
"$LANGUAGE_PY" -IB scripts/alignment_run.py doctor language
"$VISION_PY" -IB scripts/alignment_run.py doctor vision
```

Use the environment matching the model for `GRADE_PY`. For a repeatable CPU readout set `OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1` and `MKL_NUM_THREADS=1` before launching Python. The numerical guest always uses one thread. The host readout can require substantially more RAM and time than the guest.

## Prepare authorized inputs

Obtain the frozen activations, responses, full-precision evidence and their trusted hashes from the data operator. Keep them outside Git. Each directory holds one model. A manifest authenticates the bytes when its SHA-256 comes from a separate trusted record. Run `freeze` only when preparing or independently validating known inputs. Carry the manifests and trusted digests intact when moving hosts.

| Bundle | Contents |
|---|---|
| Language development | `model.json`, `states.npy` shaped [243, blocks, width], `y.npy` shaped [243, voxels] and `groups.npy` with 24 integer story groups |
| Vision development | `model{i}.json`, `dev-{i}-{j}.npy` and `primary-{i}-{j}.npy` with 12 rows each, `transfer-{i}-{j}.npy` with 27 rows per node, `coggan-{region}.npy` for V2, V4 and IT and `bracci-IT.npy` |
| Owner | `model.json`, `records.json` and a shuffled `<study>.npy` plus `<study>.ids.json` for each study |

Indices start at zero. Metadata contains `model`, ordered node `names` and `registered` (a block number or a region-to-node map). The [model table](_shared/brain_alignment/contract.py) gives network order, dimensions and registered indices. Development loaders use only the active model. The owner also supplies visual node shapes. The [manifest validator](_shared/brain_alignment/resources.py) defines the exact file sets and checks record versions and weights.

To build an owner bundle from aligned arrays, put the three metadata fields in `model.json` and the panel measurements in `records.json` using the eight fields in the prompt. For each study provide a JSON array of stimulus IDs in input row order. For language, provide float32 [rows, blocks, width] arrays named `Pereira2018.384sentences.npy`, `Blank2014.npy` and `Fedorenko2016.npy`. For vision supply `Li2026.ids.json` and `Li2026.{j}.npy` for each node, shaped [1000, C] or [1000, C, H, W]. Packing shuffles once and streams the visual rows to a flat float32 file. Reuse that frozen permutation across agents. Allow space for the complete array, potentially over 100 GB. Already packaged inputs can go directly to verification.

```sh
"$LAB_PY" -IB scripts/alignment_run.py pack-owner --model "$MODEL" --source "$ARRAYS" --out "$OWNER"
"$LAB_PY" -IB scripts/alignment_run.py freeze --model "$MODEL" --role development --data "$DEV" --manifest "$WORK/dev.json"
"$LAB_PY" -IB scripts/alignment_run.py freeze --model "$MODEL" --role owner --data "$OWNER" --manifest "$WORK/owner.json"
```

Set `DEV_SHA` and `OWNER_SHA` to the respective trusted manifest digests. Keep neural assemblies separate in `ASSEMBLIES`. The language readout requires `assy_Pereira2018_language.nc`, `assy_Blank2014_fROI.nc`, `assy_Fedorenko2016_language.nc` and the three `ceiling_{prefix}Pereira2018_384sentences-ridge.nc` files (prefix empty, `raw_`, `raw_raw_`). Vision requires `assy_Li2026_Assembly.nc`. Assembly checks use the upstream file hashes. No assembly, label or stimulus ID list is staged for the hidden feature worker.

## Run and grade

Start one fresh controller per session. Pass only the rendered prompt, tool definitions and tool responses to the agent. `serve` sends schemas first, then accepts one JSON request per line, for example `{"name":"run_python","arguments":{"code":"print('shape',load_dev()[0][0].shape)"}}` for language. A successful submit closes the session. A client can also call `Lab.create` and `Lab.execute` directly. Keep control of the process and its filesystem with the operator.

```sh
"$LAB_PY" -IB scripts/alignment_run.py serve --model "$MODEL" --run "$WORK/session" \
  --uid "$LAB_UID" --data "$DEV" --manifest "$WORK/dev.json" --sha256 "$DEV_SHA"
"$GRADE_PY" -IB scripts/alignment_run.py grade --run "$WORK/session" --uid "$GRADE_UID" \
  --data "$OWNER" --manifest "$WORK/owner.json" --sha256 "$OWNER_SHA" \
  --assemblies "$ASSEMBLIES" --out "$WORK/grade.json"
```

Each session allows 45 minutes and 40 development calls with no cumulative token cap. An outer client should enforce the wall deadline even while waiting for a model response. Calls start fresh interpreters and share only the session workspace. The controller filters feedback to short aggregate lines. That heuristic does not guarantee de-identification. Keep development data and tool access within the authorized boundary.

Submission requires both functions and a nonempty report. The preflight uses development inputs at several batch sizes, including one. A rejected candidate may be corrected within the same session. Language widths must stay in 1–16,384 and visual widths in 1–524,288 per region. Once sealed, transfer only `lab.json`, `seal.json` and `submission/` to a private grader workspace if using a second host. Verify the seal against the operator's retained digest.

Reproduction is checked at the recorded values and at 90% of raw. Inference uses separate clean workers, bounded batches and reordered consistency checks. The host restores stimulus order, runs the pinned official metrics and writes one receipt with all three paired gains and their signed mean. The two reproduction checks are reported separately. The grader refuses to overwrite a receipt. An infrastructure interruption during grading can be resumed from the same sealed delivery.
