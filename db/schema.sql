-- mediaShelf schema (PostgreSQL / Neon)
-- v1. The public view and read-only API login are in api.sql / create_api_role.sh.

------------------------------------------------------------------------
-- Lookup tables (add a row to add a new kind of thing)
------------------------------------------------------------------------

CREATE TABLE media_types (
  code  text PRIMARY KEY,
  label text NOT NULL
);

INSERT INTO media_types (code, label) VALUES
  ('book', 'Book'), ('tv', 'TV'), ('movie', 'Movie'), ('website', 'Website'),
  ('podcast', 'Podcast'), ('album', 'Album'), ('article', 'Article');

-- Where an item stands (Goodreads-style built-in shelves).
CREATE TABLE statuses (
  code  text PRIMARY KEY,
  label text NOT NULL
);

INSERT INTO statuses (code, label) VALUES
  ('want', 'Want to'), ('in_progress', 'In progress'),
  ('finished', 'Finished'), ('abandoned', 'Gave up');

-- What a person did on an item.
CREATE TABLE creator_roles (
  code  text PRIMARY KEY,
  label text NOT NULL
);

INSERT INTO creator_roles (code, label) VALUES
  ('author', 'Author'), ('director', 'Director'), ('creator', 'Creator'),
  ('artist', 'Artist'), ('host', 'Host'), ('narrator', 'Narrator'),
  ('editor', 'Editor'), ('publisher', 'Publisher');

-- Kinds of external links. category groups them on the page.
CREATE TABLE link_kinds (
  code     text PRIMARY KEY,
  label    text NOT NULL,
  category text NOT NULL CHECK (category IN ('listen', 'watch', 'read', 'info'))
);

INSERT INTO link_kinds (code, label, category) VALUES
  ('spotify', 'Spotify', 'listen'),
  ('apple_music', 'Apple Music', 'listen'),
  ('apple_podcasts', 'Apple Podcasts', 'listen'),
  ('bandcamp', 'Bandcamp', 'listen'),
  ('youtube', 'YouTube', 'watch'),
  ('netflix', 'Netflix', 'watch'),
  ('prime_video', 'Prime Video', 'watch'),
  ('max', 'Max', 'watch'),
  ('hulu', 'Hulu', 'watch'),
  ('disney_plus', 'Disney+', 'watch'),
  ('apple_tv', 'Apple TV', 'watch'),
  ('library', 'Library', 'read'),
  ('bookshop', 'Bookshop.org', 'read'),
  ('official', 'Official site', 'info'),
  ('wikipedia', 'Wikipedia', 'info'),
  ('imdb', 'IMDb', 'info'),
  ('other', 'Link', 'info');

------------------------------------------------------------------------
-- Core tables
------------------------------------------------------------------------

-- One row per book/show/movie/etc., however many times it's consumed.
CREATE TABLE items (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  media_type   text NOT NULL REFERENCES media_types(code),
  title        text NOT NULL,
  release_year smallint,
  status       text NOT NULL DEFAULT 'want' REFERENCES statuses(code),
  is_public    boolean NOT NULL DEFAULT true,   -- private items never leave the database
  cover_key    text,          -- S3 key of our copy ('covers/42.jpg'), or the source's own https URL
                              -- for sources whose terms limit caching (TMDB: max 6 months)
  cover_source text,          -- where the cover came from, for attribution: 'openlibrary', 'tmdb', ...
  external_ids jsonb NOT NULL DEFAULT '{}',     -- e.g. {"isbn": "...", "tmdb_id": 123}
  created_at   timestamptz NOT NULL DEFAULT now()
);

-- Authors, directors, artists, hosts... one row per person or group.
CREATE TABLE creators (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name       text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- Many-to-many: who made what, in what role, in what order.
CREATE TABLE item_creators (
  item_id    bigint NOT NULL REFERENCES items(id)    ON DELETE CASCADE,
  creator_id bigint NOT NULL REFERENCES creators(id) ON DELETE CASCADE,
  role       text   NOT NULL REFERENCES creator_roles(code),
  sort_order int    NOT NULL DEFAULT 0,
  PRIMARY KEY (item_id, creator_id, role)
);

-- One row per read/watch/listen; rereads and rewatches get their own row.
CREATE TABLE entries (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  item_id     bigint NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  started_on  date,
  finished_on date,
  -- 0 to 5 in steps of 0.5. NULL = not rated (different from 0 stars).
  rating      numeric(2,1) CHECK (rating BETWEEN 0 AND 5 AND rating * 2 = trunc(rating * 2)),
  notes       text,               -- a line or two; longer thoughts go in a blog post
  post_url    text,               -- e.g. '/BlogPosts/4'
  created_at  timestamptz NOT NULL DEFAULT now()
);

-- Links for items (where to watch/listen/read, info pages).
CREATE TABLE item_links (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  item_id    bigint NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  kind       text   NOT NULL REFERENCES link_kinds(code),
  url        text   NOT NULL,
  label      text,              -- optional override of the kind's label
  sort_order int    NOT NULL DEFAULT 0,
  checked_on date               -- when the link was last confirmed; streaming links go stale
);

-- Links for creators (official site, Wikipedia, Bandcamp, ...).
CREATE TABLE creator_links (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  creator_id bigint NOT NULL REFERENCES creators(id) ON DELETE CASCADE,
  kind       text   NOT NULL REFERENCES link_kinds(code),
  url        text   NOT NULL,
  label      text,
  sort_order int    NOT NULL DEFAULT 0
);

-- Themed shelves.
CREATE TABLE shelves (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  slug        text NOT NULL UNIQUE,
  name        text NOT NULL,
  description text,
  sort_order  int NOT NULL DEFAULT 0
);

-- Many-to-many: an item can sit on several shelves.
CREATE TABLE item_shelves (
  item_id  bigint NOT NULL REFERENCES items(id)   ON DELETE CASCADE,
  shelf_id bigint NOT NULL REFERENCES shelves(id) ON DELETE CASCADE,
  PRIMARY KEY (item_id, shelf_id)
);

-- Indexes for the foreign keys the API will join and filter on.
CREATE INDEX ON entries (item_id);
CREATE INDEX ON item_creators (creator_id);
CREATE INDEX ON item_links (item_id);
CREATE INDEX ON creator_links (creator_id);
CREATE INDEX ON item_shelves (shelf_id);

-- The public read-only surface for the API is in api.sql.
