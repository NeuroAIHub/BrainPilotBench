# Local Psych-101 data preparation and access check

These maintainer tools organize a separately obtained [gated Psych-101 Test](https://huggingface.co/datasets/marcelbinz/Psych-101-test) on the authorized machine. The dataset card prohibits redistribution. Keep the source, derived Test files, manifest and audit table outside Git, public caches, Agent workspaces and submission bundles. For a disposable container, keep an authorized copy on persistent private storage.

## Owner dataset

Use Python 3.11–3.13 and a trusted checkout. Prepare the [six public tasks](README.md#six-domain-cognitive-modeling-experiment) in separate directories under one workspace parent. Each directory must have the task ID as its name. Preserve the original download outside the checkout. The original file must be owner-only (0600), with owner-only source and destination parents (0700). The following example uses a fresh destination. Run the commands from the checkout root.

```sh
owner="$HOME/.local/share/brainpilot-bench/psych101"
source_file="$owner/source/Psych-101-test/prompts_testing_t1.jsonl"
workspaces="$PWD/.cache/psych101-local/workspaces/six-domain-v3"
dataset="$owner/splits-v3"
shared=tasks/psychology/_shared

python3 -B "$shared/stage_local_splits.py" stage \
  --source "$source_file" --workspaces "$workspaces" --destination "$dataset"
python3 -B "$shared/stage_local_splits.py" verify \
  --source "$source_file" --workspaces "$workspaces" --destination "$dataset"
```

The tool routes each original Test line to `<task-id>/test.jsonl`, preserving its bytes and within-task order. The public index contains 76 experiments. Wilson exp2 has no Test. The six selected tasks also get `fit.jsonl`, `holdout.jsonl` and `valid.jsonl` using the existing participant partition and published file hashes. No data is reshuffled or deduplicated. Verification replays the input streams and checks permissions, response markers, participant disjointness within each task and the local receipt. The source hash identifies the local download. It does not authenticate an upstream revision.

- `manifest.json` records file hashes, counts, distinct full transcript counts and overlap diagnostics. The participant overlap check across development and Test applies to the six tasks with local development files.
- `panel.csv` compares complete transcripts, including the recorded answers, by exact text hash. A participant ID can be distinct even when its transcript is identical. Review `test_rows_matching_public` before describing generalization to new histories. When all Test rows match fitting transcripts, report the result separately from any unseen-history analysis. Removing duplicates cannot create an unseen Test sample in that case.

## Trajectory audit

[Audit complete participant histories](_shared/audit_trajectories.py) independently of staging. The default inputs are public. Fetch the pinned splits of the [15 MDP tasks](mdp-public.csv) and the [other selected tasks](six-domain-selection.csv) with `node dist/cli.js fetch <task-id> --public`. Set `BPB_CACHE_ROOT` to the cache used by fetch. Save the [authors' CSV](https://media.githubusercontent.com/media/marcelbinz/Llama-3.1-Centaur-70B/ebcc406c2e3d19cf94468a2aa25ff0f1720696b3/experiments.csv) as `experiments.csv` in the owner directory. Its SHA-256 is checked before matching domains.

```sh
python3 -B "$shared/audit_trajectories.py" --experiments "$owner/experiments.csv" \
  --cache "$BPB_CACHE_ROOT" --output "$owner/public-audit"
# Optional independent comparison against the original local Test download
python3 -B "$shared/audit_trajectories.py" --experiments "$owner/experiments.csv" \
  --cache "$BPB_CACHE_ROOT" --source "$source_file" --output "$owner/full-audit"
```

For an independent Zorowitz check, download `data.csv` from the [authors' OSF release](https://doi.org/10.17605/OSF.IO/2TGJD) to a protected local directory. Add `--two-step-csv "$owner/data.csv"` to either command above. The script pins the CSV hash and verifies trial order, common versus rare transitions, alien identities, and outcomes including the last trial. It requires one distinct matching original history per public participant and exact coverage of the original study when Test is included. `trials_extra` counts repeated complete sequences of these events. Keep this full table outside Agent access, including during fitting. Network restrictions are needed to prevent redownload.

The checks compare participants within the same experiment. `mdp-public.csv` uses only Fit, holdout and validation. `coverage.csv` covers all 20 experiments. In either file `_extra` counts records beyond the first per distinct value. `test_in_public_` counts each matching Test row once over the union of public groups. In `pairs.csv` the diagonal counts extra rows within a split and other cells count rows on the right with a match on the left. Blank fields mean a check does not apply.

- `text` includes all instructions, stimuli, answers and feedback. `raw` includes only the ordered marked responses. `pattern` codes distinct raw responses by order of first occurrence, detecting sequences identical under a one-to-one key substitution.
- For the five other panel tasks and the subway experiments, `canonical_text` retains the full text after replacing assigned keys with their meanings. `actions` omits the context. `canonical_responses` counts responses in the matched complete records. A repeated action sequence alone can occur in different experiments or stimuli.
- For subway experiments, `route` keeps round boundaries, start, goal and visited stations. `moves` compares directions inferred from successive displays, ignoring recorded keys. Only steps with a named next neighbor in the same round enter the key consistency check. The audit never changes a label.

The scripts look for exact matches of these signatures. They cannot establish provenance, rule out shared subsequences or identify the same person under different IDs. The current panel uses separate v3 directories and a new low-privilege identity. Retain v1 and v2 directories with their matching panel revisions for historical comparisons.

## Read-only fitting data in a Linux container

The optional second tool requires a trusted root process, Linux `/proc`, `/usr/bin/setpriv` and `/usr/bin/python3`. Reserve an unused non-root UID and matching GID for the Agent. The example uses 65013. The destination parent must be root-owned, traversable by the child and protected against writes by other users.

```sh
view=/srv/psych101-fit-v3
python3 -B "$shared/prepare_fit_view.py" stage --uid 65013 \
  --workspaces "$workspaces" --source "$source_file" --dataset "$dataset" --destination "$view"
# Repeat the access checks on an existing view.
python3 -B "$shared/prepare_fit_view.py" verify --uid 65013 \
  --workspaces "$workspaces" --source "$source_file" --dataset "$dataset" --destination "$view"
```

The read-only tree contains only `<task-id>/fit.jsonl` for the six tasks. The owner recreates each file directly from pinned public training data. The probe launches a fixed child with a clean environment, no supplementary groups or capabilities and [no new privileges](https://docs.kernel.org/userspace-api/no_new_privs.html). It verifies fit hashes, checks write access is denied, and requires permission errors when opening owner data, the checkout and the public workspaces' train and validation files.

The probe does not change the current shell, the Agent adapter or the scoring backend. To enforce this boundary, launch the actual Agent tools and their children under the same restricted identity. A trusted launcher can use this privilege drop before starting the tools in a separate writable work directory.

```sh
/usr/bin/env -i PATH=/usr/bin:/bin HOME="$agent_work" \
  /usr/bin/setpriv --reuid=65013 --regid=65013 --clear-groups \
  --bounding-set=-all --inh-caps=-all --ambient-caps=-all --no-new-privs \
  /usr/bin/id
```

Replace the final identity check with the installed Agent tool command. Set `agent_work` to the writable work directory and start there. Keep owner credentials, inherited open file descriptors, privileged tools and service sockets out of the child. The [Linux permissions check](https://man7.org/linux/man-pages/man7/path_resolution.7.html) applies only to the tested paths and identity. It cannot stop a root Agent, access through a separate privileged tool, or downloads of public data over the network. This setup shares the container kernel and network.

The original public task workflow still prepares train and valid together. The fit-only tree is a separate input for a restricted training process. The owner must freeze submissions before revealing held-out metrics.

## Private Test scoring

The [six selected experiments](six-domain-selection.csv) each have two task IDs. Stage source splits once under each original ID. Use the Bench owner commands for both conditions with separate destination directories for the task-specific evaluator receipts, including the `-open` suffix for the open task. Keep the Agent and owner in separate environments. For Bench-launched command Agents use `--isolation docker --network none`. A manual or remote Agent needs its own restricted runtime. On this host use the separate training identity and Fit view above, restrict network access independently, and stop the Agent before handing a completed bundle to the owner. A shell running as the owner or root can read owner files.

Use a trusted checkout, a trusted Python 3.11–3.13 interpreter and a completed bundle in owner storage. Keep this storage outside the repository and all Agent mounts. The owner needs the verified public cache for Fit references. No Agent-supplied baseline files are used. For each task, use its own evaluator directory. The example reuses `owner` and `dataset` from [Owner dataset](#owner-dataset).

```sh
id=psych101-zorowitz2023data-exp1
evaluation="$owner/bench-v1/$id/evaluator"
bundle="$owner/bench-v1/$id/bundle"
node dist/cli.js fetch "$id" --public
node dist/cli.js prepare-evaluator "$id" --psych101-splits "$dataset" \
  --evaluator-root "$evaluation"
```

Both task IDs import the same `$dataset/<original-id>/test.jsonl` file. Its size and SHA-256 must match `data.lock` and `evaluator.lock`. The data revision identifies the original source file by SHA-256. The local import needs neither Test network access nor an HF token. An existing evaluator must have a complete matching receipt. Use a fresh directory if preparation was interrupted.

For Docker, [build the inference image](README.md#run-public-scoring) and use its immutable ID.

```sh
node dist/cli.js score "$bundle" --private --evaluator-root "$evaluation" \
  --isolation docker --inference-image "$IMAGE_ID" --python "$(command -v python3)"
```

On Linux x86-64 without Docker, all twelve tasks also support the following explicit inference mode. The trusted owner launcher needs root with chroot, capability and UID/GID drop permissions, and `libseccomp.so.2`. Submitted models must use the Python standard library. The worker starts with a clean environment, enters a read-only filesystem containing the staged model files and standard library, drops privileges and installs a syscall allowlist before loading the model. No network, process creation or host filesystem mounts are available. The worker shares the host kernel. If isolation cannot be established the score fails. This option applies to inference only.

```sh
node dist/cli.js score "$bundle" --private --evaluator-root "$evaluation" \
  --isolation linux-seccomp --python "$(command -v python3)"
```

The controller verifies the submission freeze, checks Test coverage and sends only the history through the current `<<` marker and already scored bytes. Earlier responses and feedback enter later prefixes. It scores UTF-8 bytes plus EOS for each marked response and averages NLL over responses, then seeds 0, 1 and 2. Zero probability sets `nll_infinite=1` and omits the finite mean. The three references are chance, human base rate and the pinned cognitive model. Positive gains mean lower model NLL.

For [Wulff](cognitive-baselines.md#wulff-lottery-sampling), the controller also computes `lottery_model_nll` from the same predictions. It excludes stops and conditions free draws on a lottery key. The cognitive gain uses this score over `cognitive_responses`. All marked responses still contribute to the primary score and the other two references.

The owner receives aggregate metrics and the submission freeze hash in `scores.private.json` (0600). Keep this file and the CLI log out of Agent workspaces. Public `scores.json` and the public leaderboard remain separate. The upstream official mode is unavailable.
