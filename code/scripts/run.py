"""Minimal running example for a multimodal fact-check."""

import json
from datetime import datetime
from pathlib import Path

from factcheck.fact_checker import FactChecker
from factcheck.common import Image


def make_run_dir(base: str = "out/fact-check") -> Path:
    """Creates a fresh output directory for this run. The name is derived from the
    start time and never reuses an existing directory, so earlier reports are kept."""
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    root = Path(base)
    run_dir = root / stamp
    index = 1
    while run_dir.exists():
        index += 1
        run_dir = root / f"{stamp}_{index}"
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


output_dir = make_run_dir()

fact_checker = FactChecker(llm="qwen3_vl_plus")
claim = ["The image",
         Image("in/example/sahara.webp"),
         "shows the Sahara in 2023 covered with snow!"]
report, meta = fact_checker.verify_claim(claim)

report.save_to(output_dir)

# Keep the run statistics next to the report so resource usage can be reviewed later.
with open(output_dir / "stats.json", "w", encoding="utf-8") as f:
    json.dump(meta.get("Statistics", {}), f, ensure_ascii=False, indent=2, default=str)

print(f"Report saved to: {output_dir}")
