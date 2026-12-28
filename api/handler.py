"""mediaShelf public API (AWS Lambda, Python).

One read-only endpoint, called through a Lambda function URL:

    GET /  ->  {"items": [...], "shelves": [...], "media_types": [...], "statuses": [...]}

The database connection string lives in AWS Systems Manager Parameter Store
(SecureString). It is fetched once per Lambda container and the connection is
reused across requests. The database login can only read the `api` views
(see db/api.sql), so this code cannot see private items or change anything.

CORS is configured on the function URL, not here, so this code sets no
Access-Control-* headers (setting them in both places breaks browsers).
"""

import datetime
import decimal
import json
import os

import boto3
import psycopg
from psycopg.rows import dict_row

PARAM_NAME = os.environ["DATABASE_URL_PARAM"]  # e.g. /mediashelf/prod/database-url
# Public base address for cover images, e.g. https://<bucket>.s3.us-east-2.amazonaws.com/
# Kept in config so a CDN can be put in front later without touching the data.
COVERS_BASE_URL = os.environ.get("COVERS_BASE_URL", "").rstrip("/") + "/"

_ssm = boto3.client("ssm")
_dsn = None
_conn = None


def _get_dsn():
    global _dsn
    if _dsn is None:
        resp = _ssm.get_parameter(Name=PARAM_NAME, WithDecryption=True)
        _dsn = resp["Parameter"]["Value"]
    return _dsn


def _get_conn():
    """Reuse one connection per container; reconnect if it has gone away."""
    global _conn
    if _conn is None or _conn.closed:
        _conn = psycopg.connect(
            _get_dsn(),
            autocommit=True,          # read-only queries; no transactions to manage
            row_factory=dict_row,
            prepare_threshold=None,   # Neon's pooled endpoint: avoid server-side prepared statements
            connect_timeout=5,
        )
    return _conn


QUERIES = {
    "items": "SELECT * FROM api.items ORDER BY last_finished_on DESC NULLS LAST, title",
    "shelves": "SELECT * FROM api.shelves ORDER BY sort_order, name",
    "media_types": "SELECT * FROM api.media_types ORDER BY label",
    "statuses": "SELECT * FROM api.statuses",
}


def _fetch_all():
    conn = _get_conn()
    with conn.cursor() as cur:
        out = {}
        for key, sql in QUERIES.items():
            cur.execute(sql)
            out[key] = cur.fetchall()
    # Turn each stored S3 key (covers/42.jpg) into a full image address. Some
    # sources (TMDB) are linked rather than copied, so their key is already a URL.
    for item in out["items"]:
        key = item.pop("cover_key", None)
        if key and key.startswith("https://"):
            item["cover_url"] = key
        elif key and COVERS_BASE_URL != "/":
            item["cover_url"] = COVERS_BASE_URL + key
        else:
            item["cover_url"] = None
    return out


def _json_default(value):
    if isinstance(value, decimal.Decimal):
        return float(value)                     # ratings: 3.5, not "3.5"
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    raise TypeError(f"Not JSON serializable: {type(value).__name__}")


def _response(status, body, cache_seconds=0):
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if cache_seconds:
        headers["Cache-Control"] = f"public, max-age={cache_seconds}"
    else:
        headers["Cache-Control"] = "no-store"
    return {
        "statusCode": status,
        "headers": headers,
        "body": json.dumps(body, default=_json_default, ensure_ascii=False),
    }


def lambda_handler(event, context):
    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    path = event.get("rawPath", "/")

    if method != "GET":
        return _response(405, {"error": "method not allowed"})
    if path not in ("/", ""):
        return _response(404, {"error": "not found"})

    global _conn
    try:
        data = _fetch_all()
    except psycopg.OperationalError:
        # Stale connection (e.g. Neon compute scaled to zero): retry once.
        _conn = None
        try:
            data = _fetch_all()
        except Exception as exc:
            print(f"database error after retry: {type(exc).__name__}: {exc}")
            return _response(503, {"error": "database unavailable"})
    except Exception as exc:
        print(f"unexpected error: {type(exc).__name__}: {exc}")
        return _response(500, {"error": "internal error"})

    # Browsers may reuse the response for 5 minutes.
    return _response(200, data, cache_seconds=300)
