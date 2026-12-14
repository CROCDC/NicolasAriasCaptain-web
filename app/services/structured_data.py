"""The schema.org description of the home page, as JSON-LD.

Search engines read this instead of guessing from the layout: who Nicolás is,
what he offers and where. Every value comes from what the page itself shows —
``app/data/site.json`` and the copy in ``app/content.py``, as currently edited
from the panel — so the markup cannot drift from the page or claim anything the
page does not. What the site does not state (a street address, prices, opening
hours, ratings) is deliberately absent rather than filled in.
"""

from __future__ import annotations

from typing import Any

from flask import Flask

from app.services import media

#: The three services, in page order, by their copy keys.
SERVICE_KEYS: tuple[str, ...] = ("patron", "traslado", "salida")


def _text(key: str) -> str:
    """A copy value without the editor's markers: this one is serialized."""
    from sitecopy.resolver import t_plain

    return str(t_plain(key)).strip()


def _image(app: Flask, slot_id: str) -> str | None:
    """The absolute URL of a photograph the page actually shows, if it does."""
    slot = media.photo(app, slot_id, marked=False)
    if not slot or not slot.get("available") or not slot.get("url"):
        return None
    url = slot["url"]
    if url.startswith("/"):
        url = app.config["SITE"]["url"].rstrip("/") + url
    return url


def build(app: Flask) -> dict[str, Any]:
    """The JSON-LD graph for the home page. Needs a request context."""
    site = app.config["SITE"]
    home = site["url"].rstrip("/") + "/"
    person_id = f"{home}#nicolas"
    business_id = f"{home}#servicios"
    telephone = f"+{site['whatsapp']['number']}"
    area = _text("bitacora.ficha.zona")

    person: dict[str, Any] = {
        "@type": "Person",
        "@id": person_id,
        "name": site["brand"],
        "jobTitle": site["role"],
        "url": home,
        "telephone": telephone,
        "hasCredential": {
            "@type": "EducationalOccupationalCredential",
            "name": _text("bitacora.ficha.titulacion"),
        },
    }
    portrait = _image(app, "retrato")
    if portrait:
        person["image"] = portrait

    business: dict[str, Any] = {
        "@type": "LocalBusiness",
        "@id": business_id,
        "name": site["brand"],
        "description": site["description"],
        "url": home,
        "telephone": telephone,
        "address": {
            "@type": "PostalAddress",
            "addressLocality": site["address"]["locality"],
            "addressCountry": site["address"]["country"],
        },
        "areaServed": area,
        "employee": {"@id": person_id},
        "hasOfferCatalog": {
            "@type": "OfferCatalog",
            "name": _text("seccion.servicios"),
            "itemListElement": [
                {
                    "@type": "Offer",
                    "itemOffered": {
                        "@type": "Service",
                        "name": _text(f"servicios.{key}.titulo"),
                        "description": _text(f"servicios.{key}.texto"),
                        "provider": {"@id": person_id},
                        "areaServed": area,
                    },
                }
                for key in SERVICE_KEYS
            ],
        },
    }
    hero = _image(app, "hero")
    if hero:
        business["image"] = hero

    website = {
        "@type": "WebSite",
        "@id": f"{home}#website",
        "url": home,
        "name": site["brand"],
        "description": site["description"],
        "inLanguage": site["locale"].replace("_", "-"),
        "publisher": {"@id": person_id},
    }

    return {"@context": "https://schema.org", "@graph": [website, person, business]}
