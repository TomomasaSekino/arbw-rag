"""E3a: private, site-scoped content-addressed asset and occurrence inventory.

No publication, path rewriting, deletion, external resource fetch or RAG update.
"""
from __future__ import annotations

from collections import Counter, deque
import json
import os
from pathlib import Path
import re
from urllib import error, parse, request
import uuid
import tempfile
import argparse

from capture import (CaptureError, PageParser, RULE_VERSION, SITES, digest, json_bytes,
                     public_document_url, require, resource_kind, url_key, utc_now)

MAX_ASSET_BYTES = 32 * 1024 * 1024
MAX_UNIQUE_ASSETS = 10000
KINDS = {"css", "javascript", "image", "font", "css-resource", "media", "script-resource", "embed", "resource-hint"}
SECRET_QUERY = re.compile(r"(?:nonce|token|password|secret|signature|auth|preview|action)", re.I)
STATIC_SUFFIX = re.compile(r"\.(?:css|m?js|png|jpe?g|webp|avif|gif|svg|ico|woff2?|ttf|otf|eot|mp4|webm|mp3|pdf|map)(?:$)", re.I)
PHP_PATH = re.compile(r"\.(?:php[0-9]*|phtml|phar)(?:/|;|$)", re.I)
SHA = re.compile(r"[0-9a-f]{64}")
# Measured public AFFINGER stylesheet links on site-a.example. Fetch only
# their rendered CSS response; never copy PHP source or invoke general PHP.
PUBLIC_STYLE_ENDPOINTS = {
    "https://site-a.example": {
        "/wp-content/themes/affinger/st-rankcss.php",
        "/wp-content/themes/affinger/st-themecss-loader.php",
    },
}


def uuid_string(value):
    return isinstance(value, str) and str(uuid.UUID(value)) == value


def safe_asset_url(raw, origin):
    p = parse.urlsplit(raw)
    require(p.scheme == "https" and p.netloc.lower() == parse.urlsplit(origin).netloc
            and not any(ord(c) < 32 or ord(c) == 127 for c in raw), "asset_origin")
    path = parse.unquote(p.path, errors="strict")
    decoded = path.lower()
    public_css = path in PUBLIC_STYLE_ENDPOINTS.get(origin, set())
    require(not any(s in (".", "..") for s in decoded.split("/"))
            and "//" not in decoded and "\\" not in decoded
            and not decoded.startswith(("/wp-admin", "/wp-login", "/wp-json", "/xmlrpc"))
            and (public_css or not PHP_PATH.search(decoded))
            and (decoded.startswith(("/wp-content/", "/wp-includes/")) or STATIC_SUFFIX.search(decoded)),
            "asset_path")
    params = parse.parse_qsl(p.query, keep_blank_values=True)
    require(not any(SECRET_QUERY.search(k) for k, _ in params)
            and (not public_css or all(k == "ver" for k, _ in params)), "asset_query")
    return url_key(raw)


def mime_kind(mime):
    if mime == "text/css":
        return "css"
    if mime in ("text/javascript", "application/javascript", "application/x-javascript",
                "application/ecmascript", "text/ecmascript"):
        return "javascript"
    if mime.startswith("image/"):
        return "image"
    if mime.startswith(("font/", "application/font-", "application/x-font-")) or mime == "application/vnd.ms-fontobject":
        return "font"
    if mime.startswith(("video/", "audio/")) or mime == "application/pdf":
        return "media"
    return None


class AssetRedirect(request.HTTPRedirectHandler):
    def __init__(self, origin):
        self.origin = origin
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, safe_asset_url(newurl, self.origin))


def fetch_asset(url, origin):
    req = request.Request(safe_asset_url(url, origin), headers={
        "User-Agent": "ARBW-Publication-Asset/1.0", "Accept": "*/*", "Accept-Encoding": "identity",
    })
    import http.client
    try:
        with request.build_opener(AssetRedirect(origin)).open(req, timeout=30) as resp:
            require(resp.status == 200, "asset_non_200")
            final = safe_asset_url(resp.geturl(), origin)
            mime = resp.headers.get_content_type()
            dynamic_css = any(parse.unquote(parse.urlsplit(u).path) in PUBLIC_STYLE_ENDPOINTS.get(origin, set())
                              for u in (url, final))
            require(mime_kind(mime) is not None and (not dynamic_css or mime == "text/css"), "asset_mime")
            require(resp.headers.get("Content-Encoding", "identity").lower() == "identity", "asset_encoding")
            length = resp.headers.get("Content-Length")
            if length is not None:
                require(length.isdecimal() and 0 < int(length) <= MAX_ASSET_BYTES, "asset_size")
            data = resp.read(MAX_ASSET_BYTES + 1)
            require(0 < len(data) <= MAX_ASSET_BYTES, "asset_size")
            require(length is None or int(length) == len(data), "asset_truncated")
            return data, {"final_url": final, "mime": mime, "captured_utc": utc_now()}
    except error.HTTPError as exc:
        raise CaptureError("asset_http_" + str(exc.code)) from None
    except (error.URLError, TimeoutError, OSError, ValueError, http.client.HTTPException):
        raise CaptureError("asset_network") from None


def atomic_private(path, data):
    # Same-directory temp and no-overwrite hard-link make committed blobs /
    # manifests visible only after a complete write.
    fd, tmp = tempfile.mkstemp(prefix=".part-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.link(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def capture_inputs(root):
    """Read only batch-listed raw captures and independently reparse their exact bytes."""
    batch = read_json(root / "batch.json")
    site = batch["site_id"]
    require(site in SITES and batch["capture_complete"] is True, "incomplete_capture_batch")
    seen = set()
    result = []
    for row in batch["routes"]:
        cid = row["capture_id"]
        require(row["status"] == "captured" and uuid_string(cid) and cid not in seen, "invalid_capture_id")
        seen.add(cid)
        metadata = read_json(root / cid / "capture.json")
        raw = (root / cid / "page.html").read_bytes()
        require(metadata["site_id"] == site and metadata["capture_id"] == cid
                and metadata["html_sha256"] == row["html_sha256"] == digest(raw)
                and metadata["request_key"] == row["request_key"]
                and metadata["status"] == 200
                and public_document_url(metadata["final_url"], SITES[site]) == metadata["final_url"],
                "capture_identity")
        parser = PageParser(metadata["final_url"])
        parser.feed(raw.decode("utf-8-sig"))
        parser.close()
        refs = parser.result()["references"]
        result.append((cid, row["html_sha256"], refs))
    require(bool(result), "empty_capture_batch")
    return site, result


class AssetStore:
    """A private per-site blob store. All manifests are immutable; refs pin versions."""
    def __init__(self, root, site):
        self.root = Path(root)
        self.site = site
        require(site in SITES, "invalid_site")
        resolved = self.root.resolve()
        require(not any((part / ".git").exists() for part in (resolved, *resolved.parents)),
                "store_inside_git")
        self.root.mkdir(mode=0o700, exist_ok=True)
        require(self.root.is_dir() and not self.root.is_symlink()
                and self.root.stat().st_mode & 0o077 == 0, "unsafe_store")
        marker = self.root / "site.json"
        if not marker.exists():
            require(not any(self.root.iterdir()), "unmarked_nonempty_store")
            atomic_private(marker, json_bytes({"site_id": site}))
        require(marker.is_file() and not marker.is_symlink()
                and marker.stat().st_mode & 0o077 == 0, "unsafe_store")
        require(read_json(marker)["site_id"] == site, "cross_site_store")
        for name in ("blobs", "manifests"):
            d = self.root / name
            d.mkdir(mode=0o700, exist_ok=True)
            require(d.is_dir() and not d.is_symlink() and d.stat().st_mode & 0o077 == 0, "unsafe_store")
    def blob(self, data):
        sha = digest(data)
        path = self.root / "blobs" / sha
        if path.exists():
            require(path.is_file() and not path.is_symlink() and digest(path.read_bytes()) == sha, "blob_integrity")
            return sha, False
        atomic_private(path, data)
        return sha, True
    def save_manifest(self, manifest):
        require(manifest["site_id"] == self.site and uuid_string(manifest["manifest_id"]), "manifest_identity")
        atomic_private(self.root / "manifests" / (manifest["manifest_id"] + ".json"), json_bytes(manifest))
    def deletion_blockers(self, sha):
        require(isinstance(sha, str) and SHA.fullmatch(sha), "bad_sha")
        result = []
        for p in sorted((self.root / "manifests").glob("*.json")):
            m = read_json(p)
            require(m["site_id"] == self.site and p.stem == m["manifest_id"], "manifest_identity")
            # Pin both direct asset-version records and occurrence references.
            if any(a["sha256"] == sha for a in m["assets"]) or any(r.get("asset_sha256") == sha for r in m["occurrences"]):
                result.append(m["manifest_id"])
        return result


def css_refs(data, base):
    p = PageParser(base)
    p.stylesheet("css", "url", data.decode("utf-8-sig", errors="strict"))
    for i, r in enumerate(p.refs, 1):
        value = r["value"]
        try:
            url = parse.urljoin(base, value)
        except ValueError:
            url = None
        yield {**r, "occurrence_key": str(i), "reference_base": base, "resolved_url": url}


def same_site_host(site, parsed):
    # The canonical origin and the site's www/non-www spelling are candidates
    # for C9 route resolution, not permission to fetch a noncanonical host.
    return parsed.hostname in {site, "www." + site}


def linked_asset(site, ref):
    if ref["kind"] != "link" or ref["tag"] not in ("a", "area") or not ref.get("resolved_url"):
        return None
    try:
        p = parse.urlsplit(ref["resolved_url"])
        path = parse.unquote(p.path, errors="strict")
        if p.scheme in ("http", "https") and same_site_host(site, p) and STATIC_SUFFIX.search(path):
            return {**ref, "source_kind": "link", "kind": resource_kind(path, "media")}
    except (ValueError, UnicodeError):
        return None
    return None


def collect_assets(site, inputs, store, fetch=fetch_asset, sample_limit=None):
    """Get each unique eligible URL once per batch; map every source occurrence."""
    require(store.site == site, "cross_site_store")
    origin = SITES[site]
    require(sample_limit is None or isinstance(sample_limit, int) and sample_limit > 0, "sample_limit")
    queue = deque()
    for cid, html_sha, refs in inputs:
        for ref in refs:
            material_ref = ref if ref["kind"] in KINDS else linked_asset(site, ref)
            if material_ref is not None:
                queue.append(("capture", cid, html_sha, material_ref))
    occurrences, assets, by_url = [], [], {}
    new_blobs = reused_blobs = 0
    errors = Counter()
    selected = 0
    while queue:
        source_type, source_id, source_sha, ref = queue.popleft()
        occ = {"source_type": source_type, "source_id": source_id, "source_sha256": source_sha,
               "occurrence_key": ref["occurrence_key"], "tag": ref["tag"], "attribute": ref["attribute"],
               "kind": ref["kind"], "source_kind": ref.get("source_kind", ref["kind"]),
               "raw": ref["raw"], "reference_base": ref["reference_base"],
               "resolved_url": ref["resolved_url"], "descriptor": ref.get("descriptor", "")}
        occurrences.append(occ)
        raw = ref["resolved_url"]
        if not raw:
            occ["status"] = "invalid_reference"
            errors["invalid_reference"] += 1
            continue
        # Fragment-only SVG/CSS references and data URIs already reside in source bytes.
        if ref["raw"].startswith("#"):
            occ["status"] = "inline_fragment"
            continue
        try:
            p = parse.urlsplit(raw)
        except ValueError:
            occ["status"] = "invalid_reference"
            errors["invalid_reference"] += 1
            continue
        if p.scheme not in ("https", "http"):
            occ["status"] = "inline_or_non_http"
            continue
        if p.scheme != "https" or p.netloc.lower() != parse.urlsplit(origin).netloc:
            if same_site_host(site, p):
                occ["status"] = "noncanonical_site_candidate"
                errors["noncanonical_site_candidate"] += 1
            else:
                occ["status"] = "external_reference"
            continue
        try:
            key = safe_asset_url(raw, origin)
        except (CaptureError, ValueError):
            if ref["kind"] in ("embed", "resource-hint"):
                occ["status"] = "non_asset_document_reference"
            else:
                occ["status"] = "blocked_local_candidate"
                errors["blocked_local_candidate"] += 1
            continue
        occ["asset_url"] = key
        if key not in by_url:
            if sample_limit is not None and selected >= sample_limit:
                occ["status"] = "sample_deferred"
                continue
            require(selected < MAX_UNIQUE_ASSETS, "asset_count_limit")
            selected += 1
            try:
                body, response = fetch(key, origin)
                sha, is_new = store.blob(body)
                new_blobs += int(is_new)
                reused_blobs += int(not is_new)
                asset = {"asset_url": key, **response, "sha256": sha, "bytes": len(body)}
                assets.append(asset)
                by_url[key] = asset
                if response["mime"] == "text/css":
                    try:
                        for child in css_refs(body, response["final_url"]):
                            if child["kind"] in KINDS:
                                queue.append(("css", key, sha, child))
                    except (UnicodeError, ValueError):
                        errors["css_parse"] += 1
            except CaptureError as exc:
                by_url[key] = {"error": str(exc)}
                errors[str(exc)] += 1
        result = by_url[key]
        if "error" in result:
            occ["status"] = "fetch_failed"
            occ["error"] = result["error"]
        else:
            occ["asset_sha256"] = result["sha256"]
            expected = ref["kind"]
            actual = mime_kind(result["mime"])
            if expected in ("css", "javascript", "image", "font", "media") and expected != actual:
                occ["status"] = "mime_mismatch"
                errors["mime_mismatch"] += 1
            else:
                occ["status"] = "stored"

    manifest = {"site_id": site, "manifest_id": str(uuid.uuid4()), "created_utc": utc_now(),
                "assets": assets, "occurrences": occurrences,
                "captures": [{"capture_id": cid, "html_sha256": sha} for cid, sha, _ in inputs],
                "capture_analysis_rules": RULE_VERSION,
                "complete": not errors and sample_limit is None,
                "sample_limit": sample_limit, "errors": dict(errors)}
    store.save_manifest(manifest)
    summary = {"site_id": site, "manifest_id": manifest["manifest_id"], "capture_count": len(inputs),
               "assets": len(assets), "bytes": sum(x["bytes"] for x in assets),
               "new_blobs": new_blobs, "reused_blobs": reused_blobs,
               "occurrences": dict(Counter(x["status"] for x in occurrences)), "errors": dict(errors),
               "complete": manifest["complete"]}
    return manifest, summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--captures", required=True, type=Path)
    p.add_argument("--store", required=True, type=Path, help="private site-scoped directory outside Git")
    p.add_argument("--sample-limit", type=int)
    args = p.parse_args()
    try:
        site, inputs = capture_inputs(args.captures)
        _, summary = collect_assets(site, inputs, AssetStore(args.store, site), sample_limit=args.sample_limit)
    except (CaptureError, ValueError, KeyError, TypeError, OSError):
        print(json.dumps({"complete": False, "error": "asset_input_or_storage"}))
        return 1
    print(json.dumps(summary, sort_keys=True))
    return 0 if not summary["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
