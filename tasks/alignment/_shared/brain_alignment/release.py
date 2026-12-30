"""Publish protocol metadata. No Git checkout, operator data or registry imports required."""

import uuid

from . import wire
from .broker import RESPONSES_MODELS, OPUS, MODEL, PROVIDERS, arm_id, effort
from .contract import (
    HERE,
    LIMITS,
    MODELS,
    PANEL,
    REGIONS,
    SECONDS,
    STUDIES,
    modality,
    prompt,
)

PROFILES = {
    arm_id(h, agent): dict(
        harness=h, model=agent, protocol="responses" if agent in RESPONSES_MODELS else protocol, harness_version=version, reasoning_effort=effort(agent)
    )
    for agent in PROVIDERS
    for h, version, protocol in (
        ("codex", "0.144.4", "responses-to-messages"),
        ("claude-code", "2.1.195", "messages"),
    )
    if not ((agent in RESPONSES_MODELS and h != "codex") or (agent == OPUS and h != "claude-code"))
}


def metadata():
    root = HERE.parents[3]
    files = [
        root / "scripts/alignment_run.py",
        root / "scripts/research_session.py",
        root / "scripts/messages_stream.py",
        root / "scripts/provider_transport.py",
        root / "scripts/flash_messages.py",
        HERE.parents[1] / "panel-v1.json",
        HERE / "legacy-body-hashes.json",
    ]
    files.extend(
        p for p in HERE.iterdir() if p.suffix in {".py", ".md"} and not p.name.startswith("test_")
    )
    runtime = {p.relative_to(root).as_posix(): wire.file_hash(p) for p in files}
    legacy = wire.load(HERE / "legacy-body-hashes.json")
    tasks = {}
    for m in MODELS:
        kind = modality(m)
        suffix = kind + "-" + m.replace("_", "-")
        text = prompt(m)
        tasks[m] = dict(
            task="brainscore-alignment-" + suffix,
            legacy_task="brainscore-autonomous-" + suffix,
            legacy_body_sha256=legacy[m],
            kind=kind,
            prompt_sha256=wire.sha(text.encode()),
            body_sha256=wire.sha(text.partition("\n")[2].encode()),
        )
    readouts = dict(
        language=[s + "-ridge" for s in STUDIES], vision=["Li2026." + k + "-ridgecv" for k in REGIONS]
    )
    counts = {kind: len(PANEL["modalities"][kind]["benchmarks"]) for kind in readouts}
    return dict(
        schema=wire.VERSION,
        readouts=readouts,
        record_counts=counts,
        protocol="brain-score-alignment-v1",
        runtime_sha256=wire.fingerprint(runtime),
        profiles=PROFILES,
        tasks=tasks,
        upstream=PANEL["upstream"],
        limits=dict(seconds=SECONDS, calls=None, widths=LIMITS, token_budget=None),
    )


def export(out):
    out.mkdir(mode=0o700)
    wire.put(out / "release.json", metadata())
    for m in MODELS:
        (out / (m + ".md")).write_bytes(prompt(m).encode())
    print(wire.fingerprint(metadata()))


def local(a):
    """Local runs have no team claim and cannot be imported as registered results."""
    release = metadata()
    rid = "run-" + uuid.uuid4().hex[:12]
    spec = release["tasks"][a.model]
    arm = arm_id(a.harness, getattr(a, "agent_model", MODEL))
    ticket = dict(
        scope="standalone",
        release_sha256=wire.fingerprint(release),
        target=a.model,
        domain="alignment",
        task=spec["task"],
        task_version=release["protocol"],
        scorer_version=release["protocol"],
        claimant="local",
        batch_id="local",
        arm_id=arm,
        profile=release["profiles"][arm],
        card_sha256=wire.fingerprint(spec),
        prompt=prompt(a.model),
        prompt_sha256=spec["prompt_sha256"],
        attempts=wire.schedule(rid, None, a.retries),
        development_manifest=a.dev_sha256,
        owner_manifest=a.owner_sha256,
    )
    wire.verify(ticket, release, rid)
    key = wire.key_bytes(a.key_file)
    folder = wire.directory(a.exchange) / rid
    folder.mkdir(mode=0o700)
    wire.send(folder / "registration.json", "registration", ticket, key)
    print(rid)
