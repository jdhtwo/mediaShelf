-- mediaShelf: the public, read-only surface the API reads.
--
-- Everything the website may see lives in the `api` schema as views.
-- The API's database login (mediashelf_api) can read these views and nothing
-- else: it has no access to the tables in `public`, so private items
-- (is_public = false) can never reach it, even through a bug in the API.
--
-- Views run with their owner's privileges, so they can read the tables while
-- the API login cannot. Safe to re-run: every statement replaces what's there.
-- Run after schema.sql, and after the mediashelf_api role exists
-- (see create_api_role.sh).

CREATE SCHEMA IF NOT EXISTS api;

-- One row per public item, with everything the page needs already joined.
CREATE OR REPLACE VIEW api.items AS
SELECT
  i.id,
  i.media_type,
  mt.label  AS media_label,
  i.title,
  i.release_year,
  i.status,
  st.label  AS status_label,
  i.cover_key,
  i.cover_source,

  -- Most recent finish and its rating, for sorting and "recently finished" lists.
  latest.finished_on AS last_finished_on,
  latest.rating      AS last_rating,

  COALESCE((
    SELECT jsonb_agg(jsonb_build_object(
             'name',       c.name,
             'role',       ic.role,
             'role_label', cr.label,
             'links', COALESCE((
               SELECT jsonb_agg(jsonb_build_object(
                        'kind', cl.kind,
                        'label', COALESCE(cl.label, lk.label),
                        'url', cl.url)
                      ORDER BY cl.sort_order, cl.id)
               FROM creator_links cl
               JOIN link_kinds lk ON lk.code = cl.kind
               WHERE cl.creator_id = c.id), '[]'::jsonb))
           ORDER BY ic.sort_order, c.name)
    FROM item_creators ic
    JOIN creators c       ON c.id = ic.creator_id
    JOIN creator_roles cr ON cr.code = ic.role
    WHERE ic.item_id = i.id), '[]'::jsonb) AS creators,

  COALESCE((
    SELECT jsonb_agg(jsonb_build_object(
             'started_on',  e.started_on,
             'finished_on', e.finished_on,
             'rating',      e.rating,
             'notes',       e.notes,
             'post_url',    e.post_url)
           ORDER BY e.finished_on DESC NULLS LAST, e.id DESC)
    FROM entries e
    WHERE e.item_id = i.id), '[]'::jsonb) AS entries,

  COALESCE((
    SELECT jsonb_agg(jsonb_build_object(
             'kind',     il.kind,
             'label',    COALESCE(il.label, lk.label),
             'category', lk.category,
             'url',      il.url)
           ORDER BY il.sort_order, il.id)
    FROM item_links il
    JOIN link_kinds lk ON lk.code = il.kind
    WHERE il.item_id = i.id), '[]'::jsonb) AS links,

  COALESCE((
    SELECT jsonb_agg(jsonb_build_object('slug', s.slug, 'name', s.name)
           ORDER BY s.sort_order, s.name)
    FROM item_shelves isf
    JOIN shelves s ON s.id = isf.shelf_id
    WHERE isf.item_id = i.id), '[]'::jsonb) AS shelves

FROM items i
JOIN media_types mt ON mt.code = i.media_type
JOIN statuses st    ON st.code = i.status
LEFT JOIN LATERAL (
  SELECT e.finished_on, e.rating
  FROM entries e
  WHERE e.item_id = i.id AND e.finished_on IS NOT NULL
  ORDER BY e.finished_on DESC, e.id DESC
  LIMIT 1
) latest ON true
WHERE i.is_public;

-- Shelves that have at least one public item, with counts.
CREATE OR REPLACE VIEW api.shelves AS
SELECT s.slug, s.name, s.description, s.sort_order, count(*) AS item_count
FROM shelves s
JOIN item_shelves isf ON isf.shelf_id = s.id
JOIN items i          ON i.id = isf.item_id AND i.is_public
GROUP BY s.id;

-- Lookup lists for the page's filters.
CREATE OR REPLACE VIEW api.media_types AS SELECT code, label FROM media_types;
CREATE OR REPLACE VIEW api.statuses    AS SELECT code, label FROM statuses;

-- The API login: read the api views, nothing else.
GRANT USAGE  ON SCHEMA api TO mediashelf_api;
GRANT SELECT ON ALL TABLES IN SCHEMA api TO mediashelf_api;
-- Views added to `api` later are readable automatically.
ALTER DEFAULT PRIVILEGES IN SCHEMA api GRANT SELECT ON TABLES TO mediashelf_api;
