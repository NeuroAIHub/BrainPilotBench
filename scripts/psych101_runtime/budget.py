"""Active wall time per Psych-101 run, independent of scheduling and pair waits."""

from contextlib import contextmanager
import fcntl
import math
import signal
import time

from scripts.psych101_fit import SESSION_SECONDS
from .protocol import enc, loads, need, read, sha

FIT_SECONDS = 75 * 60
EVALUATION_SECONDS = 60 * 60
TOTAL_SECONDS = 180 * 60


def limits():
    return dict(
        research_seconds=SESSION_SECONDS,
        fit_seconds=FIT_SECONDS,
        evaluation_seconds=EVALUATION_SECONDS,
        total_active_seconds=TOTAL_SECONDS,
        cumulative_token_limit=None,
    )


def duration(value):
    need(type(value) in (int, float) and math.isfinite(value) and value >= 0, "Invalid stage duration")
    return value


class Stage:
    """All seeds in a stage share one deadline. Only durations cross process boundaries."""

    def __init__(self, name, limit, previous, spent=0):
        self.name = name
        self.spent = duration(spent)
        self.started = time.monotonic()
        self.deadline = self.started + min(limit, TOTAL_SECONDS - duration(previous)) - self.spent
        self.remaining()

    def remaining(self):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError(f"Psych-101 {self.name} or total active time limit reached")
        return left

    def elapsed(self):
        return self.spent + (time.monotonic() - self.started)

    @contextmanager
    def enforce(self):
        """One alarm in the controller's main thread, including validation and blocking I/O."""

        def expired(*_):
            raise TimeoutError(f"Psych-101 {self.name} or total active time limit reached")

        previous = signal.signal(signal.SIGALRM, expired)
        try:
            signal.setitimer(signal.ITIMER_REAL, self.remaining())
            yield
            self.remaining()
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)

    @contextmanager
    def score_deadline(self, seconds):
        """A shorter per-worker timeout must never extend or cancel the stage alarm."""
        if self.remaining() <= seconds:
            yield self.deadline
            return

        def expired(*_):
            raise TimeoutError("scoring timeout")

        previous = signal.signal(signal.SIGALRM, expired)
        try:
            deadline = time.monotonic() + seconds
            signal.setitimer(signal.ITIMER_REAL, min(seconds, self.remaining()))
            yield min(deadline, self.deadline)
        finally:
            signal.signal(signal.SIGALRM, previous)
            signal.setitimer(signal.ITIMER_REAL, max(0, self.deadline - time.monotonic()))


def research_seconds(folder):
    seconds = duration(read(folder / "elapsed.json")["seconds"])
    if seconds > SESSION_SECONDS:
        raise TimeoutError("Psych-101 research time limit exceeded")
    return seconds


def record_fit(folder, manifest, research, stage):
    """Keep the existing registry manifest schema and bind the clock to its exact bytes."""
    record = dict(
        manifest=sha(enc(manifest)),
        research_seconds=research,
        fit_seconds=stage.elapsed(),
        evaluation_seconds=0,
        status="frozen",
    )
    with (folder / "active-time.json").open("xb") as file:
        file.write(enc(record))
    stage.remaining()


@contextmanager
def evaluation_clock(folder):
    """Charge each evaluation invocation, including failed attempts, at most once."""
    # An interrupted write or a hard crash must not grant a fresh evaluation budget.
    with (folder / "active-time.json").open("r+b") as file:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        record = loads(file.read())
        need(record["status"] in ("frozen", "stopped", "scored"), "Review interrupted evaluation")
        need(
            record["manifest"] == sha((folder / "frozen-manifest.json").read_bytes())
            and duration(record["research_seconds"]) == research_seconds(folder)
            and duration(record["fit_seconds"]) <= FIT_SECONDS,
            "Invalid frozen timing record",
        )
        previous = record["research_seconds"] + record["fit_seconds"]
        stage = Stage("evaluation", EVALUATION_SECONDS, previous, record["evaluation_seconds"])

        def save(status):
            record.update(status=status, evaluation_seconds=stage.elapsed())
            file.seek(0)
            file.write(enc(record))
            file.truncate()
            file.flush()

        save("evaluating")
        try:
            with stage.enforce():
                yield stage
        except BaseException:
            save("stopped")
            raise
        else:
            save("scored")
