"""Psych-101 execution tools. Import the same scorer as the Bench public and private CLIs."""

import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parents[2]
PUBLIC = BENCH / "tasks/psychology"
SHARED = PUBLIC / "_shared"
# The standalone task helpers also run directly inside staged workspaces.
sys.path.insert(0, str(SHARED))
