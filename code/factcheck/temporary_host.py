"""Short-lived Release assets for Lens. Only locally journaled uploads are removed."""
import os
import re
import time
import uuid
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path

import requests
import yaml
from filelock import FileLock, Timeout
from PIL import Image

REPO = "MASKWA-DL/factcheck-images"
TAG = "lens-temporary"
API = f"https://api.github.com/repos/{REPO}/releases"
UPLOAD = f"https://uploads.github.com/repos/{REPO}/releases"
DOWNLOAD = f"https://github.com/{REPO}/releases/download/{TAG}/"
JOURNAL = Path(__file__).resolve().parents[1] / "out/temp/github-images"
NAME = re.compile(r"lens-[0-9a-f]{32}\.png")


class HostingError(RuntimeError):
    """Safe to show in the UI, without credentials or signed download URLs."""


def github_token():
    token = os.environ.get("FACTCHECK_GITHUB_IMAGE_TOKEN", "").strip()
    if not token:
        try:
            config = yaml.safe_load(Path("config/api_keys.yaml").read_text("utf-8")) or {}
            token = str(config.get("github_image_token") or "").strip()
        except (OSError, yaml.YAMLError, AttributeError):
            return ""
    return token


def _request(method, url, token, *, expected=(200,), **kwargs):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    if "data" in kwargs:
        headers["Content-Type"] = "image/png"
    try:
        response = requests.request(method, url, headers=headers, allow_redirects=False,
                                    timeout=(8, 45), **kwargs)
        if response.status_code not in expected:
            raise HostingError(f"GitHub 返回 HTTP {response.status_code}，请检查图片仓库权限和网络")
        if response.status_code in (204, 404):
            return None
        return response.json()
    except (requests.RequestException, ValueError):
        raise HostingError("GitHub 请求失败或响应无效，请检查网络") from None


def _release(token, create=False):
    data = _request("GET", f"{API}/tags/{TAG}", token, expected=(200, 404))
    if data is None and create:
        data = _request("POST", API, token, expected=(201,), json={
            "tag_name": TAG, "name": "Lens 临时反搜图片", "prerelease": True,
            "make_latest": "false", "body": "临时附件供反向图片检索使用，请勿在此存放其他文件。",
        })
    if (not isinstance(data, dict) or data.get("tag_name") != TAG or not _valid_id(data.get("id"))
            or data.get("draft") or not data.get("prerelease")):
        raise HostingError("找不到指定的临时 Release，请检查仓库和权限")
    return data["id"]


def _valid_id(value):
    return type(value) is int and value > 0


def _remove(token, asset_id, marker):
    _request("DELETE", f"{API}/assets/{asset_id}", token, expected=(204,))
    marker.unlink(missing_ok=True)


def _recover(token, folder):
    # Names are persisted BEFORE upload, including when GitHub accepted a POST
    # but the client never received its response. Never sweep other attachments.
    pending = {p.stem: p for p in folder.glob("*.pending") if NAME.fullmatch(p.stem)}
    if not pending:
        return
    if not token:
        raise HostingError("上次临时附件待清理，请配置 github_image_token")
    release_id = _release(token)
    page = 1
    found = {}
    while True:
        assets = _request("GET", f"{API}/{release_id}/assets", token,
                          params={"per_page": 100, "page": page})
        if not isinstance(assets, list):
            raise HostingError("无法核对 GitHub 临时附件")
        for asset in assets:
            if isinstance(asset, dict) and asset.get("name") in pending and _valid_id(asset.get("id")):
                found[asset["name"]] = asset["id"]
        if len(assets) < 100 or len(found) == len(pending):
            break
        page += 1
    for name, marker in pending.items():
        if name in found:
            _remove(token, found[name], marker)
        elif time.time() - marker.stat().st_mtime > 900:
            # A timed-out POST may still be completing. Keep recent markers.
            marker.unlink(missing_ok=True)


def cleanup_pending():
    """Called on local server startup and when constructing the Lens tool."""
    if not JOURNAL.exists() or not any(JOURNAL.glob("*.pending")):
        return
    try:
        with FileLock(str(JOURNAL / "host.lock"), timeout=0):
            _recover(github_token(), JOURNAL)
    except Timeout:
        return  # An active search owns the lock and is responsible for its asset.
    except (HostingError, OSError) as exc:
        print("临时图片清理未完成，请检查图片仓库的 lens-temporary 附件。", type(exc).__name__)


def _public_copy(url, content):
    # Download anonymously, never forward the GitHub token to the CDN or Lens.
    for attempt in range(3):
        try:
            response = requests.get(url, timeout=(8, 30))
            if response.status_code == 200 and response.content == content:
                return
        except requests.RequestException:
            pass
        if attempt < 2:
            time.sleep(attempt + 1)
    raise HostingError("临时附件无法公开读取或与上传内容不一致，已停止反搜")


@contextmanager
def temporary_url(image, notify):
    """Yield a validated URL only for the duration of the Lens request and retry."""
    token = github_token()
    if not token:
        raise HostingError("未配置 github_image_token，无法临时托管图片")
    JOURNAL.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(str(JOURNAL / "host.lock"), timeout=0):
            _recover(token, JOURNAL)
            # Copy only decoded pixels. Do not publish the source filename or EXIF.
            buffer = BytesIO()
            with Image.new("RGB", image.image.size) as pixels:
                pixels.paste(image.image)
                pixels.save(buffer, format="PNG")
            content = buffer.getvalue()
            release_id = _release(token, create=True)
            name = f"lens-{uuid.uuid4().hex}.png"
            marker = JOURNAL / (name + ".pending")
            marker.touch(exist_ok=False)
            asset_id = None
            try:
                notify("uploading", "正在临时上传配图到公开的 GitHub Release")
                asset = _request("POST", f"{UPLOAD}/{release_id}/assets", token,
                                 expected=(201,), params={"name": name}, data=content)
                if not isinstance(asset, dict) or asset.get("name") != name or not _valid_id(asset.get("id")):
                    raise HostingError("无法确认 GitHub 临时附件编号")
                asset_id = asset["id"]
                url = DOWNLOAD + name
                _public_copy(url, content)
                notify("ready", "已核对公开附件，正在反向搜图")
                yield url
            finally:
                try:
                    if asset_id is not None:
                        _remove(token, asset_id, marker)
                    else:
                        _recover(token, JOURNAL)
                except (HostingError, OSError):
                    pass  # Preserve the original error or result, and retry on startup.
                if marker.exists():
                    notify("pending", "临时附件可能仍公开，下次启动将重试清理，请检查图片仓库")
                elif asset_id is not None:
                    notify("deleted", "已删除 GitHub 临时附件")
    except Timeout:
        raise HostingError("已有临时反搜任务在运行，请稍后重试") from None


if __name__ == "__main__":
    import argparse
    from types import SimpleNamespace

    parser = argparse.ArgumentParser(description="GitHub 临时反搜附件维护")
    parser.add_argument("--self-test", action="store_true",
                        help="公开上传一张程序生成的色块图，校验并尝试删除，不调用 Lens 或模型")
    args = parser.parse_args()
    try:
        if args.self_test:
            with Image.new("RGB", (64, 64), "#2364ef") as test_pixels:
                with temporary_url(SimpleNamespace(image=test_pixels), lambda stage, msg: print(msg)):
                    pass
        else:
            cleanup_pending()
        if any(JOURNAL.glob("*.pending")):
            raise SystemExit("还有待清理记录，请核对图片仓库的 lens-temporary 附件。")
        print("本机没有待清理的临时附件。")
    except (HostingError, OSError) as error:
        raise SystemExit(str(error)) from None
