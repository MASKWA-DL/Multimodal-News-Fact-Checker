"""Creation of the per-run output directory."""
from datetime import datetime
from pathlib import Path

MAX_ATTEMPTS = 1000


def make_run_dir(base: str | Path = "out/fact-check", timestamp: str = None) -> Path:
    """Atomically creates a fresh directory for one run and returns its path.

    The name is derived from the start time. The directory is claimed with
    ``mkdir()`` (i.e. ``exist_ok=False``), so two processes racing for the same
    name can never end up sharing a directory: the loser gets ``FileExistsError``
    and retries with a numeric suffix appended. Pass ``timestamp`` explicitly to
    make the name deterministic (used by tests).
    """
    stamp = timestamp or datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    root = Path(base)
    root.mkdir(parents=True, exist_ok=True)

    for attempt in range(1, MAX_ATTEMPTS + 1):
        candidate = root / (stamp if attempt == 1 else f"{stamp}_{attempt}")
        try:
            candidate.mkdir()  # atomic: raises if another process got there first
            return candidate
        except FileExistsError:
            continue

    raise RuntimeError(f"Could not create a unique run directory under '{root}'")
