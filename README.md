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

- `db/schema.sql` — tables, lookup data, the public view and the read-only role

## Secrets

No credentials are stored in this repo. The database connection string lives in
AWS Systems Manager Parameter Store.
