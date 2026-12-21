# Cognitive baselines for the six-domain panel

The six tasks use the model families in the [Centaur modeling supplement, printed pages 4–9](https://api.repository.cam.ac.uk/server/api/core/bitstreams/7ccb6951-2b99-4028-836c-5c660bdcd8e0/content#page=5). The [authors' experiment index](https://github.com/marcelbinz/Llama-3.1-Centaur-70B/blob/ebcc406c2e3d19cf94468a2aa25ff0f1720696b3/experiments.csv) maps each dataset to its paradigm. The selection is fixed before evaluation. Each model is fitted separately to that task's public Fit participants. Holdout and Valid are used only to measure the frozen references.

## How to read the results

The numbers below are BrainPilotBench negative log likelihoods in nats per response covered by the cognitive reference. Lower is better. The [public results](six-domain-baseline-results.csv) give the denominator in `cognitive_responses`. The primary score, chance and human base rate still cover all `responses`. Only Wulff uses different denominators. Report the reference version `centaur-psych101-v2` with any gain. Recompute Wulff gains by rescoring the frozen submission. A full-response mean alone cannot recover the conditional likelihood.

| Task | Centaur model | Reference ID | Holdout NLL | Valid NLL |
| --- | --- | --- | ---: | ---: |
| Frey · balloon inflation | Rational | `Rational` | 0.090596 | 0.088588 |
| Enkavi · adaptive N-back | Rational | `Rational` | 0.484180 | 0.485323 |
| Badham · categorization | Generalized context | `GCM1` | 0.596949 | 0.598852 |
| Wulff · lottery sampling | Rescorla–Wagner | `RescorlaWagner` | 0.543339 | 0.531169 |
| Zorowitz · two-step choice | Dual systems | `DualSystems` | 0.621744 | 0.562172 |
| Hebart · odd object | Odd-one-out | `OOO16` | 0.823346 | 0.822909 |

The [Centaur paper](https://www.nature.com/articles/s41586-025-09215-4) reports its own held-out participant results. Direct numerical comparison with Extended Data Table 1 requires matching splits and preprocessing. The [released cognitive losses](https://github.com/marcelbinz/Llama-3.1-Centaur-70B/blob/main/results/custom_metrics_full_log_likelihoods_baselines.pth) help identify response coverage and encoding where the supplement omits details. All local parameters are estimated from public Fit.

## Prediction rules

The [scorer](_shared/cognitive_baselines.py) starts a fresh state for every participant. It reads key assignments and new context through the current opening marker. The observed action enters the loss and then becomes history. Each possible key is a distinct one-byte answer with deterministic EOS, so the action NLL equals the total byte and EOS NLL.

### Frey and Enkavi

The [rational model](https://api.repository.cam.ac.uk/server/api/core/bitstreams/7ccb6951-2b99-4028-836c-5c660bdcd8e0/content#page=10) learns a matrix of logits per task. The ideal action indexes the row and the recorded action indexes the column. A softmax across each row gives the response probabilities.

- **Balloon inflation.** The released losses show one probability for pumping and one for collecting across pump counts. Use one effective row of the two-action table, with no pump threshold or access to the eventual burst point. This reproduces the observable response rule. The supplement does not specify how the authors constructed the ideal actions, so the exact latent rule is unknown.
- **Adaptive N-back.** Compare the current letter with the letter N positions back within this block, ignoring case. Reset at block boundaries. Before N previous letters are available use the nonmatch row, following the [task instructions](https://github.com/expfactory/expfactory-experiments/blob/master/adaptive_n_back/experiment.js). Share a three-action table across loads. During fitting every letter contributes an outcome of match, nonmatch or no press, including trailing omissions. Report this three-way likelihood as `nback_display_nll` over `nback_displays`. The submission predicts only marked keys. For that comparison, `cognitive_nll` uses a softmax over the two key logits, conditioning on a press. Unmarked letters still enter the history.

### Badham and Hebart

- **Shepard categorization.** The [generalized context model](https://api.repository.cam.ac.uk/server/api/core/bitstreams/7ccb6951-2b99-4028-836c-5c660bdcd8e0/content#page=5) represents size, color and shape by three binary features. Each earlier example contributes `exp(−Euclidean distance)` to the category given by its feedback. A shared fitted coefficient multiplies the category sums before softmax. Examples reset with the rule.
- **THINGS odd-one-out.** The [odd-one-out model](https://api.repository.cam.ac.uk/server/api/core/bitstreams/7ccb6951-2b99-4028-836c-5c660bdcd8e0/content#page=9) fits an unconstrained 16-dimensional vector per object. The logit for selecting an object is the dot product of the other two vectors. A three-way softmax gives the probabilities. Objects absent from Fit receive a zero vector.

### Wulff lottery sampling

The [Rescorla–Wagner model](https://api.repository.cam.ac.uk/server/api/core/bitstreams/7ccb6951-2b99-4028-836c-5c660bdcd8e0/content#page=7) uses one six-parameter policy across the whole problem. Each option starts at the same fitted value `d`. Update only the sampled option toward its observed raw payoff. The sign of the prediction error selects one of two learning rates. The logit for an available action is `a × value + b × previous-action indicator + c × prior selection count`. Counts start at zero and accumulate within the problem.

The released loss vector covers the two lottery keys during sampling and payment. Exclude the free-sampling stop key from both fitting and cognitive scoring. The last sample still supplies its payoff, repetition indicator and count to the paying choice. A stop before any sample leaves both initial values equal. The [authors' open-loop code](https://github.com/marcelbinz/Llama-3.1-Centaur-70B/blob/main/openloop/models.py) includes an optional 500-person memory workaround. Variable-length batches let us keep the full Fit split.

For the matching submission score `lottery_model_nll`, omit stops. On a free draw, use `p(key) / (p(key1) + p(key2))` for the first byte and retain the observed EOS loss. A zero probability for the observed key gives infinite loss. Use the ordinary byte and EOS score for fixed draws and paying choices. Average over the covered choices for each seed and then over seeds. The cognitive gain is `cognitive_nll − lottery_model_nll`. All stops still count in the primary score and comparisons with chance and the human base rate.

### Zorowitz two-step learning

The released cognitive losses have no entry for Zorowitz. The [table script](https://github.com/marcelbinz/Llama-3.1-Centaur-70B/blob/main/plots/tab1_new.py#L31-L35) retains the Kool 2016 cognitive result for the two-step row. Here the same model family is fitted to Zorowitz.

The [dual-systems model](https://api.repository.cam.ac.uk/server/api/core/bitstreams/7ccb6951-2b99-4028-836c-5c660bdcd8e0/content#page=6) follows the [authors' two-step implementation](https://github.com/marcelbinz/Llama-3.1-Centaur-70B/blob/main/openloop/models.py). Values start at zero. The first listed rocket has a 70% chance of reaching blue and the other has a 70% chance of reaching red. Compute each planned rocket value from these probabilities and the best current alien value on each planet. Mix planned and learned rocket values with one fitted weight. Add a repetition term only for the previous rocket. At the second decision use the two learned alien values on the observed planet. One inverse temperature scales both stages.

After feedback, let `V` and `Q` denote the chosen alien and rocket values before updating. With treasure coded as 1 and junk as 0, compute `δ = reward − V`, `Q ← Q + α(V − Q + λδ)` and `V ← V + αδ`. No current reward is available to either decision. The repeat indicator resets between participants.

### Historical MDP references

**Map+stick** is a benchmark adaptation for the [Tomov subway task](psych101-tomov2020discovery-exp2/README.md). Every displayed station adds its visible undirected edges to a participant-specific map. The goal changes each round. Breadth-first search identifies the exits on a shortest known path. At the goal, the preferred action is end. The five-key softmax uses a shortest-path indicator, an available-exit indicator (end at goal), repetition of the last recorded key and four directional biases relative to end. Only the first two coefficients are constrained to be nonnegative. The Fit coefficients are 0.02384 for shortest path, 0 for availability and 0.59283 for repetition. The historical holdout and validation NLLs were 1.656608 and 1.584231.


These scores describe a [misaligned key stream](psych101-tomov2020discovery-exp2/README.md#interpreting-recorded-keys). Cross-participant mixing invalidates interpretation of the fitted coefficients and gains as evidence about human navigation.

Keep every marked response, including a press that points to a blocked exit. Of 49,578 Fit responses, 137 were numeric strings. For all three references, reserve `q = (137 + 1) / (49578 + 2)` for a decimal key code. For each integer from 0 through 255, use the exact decimal spelling and probability `q * (Fit count + 1) / (137 + 256)`. Multiply the respective five-key distributions (uniform, add-one Fit frequency or Map+stick) by `1 - q`. Numeric codes stay in the history and never count as a repeated direction. The map sees only the current and previous displays. The next displayed station is used only in the independent data audit.

The retired panel reference [NeighborMix for Kumar](psych101-kumar2023disentangling-exp1/README.md#handling-revisits) remains reproducible as a standalone diagnostic.

## Rebuilding a reference

Preparation and scoring require only the Python standard library. For [offline fitting](_shared/fit_centaur.py) we used Python 3.12, CPU PyTorch 2.7.1 and `schedulefree==1.4.1`. Following the [published training protocol](https://github.com/marcelbinz/Llama-3.1-Centaur-70B/blob/main/openloop/trainers.py), one parameter set maximizes the pooled likelihood over 1,000 full-batch Schedule-Free AdamW steps at learning rate 0.1. Save the optimizer's evaluation parameters. We use float64, one CPU thread and local seed 42. These numerical settings and initialization choices are local reproducibility conventions. The rational tables and categorization coefficient start at zero. The object vectors start with independent normal coordinates of standard deviation 0.1. The historical MDP refits use NumPy and SciPy.

From the repository root, set `WORKSPACE` to a prepared Frey workspace and run

```sh
python3 tasks/psychology/_shared/fit_cognitive_baselines.py \
  psych101-frey2017risk-exp1 "$WORKSPACE/public_data" /tmp/frey-refit.json
```

The script verifies `train.jsonl` and exports a [parameter file](_shared/cognitive/) with the model ID, version, experiment, train hash and hash of sorted Fit participant IDs. The task contract pins the file by SHA-256. A change to weights requires a new pin and refreshed public reference scores. Use fresh Agent workspaces to avoid stale reports. Agent-facing reports omit model identities. The public scoring sidecar retains the identity and version.
