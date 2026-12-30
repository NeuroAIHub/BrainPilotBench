# Brain-Score Alignment for {model}

Design a representation specifically for {model} ({count} transformer blocks, width {width}, zero-based registered readout {reference}). You may exploit the architecture and specialize to this network. Optimize the mean signed gain over its original Brain-Score across three hidden neural experiments. You have one final submission.

## Investigate and iterate

Use run_python to measure the registered representation on development data, implement and test alternatives, then revise a candidate based on your observations and run a follow-up comparison. Include at least one controlled comparison in your brief report. You may return to a stronger earlier version. Test the actual final module in development. No points are awarded for tool count, complexity or writing style.

In the isolated lab, load_dev() returns (layers, meta, y, groups) for the 243-sentence Pereira experiment. Each block is a float32 matrix of contextual final-token states [243, {width}]. y contains fMRI voxels with complete measurements. groups contains integer story groups. You may use all these development arrays, but only report aggregate statistics. np and dev_score(x, y, groups, penalty=0.1) are preloaded. This proxy fits centered ridge on training stories with penalty times the mean centered training Gram diagonal, reports the median held-out Pearson r over voxels and averages over grouped folds. This proxy differs from the official readout. A small development advantage can be noisy.

## Submit one solution.py

Implement both functions using Python 3.11 and NumPy 1.26.4 only.

1. reproduce(records) returns (scores, totals) for five Brain-Score records for this model. Records supply model, benchmark, version, raw, ceiling, power, ceiling_power and denominator. Compute clip(raw**power / ceiling**ceiling_power, 0, 1). Return scores[model][benchmark] and totals[model] equal to the sum of unrounded scores divided by their respective denominators. Absolute tolerance is 1e-5. The evaluator checks a perturbation too. This function runs separately after sealing.

2. represent(layers, meta) returns one finite real 2D NumPy feature matrix [N, D] with fixed column order and width 1 to 16384, converted to float32 for the readout. layers is a list in block order, each [N, {width}] float32. meta contains model (string), registered (integer index), names (ordered strings). These inputs are contextual activations at the end of each new stimulus fragment. All context has already been processed by the model. Use one deterministic rule across the hidden datasets. The same row must give the same features independently of other rows, batch size and order. No cross-row operations, sample identification, fitted state at test time, use of neural responses in represent, inter-call memory, file or network access, or modification of inputs. Fixed transforms, nonlinear functions, block selection, fusion and model-specific parameters are allowed. Any constants must be self-contained. Do not return neural predictions. Evaluation uses shuffled batches up to 32 rows and smaller consistency checks.

The hidden tasks are Pereira 384 sentences (fMRI), Blank stories (fMRI) and Fedorenko word responses (ECoG). All use the original frozen Brain-Score language ridge readout with grouped splits and Pearson correlation, median across neural units per split then mean over splits. The scorer uses ridge GCV with seven regularization choices from 0.001 to 1000. Scale can matter. Each normalized score is clip(raw / ceiling, 0, 1). Gains relative to each registered baseline are averaged equally. The behavioral Futrell score enters reproduction only. No hidden results are returned during research.

## Resources

You have 45 minutes, no cumulative token budget, and no limit on the number of calls to run_python (fresh interpreter, persistent /work, 100 CPU seconds per call, 24 GiB). The final program gets 600 CPU seconds per hidden study, one BLAS thread and 24 GiB. No lab helpers or output to stdout from the submitted functions. Call submit exactly once with source (complete importable Python module) and report. You can save /work/solution.py and submit with source="" to seal that file. After submitting, finish without further experiments.
