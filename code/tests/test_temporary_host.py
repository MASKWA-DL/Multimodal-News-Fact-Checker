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
        self.log = self.root / "events.jsonl"
        self.photo = SimpleNamespace(path_to_file=self.root / "secret-name.jpg",
                                     image=PILImage.new("RGB", (17, 8), "orange"))
        self.photo.image.info["comment"] = b"private metadata"
        self.query = ImageQuery(image=self.photo, search_type="reverse", limit=3)
        self.github = Mock(side_effect=self.github_response)
        self.public = Mock(side_effect=lambda url, **kwargs: SimpleNamespace(status_code=200, content=self.png))
        for p in (patch.object(host, "JOURNAL", self.journal),
                  patch.object(host, "github_token", return_value="offline-token"),
                  patch.object(remote_search_api, "temp_dir", self.root),
                  patch.dict(api_keys, serper_api_key="offline-search"),
                  patch.dict(os.environ, FACTCHECK_EVENT_LOG=str(self.log), FACTCHECK_TEMP_IMAGE_PATH=""),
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
        if url == f"{host.API}/tags/{host.TAG}":
            return reply(200, self.release)
        if url == f"{host.UPLOAD}/111/assets":
            self.png = kwargs["data"]
            self.assertEqual(kwargs["headers"]["Content-Type"], "image/png")
            self.assertTrue(list(self.journal.glob("*.pending")))
            asset = {"name": kwargs["params"]["name"], "id": 222}
            self.assets.append(asset)
            return reply(201, asset)
        if url == f"{host.API}/111/assets":
            return reply(200, self.assets)
        if method == "DELETE":
            self.deleted.append(int(url.rsplit("/", 1)[1]))
            return reply(204)
        raise AssertionError((method, url))

    def test_upload_once_for_retry_delete_before_parsing(self):
        def lookup(url, query):
            self.assertFalse(self.deleted)
            self.assertTrue(url.startswith(host.DOWNLOAD))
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
        self.github.side_effect = [reply(404), reply(201, self.release)]
        self.assertEqual(host._release("fake", create=True), 111)
        req = self.github.call_args
        self.assertEqual(req.args, ("POST", host.API))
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
            if url.startswith(host.UPLOAD):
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
        with patch.object(host, "github_token", return_value=""):
            self.assertTrue(self.lens._call_api(self.query).failed)
            self.assertIn("github_image_token", server._start_run("claim", "file.png", "xx", True)["error"])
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
                    self.assertEqual(Path(env["FACTCHECK_TEMP_IMAGE_PATH"]),
                                     (self.root/"input"/rid/"sample.jpg").resolve())
                else:
                    self.assertNotIn("FACTCHECK_TEMP_IMAGE_PATH", env)
