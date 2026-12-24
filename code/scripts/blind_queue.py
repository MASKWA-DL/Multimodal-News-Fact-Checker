"""Queue the formal panel behind an already started pilot. Run in code/."""
import argparse
from datetime import datetime
import getpass
import sys

from filelock import FileLock
from scripts.blind_batch import OUT, DATA, ROOT, cleanup, read, write, run, version, load_cases, stage_directory
from scripts.blind_report import summarize


def status(state, **fields):
    current = stage_directory("formal").parent
    current.mkdir(parents=True, exist_ok=True)
    write(current / "queue.json", dict(time=datetime.now().isoformat(timespec="seconds"),
                                   state=state, **fields))
    print(state, flush=True)


def queue(key):
    if (OUT / "PAUSE").exists():
        status("paused", reason="PAUSE")
        return
    pilot = OUT / "pilot"
    _, panel = load_cases(DATA / "inputs", "formal")
    manifest = read(pilot / "manifest.json")
    if set(panel["images"].values()).intersection(manifest["inputs"]["images"].values()):
        raise ValueError("Overlapping inputs")
    status("waiting_for_pilot", formal_inputs=len(panel["images"]))
    with FileLock(str(OUT / "batch.lock")):
        if not (pilot / "frozen.json").exists():
            status("paused", reason="Pilot incomplete. Inspect pilot/current.json and worker.log")
            return
        cleanup()
        if manifest["files"] != version() or load_cases(DATA / "inputs", "formal")[1] != panel:
            raise ValueError("Implementation or sample set changed")
        summary = summarize("pilot")
        c = summary["counts"]
        hosting = summary["hosting"]
        if (c["completed"] != 10 or c["judge_samples"] != 10 or not c["quality_samples"]
                or not c["searches"] or c["searches"] == c["failed_searches"]
                or hosting.get("uploading",0) != hosting.get("deleted",0)
                or hosting.get("error") or hosting.get("pending")
                or (summary["tools"].get("reverse_search") and not summary["lens"].get("matched"))):
            status("paused", reason="Review pilot/summary.json before proceeding")
            return
        if (OUT / "PAUSE").exists():
            status("paused", reason="PAUSE")
            return
        status("formal_running", formal_inputs=len(panel["images"]))
        run("formal",key)
        status("scoring")
        summarize("formal")
        status("completed",report="remaining/report.md")


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--temporary-public", action="store_true",required=True,
                        help="Allow temporary public uploads of selected images for reverse search")
    parser.parse_args()
    if not sys.stdin.isatty() or not (ROOT/"out/defame-200/pilot/manifest.json").exists():
        raise SystemExit("Start the pilot first, use an interactive terminal")
    with FileLock(str(OUT/"queue.lock"),timeout=0):
        secret=getpass.getpass("DeepSeek (hidden): ").strip()
        if not secret:
            raise SystemExit("Missing key")
        try:
            queue(secret)
        except BaseException as exc:
            status("paused",reason=type(exc).__name__)
            raise
