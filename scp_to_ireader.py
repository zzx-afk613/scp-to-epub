#!/usr/bin/env python3
"""
Convert SCP/Wikidot articles into iReader Neo3 friendly EPUB files.

The tool is intentionally dependency-free: it uses only the Python standard
library so it can run on a fresh Windows machine with Python installed.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import mimetypes
import os
import posixpath
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36 Codex-SCP-iReader/1.0"
)

VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}

SKIP_TAGS = {
    "script",
    "noscript",
    "iframe",
    "form",
    "button",
    "input",
    "textarea",
    "select",
}

SKIP_CLASS_HINTS = (
    "page-rate-widget-box",
    "page-rate-widget-box",
    "rate-box-with-credit-button",
    "heritage-rating-module",
    "creditRate",
    "licensebox",
    "footer-wikiwalk-nav",
    "scp-image-block-footer",
)

DEFAULT_IREADER_CSS = """
html, body {
  margin: 0;
  padding: 0;
}
body {
  color: #111;
  background: #fff;
  font-family: serif;
  line-height: 1.62;
  font-size: 1em;
}
.book-frame {
  max-width: 42em;
  margin: 0 auto;
  padding: 1em 0.65em 1.4em;
}
h1, h2, h3, h4 {
  font-family: sans-serif;
  line-height: 1.25;
  page-break-after: avoid;
}
h1 {
  margin: 0 0 0.8em;
  padding-bottom: 0.35em;
  border-bottom: 1px solid #555;
  font-size: 1.65em;
}
h2 {
  margin-top: 1.5em;
  font-size: 1.28em;
}
h3 {
  margin-top: 1.3em;
  font-size: 1.12em;
}
p {
  margin: 0.72em 0;
}
a {
  color: #600;
  text-decoration: underline;
}
blockquote, .blockquote {
  margin: 1em 0;
  padding: 0.15em 0.85em;
  border-left: 0.28em solid #777;
  background: #f6f6f6;
}
hr {
  margin: 1.4em 0;
  border: 0;
  border-top: 1px solid #777;
}
img {
  max-width: 100%;
  height: auto;
}
table {
  width: 100%;
  border-collapse: collapse;
  margin: 1em 0;
}
td, th {
  border: 1px solid #777;
  padding: 0.35em;
  vertical-align: top;
}
pre {
  white-space: pre-wrap;
  word-break: break-word;
  background: #f3f3f3;
  padding: 0.7em;
  border: 1px solid #aaa;
}
code {
  font-family: monospace;
}
.scp-image-block, .scp-image-block * {
  max-width: 100% !important;
}
.page-rate-widget-box,
.rate-box-with-credit-button,
.heritage-rating-module,
.creditRate,
.licensebox,
.footer-wikiwalk-nav {
  display: none !important;
}
""".strip()


def log(message: str, quiet: bool = False) -> None:
    if not quiet:
        print(message, file=sys.stderr)


def safe_filename(text: str, default: str = "scp-article") -> str:
    text = html.unescape(text or "").strip().lower()
    text = re.sub(r"https?://", "", text)
    text = re.sub(r"[^a-z0-9A-Z\u4e00-\u9fff._-]+", "-", text)
    text = text.strip("-._")
    return text[:90] or default


def guess_ext(url: str, content_type: str = "") -> str:
    parsed = urllib.parse.urlparse(url)
    ext = Path(parsed.path).suffix.lower()
    if ext and len(ext) <= 8:
        return ext
    if content_type:
        guessed = mimetypes.guess_extension(content_type.split(";")[0].strip())
        if guessed:
            return guessed
    return ".bin"


def mime_for_path(path: str) -> str:
    return mimetypes.guess_type(path)[0] or "application/octet-stream"


def make_request(url: str) -> urllib.request.Request:
    return urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
    )


def fetch_bytes(url: str, timeout: int = 30) -> Tuple[bytes, str, str]:
    request = make_request(url)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read()
            final_url = response.geturl()
            content_type = response.headers.get("content-type", "")
            return data, final_url, content_type
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if urllib.parse.urlparse(url).scheme == "https" and "UNEXPECTED_EOF_WHILE_READING" in str(reason):
            context = ssl._create_unverified_context()
            with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
                data = response.read()
                final_url = response.geturl()
                content_type = response.headers.get("content-type", "")
                return data, final_url, content_type
        raise


def decode_html(data: bytes, content_type: str = "") -> str:
    charset = ""
    match = re.search(r"charset=([^\s;]+)", content_type, flags=re.I)
    if match:
        charset = match.group(1).strip("\"'")
    if not charset:
        head = data[:4096].decode("ascii", "ignore")
        match = re.search(r"<meta[^>]+charset=['\"]?([^'\">\s]+)", head, flags=re.I)
        if match:
            charset = match.group(1)
    for candidate in [charset, "utf-8", "gb18030", "latin-1"]:
        if not candidate:
            continue
        try:
            return data.decode(candidate)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", "replace")


def normalize_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if not parsed.scheme:
        url = "https://" + url
    return url


class TitleParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_title = False
        self.in_page_title = False
        self.title_parts: List[str] = []
        self.page_title_parts: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        attrs_dict = dict(attrs)
        if tag.lower() == "title":
            self.in_title = True
        if attrs_dict.get("id") == "page-title":
            self.in_page_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "title":
            self.in_title = False
        if self.in_page_title:
            self.in_page_title = False

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_parts.append(data)
        if self.in_page_title:
            self.page_title_parts.append(data)

    @property
    def best_title(self) -> str:
        page_title = " ".join("".join(self.page_title_parts).split())
        doc_title = " ".join("".join(self.title_parts).split())
        doc_title = re.sub(r"\s*-\s*SCP Foundation.*$", "", doc_title, flags=re.I)
        return page_title or doc_title or "SCP Article"


class ElementExtractor(HTMLParser):
    def __init__(self, target_id: str = "page-content") -> None:
        super().__init__(convert_charrefs=False)
        self.target_id = target_id
        self.recording = False
        self.done = False
        self.depth = 0
        self.skip_depth = 0
        self.parts: List[str] = []

    def _attrs_dict(self, attrs: List[Tuple[str, Optional[str]]]) -> Dict[str, str]:
        return {key.lower(): value or "" for key, value in attrs}

    def _should_skip(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> bool:
        attrs_dict = self._attrs_dict(attrs)
        class_value = attrs_dict.get("class", "")
        id_value = attrs_dict.get("id", "")
        if tag.lower() in SKIP_TAGS:
            return True
        probe = f"{class_value} {id_value}"
        return any(hint in probe for hint in SKIP_CLASS_HINTS)

    def _render_attrs(self, attrs: List[Tuple[str, Optional[str]]]) -> str:
        rendered = []
        for key, value in attrs:
            if not key:
                continue
            key = key.lower()
            if key.startswith("on"):
                continue
            if key in {"style"}:
                # Wikidot inline styles are usually layout decoration. Keeping
                # classes gives the site CSS a chance while avoiding EPUB quirks.
                continue
            if value is None:
                rendered.append(key)
            else:
                rendered.append(f'{key}="{html.escape(value, quote=True)}"')
        return (" " + " ".join(rendered)) if rendered else ""

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        attrs_dict = self._attrs_dict(attrs)
        if self.done:
            return
        if not self.recording and attrs_dict.get("id") == self.target_id:
            self.recording = True
            self.depth = 1
            return
        if not self.recording:
            return
        if self.skip_depth:
            if tag not in VOID_TAGS:
                self.skip_depth += 1
            return
        if self._should_skip(tag, attrs):
            if tag not in VOID_TAGS:
                self.skip_depth = 1
            return
        attrs_text = self._render_attrs(attrs)
        if tag in VOID_TAGS:
            self.parts.append(f"<{tag}{attrs_text} />")
        else:
            self.parts.append(f"<{tag}{attrs_text}>")
            self.depth += 1

    def handle_startendtag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        tag = tag.lower()
        if self.recording and not self.skip_depth and not self._should_skip(tag, attrs):
            self.parts.append(f"<{tag}{self._render_attrs(attrs)} />")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self.done or not self.recording:
            return
        if self.skip_depth:
            if tag not in VOID_TAGS:
                self.skip_depth -= 1
            return
        if self.depth <= 1:
            self.recording = False
            self.done = True
            return
        if tag not in VOID_TAGS:
            self.parts.append(f"</{tag}>")
            self.depth -= 1

    def handle_data(self, data: str) -> None:
        if self.recording and not self.skip_depth:
            self.parts.append(html.escape(data))

    def handle_entityref(self, name: str) -> None:
        if self.recording and not self.skip_depth:
            self.parts.append(html.escape(html.unescape(f"&{name};")))

    def handle_charref(self, name: str) -> None:
        if self.recording and not self.skip_depth:
            self.parts.append(html.escape(html.unescape(f"&#{name};")))

    def get_html(self) -> str:
        return "".join(self.parts).strip()


def extract_title(document: str) -> str:
    parser = TitleParser()
    parser.feed(document)
    return parser.best_title


def extract_content(document: str) -> str:
    for target_id in ["page-content", "main-content", "content"]:
        parser = ElementExtractor(target_id=target_id)
        parser.feed(document)
        content = parser.get_html()
        if len(content) > 120:
            return content
    match = re.search(r"<body[^>]*>(.*?)</body>", document, flags=re.I | re.S)
    if not match:
        return "<p>Could not extract article content.</p>"
    fallback = ElementExtractor(target_id="__never__")
    fallback.recording = True
    fallback.depth = 1
    fallback.feed(match.group(1))
    return fallback.get_html() or "<p>Could not extract article content.</p>"


def extract_stylesheet_urls(document: str, base_url: str) -> List[str]:
    urls: List[str] = []
    for tag in re.findall(r"<link\b[^>]*>", document, flags=re.I):
        rel_match = re.search(r"\brel=['\"]?([^'\"\s>]+)", tag, flags=re.I)
        href_match = re.search(r"\bhref=['\"]([^'\"]+)", tag, flags=re.I)
        if not href_match:
            continue
        rel = rel_match.group(1).lower() if rel_match else ""
        if "stylesheet" in rel or href_match.group(1).lower().endswith(".css"):
            urls.append(urllib.parse.urljoin(base_url, html.unescape(href_match.group(1))))
    return urls


def extract_href_urls(document: str, base_url: str) -> List[str]:
    urls: List[str] = []
    seen = set()
    for match in re.finditer(r"\bhref=([\"'])(.*?)\1", document, flags=re.I | re.S):
        value = html.unescape(match.group(2)).strip()
        if not value or value.startswith(("#", "mailto:", "tel:", "data:", "javascript:")):
            continue
        absolute = urllib.parse.urljoin(base_url, value)
        canonical = canonical_page_url(absolute)
        if canonical not in seen:
            seen.add(canonical)
            urls.append(canonical)
    return urls


def absolutize_links(fragment: str, base_url: str) -> str:
    def repl(match: re.Match[str]) -> str:
        attr, quote, value = match.group(1), match.group(2), html.unescape(match.group(3))
        if value.startswith(("#", "mailto:", "tel:", "data:", "javascript:")):
            return match.group(0)
        absolute = urllib.parse.urljoin(base_url, value)
        return f'{attr}={quote}{html.escape(absolute, quote=True)}{quote}'

    return re.sub(r"\b(src|href)=([\"'])(.*?)\2", repl, fragment, flags=re.I)


def canonical_page_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    scheme = (parsed.scheme or "https").lower()
    netloc = parsed.netloc.lower()
    path = parsed.path.rstrip("/") or "/"
    return urllib.parse.urlunparse((scheme, netloc, path, "", "", ""))


def article_root_url(url: str) -> str:
    canonical = canonical_page_url(url)
    parsed = urllib.parse.urlparse(canonical)
    parts = [part for part in parsed.path.split("/") if part]
    root_parts: List[str] = []
    for part in parts:
        if part == "offset" or re.match(r"iter\d*_limit$", part, flags=re.I):
            break
        root_parts.append(part)
    if root_parts and re.search(r"\.x?html?$", root_parts[-1], flags=re.I):
        root_parts[-1] = re.sub(r"\.x?html?$", "", root_parts[-1], flags=re.I)
    root_path = "/" + "/".join(root_parts)
    return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, root_path.rstrip("/") or "/", "", "", ""))


def is_article_iteration_url(url: str, root_url: str) -> bool:
    canonical = canonical_page_url(url)
    if canonical == root_url:
        return False
    if article_root_url(canonical) != root_url:
        return False
    path = urllib.parse.urlparse(canonical).path
    return bool(
        re.search(r"/offset/\d+(?:/|$)", path)
        or re.search(r"/iter[^/]*/\d+(?:/|$)", path, flags=re.I)
        or re.search(r"/iter\d*_limit/\d+(?:/|$)", path, flags=re.I)
    )


def iteration_sort_key(url: str) -> Tuple[int, int, str]:
    path = urllib.parse.urlparse(url).path
    offset_match = re.search(r"/offset/(\d+)(?:/|$)", path)
    iter_match = re.search(r"/iter[^/]*/(\d+)(?:/|$)", path, flags=re.I)
    offset = int(offset_match.group(1)) if offset_match else 0
    iter_limit = int(iter_match.group(1)) if iter_match else 0
    return (offset, iter_limit, url)


def rewrite_known_chapter_links(fragment: str, chapter_paths: Dict[str, str]) -> str:
    def repl(match: re.Match[str]) -> str:
        quote, value = match.group(1), html.unescape(match.group(2))
        if value.startswith(("#", "mailto:", "tel:", "data:", "javascript:")):
            return match.group(0)
        parsed = urllib.parse.urlparse(value)
        key = canonical_page_url(urllib.parse.urlunparse(parsed._replace(fragment="")))
        target = chapter_paths.get(key)
        if not target:
            return match.group(0)
        if parsed.fragment:
            target = f"{target}#{parsed.fragment}"
        return f'href={quote}{html.escape(target, quote=True)}{quote}'

    return re.sub(r"\bhref=([\"'])(.*?)\1", repl, fragment, flags=re.I)


@dataclass
class Resource:
    url: str
    epub_path: str
    html_data_uri: str
    media_type: str
    data: bytes


@dataclass
class ResourceCache:
    quiet: bool = False
    resources: Dict[str, Resource] = field(default_factory=dict)

    def fetch(self, url: str, folder: str = "images") -> Optional[Resource]:
        if url.startswith("data:") or url.startswith("#"):
            return None
        url = urllib.parse.urldefrag(url)[0]
        if not url:
            return None
        if url in self.resources:
            return self.resources[url]
        try:
            data, final_url, content_type = fetch_bytes(url)
        except Exception as exc:
            log(f"[warn] resource fetch failed: {url} ({exc})", self.quiet)
            return None
        ext = guess_ext(final_url, content_type)
        digest = hashlib.sha1(final_url.encode("utf-8")).hexdigest()[:16]
        media_type = content_type.split(";")[0].strip() or mime_for_path("x" + ext)
        epub_path = f"{folder}/{digest}{ext}"
        html_data_uri = "data:%s;base64,%s" % (
            media_type,
            base64.b64encode(data).decode("ascii"),
        )
        resource = Resource(final_url, epub_path, html_data_uri, media_type, data)
        self.resources[url] = resource
        self.resources[final_url] = resource
        return resource


def rewrite_fragment_resources(
    fragment: str,
    base_url: str,
    cache: ResourceCache,
    mode: str,
) -> str:
    def repl(match: re.Match[str]) -> str:
        attr, quote, value = match.group(1), match.group(2), html.unescape(match.group(3))
        if attr.lower() != "src" or value.startswith("data:"):
            return match.group(0)
        absolute = urllib.parse.urljoin(base_url, value)
        resource = cache.fetch(absolute, "images")
        if not resource:
            return f'{attr}={quote}{html.escape(absolute, quote=True)}{quote}'
        rewritten = "../" + resource.epub_path if mode == "epub" else resource.html_data_uri
        return f'{attr}={quote}{html.escape(rewritten, quote=True)}{quote}'

    return re.sub(r"\b(src|href)=([\"'])(.*?)\2", repl, fragment, flags=re.I)


def rewrite_css_urls(css: str, css_url: str, cache: ResourceCache, mode: str) -> str:
    def repl(match: re.Match[str]) -> str:
        raw = match.group(1).strip().strip("\"'")
        if raw.startswith(("data:", "#", "about:")):
            return match.group(0)
        absolute = urllib.parse.urljoin(css_url, raw)
        folder = "fonts" if re.search(r"\.(woff2?|ttf|otf|eot)(\?|$)", raw, re.I) else "images"
        resource = cache.fetch(absolute, folder)
        if not resource:
            return f"url({raw})"
        rewritten = "../" + resource.epub_path if mode == "epub" else resource.html_data_uri
        return f"url({rewritten})"

    return re.sub(r"url\(([^)]+)\)", repl, css)


def collect_css_from_urls(urls: Iterable[str], cache: ResourceCache, mode: str) -> str:
    css_chunks = []
    for stylesheet_url in urls:
        try:
            data, final_url, content_type = fetch_bytes(stylesheet_url)
            css = decode_html(data, content_type)
        except Exception as exc:
            log(f"[warn] stylesheet fetch failed: {stylesheet_url} ({exc})", cache.quiet)
            continue
        css_chunks.append(f"/* {final_url} */\n{rewrite_css_urls(css, final_url, cache, mode)}")
    return "\n\n".join(css_chunks)


@dataclass
class Article:
    source_url: str
    final_url: str
    title: str
    content_html: str
    stylesheet_urls: List[str]
    page_links: List[str]
    include_site_css: bool
    fetched_at: str
    cache: ResourceCache


def load_article(
    source: str,
    quiet: bool = False,
    include_site_css: bool = True,
    cache: Optional[ResourceCache] = None,
) -> Article:
    cache = cache or ResourceCache(quiet=quiet)
    parsed_source = urllib.parse.urlparse(source)
    if re.match(r"https?://", source, flags=re.I):
        url = normalize_url(source)
        log(f"[fetch] {url}", quiet)
        data, final_url, content_type = fetch_bytes(url)
        document = decode_html(data, content_type)
        base_url = final_url
    elif parsed_source.scheme == "file":
        path = Path(urllib.request.url2pathname(parsed_source.path))
        document = path.read_text(encoding="utf-8")
        final_url = path.resolve().as_uri()
        base_url = final_url
    else:
        path = Path(source)
        document = path.read_text(encoding="utf-8")
        final_url = path.resolve().as_uri()
        base_url = final_url

    title = extract_title(document)
    content = extract_content(document)
    content = absolutize_links(content, base_url)
    return Article(
        source_url=source,
        final_url=final_url,
        title=title,
        content_html=content,
        stylesheet_urls=extract_stylesheet_urls(document, base_url),
        page_links=extract_href_urls(content, base_url),
        include_site_css=include_site_css,
        fetched_at=time.strftime("%Y-%m-%d %H:%M:%S"),
        cache=cache,
    )


def xhtml_document(title: str, body: str, css_files: Iterable[str]) -> str:
    links = "\n".join(
        f'    <link rel="stylesheet" type="text/css" href="{html.escape(css)}" />'
        for css in css_files
    )
    return f'''<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN">
  <head>
    <meta charset="utf-8" />
    <title>{html.escape(title)}</title>
{links}
  </head>
  <body>
    <div class="book-frame">
      <h1>{html.escape(title)}</h1>
{body}
    </div>
  </body>
</html>
'''


def make_opf_document(title: str, source_url: str, manifest_items: str, spine_items: str) -> str:
    identifier = f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, source_url)}"
    return f'''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="BookId">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:identifier id="BookId">{identifier}</dc:identifier>
    <dc:title>{html.escape(title)}</dc:title>
    <dc:language>zh-CN</dc:language>
    <dc:creator>SCP Foundation / converted by scp_to_ireader.py</dc:creator>
    <dc:source>{html.escape(source_url)}</dc:source>
    <dc:date>{time.strftime("%Y-%m-%d")}</dc:date>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml" />
{manifest_items}
  </manifest>
  <spine toc="ncx">
{spine_items}
  </spine>
</package>
'''


def make_opf(article: Article, manifest_items: str, spine_items: str) -> str:
    return make_opf_document(article.title, article.final_url, manifest_items, spine_items)


def make_ncx_document(title: str, source_url: str, nav_points: str) -> str:
    uid = uuid.uuid5(uuid.NAMESPACE_URL, source_url)
    return f'''<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head>
    <meta name="dtb:uid" content="urn:uuid:{uid}" />
    <meta name="dtb:depth" content="1" />
    <meta name="dtb:totalPageCount" content="0" />
    <meta name="dtb:maxPageNumber" content="0" />
  </head>
  <docTitle><text>{html.escape(title)}</text></docTitle>
  <navMap>
{nav_points}
  </navMap>
</ncx>
'''


def make_ncx(article: Article) -> str:
    nav_points = f'''    <navPoint id="navPoint-1" playOrder="1">
      <navLabel><text>{html.escape(article.title)}</text></navLabel>
      <content src="text/chapter001.xhtml" />
    </navPoint>'''
    return make_ncx_document(article.title, article.final_url, nav_points)


def chapter_display_titles(articles: List[Article]) -> List[str]:
    title_counts: Dict[str, int] = {}
    for article in articles:
        title_counts[article.title] = title_counts.get(article.title, 0) + 1
    seen: Dict[str, int] = {}
    titles: List[str] = []
    for article in articles:
        seen[article.title] = seen.get(article.title, 0) + 1
        if title_counts[article.title] > 1:
            titles.append(f"{article.title} ({seen[article.title]})")
        else:
            titles.append(article.title)
    return titles


def write_epub(article: Article, output_path: Path) -> None:
    body = rewrite_fragment_resources(article.content_html, article.final_url, article.cache, "epub")
    site_css = (
        collect_css_from_urls(article.stylesheet_urls, article.cache, "epub")
        if article.include_site_css
        else ""
    )
    chapter = xhtml_document(
        article.title,
        body,
        ["../styles/ireader.css", "../styles/site.css"],
    )
    manifest = [
        '    <item id="chapter001" href="text/chapter001.xhtml" media-type="application/xhtml+xml" />',
        '    <item id="ireadercss" href="styles/ireader.css" media-type="text/css" />',
        '    <item id="sitecss" href="styles/site.css" media-type="text/css" />',
    ]
    for index, resource in enumerate(
        {resource.epub_path: resource for resource in article.cache.resources.values()}.values(),
        start=1,
    ):
        manifest.append(
            f'    <item id="res{index}" href="{html.escape(resource.epub_path)}" '
            f'media-type="{html.escape(resource.media_type)}" />'
        )
    manifest_items = "\n".join(manifest)
    spine_items = '    <itemref idref="chapter001" />'

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w") as book:
        book.writestr(
            zipfile.ZipInfo("mimetype"),
            "application/epub+zip",
            compress_type=zipfile.ZIP_STORED,
        )
        book.writestr("META-INF/container.xml", '''<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml" />
  </rootfiles>
</container>
''')
        book.writestr("OEBPS/content.opf", make_opf(article, manifest_items, spine_items))
        book.writestr("OEBPS/toc.ncx", make_ncx(article))
        book.writestr("OEBPS/text/chapter001.xhtml", chapter)
        book.writestr("OEBPS/styles/ireader.css", DEFAULT_IREADER_CSS + "\n")
        book.writestr("OEBPS/styles/site.css", site_css + "\n")
        written = set()
        for resource in article.cache.resources.values():
            if resource.epub_path in written:
                continue
            written.add(resource.epub_path)
            book.writestr("OEBPS/" + resource.epub_path, resource.data)


def write_merged_epub(articles: List[Article], output_path: Path, book_title: Optional[str] = None) -> None:
    if not articles:
        raise ValueError("No articles to merge.")
    book_title = book_title or articles[0].title
    shared_cache = articles[0].cache
    chapter_titles = chapter_display_titles(articles)
    chapter_paths = {
        canonical_page_url(article.final_url): f"chapter{index:03d}.xhtml"
        for index, article in enumerate(articles, start=1)
    }
    site_css = (
        collect_css_from_urls(
            dict.fromkeys(
                url
                for article in articles
                if article.include_site_css
                for url in article.stylesheet_urls
            ).keys(),
            shared_cache,
            "epub",
        )
        if any(article.include_site_css for article in articles)
        else ""
    )
    chapters: List[Tuple[str, str]] = []
    for index, article in enumerate(articles, start=1):
        body = rewrite_known_chapter_links(article.content_html, chapter_paths)
        body = rewrite_fragment_resources(body, article.final_url, shared_cache, "epub")
        chapter = xhtml_document(
            chapter_titles[index - 1],
            body,
            ["../styles/ireader.css", "../styles/site.css"],
        )
        chapters.append((f"text/chapter{index:03d}.xhtml", chapter))

    manifest = [
        f'    <item id="chapter{index:03d}" href="text/chapter{index:03d}.xhtml" media-type="application/xhtml+xml" />'
        for index in range(1, len(articles) + 1)
    ]
    manifest.extend(
        [
            '    <item id="ireadercss" href="styles/ireader.css" media-type="text/css" />',
            '    <item id="sitecss" href="styles/site.css" media-type="text/css" />',
        ]
    )
    for index, resource in enumerate(
        {resource.epub_path: resource for resource in shared_cache.resources.values()}.values(),
        start=1,
    ):
        manifest.append(
            f'    <item id="res{index}" href="{html.escape(resource.epub_path)}" '
            f'media-type="{html.escape(resource.media_type)}" />'
        )
    manifest_items = "\n".join(manifest)
    spine_items = "\n".join(
        f'    <itemref idref="chapter{index:03d}" />'
        for index in range(1, len(articles) + 1)
    )
    nav_points = "\n".join(
        f'''    <navPoint id="navPoint-{index}" playOrder="{index}">
      <navLabel><text>{html.escape(chapter_titles[index - 1])}</text></navLabel>
      <content src="text/chapter{index:03d}.xhtml" />
    </navPoint>'''
        for index in range(1, len(articles) + 1)
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w") as book:
        book.writestr(
            zipfile.ZipInfo("mimetype"),
            "application/epub+zip",
            compress_type=zipfile.ZIP_STORED,
        )
        book.writestr("META-INF/container.xml", '''<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml" />
  </rootfiles>
</container>
''')
        book.writestr("OEBPS/content.opf", make_opf_document(book_title, articles[0].final_url, manifest_items, spine_items))
        book.writestr("OEBPS/toc.ncx", make_ncx_document(book_title, articles[0].final_url, nav_points))
        for path, chapter in chapters:
            book.writestr("OEBPS/" + path, chapter)
        book.writestr("OEBPS/styles/ireader.css", DEFAULT_IREADER_CSS + "\n")
        book.writestr("OEBPS/styles/site.css", site_css + "\n")
        written = set()
        for resource in shared_cache.resources.values():
            if resource.epub_path in written:
                continue
            written.add(resource.epub_path)
            book.writestr("OEBPS/" + resource.epub_path, resource.data)


def write_single_html(article: Article, output_path: Path) -> None:
    html_cache = ResourceCache(quiet=article.cache.quiet)
    body = rewrite_fragment_resources(article.content_html, article.final_url, html_cache, "html")
    site_css = (
        collect_css_from_urls(article.stylesheet_urls, html_cache, "html")
        if article.include_site_css
        else ""
    )
    document = f'''<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(article.title)}</title>
  <style>{DEFAULT_IREADER_CSS}</style>
  <style>{site_css}</style>
</head>
<body>
  <main class="book-frame">
    <h1>{html.escape(article.title)}</h1>
{body}
  </main>
</body>
</html>
'''
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(document, encoding="utf-8")


def write_merged_html(articles: List[Article], output_path: Path, book_title: Optional[str] = None) -> None:
    if not articles:
        raise ValueError("No articles to merge.")
    book_title = book_title or articles[0].title
    html_cache = ResourceCache(quiet=articles[0].cache.quiet)
    chapter_titles = chapter_display_titles(articles)
    anchors = {
        canonical_page_url(article.final_url): f"#chapter-{index:03d}"
        for index, article in enumerate(articles, start=1)
    }
    chapters = []
    for index, article in enumerate(articles, start=1):
        body = rewrite_known_chapter_links(article.content_html, anchors)
        body = rewrite_fragment_resources(body, article.final_url, html_cache, "html")
        chapters.append(
            f'''    <section id="chapter-{index:03d}">
      <h1>{html.escape(chapter_titles[index - 1])}</h1>
{body}
    </section>'''
        )
    site_css = (
        collect_css_from_urls(
            dict.fromkeys(
                url
                for article in articles
                if article.include_site_css
                for url in article.stylesheet_urls
            ).keys(),
            html_cache,
            "html",
        )
        if any(article.include_site_css for article in articles)
        else ""
    )
    document = f'''<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(book_title)}</title>
  <style>{DEFAULT_IREADER_CSS}</style>
  <style>{site_css}</style>
</head>
<body>
  <main class="book-frame">
{chr(10).join(chapters)}
  </main>
</body>
</html>
'''
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(document, encoding="utf-8")


def convert_source(source: str, output_dir: Path, fmt: str, quiet: bool, include_site_css: bool) -> List[Path]:
    article = load_article(source, quiet=quiet, include_site_css=include_site_css)
    root_url = article_root_url(article.final_url)
    iteration_links = [
        link
        for link in article.page_links
        if is_article_iteration_url(link, root_url)
    ]
    if iteration_links:
        log(
            f"[warn] found {len(iteration_links)} possible iteration page link(s). "
            "Use --auto-pages to merge them into one book.",
            quiet,
        )
    stem = safe_filename(article.title)
    outputs: List[Path] = []
    if fmt in {"epub", "all"}:
        epub_path = output_dir / f"{stem}.epub"
        write_epub(article, epub_path)
        outputs.append(epub_path)
        log(f"[ok] {epub_path}", quiet)
    if fmt in {"html", "all"}:
        html_path = output_dir / f"{stem}.html"
        write_single_html(article, html_path)
        outputs.append(html_path)
        log(f"[ok] {html_path}", quiet)
    return outputs


def expand_offset_sources(sources: List[str], offset_pages: int) -> List[str]:
    if offset_pages <= 1:
        return sources
    if len(sources) != 1:
        raise ValueError("--offset-pages can only be used with one base URL.")
    source = re.sub(r"/offset/\d+/?$", "", sources[0].rstrip("/"))
    expanded = [source]
    expanded.extend(f"{source}/offset/{index}" for index in range(1, offset_pages))
    return expanded


def discover_iteration_articles(
    source: str,
    quiet: bool,
    include_site_css: bool,
    max_pages: int,
) -> List[Article]:
    shared_cache = ResourceCache(quiet=quiet)
    seed = load_article(source, quiet=quiet, include_site_css=include_site_css, cache=shared_cache)
    root_url = article_root_url(seed.final_url)
    articles_by_url: Dict[str, Article] = {canonical_page_url(seed.final_url): seed}
    pending = [
        link
        for link in seed.page_links
        if is_article_iteration_url(link, root_url)
    ]
    seen = set(articles_by_url)

    while pending and len(articles_by_url) < max_pages:
        next_url = sorted(
            (url for url in pending if canonical_page_url(url) not in seen),
            key=iteration_sort_key,
        )
        if not next_url:
            break
        url = next_url[0]
        pending = [item for item in pending if canonical_page_url(item) != canonical_page_url(url)]
        key = canonical_page_url(url)
        seen.add(key)
        try:
            article = load_article(url, quiet=quiet, include_site_css=include_site_css, cache=shared_cache)
        except Exception as exc:
            log(f"[warn] auto page skipped: {url} ({exc})", quiet)
            continue
        articles_by_url[canonical_page_url(article.final_url)] = article
        for link in article.page_links:
            link_key = canonical_page_url(link)
            if link_key not in seen and is_article_iteration_url(link, root_url):
                pending.append(link)

    articles = list(articles_by_url.values())
    articles.sort(key=lambda article: iteration_sort_key(canonical_page_url(article.final_url)))
    log(f"[auto] discovered {len(articles)} page(s)", quiet)
    return articles


def convert_sources_merged(
    sources: List[str],
    output_dir: Path,
    fmt: str,
    quiet: bool,
    include_site_css: bool,
    book_title: Optional[str] = None,
) -> List[Path]:
    shared_cache = ResourceCache(quiet=quiet)
    articles = [
        load_article(source, quiet=quiet, include_site_css=include_site_css, cache=shared_cache)
        for source in sources
    ]
    title = book_title or articles[0].title
    stem = safe_filename(title)
    outputs: List[Path] = []
    if fmt in {"epub", "all"}:
        epub_path = output_dir / f"{stem}.epub"
        write_merged_epub(articles, epub_path, title)
        outputs.append(epub_path)
        log(f"[ok] {epub_path}", quiet)
    if fmt in {"html", "all"}:
        html_path = output_dir / f"{stem}.html"
        write_merged_html(articles, html_path, title)
        outputs.append(html_path)
        log(f"[ok] {html_path}", quiet)
    return outputs


def write_articles_merged(
    articles: List[Article],
    output_dir: Path,
    fmt: str,
    quiet: bool,
    book_title: Optional[str] = None,
) -> List[Path]:
    title = book_title or articles[0].title
    stem = safe_filename(title)
    outputs: List[Path] = []
    if fmt in {"epub", "all"}:
        epub_path = output_dir / f"{stem}.epub"
        write_merged_epub(articles, epub_path, title)
        outputs.append(epub_path)
        log(f"[ok] {epub_path}", quiet)
    if fmt in {"html", "all"}:
        html_path = output_dir / f"{stem}.html"
        write_merged_html(articles, html_path, title)
        outputs.append(html_path)
        log(f"[ok] {html_path}", quiet)
    return outputs


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Convert SCP Foundation/Wikidot articles to iReader Neo3 friendly EPUB files.",
    )
    parser.add_argument("sources", nargs="+", help="SCP page URL(s), or local HTML file path(s).")
    parser.add_argument("-o", "--output", default="output", help="Output directory. Default: output")
    parser.add_argument(
        "-f",
        "--format",
        choices=["epub", "html", "all"],
        default="all",
        help="Output format. Default: all",
    )
    parser.add_argument(
        "--no-site-css",
        action="store_true",
        help="Skip downloading Wikidot CSS and use the iReader fallback style only.",
    )
    parser.add_argument(
        "--merge",
        action="store_true",
        help="Merge all input pages into one EPUB/HTML, one input page per chapter.",
    )
    parser.add_argument(
        "--offset-pages",
        type=int,
        default=0,
        metavar="N",
        help="Expand one base URL into N Wikidot offset pages: base, base/offset/1, ...",
    )
    parser.add_argument(
        "--auto-pages",
        action="store_true",
        help="Discover linked offset/iteration pages from one base URL and merge them.",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=30,
        metavar="N",
        help="Safety limit for --auto-pages. Default: 30",
    )
    parser.add_argument(
        "--title",
        help="Book title for --merge output. Defaults to the first page title.",
    )
    parser.add_argument("-q", "--quiet", action="store_true", help="Only print errors.")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    output_dir = Path(args.output)
    if args.auto_pages and len(args.sources) != 1:
        print("[error] --auto-pages can only be used with one base URL.", file=sys.stderr)
        return 1
    try:
        sources = expand_offset_sources(args.sources, args.offset_pages)
    except ValueError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1
    failures = 0
    if args.auto_pages:
        try:
            articles = discover_iteration_articles(
                sources[0],
                quiet=args.quiet,
                include_site_css=not args.no_site_css,
                max_pages=args.max_pages,
            )
            write_articles_merged(
                articles,
                output_dir=output_dir,
                fmt=args.format,
                quiet=args.quiet,
                book_title=args.title,
            )
        except (OSError, urllib.error.URLError, ValueError, RuntimeError) as exc:
            print(f"[error] auto-pages failed: {exc}", file=sys.stderr)
            return 1
        return 0
    if args.merge or args.offset_pages > 1:
        try:
            convert_sources_merged(
                sources,
                output_dir=output_dir,
                fmt=args.format,
                quiet=args.quiet,
                include_site_css=not args.no_site_css,
                book_title=args.title,
            )
        except (OSError, urllib.error.URLError, ValueError, RuntimeError) as exc:
            print(f"[error] merge failed: {exc}", file=sys.stderr)
            return 1
        return 0
    for source in sources:
        try:
            convert_source(
                source,
                output_dir=output_dir,
                fmt=args.format,
                quiet=args.quiet,
                include_site_css=not args.no_site_css,
            )
        except (OSError, urllib.error.URLError, ValueError, RuntimeError) as exc:
            failures += 1
            print(f"[error] {source}: {exc}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
