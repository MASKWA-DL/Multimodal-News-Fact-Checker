"""Minimal running example for a multimodal fact-check."""

import json
import os
import sys
from datetime import datetime

from factcheck.fact_checker import FactChecker
from factcheck.common import Image, logger
from factcheck.common.errors import InputError
from factcheck.utils.run_dir import make_run_dir


# Overridable so the error handling can be exercised with an invalid sample.
SAMPLE = os.environ.get("FACTCHECK_SAMPLE", "in/example/sahara.webp")
MODEL = "qwen3_vl_plus"
CLAIM_TEXT = "shows the Sahara in 2023 covered with snow!"

output_dir = make_run_dir()
# Route the run's own log files (log.txt / model_communication.txt) into this run.
logger.set_experiment_dir(output_dir)

run_meta = {
    "run_id": output_dir.name,
    "sample": SAMPLE,
    "sample_id": None,
    "model": MODEL,
    "started_at": datetime.now().isoformat(timespec="seconds"),
    "finished_at": None,
    "status": "running",
    "error": None,
    "verdict": None,
    "actions": [],
    "report": None,
}


def save_run_meta():
    with open(output_dir / "run_meta.json", "w", encoding="utf-8") as f:
        json.dump(run_meta, f, ensure_ascii=False, indent=2, default=str)


# Register the run before doing anything, so an interrupted run still leaves a record.
save_run_meta()

status = "running"
try:
    # Built inside the try block: an unreadable image fails here, and that failure
    # must still be recorded instead of ending the process silently.
    claim = ["The image", Image(SAMPLE), CLAIM_TEXT]

    fact_checker = FactChecker(llm=MODEL)
    report, meta = fact_checker.verify_claim(claim)

    report.save_to(output_dir)

    stats = meta.get("Statistics", {})
    report.save_result(output_dir, extra={
        "run_id": output_dir.name,
        "sample": SAMPLE,
        "model": MODEL,
        "started_at": run_meta["started_at"],
        "stats": stats,
    })

    with open(output_dir / "stats.json", "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2, default=str)

    run_meta.update({
        "sample_id": report.sample_id,
        "verdict": report.verdict.name if report.verdict else None,
        "actions": [str(action) for action in report.get_all_actions()],
        "report": str(output_dir / "report.md"),
    })
    # Only reached when report, result and statistics were all written.
    status = "completed"
except InputError as e:
    # Invalid input: a clear error, no fact-check result.
    status = "invalid_input"
    run_meta["error"] = str(e)
except KeyboardInterrupt:
    status = "interrupted"
    run_meta["error"] = "interrupted before the fact-check finished (KeyboardInterrupt)"
    raise
except SystemExit as e:
    status = "exited"
    run_meta["error"] = f"exited early with code {getattr(e, 'code', None)}"
    raise
except Exception as e:
    # Tool, verification or saving failures are not input errors.
    status = "failed"
    run_meta["error"] = f"{type(e).__name__}: {e}"
finally:
    run_meta["status"] = status
    run_meta["finished_at"] = datetime.now().isoformat(timespec="seconds")
    save_run_meta()

if status != "completed":
    print(f"{status}: {run_meta['error']}", file=sys.stderr)
    print(f"Run record saved to: {output_dir}")
    sys.exit(1)

print(f"Report saved to: {output_dir}")
