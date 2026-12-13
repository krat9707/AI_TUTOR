"""Offline checks for OCR asset destination and response limits."""

import os
import unittest
from time import monotonic
from unittest.mock import patch

import httpx

from axiom.ocr_assets import OCRAssets


class OCRAssetTests(unittest.TestCase):
    def assets(self, handler, *addresses):
        build_client = httpx.Client
        self.enterContext(patch.dict(os.environ, {"AXIOM_OCR_ASSET_HOSTS": "assets.example"}))
        self.resolve = self.enterContext(patch("axiom.ocr_assets.socket.getaddrinfo", return_value=[
            (None, None, None, "", (address, 443)) for address in addresses
        ]))
        self.enterContext(patch("axiom.ocr_assets.httpx.Client", side_effect=lambda **options:
            build_client(transport=httpx.MockTransport(handler), **options)))
        return self.enterContext(OCRAssets(monotonic() + 10))

    def test_preserves_signed_url_and_uses_pinned_tls_without_cookies(self):
        def respond(request):
            self.assertEqual(request.url.host, "93.184.215.14")
            self.assertEqual(request.url.raw_path, b"/figure%20one?sig=a%2Fz&issued=1")
            self.assertEqual(request.headers["Host"], "assets.example")
            self.assertEqual(request.extensions["sni_hostname"], "assets.example")
            self.assertNotIn("Authorization", request.headers)
            self.assertNotIn("Cookie", request.headers)
            return httpx.Response(200, headers={"Set-Cookie": "test=figure"}, content=b"result")

        assets = self.assets(respond, "93.184.215.14")
        for _ in range(2):
            self.assertEqual(assets.result("https://assets.example/figure%20one?sig=a%2Fz&issued=1"), b"result")
        self.assertEqual(self.resolve.call_count, 2)

    def test_unapproved_hosts_and_non_public_dns_results_do_not_connect(self):
        def no_request(_request):
            self.fail("The asset connection must not be attempted")

        assets = self.assets(no_request, "93.184.215.14", "127.0.0.1")
        for url in ("http://assets.example/figure", "https://unexpected.example/figure",
                    "https://user@assets.example/figure", "https://assets.example:444/figure"):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "destination"):
                assets.result(url)
        self.resolve.assert_not_called()
        with self.assertRaisesRegex(ValueError, "public networks"):
            assets.result("https://assets.example/figure")

    def test_rejects_redirects_and_unbounded_responses(self):
        def respond(request):
            if request.url.path == "/redirect":
                return httpx.Response(302, headers={"Location": "https://assets.example/final"})
            if request.url.path == "/encoded":
                return httpx.Response(200, headers={"Content-Encoding": "custom"}, stream=httpx.ByteStream(b"abcdef"))
            if request.url.path == "/large":
                return httpx.Response(200, stream=httpx.ByteStream(b"abcdef"))
            self.fail("Redirects must not be followed")

        assets = self.assets(respond, "93.184.215.14")
        with self.assertRaises(httpx.HTTPStatusError):
            assets.result("https://assets.example/redirect")
        with self.assertRaisesRegex(ValueError, "encoding"):
            assets.result("https://assets.example/encoded")
        with patch("axiom.ocr_assets._MAX_RESULT", 5), self.assertRaisesRegex(ValueError, "size limit"):
            assets.result("https://assets.example/large")

    def test_figure_budget_across_multiple_requests(self):
        figure = b"\x89PNG\r\n\x1a\nfixture"
        assets = self.assets(lambda _request: httpx.Response(200, content=figure), "93.184.215.14")
        assets.remaining_figures = 2
        assets.remaining_bytes = len(figure)
        self.assertEqual(assets.figure("https://assets.example/one"), figure)
        self.assertIsNone(assets.figure("https://assets.example/two"))
        self.resolve.assert_called_once()

    def test_failed_download_still_consumes_the_figure_budget(self):
        assets = self.assets(lambda _request: httpx.Response(200, stream=httpx.ByteStream(b"too large")), "93.184.215.14")
        assets.remaining_bytes = 3
        self.assertIsNone(assets.figure("https://assets.example/one"))
        self.assertIsNone(assets.figure("https://assets.example/two"))
        self.resolve.assert_called_once()
