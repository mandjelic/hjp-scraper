# HJP Scraper

Explanations available in [English](#english) and [Croatian](#hrvatski)

## English

Collects dictionary data from [Hrvatski jezični portal (HJP)](https://hjp.znanje.hr).

### Purpose

* Address the lack of offline dictionaries for **Croatian**.
	* Users can compile and format dictionary entries using the collected data.
* The collected data can also be used for other purposes.

### Build an offline MDict dictionary

```sh
python -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python bulk.py crawl --build
```

The crawl stores its queue and entries in `hjp.sqlite3`. Run the same crawl
command after an interruption to resume. It waits one second between requests by
default. Use `crawl --limit 25` for a short run and
`export --partial preview.mdx` to pack the entries collected so far.

With `--build`, an empty queue triggers export to `hjp.mdx`. If any lookups
are unresolved, the output is named `hjp-partial.mdx`. The crawler pauses
after 20 parsing failures. Inspect the errors and use `crawl --retry-failed
--build` to retry those pages. To rebuild from a finished database, run
`.venv/bin/python bulk.py export hjp.mdx`.

Discovery uses HJP autocomplete, single-letter lookups and links between
dictionary entries. HJP caps autocomplete at ten results and publishes no
complete index through these interfaces, so discovery cannot verify coverage of
every entry. If you have a complete list of entry URLs or headwords, supply it
as UTF-8 text with one URL or headword per line. Exact entry URLs give the most
direct coverage.

```sh
.venv/bin/python bulk.py --db indexed.sqlite3 crawl --index headwords.txt
.venv/bin/python bulk.py --db indexed.sqlite3 export hjp.mdx
.venv/bin/mdict -q kuća hjp.mdx
```

The MDX includes definitions, grammar, inflected forms, expressions, onomastics
and etymology when HJP provides them. Homographs appear together under their
lookup key. Open the file with GoldenDict or another MDict-compatible reader.
For a single terminal lookup, use `.venv/bin/python main.py kuća`.

## Hrvatski

### Cilj

* Olakšati izradu hrvatskih rječnika za izvanmrežnu uporabu.
	* Koristeći prikupljena podatke, korisnici mogu sastavljati i oblikovati rječničke natuknice.
* Prikupljeni podaci mogu poslužiti i u druge svrhe.
