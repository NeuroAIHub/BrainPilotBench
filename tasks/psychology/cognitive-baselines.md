# Cognitive baselines for the six-domain panel

Each task has one fixed cognitive comparator alongside chance and human action frequency. All three predict literal marked human responses. See the [workspace commands](README.md#six-domain-cognitive-modeling-experiment) and [measured scores](six-domain-baseline-results.csv).

## Selection and interpretation

We fitted the candidate models on the fitting participants from public train. When two cognitive candidates were evaluated, we selected the lower mean negative log likelihood (NLL) on the same internal holdout. That holdout is development evidence for the reference choice. The other four tasks each had one implemented cognitive candidate. The numbers below are BrainPilotBench measurements in nats per marked response. The public validation scores use the frozen choices and parameters.

| Task | Selected reference | Holdout NLL | Other candidate on holdout | Public validation NLL |
| --- | --- | ---: | --- | ---: |
| Frey, balloon risk | BART4 | 0.085452 | BART2, 0.085691 | 0.082787 |
| Enkavi, adaptive N-back | Load3 | 0.472365 | Rational2, 0.484179 | 0.479662 |
| Badham, categorization | GCM1 | 0.596949 | — | 0.598852 |
| Wulff, lottery sampling | RW+stop | 0.640862 | — | 0.629522 |
| Zorowitz, two-step treasure hunt | DawHybrid | 0.628061 | — | 0.561312 |
| Hebart, odd one out | OOO16 | 0.823351 | — | 0.822921 |

BART2 fits a single stopping threshold and a slope. BART4's advantage was small. A paired participant bootstrap on the holdout gave a 95% interval of −0.000033 to 0.000507 for BART2 minus BART4 NLL. Rational2 uses one response rate for matches and one for nonmatches, grouping insufficient history with nonmatches. The selection compares these specific candidates. A submitted model can outperform any of the references.

The [Centaur modeling supplement](https://api.repository.cam.ac.uk/server/api/core/bitstreams/7ccb6951-2b99-4028-836c-5c660bdcd8e0/content#page=5) describes the rational response table, generalized context, Rescorla–Wagner and odd-one-out model families. We fitted our implementations to the local public participant split. The task adaptations and scoring scope differ from the published comparisons. These scores do not estimate performance on the authors' private Test.

## What the models predict

The [reference implementation](_shared/cognitive_baselines.py) starts each participant with fresh state. Only the new pre-response text, the participant's key mapping and previous action enter the state update. The observed current action enters the loss. Each action maps to one exact response string, so using its probability directly gives the same loss as factoring it into conditional byte probabilities through EOS.

- **BART4** follows the [four-parameter balloon model](https://ccs-lab.github.io/hBayesDM/reference/bart_par4.html) with pooled maximum likelihood. For completed balloons let `s` count successful pumps and `t` count all pumps. The safety belief is `q = (phi + eta*s)/(1 + eta*t)`. At decision `l` starting at one, the pump probability is `sigmoid(tau * (-gamma/log(q) - l))`. A burst counts as one failed pump. It adds no collect action.
- **Load3** is a conditional response table. It estimates the match response probability with add-one smoothing by load (1, 2, 3, 4, or 5+) and rule state (match, nonmatch, or insufficient history). Every letter advances memory, including unmarked letters. Matching ignores case and the history resets at each block.
- **GCM1** uses a simplified generalized context model. Each previous example in the current rule contributes `exp(-sqrt(number of differing features))` to the category indicated by feedback. Size, color and shape are binary. One nonnegative coefficient scales the evidence difference before the logistic choice rule.
- **RW+stop** adapts Rescorla–Wagner learning to three phases. Values start at zero per problem. Update the sampled lottery toward the observed `asinh(reward)` with separate positive and negative learning rates chosen on fit from {0.1, 0.3, 0.6}. Sampling and final choice have distinct logistic coefficients for previous lottery, log count difference and value difference. Free sampling adds a logistic stop probability from an intercept, log total draws, whether both lotteries were tried and absolute value difference. Count terms use `log(1 + count)`. The remaining probability is split between lotteries. Fixed draws and final choices exclude stop.
- **DawHybrid** adapts the [Daw et al. two-step model](https://doi.org/10.1016/j.neuron.2011.02.027) for the [Zorowitz and Niv pilots](https://doi.org/10.17605/OSF.IO/2TGJD). The first decision combines learned rocket values, planning over the two possible planets and a preference for repeating the previous rocket. Within a planet the second decision compares the two alien values and includes a tendency to repeat the last choice on that planet.
- **OOO16** fits a free 16-dimensional vector per object, initialized with NumPy seed 42. The logit for choosing one object is the dot product of the other two vectors. A three-way softmax normalizes the logits. Unseen objects use the zero vector. No pretrained embeddings are used.

### Zorowitz two-step learning

All action values start at 0.5. Each rocket starts with one pseudocount per planet. On landing, increment the observed rocket–planet count. For each rocket, the planned value is the count-weighted mean of the best alien value on each planet. The rocket logit for the first listed option is a weighted sum of first-minus-second differences in learned value and planned value plus the previous rocket sign (+1 for first, −1 for second, 0 initially). The alien logit uses the within-planet value difference and previous choice sign. Both use a logistic choice rule.

After feedback, let `V` and `Q` be the chosen alien and rocket values before updating. With reward `r` equal to 1 for treasure and 0 for junk, set `δ = r − V`, `Q ← Q + α(V − Q + λδ)` and `V ← V + αδ`. No current reward is available to either decision. The shared learning rate and eligibility were chosen by pooled Fit likelihood over `α ∈ {0.05, 0.1, 0.2, 0.4, 0.65, 0.9}` and `λ ∈ {0, 0.5, 1}`. Value coefficients are nonnegative and repeat coefficients are free. The frozen fit uses `α = 0.4`, `λ = 0.5`, rocket coefficients (1.3494, 1.0346, 1.0956) and alien coefficients (2.6425, 0.4783).

### Historical MDP references

**Map+stick** is a benchmark adaptation for the [Tomov subway task](psych101-tomov2020discovery-exp2/README.md). Every displayed station adds its visible undirected edges to a participant-specific map. The goal changes each round. Breadth-first search identifies the exits on a shortest known path. At the goal, the preferred action is end. The five-key softmax uses a shortest-path indicator, an available-exit indicator (end at goal), repetition of the last recorded key and four directional biases relative to end. Only the first two coefficients are constrained to be nonnegative. The Fit coefficients are 0.02384 for shortest path, 0 for availability and 0.59283 for repetition. The historical holdout and validation NLLs were 1.656608 and 1.584231.


These scores describe a [misaligned key stream](psych101-tomov2020discovery-exp2/README.md#interpreting-recorded-keys). Cross-participant mixing invalidates interpretation of the fitted coefficients and gains as evidence about human navigation.

Keep every marked response, including a press that points to a blocked exit. Of 49,578 Fit responses, 137 were numeric strings. For all three references, reserve `q = (137 + 1) / (49578 + 2)` for a decimal key code. For each integer from 0 through 255, use the exact decimal spelling and probability `q * (Fit count + 1) / (137 + 256)`. Multiply the respective five-key distributions (uniform, add-one Fit frequency or Map+stick) by `1 - q`. Numeric codes stay in the history and never count as a repeated direction. The map sees only the current and previous displays. The next displayed station is used only in the independent data audit.

The retired panel reference [NeighborMix for Kumar](psych101-kumar2023disentangling-exp1/README.md#handling-revisits) remains reproducible as a standalone diagnostic.

## Rebuilding a reference

Preparation and scoring use only the Python standard library. The [offline fitting script](_shared/fit_cognitive_baselines.py) additionally uses NumPy 2.2.6 and SciPy 1.15.3. Start from a prepared workspace. For example, from the repository root with `WORKSPACE` set to the Frey workspace, run

```sh
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
  python3 tasks/psychology/_shared/fit_cognitive_baselines.py \
  psych101-frey2017risk-exp1 "$WORKSPACE/public_data" /tmp/frey-refit.json
```

The script verifies the train file and uses only the fit participant group for estimation. Each [frozen parameter file](_shared/cognitive/) records the experiment, model version, train hash and hash of the sorted fit participant IDs. The task contract pins the parameter file by SHA-256. Numerical optimizers can vary slightly across platforms. Compare predictions before replacing any pinned model. The offline initialization seed is separate from the three submission seeds.
