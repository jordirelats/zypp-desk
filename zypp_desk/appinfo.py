# SPDX-License-Identifier: GPL-3.0-or-later
"""Screenshots and ratings of a program, for its card in Applications (02/12/2026; maquetes captures-v1).

Screenshots come from the AppStream catalogues the window already reads: openSUSE's (its screenshots are addresses
on each program's own site) and those of the Flatpak remotes (Flathub keeps its own, with smaller copies). index()
reads them once, in a thread, the first time a card asks, and keeps up to MAX_SHOTS screenshots per program. The
pictures are downloaded when a card shows them (https only), and kept in ~/.cache/zypp-desk/screenshots.

Ratings and reviews come from ODRS (odrs.gnome.org), the service Discover and GNOME Software use. Zypp Desk only
reads them: the ratings of a program (kept for a day) and its reviews, in your language first.

None of it is needed: without the network, or with the setting off (Settings › Screenshots and ratings, the setting
"app_media"), the card is as it always was.
"""

import hashlib
import html
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse

from . import appicons, apps, host, pictures
from .i18n import user_lang
from .online import SearchError, _cache_dir, _get

ODRS = "https://odrs.gnome.org/1.0/reviews/api"
MAX_SHOTS = 8
THUMB_WIDTH = 560  # the smallest copy at least this wide (the card shows ~280 px, at twice the pixels)
MAX_PICTURE = 8 * 1024 * 1024
RATINGS_TTL = 24 * 3600
KINDS = ("rpm", "flatpak")

_lock = threading.Lock()
_index = None  # (the computer it was read for, {(kind, id): ((thumb, source, caption), …)})
_index_reading = threading.Lock()


def _where():
    t = host.target()
    return t["dest"] if t else ""


def _strip(app_id):
    return app_id[:-8] if app_id.endswith(".desktop") else app_id


# ------------------------------------------------------------------ screenshots
def _shots(comp, langs):
    """The screenshots of a component: ((thumb, source, caption), …), the default one first, pictures only."""
    out = []
    for s in comp.findall("screenshots/screenshot"):
        imgs = s.findall("image")
        src = next(((i.text or "").strip() for i in imgs if i.get("type", "source") == "source"
                    and (i.text or "").strip()), "")
        thumbs = sorted(((int(i.get("width") or 0), (i.text or "").strip()) for i in imgs
                         if i.get("type") == "thumbnail" and (i.text or "").strip()), key=lambda x: x[0])
        thumb = next((u for w, u in thumbs if w >= THUMB_WIDTH), thumbs[-1][1] if thumbs else "")
        if not (src or thumb):
            continue  # a video, or nothing usable
        shot = (thumb or src, src or thumb, apps._loc_text(s, "caption", langs))
        if s.get("type") == "default":
            out.insert(0, shot)
        else:
            out.append(shot)
    return tuple(out[:MAX_SHOTS])


def _about(comp, langs):
    """The full description of a component, in the language of the window when its authors wrote it so, else in
    English: (("p" | "li", text), …)."""
    found = {}
    for el in comp.findall("description"):
        found[el.get(apps.XML_LANG)] = el
    el = next((found[k] for k in (*langs, *(k.replace("_", "-") for k in langs)) if k in found), found.get(None))
    if el is None:
        return ()
    here = {c.get(apps.XML_LANG) for c in el.iter() if c is not el} & {*langs}  # (some catalogues put the language on each part)
    out = []
    for c in el.iter():
        if c.tag not in ("p", "li") or c.get(apps.XML_LANG) not in (here or {None, el.get(apps.XML_LANG)}):
            continue
        text = " ".join("".join(c.itertext()).split())
        if text:
            out.append((c.tag, text))
    return tuple(out[:60])


def about(kind, ident):
    """The full description of a program (_about), from the catalogues; () when they have none."""
    index()
    with _lock:
        texts = _index[2] if _index else {}
    for k in keys_of(dict(kind=kind, id=ident, package=ident)):
        if texts.get((kind, k)):
            return texts[(kind, k)]
    return ()


def about_html(parts):
    out, open_ = [], False
    for tag, text in parts:
        if (tag == "li") != open_:
            out.append("</ul>" if open_ else "<ul style='margin-left:-18px'>")
            open_ = not open_
        out.append(f"<{tag}>{html.escape(text)}</{tag}>")
    return "".join(out) + ("</ul>" if open_ else "")


def _read(langs):
    """(screenshots, texts) of every program of the catalogues of the computer the window looks after."""
    out, texts = {}, {}
    for base in appicons.CATALOG_DIRS:
        for f in appicons.catalogue_files(base / "xml"):
            try:
                for comp in apps._components(f):
                    cid = (comp.findtext("id") or "").strip()
                    keys = {cid, _strip(cid), (comp.findtext("pkgname") or "").strip()} - {""}
                    desktop = comp.get("type") in ("desktop", "desktop-application")
                    said = _about(comp, langs) if desktop or comp.get("type") == "console-application" else ()
                    for key in keys if said else ():
                        texts.setdefault(("rpm", key), said)
                    shots = _shots(comp, langs) if desktop else ()
                    for key in keys if shots else ():
                        out.setdefault(("rpm", key), shots)
            except Exception:  # noqa: BLE001 (a catalogue that cannot be read: no screenshots from it)
                continue
    try:
        catalogues = list(apps._flatpak_catalogues())
    except Exception:  # noqa: BLE001
        catalogues = []
    for _remote, f, _icons in catalogues:
        try:
            for comp in apps._components(f):
                if comp.get("type") not in ("desktop", "desktop-application"):
                    continue
                said = _about(comp, langs)
                if said:
                    texts.setdefault(("flatpak", apps._flatpak_id(comp)), said)
                shots = _shots(comp, langs)
                if shots:
                    out.setdefault(("flatpak", apps._flatpak_id(comp)), shots)
        except Exception:  # noqa: BLE001
            continue
    return out, texts


# Run as a short process of its own: parsing every catalogue takes a few seconds of Python, and in a thread of the
# window it would make the window slow all that time.
_CHILD = """
import json, sys
sys.path.insert(0, sys.argv[1])
from zypp_desk import appinfo
out, texts = appinfo._read(json.loads(sys.argv[2]))
json.dump(dict(out=[[k[0], k[1], v] for k, v in out.items()], texts=[[k[0], k[1], v] for k, v in texts.items()]),
          sys.stdout)
"""


def _read_apart(langs):
    """_read() in a process of its own (on this computer); in this one when that fails."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        p = subprocess.run([sys.executable or "python3", "-I", "-c", _CHILD, root, json.dumps(langs)],
                           capture_output=True, text=True, errors="replace", timeout=300)
        got = json.loads(p.stdout) if p.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError):
        got = None
    if got is None:
        return _read(langs)
    out = {(k, i): tuple(tuple(x) for x in v) for k, i, v in got["out"]}
    texts = {(k, i): tuple(tuple(x) for x in v) for k, i, v in got["texts"]}
    return out, texts


def index():
    """{(kind, id): screenshots} of every program of the catalogues. Read once per computer the window looks after
    (in a thread: it takes a few seconds the first time)."""
    global _index
    where = _where()
    with _lock:
        if _index is not None and _index[0] == where:
            return _index[1]
    with _index_reading:  # two cards at once: the second waits for the first reading
        with _lock:
            if _index is not None and _index[0] == where:
                return _index[1]
        langs = apps.lang_keys()
        out, texts = _read(langs) if host.is_remote() else _read_apart(langs)
        with _lock:
            _index = (where, out, texts)
        return out


def keys_of(app):
    """The ids a program may have in the catalogues and in ODRS, the likeliest first."""
    aid = (app.get("id") or "").strip()
    pkg = (app.get("package") or "").strip()
    if app.get("kind") == "flatpak":
        return [k for k in dict.fromkeys([pkg or aid, aid, (pkg or aid) + ".desktop"]) if k]
    return [k for k in dict.fromkeys([aid, _strip(aid), aid + ".desktop" if not aid.endswith(".desktop") else "",
                                      pkg]) if k]


def shots_for(app):
    """The screenshots of a program: [{"thumb", "source", "caption", "host"}], or [] (https addresses only)."""
    if app.get("kind") not in KINDS:
        return []
    idx = index()
    for k in keys_of(app):
        shots = idx.get((app["kind"], k))
        if shots:
            return [dict(thumb=t, source=s, caption=c, host=urllib.parse.urlsplit(t).hostname or "")
                    for t, s, c in shots if t.startswith("https://") and s.startswith("https://")]
    return []


def picture(url):
    """The picture at url, downloaded once (https only, up to 8 MB): the path of its copy in the cache."""
    if not url.startswith("https://"):
        raise SearchError("not https")
    ext = os.path.splitext(urllib.parse.urlsplit(url).path)[1].lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif"):
        ext = ".img"
    path = _cache_dir("screenshots") / (hashlib.sha1(url.encode()).hexdigest() + ext)
    if not (path.is_file() and path.stat().st_size > 0):
        data = _get(url, accept="image/*", limit=MAX_PICTURE)
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_bytes(data)
        tmp.replace(path)
    if not pictures.can_show(path):  # a drawing (SVG), a huge one, or no picture at all
        raise SearchError("not a picture that can be shown")
    return str(path)


# ------------------------------------------------------------------ ratings and reviews (ODRS)
def _ratings_cache():
    path = _cache_dir("odrs") / "ratings.json"
    try:
        return path, json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return path, {}


def ratings(app):
    """{"star1".."star5", "total"} of a program in ODRS (the first of its ids that has ratings), or None. Kept a
    day."""
    if app.get("kind") not in KINDS:
        return None
    path, cache = _ratings_cache()
    now = time.time()
    found = None
    for k in keys_of(app):
        hit = cache.get(k)
        if hit and now - hit[0] < RATINGS_TTL:
            data = hit[1]
        else:
            try:
                data = json.loads(_get(f"{ODRS}/ratings/{urllib.parse.quote(k, safe='.-_')}", limit=64 * 1024))
            except (SearchError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            data = {f"star{i}": int(data.get(f"star{i}") or 0) for i in range(6)} | {"total": int(data.get("total")
                                                                                                    or 0)}
            cache[k] = [now, data]
        if data.get("total"):
            found = data
            break
    try:
        tmp = path.with_suffix(".part")
        tmp.write_text(json.dumps(cache), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass
    return found


def average(r):
    """(the average from 1 to 5, how many ratings)."""
    total = (r or {}).get("total") or 0
    if not total:
        return 0.0, 0
    return sum(i * (r.get(f"star{i}") or 0) for i in range(1, 6)) / total, total


def _user_hash():
    """What ODRS asks for to tell its readers apart: another random number each time. Zypp Desk neither votes nor
    writes, so nobody needs to know that it is the same person who read about two programs."""
    try:
        (_cache_dir("odrs") / "id").unlink(missing_ok=True)  # until 2.4.0 it was always the same one
    except OSError:
        pass
    return secrets.token_hex(20)


def _locale():
    lang = user_lang().split(".")[0].split("@")[0]
    return lang if lang and lang not in ("C", "POSIX") else "en_US"


def reviews(app, other_languages=False, limit=20):
    """The written reviews of a program in ODRS: those in your language, and with other_languages also those in
    English (most are). [{"rating" (1-5), "summary", "description", "user", "version", "distro", "date", "locale",
    "own"}], own language first, newest first."""
    if app.get("kind") not in KINDS:
        return []
    ids = keys_of(app)
    locales = [_locale()] + (["en_US"] if other_languages and not _locale().startswith("en") else [])
    out, seen = [], set()
    for loc in locales:
        body = json.dumps({"user_hash": _user_hash(), "app_id": ids[0], "locale": loc, "distro": "openSUSE",
                           "version": app.get("version") or "unknown", "limit": limit,
                           "compat_ids": ids[1:]}).encode("utf-8")
        try:
            got = json.loads(_get(f"{ODRS}/fetch", data=body, ctype="application/json", limit=2 * 1024 * 1024))
        except (SearchError, ValueError):
            if loc == locales[0]:
                raise
            continue
        for r in got if isinstance(got, list) else []:
            if not isinstance(r, dict) or (rid := str(r.get("review_id"))) in seen:
                continue
            seen.add(rid)
            try:
                stars = max(1, min(5, round(int(r.get("rating") or 0) / 20)))
                date = float(r.get("date_created") or 0)
            except (TypeError, ValueError):
                continue
            out.append(dict(rating=stars, summary=str(r.get("summary") or "").strip(),
                            description=str(r.get("description") or "").strip(),
                            user=str(r.get("user_display") or "").strip(), version=str(r.get("version") or ""),
                            distro=str(r.get("distro") or ""), date=date, locale=str(r.get("locale") or ""),
                            own=loc == locales[0]))
    out.sort(key=lambda r: (not r["own"], -r["date"]))
    return out
