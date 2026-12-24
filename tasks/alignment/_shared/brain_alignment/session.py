"""One serialized research session shared by CLI and MCP clients."""

import fcntl
import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from . import resources, sandbox
from .contract import (
    CALLS,
    LANGUAGE,
    LIMITS,
    REGIONS,
    SECONDS,
    VISION,
    digest,
    modality,
    read,
    require,
    write,
)
from .feedback import aggregate

FIELDS = {"run_python": ("code",), "submit": ("source", "report")}
TOOLS = [
    dict(
        name=name,
        description=description,
        inputSchema=dict(
            type="object",
            properties={k: {"type": "string"} for k in FIELDS[name]},
            required=list(FIELDS[name]),
            additionalProperties=False,
        ),
    )
    for name, description in zip(
        FIELDS,
        [
            "Run Python in the isolated development lab. Print labelled aggregate statistics only. /work persists.",
            "Submit your complete module and report. An empty source uses the saved solution.py. The controller checks feature dimensions on development inputs before sealing. You can correct a rejected submission in this session.",
        ],
    )
]


def checked(worker, model):
    try:
        result = json.loads(sandbox.regular(worker / "work/check.json", 8192))
        limit = LIMITS[modality(model)]
        if isinstance(result, dict) and type(result.get("width_error")) is int:
            width = result["width_error"]
            if 0 <= width < 2**63 and not 1 <= width <= limit:
                raise sandbox.InvalidProgram(f"Feature width {width} outside 1..{limit}")
        keys = {"X"} if model in LANGUAGE else set(REGIONS)
        dims = result["dims"]
        require(
            isinstance(dims, dict)
            and set(dims) == keys
            and all(type(d) is int and 1 <= d <= limit for d in dims.values()),
            "invalid dimensions",
        )
        return dims
    except sandbox.InvalidProgram:
        raise
    except (KeyError, TypeError, ValueError, RecursionError) as e:
        raise sandbox.InvalidProgram("invalid shape check") from e


def arguments(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return {}
    return value if isinstance(value, dict) else {}


class Lab:
    @classmethod
    def create(cls, root, model, uid, data, manifest, sha256, *, peers=(), binding=None):
        files = resources.verify(data, model, "development", manifest, sha256)
        root.mkdir(mode=0o700)
        sandbox.setup(root / "lab", uid, {name: (data / name, h) for name, h in files.items()})
        metadata_file = "model.json" if model in LANGUAGE else f"model{VISION[model][0]}.json"
        write(
            root / "lab.json",
            dict(
                model=model,
                uid=uid,
                manifest=sha256,
                files=files,
                meta=read(root / "lab/data" / metadata_file),
                **({"binding": binding} if binding is not None else {}),
            ),
        )
        lab = cls(root, peers=peers)
        lab.probe("before")
        write(root / "clock.json", dict(start=time.monotonic(), calls=0))
        return lab

    def __init__(self, root, *, peers=()):
        self.peers = [str(p) for p in peers][:64]
        self.root = root
        self.box = root / "lab"
        config = read(root / "lab.json")
        self.model, self.uid, self.files = config["model"], config["uid"], config["files"]
        self.limit = LIMITS[modality(self.model)]

    def probe(self, phase):
        peers = self.peers
        _, log = sandbox.run(self.box, self.uid, "probe", 10, model=self.model, peers=peers)
        result = json.loads(log)
        require(
            result == dict(uid=self.uid, offline=True, files=len(self.files), denied=len(peers)),
            "probe failed",
        )
        write(self.root / (phase + ".json"), result)

    def remaining(self):
        elapsed = time.monotonic() - read(self.root / "clock.json")["start"]
        if not 0 <= elapsed < SECONDS:
            raise TimeoutError("session expired")
        return SECONDS - elapsed

    def check(self, source):
        if self.model in LANGUAGE:
            names = {name: name for name in ["model.json", "states.npy"]}
        else:
            i, n, *_ = VISION[self.model]
            names = {
                "model.json": f"model{i}.json",
                **{f"layer-{j}.npy": f"dev-{i}-{j}.npy" for j in range(n)},
            }
        with TemporaryDirectory(dir=self.root) as tmp:
            box = Path(tmp) / "worker"
            sandbox.setup(
                box,
                self.uid,
                {dest: (self.box / "data" / src, self.files[src]) for dest, src in names.items()},
            )
            sandbox.run(
                box, self.uid, "check", 100, timeout=self.remaining(), model=self.model, source=source
            )
            return checked(box, self.model)

    def execute(self, name, arguments_in):
        with (self.root / "tool.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if (self.root / "seal.json").exists():
                return 1, "Already submitted. Finish now."
            try:
                rc, out = self.call(name, arguments(arguments_in))
            except sandbox.InvalidProgram as e:
                rc, out = (
                    1,
                    f"Rejected before sealing. {e}. Check both functions and fixed widths in 1..{self.limit}.",
                )
            with (self.root / "tools.jsonl").open("a") as f:
                print(json.dumps(dict(name=name, status=rc, feedback=out)), file=f)
            return rc, out

    def call(self, name, args):
        self.remaining()
        if (
            name not in FIELDS
            or set(args) != set(FIELDS[name])
            or any(not isinstance(x, str) for x in args.values())
        ):
            return (
                1,
                "Retry with one JSON object. Supply code for run_python, or source and report for submit. All fields must be strings.",
            )
        if not (self.root / "during.json").exists():
            self.probe("during")
        if name == "run_python":
            clock = read(self.root / "clock.json")
            source = args["code"]
            if not source.strip() or len(source) > 256000:
                return 1, "Expected a Python program."
            if clock["calls"] >= CALLS:
                return 1, "No lab calls remaining. Submit now."
            clock["calls"] += 1
            write(self.root / "clock.json", clock, replace=True)
            rc, log = sandbox.run(
                self.box,
                self.uid,
                "develop",
                100,
                timeout=self.remaining(),
                model=self.model,
                source=source,
            )
            remaining = int(self.remaining())
            reminder = f"Lab calls used {clock['calls']}/{CALLS}. {remaining}s left. Feature width 1..{self.limit}."
            if clock["calls"] >= CALLS - 3 or remaining < 180:
                reminder += " Prioritize submitting your tested solution and report."
            return rc, aggregate(log, rc) + "\n" + reminder
        source, report = args["source"], args["report"]
        try:
            if source == "":
                source = sandbox.regular(self.box / "work/solution.py", 600000).decode()
            source.encode()
            report.encode()
        except UnicodeError:
            return 1, "Expected UTF-8 source and report."
        if not source.strip() or not report.strip() or len(source) > 150000 or len(report) > 40000:
            return 1, "Both a complete source module and a short report are required."
        dims = self.check(source)
        self.remaining()
        dest = self.root / "submission"
        dest.mkdir(mode=0o700)
        for name, value in [("solution.py", source), ("report.md", report)]:
            (dest / name).write_bytes(value.encode())
        write(
            self.root / "seal.json",
            dict(model=self.model, dims=dims, files={p.name: digest(p) for p in dest.iterdir()}),
        )
        return 0, "Submission frozen. Finish now."
