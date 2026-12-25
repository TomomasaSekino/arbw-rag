from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "publication"))
import assets

ORIGIN = "https://site-a.example"
SITE = "site-a.example"
CSS = ORIGIN + "/wp-content/main.css?ver=1"
IMG_A = ORIGIN + "/wp-content/images/a.png"
IMG_B = ORIGIN + "/wp-content/images/b.png"
FONT = ORIGIN + "/wp-content/fonts/f.woff2"

def ref(i, url, kind, raw=None):
    return {"occurrence_key": str(i), "tag": "link", "attribute": "href",
            "raw": url if raw is None else raw, "resolved_url": url, "reference_base": ORIGIN + "/",
            "kind": kind, "descriptor": ""}


class AssetTests(unittest.TestCase):
    def test_dedup_and_css_reference_mapping(self):
        calls = []
        data = {CSS: (b"@import url(main.css?ver=1); .a{background:url(images/a.png)} @font-face{src:url(fonts/f.woff2)}", "text/css"),
                IMG_A: (b"same", "image/png"), IMG_B: (b"same", "image/png"),
                FONT: (b"font", "font/woff2")}
        def fetch(url, origin):
            calls.append(url)
            content, mime = data[url]
            return content, {"mime": mime, "final_url": url, "captured_utc": "now"}
        inputs = [("capture1", "a"*64, [ref(1, CSS, "css"), ref(2, IMG_A, "image"), ref(3, IMG_B, "image"),
                                           ref(4, IMG_A, "image"), ref(5, "https://external.example/x.jpg", "image")])]
        with tempfile.TemporaryDirectory() as tmp:
            s = assets.AssetStore(Path(tmp) / "site", SITE)
            m, summary = assets.collect_assets(SITE, inputs, s, fetch)
            self.assertTrue(m["complete"])
            self.assertCountEqual(calls, [CSS, IMG_A, IMG_B, FONT])
            self.assertEqual(summary["new_blobs"], 3)
            self.assertEqual(summary["reused_blobs"], 1)
            self.assertEqual(len(list((s.root / "blobs").iterdir())), 3)
            a = next(v for v in m["assets"] if v["asset_url"] == IMG_A)
            b = next(v for v in m["assets"] if v["asset_url"] == IMG_B)
            self.assertEqual(a["sha256"], b["sha256"])
            self.assertEqual(s.deletion_blockers(a["sha256"]), [m["manifest_id"]])
            css_image_ref = next(v for v in m["occurrences"] if v["source_type"] == "css" and v["asset_url"] == IMG_A)
            self.assertEqual(css_image_ref["source_id"], CSS)
            self.assertEqual(css_image_ref["asset_sha256"], a["sha256"])

    def test_same_url_new_version_and_previous_ref_pinned(self):
        inputs = [("c", "a"*64, [ref(1, IMG_A, "image")])]
        def fetch(data):
            return lambda url, origin: (data, {"mime": "image/png", "final_url": url, "captured_utc": "now"})
        with tempfile.TemporaryDirectory() as tmp:
            s = assets.AssetStore(Path(tmp) / "site", SITE)
            old, _ = assets.collect_assets(SITE, inputs, s, fetch(b"old"))
            new, _ = assets.collect_assets(SITE, inputs, s, fetch(b"new"))
            self.assertNotEqual(old["assets"][0]["sha256"], new["assets"][0]["sha256"])
            self.assertEqual(s.deletion_blockers(old["assets"][0]["sha256"]), [old["manifest_id"]])
            self.assertEqual(s.deletion_blockers(new["assets"][0]["sha256"]), [new["manifest_id"]])

    def test_external_and_failed_candidate_preserve_old_manifest(self):
        outside = "https://external.example/x.png"
        inputs = [("c", "a"*64, [ref(1, outside, "image"), ref(2, IMG_A, "image"), ref(3, ORIGIN + "/wp-admin/admin-ajax.php?action=test", "image")])]
        calls = []
        def fetch(url, origin):
            calls.append(url)
            raise assets.CaptureError("asset_http_404")
        with tempfile.TemporaryDirectory() as tmp:
            s = assets.AssetStore(Path(tmp) / "site", SITE)
            m, summary = assets.collect_assets(SITE, inputs, s, fetch)
            self.assertEqual(calls, [IMG_A])
            self.assertFalse(m["complete"])
            self.assertEqual(summary["errors"], {"asset_http_404": 1, "blocked_local_candidate": 1})
            self.assertEqual(summary["occurrences"]["external_reference"], 1)

    def test_site_isolation_and_blob_integrity(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = assets.AssetStore(Path(tmp) / "site", SITE)
            sha, _ = s.blob(b"data")
            with self.assertRaises(assets.CaptureError):
                assets.AssetStore(s.root, "site-b.example")
            (s.root / "blobs" / sha).write_bytes(b"tampered")
            with self.assertRaises(assets.CaptureError):
                s.blob(b"data")

    def test_store_inside_git_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            with self.assertRaises(assets.CaptureError):
                assets.AssetStore(root / "store", SITE)

    def test_unmarked_store_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "other"
            d.mkdir(mode=0o700)
            (d / "unrelated").write_text("data")
            with self.assertRaises(assets.CaptureError):
                assets.AssetStore(d, SITE)

    def test_capture_inputs_verify_source_bytes_and_reparse(self):
        import json
        import uuid
        from capture import digest
        cid = str(uuid.uuid4())
        body = b'<html><head><title>A</title></head><body><img src="/wp-content/a.png"></body></html>'
        sha = digest(body)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            item = root / cid
            item.mkdir()
            (item / "page.html").write_bytes(body)
            (item / "capture.json").write_text(json.dumps({"site_id": SITE, "capture_id": cid,
                "html_sha256": sha, "request_key": ORIGIN + "/", "final_url": ORIGIN + "/", "status": 200}))
            (root / "batch.json").write_text(json.dumps({"site_id": SITE, "capture_complete": True,
                "routes": [{"status": "captured", "capture_id": cid, "html_sha256": sha, "request_key": ORIGIN + "/"}]}))
            site, entries = assets.capture_inputs(root)
            self.assertEqual(site, SITE)
            self.assertEqual(entries[0][0:2], (cid, sha))
            self.assertEqual(entries[0][2][0]["resolved_url"], ORIGIN + "/wp-content/a.png")
            (item / "page.html").write_bytes(body + b"changed")
            with self.assertRaises(assets.CaptureError):
                assets.capture_inputs(root)

    def test_static_url_boundaries_and_query_identity(self):
        self.assertEqual(assets.safe_asset_url(CSS + "#fragment", ORIGIN), CSS)
        css_endpoint = ORIGIN + "/wp-content/themes/affinger/st-themecss-loader.php?ver=1"
        self.assertEqual(assets.safe_asset_url(css_endpoint, ORIGIN), css_endpoint)
        for bad in ("https://evil.example/a.png", ORIGIN + "/wp-admin/a.png", ORIGIN + "/wp-content/a.php",
                    ORIGIN + "/wp-content/a.png?token=x", ORIGIN + "/wp-content/%2e%2e/a.png",
                    css_endpoint + "&action=x", css_endpoint + "&other=x",
                    ORIGIN + "/wp-content/x.php/a.png", ORIGIN + "//wp-admin/a.png",
                    ORIGIN + "/wp-content/x.phtml;a.png"):
            with self.subTest(bad=bad), self.assertRaises(assets.CaptureError):
                assets.safe_asset_url(bad, ORIGIN)

    def test_dynamic_style_response_type_and_truncation(self):
        from email.message import Message
        from unittest.mock import patch
        url = ORIGIN + "/wp-content/themes/affinger/st-themecss-loader.php?ver=1"
        class Response:
            status = 200
            def __init__(self, mime, length):
                self.headers = Message()
                self.headers["Content-Type"] = mime
                self.headers["Content-Length"] = str(length)
            def geturl(self):
                return url
            def read(self, size):
                return b"css"
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
        with patch.object(assets.request, "build_opener") as op:
            op.return_value.open.return_value = Response("text/css", 3)
            self.assertEqual(assets.fetch_asset(url, ORIGIN)[0], b"css")
            for mime, length in (("application/javascript", 3), ("text/html", 3), ("text/css", 4)):
                op.return_value.open.return_value = Response(mime, length)
                with self.assertRaises(assets.CaptureError):
                    assets.fetch_asset(url, ORIGIN)

    def test_asset_redirect_denies_external(self):
        redir = assets.AssetRedirect(ORIGIN)
        req = assets.request.Request(CSS)
        with self.assertRaises(assets.CaptureError):
            redir.redirect_request(req, None, 302, "", {}, "https://evil.example/test.css")

    def test_direct_media_links_preserve_original_href_and_mapping(self):
        from capture import PageParser
        p = PageParser(ORIGIN + "/a/")
        p.feed('<html><head><title>A</title></head><body>'
               '<a href="/wp-content/uploads/full.jpg"><img src="/wp-content/uploads/thumb.jpg"></a>'
               '<a href="/wp-content/uploads/doc.pdf">PDF</a><a href="/article/">記事</a></body></html>')
        refs = p.result()["references"]
        calls = []
        def fetch(url, origin):
            calls.append(url)
            return b"x", {"mime": "application/pdf" if url.endswith(".pdf") else "image/jpeg",
                          "final_url": url, "captured_utc": "now"}
        with tempfile.TemporaryDirectory() as tmp:
            s = assets.AssetStore(Path(tmp) / "site", SITE)
            m, summary = assets.collect_assets(SITE, [("c", "a"*64, refs)], s, fetch)
            self.assertTrue(m["complete"])
            self.assertEqual(len(calls), 3)
            direct = [r for r in m["occurrences"] if r["source_kind"] == "link"]
            self.assertEqual([r["kind"] for r in direct], ["image", "media"])
            self.assertTrue(all(r["attribute"] == "href" and r["status"] == "stored" for r in direct))

    def test_same_site_noncanonical_is_not_silently_external(self):
        refs = [ref(1, "http://site-a.example/wp-content/a.png", "image"),
                ref(2, "https://www.site-a.example/wp-content/a.png", "image"),
                ref(3, "https://external.example/a.png", "image")]
        with tempfile.TemporaryDirectory() as tmp:
            s = assets.AssetStore(Path(tmp) / "site", SITE)
            def no_fetch(url, origin):
                self.fail("noncanonical/external fetch")
            m, summary = assets.collect_assets(SITE, [("c", "a"*64, refs)], s, no_fetch)
            self.assertFalse(m["complete"])
            self.assertEqual(summary["errors"], {"noncanonical_site_candidate": 2})
            self.assertEqual(summary["occurrences"]["external_reference"], 1)

    def test_sample_is_not_complete_and_mime_mismatch(self):
        inputs = [("c", "a"*64, [ref(1, IMG_A, "image"), ref(2, IMG_B, "image")])]
        def fetch(url, origin):
            return b"x", {"mime": "text/css", "final_url": url, "captured_utc": "now"}
        with tempfile.TemporaryDirectory() as tmp:
            s = assets.AssetStore(Path(tmp) / "site", SITE)
            m, summary = assets.collect_assets(SITE, inputs, s, fetch, sample_limit=1)
            self.assertFalse(m["complete"])
            self.assertEqual(summary["occurrences"]["mime_mismatch"], 1)
            self.assertEqual(summary["occurrences"]["sample_deferred"], 1)


if __name__ == "__main__":
    unittest.main()
