"""Discover HJP dictionary entries, save progress in SQLite, and build an MDX."""

import argparse
from contextlib import closing
from html import escape
from itertools import count, groupby
import json
from math import isfinite
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unicodedata import normalize
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from mdict_utils.writer import pack, pack_mdx_txt
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE = "https://hjp.znanje.hr/"
INDEX = BASE + "index.php"
LETTERS = "abcdefghijklmnopqrstuvwxyzčćđšžäöüéçñ"
PREFIX_CHARS = LETTERS + "0123456789\u00a0.-–/'’()&,!"
SUGGESTION_LIMIT = 10
NO_MATCH = "Nijedna natuknica u rječničkoj bazi"
ENTRY_LINK = 'a[href*="show=search_by_id"]'
SECTIONS = {
    "izvedeni-oblici": "Izvedeni oblici",
    "definicija": "Definicija",
    "sintagma": "Sintagma",
    "frazeologija": "Frazeologija",
    "onomastika": "Onomastika",
    "etimologija": "Etimologija",
}
HTML_TAGS = set(
    "a b i em strong sup sub u s br div p span table thead tbody tr th td "
    "ol ul li blockquote".split()
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS crawl_mode (name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    UNIQUE (kind, value)
);
CREATE INDEX IF NOT EXISTS pending_jobs ON jobs (status, kind);
CREATE TABLE IF NOT EXISTS entries (
    id TEXT PRIMARY KEY,
    html TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS headwords (
    key TEXT NOT NULL,
    entry_id TEXT NOT NULL REFERENCES entries(id),
    PRIMARY KEY (key, entry_id)
);
"""


def clean_key(word):
    return normalize("NFC", " ".join(word.split())).lower()


def entry_target(href):
    url = urlsplit(urljoin(BASE, href))
    if url.scheme != "https" or url.netloc != "hjp.znanje.hr" or url.path != "/index.php":
        return None
    query = parse_qs(url.query)
    if query.get("show") == ["search_by_id"] and query.get("id"):
        return query["id"][0], query.get("keyword", [""])[0]
    return None


def queue(db, kind, values):
    db.executemany(
        "INSERT OR IGNORE INTO jobs (kind, value) VALUES (?, ?)",
        ((kind, value) for value in values),
    )


def start_jobs(db, index):
    with db:
        mode = db.execute("SELECT name FROM crawl_mode").fetchone()
        if mode is None:
            mode = ("index" if index is not None else "discover",)
            db.execute("INSERT INTO crawl_mode VALUES (?)", mode)
        if index is not None and mode[0] == "discover":
            raise ValueError("Use a separate database for an index crawl.")
        if index is not None:
            for line in index:
                value = line.strip()
                if not value or value.startswith("#"):
                    continue
                target = entry_target(value)
                if target:
                    queue(db, "entry", [target[0]])
                elif value.startswith(("http://", "https://")):
                    raise ValueError(f"Expected an HJP entry URL, got {value!r}")
                else:
                    queue(db, "word", [value])
        elif mode[0] == "discover" and not db.execute("SELECT 1 FROM jobs LIMIT 1").fetchone():
            queue(db, "word", LETTERS)
            queue(db, "prefix", (a + b for a in PREFIX_CHARS for b in PREFIX_CHARS))
    return mode[0] == "discover"


class HJP:
    def __init__(self, session, delay):
        self.session = session
        self.delay = delay
        self.next_request = 0

    def request(self, method, url, **kwargs):
        sleep(max(0, self.next_request - monotonic()))
        with self.session.request(method, url, timeout=30, **kwargs) as response:
            response.raise_for_status()
            self.next_request = monotonic() + self.delay
            return response.text

    def suggestions(self, prefix):
        raw = self.request("GET", BASE + "hjp_ajax.php", params={"term": prefix})
        # HJP serves an empty body for some queries shorter than two bytes.
        records = json.loads(raw) if raw.strip() else []
        return [record["label"] for record in records]


def entry_html(soup, source):
    header = soup.select_one("p.libersina.xl")
    grammar = header.parent.select_one("p.libersina.md")
    parts = [f"<h2>{header.decode_contents()}</h2>"]
    if grammar:
        parts.append(f"<p>{grammar.decode_contents()}</p>")
    for section_id, title in SECTIONS.items():
        section = soup.find(id=section_id)
        if section and section.get_text(strip=True):
            parts.append(f"<h3>{title}</h3>{section.decode_contents()}")
    parts.append(f'<p><a href="{escape(source)}">Hrvatski jezični portal</a></p>')

    fragment = BeautifulSoup("".join(parts), "html.parser")
    for tag in fragment.select("script, style, iframe, object, svg, template"):
        tag.decompose()
    for tag in fragment.find_all(True):
        if tag.name not in HTML_TAGS and tag.name not in {"h2", "h3"}:
            tag.unwrap()
            continue
        attrs = {name: tag[name] for name in ("colspan", "rowspan") if tag.has_attr(name)}
        if tag.name == "a":
            target = entry_target(tag.get("href", ""))
            if target:
                attrs["href"] = INDEX + "?" + urlencode(
                    {"show": "search_by_id", "id": target[0]}
                )
            elif tag.get("href") == source:
                attrs["href"] = source
        tag.attrs = attrs
    # The packer uses a line containing only </> as the record separator.
    return re.sub(r"[\r\n]+", " ", str(fragment))


def save_entry(db, soup, requested_word, requested_id, discover):
    links = {
        target
        for a in soup.select(ENTRY_LINK)
        if (target := entry_target(a["href"]))
    }
    canonical = {
        target
        for a in soup.select(ENTRY_LINK)
        if a.get_text(strip=True).startswith("Izravna poveznica")
        and (target := entry_target(a["href"]))
    }
    if len(canonical) != 1:
        raise ValueError("Expected one direct HJP entry link")
    entry_id, keyword = canonical.pop()
    if requested_id and requested_id != entry_id:
        raise ValueError(f"HJP returned entry {entry_id!r} for {requested_id!r}")

    source = INDEX + "?" + urlencode({"show": "search_by_id", "id": entry_id})
    header = soup.select_one("p.libersina.xl")
    keys = {clean_key(keyword), clean_key(requested_word)} - {""}
    if not keys:
        keys.add(clean_key(header.get_text(" ", strip=True)))
    db.execute(
        "INSERT OR REPLACE INTO entries (id, html) VALUES (?, ?)",
        (entry_id, entry_html(soup, source)),
    )
    db.executemany(
        "INSERT OR IGNORE INTO headwords VALUES (?, ?)",
        ((key, entry_id) for key in keys),
    )
    queue(db, "entry", [entry_id])
    db.execute("UPDATE jobs SET status = 'done' WHERE kind = 'entry' AND value = ?", (entry_id,))
    if discover:
        queue(db, "entry", sorted({link_id for link_id, _ in links} - {entry_id}))


def process(db, site, kind, value, discover):
    if kind == "prefix":
        labels = site.suggestions(value)
        queue(db, "word", labels)
        # A server that trims a trailing character can repeat the parent page.
        # Only descend while at least one result could extend this prefix.
        if len(labels) >= SUGGESTION_LIMIT and any(len(label) > len(value) for label in labels):
            queue(db, "prefix", (value + char for char in PREFIX_CHARS))
        return "done"

    if kind == "word":
        html = site.request(
            "POST", INDEX, params={"show": "search"},
            data={"word": value, "search": "Pretraga"},
        )
    else:
        html = site.request("GET", INDEX, params={"show": "search_by_id", "id": value})

    soup = BeautifulSoup(html, "html.parser")
    if soup.select_one("p.libersina.xl"):
        word, entry_id = (value, None) if kind == "word" else ("", value)
        save_entry(db, soup, word, entry_id, discover)
        return "done"

    if kind == "word":
        matches = list(dict.fromkeys(
            target[0]
            for a in soup.select(f"p.libersina.md {ENTRY_LINK}")
            if (target := entry_target(a["href"]))
        ))
        if matches:
            queue(db, "entry", matches)
            return "done"
        if NO_MATCH in soup.get_text(" ", strip=True):
            return "done" if discover else "missing"

    raise ValueError("HJP returned an unrecognized page")


def crawl(db, site, limit, discover):
    requests_to_make = count(1) if limit is None else range(1, limit + 1)
    for completed in requests_to_make:
        for kind in ("entry", "word", "prefix"):
            job = db.execute(
                "SELECT kind, value FROM jobs WHERE status = 'pending' AND kind = ? LIMIT 1",
                (kind,),
            ).fetchone()
            if job:
                break
        if job is None:
            break
        try:
            with db:
                status = process(db, site, *job, discover)
                db.execute("UPDATE jobs SET status = ? WHERE kind = ? AND value = ?", (status, *job))
        except requests.RequestException as error:
            raise ValueError(f"{job[0]} {job[1]!r}: {error}") from error
        except (ValueError, TypeError, KeyError) as error:
            print(f"Unresolved {job!r}: {error}", flush=True)
            with db:
                db.execute("UPDATE jobs SET status = 'failed' WHERE kind = ? AND value = ?", job)
            if db.execute("SELECT count(*) FROM jobs WHERE status = 'failed'").fetchone()[0] >= 20:
                raise ValueError("Paused after 20 unresolved responses. Check the crawl log.") from error
        if completed % 100 == 0:
            print(f"Processed {completed} requests this run", flush=True)


def export_mdx(db, output, allow_partial):
    outstanding = dict(db.execute(
        "SELECT status, count(*) FROM jobs WHERE status != 'done' GROUP BY status"
    ))
    if outstanding and not allow_partial:
        details = ", ".join(f"{count} {status}" for status, count in outstanding.items())
        raise ValueError(f"Crawl has {details} jobs. Use --partial to export a preview.")
    if not db.execute("SELECT 1 FROM headwords LIMIT 1").fetchone():
        raise ValueError("No entries are available to export.")

    rows = db.execute(
        "SELECT h.key, e.html FROM headwords h JOIN entries e ON e.id = h.entry_id "
        "ORDER BY h.key, h.entry_id"
    )
    with TemporaryDirectory(dir=output.parent) as directory:
        source = Path(directory) / "entries.txt"
        target = Path(directory) / "dictionary.mdx"
        with source.open("w", encoding="utf-8") as file:
            for key, records in groupby(rows, key=lambda row: row[0]):
                file.write(f"{key}\n")
                separator = ""
                for _, html in records:
                    file.write(separator + html)
                    separator = "<hr>"
                file.write("\n</>\n")
        pack(str(target), pack_mdx_txt(str(source)), title="Hrvatski jezični portal", description=BASE)
        target.replace(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("hjp.sqlite3"))
    commands = parser.add_subparsers(dest="command", required=True)
    crawl_parser = commands.add_parser("crawl", help="Fetch entries and save crawl progress")
    crawl_parser.add_argument("--index", type=argparse.FileType("r", encoding="utf-8-sig"),
                              help="UTF-8 headwords or HJP entry URLs, one per line")
    crawl_parser.add_argument("--limit", type=int, help="Maximum requests per run")
    crawl_parser.add_argument("--build", action="store_true", help="Pack hjp.mdx when the queue drains")
    crawl_parser.add_argument("--retry-failed", action="store_true", help="Requeue unresolved responses")
    crawl_parser.add_argument("--delay", type=float, default=1.0, help="Seconds between requests")
    export_parser = commands.add_parser("export", help="Package stored entries as an MDict file")
    export_parser.add_argument("output", type=Path, nargs="?", default=Path("hjp.mdx"))
    export_parser.add_argument("--partial", action="store_true", help="Allow an unfinished crawl")
    args = parser.parse_args()
    if args.command == "crawl" and (
        not isfinite(args.delay) or args.delay < 0.5 or (args.limit is not None and args.limit < 1)
    ):
        parser.error("Use a delay of at least 0.5 seconds and a positive request limit")
    if args.command == "export":
        if args.output.suffix.lower() != ".mdx":
            parser.error("The output filename must end in .mdx")
        if args.db.resolve() == args.output.resolve():
            parser.error("The MDX output and SQLite database must use different files")

    try:
        with closing(sqlite3.connect(args.db)) as db:
            db.executescript(SCHEMA)
            if args.command == "crawl":
                if args.index is None:
                    discover = start_jobs(db, None)
                else:
                    with args.index:
                        discover = start_jobs(db, args.index)
                if args.retry_failed:
                    with db:
                        db.execute("UPDATE jobs SET status = 'pending' WHERE status = 'failed'")
                with requests.Session() as session:
                    retries = Retry(total=4, backoff_factor=5, allowed_methods={"GET", "POST"},
                                    status_forcelist=(429, 500, 502, 503, 504))
                    session.mount(BASE, HTTPAdapter(max_retries=retries))
                    session.headers["User-Agent"] = "HJP-Scraper/1.0 (offline dictionary builder)"
                    crawl(db, HJP(session, args.delay), args.limit, discover)
                count = db.execute("SELECT count(*) FROM entries").fetchone()[0]
                pending = db.execute("SELECT count(*) FROM jobs WHERE status = 'pending'").fetchone()[0]
                missing = db.execute("SELECT count(*) FROM jobs WHERE status = 'missing'").fetchone()[0]
                failed = db.execute("SELECT count(*) FROM jobs WHERE status = 'failed'").fetchone()[0]
                print(f"{count} entries saved, {pending} queued, {missing} missing, {failed} failed.")
                if args.build and not pending:
                    output = Path("hjp-partial.mdx" if failed or missing else "hjp.mdx")
                    if output.resolve() == args.db.resolve():
                        raise ValueError("Database and MDX output paths must differ")
                    export_mdx(db, output, allow_partial=True)
                    print(f"Wrote {output}")
            else:
                export_mdx(db, args.output, args.partial)
                print(f"Wrote {args.output}")
    except KeyboardInterrupt:
        parser.exit(130, "Interrupted. Committed entries and queue progress are saved.\n")
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
