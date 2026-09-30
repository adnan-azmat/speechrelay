# Restoring the control-plane database

The control plane's Postgres (accounts, projects, `api_keys`, playground grants
and ledger, stored-session index) is the Neon project `speechrelay`, Postgres
17, branch `main`, reached through its pooled endpoint. A second Neon project,
`SpeechRelay` (Postgres 18, branch `production`), exists in the same
organization and is **not** what `speechrelay-app` uses; match the endpoint in
`DATABASE_URL` before acting on either.

Everything below marked **drilled** was run on 2026-09-30 (#45, session 25)
against a throwaway branch, under the owner's 2026-09-28 grant; evidence is in
the workspace under `docs/planning/2026-09-30/restore-45/`. Steps marked **not
run** are the plan for a real incident and have never been exercised.

## What can be restored

- **Point-in-time history is 6 hours** (`history_retention_seconds` 21600 on
  the free plan). A fault noticed later than that cannot be undone from Neon.
  There is no other backup of this database.
- The key store (Azure Table `apikeys`) and stored content (Blob) are not in
  Neon and are not restored with it. The database and the key store must be
  reconciled after any restore (below).

## Drill: restore a copy and check it (drilled)

Needs a Neon API key in `~/.config/speechrelay/neon` (mode 600, never
printed). The API wants the organization id: `GET /users/me/organizations`,
then `GET /projects?org_id=…`.

1. **Identify production.** `vercel env pull --environment production` into a
   mode-600 scratch file; take the endpoint id from `DATABASE_URL`'s host
   (drop `-pooler`) and find the project whose `GET /projects/{id}/endpoints`
   lists it.
2. **Create the branch at a past time.** `POST /projects/{id}/branches` with
   `{"branch": {"parent_id": <main>, "parent_timestamp": "<UTC>",
   "name": "restore-drill-45"}, "endpoints": [{"type": "read_write"}]}`.
   Measured: the call returned in 1.9 s and its four operations
   (`create_branch`, `timeline_update_protected_config`, `start_compute`,
   `epc_sync`) finished 3.9 s after the request; the first query answered in
   0.2 s.
3. **Connect read-only.** `GET /projects/{id}/connection_uri?branch_id=…&
   database_name=neondb&role_name=…&pooled=false` into a mode-600 file, and
   append `options=-c%20default_transaction_read_only%3Don`. Prove it: a
   `CREATE TABLE` must fail with SQLSTATE `25006`.
4. **Check the copy** (`checks.mjs` in the evidence folder): migration count
   equals `drizzle/meta/_journal.json` entries and the last applied `created_at`
   equals the journal's last `when`; row counts per table; `api_keys`,
   `playground_grants` and `key_projections` agree. Drill result: 17 of 17
   (`0016_key_projections`), 114 in each of the three.
5. **Compare with the key store** (`scan.mts`, run from `speechrelay-control`
   with `pnpm exec tsx`): `checkDatabaseKeys` makes one bounded read-only
   listing through `scanKeyInventory` and reports keys active in the database
   with no credential in the store (`missing`) and keys revoked in the
   database still live in the store (`drift`); the recorded pages are replayed
   to `attributeInventory` for the other direction. Drill result: coverage
   complete in 0.8 s over two pages, missing 0, drift 0. The replay in the
   drill served page 1 repeatedly (fixed and tested offline afterwards), so
   only the first 100 store records were attributed: all known to the
   restored database.
6. **Delete the branch** (`DELETE /projects/{id}/branches/{branch}`), then
   confirm `GET` of it answers 404 and the project lists only `main`.
   Measured: 404 after 10.7 s. Delete the scratch files holding URLs.

Restore point to a checked, read-only copy: about 5 seconds of Neon time; the
whole drill, branch lifetime included, took 2.5 minutes.

## Incident: production data was lost or corrupted (not run)

1. **Stop writes that make it worse.** If a deployment is writing bad data,
   roll control back with `vercel promote <good deployment>` — never to a
   deployment older than `dpl_3HhindANFQeUCRv3sYwobXkPBsQd` (#217's fence).
2. **Pick the restore time** from logs or the first bad write, inside the
   6-hour window, and drill that exact time on a throwaway branch first
   (steps 2–5 above) so the copy is known good before production changes.
3. **Restore.** Neon's instant restore (console: the branch → Backup &
   Restore → Restore from history) overwrites all of `main` with its state at
   that time and keeps the state before the restore as a root branch named
   `main_old_<timestamp>`; open connections drop briefly and `DATABASE_URL`
   does not change (Neon documentation, `docs/guides/branch-restore`, read
   2026-09-30). This writes production and needs the owner's authorization,
   recorded in `DECISIONS.md`.
4. **Reconcile the key store before issuing again** (ROADMAP #44/#45: revoke
   inconsistent credentials rather than restoring access optimistically):
   - keys issued after the restore time are credentials in the store with no
     row in the database (`unmanaged` or `project_orphan` in the inventory):
     revoke them through the fence;
   - keys revoked after the restore time are revoked in the store but
     `active` in the database; `checkDatabaseKeys` does not report this (the
     store refuses them, which is the safe side), so list them from the
     inventory and mark them revoked in the database;
   - everything written after the restore time is gone from the database:
     `playground_ledger` usage (accounts regain that allowance),
     `stored_sessions` rows (sync-on-view lists them again from Blob) and
     `content_deletions` intents (a deletion asked for after the restore
     time may have to be asked for again; check its blobs).
5. `/api/health` returns 200 only when the database's migration level matches
   the deployed journal; check it after the restore.
