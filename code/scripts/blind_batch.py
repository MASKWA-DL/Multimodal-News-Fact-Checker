"""Process only the pending inputs of a locked test set, never its labels or predictions.

From code/: python -m scripts.blind_batch formal --check-only
Online runs require --temporary-public. Keep legacy pilot runs and the pause lock separate.
"""
import argparse
import csv
import getpass
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from datetime import datetime

import requests
from filelock import FileLock
from PIL import Image
from factcheck.temporary_host import JOURNAL, TAG, HostingError, cleanup_pending, release_target

# Prior experiment drivers import this name from this module. The offline
# inspection command must work even without a local API configuration file.
if __name__ != "__main__" or "--check-only" not in sys.argv:
    from config.globals import api_keys

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out/defame-200"
DATA = ROOT.parent / "验证样本/当前实验/test"
LABELS = {"MISCAPTIONED", "SUPPORTED", "REFUTED", "NEI"}


def stage_directory(stage):
    if stage == "pilot":
        return OUT / "pilot"
    if stage == "formal":
        return OUT.parent / "test-200/remaining"
    raise ValueError("Unknown stage: " + stage)


def sample_ids(stage):
    if stage == "pilot":
        return [f"P{i:03}" for i in range(1, 11)]
    if stage == "formal":
        return [f"N{i:03}" for i in range(51, 201)]
    raise ValueError("Unknown stage: " + stage)


def write(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2),
                   encoding="utf8")
    tmp.replace(path)


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_jsonl(path):
    # str.splitlines() also splits U+2028 and U+0085 inside quoted page excerpts.
    with path.open(encoding="utf8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def load_cases(inputs, stage):
    ids = sample_ids(stage)
    file = inputs / ("remaining.jsonl" if stage == "formal" else "cases.jsonl")
    cases = read_jsonl(file)
    if len(cases) != len(ids):
        raise ValueError("Wrong sample count")
    panel_digest = digest(file)
    fixed = {}
    if stage == "formal":
        # Only compare checksums; no predictions or reference records enter the worker.
        manifest = read(inputs.parents[1] / "manifest.json")
        fixed = manifest["fixed_files"]
        if (manifest["version"] != "project-100-200-v2" or
                panel_digest != fixed["test/inputs/remaining.jsonl"]):
            raise ValueError("Unexpected pending panel")
    images = {}
    for sid, item in zip(ids, cases):
        image = (inputs / item["image"]).resolve(strict=True)
        if (set(item) != {"id", "claim", "image"} or item["id"] != sid or not item["claim"].strip()
                or image.parent != (inputs / "images").resolve() or image.stem != sid):
            raise ValueError(sid)
        with Image.open(image) as im:
            im.load()
        images[sid] = digest(image)
        if stage == "formal" and images[sid] != fixed["test/inputs/" + item["image"]]:
            raise ValueError("Unexpected image " + sid)
    if len(set(images.values())) != len(ids) or len(set(c["claim"] for c in cases)) != len(ids):
        raise ValueError("Repeated sample")
    return cases, {"cases": panel_digest, "images": images}


def version():
    files = [Path("config/available_models.csv"), Path("config/globals.py"),
             Path("config/image_host.yaml"), Path("scripts/web_run.py"), Path("scripts/blind_worker.py")]
    files += sorted(p for p in Path("factcheck").rglob("*")
                    if p.is_file() and p.suffix in {".py", ".txt", ".md", ".jinja", ".yaml"})
    return {str(p): digest(p) for p in files}


def balances(key):
    ds = requests.get("https://api.deepseek.com/user/balance",
                      headers={"Authorization": "Bearer " + key}, timeout=20, allow_redirects=False)
    ds.raise_for_status()
    if not ds.json().get("is_available"):
        raise RuntimeError("DeepSeek unavailable")
    s = requests.get("https://google.serper.dev/account", headers={"X-API-KEY": api_keys["serper_api_key"]},
                     timeout=20, allow_redirects=False)
    s.raise_for_status()
    credits = int(s.json()["balance"])
    if credits <= 0:
        raise RuntimeError("No Serper credits")
    return {"time": datetime.now().isoformat(), "serper": credits,
            "deepseek": {r["currency"]: r["total_balance"] for r in ds.json().get("balance_infos", [])}}


def cleanup():
    cleanup_pending()
    if any(JOURNAL.glob("*.pending")):
        raise RuntimeError("Pending Release attachment")


def run_worker(folder, item, inputs, key):
    folder.mkdir(parents=True)
    started = time.time()
    write(folder / "attempt.json", {"id": item["id"], "started": started})
    payload = dict(claim=item["claim"], image=str(inputs / item["image"]), key=key)
    with (folder / "worker.log").open("xb") as log:
        result = subprocess.run([sys.executable, "-X", "utf8", "-u", "-m", "scripts.blind_worker", str(folder)],
                                input=json.dumps(payload).encode(), stdout=log, stderr=subprocess.STDOUT,
                                env={**os.environ, "PYTHONUTF8": "1", "PYTHONHASHSEED": "42"})
    write(folder / "exit.json", dict(code=result.returncode, finished=time.time()))


def record(folder):
    meta = folder / "run_meta.json"
    if not meta.exists():
        return None
    try:
        info = read(meta)
    except json.JSONDecodeError:
        return None
    status = info.get("status")
    if status not in {"completed", "failed", "invalid_input", "interrupted", "exited"}:
        return None
    if status == "completed" and (info.get("verdict") not in LABELS or
                                  not all((folder / p).is_file() for p in ("report.md", "stats.json", "events.jsonl"))):
        raise RuntimeError("Incomplete publication " + folder.name)
    finished = read(folder / "exit.json")["finished"] if (folder / "exit.json").exists() else meta.stat().st_mtime
    start = read(folder / "attempt.json")
    return dict(id=start["id"], status=status, verdict=info["verdict"] if status == "completed" else "",
                run_id=folder.name, seconds=round(finished-start["started"], 2))


def checkpoint(out, rows):
    text = io.StringIO()
    writer = csv.DictWriter(text, fieldnames=["id", "status", "verdict", "run_id", "seconds"], lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    write(out / "predictions.csv", text.getvalue())
    write(out / "progress.json", dict(processed=len(rows), completed=sum(r["status"]=="completed" for r in rows),
                                      last=rows[-1] if rows else None))


def run(stage, key):
    out = stage_directory(stage)
    if (OUT / "PAUSE").exists():
        raise SystemExit("Paused before any external request")
    out.mkdir(exist_ok=True, parents=True)
    inputs = (out if stage == "pilot" else DATA) / "inputs"
    cases, panel = load_cases(inputs, stage)
    files = version()
    config = dict(git=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                  files=files, inputs=panel, max_iterations=5, model="deepseek-flash", hash_seed=42,
                  tools=["web_search", "image_search", "reverse_search"], cache="per attempt",
                  temporary_release=f"{release_target().repo}/{TAG}", python=sys.version)
    manifest = out / "manifest.json"
    if manifest.exists() and read(manifest) != config:
        raise RuntimeError("Inputs or implementation changed, refusing to mix runs")
    if not manifest.exists():
        write(manifest, config)
    if (out / "frozen.json").exists():
        if digest(out / "predictions.csv") != read(out / "frozen.json")["sha256"]:
            raise RuntimeError("Frozen predictions changed")
        print(stage, "already frozen")
        return
    cleanup()
    balance = balances(key)
    write(out / ("start-" + str(time.time_ns()) + ".json"), balance)
    print(stage, "ready", len(cases), "samples")
    rows = []
    for item in cases:
        sid = item["id"]
        prior = sorted((out / "runs").glob(sid + "-*"))
        row = next((r for f in prior if (r := record(f)) and r["status"] == "completed"), None)
        resumed = row is not None
        if not resumed:
            if (OUT / "PAUSE").exists():
                raise SystemExit("Paused between samples")
            if version() != files or digest(inputs / item["image"]) != panel["images"][sid]:
                raise RuntimeError("Version drift")
            cleanup()
            folder = out / "runs" / f"{sid}-{len(prior)+1:03}"
            print(datetime.now().isoformat(timespec="seconds"), stage, folder.name, "started")
            write(out / "current.json", {"run_id": folder.name, "state": "running"})
            run_worker(folder, item, inputs, key)
            row = record(folder)
            cleanup()
            if not row:
                raise RuntimeError("Worker aborted; inspect " + folder.name)
        rows.append(row)
        checkpoint(out, rows)
        write(out / "current.json", {"run_id": row["run_id"], "state": row["status"]})
        print(sid, row["status"], row["seconds"], "s")
        if row["status"] != "completed":
            raise RuntimeError("Paused on failure, check " + row["run_id"])
        events = read_jsonl(out / "runs" / row["run_id"] / "events.jsonl")
        searches = [e for e in events if e["agent"] == "tool" and e["event"] == "search"]
        if not resumed and any(e.get("event") == "hosting" and e.get("stage") in ("pending", "error") for e in events):
            raise RuntimeError("Check image hosting before continuing")
        if not resumed and searches and all(e.get("failed") or e.get("skipped") for e in searches):
            raise RuntimeError("All searches failed or skipped; review before continuing")
        if len(rows) % 10 == 0 and not (out / f"balance-{len(rows):03}.json").exists():
            write(out / f"balance-{len(rows):03}.json", balances(key))
    write(out / "frozen.json", dict(sha256=digest(out / "predictions.csv"), count=len(rows),
                                     timestamp=datetime.now().isoformat()))
    print(stage, "frozen",len(rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["pilot", "formal"])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--temporary-public", action="store_true",
                      help="Allow temporary publication of the requested input image for Lens")
    mode.add_argument("--check-only", action="store_true", help="Validate inputs offline and exit")
    args = parser.parse_args()
    if args.check_only:
        folder = stage_directory(args.stage) if args.stage == "pilot" else DATA
        items, _ = load_cases(folder / "inputs", args.stage)
        print("Input list and image checksums verified.")
        raise SystemExit(0)
    if Path.cwd() != ROOT or not sys.stdin.isatty():
        raise SystemExit("Check working directory and interactive terminal")
    try:
        os.environ["FACTCHECK_GITHUB_IMAGE_REPO"] = release_target().repo
    except HostingError as exc:
        raise SystemExit(str(exc)) from None
    OUT.mkdir(parents=True, exist_ok=True)
    with FileLock(str(OUT / "batch.lock"), timeout=0):
        secret = getpass.getpass("DeepSeek (hidden): ").strip()
        if not secret:
            raise SystemExit("No key")
        run(args.stage, secret)
