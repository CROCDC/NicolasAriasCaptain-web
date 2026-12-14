"""What a search engine reads off the site, checked without a browser.

Every URL the sitemap lists is fetched and held to the basics — a title and a
description of a useful length, one canonical on the public domain, one h1 —
and the JSON-LD is held to the page: it may only say what the page says.
"""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse

from app.services import media

#: The one domain every canonical, og:url and sitemap entry must name. The app
#: also answers on nicolasarias.nexttech.com.ar; that host must not compete.
PUBLIC_ORIGIN = "https://orzadelplata.com.ar"

#: Keys the JSON-LD must never carry: the site states none of these facts.
NEVER_INVENTED = {"aggregateRating", "review", "priceRange", "openingHours",
                  "openingHoursSpecification", "streetAddress", "postalCode",
                  "offers", "price", "geo"}


class _Head(HTMLParser):
    """The <head> facts a crawler reads, plus the h1 count and the JSON-LD."""

    def __init__(self) -> None:
        super().__init__()
        self.title = ""
        self.meta: dict[str, str] = {}
        self.links: list[dict[str, str]] = []
        self.h1 = 0
        self.jsonld: list[str] = []
        self._in_title = False
        self._in_jsonld = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {key: (value or "") for key, value in attrs}
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            name = a.get("name") or a.get("property")
            if name:
                self.meta[name] = a.get("content", "")
        elif tag == "link":
            self.links.append(a)
        elif tag == "h1":
            self.h1 += 1
        elif tag == "script" and a.get("type") == "application/ld+json":
            self._in_jsonld = True
            self.jsonld.append("")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        elif tag == "script":
            self._in_jsonld = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif self._in_jsonld:
            self.jsonld[-1] += data

    def canonicals(self) -> list[str]:
        return [link["href"] for link in self.links if link.get("rel") == "canonical"]


def _head(client: Any, path: str, host: str | None = None) -> _Head:
    headers = {"Host": host} if host else {}
    response = client.get(path, headers=headers)
    assert response.status_code == 200, f"{path} answered {response.status_code}"
    parser = _Head()
    parser.feed(response.get_data(as_text=True))
    return parser


def _sitemap_urls(client: Any) -> list[str]:
    body = client.get("/sitemap.xml").get_data(as_text=True)
    return re.findall(r"<loc>([^<]+)</loc>", body)


def _graph(head: _Head) -> list[dict[str, Any]]:
    assert len(head.jsonld) == 1, "expected exactly one JSON-LD block"
    data = json.loads(head.jsonld[0])
    assert data["@context"] == "https://schema.org"
    return data["@graph"]


def _keys(node: Any) -> set[str]:
    """Every key anywhere in a JSON value."""
    if isinstance(node, dict):
        return set(node) | {k for value in node.values() for k in _keys(value)}
    if isinstance(node, list):
        return {k for value in node for k in _keys(value)}
    return set()


# ----- Every indexable URL ----------------------------------------------------

def test_the_sitemap_lists_only_absolute_urls_on_the_public_domain(client: Any) -> None:
    urls = _sitemap_urls(client)
    assert urls, "the sitemap lists nothing"
    for url in urls:
        assert url.startswith(PUBLIC_ORIGIN + "/"), url


def test_every_sitemap_url_has_the_basics(client: Any) -> None:
    for url in _sitemap_urls(client):
        path = urlparse(url).path or "/"
        head = _head(client, path)
        assert 30 <= len(head.title) <= 65, f"{path}: title is {len(head.title)} chars"
        description = head.meta.get("description", "")
        assert 110 <= len(description) <= 160, f"{path}: description is {len(description)}"
        assert head.canonicals() == [url], f"{path}: canonical {head.canonicals()}"
        assert head.h1 == 1, f"{path}: {head.h1} h1"


def test_the_title_says_who_what_and_where(client: Any, app_instance: Any) -> None:
    site = app_instance.config["SITE"]
    title = _head(client, "/").title
    assert site["brand"] in title
    assert site["role"].lower() in title.lower()
    assert site["address"]["locality"] in title


def test_the_secondary_host_points_everything_at_the_public_domain(client: Any) -> None:
    head = _head(client, "/", host="nicolasarias.nexttech.com.ar")
    assert head.canonicals() == [f"{PUBLIC_ORIGIN}/"]
    assert head.meta["og:url"] == f"{PUBLIC_ORIGIN}/"
    assert head.meta["og:image"].startswith(f"{PUBLIC_ORIGIN}/")
    for node in _graph(head):
        if "url" in node:
            assert node["url"] == f"{PUBLIC_ORIGIN}/"


def test_the_social_card_is_complete(client: Any) -> None:
    head = _head(client, "/")
    for key in ("og:title", "og:description", "og:image", "og:url", "og:type",
                "twitter:card"):
        assert head.meta.get(key), f"missing {key}"
    assert head.meta["og:title"] == head.title


def test_the_social_image_size_is_the_files_own(client: Any, app_instance: Any) -> None:
    """The panel can swap the card picture; its size is read, not assumed."""
    with app_instance.test_request_context():
        og = media.photo(app_instance, "og", marked=False)
    head = _head(client, "/")
    assert head.meta["og:image:width"] == str(og["width"])
    assert head.meta["og:image:height"] == str(og["height"])


# ----- JSON-LD ----------------------------------------------------------------

def test_the_home_describes_the_site_the_person_and_the_business(client: Any) -> None:
    types = {node["@type"] for node in _graph(_head(client, "/"))}
    assert {"WebSite", "Person", "LocalBusiness"} <= types


def test_the_structured_data_invents_nothing(client: Any) -> None:
    graph = _graph(_head(client, "/"))
    invented = _keys(graph) & NEVER_INVENTED
    assert not invented, f"the site states none of {sorted(invented)}"


def test_the_structured_data_matches_the_page(client: Any, app_instance: Any) -> None:
    site = app_instance.config["SITE"]
    body = client.get("/").get_data(as_text=True)
    head = _Head()
    head.feed(body)
    graph = {node["@type"]: node for node in _graph(head)}

    person, business = graph["Person"], graph["LocalBusiness"]
    assert person["name"] == site["brand"]
    assert person["telephone"] == f"+{site['whatsapp']['number']}"
    assert business["address"]["addressLocality"] in site["base_port"]
    assert business["areaServed"] in body

    services = [offer["itemOffered"]
                for offer in business["hasOfferCatalog"]["itemListElement"]]
    assert len(services) == 3
    for service in services:
        assert f">{service['name']}<" in body, service["name"]
        assert service["description"] in body
