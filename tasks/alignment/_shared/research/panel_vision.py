"""Score with registered vision models, replacing publisher downloads with checked local files."""
from contextlib import ExitStack
from datetime import timedelta
from hashlib import sha256
import importlib
from unittest.mock import patch

import numpy as np
import torch

from replay_panel import digest


def resnet_checkpoint(path):
    # The publisher file also contains the training RNG state.
    metadata_types = [np.ndarray, np.dtype, np.core.multiarray._reconstruct, timedelta, type(np.dtype(np.uint32))]
    with torch.serialization.safe_globals(metadata_types):
        return torch.load(path, map_location="cpu", weights_only=True)


def evaluate(owner, name, benchmark, weights, folder):
    import brainscore_vision as bs
    from brainscore_core.supported_data_standards.brainio import s3
    from brainscore_vision.benchmark_helpers import screen
    from torchvision.models import _api as torchvision_api
    observations, sources = [], {}
    cache = owner / ".cache/benchmark-data"

    def local_input(identifier, file_type, bucket, version_id, sha1, filename_prefix=None, folder_name=None):
        prefix = filename_prefix if filename_prefix is not None else ("assy_" if file_type == "nc" else "stimulus_")
        filename = prefix + identifier.replace(".", "_") + "." + file_type
        paths = [cache / filename, *(cache / "expanded").glob("*/" + filename)]
        for path in paths:
            if path.is_file() and (sources.get(filename, {}).get("sha1") == sha1 or digest(path, "sha1") == sha1):
                sources[filename] = {"version":version_id, "sha1":sha1}
                return path
        raise FileNotFoundError(f"verified benchmark input missing: {filename} {sha1}")

    plugin_name = "scaling_models" if name == "resnet50_imagenet_full" else name
    plugin = importlib.import_module(f"brainscore_vision.models.{plugin_name}.model")
    with ExitStack() as stack:
        patch_in = lambda obj, key, **kw: stack.enter_context(patch.object(obj, key, **kw))
        patch_in(s3, "get_path", side_effect=local_input)
        patch_in(screen, "root_path", new=owner / ".cache/panel-v1-screen" / name)
        if name == "alexnet":
            patch_in(torchvision_api, "load_state_dict_from_url",
                     return_value=torch.load(weights / "alexnet-owt-7be5be79.pth", map_location="cpu", weights_only=True))
        elif name == "grcnn":
            patch_in(plugin, "load_weight_file", return_value=str(weights / "checkpoint_params_grcnn55.pt"))
        elif name == "vits14_supervised_linhead":
            patch_in(plugin, "hf_hub_download", return_value=str(weights / (name + ".safetensors")))
        else:
            patch_in(torch.hub, "load_state_dict_from_url",
                     return_value=resnet_checkpoint(weights / "ep100.pt"))
        candidate = bs.model_registry[name]()
        candidate.activations_model._extractor._batch_size = 8
        native = candidate.look_at

        def observe(stimuli, *args, **kwargs):
            value = native(stimuli, *args, **kwargs)
            array = np.asarray(value)
            h = sha256()
            for row in array:
                arr = np.asarray(row)
                if arr.dtype.kind == "O":
                    arr = arr.astype(str)
                h.update(np.ascontiguousarray(arr).tobytes())
            observations.append({"stimuli":len(stimuli), "shape":list(array.shape), "prediction_sha256":h.hexdigest()})
            return value

        candidate.look_at = observe
        bench = bs.load_benchmark(benchmark)
        with torch.no_grad():
            score = bench(candidate)
        def scalar(key):
            value = score.attrs.get(key)
            return float(value) if value is not None and np.size(value) == 1 else None
        return dict(version=int(bench.version), score=float(score), raw=scalar("raw"), ceiling=scalar("ceiling"),
                    sources=sources, observations=observations)
