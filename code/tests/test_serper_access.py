"""Offline Serper credit-switch tests. All keys and HTTP responses are synthetic."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

from config.globals import api_keys
from factcheck import serper_access
from factcheck.tools.search.query_serper import SerperAPI
from factcheck.tools.search.serper_lens import SerperLensAPI
from scripts import blind_batch


def reply(code=200, **fields):
    result = Mock(status_code=code)
    result.json.return_value = fields
    if code >= 400:
        result.raise_for_status.side_effect = requests.HTTPError()
    return result


def used(mock):
    return [c.kwargs["headers"]["X-API-KEY"] for c in mock.call_args_list if "X-API-KEY" in c.kwargs["headers"]]


class SerperAccessTest(unittest.TestCase):
    def setUp(self):
        for ctx in [patch.object(serper_access, "_exhausted_primary", None),
                    patch.dict(api_keys, {"serper_api_key": "offline-a", "serper_api_key_backup": "offline-b"},
                               clear=True)]:
            ctx.start()
            self.addCleanup(ctx.stop)
        self.web = SerperAPI.__new__(SerperAPI)
        self.web.serper_api_key = "offline-a"
        self.lens = SerperLensAPI.__new__(SerperLensAPI)
        self.lens.api_key = "offline-a"
        self.lens.timeout = 10

    @patch("requests.post")
    def test_web_exhaustion_switches_images_and_lens_in_the_same_process(self, post):
        post.side_effect = [reply(400, message="Not enough credits"), reply(organic=[]),
                            reply(images=[]), reply(organic=[])]
        with self.assertLogs("mafc", "WARNING") as logs:
            self.assertEqual(self.web._call_serper_api("harbour"), {"organic": []})
            self.web._call_serper_api("town", search_type="images")
            self.lens._request("https://example.org/local.jpg", SimpleNamespace(limit=3))
        self.assertEqual(used(post), ["offline-a", "offline-b", "offline-b", "offline-b"])
        self.assertNotIn("offline-", str(logs.output))
        self.assertEqual(api_keys["serper_api_key"], "offline-a")
        self.assertEqual(post.call_args_list[0].kwargs["params"], post.call_args_list[1].kwargs["params"])
        self.assertTrue(all(not c.kwargs["allow_redirects"] for c in post.call_args_list))

    @patch("requests.post")
    def test_lens_reuses_the_same_public_url_without_rehosting(self, post):
        post.side_effect = [reply(402, message="Insufficient credits."), reply(organic=[{"item": 1}])]
        result = self.lens._request("https://example.org/item.jpg", SimpleNamespace(limit=5))
        self.assertEqual(result, {"organic": [{"item": 1}]})
        self.assertEqual(used(post), ["offline-a", "offline-b"])
        self.assertEqual(post.call_args_list[0].kwargs["json"], post.call_args_list[1].kwargs["json"])

    @patch("requests.post")
    def test_no_rotation_on_http_errors_or_empty_results(self, post):
        for code in (400, 401, 403, 429, 500, 503):
            with self.subTest(code=code):
                post.reset_mock()
                post.return_value = reply(code, message="Invalid query" if code == 400 else "Not enough credits")
                with self.assertRaises(requests.HTTPError):
                    self.web._call_serper_api("test", max_retries=1)
                self.assertEqual(used(post), ["offline-a"])
        post.reset_mock()
        post.return_value = reply(images=[])
        self.web._call_serper_api("test", search_type="images")
        self.assertEqual(used(post), ["offline-a"])

    @patch("requests.post", side_effect=requests.Timeout)
    def test_timeout_does_not_draw_from_the_reserve(self, post):
        with self.assertRaises(requests.Timeout):
            self.web._call_serper_api("test", max_retries=1)
        self.assertEqual(used(post), ["offline-a"])

    @patch("requests.post")
    def test_no_extra_search_if_both_accounts_exhausted(self, post):
        post.return_value = reply(400, message="Not enough credits")
        with self.assertRaises(requests.HTTPError):
            self.web._call_serper_api("test", search_type="images")
        self.assertEqual(used(post), ["offline-a", "offline-b"])

    @patch("requests.post")
    def test_no_rotation_if_missing_repeated_or_overridden(self, post):
        post.return_value = reply(400, message="Not enough credits")
        for reserve, primary in [(None, "offline-a"), ("offline-a", "offline-a"), ("offline-b", "other")]:
            post.reset_mock()
            with patch.dict(api_keys, serper_api_key_backup=reserve):
                with self.assertRaises(requests.HTTPError):
                    serper_access.post(api_keys, primary, "search", params={})
            self.assertEqual(used(post), [primary])

    @patch("requests.get")
    def test_batch_uses_reserve_only_if_balance_is_zero(self, get):
        get.side_effect = [reply(is_available=True), reply(balance=1), reply(is_available=True),
                           reply(balance=0), reply(balance=120)]
        normal = blind_batch.balances("fake")
        reserve = blind_batch.balances("fake")
        self.assertEqual((normal["serper"], normal["serper_source"]), (1, "primary"))
        self.assertEqual((reserve["serper"], reserve["serper_source"]), (120, "backup"))
        self.assertEqual(used(get), ["offline-a", "offline-a", "offline-b"])
        self.assertNotIn("offline-", str(reserve))

    @patch("requests.get")
    def test_batch_stops_if_both_zero_or_account_denied(self, get):
        get.return_value = reply(401, message="Unauthorized")
        with self.assertRaises(requests.HTTPError):
            serper_access.balance(api_keys)
        self.assertEqual(used(get), ["offline-a"])
        get.reset_mock()
        get.return_value = reply(balance=0)
        with self.assertRaisesRegex(RuntimeError, "No Serper credits"):
            serper_access.balance(api_keys)
        self.assertEqual(used(get), ["offline-a", "offline-b"])
