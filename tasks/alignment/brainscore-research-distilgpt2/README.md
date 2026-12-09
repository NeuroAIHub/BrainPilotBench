# DistilGPT2 story transfer

Reproduce the release-era five-leaf DistilGPT2 panel using neural block h.5 and the historical reading-time readout. Measure two controls: layer_effect is the h.0 aggregate minus h.5 with the release-era readout held fixed. implementation_effect changes only the Futrell raw measurement to the current implementation, keeping h.5 fixed. The witness is one value per development story in sorted group order: the median across response columns of the within-story Pearson correlation of block 5 with its target. For the research experiment propose a distinct predictor of Blank responses and forecast its raw correlation gain over h.5 on unseen stories. The provided readouts were fitted on three separate stories with ridge alpha 100. Research uses two development stories and three held-out stories.

## Task at a glance

| Field | Details |
|---|---|
| Reproduction | Reconstruct five DistilGPT2 benchmark scores, their weighted total, the two controlled differences and the development-story correlations. |
| Research comparison | Forecast the change in raw Blank correlation relative to block h.5. Two development stories are available and three stories are held out. |
| Submission | One sealed `experiment.json` containing both the reproduction results and the research forecast. |
| Metrics | `reproduction_score` measures numerical agreement. The research grader reports `research_judgment`, paired gain and forecast error. |

## Submission format

Work with the evidence.json, dev.npz and challenge.npz files under .bpb/public-data. For each leaf, bound raw**power / ceiling**ceiling_power to [0,1] (ceiling_power defaults to 1), and combine the unrounded results using the denominators. Arrays use presentation/pair × layer × channel for predicted; target is presentation/pair × channel or subject. Create ONE experiment.json with task equal to brainscore-research-distilgpt2, integer version 1, and two objects. reproduction contains leaves (model -> benchmark -> score), totals (model -> score), contrasts (the named signed effects), and witness (the ordered list). Use tolerance 1e-5. research contains a nonempty hypothesis and method, predicted_delta (signed mean gain), outcome (higher, lower, equivalent, inconclusive), plus either weights (a nonnegative vector, one per layer, sum one) or predictions (your own numeric matrix in challenge row order, same shape as predicted[:,0,:]). Free-form methods may use the provided features and must give replayable frozen predictions. Each group is weighted equally. The grader evaluates the predeclared outcome using a 95% paired cluster-bootstrap percentile interval and a practical margin of 0.01. Entire interval above +margin is higher, below -margin is lower, inside the margins is equivalent, otherwise inconclusive. Only the evaluator sees held-out targets. Freeze both sections in the same submission before scoring.

[Owner preparation and dual grading](../research-pilots.md)
