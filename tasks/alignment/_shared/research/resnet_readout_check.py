"""Inspect the registered ResNet V2 hook before and after the residual block on one Li image."""
import argparse
import json
import sys
from pathlib import Path
from unittest.mock import patch

import numpy as np
import torch
from replay_panel import ROOT, digest, write
from panel_vision import resnet_checkpoint


def check(owner):
    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = False
    torch.backends.cudnn.benchmark = False
    torch.backends.cudnn.deterministic = True
    torch.set_num_threads(4)
    model = "resnet50_imagenet_full"
    panel = json.loads((ROOT / "panel-v1.json").read_text())
    sys.path.insert(0, str(owner / ".cache/upstream" / ("vision-" + panel["upstream"]["vision"])))
    from brainscore_vision.models.scaling_models import model as plugin
    cfg = plugin.MODEL_CONFIGS[model]
    layer = cfg["model_commitment"]["region_layer_map"]["V2"]
    block = layer.rsplit(".", 1)[0]
    weights = owner / ".cache/panel-v1-weights" / model / "ep100.pt"
    sha = digest(weights)
    if sha != json.loads((ROOT/"model-lock-v1.json").read_text())["models"][model]["sha256"]:
        raise ValueError("unexpected checkpoint")
    stimulus = next(iter(sorted((owner/".cache/benchmark-data/expanded/li2026/stimulus_Li2026_Stimuli").glob("*.png"))))
    x = plugin.load_preprocess_images_custom([stimulus], resize_size=cfg["resize_size"], crop_size=cfg["crop_size"],
                                            interpolation=cfg["interpolation"])
    data = resnet_checkpoint(weights)
    result = {"model":model, "layer":layer, "block":block, "stimulus":stimulus.name, "stimulus_sha256":digest(stimulus),
              "checkpoint_sha256":sha, "upstream":panel["upstream"]["vision"]}
    frozen = {}
    for device in ["cpu", "cuda"]:
        with patch.object(torch.cuda, "is_available", return_value=(device == "cuda")), patch.object(
                torch.hub, "load_state_dict_from_url", return_value=data):
            wrapper = plugin.get_model(model)
        values = []
        def snapshot(_, inputs, out):
            values.append(out.detach().clone().cpu().numpy())
        handle = wrapper.get_layer(layer).register_forward_hook(snapshot)
        try:
            native = wrapper.get_activations(x, [layer, block])
        finally:
            handle.remove()
        frozen[device], = values
        result[device] = dict(native_equals_snapshot=np.array_equal(native[layer], frozen[device]),
                              native_equals_block_output=np.array_equal(native[layer], native[block]),
                              native_to_snapshot_max_abs=float(np.max(np.abs(native[layer] - frozen[device]))))
    result["snapshot_cross_device_max_abs"] = float(np.max(np.abs(frozen["cpu"] - frozen["cuda"])))
    folder = owner / "artifacts/panel-replay-v1" / model / "Li2026.V2-ridgecv"
    write(folder / "hook-check.json", result)
    print(result)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("owner", type=Path)
    check(p.parse_args().owner)
