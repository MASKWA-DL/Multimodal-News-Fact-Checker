"""Local web frontend for the fact-check project.

Start with:
    cd code
    venv\\Scripts\\python.exe -m webapp.server

Uses only the standard library. Serves the single-page UI, accepts a claim + image,
runs the existing pipeline in a subprocess, and streams progress events/log lines over
Server-Sent Events.
"""
import base64
import json
import mimetypes
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

CODE_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"
RUNS_DIR = CODE_ROOT / "out" / "fact-check"
INPUT_DIR = CODE_ROOT / "in" / "web"
MODEL = "deepseek"

sys.path.insert(0, str(CODE_ROOT))

_lock = threading.Lock()
_active_run = {"run_id": None}


def _terminal(status: str) -> bool:
    return status in ("completed", "invalid_input", "failed", "interrupted", "exited")


def _read_json(path: Path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _result_meta(run_dir: Path):
    meta = _read_json(run_dir / "run_meta.json") or {}
    # Older workers swallowed API errors. Keep the original audit files intact.
    if meta.get("status") == "failed" and str(meta.get("error")).startswith("VerdictParseError"):
        log = run_dir / "log.txt"
        if log.exists():
            with log.open(encoding="utf-8", errors="replace") as stream:
                if any("Error code: 400" in line and "overdue-payment" in line for line in stream):
                    meta["diagnosis"] = ("阿里云百炼拒绝模型调用（HTTP 400），错误指向账号欠费。"
                                         "请检查费用中心，恢复模型服务后重新核验。")
    return meta


def _upload_name(image_name: str, data: bytes) -> str:
    # Some browsers save a dragged sample as download.webp. Reverse lookup
    # needs its published filename. Only restore exact bundled copies.
    for sample in (CODE_ROOT / "in" / "example").glob("*"):
        if sample.is_file() and sample.stat().st_size == len(data) and sample.read_bytes() == data:
            return sample.name
    return Path(image_name).name


def _start_run(claim: str, image_name: str, image_b64: str, temporary_host: bool = False) -> dict:
    from factcheck.utils.run_dir import make_run_dir

    with _lock:
        if _active_run["run_id"] is not None:
            return {"error": "busy", "active": _active_run["run_id"]}

        if temporary_host:
            from factcheck.temporary_host import HostingError, release_target
            try:
                target = release_target()
            except HostingError as exc:
                return {"error": str(exc)}

        run_dir = make_run_dir(base=RUNS_DIR)
        run_id = run_dir.name
        input_dir = INPUT_DIR / run_id
        input_dir.mkdir(parents=True, exist_ok=True)
        data = base64.b64decode(image_b64)
        image_path = input_dir / _upload_name(image_name, data)
        image_path.write_bytes(data)

        env = dict(os.environ)
        # A server's CLI environment never opts a browser submission into publication.
        env.pop("FACTCHECK_TEMP_IMAGE_PATH", None)
        if temporary_host:
            env["FACTCHECK_GITHUB_IMAGE_REPO"] = target.repo
            env["FACTCHECK_TEMP_IMAGE_PATH"] = str(image_path.resolve())
        env["FACTCHECK_EVENT_LOG"] = str(run_dir / "events.jsonl")
        env["PYTHONUTF8"] = "1"

        proc = subprocess.Popen(
            [sys.executable, "-u", "-m", "scripts.web_run",
             "--run-dir", str(run_dir),
             "--image", str(image_path),
             "--claim", claim,
             "--model", MODEL],
            cwd=str(CODE_ROOT), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        _active_run["run_id"] = run_id
        _active_run["proc"] = proc

        def _watch():
            proc.wait()
            with _lock:
                meta = _read_json(run_dir / "run_meta.json") or {}
                if not _terminal(meta.get("status")):
                    meta.update(run_id=run_id, claim_text=claim, status="failed",
                                error=f"核验进程意外退出（退出码 {proc.returncode}），未生成结论。")
                    (run_dir / "run_meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
                if _active_run.get("run_id") == run_id:
                    _active_run["run_id"] = None
                    _active_run.pop("proc", None)

        threading.Thread(target=_watch, daemon=True).start()
        return {"run_id": run_id}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quieter console
        return

    # ------------------------------------------------------------------ helpers

    def _send_json(self, payload: dict, status: int = 200):
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, ctype: str = None):
        if not path.is_file():
            self._send_json({"error": "not found"}, 404)
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype or mimetypes.guess_type(str(path))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _path(self):
        parsed = urlparse(self.path)
        return parsed.path, parse_qs(parsed.query)

    # -------------------------------------------------------------------- GET

    def do_GET(self):
        path, query = self._path()

        if path in ("/", "/index.html"):
            self._send_file(STATIC_DIR / "index.html", "text/html; charset=utf-8")
            return

        if path == "/api/runs":
            runs = []
            if RUNS_DIR.is_dir():
                for d in sorted(RUNS_DIR.iterdir(), reverse=True):
                    if not d.is_dir() or not d.name[:4].isdigit():
                        continue
                    meta = _read_json(d / "run_meta.json") or {}
                    runs.append({
                        "run_id": d.name,
                        "status": meta.get("status"),
                        "verdict": meta.get("verdict"),
                        "claim_text": meta.get("claim_text"),
                        "started_at": meta.get("started_at"),
                        "finished_at": meta.get("finished_at"),
                        "has_events": (d / "events.jsonl").is_file(),
                    })
            self._send_json({"runs": runs[:30], "active": _active_run["run_id"]})
            return

        if path.startswith("/api/run/"):
            parts = path.strip("/").split("/")
            # /api/run/<id>/<what>
            if len(parts) >= 4:
                run_id, what = parts[2], parts[3]
                run_dir = RUNS_DIR / run_id
                if what == "events":
                    self._stream_events(run_dir)
                    return
                if what == "status":
                    self._send_json(_read_json(run_dir / "run_meta.json") or {"status": "unknown"})
                    return
                if what == "result":
                    self._send_json({
                        "meta": _result_meta(run_dir),
                        "result": _read_json(run_dir / "result.json"),
                        "report_md": (run_dir / "report.md").read_text(encoding="utf-8")
                        if (run_dir / "report.md").exists() else None,
                    })
                    return
                if what == "file":
                    name = (query.get("name") or [""])[0]
                    target = (run_dir / Path(name).name)
                    self._send_file(target)
                    return
            self._send_json({"error": "bad request"}, 400)
            return

        self._send_json({"error": "not found"}, 404)

    # ------------------------------------------------------------------- POST

    def do_POST(self):
        path, _ = self._path()
        if path != "/api/run":
            self._send_json({"error": "not found"}, 404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._send_json({"error": "invalid json"}, 400)
            return

        claim = (payload.get("claim") or "").strip()
        image_name = payload.get("image_name") or "image.jpg"
        image_b64 = payload.get("image_base64") or ""
        if not claim:
            self._send_json({"error": "请填写待核验的主张文本"}, 400)
            return
        if "," in image_b64:
            image_b64 = image_b64.split(",", 1)[1]
        if not image_b64:
            self._send_json({"error": "请上传一张图片"}, 400)
            return
        try:
            temporary_host = payload.get("temporary_host") is True
            if temporary_host:
                origin = self.headers.get("Origin")
                if (self.headers.get_content_type() != "application/json" or
                        (origin and origin != "http://" + self.headers.get("Host", ""))):
                    self._send_json({"error": "请在本机工作台确认临时公开配图"}, 403)
                    return
            self._send_json(_start_run(claim, image_name, image_b64, temporary_host))
        except Exception as e:
            self._send_json({"error": f"启动失败：{e}"}, 500)

    # -------------------------------------------------------------------- SSE

    def _stream_events(self, run_dir: Path):
        events_path = run_dir / "events.jsonl"
        log_path = run_dir / "log.txt"
        meta_path = run_dir / "run_meta.json"

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        event_offset = 0
        log_offset = 0
        last_status = None
        try:
            while True:
                # Read status first so a terminal status always drains the last event.
                meta = _read_json(meta_path) or {}
                if events_path.exists():
                    with open(events_path, "rb") as f:
                        f.seek(event_offset)
                        for line in f:
                            if not line.endswith(b"\n"):
                                break  # A large JSON line may still be in flight.
                            event_offset += len(line)
                            if line.strip():
                                self._sse({"kind": "event", "data": json.loads(line)})

                if log_path.exists():
                    with open(log_path, "rb") as f:
                        f.seek(log_offset)
                        chunk = f.read()
                        log_offset = f.tell()
                    for line in chunk.decode("utf-8", "replace").splitlines():
                        if line.strip():
                            self._sse({"kind": "log", "line": line})

                status = meta.get("status")
                if status and status != last_status:
                    last_status = status
                    self._sse({"kind": "status", "status": status,
                               "verdict": meta.get("verdict"), "error": meta.get("error")})
                    if _terminal(status):
                        break

                if not run_dir.exists():
                    break
                time.sleep(0.12)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

        try:
            self._sse({"kind": "done"})
            self.wfile.flush()
        except OSError:
            pass

    def _sse(self, payload: dict):
        data = json.dumps(payload, ensure_ascii=False, default=str)
        self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
        self.wfile.flush()


def main():
    from factcheck.temporary_host import cleanup_pending
    cleanup_pending()
    port = int(os.environ.get("FACTCHECK_WEB_PORT", "8765"))
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"Fact-check web UI: http://127.0.0.1:{port}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
