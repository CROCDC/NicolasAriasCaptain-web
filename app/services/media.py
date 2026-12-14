"""The photographs the site expects, and which of them have arrived.

The site is built before Nicolás's own photographs exist. A template that
simply points an ``<img>`` at a file that is not there yet gives every visitor a
broken-image icon, and a site nobody can show is a site nobody finishes — so the
photographs are declared in one manifest, ``app/static/data/gallery.json``, and
a slot with no file behind it renders as a framed placeholder instead.

Dropping the file into ``app/static/assets/photos/`` under the name the manifest
gives it is the whole of "adding a photo": no template is touched, and the
placeholder becomes the photograph.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from typing import Any

from flask import Flask

#: Where the manifest lives, relative to the static folder.
MANIFEST_PATH = os.path.join("data", "gallery.json")

#: Where the files themselves live, relative to the static folder.
PHOTO_DIR = os.path.join("assets", "photos")

#: Keys every slot in the manifest has to carry.
REQUIRED_KEYS = frozenset({"id", "kind", "file", "alt"})

#: The narrower widths ``scripts/gen_responsive_images.py`` writes. Keep the two
#: in step: this list is what the templates offer, that script is what exists.
VARIANT_WIDTHS = (400, 700)

#: Cached manifest, keyed by the file's modification time so an edit is picked
#: up without a restart. Whether a photograph *exists* is not cached: that is
#: the thing expected to change while the site is running.
_cache: dict[str, Any] = {"mtime": None, "slots": []}

#: Intrinsic pixel sizes, keyed by path and invalidated by the file's mtime.
_size_cache: dict[str, tuple[float, tuple[int | None, int | None]]] = {}

#: Quality of the narrower copies written for an upload. A notch under the
#: script's 82 with a faster encoder: these are written by the running site, on
#: a Raspberry Pi, and nobody tells 80 from 82 on a 400px medallion.
UPLOAD_VARIANT_QUALITY = 80

#: Uploads whose narrower copies are being written right now, or were tried and
#: could not be (not an image Pillow reads, a read-only disk). Either way the
#: page does not start the work again on every request of this process.
_variant_jobs: dict[str, threading.Thread] = {}
_variant_lock = threading.Lock()

_log = logging.getLogger(__name__)


def load_manifest(app: Flask) -> list[dict[str, Any]]:
    """Return every declared slot, validated, in manifest order."""
    path = os.path.join(app.static_folder, MANIFEST_PATH)
    mtime = os.path.getmtime(path)
    if _cache["mtime"] != mtime:
        with open(path, "r", encoding="utf-8") as handle:
            slots = json.load(handle)
        for slot in slots:
            missing = REQUIRED_KEYS - set(slot)
            if missing:
                raise ValueError(
                    f"gallery.json: slot {slot.get('id', '?')} is missing {sorted(missing)}"
                )
        _cache["mtime"] = mtime
        _cache["slots"] = slots
    return _cache["slots"]


def _resolve(app: Flask, slot: dict[str, Any], marked: bool = True) -> dict[str, Any]:
    """A slot plus what the template needs: whether it is there, and its URL.

    The URL is built from ``static_url_path`` rather than with ``url_for``,
    because this is also called from a script and from the tests, where there is
    an application context but no request to build a URL against.

    ``marked=False`` leaves out the visual editor's markers, for a URL that is
    serialized (the JSON-LD) rather than rendered into an attribute.
    """
    mark = _marked if marked else (lambda _slot_id, url: url)
    relative = os.path.join(PHOTO_DIR, slot["file"])
    absolute = os.path.join(app.static_folder, relative)
    shipped = f"{app.static_url_path}/{PHOTO_DIR.replace(os.sep, '/')}/{slot['file']}"

    url = _override(slot["id"], shipped)
    if url != shipped:
        # Replaced from the content panel. The file is elsewhere in the static
        # folder, so its size can still be read — the height matters, it is what
        # stops the page jumping. It arrives with no narrower copies, so they are
        # written next to it in the background (see _upload_srcset): until then
        # the page offers the upload alone, as it always did.
        #
        # When the uploaded file is gone (a deploy that did not keep it, a
        # volume that was reset) the shipped photograph is shown rather than the
        # grey placeholder: a replacement that went missing should undo itself,
        # not blank a slot that has a perfectly good photo behind it.
        uploaded = _static_path(app, url)
        if uploaded and os.path.isfile(uploaded):
            width, height = _dimensions(uploaded)
            resolved = dict(slot)
            resolved.update(available=True, url=mark(slot["id"], url),
                            width=width, height=height,
                            srcset=_upload_srcset(url, uploaded, width))
            return resolved
        if uploaded is None:
            # An address pasted by hand, off this site: nothing on disk to
            # measure or to find missing, so it is taken at its word.
            resolved = dict(slot)
            resolved.update(available=True, url=mark(slot["id"], url),
                            width=None, height=None, srcset=None)
            return resolved

    available = os.path.isfile(absolute)
    resolved = dict(slot)
    resolved["available"] = available
    resolved["url"] = mark(slot["id"], shipped) if available else None
    width, height = _dimensions(absolute) if available else (None, None)
    resolved["width"] = width
    resolved["height"] = height
    resolved["srcset"] = (
        _srcset(app, slot["file"], width) if available and width else None
    )
    return resolved


def _override(slot_id: str, shipped: str) -> str:
    """What the content panel says this photograph is, or the shipped file.

    The RAW value: this one is measured and turned into file paths, so it must
    not carry the editor's markers. Guarded because this module is also imported
    by scripts and by tests that never build a request — outside an app context
    there is no override to read, and the manifest is the answer.
    """
    try:
        from sitecopy.resolver import t_plain

        return str(t_plain(f"foto.{slot_id}")) or shipped
    except Exception:
        return shipped


def _marked(slot_id: str, url: str) -> str:
    """The same URL, tagged so the visual editor can offer to replace the photo.

    Outside edit mode this is the plain string and nothing changes. Inside it,
    the value carries markers that the library's response hook turns into
    ``data-ct-keys`` on the ``<img>`` — a value that lands in an attribute
    cannot be wrapped in an element, so that attribute is how the editor finds
    it. Resolving the photographs with ``t_plain`` alone was the bug: it is the
    variant for values that get serialized into JSON, it deliberately emits no
    markers, and so every photograph was listed in the side panel but had
    nothing to click on the page.

    The URL passed in is the one marked, not whatever the panel holds: when a
    replaced photograph has gone missing the shipped one is shown instead, and
    it is that one the editor must be able to click on to replace again.
    """
    key = f"foto.{slot_id}"
    try:
        from sitecopy.resolver import _needs_marker, _wrap

        return _wrap(key, url) if _needs_marker(key) else url
    except Exception:
        return url


def _static_path(app: Flask, url: str) -> str | None:
    """The file behind a /static URL, when it is one of ours."""
    prefix = f"{app.static_url_path}/"
    if not url.startswith(prefix):
        return None
    return os.path.join(app.static_folder, url[len(prefix):].split("?")[0])


def _srcset(app: Flask, filename: str, width: int) -> str | None:
    """The narrower copies of this photograph that are actually on disk.

    ``scripts/gen_responsive_images.py`` writes them and skips any width the
    original cannot fill, so which ones exist varies per photograph. Reading the
    directory rather than assuming a fixed ladder keeps the markup honest: a
    ``srcset`` that promises a file the browser then 404s on is worse than no
    ``srcset`` at all.
    """
    base, extension = os.path.splitext(filename)
    if extension.lower() != ".webp":
        return None

    prefix = f"{app.static_url_path}/{PHOTO_DIR.replace(os.sep, '/')}"
    entries = []
    for candidate in VARIANT_WIDTHS:
        if candidate >= width:
            continue
        variant = f"{base}-{candidate}.webp"
        if os.path.isfile(os.path.join(app.static_folder, PHOTO_DIR, variant)):
            entries.append(f"{prefix}/{variant} {candidate}w")
    if not entries:
        return None
    entries.append(f"{prefix}/{filename} {width}w")
    return ", ".join(entries)


def _upload_srcset(url: str, path: str, width: int | None) -> str | None:
    """The ``srcset`` of a photograph uploaded from the content panel.

    An upload is whatever the camera or the phone produced — the portada's is
    899x1599 — and it lands in a medallion 216 CSS px wide on a phone. Served
    alone, that is the page's largest paint waiting on ~150KB nobody sees.

    The narrower copies follow the shipped photographs' naming
    (``<name>-400.webp`` next to the file) and are written once, off the
    request: the first page after an upload offers the upload alone, and every
    page after that offers the copies. Upload names are content hashes, so a
    copy can never belong to an older picture under the same name.
    """
    if not width:
        return None
    base_path, _ = os.path.splitext(path)
    base_url, _ = os.path.splitext(url.split("?")[0])
    wanted = [candidate for candidate in VARIANT_WIDTHS if candidate < width]
    if not wanted:
        return None

    present = [c for c in wanted if os.path.isfile(f"{base_path}-{c}.webp")]
    if len(present) < len(wanted):
        _schedule_variants(path, wanted)
    if not present:
        return None
    entries = [f"{base_url}-{candidate}.webp {candidate}w" for candidate in present]
    entries.append(f"{url} {width}w")
    return ", ".join(entries)


def write_variants(path: str, widths: tuple[int, ...] | list[int] = VARIANT_WIDTHS,
                   ) -> list[str]:
    """Write ``<name>-<width>.webp`` beside ``path`` for every width it can fill.

    Atomic per file — written to a ``.part`` and renamed — because two gunicorn
    workers may both decide to do this for the same upload, and a reader must
    never be handed half a picture. Returns the paths written.
    """
    from PIL import Image, ImageOps

    base, _ = os.path.splitext(path)
    written: list[str] = []
    with Image.open(path) as opened:
        # The browser honours the EXIF orientation of the original; a copy
        # that ignored it would turn a phone photo on its side.
        image = ImageOps.exif_transpose(opened)
        if image.mode not in ("RGB", "RGBA"):
            image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
        source_width, source_height = image.size
        for width in widths:
            if width >= source_width:
                continue
            target = f"{base}-{width}.webp"
            if os.path.isfile(target):
                continue
            height = round(source_height * width / source_width)
            resized = image.resize((width, height), Image.LANCZOS)
            partial = f"{target}.part"
            resized.save(partial, "WEBP", quality=UPLOAD_VARIANT_QUALITY, method=4)
            os.replace(partial, target)
            written.append(target)
    return written


def _schedule_variants(path: str, widths: list[int]) -> None:
    """Write an upload's narrower copies on a background thread, once per process."""
    with _variant_lock:
        if path in _variant_jobs:
            return

        def job() -> None:
            try:
                write_variants(path, widths)
            except Exception as exc:  # pragma: no cover - depends on the file
                _log.warning("could not write the narrower copies of %s: %s", path, exc)
                return
            with _variant_lock:
                # Done: forget it, so a copy deleted later is written again.
                _variant_jobs.pop(path, None)

        thread = threading.Thread(target=job, name="upload-variants", daemon=True)
        _variant_jobs[path] = thread
    thread.start()


def wait_for_variants(timeout: float = 30.0) -> None:
    """Block until every scheduled copy is written. For tests and scripts."""
    with _variant_lock:
        threads = list(_variant_jobs.values())
    for thread in threads:
        thread.join(timeout)


def _dimensions(path: str) -> tuple[int | None, int | None]:
    """The photograph's own pixel size, so the template can reserve its space.

    An ``<img>`` with no width and height is a hole of unknown height until the
    file arrives, and everything below it jumps when it does. Read from the file
    rather than declared in the manifest: a number typed next to a photograph is
    a number that goes stale the first time the photograph is replaced.

    Cached per file: this runs for every slot on every request, and decoding a
    dozen headers each time would cost more than the layout shift it prevents.
    """
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        return (None, None)
    hit = _size_cache.get(path)
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        from PIL import Image

        with Image.open(path) as image:
            size = image.size
    except Exception:
        size = (None, None)
    _size_cache[path] = (stamp, size)
    return size


def photos(app: Flask, kind: str) -> list[dict[str, Any]]:
    """Every slot of one kind ('hero', 'about', 'gallery', …), resolved."""
    return [_resolve(app, slot) for slot in load_manifest(app) if slot["kind"] == kind]


def photo(app: Flask, slot_id: str, marked: bool = True) -> dict[str, Any] | None:
    """One slot by id, resolved; ``None`` when the manifest does not declare it."""
    for slot in load_manifest(app):
        if slot["id"] == slot_id:
            return _resolve(app, slot, marked=marked)
    return None


def missing(app: Flask) -> list[str]:
    """The filenames still to be dropped into the photos directory.

    What ``make photos`` prints, so Nicolás can see at a glance what the
    site is still waiting for.
    """
    return [
        slot["file"] for slot in load_manifest(app)
        if not os.path.isfile(os.path.join(app.static_folder, PHOTO_DIR, slot["file"]))
    ]
