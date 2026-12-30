# Psych-101 workspace runs

The [Bench runner](../psych101_run.py) supports the six [paired experiments](../../tasks/psychology/six-domain-selection.csv). Both clients enforce the same workspace tool allowlist. All nine profiles use the same files, Fit tool, clock, scoring code and participant splits. The cognitive and open conditions use their existing task IDs. The grader computes behavior scores independently of the modeling family.

## Time limits for registered sessions

Each run ID has its own **180 minutes of active wall time**. All registered configurations use the same limits. The runner logs token usage without enforcing a cumulative input or output token quota. The API's per-request output settings still apply.

| Stage | Shared limit | What counts |
| --- | ---: | --- |
| Research | 60 min | The full client session through exit, including API requests, Fit calls and submission |
| Fitting and Fit replay | 75 min | Training, packaging, Fit replay and freeze checks across seeds 0, 1 and 2 |
| Independent evaluation | 60 min | Holdout, Valid and Test together across all three seeds |

The earliest applicable deadline wins. For example, 60 minutes of research and 75 minutes of fitting leave **45 minutes** for evaluation. The shorter per-call safeguards still apply. Neither the queue nor the wait for the other condition between freezing and evaluation consumes time. The controller uses a monotonic clock within each stage and carries durations across commands.

`plan` and `launch.json` expose the limits in seconds. `elapsed.json` records the research session. The controller binds `active-time.json` to the frozen manifest, then updates cumulative evaluation time on success or failure. Keep it with the original run. A later evaluation uses the remaining allowance. Verifying existing receipts alone does not restart the clock. A hard interruption with the clock still marked `evaluating` requires review before further inference. Use the original runner revision for older frozen runs.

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

Use `plan --model glm-5.3` for the 24 GLM-5.3 slots. Omitting `--model` preserves the 24-slot Flash plan. For `smoke` and `run`, choose the exact registered `--arm`. Both GLM-5.3 profiles use the default reasoning setting. Receipts keep the effort actually sent by the client.

| Model | Codex arm | Claude Code arm | Controller environment |
| --- | --- | --- | --- |
| GPT-6 Astra | `codex__gpt-6-astra` | — | `GPT_API_URL`, `GPT_API_KEY` |
| GPT-6.1 Sol | `codex__gpt-6.1-sol` | — | `GPT_API_URL`, `GPT_API_KEY` |
| Opus 5.5 (`claude-opus-5-5`) | — | `claude-code__opus-5.5` | `CLAUDE_API_URL`, `CLAUDE_API_KEY` |
| Kimi K3.1 Pro | `codex__kimi-k3.1-pro` | `claude-code__kimi-k3.1-pro` | `KIMIK_API_URL`, `KIMIK_API_KEY` |
| GLM-5.3 | `codex__glm-5.3` | `claude-code__glm-5.3` | `GLM_API_URL`, `GLM_API_KEY` |
| DeepSeek V4.1 Flash | `codex__deepseek-v4.1-flash` | `claude-code__deepseek-v4.1-flash` | `DEEPSEEK_API_URL`, `DEEPSEEK_API_KEY` |

Codex uses native Responses with high reasoning for both GPT profiles. For Flash, GLM and Kimi it uses the [Messages adapter](../flash_messages.py). Opus uses high effort. Other models retain the client default. Claude Code uses Messages directly. The controller checks the requested and returned model on every turn. A mismatch stops the session. Supply credentials only to the controller.

Claude Code streams provider events and receives local keepalives. Both GLM clients share rate-limit handling within the run root. See [streaming and rate limits](../research-resume.md#provider-streaming-and-rate-limits) for deadlines, receipts and retry boundaries.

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


## Continuing one interrupted research session

Use the [same-session checklist](../research-resume.md) before any continuation. Verify the remaining research time, original claim, model, prompt, client, Fit inputs, saved client state and files. Both clients use one workspace per run. Continue with the original Bench commit and runtime installation.

```sh
"$PY" -IB scripts/psych101_run.py resume --runtime "$RUNTIME" --team "$TEAM" \
  --claim "$CLAIM" --run-id "$RUN_ID" --resume-skill "$INTERNAL" \
  --authorize-resume "$CHECKPOINT"
```

The launcher keeps previous segment evidence. It rechecks the actual workspace on natural completion and charges all segments to the same 60-minute research clock and 180-minute active budget. The other condition must also freeze before independent evaluation. An interrupted evaluation uses the existing evaluation receipt checks and never sends a continuation message.
