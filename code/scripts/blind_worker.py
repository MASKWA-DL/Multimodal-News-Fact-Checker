"""Run one isolated sample through the same entry point as the web application."""
import json
import os
import sys
from pathlib import Path


def main():
    import config.globals as config

    directory = Path(sys.argv[1]).resolve()
    # The parent uses an anonymous pipe, never a command line containing the key.
    payload = json.load(sys.stdin)
    config.api_keys["deepseek_api_key"] = payload.pop("key")
    config.temp_dir = directory / "cache"
    config.temp_dir.mkdir(exist_ok=True)
    image = Path(payload["image"]).resolve(strict=True)
    os.environ["FACTCHECK_TEMP_IMAGE_PATH"] = str(image)
    os.environ["FACTCHECK_EVENT_LOG"] = str(directory / "events.jsonl")
    from scripts.web_run import main as verify

    sys.argv = ["web_run", "--run-dir", str(directory), "--image", str(image),
                "--claim=" + payload["claim"], "--model", "deepseek"]
    return verify()


if __name__ == "__main__":
    sys.exit(main())
