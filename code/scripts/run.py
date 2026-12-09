"""Minimal running example for a multimodal fact-check."""

from datetime import datetime

from factcheck.fact_checker import FactChecker
from factcheck.common import Image


fact_checker = FactChecker(llm="qwen3_vl_plus")
claim = ["The image",
         Image("in/example/sahara.webp"),
         "shows the Sahara in 2023 covered with snow!"]
report, _ = fact_checker.verify_claim(claim)

# Each run writes into its own timestamped folder so earlier results are kept.
run_id = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
output_dir = f"out/fact-check/{run_id}"
report.save_to(output_dir)
print(f"Report saved to: {output_dir}")
