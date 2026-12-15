"""Offline SEO and discoverability checks for the public website."""

from __future__ import annotations

import json
import re
import struct
import tomllib
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
WEBSITE = REPO_ROOT / "website"
SITE = "https://neiyako.github.io/ResearchDataHub/"
SITEMAP_NS = {
    "s": "http://www.sitemaps.org/schemas/sitemap/0.9",
    "x": "http://www.w3.org/1999/xhtml",
}


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.charset: str | None = None
        self.lang: str | None = None
        self.metas: dict[str, list[str]] = {}
        self.links: list[dict[str, str]] = []
        self.anchors: list[dict[str, str]] = []
        self.ids: set[str] = set()
        self.json_ld_raw: list[str] = []
        self._in_ld_json = False
        self._ld_buffer: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        data = {key: value or "" for key, value in attrs}
        if tag == "html":
            self.lang = data.get("lang")
        if data.get("id"):
            self.ids.add(data["id"])
        if tag == "meta":
            if data.get("charset"):
                self.charset = data["charset"]
            key = data.get("name") or data.get("property")
            if key:
                self.metas.setdefault(key, []).append(data.get("content", ""))
        if tag == "link":
            self.links.append(data)
        if tag == "a":
            self.anchors.append(data)
        if tag == "script" and data.get("type") == "application/ld+json":
            self._in_ld_json = True
            self._ld_buffer = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._in_ld_json:
            self._in_ld_json = False
            self.json_ld_raw.append("".join(self._ld_buffer))

    def handle_data(self, data: str) -> None:
        if self._in_ld_json:
            self._ld_buffer.append(data)


@dataclass
class Page:
    path: Path
    text: str
    charset: str | None
    lang: str | None
    metas: dict[str, list[str]] = field(default_factory=dict)
    links: list[dict[str, str]] = field(default_factory=list)
    anchors: list[dict[str, str]] = field(default_factory=list)
    ids: set[str] = field(default_factory=set)
    json_ld: list[Any] = field(default_factory=list)


_PAGES: dict[Path, Page] = {}


def _page(path: Path) -> Page:
    if path not in _PAGES:
        text = path.read_text(encoding="utf-8")
        parser = _PageParser()
        parser.feed(text)
        _PAGES[path] = Page(
            path=path,
            text=text,
            charset=parser.charset,
            lang=parser.lang,
            metas=parser.metas,
            links=parser.links,
            anchors=parser.anchors,
            ids=parser.ids,
            json_ld=[json.loads(raw) for raw in parser.json_ld_raw],
        )
    return _PAGES[path]


ALL_HTML = sorted(WEBSITE.rglob("*.html"))
INDEXABLE_HTML = [path for path in ALL_HTML if path.name != "404.html"]


def _page_url(path: Path) -> str:
    rel = path.relative_to(WEBSITE).as_posix().removesuffix("index.html")
    return SITE + rel


PAGE_URLS = {path: _page_url(path) for path in ALL_HTML}


def _meta(page: Page, key: str) -> str:
    values = page.metas.get(key, [])
    return values[0] if values else ""


def _title(page: Page) -> str:
    match = re.search(r"<title>(.*?)</title>", page.text, re.S)
    assert match is not None, page.path
    return match.group(1).strip()


def _ld_objects(page: Page) -> list[dict[str, Any]]:
    objects: list[dict[str, Any]] = []
    for block in page.json_ld:
        entries = block if isinstance(block, list) else [block]
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            graph = entry.get("@graph")
            if isinstance(graph, list):
                objects.extend(item for item in graph if isinstance(item, dict))
            else:
                objects.append(entry)
    return objects


def _ld_by_type(page: Page, type_name: str) -> list[dict[str, Any]]:
    return [obj for obj in _ld_objects(page) if obj.get("@type") == type_name]


def _site_path(url: str) -> Path:
    assert url.startswith(SITE), url
    rel = url[len(SITE) :].split("#", 1)[0].split("?", 1)[0]
    target = WEBSITE / rel
    if not rel or rel.endswith("/"):
        target = target / "index.html"
    return target


def _requires(obj: dict[str, Any], *keys: str) -> None:
    for key in keys:
        assert key in obj, f"missing {key} in {obj.get('@type')}"
        assert obj[key] not in ("", None, [], {}), f"empty {key} in {obj.get('@type')}"


def _assert_publisher_logo(publisher: dict[str, Any]) -> None:
    _requires(publisher, "name", "url", "logo")
    logo = publisher["logo"]
    assert logo["@type"] == "ImageObject"
    assert _site_path(logo["url"]) == WEBSITE / "assets" / "logo.png"
    assert logo["width"] == 256
    assert logo["height"] == 256


def _png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def test_indexable_pages_have_complete_head_metadata() -> None:
    for path in INDEXABLE_HTML:
        page = _page(path)
        url = PAGE_URLS[path]
        assert page.charset == "utf-8", path
        assert page.lang in {"en", "zh-CN"}, path
        assert len(_title(page)) <= 70, path
        description = _meta(page, "description")
        assert 40 <= len(description) <= 160, (path, len(description))
        assert _meta(page, "viewport"), path
        assert _meta(page, "color-scheme"), path
        robots = _meta(page, "robots")
        assert "index" in robots, path
        assert "follow" in robots, path
        canonical = [link.get("href") for link in page.links if link.get("rel") == "canonical"]
        assert canonical == [url], path
        icons = [link for link in page.links if link.get("rel") == "icon"]
        touch_icons = [link for link in page.links if link.get("rel") == "apple-touch-icon"]
        llms_links = [
            link
            for link in page.links
            if link.get("rel") == "alternate" and link.get("type") == "text/plain"
        ]
        assert icons, path
        assert icons[0].get("href"), path
        assert touch_icons, path
        assert touch_icons[0].get("href", "").endswith("assets/logo.png"), path
        assert [link.get("href") for link in llms_links] == [SITE + "llms.txt"], path
        alternates = {
            (link.get("hreflang"), link.get("href")) for link in page.links if link.get("hreflang")
        }
        assert (page.lang, url) in alternates, path
        assert any(code == "x-default" and href.startswith(SITE) for code, href in alternates), path
        for _, href in alternates:
            assert href.startswith(SITE), path


def test_hreflang_alternates_are_reciprocal_for_localized_pages() -> None:
    english = _page(WEBSITE / "index.html")
    chinese = _page(WEBSITE / "zh" / "index.html")
    expected = {
        "en": SITE,
        "zh-CN": SITE + "zh/",
        "x-default": SITE,
    }
    for page in (english, chinese):
        alternates = {link["hreflang"]: link["href"] for link in page.links if link.get("hreflang")}
        assert alternates == expected, page.path


def test_social_metadata_is_complete() -> None:
    for path in INDEXABLE_HTML:
        page = _page(path)
        url = PAGE_URLS[path]
        title = _title(page)
        assert _meta(page, "og:type") in {"website", "article"}, path
        assert _meta(page, "og:site_name") == "ResearchDataHub", path
        assert _meta(page, "og:title") == title, path
        assert _meta(page, "og:description"), path
        assert _meta(page, "og:url") == url, path
        assert _meta(page, "og:image") == SITE + "assets/og.png", path
        assert _meta(page, "og:image:type") == "image/png", path
        assert _meta(page, "og:image:width") == "1200", path
        assert _meta(page, "og:image:height") == "630", path
        assert _meta(page, "og:image:alt"), path
        assert _meta(page, "og:locale") in {"en_US", "zh_CN"}, path
        assert _meta(page, "twitter:card") == "summary_large_image", path
        assert _meta(page, "twitter:title") == title, path
        assert _meta(page, "twitter:description"), path
        assert _meta(page, "twitter:image") == SITE + "assets/og.png", path
        assert _meta(page, "twitter:image:alt"), path
        if _meta(page, "og:type") == "article":
            for key in ("article:published_time", "article:modified_time"):
                assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", _meta(page, key)), (path, key)


def test_structured_data_is_valid_and_enriched() -> None:
    expected_types = {
        "index.html": {"SoftwareApplication", "WebSite"},
        "zh/index.html": {"SoftwareApplication", "WebSite"},
        "docs/index.html": {"CollectionPage", "BreadcrumbList"},
        "docs/era5-download/index.html": {"TechArticle", "BreadcrumbList"},
        "docs/gee-export/index.html": {"TechArticle", "BreadcrumbList"},
        "docs/faq/index.html": {"FAQPage", "BreadcrumbList"},
    }
    for path in INDEXABLE_HTML:
        page = _page(path)
        rel = path.relative_to(WEBSITE).as_posix()
        objects = _ld_objects(page)
        assert objects, rel
        types = {obj.get("@type") for obj in objects}
        assert expected_types[rel] <= types, (rel, types)
        for obj in objects:
            assert obj.get("@context") == "https://schema.org", (rel, obj.get("@type"))
            assert isinstance(obj.get("@type"), str), rel
        if "BreadcrumbList" in expected_types[rel]:
            breadcrumbs = _ld_by_type(page, "BreadcrumbList")
            assert len(breadcrumbs) == 1, rel
            items = breadcrumbs[0]["itemListElement"]
            assert len(items) >= 2, rel
            for index, item in enumerate(items, start=1):
                assert item["@type"] == "ListItem"
                assert item["position"] == index
                assert item["name"]
                assert _site_path(item["item"]).is_file(), item["item"]

    english = _page(WEBSITE / "index.html")
    for app in _ld_by_type(english, "SoftwareApplication"):
        _requires(
            app,
            "name",
            "description",
            "url",
            "applicationCategory",
            "operatingSystem",
            "softwareVersion",
            "softwareRequirements",
            "license",
            "author",
            "publisher",
            "image",
            "screenshot",
        )
        assert app["url"] == SITE
        assert app["inLanguage"] == "en"
        _assert_publisher_logo(app["publisher"])
        assert _site_path(app["image"]).is_file()
        assert _site_path(app["screenshot"]["url"]).is_file()
    for site in _ld_by_type(english, "WebSite"):
        _requires(site, "name", "url", "inLanguage", "publisher")
        assert site["url"] == SITE
        assert site["inLanguage"] == "en"
        _assert_publisher_logo(site["publisher"])

    chinese = _page(WEBSITE / "zh" / "index.html")
    for app in _ld_by_type(chinese, "SoftwareApplication"):
        assert app["inLanguage"] == "zh-CN"
        assert app["url"] == SITE + "zh/"
        _assert_publisher_logo(app["publisher"])
        assert _site_path(app["image"]).is_file()
        assert _site_path(app["screenshot"]["url"]).is_file()
    for site in _ld_by_type(chinese, "WebSite"):
        assert site["inLanguage"] == "zh-CN"
        assert site["url"] == SITE + "zh/"
        _assert_publisher_logo(site["publisher"])

    docs = _page(WEBSITE / "docs" / "index.html")
    collections = _ld_by_type(docs, "CollectionPage")
    assert len(collections) == 1
    collection = collections[0]
    _requires(
        collection,
        "name",
        "description",
        "url",
        "inLanguage",
        "dateModified",
        "hasPart",
        "publisher",
    )
    assert collection["url"] == SITE + "docs/"
    assert collection["inLanguage"] == "en"
    assert date.fromisoformat(collection["dateModified"])
    _assert_publisher_logo(collection["publisher"])
    parts = collection["hasPart"]
    assert len(parts) >= 3
    for part in parts:
        assert _site_path(part["url"]).is_file(), part["url"]

    for rel in ("docs/era5-download/index.html", "docs/gee-export/index.html"):
        page = _page(WEBSITE / rel)
        articles = _ld_by_type(page, "TechArticle")
        assert len(articles) == 1, rel
        article = articles[0]
        _requires(
            article,
            "headline",
            "description",
            "inLanguage",
            "datePublished",
            "dateModified",
            "author",
            "publisher",
            "image",
            "mainEntityOfPage",
            "isPartOf",
            "about",
        )
        _assert_publisher_logo(article["publisher"])
        assert _site_path(article["image"]["url"]).is_file()
        published = date.fromisoformat(article["datePublished"])
        modified = date.fromisoformat(article["dateModified"])
        assert published <= modified
        assert _meta(page, "article:published_time") == article["datePublished"]
        assert _meta(page, "article:modified_time") == article["dateModified"]
        updated_match = re.search(r"Updated (\d{4}-\d{2}-\d{2})", page.text)
        assert updated_match is not None
        assert updated_match.group(1) == article["dateModified"]
        assert _meta(page, "og:locale") == "en_US"

    faq = _page(WEBSITE / "docs" / "faq" / "index.html")
    faq_pages = _ld_by_type(faq, "FAQPage")
    assert len(faq_pages) == 1
    faq_page = faq_pages[0]
    _requires(
        faq_page,
        "url",
        "inLanguage",
        "datePublished",
        "dateModified",
        "isPartOf",
        "publisher",
        "mainEntity",
    )
    assert faq_page["url"] == SITE + "docs/faq/"
    assert faq_page["inLanguage"] == "en"
    assert _meta(faq, "article:published_time") == faq_page["datePublished"]
    assert _meta(faq, "article:modified_time") == faq_page["dateModified"]
    _assert_publisher_logo(faq_page["publisher"])
    assert len(faq_page["mainEntity"]) >= 10
    for question in faq_page["mainEntity"]:
        assert question["@type"] == "Question"
        assert question["name"]
        assert question["acceptedAnswer"]["@type"] == "Answer"
        assert question["acceptedAnswer"]["text"]


def test_package_version_matches_site_metadata() -> None:
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = project["project"]["version"]
    citation = (REPO_ROOT / "CITATION.cff").read_text(encoding="utf-8")
    assert f"version: {version}" in citation
    for path in INDEXABLE_HTML:
        for app in _ld_by_type(_page(path), "SoftwareApplication"):
            assert app["softwareVersion"] == version, path
            assert app["releaseNotes"].endswith(f"/releases/tag/v{version}"), path
    for rel in ("website/llms.txt", "website/llms-full.txt"):
        assert f"Latest version: {version}" in (REPO_ROOT / rel).read_text(encoding="utf-8"), rel


def test_social_images_have_expected_dimensions() -> None:
    assert _png_size(WEBSITE / "assets" / "og.png") == (1200, 630)
    assert _png_size(WEBSITE / "assets" / "logo.png") == (256, 256)


def test_internal_links_anchors_and_github_links_resolve() -> None:
    for path in ALL_HTML:
        page = _page(path)
        for tag in (*page.links, *page.anchors):
            href = tag.get("href", "")
            if not href:
                continue
            base, _, fragment = href.partition("#")
            if href.startswith("#"):
                assert fragment in page.ids, (path, href)
                continue
            if base.startswith(SITE):
                target = _site_path(base)
                assert target.is_file(), (path, href)
                if fragment and target.suffix == ".html":
                    assert fragment in _page(target).ids, (path, href)
                continue
            if base.startswith(("http://", "https://")):
                continue
            if base.startswith("/ResearchDataHub/"):
                target = WEBSITE / base.removeprefix("/ResearchDataHub/")
            else:
                target = (path.parent / base).resolve()
            if base.endswith("/") or target.is_dir():
                target = target / "index.html"
            assert target.is_file(), (path, href)
            if fragment and target.suffix == ".html":
                assert fragment in _page(target).ids, (path, href)
        for repo_path in re.findall(
            r"https://github\.com/Neiyako/ResearchDataHub/(?:blob|tree)/main/([^\"#?)\s]+)",
            page.text,
        ):
            assert (REPO_ROOT / repo_path.rstrip("/")).exists(), (path, repo_path)
    not_found = _page(WEBSITE / "404.html")
    assert "noindex" in _meta(not_found, "robots")


def test_sitemap_matches_pages_and_dates() -> None:
    tree = ET.parse(WEBSITE / "sitemap.xml")
    nodes = tree.getroot().findall("s:url", SITEMAP_NS)
    locs: list[str] = []
    for node in nodes:
        loc = node.findtext("s:loc", namespaces=SITEMAP_NS)
        assert loc is not None
        locs.append(loc)
        target = _site_path(loc)
        assert target.is_file(), loc
        page = _page(target)
        canonical = [link.get("href") for link in page.links if link.get("rel") == "canonical"]
        assert canonical == [loc], loc
        lastmod_text = node.findtext("s:lastmod", namespaces=SITEMAP_NS)
        assert lastmod_text is not None
        lastmod = date.fromisoformat(lastmod_text)
        for obj in _ld_objects(page):
            if "dateModified" in obj:
                modified = date.fromisoformat(obj["dateModified"])
                assert lastmod >= modified, (loc, obj["dateModified"])
        updated_match = re.search(r"Updated (\d{4}-\d{2}-\d{2})", page.text)
        if updated_match is not None:
            assert updated_match.group(1) == lastmod_text, loc
        sitemap_alternates = {
            (link.get("hreflang"), link.get("href")) for link in node.findall("x:link", SITEMAP_NS)
        }
        if sitemap_alternates:
            page_alternates = {
                (link.get("hreflang"), link.get("href"))
                for link in page.links
                if link.get("hreflang")
            }
            assert sitemap_alternates == page_alternates, loc
    assert len(locs) == len(set(locs))
    assert set(locs) == {PAGE_URLS[path] for path in INDEXABLE_HTML}
    assert PAGE_URLS[WEBSITE / "404.html"] not in locs
    robots = (WEBSITE / "robots.txt").read_text(encoding="utf-8")
    assert f"Sitemap: {SITE}sitemap.xml" in robots
    assert "User-agent: *" in robots
    assert "Allow: /" in robots


def test_llms_files_and_install_commands_are_consistent() -> None:
    for rel in ("website/llms.txt", "website/llms-full.txt"):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        urls = set(re.findall(r"https://neiyako\.github\.io/ResearchDataHub/[^\s`\"<>)]*", text))
        assert urls, rel
        for url in urls:
            assert _site_path(url).is_file(), (rel, url)
    install_files = (
        "website/index.html",
        "website/zh/index.html",
        "website/docs/era5-download/index.html",
        "website/docs/gee-export/index.html",
        "website/llms.txt",
        "website/llms-full.txt",
    )
    for rel in install_files:
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        commands = re.findall(r'pip install -e "\.\[([^\]]+)\]"', text)
        assert commands, rel
        main_extras = [part.strip() for part in commands[0].split(",")]
        assert "api" in main_extras, (rel, commands)
