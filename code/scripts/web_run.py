"""Run one fact-check for the web frontend.

Same behaviour as scripts/run.py, but the image, claim text and output directory are
passed in by the web server instead of being hard-coded.
"""
import argparse
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

from factcheck.fact_checker import FactChecker
from factcheck.common import Image, logger
from factcheck.common.errors import InputError, ModelServiceError
from factcheck.common.events import emit
from factcheck.common.label import label_zh, run_status_zh
from factcheck.utils.publish import publish


def main() -> int:
    parser = argparse.ArgumentParser(description="Fact-check one item for the web UI.")
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--claim", required=True)
    parser.add_argument("--model", default="deepseek")
    args = parser.parse_args()

    output_dir = Path(args.run_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    logger.set_experiment_dir(output_dir)

    run_meta = {
        "run_id": output_dir.name,
        "sample": args.image,
        "claim_text": args.claim,
        "sample_id": None,
        "model": args.model,
        "temporary_host": bool(os.environ.get("FACTCHECK_TEMP_IMAGE_PATH")),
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

    save_run_meta()
    emit("system", "start", run_id=output_dir.name, claim=args.claim)

    status = "running"
    fact_checker = None
    try:
        claim = ["The image", Image(args.image), args.claim]
        fact_checker = FactChecker(llm=args.model)
        emit("system", "agent", name="FactChecker", detail="开始核验")
        report, meta = fact_checker.verify_claim(claim)

        staging = output_dir / "_staging"
        staging.mkdir(parents=True, exist_ok=True)
        report.save_to(staging)

        stats = meta.get("Statistics", {})
        report.save_result(staging, extra={
            "run_id": output_dir.name,
            "sample": args.image,
            "claim_text": args.claim,
            "model": args.model,
            "started_at": run_meta["started_at"],
            "stats": stats,
        })
        with open(staging / "stats.json", "w", encoding="utf-8") as f:
            json.dump(stats, f, ensure_ascii=False, indent=2, default=str)
        publish(staging, output_dir)

        run_meta.update({
            "sample_id": report.sample_id,
            "verdict": report.verdict.name if report.verdict else None,
            "verdict_zh": label_zh(report.verdict),
            "actions": [str(action) for action in report.get_all_actions()],
            "report": str(output_dir / "report.md"),
        })
        status = "completed"
    except InputError as e:
        status = "invalid_input"
        run_meta["error"] = str(e)
    except ModelServiceError as e:
        status = "failed"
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
        status = "failed"
        run_meta["error"] = f"{type(e).__name__}: {e}"
    finally:
        run_meta["tool_status"] = getattr(fact_checker, "last_tool_status", {})
        run_meta["status"] = status
        run_meta["finished_at"] = datetime.now().isoformat(timespec="seconds")
        if status != "completed":
            shutil.rmtree(output_dir / "_staging", ignore_errors=True)
            with open(output_dir / "run_record.json", "w", encoding="utf-8") as f:
                json.dump({
                    "run_id": run_meta["run_id"],
                    "run_status": status,
                    "run_status_zh": run_status_zh(status),
                    "tool_status": run_meta["tool_status"],
                    "error": run_meta["error"],
                    "started_at": run_meta["started_at"],
                    "finished_at": run_meta["finished_at"],
                    "sample": run_meta["sample"],
                    "verdict": None,
                }, f, ensure_ascii=False, indent=2, default=str)
        emit("system", "end", status=status, error=run_meta["error"],
             verdict=run_meta["verdict"])
        # The event stream treats terminal metadata as the publication barrier.
        save_run_meta()

    if status != "completed":
        print(f"{status}: {run_meta['error']}", file=sys.stderr)
        return 1
    print(f"Report saved to: {output_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
