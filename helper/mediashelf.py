#!/usr/bin/env python3
"""mediaShelf helper: add things you've read, watched or listened to.

Runs on your own computer (macOS or Windows). Looks the item up in a public
catalog, asks a few questions, then saves it to the database and uploads the
cover to S3, all in one go.

    python helper/mediashelf.py add book "salt a world history"
    python helper/mediashelf.py add movie "the matrix"
    python helper/mediashelf.py add tv "the wire"
    python helper/mediashelf.py add album "ok computer"
    python helper/mediashelf.py add podcast "hardcore history"
    python helper/mediashelf.py add article https://example.com/some-article
    python helper/mediashelf.py add website https://example.com
    python helper/mediashelf.py recent

Settings come from `.env.helper` in the repo root (never committed):

    MEDIASHELF_DATABASE_URL=...      admin connection string (can write)
    MEDIASHELF_TARGET=production     label shown before anything is saved
    MEDIASHELF_COVERS_BUCKET=mediashelf-covers-jdhtwo
    MEDIASHELF_COVERS_PREFIX=covers/  optional; e.g. covers/dev/ when testing on a dev branch
    TMDB_API_KEY=...                 for movies and TV (API key or read access token)

Cover uploads use the AWS CLI (`aws login` sign-in), so no AWS keys are stored.
"""

import datetime
import html.parser
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation
from pathlib import Path

try:
    import readline  # noqa: F401  (nicer line editing on macOS/Linux; absent on Windows)
except ImportError:
    pass

import psycopg

REPO_ROOT = Path(__file__).resolve().parent.parent
USER_AGENT = "mediaShelf/0.1 (+https://github.com/jdhtwo/mediaShelf)"

MEDIA_TYPES = ["book", "movie", "tv", "album", "podcast", "article", "website"]
DEFAULT_ROLE = {
    "book": "author", "movie": "director", "tv": "creator", "album": "artist",
    "podcast": "host", "article": "author", "website": "publisher",
}
# Covers from these sources are linked, not copied to S3 (their terms limit caching).
HOTLINK_SOURCES = {"tmdb"}

STATUSES = [("finished", "Finished"), ("in_progress", "In progress"),
            ("want", "Want to"), ("abandoned", "Gave up")]


# ----------------------------------------------------------------------------
# Settings
# ----------------------------------------------------------------------------

def load_settings():
    path = REPO_ROOT / ".env.helper"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    missing = [k for k in ("MEDIASHELF_DATABASE_URL", "MEDIASHELF_COVERS_BUCKET") if not os.environ.get(k)]
    if missing:
        sys.exit(f"Missing settings: {', '.join(missing)}. Add them to {path}.")


# ----------------------------------------------------------------------------
# Small helpers: HTTP and prompts
# ----------------------------------------------------------------------------

def http_get(url, headers=None, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(), resp.headers.get_content_type(), resp.geturl()


def http_json(url, headers=None):
    body, _, _ = http_get(url, headers)
    return json.loads(body)


def ask(prompt, default=None):
    suffix = f" [{default}]" if default not in (None, "") else ""
    answer = input(f"{prompt}{suffix}: ").strip()
    return answer if answer else (default if default is not None else "")


def ask_yes_no(prompt, default=True):
    hint = "Y/n" if default else "y/N"
    while True:
        answer = input(f"{prompt} [{hint}]: ").strip().lower()
        if not answer:
            return default
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False


def ask_choice(prompt, options, default_index=0):
    """options: list of labels. Returns the chosen index."""
    for i, label in enumerate(options, 1):
        print(f"  {i}. {label}")
    while True:
        answer = ask(prompt, str(default_index + 1))
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return int(answer) - 1
        print(f"  Enter a number from 1 to {len(options)}.")


def ask_date(prompt, default=None):
    while True:
        answer = ask(prompt + " (YYYY-MM-DD, 'today', or blank)", default or "")
        if not answer:
            return None
        if answer.lower() == "today":
            return datetime.date.today()
        try:
            return datetime.date.fromisoformat(answer)
        except ValueError:
            print("  Use the form 2026-03-19.")


def ask_rating():
    while True:
        answer = ask("Rating 0-5 in steps of 0.5 (blank = unrated)", "")
        if not answer:
            return None
        try:
            value = Decimal(answer)
        except InvalidOperation:
            print("  Enter a number like 3.5.")
            continue
        if 0 <= value <= 5 and (value * 2) == (value * 2).to_integral_value():
            return value
        print("  Ratings go from 0 to 5 in steps of 0.5.")


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


# ----------------------------------------------------------------------------
# Lookups. Each returns a list of candidate dicts:
#   title, creators [names], year, cover_url, cover_source, links [(kind,url,label)],
#   external_ids {}, summary (one line for the pick list)
# ----------------------------------------------------------------------------

def lookup_book(query):
    q = urllib.parse.quote(query)
    data = http_json(f"https://openlibrary.org/search.json?q={q}&limit=8"
                     "&fields=key,title,author_name,first_publish_year,isbn,cover_i")
    out = []
    for d in data.get("docs", []):
        isbns = d.get("isbn") or []
        isbn13 = next((i for i in isbns if len(i) == 13), isbns[0] if isbns else None)
        authors = d.get("author_name") or []
        out.append({
            "title": d.get("title"),
            "creators": authors[:3],
            "year": d.get("first_publish_year"),
            "cover_url": f"https://covers.openlibrary.org/b/id/{d['cover_i']}-L.jpg" if d.get("cover_i") else None,
            "cover_source": "openlibrary",
            "links": [("other", f"https://openlibrary.org{d['key']}", "Open Library")],
            "external_ids": {"openlibrary": d.get("key"), **({"isbn": isbn13} if isbn13 else {})},
            "summary": f"{d.get('title')} — {', '.join(authors[:2]) or '?'} ({d.get('first_publish_year') or '?'})",
        })
    return out


def _tmdb_get(path):
    key = os.environ.get("TMDB_API_KEY", "")
    if not key:
        raise RuntimeError("No TMDB_API_KEY in .env.helper, so movie/TV lookup is off.")
    url = f"https://api.themoviedb.org/3{path}"
    if key.startswith("eyJ"):  # read access token (JWT)
        return http_json(url, {"Authorization": f"Bearer {key}", "Accept": "application/json"})
    sep = "&" if "?" in url else "?"
    return http_json(f"{url}{sep}api_key={urllib.parse.quote(key)}")


def lookup_tmdb(query, kind):
    q = urllib.parse.quote(query)
    data = _tmdb_get(f"/search/{kind}?query={q}&include_adult=false")
    out = []
    for r in data.get("results", [])[:8]:
        title = r.get("title") or r.get("name")
        date = r.get("release_date") or r.get("first_air_date") or ""
        out.append({
            "tmdb_id": r["id"], "kind": kind,
            "title": title,
            "year": int(date[:4]) if date[:4].isdigit() else None,
            "summary": f"{title} ({date[:4] or '?'})",
        })
    return out


def tmdb_details(candidate):
    """Fill in creators, cover and links for a chosen TMDB search result."""
    kind, tmdb_id = candidate["kind"], candidate["tmdb_id"]
    if kind == "movie":
        d = _tmdb_get(f"/movie/{tmdb_id}?append_to_response=credits,external_ids")
        creators = [c["name"] for c in d.get("credits", {}).get("crew", []) if c.get("job") == "Director"]
    else:
        d = _tmdb_get(f"/tv/{tmdb_id}?append_to_response=external_ids")
        creators = [c["name"] for c in d.get("created_by", [])]
    imdb_id = (d.get("external_ids") or {}).get("imdb_id") or d.get("imdb_id")
    links = [("other", f"https://www.themoviedb.org/{kind}/{tmdb_id}", "TMDB"),
             ("other", f"https://www.themoviedb.org/{kind}/{tmdb_id}/watch", "Where to watch")]
    if imdb_id:
        links.insert(0, ("imdb", f"https://www.imdb.com/title/{imdb_id}/", None))
    candidate.update({
        "creators": creators[:3],
        "cover_url": f"https://image.tmdb.org/t/p/w500{d['poster_path']}" if d.get("poster_path") else None,
        "cover_source": "tmdb",
        "links": links,
        "external_ids": {"tmdb_id": tmdb_id, **({"imdb_id": imdb_id} if imdb_id else {})},
    })
    return candidate


def lookup_itunes(query, entity):
    q = urllib.parse.quote(query)
    data = http_json(f"https://itunes.apple.com/search?term={q}&entity={entity}&limit=8&country=US")
    kind = "apple_music" if entity == "album" else "apple_podcasts"
    out = []
    for r in data.get("results", []):
        art = r.get("artworkUrl600") or (r.get("artworkUrl100") or "").replace("100x100bb", "600x600bb")
        year = (r.get("releaseDate") or "")[:4]
        out.append({
            "title": r.get("collectionName"),
            "creators": [r["artistName"]] if r.get("artistName") else [],
            "year": int(year) if year.isdigit() and entity == "album" else None,
            "cover_url": art or None,
            "cover_source": "itunes",
            "links": [(kind, r["collectionViewUrl"].split("?")[0], None)] if r.get("collectionViewUrl") else [],
            "external_ids": {"itunes_id": r.get("collectionId")},
            "summary": f"{r.get('collectionName')} — {r.get('artistName')} ({year or '?'}) [Apple]",
        })
    return out


def lookup_musicbrainz(query):
    q = urllib.parse.quote(query)
    data = http_json(f"https://musicbrainz.org/ws/2/release-group/?query={q}&fmt=json&limit=5")
    out = []
    for r in data.get("release-groups", []):
        artists = [a.get("name") for a in r.get("artist-credit", []) if isinstance(a, dict) and a.get("name")]
        year = (r.get("first-release-date") or "")[:4]
        out.append({
            "title": r.get("title"),
            "creators": artists[:3],
            "year": int(year) if year.isdigit() else None,
            "cover_url": f"https://coverartarchive.org/release-group/{r['id']}/front-500",
            "cover_source": "coverartarchive",
            "links": [("other", f"https://musicbrainz.org/release-group/{r['id']}", "MusicBrainz")],
            "external_ids": {"musicbrainz_release_group": r["id"]},
            "summary": f"{r.get('title')} — {', '.join(artists[:2]) or '?'} ({year or '?'}) [MusicBrainz]",
        })
    return out


class _MetaParser(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta, self.title, self._in_title = {}, "", False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            if key and a.get("content") and key not in self.meta:
                self.meta[key] = a["content"].strip()
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data


def lookup_page(url, media_type):
    body, _, final_url = http_get(url)
    parser = _MetaParser()
    parser.feed(body.decode("utf-8", errors="replace"))
    m = parser.meta
    site = m.get("og:site_name") or urllib.parse.urlparse(final_url).netloc.removeprefix("www.")
    title = m.get("og:title") or parser.title.strip() or site
    if media_type == "website":
        title = m.get("og:site_name") or title
        creators = [site]
    else:
        author = m.get("author") or m.get("article:author") or ""
        creators = [author] if author and not author.startswith("http") else []
    image = m.get("og:image") or m.get("twitter:image")
    if image:
        image = urllib.parse.urljoin(final_url, image)
    published = (m.get("article:published_time") or "")[:4]
    return [{
        "title": title,
        "creators": creators,
        "year": int(published) if published.isdigit() else None,
        "cover_url": image,
        "cover_source": "og:image",
        "links": [("official", final_url, None)],
        "external_ids": {"url": final_url},
        "summary": f"{title} ({site})",
    }]


def search(media_type, query):
    """Return candidates; errors from one source don't stop the others."""
    def safe(fn, *args):
        try:
            return fn(*args)
        except (urllib.error.URLError, RuntimeError, ValueError, KeyError) as exc:
            print(f"  (lookup failed: {exc})")
            return []

    if media_type == "book":
        return safe(lookup_book, query)
    if media_type in ("movie", "tv"):
        return safe(lookup_tmdb, query, media_type)
    if media_type == "album":
        return safe(lookup_itunes, query, "album") + safe(lookup_musicbrainz, query)
    if media_type == "podcast":
        return safe(lookup_itunes, query, "podcast")
    if media_type in ("article", "website"):
        if not re.match(r"https?://", query):
            sys.exit("For articles and websites, give the full address, e.g. https://example.com/page")
        return safe(lookup_page, query, media_type)
    return []


# ----------------------------------------------------------------------------
# Database
# ----------------------------------------------------------------------------

def connect():
    return psycopg.connect(os.environ["MEDIASHELF_DATABASE_URL"], connect_timeout=10)


def find_existing(cur, media_type, title):
    cur.execute("SELECT id, title, release_year, status FROM items "
                "WHERE media_type = %s AND lower(title) = lower(%s)", (media_type, title))
    return cur.fetchall()


def get_or_create_creator(cur, name):
    cur.execute("SELECT id FROM creators WHERE lower(name) = lower(%s) ORDER BY id LIMIT 1", (name,))
    row = cur.fetchone()
    if row:
        return row[0]
    cur.execute("INSERT INTO creators (name) VALUES (%s) RETURNING id", (name,))
    return cur.fetchone()[0]


def get_or_create_shelf(cur, name):
    slug = slugify(name)
    cur.execute("SELECT id FROM shelves WHERE slug = %s", (slug,))
    row = cur.fetchone()
    if row:
        return row[0]
    cur.execute("INSERT INTO shelves (slug, name) VALUES (%s, %s) RETURNING id", (slug, name))
    return cur.fetchone()[0]


# ----------------------------------------------------------------------------
# Cover upload (AWS CLI, using the `aws login` session)
# ----------------------------------------------------------------------------

def aws_cli():
    found = shutil.which("aws")
    if found:
        return found
    for candidate in ("/usr/local/bin/aws", r"C:\Program Files\Amazon\AWSCLIV2\aws.exe"):
        if Path(candidate).exists():
            return candidate
    return None


def upload_cover(item_id, cover_url):
    """Download the cover and upload it to S3. Returns the S3 key, or None."""
    aws = aws_cli()
    if not aws:
        print("  AWS CLI not found; skipping the cover.")
        return None
    try:
        body, content_type, _ = http_get(cover_url, timeout=30)
    except urllib.error.URLError as exc:
        print(f"  Couldn't download the cover ({exc}); skipping it.")
        return None
    if not content_type.startswith("image/") or len(body) < 1000:
        print("  The cover address didn't return an image; skipping it.")
        return None
    ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
           "image/gif": ".gif"}.get(content_type) or mimetypes.guess_extension(content_type) or ".img"
    prefix = os.environ.get("MEDIASHELF_COVERS_PREFIX", "covers/")  # e.g. covers/dev/ when testing
    key = f"{prefix}{item_id}{ext}"
    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
        tmp.write(body)
        tmp_path = tmp.name
    try:
        result = subprocess.run(
            [aws, "s3", "cp", tmp_path, f"s3://{os.environ['MEDIASHELF_COVERS_BUCKET']}/{key}",
             "--content-type", content_type,
             "--cache-control", "public, max-age=31536000, immutable",
             "--only-show-errors"],
            capture_output=True, text=True)
    finally:
        os.unlink(tmp_path)
    if result.returncode != 0:
        print(f"  Cover upload failed: {result.stderr.strip() or result.stdout.strip()}")
        print("  (If your AWS sign-in expired, run `aws login` and try again.)")
        return None
    return key


# ----------------------------------------------------------------------------
# The `add` flow
# ----------------------------------------------------------------------------

def pick_candidate(media_type, query):
    print(f"\nLooking up {media_type}: {query}")
    candidates = search(media_type, query)
    labels = [c["summary"] for c in candidates] + ["None of these: enter it by hand"]
    if not candidates:
        print("  No matches found.")
    index = ask_choice("Which one?", labels)
    if index == len(candidates):
        return {"title": query if not query.startswith("http") else "", "creators": [], "year": None,
                "cover_url": None, "cover_source": None,
                "links": [("official", query, None)] if query.startswith("http") else [],
                "external_ids": {}}
    chosen = candidates[index]
    if "tmdb_id" in chosen:
        chosen = tmdb_details(chosen)
    return chosen


def collect_details(cur, media_type, c):
    print("\nPress Enter to keep a suggested value.")
    title = ask("Title", c.get("title") or "")
    while not title:
        title = ask("Title (required)")
    creators_text = ask(f"{DEFAULT_ROLE[media_type].title()}(s), comma-separated", ", ".join(c.get("creators") or []))
    creators = [n.strip() for n in creators_text.split(",") if n.strip()]
    year_text = ask("Year", str(c["year"]) if c.get("year") else "")
    year = int(year_text) if year_text.isdigit() else None

    print("\nStatus:")
    status = STATUSES[ask_choice("Status", [label for _, label in STATUSES])][0]

    entry = None
    if status != "want":
        started = ask_date("Started on") if status in ("in_progress", "abandoned", "finished") else None
        finished = ask_date("Finished on", "today") if status in ("finished", "abandoned") else None
        rating = ask_rating() if status in ("finished", "abandoned") else None
        notes = ask("Notes (a line or two, optional)", "")
        post_url = ask("Blog post address, e.g. /BlogPosts/4 (optional)", "")
        entry = {"started_on": started, "finished_on": finished, "rating": rating,
                 "notes": notes or None, "post_url": post_url or None}

    cur.execute("SELECT name FROM shelves ORDER BY sort_order, name")
    existing = [r[0] for r in cur.fetchall()]
    if existing:
        print(f"\nExisting shelves: {', '.join(existing)}")
    shelves_text = ask("Shelves, comma-separated (new names are created; optional)", "")
    shelves = [s.strip() for s in shelves_text.split(",") if s.strip()]

    links = list(c.get("links") or [])
    cur.execute("SELECT code FROM link_kinds ORDER BY category, code")
    kinds = [r[0] for r in cur.fetchall()]
    print(f"\nLinks so far: {', '.join(k for k, _, _ in links) or 'none'}")
    while True:
        extra = ask(f"Add a link as '<kind> <url>' (kinds: {', '.join(kinds)}), blank to finish", "")
        if not extra:
            break
        parts = extra.split(None, 1)
        if len(parts) == 2 and parts[0] in kinds and parts[1].startswith("http"):
            links.append((parts[0], parts[1], None))
        else:
            print("  Format: spotify https://open.spotify.com/album/...")

    is_public = ask_yes_no("Show this on the public page?", True)
    return {"title": title, "creators": creators, "year": year, "status": status, "entry": entry,
            "shelves": shelves, "links": links, "is_public": is_public}


def print_summary(media_type, d, c):
    print("\n" + "-" * 60)
    print(f"  {d['title']} ({d['year'] or '?'})  [{media_type}]")
    if d["creators"]:
        print(f"  {DEFAULT_ROLE[media_type]}: {', '.join(d['creators'])}")
    print(f"  status: {d['status']}" + ("" if d["is_public"] else "   (private)"))
    if d["entry"]:
        e = d["entry"]
        print(f"  started {e['started_on'] or '-'}, finished {e['finished_on'] or '-'}, "
              f"rating {e['rating'] if e['rating'] is not None else 'unrated'}")
        if e["notes"]:
            print(f"  notes: {e['notes']}")
        if e["post_url"]:
            print(f"  post: {e['post_url']}")
    if d["shelves"]:
        print(f"  shelves: {', '.join(d['shelves'])}")
    for kind, url, _ in d["links"]:
        print(f"  link: {kind} {url}")
    print(f"  cover: {c.get('cover_url') or 'none'}")
    print("-" * 60)


def cmd_add(media_type, query):
    target = os.environ.get("MEDIASHELF_TARGET", "(unlabeled database)")
    candidate = pick_candidate(media_type, query)

    with connect() as conn, conn.cursor() as cur:
        matches = find_existing(cur, media_type, candidate.get("title") or "")
        if matches:
            m = matches[0]
            print(f"\n'{m[1]}' ({m[2] or '?'}) is already on your shelf.")
            if ask_yes_no("Log another read/watch/listen of it instead of a new item?", True):
                return add_entry_to_existing(conn, cur, m[0], m[1], target)

        details = collect_details(cur, media_type, candidate)
        print_summary(media_type, details, candidate)
        if not ask_yes_no(f"Save to {target}?", False):
            print("Nothing saved.")
            conn.rollback()
            return

        cur.execute(
            "INSERT INTO items (media_type, title, release_year, status, is_public, cover_source, external_ids) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (media_type, details["title"], details["year"], details["status"], details["is_public"],
             candidate.get("cover_source") if candidate.get("cover_url") else None,
             json.dumps({k: v for k, v in (candidate.get("external_ids") or {}).items() if v})))
        item_id = cur.fetchone()[0]

        for order, name in enumerate(details["creators"]):
            creator_id = get_or_create_creator(cur, name)
            cur.execute("INSERT INTO item_creators (item_id, creator_id, role, sort_order) "
                        "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                        (item_id, creator_id, DEFAULT_ROLE[media_type], order))
        for order, (kind, url, label) in enumerate(details["links"]):
            cur.execute("INSERT INTO item_links (item_id, kind, url, label, sort_order, checked_on) "
                        "VALUES (%s, %s, %s, %s, %s, current_date)", (item_id, kind, url, label, order))
        if details["entry"]:
            e = details["entry"]
            cur.execute("INSERT INTO entries (item_id, started_on, finished_on, rating, notes, post_url) "
                        "VALUES (%s, %s, %s, %s, %s, %s)",
                        (item_id, e["started_on"], e["finished_on"], e["rating"], e["notes"], e["post_url"]))
        for name in details["shelves"]:
            cur.execute("INSERT INTO item_shelves (item_id, shelf_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                        (item_id, get_or_create_shelf(cur, name)))

        if candidate.get("cover_url") and candidate.get("cover_source") in HOTLINK_SOURCES:
            # TMDB's terms limit cached copies to 6 months, so keep TMDB's own image address.
            key = candidate["cover_url"]
            cur.execute("UPDATE items SET cover_key = %s, cover_source = %s WHERE id = %s",
                        (key, candidate["cover_source"], item_id))
        elif candidate.get("cover_url"):
            print("Uploading cover...")
            key = upload_cover(item_id, candidate["cover_url"])
            cur.execute("UPDATE items SET cover_key = %s, cover_source = %s WHERE id = %s",
                        (key, candidate.get("cover_source") if key else None, item_id))
        conn.commit()
    print(f"Saved '{details['title']}' (item {item_id}) to {target}.")


def add_entry_to_existing(conn, cur, item_id, title, target):
    print("\nStatus:")
    status = STATUSES[ask_choice("Status", [label for _, label in STATUSES])][0]
    started = ask_date("Started on")
    finished = ask_date("Finished on", "today") if status in ("finished", "abandoned") else None
    rating = ask_rating() if status in ("finished", "abandoned") else None
    notes = ask("Notes (optional)", "")
    post_url = ask("Blog post address (optional)", "")
    if not ask_yes_no(f"Save this entry for '{title}' to {target}?", False):
        print("Nothing saved.")
        conn.rollback()
        return
    cur.execute("INSERT INTO entries (item_id, started_on, finished_on, rating, notes, post_url) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (item_id, started, finished, rating, notes or None, post_url or None))
    cur.execute("UPDATE items SET status = %s WHERE id = %s", (status, item_id))
    conn.commit()
    print(f"Saved a new entry for '{title}'.")


def cmd_recent():
    with connect() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT i.id, i.media_type, i.title, i.status, i.is_public,
                   (SELECT max(finished_on) FROM entries e WHERE e.item_id = i.id)
            FROM items i ORDER BY i.created_at DESC LIMIT 15""")
        rows = cur.fetchall()
    print(f"Most recently added ({os.environ.get('MEDIASHELF_TARGET', '?')}):")
    for item_id, mt, title, status, public, finished in rows:
        print(f"  {item_id:>4}  {mt:<8} {title[:50]:<50} {status:<11} {str(finished or ''):<10}"
              f"{'' if public else '  (private)'}")
    if not rows:
        print("  (nothing yet)")


def main(argv):
    load_settings()
    if len(argv) >= 3 and argv[0] == "add" and argv[1] in MEDIA_TYPES:
        cmd_add(argv[1], " ".join(argv[2:]))
    elif argv[:1] == ["recent"]:
        cmd_recent()
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except KeyboardInterrupt:
        print("\nCancelled. Nothing saved.")
