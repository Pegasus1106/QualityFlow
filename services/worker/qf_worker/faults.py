"""Named crash points for the resilience suite (doc 05 §3).

Set QF_CRASH_POINT=<name> to make the process exit abruptly (os._exit, no cleanup) the first
time execution reaches that point. Disabled unless QF_ENV is local, test, or demo.
"""

from __future__ import annotations

import os
import sys

from qf_core.settings import get_settings

POINTS = {
    "relay_after_publish_before_mark",  # F03
    "scorer_before_result_commit",  # F05
    "scorer_after_commit_before_offset",  # F06
    "train_after_fit_before_publish",  # F14
}


def crash_point(name: str) -> None:
    if name not in POINTS:
        raise ValueError(f"unknown crash point {name}")
    if os.environ.get("QF_CRASH_POINT") != name:
        return
    if get_settings().env not in ("local", "test", "demo"):
        return
    sys.stderr.write(f"QF_CRASH_POINT reached: {name}; exiting without cleanup\n")
    sys.stderr.flush()
    os._exit(137)
