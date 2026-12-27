# mediaShelf

A personal media log — books, TV, movies, websites, podcasts, albums and
articles — in the spirit of Goodreads and Letterboxd. It powers the shelf
page on [danharding.link](https://danharding.link).

## How it fits together

```
danharding.link (Hostinger, static)  ──fetch──▶  AWS Lambda (Python)  ──SQL──▶  Neon Postgres
        media page                               read-only public API           the data
```

- **Neon Postgres** holds the data. Entries are added directly with SQL.
- **AWS Lambda** (Python) serves a read-only JSON API. It reads one view that
  returns only public items, using a read-only database login.
- **The website** lives in a separate repo (`www`) and calls the API.

## Layout

- `db/schema.sql` — tables and lookup data
- `db/api.sql` — the `api` schema: views of public items only, readable by the API login
- `db/create_api_role.sh <branch>` — creates the read-only `mediashelf_api` login on a
  Neon branch and applies `api.sql` (safe to re-run; sets the password only once)
- `neon.ts` — Neon project config (used by the Neon CLI)
- `api/handler.py` — the AWS Lambda function (Python 3.13, arm64): `GET /` returns all public
  items, shelves and filter lists as JSON. Live at
  https://t6kqbp433avqt2yg2oecrzhciy0pvyax.lambda-url.us-east-2.on.aws/
- `infra/` — IAM and S3 bucket policies, the one-time AWS setup (`SETUP.md`), and
  `update_lambda.sh` to ship code changes
- `helper/` — a command-line tool run on your own computer to add entries: looks up
  title, creators, year, cover and links from public sources, uploads the cover to
  Amazon S3, and inserts the rows (to come)

## Data sources

Covers and metadata come from Open Library, TMDB, the Cover Art Archive /
MusicBrainz, the iTunes Search API, and a page's own `og:image`. Copies of covers
are stored in Amazon S3 (bucket `mediashelf-covers-jdhtwo`, public read for `covers/*` only). Each source's terms (e.g. TMDB attribution) are followed
on the public page.

## Secrets

No credentials are stored in this repo. The API's database connection string lives
in AWS Systems Manager Parameter Store. The helper reads its keys from a local
`.env` file, which `.gitignore` keeps out of git.
