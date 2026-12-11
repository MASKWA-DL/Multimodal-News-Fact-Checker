"""Minimal running example for a multimodal fact-check."""

import json

from factcheck.fact_checker import FactChecker
from factcheck.common import Image
from factcheck.utils.run_dir import make_run_dir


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
