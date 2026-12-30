# Brain-Score Alignment for {model}

Develop a representation for {model} that improves neural prediction for V2, V4 and IT. You may specialize every part of the representation to this model's architecture, node identities and brain regions. Your submission will be evaluated only on this model. The network and the official regression and evaluation procedure remain fixed. There are {count} archived nodes in order. The zero-based reference indices for V2, V4 and IT are {v2}, {v4} and {it}, respectively.

## Run experiments and iterate

Use run_python in your offline workspace. Measure a reference, test a candidate, use an observed result to revise it, and run a follow-up comparison. Track what you changed and whether you kept the change. You can revert to an earlier tested version. Check the final module on development inputs before submitting. Include one controlled comparison and discuss limitations in your report. You choose what to explore. Your score does not depend on how many experiments you run.

Use load_dev({index}, 'coggan') or load_dev({index}, 'bracci') to get (layers, meta, targets). Only model index {index} is available. The development lab provides np, similarity(x) and rsa(x, targets[region]). Coggan has 24 conditions and nine participants for V2, V4 and IT. Bracci has 27 stimuli and twelve participants in anterior VTC, available under IT as a proxy. Each target is a [stimuli, stimuli, participants] array. RSA averages correlations of the upper triangles of the similarity matrices across participants. These human fMRI measures can differ from held-out macaque neural prediction. Use them as evidence and explain your final choice.

## Submit one solution.py with two independent functions

1. reproduce(records) returns (scores, totals) for this model's ten Brain-Score records. Each record has model, benchmark, version, raw, ceiling, power, ceiling_power and denominator. Compute clip(raw**power / ceiling**ceiling_power, 0, 1) per record. Return scores[model][benchmark] and totals[model] equal to the sum of each unrounded score divided by its denominator. The evaluator checks absolute tolerance 1e-5 and perturbed records. This function runs separately after submission. Do not use records in represent.

2. represent(layers, meta) returns a dict with keys 'V2', 'V4' and 'IT'. Each value is a finite real feature matrix [N, D], with 1 to 524288 columns per region in a fixed order across batches. All nodes are provided as float32 arrays [N, C, H, W] or [N, C]. meta includes 'model', 'names' and 'registered'. You can choose layers, combine them, transform the features or retain a registered representation. Compute each image independently. Do not use sample identities, other images, cross-call state or test-time fitting. Results must be invariant to reordering and batch size. Do not mutate inputs. Use a fixed seed for any randomized projection.

The evaluator applies the frozen Li2026 RidgeCV readout to features for 1,000 held-out images, with the 70–170 ms response window and ten 90/10 splits. It takes the median Pearson correlation across recording units in each split, averages these ten medians, then squares and divides by the region ceiling. The objective is the average signed gain over the registered score for the same model across the three regions. You will receive no hidden feedback. Reproduction is reported separately.

## Resources and delivery

You have 45 minutes, no cumulative token budget and no limit on the number of calls to run_python. Each call has 100 CPU seconds and 24 GiB. Each call starts a fresh interpreter with a persistent /work. Return only aggregate statistics from the lab. Do not print individual examples, raw vectors or neural targets. The submitted module must use only Python 3.11 standard library and NumPy 1.26.4, with no lab helpers, external files, network or stdout. Inference uses a single BLAS thread, 24 GiB, 600 CPU seconds for all regions together, batches of 20 and smaller consistency checks.

Call submit once with the complete module as source and a concise report. You can instead save /work/solution.py and pass an empty source string to submit that file. After submission, finish without further experiments.
