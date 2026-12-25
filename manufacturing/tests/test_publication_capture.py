import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

MODULE = Path(__file__).resolve().parents[1] / "publication" / "capture.py"
spec = importlib.util.spec_from_file_location("publication_capture", MODULE)
capture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(capture)

ORIGIN = "https://site-a.example"
HTML = """<!doctype html><html lang="ja"><head><title>釣り &amp; 潮</title>
<link rel="canonical" href="/article/"><meta name="description" content="説明">
<meta property="og:image" content="/img/og.webp">
<link rel="stylesheet" href="/css/main.css?ver=1">
<link rel="preload" as="font" href="/fonts/site.woff2" crossorigin>
<link rel="alternate" type="application/rss+xml" href="/feed/">
<style>@import "/css/other.css"; @font-face{src:url('/fonts/other.woff2')}
.box{background:url('/img/a(b).png')}</style>
<script type="application/ld+json">{"@type":"Article","headline":"釣り"}</script>
<script src="/app.js"></script><script>const image="/img/dynamic.jpg";</script>
</head><body><img src="/img/one.jpg" data-lazy-src="/img/lazy.webp"
srcset="/img/one.jpg 1x, /img/two.jpg 2x" alt="魚">
<picture><source srcset="/img/mobile.webp 400w, /img/big.webp 800w"></picture>
<img src="data:image/png;base64,AAAA" data-srcset="/img/mo.png 1x">
<a href="/article/#section">内部</a><a href="https://example.com/">外部</a>
<video poster="/img/poster.jpg"><source src="/movie.mp4"></video>
<div style="background:url('../img/inline.jpg')">本文</div></body></html>""".encode()


def inventory():
    return {
        "site_id": "site-a.example", "canonical": ORIGIN,
        "rest_public_counts": {"post": 1, "page": 1},
        "posts": [{"id": 1, "status": "publish", "type": "post",
                   "modified_gmt": "2026-12-25T00:00:00", "link": ORIGIN + "/article/"},
                  {"id": 2, "status": "publish", "type": "page",
                   "modified_gmt": "2026-12-25T00:00:00", "link": ORIGIN + "/about/"}],
        "url_inventory": [
            {"url": ORIGIN + "/", "sources": ["home"], "observed_current": True},
            {"url": ORIGIN + "/article/", "sources": ["wp:post"], "wp_id": 1, "observed_current": True},
            {"url": ORIGIN + "/about/", "sources": ["wp:page"], "wp_id": 2, "observed_current": True},
            {"url": ORIGIN + "/category/example/", "sources": ["taxonomy:category"], "observed_current": True},
            {"url": ORIGIN + "/old/", "sources": ["gsc-web"], "observed_current": False},
            {"url": ORIGIN + "/sitemap.xml", "sources": ["sitemap"], "observed_current": True},
        ],
    }


def fake_fetch(url, origin):
    assert origin == ORIGIN
    return HTML, {"final_url": url, "status": 200, "content_type": "text/html; charset=UTF-8", "redirects": []}


class CaptureTests(unittest.TestCase):
    def test_inventory_complete_and_reference_excluded(self):
        routes, count, excluded = capture.load_routes(inventory())
        self.assertEqual((count, excluded), (4, 2))
        self.assertEqual({r["kind"] for r in routes}, {"home", "post", "page", "index"})
        self.assertEqual(routes[1]["wp_object_id"], "1")
        self.assertIsNone(routes[0]["wp_object_id"])

    def test_full_html_metadata_and_asset_candidates(self):
        route = capture.load_routes(inventory())[0][1]
        body, data = capture.capture_page(route, fake_fetch)
        self.assertEqual(body, HTML)
        self.assertEqual(data["html_sha256"], capture.digest(HTML))
        self.assertEqual(data["seo"]["titles"], ["釣り & 潮"])
        self.assertEqual(json.loads(data["seo"]["json_ld"][0])["@type"], "Article")
        self.assertEqual(data["seo"]["links"][0]["href"], "/article/")
        refs = data["references"]
        by_raw = {r["raw"]: r for r in refs}
        for raw, kind in {
            "/css/main.css?ver=1": "css", "/css/other.css": "css",
            "/fonts/site.woff2": "font", "/fonts/other.woff2": "font",
            "/img/a(b).png": "image", "/app.js": "javascript",
            "/img/dynamic.jpg": "image", "/img/lazy.webp": "image",
            "/img/two.jpg": "image", "/img/mobile.webp": "image",
            "/img/og.webp": "image", "/img/poster.jpg": "image",
            "../img/inline.jpg": "image", "/movie.mp4": "media",
        }.items():
            self.assertEqual(by_raw[raw]["kind"], kind, raw)
        self.assertEqual(by_raw["/img/two.jpg"]["descriptor"], "2x")
        self.assertEqual(by_raw["/article/#section"]["scope"], "same_origin")
        self.assertEqual(by_raw["https://example.com/"]["scope"], "external")
        self.assertEqual(by_raw["data:image/png;base64,AAAA"]["scope"], "non_http")
        self.assertEqual(len({r["occurrence_key"] for r in refs}), len(refs))
        self.assertFalse(data["publication_eligible"])

    def test_base_and_repeat_occurrences(self):
        parser = capture.PageParser(ORIGIN + "/article/")
        parser.feed('<html><head><title>A</title><base href="/a/"></head><body>'
                    '<img src="x.png"><img src="x.png"><img srcset="data:image/png;base64,AAAA 1x, x.png 2x">'
                    '</body></html>')
        refs = parser.result()["references"]
        self.assertEqual(sum(r["resolved_url"] == ORIGIN + "/a/x.png" for r in refs), 3)
        self.assertEqual(refs[2]["raw"], "data:image/png;base64,AAAA")

    def test_escaped_javascript_paths(self):
        parser = capture.PageParser(ORIGIN + "/article/")
        parser.feed(r'<html><head><title>A</title><script>var a="https:\/\/site-a.example\/wp-includes\/js\/x.js";'
                    r'var b="\/wp-content\/uploads\/y.webp";</script></head><body></body></html>')
        refs = parser.result()["references"]
        self.assertEqual([r["resolved_url"] for r in refs],
                         [ORIGIN + "/wp-includes/js/x.js", ORIGIN + "/wp-content/uploads/y.webp"])
        self.assertEqual(refs[0]["raw"], r"https:\/\/site-a.example\/wp-includes\/js\/x.js")

    def test_json_ld_escaped_image_candidates(self):
        parser = capture.PageParser(ORIGIN + "/")
        data = r'{"@type":"Article","image":"https:\/\/site-a.example\/wp-content\/uploads\/x.jpg"}'
        parser.feed('<html><head><title>A</title><script type="application/ld+json">' +
                    data + '</script></head><body></body></html>')
        result = parser.result()
        self.assertEqual(result["seo"]["json_ld"], [data])
        self.assertEqual([(r["resolved_url"], r["attribute"], r["kind"]) for r in result["references"]],
                         [(ORIGIN + "/wp-content/uploads/x.jpg", "json_ld", "image")])

    def test_javascript_nested_and_comment_literals(self):
        cases = [
            ("// Don't load twice\nvar a='/x.js';\nvar b='/y.js';\nvar c='/z.js';", 3),
            ("""e.innerHTML='<img src="/x.jpg">';""", 1),
            (r"""document.write('<script src="https://site-a.example/x.js"><\/script>');""", 1),
            ("""var s='a{background:url("/x.png")}';""", 1),
            ("""s.replace(/"/g,'');var a="/x.js";""", 1),
        ]
        for js, count in cases:
            with self.subTest(js=js):
                p = capture.PageParser(ORIGIN + "/")
                p.feed('<html><head><title>A</title><script>' + js +
                       '</script></head><body></body></html>')
                self.assertEqual(len(p.result()["references"]), count)

    def test_malformed_javascript_literals_bounded(self):
        import time
        p = capture.PageParser(ORIGIN + "/")
        start = time.monotonic()
        p.feed('<html><head><title>A</title><script>"' + r'\"' * 50000 +
               '</script></head><body></body></html>')
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(p.result()["references"], [])

    def test_json_ld_unpaired_surrogate_keeps_batch_serializable(self):
        data = r'{"image":"/\ud83d.jpg","other":"/valid.jpg"}'
        body = ('<html><head><title>A</title><script type="application/ld+json">' + data +
                '</script></head><body></body></html>').encode()
        def fetch(url, origin):
            return body, fake_fetch(url, origin)[1]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "new"
            summary = capture.run_capture(inventory(), out, fetch=fetch, delay=0)
            self.assertTrue(summary["capture_complete"])
            self.assertEqual(summary["captured"], 4)
            metadata = json.loads(next(out.glob("*/capture.json")).read_text())
            self.assertEqual(metadata["seo"]["json_ld"], [data])
            self.assertEqual([r["raw"] for r in metadata["references"]], ["/valid.jpg"])

    def test_extensionless_css_import(self):
        parser = capture.PageParser(ORIGIN + "/")
        parser.feed('<html><head><title>A</title><style>@import url("/styles?v=1");'
                    '@import "/another"; @import URL( /third ); @import"/fourth";</style></head><body></body></html>')
        refs = parser.result()["references"]
        self.assertEqual([(r["raw"], r["kind"]) for r in refs],
                         [("/styles?v=1", "css"), ("/another", "css"), ("/third", "css"), ("/fourth", "css")])

    def test_background_url_form(self):
        parser = capture.PageParser(ORIGIN + "/article/")
        parser.feed('<html><head><title>A</title></head><body>'
                    '<div data-bg="url(/x.jpg)"></div><div data-lazy-background="url(../resource)"></div>'
                    '<div data-bg="/y.jpg"></div></body></html>')
        refs = parser.result()["references"]
        self.assertEqual([(r["resolved_url"], r["kind"]) for r in refs],
                         [(ORIGIN + "/x.jpg", "image"), (ORIGIN + "/resource", "image"),
                          (ORIGIN + "/y.jpg", "image")])

    def test_duplicate_attribute_matches_browser(self):
        parser = capture.PageParser(ORIGIN + "/")
        parser.feed('<html><head><title>A</title></head><body><img src="/a.jpg" src="/b.jpg"></body></html>')
        refs = parser.result()["references"]
        self.assertEqual([r["raw"] for r in refs], ["/a.jpg"])

    def test_malformed_css_url_bounded(self):
        import time
        parser = capture.PageParser(ORIGIN + "/")
        start = time.monotonic()
        parser.stylesheet("style", "text", "url(" + " " * 100000)
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(parser.refs, [])
        parser.stylesheet("style", "text", "a{background:url(" + "data:image/png;base64," + "A" * 200000 + ")}")
        self.assertEqual(len(parser.refs), 1)

    def test_url_key_and_boundary(self):
        self.assertEqual(capture.url_key(ORIGIN + "/%e3%81%82/%2f/?x=1#p"),
                         ORIGIN + "/%E3%81%82/%2F/?x=1")
        for path in ("https://example.com/", ORIGIN + "/wp-admin/", ORIGIN + "/wp-login.php",
                     ORIGIN + "/wp-json/", ORIGIN + "/wp-content/a.html", ORIGIN + "/?preview=true",
                     ORIGIN + "/%2e%2e/wp-admin/", ORIGIN + "/#private"):
            with self.subTest(path=path), self.assertRaises(capture.CaptureError):
                capture.public_document_url(path, ORIGIN)

    def test_redirect_guard(self):
        redirect = capture.SameOrigin(ORIGIN)
        req = capture.request.Request(ORIGIN + "/")
        with self.assertRaises(capture.CaptureError):
            redirect.redirect_request(req, None, 302, "", {}, "https://example.com/")
        new = redirect.redirect_request(req, None, 301, "", {}, ORIGIN + "/next/")
        self.assertEqual(new.full_url, ORIGIN + "/next/")
        self.assertEqual(redirect.redirects[0]["status"], 301)

    def test_bad_inventory_and_nonpublic_rejected(self):
        for mutate in (
            lambda i: i["posts"][0].update(status="draft"),
            lambda i: i["rest_public_counts"].update(post=2),
            lambda i: i["url_inventory"][1].update(wp_id=2),
            lambda i: i["url_inventory"][1].update(observed_current=False),
            lambda i: i["url_inventory"].append(i["url_inventory"][1]),
        ):
            i = inventory()
            mutate(i)
            with self.assertRaises(capture.CaptureError):
                capture.load_routes(i)

    def test_truncated_or_password_page_rejected(self):
        r = capture.load_routes(inventory())[0][0]
        for bad in (HTML[:-7], HTML.replace(b"</body>", b'<input type="password"></body>'), b"\xff"):
            def fetch(url, origin):
                return bad, fake_fetch(url, origin)[1]
            with self.assertRaises(capture.CaptureError):
                capture.capture_page(r, fetch)

    def test_batch_records_failure_without_overwriting(self):
        def some_fail(url, origin):
            if url.endswith("/about/"):
                raise capture.CaptureError("http_503")
            return fake_fetch(url, origin)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "new"
            summary = capture.run_capture(inventory(), out, fetch=some_fail, delay=0)
            self.assertEqual(summary["captured"], 3)
            self.assertEqual(summary["errors"], {"http_503": 1})
            self.assertFalse(summary["capture_complete"])
            self.assertFalse(summary["full_inventory_captured"])
            self.assertEqual(out.stat().st_mode & 0o777, 0o700)
            for path in out.glob("*/page.html"):
                self.assertEqual(path.read_bytes(), HTML)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(len(list(out.glob("*/capture.json"))), 3)
            batch = json.loads((out / "batch.json").read_text())
            self.assertEqual([r["status"] for r in batch["routes"]].count("failed"), 1)
            self.assertFalse(batch["capture_complete"])
            with self.assertRaises(FileExistsError):
                capture.run_capture(inventory(), out, fetch=fake_fetch, delay=0)
            self.assertNotIn("釣り", (out / "summary.json").read_text())

    def test_sample_does_not_claim_full_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "new"
            s = capture.run_capture(inventory(), out, sample=True, fetch=fake_fetch, delay=0)
            self.assertTrue(s["capture_complete"])
            self.assertFalse(s["full_inventory_captured"])

    def test_http_body_validation(self):
        from email.message import Message
        class Response:
            status = 200
            def __init__(self, length, content_type, body):
                self.headers = Message()
                self.headers["Content-Type"] = content_type
                self.headers["Content-Length"] = str(length)
                self.body = body
            def geturl(self):
                return ORIGIN + "/"
            def read(self, size):
                return self.body[:size]
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
        for resp in (
            Response(10, "text/html", b"x"),
            Response(1, "application/json", b"x"),
            Response(capture.MAX_BYTES + 1, "text/html", b"x"),
        ):
            with patch.object(capture.request, "build_opener") as opener:
                opener.return_value.open.return_value = resp
                with self.assertRaises(capture.CaptureError):
                    capture.fetch_document(ORIGIN + "/", ORIGIN)


if __name__ == "__main__":
    unittest.main()
