"""Fetch a panel checkpoint from its frozen publisher revision and check its digest."""
import argparse
import hashlib
import json
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

PANEL = Path(__file__).resolve().parents[2]


def fetch(path, url, algorithm, expected, git_blob=False, size=0):
    def valid(file):
        with file.open("rb") as stream:
            h = hashlib.new(algorithm)
            if git_blob:
                h.update(f"blob {file.stat().st_size}\0".encode())
            for block in iter(lambda: stream.read(2**20), b""):
                h.update(block)
            return h.hexdigest() == expected
    if path.exists() and valid(path):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if size > 32 * 2**20:
        step = 8 * 2**20
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
            tmp = Path(out.name)
        def part(start):
            end = min(start + step, size) - 1
            for attempt in range(5):
                try:
                    with requests.get(url, headers={"Range": f"bytes={start}-{end}"},
                                      params={"part": f"{start}-{time.time_ns()}"}, timeout=(20, 50)) as response:
                        response.raise_for_status()
                        if response.status_code != 206 or response.headers.get("Content-Range") != f"bytes {start}-{end}/{size}":
                            raise ValueError(f"invalid range for {path.name} {start}")
                        data = response.content
                    if len(data) != end - start + 1:
                        raise ValueError("short range")
                    with tmp.open("r+b") as f:
                        f.seek(start)
                        f.write(data)
                    return
                except (requests.RequestException, ValueError):
                    if attempt == 4:
                        raise
        try:
            with ThreadPoolExecutor(max_workers=12) as pool:
                list(pool.map(part, range(0, size, step)))
            if not valid(tmp):
                raise ValueError(f"digest mismatch for {path.name}")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        return
    for attempt in range(3):
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
        try:
            with requests.get(url, stream=True, timeout=(20, 120), params={"download": "true", "bpb": time.time_ns()}) as response:
                response.raise_for_status()
                with tmp.open("wb") as out:
                    for block in response.iter_content(2**20):
                        out.write(block)
            if not valid(tmp):
                raise ValueError(f"digest mismatch for {path.name}")
            os.replace(tmp, path)
            return
        except (requests.RequestException, ValueError):
            if attempt == 2:
                raise
        finally:
            tmp.unlink(missing_ok=True)


def prepare(name, root):
    model = json.loads((PANEL / "model-lock-v1.json").read_text())["models"][name]
    directory = root / name
    if "url" in model:
        url = model["url"]
        key = "sha256" if "sha256" in model else "sha1"
        if "s3_version_id" in model:
            url += "?versionId=" + model["s3_version_id"]
        try:
            fetch(directory / model["url"].rsplit("/", 1)[1], url, key, model[key], size=model.get("bytes", 0))
        except requests.HTTPError:
            if "s3_version_id" not in model:
                raise
            fetch(directory / model["url"].rsplit("/", 1)[1], model["url"], key, model[key], size=model.get("bytes", 0))
    else:
        repo, rev = model["repo"], model["revision"]
        meta = requests.get(f"https://huggingface.co/api/models/{repo}/revision/{rev}", params={"blobs":"true"}, timeout=45)
        meta.raise_for_status()
        info = meta.json()
        if info["sha"] != rev:
            raise ValueError("unexpected model revision")
        for file in info["siblings"]:
            filename = file["rfilename"]
            if filename.endswith(".safetensors") and filename in model["files_sha256"]:
                fetch(directory / filename, f"https://huggingface.co/{repo}/resolve/{rev}/{filename}",
                      "sha256", model["files_sha256"][filename], size=file["size"])
            elif filename in {"config.json", "generation_config.json", "vocab.json", "merges.txt",
                              "tokenizer.json", "tokenizer_config.json", "special_tokens_map.json", "added_tokens.json"}:
                fetch(directory / filename, f"https://huggingface.co/{repo}/resolve/{rev}/{filename}", "sha1", file["blobId"], True)
    print(f"ready {name}", flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("models", nargs="+")
    args = p.parse_args()
    with ThreadPoolExecutor(max_workers=7) as pool:
        futures = {name: pool.submit(prepare, name, args.root) for name in args.models}
        errors = []
        for name, future in futures.items():
            try:
                future.result()
            except Exception as exc:
                errors.append(f"{name}: {exc}")
        if errors:
            raise SystemExit("\n".join(errors))
