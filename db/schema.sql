-- mediaShelf schema (PostgreSQL / Neon)
-- Draft v0: agreed core tables. Covers and external links still to be added.

-- Kinds of media. A lookup table so new kinds are just new rows.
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

-- One row per book/show/movie/etc., however many times it's consumed.
CREATE TABLE items (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  media_type   text NOT NULL REFERENCES media_types(code),
  title        text NOT NULL,
  creator      text,               -- author, director, artist, host
  release_year smallint,
  link_url     text,               -- the website itself, or an external page
  status       text NOT NULL DEFAULT 'want' REFERENCES statuses(code),
  is_public    boolean NOT NULL DEFAULT true,   -- private items never leave the database
  created_at   timestamptz NOT NULL DEFAULT now()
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

-- TODO: public view + read-only role for the API.
