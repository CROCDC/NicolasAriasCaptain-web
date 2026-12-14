"""The portada's photograph, which is the page's largest paint on a phone.

Lighthouse measured it at 4.2 s on mobile: the medallion waited for main.js
behind a reveal that starts at opacity 0, and the photograph uploaded from the
panel went out at full size (899x1599, 150KB) to a 216px circle. These keep
both from coming back.
"""

from __future__ import annotations

import os
import re
from html.parser import HTMLParser
from typing import Any

from app.services import media


class _Ancestry(HTMLParser):
    """The classes of every element enclosing the first <img>."""

    VOID = {"img", "meta", "link", "br", "hr", "input", "source", "area", "base",
            "col", "embed", "param", "track", "wbr"}

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[tuple[str, str]] = []
        self.first_img_ancestors: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {key: (value or "") for key, value in attrs}
        if tag == "img" and self.first_img_ancestors is None:
            self.first_img_ancestors = [classes for _, classes in self.stack]
        if tag not in self.VOID:
            self.stack.append((tag, a.get("class", "")))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "img" and self.first_img_ancestors is None:
            self.first_img_ancestors = [classes for _, classes in self.stack]

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break


def test_the_portada_photo_is_not_hidden_until_javascript_runs(client: Any) -> None:
    """The medallion is the LCP element; a .reveal starts it at opacity 0."""
    body = client.get("/").get_data(as_text=True)
    parser = _Ancestry()
    parser.feed(body)
    ancestors = parser.first_img_ancestors
    assert ancestors is not None, "the page has no image"
    assert any("portada-medallion" in classes for classes in ancestors)
    assert not any("reveal" in classes.split() for classes in ancestors), ancestors


def test_the_hero_preload_offers_what_the_img_offers(client: Any) -> None:
    """Otherwise the preload fetches the full-size file and the <img> another."""
    body = client.get("/").get_data(as_text=True)
    preload = re.search(r'<link rel="preload" as="image" href="([^"]+)"[^>]*?'
                        r'imagesrcset="([^"]+)" imagesizes="([^"]+)"', body)
    img = re.search(r'<img src="([^"]+)"[^>]*?srcset="([^"]+)" sizes="([^"]+)"', body)
    assert preload, "the portada preload offers no candidates"
    assert img, "the portada image has no srcset"
    assert preload.groups() == img.groups()


def _publish_override(app: Any, slot_id: str, url: str) -> None:
    """What the panel does on "publish": a draft for the key, then made live."""
    from sitecopy import resolver
    from sitecopy.state import current_store

    with app.test_request_context():
        store = current_store()
        store.set_draft(f"foto.{slot_id}", url)
        store.publish([f"foto.{slot_id}"], {})
        resolver.save()


def test_an_uploaded_hero_gets_narrow_copies_and_offers_them(
    client: Any, app_instance: Any
) -> None:
    """A phone photo uploaded from the panel is not sent whole to every phone."""
    from PIL import Image

    directory = os.path.join(app_instance.static_folder, "assets", "subidas")
    os.makedirs(directory, exist_ok=True)
    original = os.path.join(directory, "test-portada.jpg")
    Image.new("RGB", (900, 1600), (16, 51, 58)).save(original, "JPEG")
    copies = [os.path.join(directory, f"test-portada-{w}.webp") for w in (400, 700)]
    try:
        _publish_override(app_instance, "hero", "/static/assets/subidas/test-portada.jpg")

        # First page: the copies are being written, the upload is offered alone.
        client.get("/")
        media.wait_for_variants()
        for copy in copies:
            assert os.path.isfile(copy), copy
            with Image.open(copy) as image:
                assert image.format == "WEBP"

        body = client.get("/").get_data(as_text=True)
        expected = ("/static/assets/subidas/test-portada-400.webp 400w, "
                    "/static/assets/subidas/test-portada-700.webp 700w, "
                    "/static/assets/subidas/test-portada.jpg 900w")
        assert f'srcset="{expected}"' in body
        assert f'imagesrcset="{expected}"' in body
    finally:
        for path in [original, *copies]:
            if os.path.exists(path):
                os.remove(path)
