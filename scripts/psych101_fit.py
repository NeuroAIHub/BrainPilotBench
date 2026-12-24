"""Expose the read-only Fit worker with one CLI-independent study deadline."""

from pathlib import Path
import math
import sys
import time

SESSION_SECONDS = 60 * 60
REMINDER_SECONDS = 10 * 60


def remaining(deadline):
    return max(0.0, deadline - time.monotonic())


def clock_line(seconds):
    minutes, seconds_part = divmod(int(seconds), 60)
    advice = (
        "Reserve time to save model.py and report.md."
        if seconds > REMINDER_SECONDS
        else "Save model.py and report.md with write_file now."
    )
    return f"[Session clock: {minutes}m {seconds_part:02d}s left, including final submission. {advice}]"


def timed_worker(worker, deadline, tool_limit):
    """Use time left at the end of a call, including on errors and timeouts."""
    if not math.isfinite(deadline):
        raise ValueError("Invalid study deadline")

    def invoke(index, code):
        budget = min(tool_limit, remaining(deadline))
        if budget <= 0:
            return "Session deadline reached. No Fit worker started.", True
        try:
            text, error = worker(index, code, timeout=budget)
        except (OSError, TypeError, ValueError) as exc:
            text, error = f"Fit worker failed ({type(exc).__name__}).", True
        # The archived v3 worker may prepend a stale call-start clock. Keep
        # its files byte-identical for historical verification and replays.
        if text.startswith("[Session clock at call start:"):
            text = text.partition("\n")[2]
        return clock_line(remaining(deadline)) + "\n" + text, error

    return invoke


def file_tools(root, deadline):
    from scripts.psych101_runtime.workspace import read_file, write_file

    def invoke(name, fields):
        if remaining(deadline) <= 0:
            return "Session deadline reached.", True
        try:
            keys = {"path", "content"} if name == "write_file" else {"path"}
            if not isinstance(fields, dict) or set(fields) != keys:
                raise ValueError("Expected " + ", ".join(sorted(keys)))
            if name == "write_file":
                result = write_file(root, **fields)
            else:
                result = read_file(root, **fields)
        except (OSError, SyntaxError, TypeError, ValueError, RecursionError) as exc:
            return clock_line(remaining(deadline)) + "\n" + str(exc).replace(str(root), "."), True
        return clock_line(remaining(deadline)) + "\n" + result, False

    return invoke


if __name__ == "__main__":
    runtime, index, audit, deadline = sys.argv[1:]
    from functools import partial

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.psych101_runtime import fit_mcp

    root = Path(audit).parent / "workspace"
    tool = partial(fit_mcp.worker, Path(runtime).resolve(strict=True), workspace_dir=root)
    fit_mcp.serve(
        int(index),
        audit,
        timed_worker(tool, float(deadline), fit_mcp.TIMEOUT),
        file_tools(root, float(deadline)),
    )
