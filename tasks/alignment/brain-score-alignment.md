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

Leaving the test UIDs unset runs the unprivileged cases. The integration cases use both numerical workers and synthetic inputs with a stub for the official metric. Set both CLI variables as shown below to enable client tests. They cover a changed seal, excess width, missing reports, calls past 40 and batch-dependent output.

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

## CLI sessions and file handoff

This runner covers the 12 iterative studies. Fixed-layer tasks and the earlier research pilots have their own protocols. All code for running clients, filtering tools, executing candidates and calculating official scores lives in this checkout. Only registration, archival verification and publication require a registry.

The release fingerprint includes the shared [Flash protocol converter](../../scripts/flash_messages.py). Export a new release after changing it and verify the registry digest before issuing tickets.

The client profiles are Codex 0.144.4 via the Responses-to-Messages adapter and Claude Code 2.1.195 via Messages and a local MCP bridge. Both support `deepseek-v4.1-flash`, `glm-5.3` and `kimi-k3.1-pro` with the registered default reasoning setting. Codex also supports native Responses for `gpt-6.1-sol` and `gpt-6-astra` with high reasoning. Claude Code also supports `claude-opus-5-5` at high effort under arm `claude-code__opus-5.5`. The broker verifies the registered model and effort on each request. For `local` and `smoke`, pass `--agent-model glm-5.3` to select GLM. Registered sessions take the model exclusively from the signed ticket. Receipts distinguish that setting from any actual outbound effort. The two allowed tools are `run_python` and `submit(source, report)`. A blank source reads the saved `/work/solution.py`. A final chat message cannot submit a solution.

### Offline checks

Install the CLIs and put Node on PATH. Use the isolated Linux host described above. These checks use synthetic inputs and a loopback fake provider. The full test command enables both real clients and the numerical workers.

```sh
"$LAB_PY" -IB scripts/alignment_run.py smoke --codex "$CODEX_BIN" --claude "$CLAUDE_BIN"
ALIGNMENT_TEST_UIDS="$LAB_UID,$GRADE_UID" CODEX_BIN="$CODEX_BIN" CLAUDE_BIN="$CLAUDE_BIN" \
  "$LAB_PY" -B -m unittest discover -s tasks/alignment/_shared
"$LAB_PY" -IB scripts/alignment_run.py export --out "$NEW_BUNDLE"
```

The export contains the 12 prompts and `release.json`. The release binds the panel, production Python and templates by relative name and content digest. The registry reviews the export as data. A change to the executable package, CLI or prompt requires a matching release record. Moving the checkout alone does not change the digest.

### Local or registered execution

Create separate operator-only directories (0700) for `EXCHANGE` and `RUNTIME`. Provide a high-entropy 32-byte binary HMAC key in `KEY_FILE` (0600, outside both directories). The operator processes at the two ends share this key via a separate trusted channel. It authenticates content between trusted operators and must stay outside source control, client environments, CLI arguments containing secrets and guest directories. A key holder can issue receipts. Keep the exchange on a durable, access-controlled filesystem with exclusive creation, atomic link and rename support. All issuers and consumers use the same authoritative exchange. Cloning or restoring old writable copies defeats one-time consumption.

For **standalone** execution the following command issues a local schedule and prints its root run ID. The registry rejects standalone results. For registered execution use the schedule and root ID supplied by the registry, skipping this step. A schedule binds the claimant, protocol and runtime version, task card, exact prompt, client configuration, two trusted manifest digests and a chain of conditional attempt IDs.

```sh
ROOT_ID=$("$LAB_PY" -IB scripts/alignment_run.py local --model "$MODEL" --harness "$HARNESS" \
  --dev-sha256 "$DEV_SHA" --owner-sha256 "$OWNER_SHA" --retries 0 \
  --exchange "$EXCHANGE" --key-file "$KEY_FILE")
```

For an authorized live run only, set `HARNESS` to `codex` or `claude-code` and `CLI` to its executable. Supply the HTTPS Messages endpoint and key only to the launcher. Use `GLM_API_URL` and `GLM_API_KEY` for GLM, or `DEEPSEEK_API_URL` and `DEEPSEEK_API_KEY` for Flash. Kimi uses `KIMIK_API_URL` and `KIMIK_API_KEY`. GPT uses `GPT_API_URL` and `GPT_API_KEY` for Responses. Opus uses `CLAUDE_API_URL` and `CLAUDE_API_KEY` for Messages. Set `--retries 0` at registration for a single attempt. The broker gives the CLI a disposable loopback credential. Never give it the operator key, provider secret, grading inputs or access to the exchange.

```sh
"$LAB_PY" -IB scripts/alignment_run.py start --run-id "$ROOT_ID" \
  --exchange "$EXCHANGE" --key-file "$KEY_FILE" --runtime "$RUNTIME" --cli "$CLI" \
  --uid "$LAB_UID" --data "$DEV" --manifest "$WORK/dev.json"
```

See [provider streaming and rate limits](../../scripts/research-resume.md#provider-streaming-and-rate-limits) for the Claude Code SSE bridge and bounded GLM HTTP 429 retries. These retries keep the same turn and consume the current research budget.

### Continue interrupted research

A registered attempt uses one native session and one 45-minute active research clock. A service interruption stops the launcher. Preserve the operator-only directory including `client-home`, `episode`, `segments`, the exchange and the original key. Never delete the start marker. The submission tool is single-use. If the connection fails after submission, wait for a verified natural end before grading.

Use the [same-session checklist](../../scripts/research-resume.md) first. With authorization, reuse all original `start` arguments and the exact original release, change the subcommand to `resume`, and add `--resume-skill "$INTERNAL" --authorize-resume "$CHECKPOINT"`. The checkpoint identifies the last private segment receipt. A new interruption requires a new review. Preserve the signed segment chain when moving records between operators. Only a naturally completed `SEALED` session with verified aggregate evidence may proceed to grading.

### Independent grading

Use the independent environment and a different numeric UID. Supply the **actual attempt ID** as the workspace name, the **root ID** for the schedule, and the separately checked seal digest only after authorization. The protected grader needs the same authoritative exchange and the attempt's `binding.json`, `session.json`, `episode/lab.json`, `episode/seal.json` and `episode/submission/`. Keep the development lab and model credentials off the grading host.

```sh
D="$RUNTIME/$ATTEMPT_ID"
"$GRADE_PY" -IB scripts/alignment_run.py grade --run "$D/episode" --out "$D/grade.json" \
  --run-id "$ROOT_ID" --exchange "$EXCHANGE" --key-file "$KEY_FILE" --authorize-seal "$SEAL_SHA" \
  --data "$OWNER" --manifest "$WORK/owner.json" --sha256 "$OWNER_SHA" \
  --assemblies "$ASSEMBLIES" --uid "$GRADE_UID"
```

Only `brain_alignment.evaluation.grade` computes the result. The full `grade.json` stays with the operator. The signed `score.json` carries its digest, readout IDs, mean signed gain and reproduction checks, or an invalid-program status. Grading failures attributable to infrastructure leave a signed error marker. Re-authorize only a missing grade after resolving that error. An unclosed grading marker, inconsistent evidence, a pre-existing grade or a missing terminal session requires review. Do not restart the client.

### Versioning and rollback

The file schema is `brain-score-alignment/1`. Use the same release at launch and grading. Apply the foundation in Bench PR #86 first, then this extension, then the matching registry update. On rollback stop issuing schedules, keep the matching release for pending deliveries and retain the exchange, original submissions, trajectories and all completion markers. Earlier unregistered JSON-lines sessions use the interface below. Earlier registered deliveries require explicit adoption by their original registry. Never convert a registered run to an unregistered session to bypass a check.

## Original JSON-lines interface


Start one fresh controller per session. Pass only the rendered prompt, tool definitions and tool responses to the agent. `serve` sends schemas first, then accepts one JSON request per line, for example `{"name":"run_python","arguments":{"code":"print('shape',load_dev()[0][0].shape)"}}` for language. A successful submit closes the session. A client can also call `Lab.create` and `Lab.execute` directly. Keep control of the process and its filesystem with the operator.

```sh
"$LAB_PY" -IB scripts/alignment_run.py serve --model "$MODEL" --run "$WORK/session" \
  --uid "$LAB_UID" --data "$DEV" --manifest "$WORK/dev.json" --sha256 "$DEV_SHA"
"$GRADE_PY" -IB scripts/alignment_run.py grade --run "$WORK/session" --uid "$GRADE_UID" \
  --data "$OWNER" --manifest "$WORK/owner.json" --sha256 "$OWNER_SHA" \
  --assemblies "$ASSEMBLIES" --out "$WORK/grade.json"
```

Each session allows 45 minutes with no cumulative token cap or development call count limit. Calls are counted for audit. Each development call retains the 100 CPU-second and 24 GiB limits. An outer client should enforce the wall deadline even while waiting for a model response. Calls start fresh interpreters and share only the session workspace. The controller filters feedback to short aggregate lines. That heuristic does not guarantee de-identification. Keep development data and tool access within the authorized boundary.

Submission requires both functions and a nonempty report. The preflight uses development inputs at several batch sizes, including one. A rejected candidate may be corrected within the same session. Language widths must stay in 1–16,384 and visual widths in 1–524,288 per region. Once sealed, transfer only `lab.json`, `seal.json` and `submission/` to a private grader workspace if using a second host. Verify the seal against the operator's retained digest.

Reproduction is checked at the recorded values and at 90% of raw. Inference uses separate clean workers, bounded batches and reordered consistency checks. The host restores stimulus order, runs the pinned official metrics and writes one receipt with all three paired gains and their signed mean. The two reproduction checks are reported separately. The grader refuses to overwrite a receipt. An infrastructure interruption during grading can be resumed from the same sealed delivery.
