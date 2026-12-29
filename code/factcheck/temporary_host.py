"""Short-lived Release assets for Lens. Only locally journaled uploads are removed."""
import os
import re
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

import requests
import yaml
from filelock import FileLock, Timeout
from PIL import Image

CONFIG = Path(__file__).resolve().parents[1] / "config/api_keys.yaml"
# Empty markers from the original implementation belong to this repository only.
# Never select it as a default upload destination.
LEGACY_REPO = "MASKWA-DL/factcheck-images"
TAG = "lens-temporary"
JOURNAL = Path(__file__).resolve().parents[1] / "out/temp/github-images"
NAME = re.compile(r"lens-[0-9a-f]{32}\.png")
REPO_NAME = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,37}[a-zA-Z0-9])?/[a-zA-Z0-9_.-]{1,100}")


class HostingError(RuntimeError):
    """Safe to show in the UI, without credentials or signed download URLs."""


@dataclass(frozen=True)
class ReleaseTarget:
    repo: str
    token: str = field(repr=False)

    @property
    def api(self):
        return f"https://api.github.com/repos/{self.repo}/releases"


def release_target() -> ReleaseTarget:
    """Read local settings together. Never accept the upload destination from a web request."""
    repo = os.environ.get("FACTCHECK_GITHUB_IMAGE_REPO", "").strip()
    token = os.environ.get("FACTCHECK_GITHUB_IMAGE_TOKEN", "").strip()
    if not repo or not token:
        try:
            config = yaml.safe_load(CONFIG.read_text("utf-8-sig")) or {}
        except FileNotFoundError:
            config = {}
        except (OSError, UnicodeError, yaml.YAMLError):
            raise HostingError("无法读取 config/api_keys.yaml，请检查文件和 YAML 格式") from None
        if not isinstance(config, dict):
            raise HostingError("请检查 config/api_keys.yaml 的配置格式")
        repo = repo or config.get("github_image_repo")
        token = token or config.get("github_image_token")
    if not isinstance(repo, str) or not repo.strip():
        raise HostingError("临时反搜需要在 config/api_keys.yaml 配置自己的 github_image_repo 和 github_image_token")
    repo = repo.strip()
    if not REPO_NAME.fullmatch(repo) or repo.split("/")[1] in (".", "..") or repo.lower().endswith(".git"):
        raise HostingError("github_image_repo 格式应为 用户名/仓库名，请勿填写网址或 .git 后缀")
    if not isinstance(token, str) or not token.strip():
        raise HostingError("未配置 github_image_token，无法临时托管图片")
    return ReleaseTarget(repo, token.strip())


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


def _release(target, create=False):
    if create:
        # Verify the destination before creating a tag or publishing any pixels.
        # Cleanup must still work if the repository later becomes private.
        repo = _request("GET", f"https://api.github.com/repos/{target.repo}", target.token)
        if (not isinstance(repo, dict) or not isinstance(repo.get("full_name"), str)
                or repo["full_name"].lower() != target.repo.lower()):
            raise HostingError("无法核对 GitHub 图片仓库，请检查 github_image_repo")
        if repo.get("private") is not False or repo.get("visibility", "public") != "public":
            raise HostingError("临时反搜需要公开的专用图片仓库，未上传图片")
        if repo.get("archived") or repo.get("disabled"):
            raise HostingError("图片仓库已归档或停用，请选择可写的公开仓库")
    data = _request("GET", f"{target.api}/tags/{TAG}", target.token, expected=(200, 404))
    if data is None and create:
        data = _request("POST", target.api, target.token, expected=(201,), json={
            "tag_name": TAG, "name": "Lens 临时反搜图片", "prerelease": True,
            "make_latest": "false", "body": "临时附件供反向图片检索使用，请勿在此存放其他文件。",
        })
    if (not isinstance(data, dict) or data.get("tag_name") != TAG or not _valid_id(data.get("id"))
            or data.get("draft") or not data.get("prerelease")):
        raise HostingError("找不到指定的临时 Release，请检查仓库和权限")
    return data["id"]


def _valid_id(value):
    return type(value) is int and value > 0


def _remove(target, asset_id, marker):
    _request("DELETE", f"{target.api}/assets/{asset_id}", target.token, expected=(204,))
    marker.unlink(missing_ok=True)


def _recover(target, folder):
    # Names are persisted BEFORE upload, including when GitHub accepted a POST
    # but the client never received its response. Never sweep other attachments.
    pending = {}
    other_repo = False
    for marker in folder.glob("*.pending"):
        if not NAME.fullmatch(marker.stem):
            continue
        recorded_repo = marker.read_bytes() or LEGACY_REPO.encode("ascii")
        if recorded_repo.lower() == target.repo.lower().encode("ascii"):
            pending[marker.stem] = marker
        else:
            other_repo = True
    if other_repo:
        print("有其他仓库的附件待清理，请恢复原仓库配置后重试。")
    if not pending:
        return
    release_id = _release(target)
    page = 1
    found = {}
    while True:
        assets = _request("GET", f"{target.api}/{release_id}/assets", target.token,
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
            _remove(target, found[name], marker)
        elif time.time() - marker.stat().st_mtime > 900:
            # A timed-out POST may still be completing. Keep recent markers.
            marker.unlink(missing_ok=True)


def cleanup_pending():
    """Called on local server startup and when constructing the Lens tool."""
    if not JOURNAL.exists() or not any(JOURNAL.glob("*.pending")):
        return
    try:
        with FileLock(str(JOURNAL / "host.lock"), timeout=0):
            _recover(release_target(), JOURNAL)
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
    target = release_target()
    JOURNAL.mkdir(parents=True, exist_ok=True)
    try:
        with FileLock(str(JOURNAL / "host.lock"), timeout=0):
            _recover(target, JOURNAL)
            # Copy only decoded pixels. Do not publish the source filename or EXIF.
            buffer = BytesIO()
            with Image.new("RGB", image.image.size) as pixels:
                pixels.paste(image.image)
                pixels.save(buffer, format="PNG")
            content = buffer.getvalue()
            release_id = _release(target, create=True)
            name = f"lens-{uuid.uuid4().hex}.png"
            marker = JOURNAL / (name + ".pending")
            with marker.open("xb") as stream:
                stream.write(target.repo.encode("ascii"))
            asset_id = None
            try:
                notify("uploading", "正在临时上传配图到公开的 GitHub Release")
                upload = f"https://uploads.github.com/repos/{target.repo}/releases/{release_id}/assets"
                asset = _request("POST", upload, target.token,
                                 expected=(201,), params={"name": name}, data=content)
                if not isinstance(asset, dict) or asset.get("name") != name or not _valid_id(asset.get("id")):
                    raise HostingError("无法确认 GitHub 临时附件编号")
                asset_id = asset["id"]
                url = f"https://github.com/{target.repo}/releases/download/{TAG}/{name}"
                _public_copy(url, content)
                notify("ready", "已核对公开附件，正在反向搜图")
                yield url
            finally:
                try:
                    if asset_id is not None:
                        _remove(target, asset_id, marker)
                    else:
                        _recover(target, JOURNAL)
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
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-config", action="store_true",
                      help="仅检查本地仓库名格式与令牌是否已填写，不联网")
    mode.add_argument("--self-test", action="store_true",
                      help="公开上传一张程序生成的色块图，校验并尝试删除，不调用 Lens 或模型")
    args = parser.parse_args()
    try:
        if args.check_config:
            print(f"临时图片仓库 {release_target().repo}，已填写令牌。未联网验证可见性和权限。")
            raise SystemExit(0)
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
