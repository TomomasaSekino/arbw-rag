"""C2: capture anonymous, fully assembled WordPress HTML and reference candidates.

No WP REST body re-fetch, DB connection, RAG mutation, or publication occurs here.
The capture/digest is not a release manifest; C3/E3a/N1 make later decisions.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import http.client
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import time
from urllib import parse, request, error
import uuid

SITES = {
    "site-b.example": "https://www.site-b.example",
    "site-a.example": "https://site-a.example",
}
RULE_VERSION = "c2-v3"
MAX_BYTES = 16 * 1024 * 1024
TIMEOUT = 30
SPACE = " \t\n\r\f"
ASSET_EXT = re.compile(r"\.(?:css|m?js|png|jpe?g|webp|avif|gif|svg|ico|woff2?|ttf|otf|eot|mp4|webm|mp3|pdf)(?:[?#]|$)", re.I)
FONT_EXT = re.compile(r"\.(?:woff2?|ttf|otf|eot)(?:[?#]|$)", re.I)
# Possessive repetition and atomic whitespace avoid quadratic/cubic backtracking
# on malformed CSS, including an unterminated url( followed by long whitespace.
CSS_URL = re.compile(
    r"""(?P<import_url>@import\s+)?(?<![\w-])url\((?>\s*)"""
    r"""(?:"(?P<url_double>(?:\\.|[^"\\])*+)"|'(?P<url_single>(?:\\.|[^'\\])*+)'|"""
    r"""(?P<url_unquoted>(?:\\(?:[0-9a-fA-F]{1,6}(?:\r\n|[ \t\r\n\f])?|[^\r\n\f])|[^)\\'"\s])*+))"""
    r"""(?>\s*)\)|@import\s*(?:"(?P<import_double>(?:\\.|[^"\\])*+)"|'(?P<import_single>(?:\\.|[^'\\])*+)')""",
    re.I,
)
JS_LITERAL = re.compile(r"""(["'])([^\s"'<>]+?)\1""")
CSS_ESCAPE = re.compile(r"\\([0-9a-fA-F]{1,6})(?:\r\n|[ \t\r\n\f])?|\\([^\r\n\f])")
DOC_SOURCES = {"home", "wp:post", "wp:page", "html-sitemap", "taxonomy:category", "taxonomy:post_tag"}


class CaptureError(Exception):
    """A stable error code, never raw URL, headers, HTML or credentials."""


def require(condition, code):
    if not condition:
        raise CaptureError(code)


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def url_key(url):
    """E1a/A3 key: normalize each segment separately; preserve query and slashes."""
    p = parse.urlsplit(url)
    require(p.scheme == "https" and p.hostname and not p.username
            and not p.password and p.port is None, "invalid_url")
    path = "/".join(parse.quote(parse.unquote(seg, errors="strict"),
                                safe="!$&'()*+,;=:@-._~")
                    for seg in (p.path or "/").split("/"))
    return parse.urlunsplit(("https", p.netloc.lower(), path, p.query, ""))


def public_document_url(url, origin):
    # Only explicit, same-origin, public document routes. Query routes and aliases
    # are classified in C9, not fetched speculatively or turned into redirects.
    require(isinstance(url, str) and not any(ord(c) < 32 or ord(c) == 127 for c in url),
            "invalid_url")
    p = parse.urlsplit(url)
    require(p.scheme == "https" and p.netloc.lower() == parse.urlsplit(origin).netloc
            and not p.query and not p.fragment, "outside_public_origin")
    decoded = parse.unquote(p.path, errors="strict").lower()
    segments = decoded.split("/")
    require(not any(s in (".", "..") for s in segments)
            and not decoded.startswith(("/wp-admin", "/wp-login", "/wp-json", "/wp-content",
                                        "/wp-includes", "/xmlrpc", "/wp-signup", "/wp-register"))
            and "\\" not in decoded, "not_public_document")
    return url_key(url)


def route_kind(sources):
    if "home" in sources:
        return "home"
    if "wp:post" in sources:
        return "post"
    if "wp:page" in sources:
        return "page"
    if sources & {"taxonomy:category", "taxonomy:post_tag", "html-sitemap"}:
        return "index"
    return None


def load_routes(inventory, sample=False):
    site_id = inventory["site_id"]
    require(site_id in SITES and inventory["canonical"] == SITES[site_id], "site_mismatch")
    origin = SITES[site_id]
    wp = {}
    for item in inventory["posts"]:
        require(item["status"] == "publish" and item["type"] in ("page", "post"),
                "nonpublic_inventory")
        obj_id = str(item["id"])
        require(bool(re.fullmatch(r"[1-9][0-9]{0,18}", obj_id))
                and int(obj_id) <= 9223372036854775807 and obj_id not in wp,
                "invalid_wp_id")
        wp[obj_id] = item
    require(Counter(x["type"] for x in wp.values()) == inventory["rest_public_counts"],
            "incomplete_public_inventory")
    routes, seen, mapped = [], set(), set()
    excluded = 0
    for entry in inventory["url_inventory"]:
        sources = set(entry["sources"])
        kind = route_kind(sources)
        if entry.get("observed_current") is not True or kind is None:
            excluded += 1
            continue
        key = public_document_url(entry["url"], origin)
        require(key not in seen, "route_key_collision")
        seen.add(key)
        object_id = str(entry["wp_id"]) if "wp_id" in entry else None
        item = wp.get(object_id)
        if object_id is not None:
            require(item is not None and url_key(item["link"]) == key
                    and ("wp:" + item["type"]) in sources, "wp_route_mismatch")
            mapped.add(object_id)
        elif sources & {"wp:post", "wp:page"}:
            raise CaptureError("missing_wp_id")
        routes.append({"site_id": site_id, "request_key": key, "input_url": entry["url"],
                       "kind": kind, "wp_object_id": object_id,
                       "wp_modified_gmt_inventory": item["modified_gmt"] if item else None,
                       "provenance": sorted(sources)})
    require(mapped == set(wp) and {r["kind"] for r in routes} >= {"home", "post", "page", "index"},
            "incomplete_document_inventory")
    eligible = len(routes)
    if sample:
        routes = [next(r for r in routes if r["kind"] == k)
                  for k in ("home", "post", "page", "index")]
    return routes, eligible, excluded


class SameOrigin(request.HTTPRedirectHandler):
    def __init__(self, origin):
        self.origin = origin
        self.redirects = []

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = public_document_url(newurl, self.origin)
        self.redirects.append({"status": code, "from": req.full_url, "to": target})
        return super().redirect_request(req, fp, code, msg, headers, target)


def fetch_document(url, origin):
    redirect = SameOrigin(origin)
    # No cookie processor, auth handler, or credentials. Do not follow external
    # redirects, run scripts, or fetch referenced assets in C2.
    opener = request.build_opener(redirect)
    req = request.Request(public_document_url(url, origin), headers={
        "User-Agent": "ARBW-Publication-Capture/1.0", "Accept": "text/html",
        "Accept-Encoding": "identity",
    })
    try:
        with opener.open(req, timeout=TIMEOUT) as response:
            final_url = public_document_url(response.geturl(), origin)
            require(response.status == 200, "non_200")
            require(response.headers.get_content_type() == "text/html", "not_html")
            require(response.headers.get("Content-Encoding", "identity").lower() == "identity",
                    "unexpected_content_encoding")
            length = response.headers.get("Content-Length")
            if length is not None:
                require(length.isdecimal() and 0 < int(length) <= MAX_BYTES, "size_limit")
            body = response.read(MAX_BYTES + 1)
            require(0 < len(body) <= MAX_BYTES, "size_limit")
            require(length is None or len(body) == int(length), "incomplete_body")
            charset = response.headers.get_content_charset() or "utf-8"
            require(charset.lower() in ("utf-8", "utf8"), "not_utf8")
            return body, {"status": response.status, "final_url": final_url,
                          "content_type": response.headers.get("Content-Type"),
                          "redirects": redirect.redirects}
    except error.HTTPError as exc:
        raise CaptureError("http_" + str(exc.code)) from None
    except (error.URLError, TimeoutError, OSError, ValueError, http.client.HTTPException):
        raise CaptureError("network_or_response_error") from None


def srcset_values(value):
    # HTML srcset tokenization: URLs may contain commas (notably data URLs).
    # Preserve the descriptor, including parenthesized future descriptors.
    i = 0
    while i < len(value):
        while i < len(value) and value[i] in SPACE + ",":
            i += 1
        start = i
        while i < len(value) and value[i] not in SPACE:
            i += 1
        url = value[start:i]
        if not url:
            break
        if url.endswith(","):
            yield url.rstrip(","), ""
            continue
        start, depth = i, 0
        while i < len(value):
            c = value[i]
            if c == "," and depth == 0:
                break
            if c == "(":
                depth += 1
            elif c == ")" and depth:
                depth -= 1
            i += 1
        yield url, value[start:i].strip()
        if i < len(value):
            i += 1


def css_unescape(value):
    def decode(match):
        if match[1]:
            c = int(match[1], 16)
            return chr(c) if 0 < c <= 0x10ffff and not 0xd800 <= c <= 0xdfff else "\ufffd"
        return match[2]
    return CSS_ESCAPE.sub(decode, value)


def resource_kind(url, fallback):
    if FONT_EXT.search(url):
        return "font"
    if re.search(r"\.css(?:[?#]|$)", url, re.I):
        return "css"
    if re.search(r"\.m?js(?:[?#]|$)", url, re.I):
        return "javascript"
    if re.search(r"\.(?:png|jpe?g|webp|avif|gif|svg|ico)(?:[?#]|$)", url, re.I):
        return "image"
    return fallback


class PageParser(HTMLParser):
    def __init__(self, document_url):
        super().__init__(convert_charrefs=True)
        self.document_url = document_url
        self.base = None
        self.started = set()
        self.ended = set()
        self.meta = []
        self.seo_links = []
        self.titles = []
        self.jsonld = []
        self.refs = []
        self.block = None
        self.block_attrs = {}
        self.buffer = []
        self.element = 0
        self.has_password_form = False

    def ref(self, tag, attr, raw, kind, descriptor="", resolved_raw=None):
        if raw and raw.strip():
            self.refs.append({"element": self.element, "tag": tag, "attribute": attr,
                              "raw": raw, "value": raw if resolved_raw is None else resolved_raw,
                              "kind": kind, "descriptor": descriptor})

    def stylesheet(self, tag, attr, css, fallback="css-resource"):
        for match in CSS_URL.finditer(re.sub(r"/\*.*?\*/", "", css, flags=re.S)):
            raw = next(match[k] for k in ("url_double", "url_single", "url_unquoted",
                                         "import_double", "import_single") if match[k] is not None).strip()
            value = css_unescape(raw)
            is_import = any(match[k] is not None for k in ("import_url", "import_double", "import_single"))
            kind = "css" if is_import else resource_kind(value, fallback)
            self.ref(tag, attr, raw, kind, resolved_raw=value)

    def handle_starttag(self, tag, attrs):
        self.element += 1
        # HTML keeps the first value of a repeated attribute.
        a = {}
        for key, value in attrs:
            a.setdefault(key, value)
        self.started.add(tag)
        if tag == "base" and self.base is None and a.get("href"):
            self.base = a["href"]
        if tag == "input" and (a.get("type") or "").lower() == "password":
            self.has_password_form = True
        if tag == "meta":
            self.meta.append(a)
            key = (a.get("property") or a.get("name") or "").lower()
            if key in ("og:image", "og:image:url", "og:image:secure_url", "twitter:image", "twitter:image:src"):
                self.ref(tag, "content", a.get("content"), "image")
        if tag in ("a", "area"):
            self.ref(tag, "href", a.get("href"), "link")
        if tag == "form":
            self.ref(tag, "action", a.get("action"), "form")
        if tag == "link":
            rel = set((a.get("rel") or "").lower().split())
            as_type = (a.get("as") or "").lower()
            if rel & {"canonical", "alternate", "next", "prev", "amphtml"}:
                self.seo_links.append(a)
            if "stylesheet" in rel:
                kind = "css"
            elif "icon" in rel or "apple-touch-icon" in rel:
                kind = "image"
            elif "modulepreload" in rel:
                kind = "javascript"
            elif rel & {"preload", "prefetch"}:
                kind = {"font": "font", "style": "css", "script": "javascript",
                        "image": "image"}.get(as_type, "resource-hint")
            else:
                kind = "link"
            self.ref(tag, "href", a.get("href"), kind)
            for url, descriptor in srcset_values(a.get("imagesrcset") or ""):
                self.ref(tag, "imagesrcset", url, "image", descriptor)
        src_kind = {"script": "javascript", "img": "image", "source": "media",
                    "video": "media", "audio": "media", "track": "media",
                    "embed": "embed", "iframe": "embed", "input": "image"}
        if tag in src_kind:
            for attr in ("src", "data-src", "data-lazy-src", "data-original", "data-original-src"):
                raw = a.get(attr)
                if raw:
                    self.ref(tag, attr, raw, resource_kind(raw, src_kind[tag]))
        if tag == "object":
            self.ref(tag, "data", a.get("data"), "embed")
        if tag == "video":
            self.ref(tag, "poster", a.get("poster"), "image")
        if tag in ("image", "use"):
            for attr in ("href", "xlink:href"):
                self.ref(tag, attr, a.get(attr), "image")
        if tag in ("img", "source"):
            for attr in ("srcset", "data-srcset", "data-lazy-srcset", "data-lazyload-srcset"):
                for url, descriptor in srcset_values(a.get(attr) or ""):
                    self.ref(tag, attr, url, "image", descriptor)
        for attr in ("data-background", "data-bg", "data-bg-src", "data-lazy-background"):
            raw = a.get(attr)
            if raw and re.match(r"\s*url\(", raw, re.I):
                self.stylesheet(tag, attr, raw, fallback="image")
            else:
                self.ref(tag, attr, raw, "image")
        if a.get("style"):
            self.stylesheet(tag, "style", a["style"])
        if tag in ("title", "script", "style"):
            self.block, self.block_attrs, self.buffer = tag, a, []

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, data):
        if self.block:
            self.buffer.append(data)

    def handle_endtag(self, tag):
        self.ended.add(tag)
        if self.block != tag:
            return
        content = "".join(self.buffer)
        if tag == "title":
            self.titles.append(content)
        elif tag == "style":
            self.stylesheet(tag, "text", content)
        else:
            is_jsonld = (self.block_attrs.get("type") or "").lower().split(";")[0].strip() == "application/ld+json"
            if is_jsonld:
                self.jsonld.append(content)
                try:
                    stack = [json.loads(content)]
                except (ValueError, RecursionError):
                    stack = []
                # JSON string values are decoded; exact JSON-LD text remains in SEO.
                while stack:
                    obj = stack.pop()
                    if isinstance(obj, dict):
                        stack.extend(reversed(list(obj.values())))
                    elif isinstance(obj, list):
                        stack.extend(reversed(obj))
                    elif isinstance(obj, str) and ASSET_EXT.search(obj) and obj.startswith(("/", "./", "../", "https://", "http://")):
                        # Unpaired surrogates are not valid URL characters. The
                        # original JSON-LD text remains intact in the SEO record.
                        if not any(0xd800 <= ord(c) <= 0xdfff for c in obj):
                            self.ref(tag, "json_ld", obj, resource_kind(obj, "script-resource"))
            else:
                # Candidates only: literal asset paths in inline JavaScript.
                # Computed URLs/external scripts are covered by E3a/N2, not run here.
                for match in JS_LITERAL.finditer(content):
                    raw = match[2]
                    value = raw.replace(r"\/", "/")
                    if ASSET_EXT.search(value) and value.startswith(("/", "./", "../", "https://", "http://")):
                        self.ref(tag, "text", raw, resource_kind(value, "script-resource"), resolved_raw=value)
        self.block, self.block_attrs, self.buffer = None, {}, []

    def result(self):
        require({"html", "head", "body"} <= self.started
                and {"html", "head", "body"} <= self.ended
                and self.titles and self.titles[0].strip() and self.block is None,
                "not_complete_html")
        # Login/password-protected pages are not ordinary public content.
        require(not self.has_password_form, "password_form")
        try:
            base = parse.urljoin(self.document_url, self.base) if self.base else self.document_url
        except ValueError:
            raise CaptureError("invalid_base") from None
        for i, ref in enumerate(self.refs, 1):
            ref["occurrence_key"] = str(i)
            ref["reference_base"] = base
            try:
                resolved = parse.urljoin(base, ref.pop("value"))
                p = parse.urlsplit(resolved)
                ref["resolved_url"] = resolved
                # Separate candidates from navigation and non-HTTP values. No
                # candidate implies authorization to fetch or publish it.
                ref["scope"] = ("same_origin" if p.scheme == "https"
                                and p.netloc.lower() == parse.urlsplit(self.document_url).netloc.lower()
                                else "external" if p.scheme in ("https", "http") and p.hostname
                                else "non_http")
            except ValueError:
                ref["resolved_url"] = None
                ref["scope"] = "invalid"
        return {"base_url": base, "seo": {"titles": self.titles, "meta": self.meta,
                                         "links": self.seo_links, "json_ld": self.jsonld},
                "references": self.refs}


def capture_page(route, fetch=fetch_document):
    origin = SITES[route["site_id"]]
    body, response = fetch(route["request_key"], origin)
    try:
        parser = PageParser(response["final_url"])
        parser.feed(body.decode("utf-8-sig", errors="strict"))
        parser.close()
        data = parser.result()
    except (UnicodeError, ValueError):
        raise CaptureError("invalid_html") from None
    return body, {**route, **response, **data, "capture_id": str(uuid.uuid4()),
                  "captured_utc": utc_now(), "rules_version": RULE_VERSION,
                  "html_sha256": digest(body), "html_bytes": len(body),
                  "same_route": response["final_url"] == route["request_key"],
                  "publication_eligible": False}


def write_private(path, data):
    # Exclusive creation; no accidental overwrite or symlink following.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(data)


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def run_capture(inventory, output, sample=False, fetch=fetch_document, delay=0.35):
    routes, eligible, excluded = load_routes(inventory, sample)
    # Require a completely new directory, private from its first creation.
    output.mkdir(mode=0o700, parents=False, exist_ok=False)
    counts = Counter()
    kinds = Counter()
    refs = Counter()
    errors = Counter()
    missing_seo = Counter()
    outcomes = []
    start = time.monotonic()
    for route in routes:
        try:
            body, metadata = capture_page(route, fetch)
            capture_dir = output / metadata["capture_id"]
            capture_dir.mkdir(mode=0o700)
            write_private(capture_dir / "page.html", body)
            write_private(capture_dir / "capture.json", json_bytes(metadata))
            outcomes.append({"request_key": route["request_key"], "capture_id": metadata["capture_id"],
                             "html_sha256": metadata["html_sha256"], "status": "captured",
                             "same_route": metadata["same_route"]})
            counts["captured"] += 1
            counts["html_bytes"] += len(body)
            counts["same_route"] += int(metadata["same_route"])
            counts["redirected"] += int(bool(metadata["redirects"]))
            kinds[route["kind"]] += 1
            refs.update(x["kind"] for x in metadata["references"])
            seo = metadata["seo"]
            if not any("canonical" in (x.get("rel") or "").lower().split() for x in seo["links"]):
                missing_seo["canonical"] += 1
            if not seo["json_ld"]:
                missing_seo["json_ld"] += 1
        except CaptureError as exc:
            errors[str(exc)] += 1
            outcomes.append({"request_key": route["request_key"], "status": "failed", "error": str(exc)})
        if delay:
            time.sleep(delay)
    summary = {"site_id": inventory["site_id"], "rules_version": RULE_VERSION,
               "sample": sample, "eligible_document_routes": eligible,
               "excluded_reference_routes": excluded, "attempted": len(routes),
               "captured": counts["captured"], "html_bytes": counts["html_bytes"],
               "same_route": counts["same_route"], "redirected": counts["redirected"],
               "document_kinds": dict(kinds), "reference_kinds": dict(refs),
               "missing_seo": dict(missing_seo), "errors": dict(errors),
               "capture_complete": counts["captured"] == len(routes),
               "full_inventory_captured": not sample and counts["captured"] == eligible,
               "elapsed_seconds": round(time.monotonic() - start, 3)}
    write_private(output / "batch.json", json_bytes({"site_id": inventory["site_id"],
                  "rules_version": RULE_VERSION, "routes": outcomes,
                  "capture_complete": summary["capture_complete"]}))
    write_private(output / "summary.json", json_bytes(summary))
    return summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--inventory", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True, help="new private directory, outside Git checkout")
    p.add_argument("--sample", action="store_true", help="capture one home/post/page/index per site")
    args = p.parse_args()
    try:
        inventory = json.loads(args.inventory.read_text(encoding="utf-8"))
        summary = run_capture(inventory, args.output, args.sample)
    except (CaptureError, ValueError, KeyError, TypeError, OSError):
        # Error paths can contain usernames, URLs or content. Do not log them.
        print(json.dumps({"capture_complete": False, "error": "invalid_input_or_storage"}))
        return 1
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0 if summary["capture_complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
