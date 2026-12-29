"""Offline GitHub Release lifecycle, including a stale upload and a failed Lens reply."""
import base64
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from PIL import Image as PILImage

from config.globals import api_keys
from factcheck import temporary_host as host
from factcheck.common.misc import ImageQuery
from factcheck.tools.search import remote_search_api
from factcheck.tools.search.common import ReverseSearch
from factcheck.tools.search.searcher import Searcher
from factcheck.tools.search.serper_lens import SerperLensAPI
from webapp import server


def reply(status, body=None):
    return Mock(status_code=status, json=Mock(return_value=body))


class TemporaryHostTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.journal = self.root / "journal"
        self.config = self.root / "api_keys.yaml"
        self.repo = "example-owner/news-images"
        self.repo_url = f"https://api.github.com/repos/{self.repo}"
        self.api = f"{self.repo_url}/releases"
        self.upload = f"https://uploads.github.com/repos/{self.repo}/releases"
        self.download = f"https://github.com/{self.repo}/releases/download/lens-temporary/"
        self.metadata = {"full_name": self.repo, "private": False, "visibility": "public"}
        self.log = self.root / "events.jsonl"
        self.photo = SimpleNamespace(path_to_file=self.root / "secret-name.jpg",
                                     image=PILImage.new("RGB", (17, 8), "orange"))
        self.photo.image.info["comment"] = b"private metadata"
        self.query = ImageQuery(image=self.photo, search_type="reverse", limit=3)
        self.github = Mock(side_effect=self.github_response)
        self.public = Mock(side_effect=lambda url, **kwargs: SimpleNamespace(status_code=200, content=self.png))
        for p in (patch.object(host, "JOURNAL", self.journal),
                  patch.object(host, "CONFIG", self.config),
                  patch.object(remote_search_api, "temp_dir", self.root),
                  patch.dict(api_keys, serper_api_key="offline-search"),
                  patch.dict(os.environ, FACTCHECK_EVENT_LOG=str(self.log), FACTCHECK_TEMP_IMAGE_PATH="",
                             FACTCHECK_GITHUB_IMAGE_REPO=self.repo, FACTCHECK_GITHUB_IMAGE_TOKEN="offline-token"),
                  patch.object(requests, "request", self.github),
                  patch.object(requests, "get", self.public),
                  patch("time.sleep")):
            p.start()
            self.addCleanup(p.stop)
        self.release = {"tag_name": host.TAG, "id": 111, "prerelease": True, "draft": False}
        self.assets = []
        self.deleted = []
        self.lens = SerperLensAPI(temporary_image=self.photo.path_to_file)

    def github_response(self, method, url, **kwargs):
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer offline-token")
        if url == self.repo_url:
            return reply(200, self.metadata)
        if url == f"{self.api}/tags/{host.TAG}":
            return reply(200, self.release)
        if url == f"{self.upload}/111/assets":
            self.png = kwargs["data"]
            self.assertEqual(kwargs["headers"]["Content-Type"], "image/png")
            marker, = self.journal.glob("*.pending")
            self.assertEqual(marker.read_text("ascii"), self.repo)
            asset = {"name": kwargs["params"]["name"], "id": 222}
            self.assets.append(asset)
            return reply(201, asset)
        if url == f"{self.api}/111/assets":
            return reply(200, self.assets)
        if method == "DELETE":
            self.assertTrue(url.startswith(f"{self.api}/assets/"))
            self.deleted.append(int(url.rsplit("/", 1)[1]))
            return reply(204)
        raise AssertionError((method, url))

    def test_upload_once_for_retry_delete_before_parsing(self):
        def lookup(url, query):
            self.assertFalse(self.deleted)
            self.assertTrue(url.startswith(self.download))
            self.assertRegex(url.split("/")[-1], host.NAME)
            return {"organic": []}
        def parse(payload, query):
            self.assertEqual(self.deleted, [222])
            return self.lens._empty_result(query)
        with patch.object(self.lens, "_request", side_effect=lookup) as lens, \
                patch.object(self.lens, "_parse_results", side_effect=parse):
            self.assertFalse(self.lens._call_api(self.query).failed)
        self.assertEqual(lens.call_count, 2)
        self.assertEqual(len(self.assets), 1)
        self.assertFalse(list(self.journal.glob("*.pending")))
        with PILImage.open(io.BytesIO(self.png)) as cleaned:
            self.assertFalse(cleaned.getexif())
            self.assertEqual(cleaned.tobytes(), self.photo.image.tobytes())
        self.assertNotIn(b"private metadata", self.png)
        self.assertNotIn("headers", self.public.call_args.kwargs)
        events = self.log.read_text("utf8")
        for value in ("secret-name", "offline-token", self.assets[0]["name"]):
            self.assertNotIn(value, events)
        self.assertEqual([json.loads(e)["stage"] for e in events.splitlines()],
                         ["uploading", "ready", "deleted"])

    def test_first_upload_creates_dedicated_prerelease(self):
        self.github.side_effect = [reply(200, self.metadata), reply(404), reply(201, self.release)]
        self.assertEqual(host._release(host.release_target(), create=True), 111)
        req = self.github.call_args
        self.assertEqual(req.args, ("POST", self.api))
        self.assertTrue(req.kwargs["json"]["prerelease"])
        self.assertEqual(req.kwargs["json"]["tag_name"], host.TAG)

    def test_mismatched_public_copy_never_reaches_lens(self):
        self.public.side_effect = None
        self.public.return_value = SimpleNamespace(status_code=200, content=b"other")
        with patch.object(self.lens, "_request") as lens:
            self.assertTrue(self.lens._call_api(self.query).failed)
            lens.assert_not_called()
        self.assertEqual(self.deleted, [222])

    def test_lens_timeout_still_deletes(self):
        with patch.object(self.lens, "_request", return_value=None):
            self.assertTrue(self.lens._call_api(self.query).failed)
        self.assertEqual(self.deleted, [222])

    def test_keyboard_interrupt_still_deletes(self):
        with patch.object(self.lens, "_request", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.lens._call_api(self.query)
        self.assertEqual(self.deleted, [222])

    def test_deletion_failure_recovers_only_our_attachment_on_restart(self):
        def fail_delete(method, url, **kw):
            return reply(403) if method == "DELETE" else self.github_response(method, url, **kw)
        self.github.side_effect = fail_delete
        with patch.object(self.lens, "_request", return_value={"organic": []}):
            self.assertFalse(self.lens._call_api(self.query).failed)
        self.assertEqual(len(list(self.journal.glob("*.pending"))), 1)
        self.assertIn("pending", self.log.read_text("utf8"))
        self.assets.extend([{"name": "lens-" + "a"*32 + ".png", "id": 999},
                            {"name": "sahara.jpg", "id": 888}])
        self.github.side_effect = self.github_response
        host.cleanup_pending()
        self.assertEqual(self.deleted, [222])
        self.assertFalse(list(self.journal.glob("*.pending")))

    def test_lost_upload_response_uses_marker_to_find_asset(self):
        def lose_response(method, url, **kw):
            response = self.github_response(method, url, **kw)
            if url.startswith(self.upload):
                raise requests.Timeout()
            return response
        self.github.side_effect = lose_response
        self.assertTrue(self.lens._call_api(self.query).failed)
        self.assertEqual(self.deleted, [222])

    def test_active_upload_cannot_be_removed_by_another_worker(self):
        with host.temporary_url(self.photo, Mock()):
            host.cleanup_pending()
            self.assertFalse(self.deleted)
        self.assertEqual(self.deleted, [222])

    def test_unselected_image_and_missing_token_never_upload(self):
        self.lens.temporary_image = self.root / "other.png"
        self.assertTrue(self.lens._call_api(self.query).skip_reason)
        self.lens.temporary_image = self.photo.path_to_file
        with patch.dict(os.environ, FACTCHECK_GITHUB_IMAGE_TOKEN=""):
            self.assertTrue(self.lens._call_api(self.query).failed)
            self.assertIn("github_image_token", server._start_run("claim", "file.png", "xx", True)["error"])
        self.github.assert_not_called()

    def test_repo_and_token_from_local_config_with_environment_overrides(self):
        self.config.write_text("github_image_repo: Alice/photo-release\ngithub_image_token: local-test\n", "utf8")
        with patch.dict(os.environ, FACTCHECK_GITHUB_IMAGE_REPO="", FACTCHECK_GITHUB_IMAGE_TOKEN=""):
            local = host.release_target()
            self.assertEqual(local.repo, "Alice/photo-release")
            self.assertEqual(local.token, "local-test")
            self.assertNotIn(local.token, repr(local))
        self.assertEqual(host.release_target().repo, self.repo)
        self.assertEqual(host.release_target().token, "offline-token")
        self.github.assert_not_called()

    def test_no_implicit_repository_even_with_token(self):
        with patch.dict(os.environ, FACTCHECK_GITHUB_IMAGE_REPO=""):
            self.assertIn("github_image_repo", server._start_run("claim", "file.png", "xx", True)["error"])
            result = self.lens._call_api(self.query)
            self.assertTrue(result.failed)
            self.assertIn("github_image_repo", result.host_error)
        self.github.assert_not_called()
        self.public.assert_not_called()

    def test_invalid_config_never_contacts_github_or_echoes_sensitive_values(self):
        for name in ["../other", "org/..", "https://github.com/a/b", "a/b/releases",
                     "a/b.git", "org/secret?x=y", "org/b#test", "a/.", "/repo", "org/a%2fb"]:
            with self.subTest(name=name), patch.dict(os.environ, FACTCHECK_GITHUB_IMAGE_REPO=name):
                with self.assertRaises(host.HostingError) as caught:
                    host.release_target()
                self.assertNotIn(name, str(caught.exception))
        with patch.dict(os.environ, FACTCHECK_GITHUB_IMAGE_REPO=""):
            for content in ("- test", "github_image_token: [secret", "github_image_repo: 45"):
                self.config.write_text(content, "utf8")
                with self.assertRaises(host.HostingError) as caught:
                    host.release_target()
                self.assertNotIn("secret", str(caught.exception))
        self.github.assert_not_called()

    def test_wrong_or_unavailable_destination_never_publishes(self):
        for response in [reply(200, dict(self.metadata, private=True, visibility="private")),
                         reply(200, dict(self.metadata, archived=True)),
                         reply(200, dict(self.metadata, full_name="other/repo")),
                         reply(403), reply(404)]:
            self.github.reset_mock()
            self.github.side_effect = [response]
            with self.assertRaises(host.HostingError):
                with host.temporary_url(self.photo, Mock()):
                    self.fail("must not yield a URL")
            self.assertEqual(self.github.call_count, 1)
            self.assertEqual(self.github.call_args.args, ("GET", self.repo_url))
        self.public.assert_not_called()
        self.assertFalse(list(self.journal.glob("*.pending")))

    def test_recovery_never_uses_a_different_repository_or_forgets_legacy_markers(self):
        self.journal.mkdir()
        marker = self.journal / ("lens-" + "b"*32 + ".png.pending")
        marker.write_text(self.repo.upper(), "ascii")
        legacy = self.journal / ("lens-" + "c"*32 + ".png.pending")
        legacy.touch()
        os.utime(marker, (1, 1))
        os.utime(legacy, (1, 1))
        self.assets = [{"name": marker.stem, "id": 96}, {"name": legacy.stem, "id": 97}]
        with patch.dict(os.environ, FACTCHECK_GITHUB_IMAGE_REPO="other/new"):
            host.cleanup_pending()
        self.github.assert_not_called()
        host.cleanup_pending()
        self.assertEqual(self.deleted, [96])
        self.assertTrue(legacy.exists())
        self.assertFalse(marker.exists())
        with patch.dict(os.environ, FACTCHECK_GITHUB_IMAGE_REPO=host.LEGACY_REPO):
            self.github.side_effect = [reply(200, self.release), reply(200, self.assets), reply(204)]
            host.cleanup_pending()
            self.assertEqual(self.github.call_args.args,
                             ("DELETE", f"https://api.github.com/repos/{host.LEGACY_REPO}/releases/assets/97"))
        self.assertFalse(legacy.exists())

    def test_target_cannot_change_between_upload_and_delete(self):
        with host.temporary_url(self.photo, Mock()) as url:
            self.assertTrue(url.startswith(self.download))
            os.environ["FACTCHECK_GITHUB_IMAGE_REPO"] = "other/new"
        self.assertEqual(self.github.call_args.args, ("DELETE", f"{self.api}/assets/222"))

    def test_public_repository_without_write_permission_stops_before_lens(self):
        self.github.side_effect = [reply(200, self.metadata), reply(404), reply(403)]
        with patch.object(self.lens, "_request") as lens:
            result = self.lens._call_api(self.query)
        self.assertTrue(result.failed)
        self.assertIn("HTTP 403", result.host_error)
        self.assertEqual(self.github.call_args.args, ("POST", self.api))
        self.assertNotIn("offline-token", self.log.read_text("utf8"))
        self.assertFalse(list(self.journal.glob("*.pending")))
        self.public.assert_not_called()
        lens.assert_not_called()

    def test_unselected_temporary_host_needs_no_release_configuration(self):
        with patch.dict(os.environ, FACTCHECK_GITHUB_IMAGE_REPO="", FACTCHECK_GITHUB_IMAGE_TOKEN=""):
            self.lens.temporary_image = None
            with patch.object(self.lens, "_resolve_public_url", return_value="https://example.org/photo.png"), \
                    patch.object(self.lens, "_lens_payload", return_value={"organic": []}) as lookup, \
                    patch.object(self.lens, "_finish") as finish:
                self.lens._call_api(self.query)
            lookup.assert_called_once_with("https://example.org/photo.png", self.query)
            finish.assert_called_once()
        self.github.assert_not_called()

    def test_static_skip_and_host_error_reach_tool_end(self):
        tool = Searcher(search_engine_config={"serper_lens": {"activate_cache": False}})
        lens = tool.search_apis["serper_lens"]
        action = object.__new__(ReverseSearch)
        action.image = self.photo
        self.photo.reference = "<image:1>"
        action.start_date = action.end_date = None
        with patch.object(lens, "_resolve_public_url", return_value=None):
            for kind in ("missing", "error"):
                lens.last_error = "test reason"
                lens.last_kind = kind
                tool.perform(action, summarize=False)
                end = json.loads(self.log.read_text("utf8").splitlines()[-1])
                self.assertEqual(end["event"], "end")
                self.assertEqual(end["reason"], "test reason")
                self.assertEqual(end["skipped"], kind == "missing")
                self.assertEqual(end["failed"], kind == "error")
        self.github.assert_not_called()

    def test_web_consent_is_limited_to_the_submitted_image(self):
        active = {"run_id": None}
        with patch.object(server, "RUNS_DIR", self.root/"runs"), \
                patch.object(server, "INPUT_DIR", self.root/"input"), \
                patch.object(server, "_active_run", active), \
                patch.dict(os.environ, FACTCHECK_TEMP_IMAGE_PATH="inherited"), \
                patch.object(server.subprocess, "Popen") as start, patch.object(server.threading, "Thread"):
            for consent in (False, True):
                active["run_id"] = None
                rid = server._start_run("claim", "sample.jpg", base64.b64encode(b"test").decode(), consent)["run_id"]
                env = start.call_args.kwargs["env"]
                if consent:
                    self.assertEqual(env["FACTCHECK_GITHUB_IMAGE_REPO"], self.repo)
                    self.assertEqual(Path(env["FACTCHECK_TEMP_IMAGE_PATH"]),
                                     (self.root/"input"/rid/"sample.jpg").resolve())
                else:
                    self.assertNotIn("FACTCHECK_TEMP_IMAGE_PATH", env)
