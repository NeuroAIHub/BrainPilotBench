# Psych-101 workspace runs

The [Bench runner](../psych101_run.py) supports the six [paired experiments](../../tasks/psychology/six-domain-selection.csv). Both clients use the [shared protocol converter](../flash_messages.py) with an explicit workspace tool allowlist. The two Flash profiles use the same files, Fit tool, clock, scoring code and participant splits. The cognitive and open conditions use their existing task IDs. The grader computes behavior scores independently of the modeling family.

## Agent workspace

Each session has its own private `workspace/`. The Agent uses `mcp__fit__write_file` with `path` and `content` to create or replace two files. `mcp__fit__read_file` reads the saved version. The client starts in this workspace. The model has access to these tools and the Fit tool only. The final chat message stays in the trajectory.

| File | Contract |
| --- | --- |
| `model.py` | One self-contained Python 3.12 module, up to 256 KiB. Define `fit(path, seed)` returning a JSON dictionary of weights and a parameter count, and `Model(config, weights)` with `predict_next(prefix, response_prefix_bytes)` and `event()`. |
| `report.md` | Up to 64 KiB. Describe the model, parameters, fitting, seed handling, limits and a prespecified behavioral prediction. |

Each write checks the path, size and module interface. An invalid replacement leaves the previous file intact. The offline `mcp__fit__python` tool provides `FIT_PATH` and `load_model()` to test the saved module in a new isolated process. The controller never imports Agent code. The session clock includes tool calls and file writes. Each call uses at most 12 minutes of the remaining 60-minute budget.

For these tasks a response is a single ASCII key. Predict its distribution over the 256 bytes and EOS, then EOS after seeing the key. Immediately after the first prediction for each response, `event()` returns a list of target keys when the prespecified condition holds, or `None`. Its Fit rate is frozen before Holdout. The [Bench scorer](../../tasks/psychology/_shared/score_isolated.py) computes byte and EOS losses with `score_seed`. The controller records participant-level diagnostics separately.

After the session, Bench fits seeds 0, 1 and 2 from the exact bytes of the saved module. It packages `model.py`, `config.json` and `weights.json` in `bundle/artifacts/submission/seed-{0,1,2}/`. The frozen manifest binds the Agent's two workspace files, inputs, code and weight digests, raw trace digest and Fit prediction. The report in the bundle adds public Holdout and Valid comparisons. Test stays on the evaluation host.

## Installation and preflight

Use a private Linux x86-64 controller with libseccomp, Python 3.12 and permission to drop worker privileges. Use a dedicated mode-0700 installation directory outside the checkout and transient caches. Install the [pinned CPU packages](requirements.txt) in `tools/venv`, Codex 0.144.4 at `tools/bin/codex` and Claude Code 2.1.195 at `tools/bin/claude-2.1.195`. The clients can also be specified by absolute paths with `--codex` and `--claude`.

Run from the Bench checkout. `REPORTS` holds the six original tasks' `<task>/behavior_baselines/fit.json` reports. `SPLITS` is the [owner's prepared split tree](../../tasks/psychology/local-data-isolation.md). Provision a new installation once. An existing installation with matching contract digests can be checked with `plan`.

```sh
export BPB_PSYCH101_RUNTIME
PY="$BPB_PSYCH101_RUNTIME/tools/venv/bin/python"
"$PY" -IB scripts/prepare_psych101_runtime.py --runtime "$BPB_PSYCH101_RUNTIME" \
  --public "$PWD/tasks/psychology" --reports "$REPORTS" --splits "$SPLITS"
"$PY" -IB scripts/psych101_run.py plan
```

`plan` checks prompts and clients without dispatching a run. To preview the 24 configurations without an installation, leave `BPB_PSYCH101_RUNTIME` unset and run `python3 -IB scripts/psych101_run.py plan`.

## Offline verification

Unit tests use synthetic inputs. The optional end-to-end smoke test uses the real CLI, a local simulated provider and the installed inference libraries. Its temporary runtime contains synthetic Fit, Holdout and Valid only. No claim, secret, API call or Test data is required.

```sh
python3 -B -m unittest discover -s test -p 'test_psych101_*.py'
DEMO=$(mktemp -d)
for CLIENT in codex claude-code; do
  "$PY" -IB scripts/psych101_run.py smoke --out "$DEMO" \
    --task psych101-badham2017deficits-exp1 --arm "${CLIENT}__deepseek-v4.1-flash"
done
```

## Registered runs

Use a fresh registration directory from the result manager. It supplies `result.json` and a single-use `bench-registration.json` for protocol `psych101-workspace/1`. Bench validates the claim, task hashes, exact client profile and existing results before dispatch. A formal run writes to the owner's protected CephFS directory below `BRAINBENCH_ROOT`. Only `run` needs provider credentials in the controller environment. TLS checks, bounded retries for connection setup and HTTP 429, and the shared cooldown apply to both clients. A disconnect after sending a request halts the session to avoid replay.

```sh
"$PY" -IB scripts/psych101_run.py run --task "$TASK" --arm "$ARM" --claim "$CLAIM"
```

Once the paired submissions have been frozen, the owner evaluates each new run by its registration ID using the same Bench sources and installation.

```sh
"$PY" -IB scripts/psych101_run.py evaluate --run-id "$RID"
```

The evaluator validates existing receipts without running those seeds again. A started split with missing evidence requires review. Synthetic and historical text submissions are excluded from this entry point. Preserve their original files and provenance. The result manager verifies the archived raw trajectory and typed receipts to prepare a separate review draft.
