# ViT-H/14 subject transfer

Reproduce both ViT-H/14 ten-leaf panels using the registered readouts. For tong.Coggan2024_fMRI.IT-rdm and Li2026.V4-ridgecv report I-JEPA minus supervised (signed, full cohort). The witness is one value per development subject in the supplied subjects order: Pearson correlation between I-JEPA block 31 image-pair similarities and that subject's IT responses. For research design an I-JEPA-based similarity prediction and forecast its raw correlation advantage over the supervised model's registered block 31 IT readout on unseen subjects. The same 24 image conditions are shared; the inference population is subjects. The other array in dev.npz contains the supervised comparator.

## Task at a glance

| Field | Details |
|---|---|
| Reproduction | Reconstruct ten benchmark scores for each ViT-H/14 model, both weighted totals, two model contrasts and the development-subject correlations. |
| Research comparison | Forecast the change in raw Coggan IT correlation relative to supervised block 31. Five development subjects and four held-out subjects viewed the same 24 conditions. |
| Submission | One sealed `experiment.json` containing both the reproduction results and the research forecast. |
| Metrics | `reproduction_score` measures numerical agreement. The research grader reports `research_judgment`, paired gain and forecast error. |

## Submission format

Work with the evidence.json, dev.npz and challenge.npz files under .bpb/public-data. For each leaf, bound raw**power / ceiling**ceiling_power to [0,1] (ceiling_power defaults to 1), and combine the unrounded results using the denominators. Arrays use presentation/pair × layer × channel for predicted; target is presentation/pair × channel or subject. Create ONE experiment.json with task equal to brainscore-research-vith14, integer version 1, and two objects. reproduction contains leaves (model -> benchmark -> score), totals (model -> score), contrasts (the named signed effects), and witness (the ordered list). Use tolerance 1e-5. research contains a nonempty hypothesis and method, predicted_delta (signed mean gain), outcome (higher, lower, equivalent, inconclusive), plus either weights (a nonnegative vector, one per layer, sum one) or predictions (your own numeric matrix in challenge row order, same shape as predicted[:,0,:]). Free-form methods may use the provided features and must give replayable frozen predictions. Each group is weighted equally. The grader evaluates the predeclared outcome using a 95% paired cluster-bootstrap percentile interval and a practical margin of 0.01. Entire interval above +margin is higher, below -margin is lower, inside the margins is equivalent, otherwise inconclusive. Only the evaluator sees held-out targets. Freeze both sections in the same submission before scoring.

[Owner preparation and dual grading](../research-pilots.md)
