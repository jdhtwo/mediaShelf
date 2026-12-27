#!/usr/bin/env bash
# Create the read-only API login (mediashelf_api) on one Neon branch, then
# apply db/api.sql. Follows Neon's recommended order for custom roles:
# create NOLOGIN -> grant -> reset the password through Neon -> enable LOGIN.
#
# Usage:  db/create_api_role.sh <branch>        e.g.  db/create_api_role.sh dev
#
# Needs: the Neon CLI (signed in, run inside this repo so .neon names the
# project) and psql. Safe to re-run: it re-applies api.sql but only sets the
# password the first time. The password is never printed or saved here; Neon keeps
# it, and `neon connection-string <branch> --role-name mediashelf_api` gives
# it back when it's time to store it in AWS Parameter Store.
#
# Each branch has its own roles. A branch created later from one that already
# has mediashelf_api inherits it (with the same password).

set -euo pipefail
branch="${1:?usage: $0 <branch>}"
cd "$(dirname "$0")/.."

# The database's owner/admin login. Named explicitly: once mediashelf_api
# exists, Neon can no longer guess a default role.
admin_role="${ADMIN_ROLE:-mediashelf_owner}"
admin_url="$(neon connection-string "$branch" --role-name "$admin_role" 2>/dev/null | tail -1)"
case "$admin_url" in postgres*) ;; *) echo "Could not get a connection string for role '$admin_role' on branch '$branch'." >&2; exit 1 ;; esac

psql_admin() { psql "$admin_url" -X -q -v ON_ERROR_STOP=1 "$@"; }

if [ "$(psql_admin -At -c "SELECT count(*) FROM pg_roles WHERE rolname = 'mediashelf_api'")" = "0" ]; then
  # Throwaway password: replaced by Neon's reset below, never used.
  tmp_pw="$(openssl rand -hex 24)"
  psql_admin -v pw="$tmp_pw" <<'SQL'
CREATE ROLE mediashelf_api NOLOGIN PASSWORD :'pw';
SQL
  echo "Created role mediashelf_api (NOLOGIN) on $branch."
else
  echo "Role mediashelf_api already exists on $branch."
fi

# Belt and braces: every session of this login is read-only and short-lived.
psql_admin <<'SQL'
ALTER ROLE mediashelf_api SET default_transaction_read_only = on;
ALTER ROLE mediashelf_api SET statement_timeout = '5s';
ALTER ROLE mediashelf_api CONNECTION LIMIT 20;
SQL

psql_admin -f db/api.sql
echo "Applied db/api.sql on $branch."

# First run only: let Neon set (and remember) the real password, then enable
# login. Re-runs skip this so a deployed API's password keeps working.
if [ "$(psql_admin -At -c "SELECT rolcanlogin FROM pg_roles WHERE rolname = 'mediashelf_api'")" = "f" ]; then
  neon roles reset-password mediashelf_api --branch "$branch" >/dev/null
  psql_admin -c "ALTER ROLE mediashelf_api LOGIN;"
  echo "mediashelf_api can now log in on $branch (read-only, api views only)."
else
  echo "mediashelf_api already had login on $branch; password left unchanged."
fi
