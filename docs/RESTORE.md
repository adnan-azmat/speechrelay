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
  reconciled after any restore (below); recovering the key store and the
  usage journals themselves is the last section.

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

## The key store and the usage journals (#45)

Neither is in Neon, and neither has a backup: the owner decided on 2026-09-30
to add none until launch (#93) and to recover from what the database and the
uploaded journals already hold (`DECISIONS.md`, 2026-09-30). Everything in
this section is **read from the code and the account's settings on
2026-09-30; none of it has been run.**

### What exists

- **The key store** is the Azure Table `apikeys` in `speechrelayartifacts`
  (Standard_LRS, `centralindia`). Table storage has no soft delete, versioning
  or point-in-time restore, so a deleted table or an overwritten row is gone.
  The table and the worker identity's Storage Table Data Contributor role on
  it are resources of `deploy/azure/main.bicep`
  (`modules/storage-table-contributor.bicep`); control reaches it with the
  connection string in `KEYSTORE_TABLE_ENDPOINT`.
- **The usage journals** are the container `usage` in the same account, one
  blob per shipped spool file (`<prefix>/<date>/<file>`), JSON lines with
  `key_id`, `session_id` and the session's **cumulative**
  `cumulative_audio_seconds` (`dicon_serve/service/usage.py`); 115 blobs from
  2026-09-24 on 2026-09-30. The account has blob versioning on and blob soft
  delete for 7 days, and no lifecycle rule touches `usage`, so a journal blob
  that is overwritten or deleted survives as a previous version. Container
  soft delete is **off**: a deleted `usage` container is gone.
- **What the database already holds** for every key: `api_keys` (key id,
  label, project, salt and digest, created and revoked times),
  `key_projections` (surface and fence state, #217) and, for playground keys,
  `playground_grants` (quota, expiry and `settled_audio_seconds`) with the
  per-identity total in `playground_ledger`.

### Why the database is enough today

- **Every key that matters is short-lived.** While the API is closed (#190)
  the only keys issued are playground grants, whose tokens expire
  `PLAYGROUND_TOKEN_TTL_SECONDS` after issue (600 s unless set). The fleet's
  own credential is in Key Vault, not in the table.
- **Allowance survives the store.** The worker writes each key's
  `consumed_audio_seconds` to its record every 60 s of a session by default
  (`DICON_QUOTA_WRITEBACK_SECONDS`); control copies it into
  `playground_grants.settled_audio_seconds` whenever it reconciles that
  identity (every issuance), and a record that disappears never lowers a
  settled value (`settleGrant` in `src/lib/playground-ledger.ts`). A lost
  table loses only the consumption of grants not yet reconciled: at most the
  last grants of the identities that used the playground since their last
  issuance.
- **Nothing reads the journals in production.** They are the record a future
  API bill would be built from (`service/usage_lago.py` is an exporter that is
  not deployed); billing is not live (#28, #71). Losing them loses the audit
  trail, not an allowance or an invoice.

### Incident: the key table is lost or corrupted (not run)

What users see (read from the code): the worker treats a missing table like
an unknown key and refuses every playground token (`keystore.py` `_get`
returns nothing on 404), control's issuance fails closed on `createOnce`, and
history keeps working (it reads the database and Blob, not the table).

1. **Recreate the empty table** by redeploying the template with the last
   deployment's parameters (the image-rollback procedure in
   `OPERATING_WINDOW.md`: `what-if` first, capacity and
   `ingressInstanceCount` 0). The template declares the table and the
   worker's role on it, so this restores both and changes nothing else.
   Standing authorization covers worker-tier deploys at ingress 0 only; if
   `what-if` shows any change beyond recreating the table (and the `usage`
   container, if it went too) and their role assignments, stop and ask the
   owner.
2. **Do not rebuild records from the database.** `api_keys` holds each key's
   salt and digest, so writing them back is possible, but it would republish
   credentials outside #217's fence (`createOnce` only from `prepared`) with
   their consumption reset to 0. Every failure in the fence resolves to
   revocation, and restoring access optimistically is what ROADMAP #44/#45
   rules out.
3. **Playground keys need nothing.** They expire within the token lifetime;
   a user's next session issues a new grant into the new table. Until the
   table exists, issuance fails and the playground says the session was not
   started.
4. **Any live API key** (none while issuance is closed) is `active` in the
   database with no credential: `checkDatabaseKeys` lists it as `missing`
   (`absent`). Revoke it through the fence (`requestRevocation`, then
   `completeRevocations`, which writes a revocation row) so the dashboard
   stops showing it as usable, and have its owner issue a new one. That is a
   production database and store write and needs the owner's authorization in
   `DECISIONS.md`, as #217's revocations did.
5. **Unsettled consumption** can be recovered from the journals: for each
   grant, take the maximum `cumulative_audio_seconds` per `session_id` over
   the journal lines with its `key_id`, sum per key, and raise
   `settled_audio_seconds` where the journals show more. Journals reach Blob every 5 minutes and at worker shutdown
   (#275); a line still in a worker's spool ships on the next run. Writing the
   grants is a production database write and needs the owner's authorization;
   while the playground is free, not doing it only returns a few minutes of
   allowance to those users.
6. Then check: one playground session through history with the `live-checks`
   skill, and `checkDatabaseKeys` complete with `drift` 0. Its `missing` list
   is then every key the database still calls `active` that was issued before
   the loss, expired playground keys included, because their store rows went
   with the table. Revoking those through the fence in one authorized batch
   (as session 18 did for nine stale keys, #217) empties it; leaving them is
   safe, since the worker refuses a key it cannot find.

### Incident: usage journals are lost (not run)

1. **A deleted or overwritten blob**: list its versions
   (`az storage blob list -c usage --include v --prefix <name> --auth-mode key`)
   and copy the newest previous version over it; a soft-deleted blob comes
   back with `az storage blob undelete` within 7 days.
2. **The container was deleted**: the shipped journals are gone. The
   template declares the container and the worker's write role on it
   (`modules/storage-blob-writer.bicep`), so the same redeploy as table step 1
   recreates both. A failed upload leaves its spool file on the VM
   (`usage_ship.py`), so files not yet shipped go up on the next 5-minute run
   or at shutdown, as long as the VM still exists. Allowance is unaffected
   (above).
3. **The region's storage is lost** (LRS): the table and the journals go
   together, with the models and stored content ("Region outage" in
   `RUNBOOKS.md`). The database still has every key's metadata and every
   settled allowance; follow the table steps once storage is back or a new
   account is authorized.
