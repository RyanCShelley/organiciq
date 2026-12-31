# Organic IQ — deploy checklist (Railway + Vercel)

Use with [README → Deploy](../README.md#deploy-railway--vercel) and [`.env.example`](../.env.example) Production section.

## Services

| Name | Platform | Root / image | Start command | Public? |
|------|----------|--------------|---------------|---------|
| Postgres | Railway plugin | — | — | private |
| api | Railway | `apps/api` Dockerfile | `scripts/start-api.sh` | yes |
| worker | Railway | same Dockerfile | `scripts/start-worker.sh` | no |
| web | Vercel | Root Directory `apps/web-v2` | Next build | yes |

## Env matrix

| Variable | Vercel web | Railway api | Railway worker |
|----------|:----------:|:-----------:|:--------------:|
| `AUTH_SECRET` | required (shared) | required (shared) | required (shared) |
| `AUTH_GOOGLE_ID` / `AUTH_GOOGLE_SECRET` | required | — | — |
| `AUTH_URL` / `NEXTAUTH_URL` | `https://<vercel-host>` | — | — |
| `AUTH_TRUST_HOST` | `true` | — | — |
| `API_URL` / `NEXT_PUBLIC_API_URL` | `https://<api-host>` | — | — |
| `SMA_GOOGLE_HOSTED_DOMAIN` | `smamarketing.com` | `smamarketing.com` | `smamarketing.com` |
| `DATABASE_URL` | — | from Postgres | from Postgres |
| `INTEGRATION_TOKEN_KEY` | — | required (shared) | required (shared) |
| `SMA_ADMIN_EMAILS` | — | required | required |
| `ALLOWED_ORIGINS` | — | `https://<vercel-host>` | optional |
| `WEB_APP_URL` | — | `https://<vercel-host>` | optional |
| `GOOGLE_DATA_OAUTH_*` | — | required | optional |
| `GOOGLE_DATA_OAUTH_REDIRECT_URI` | — | `https://<api-host>/oauth/google/callback` | — |
| `SE_RANKING_API_KEY` | — | required for SE syncs | required for SE syncs |
| `DATAFORSEO_LOGIN` / `DATAFORSEO_PASSWORD` | — | required for keyword pricing, competitor reads and SERP features | same (whichever service runs jobs) |
| `DECISION_ENGINE_ENABLED` | — | `true` | optional |
| `WORKER_POLL_INTERVAL_SECONDS` | — | — | `2` (default) |
| `DAILY_SYNC_ENABLED` | — | `true` | `true` |
| `DAILY_SYNC_HOUR_UTC` | — | `11` (~7am ET) | same |
| `DAILY_SYNC_LOOKBACK_DAYS` | — | `3` | same |

## Google Console

| Client | Origin | Redirect |
|--------|--------|----------|
| Login (Auth.js) | `https://<vercel-host>` | `https://<vercel-host>/api/auth/callback/google` |
| Data (GSC/GA4) | — | `https://<api-host>/oauth/google/callback` |

## After first API deploy

Check both endpoints on the API deployment before seeding.

```bash
curl -fsS "https://<api-host>/health"
curl -fsS "https://<api-host>/ready"
```

```bash
# Railway one-off / shell on api service — once only
python -m app.seed
```

## Migration readiness and rollout

`/health` checks API liveness. It returns HTTP 200 with `"migrations":"failed"` and `"status":"degraded"` when Alembic fails. `/ready` returns HTTP 200 with `{"status":"ready","migrations":"ok"}` after `alembic upgrade head` succeeds and the launcher records success for the current boot. It returns HTTP 503 with `"migrations":"failed"` or `"migrations":"unknown"` otherwise. Use the API startup logs to diagnose a failure.

1. Record the currently deployed image and database revision. Take a recoverable backup and rehearse the restore and candidate migrations on an isolated copy. Verify whether the current API and worker can run against the migrated schema before rolling out the release.
2. Keep the existing Railway check in place while introducing the new endpoint. Verify the candidate on a separate environment with a successful `/ready` probe and a read-only authenticated request. In that environment, verify that a failed migration gives `/health` HTTP 200 and `/ready` HTTP 503 and skips the embedded worker.
3. Verify the candidate deployment directly before promoting it. A successful `/health` response alone leaves migration status unchecked. Treat a `/ready` response of 503 as a stop condition and inspect the logs and database revision.
4. After the endpoint is deployed and verified, switch the API service’s Railway deployment healthcheck path to `/ready` as a separate configuration change. On the next deployment, confirm Railway accepts the new instance only when `/ready` succeeds. Separate worker services have their own deployment lifecycle. Keep them on a schema-compatible image until the candidate migration succeeds.

A failed migration stops the embedded worker, including syncs and the health digest. Before promotion, configure an independent external alert for a timeout or non-200 response on `/ready`. Exercise it against the isolated failure case and confirm the owner receives it. The existing liveness probe and digest cannot provide this alert.

### Owner workspace pilot

Keep the release off until approved. Apply the additive migration on an isolated database first. Existing client records and Ads scheduling stay in place. No worker should use production credentials in a rehearsal.

1. Verify the intended owner's active administrator account. Set `WORKSPACE_OWNER_ID` to that single database user UUID only after approval. Blank denies access. Test a second administrator, a staff member, a client and an anonymous visitor against the page and every API operation. None can open a folder or see the selector.
2. Keep `WORKSPACE_MULTIPLE_CLIENTS=false` until the three-client isolation test passes. Use isolated fixtures for two clients in one group and one outside it. Check direct API reads, switched tabs, late responses, drafts, stored turns, source values and caches. Require zero disclosure. Close owner access before rolling back to a build that does not honor hidden folders. With the switch off only the first client can be activated, even after hiding it. Hidden clients retain their history approval guard. Use Hide this client to revoke access to a folder and retain its history. Changing the switch alone does not hide previously activated clients. Clear the owner setting to close the workspace.
3. In `/workspace`, activate an existing client once. Confirm the primary Search Console listing against Google's own site totals and verify the GA4 property timezone. Use the same 28 closed dates in chat and report. Treat Ahrefs comparisons only as references. Missing data stays unverified. A confirmed mapping cannot substitute for complete evidence.
4. Check the exact effective event names and the displayed GA4 history dates before **any** approved change. Previewing must leave the definitions, jobs and history unchanged. One approved history job can run at a time. Recheck scope and dates before retry. Once successful, independently reconcile visits with a lead and the rate in GA4 before confirming. Validate paid visits, repeat submissions, exclusions and late data. Raw events are diagnostic only. Ecommerce and mixed lead totals require distinct order evidence and stay unverified. Keep the existing paid Ads screen, scheduled and general pulls.
5. Check the active `ASK_MONTHLY_CAP_USD` per client. The workspace tracks its own spend in UTC months. Standard report, checks, profile and crawl lookups are deterministic. A configured model may classify other wording into an allowed view. No write or send tools are available. Uncertain usage holds the reservation for reconciliation. Include earlier Ask costs in the total and count workspace usage toward the existing model safety cap. Test the cap and all-client total with stubbed requests.
6. Before promotion, quantify the effect of paid precedence on dashboard comparisons. Existing native service attribution stays on its prior version. Never combine historic classifications silently. Do not change live definitions, remeasure history or deploy without separate approval.

### Rollback

If the candidate fails readiness, keep traffic on the last working API where possible. Check the database revision and migration logs before retrying or reverting. A rollback of the API image leaves the database at its current revision. Use the previous image only when it is compatible with the resulting schema and can start against that revision. Check the API and worker separately.

If the previous image predates `/ready`, restore Railway’s deployment healthcheck to `/health` for that image and verify the migration state and a read-only API request before sending traffic to it. If an image rollback is incompatible, use a reviewed forward fix or rehearse recovery to a new database from the backup. Before switching databases, coordinate write downtime, validate the restored data and account for writes since the backup.

### Backup restore rehearsal

1. Prepare a fresh database on a disposable Postgres instance isolated from production. Use compatible Postgres client tools and the same database major version and extensions as the source. Use a rehearsal-only role that has access solely to the restore destination. Keep all workers disabled and omit external provider credentials.
2. From an authorized backup environment, use a read-only source connection to create a custom-format dump. Set `SOURCE_PG_URL` to a libpq DSN for the approved source and `RESTORE_PG_URL` to a libpq DSN for the empty rehearsal database. Supply credentials through the approved secret mechanism. Verify the restore destination’s host and database before running the restore. Store the dump only in approved private storage.

   ```bash
   umask 077
   : "${SOURCE_PG_URL:?Set the approved backup source}"
   : "${RESTORE_PG_URL:?Set the isolated restore destination}"
   : "${BACKUP_FILE:?Set a new file in approved private storage}"
   pg_dump --dbname="$SOURCE_PG_URL" --format=custom --file="$BACKUP_FILE"
   pg_restore --list "$BACKUP_FILE"
   pg_restore --dbname="$RESTORE_PG_URL" --exit-on-error --single-transaction \
     --no-owner --no-privileges "$BACKUP_FILE"
   psql "$RESTORE_PG_URL" -v ON_ERROR_STOP=1 \
     -c 'SELECT version_num FROM alembic_version;' \
     -c 'SELECT count(*) FROM clients;'
   ```

3. Check the restored Alembic revision and representative row counts against the backup’s expected contents. Point the candidate API’s `DATABASE_URL` at the copy and start it through `scripts/start-api.sh` with `EMBEDDED_WORKER=false`. Verify that the restored database upgrades to the candidate’s Alembic head, `/ready` returns HTTP 200, and a read-only request returns expected data. Record the backup timestamp, restored revision, time to recover and validation results.
4. Remove the rehearsal service and database once validated. Handle the dump under the approved backup retention policy.

## Smoke test

- [ ] Vercel login with `@smamarketing.com`
- [ ] Client switcher shows SMA Marketing (after seed)
- [ ] Dashboard / Decision Engine load without hard errors
- [ ] GSC or GA4 OAuth connect completes and returns to web
- [ ] Short sync job moves to completed/partial; Data Health updates
- [ ] Annotations page and baseline preview reachable


---

# Organic IQ v2: deploy additions

v2 is a second web app (`apps/web-v2`) on the **same API and Postgres** as the live tool. The API only gets
additive migrations, so the live tool keeps working while both run. Nothing below replaces the section above;
it adds to it.

## Services

| Name | Platform | Root / image | Start command | Public? |
|------|----------|--------------|---------------|---------|
| web-v2 | Vercel (a **new** project) | Root Directory `apps/web-v2` | Next build | yes |
| api, worker, Postgres | Railway | unchanged | unchanged | unchanged |

Create the Vercel project from the same GitHub repo, set the Root Directory to `apps/web-v2`, and leave the
framework preset on Next.js.

## Vercel env (web-v2)

| Variable | Value |
|----------|-------|
| `AUTH_SECRET` | same value as the API's |
| `AUTH_GOOGLE_ID` / `AUTH_GOOGLE_SECRET` | the login OAuth client |
| `AUTH_URL` / `NEXTAUTH_URL` | `https://<v2-vercel-host>` |
| `AUTH_TRUST_HOST` | `true` |
| `API_URL` | `https://<api-host>`: must start with `https://` (v2 only reads this; `NEXT_PUBLIC_API_URL` is for local development) |
| `INTERNAL_API_SECRET` | same value as the API's (v2 refuses to sign anyone in without it) |
| `SMA_GOOGLE_HOSTED_DOMAIN` | `smamarketing.com` |

## Railway env: new for v2

Set on **api** and **worker** unless noted. The worker is what runs the scheduled jobs, so it needs the keys too.

| Variable | api | worker | What it does |
|----------|:---:|:------:|--------------|
| `ALLOWED_ORIGINS` | add `https://<v2-vercel-host>` (comma separated, keep the old one) | — | lets v2's browser calls through |
| `WEB_V2_APP_URL` | `https://<v2-vercel-host>` | — | where Google connect returns to |
| `BING_WEBMASTER_API_KEY` | yes | yes | Bing status on Connections, weekly Bing pull |
| `OPENAI_API_KEY` | yes | yes | LLM visibility: ChatGPT |
| `PERPLEXITY_API_KEY` | yes | yes | LLM visibility: Perplexity |
| `GEMINI_API_KEY` | yes | yes | LLM visibility: Gemini (needs prepaid credit in AI Studio) |
| `ANTHROPIC_API_KEY` | yes | yes | LLM visibility: Claude, and finding other brands in answers |
| `TEAMWORK_SITE` / `TEAMWORK_API_TOKEN` | yes | — | Send to Teamwork, and listing projects and tasklists |

A platform with no key is skipped, not failed. A key typed with a missing `=` is silently ignored, so check the
**Variables** list shows each name with a value.

## Migrations

`scripts/start-api.sh` runs Alembic on each API start. v2 adds **0070 to 0082** on top of the live chain
(baseline `0069_ga4_native_channels`). They only add tables and columns; a test
(`tests/test_migrations_additive_only.py`) refuses anything else. Run them against a **copy of the production
database first**, and confirm `/ready` answers `{"status":"ready","migrations":"ok"}` after.

## Sign-in domain

Production uses `SMA_GOOGLE_HOSTED_DOMAIN=smamarketing.com` on the API, the worker and web-v2. The code's own default is also
`smamarketing.com` only, so **a staff account still on `.net` is refused**. Check every person who signs in has a `.com`
account, and that `SMA_ADMIN_EMAILS` lists `.com` addresses.

One deliberate exception: `IDENTITY_DOMAINS` still lists both domains. It is not about signing in. It matches a person
between systems (Teamwork still holds 7 of 8 people on `.net`), so removing `.net` there would leave their tasks
unassigned. Drop it once Teamwork is moved.

## Google Console

| Client | Add |
|--------|-----|
| Login (Auth.js) | origin `https://<v2-vercel-host>`, redirect `https://<v2-vercel-host>/api/auth/callback/google` |
| Data (GSC/GA4) | nothing: its redirect goes to the API, which does not move |

## What starts running once the worker has the keys

- Daily: Search Console, GA4 and SE Ranking syncs (as before).
- Weekly: the site crawl, and the Bing pull for any client with a Bing site saved.
- Every 28 days: an LLM visibility run for each worked client with paired prompts.

**An LLM run asks every prompt of every platform that has a key** (about $0.08 for 30 prompts on four
platforms). Check the keys before the first scheduled day.

## v2 smoke test

- [ ] Sign in at the v2 address with `@smamarketing.com`; the client switcher lists the clients
- [ ] Monthly review loads, with the "Data through" line under the header
- [ ] Settings → Connections: Google, Search Console, Bing and Teamwork show their state
- [ ] Decision engine: a candidate list loads; diagnose one page; the growth action builds
- [ ] Confirm a growth action and send it to Teamwork; the task appears in the client's tasklist
- [ ] LLM visibility: Setup shows each platform as ready; Run now queues a job and the worker picks it up
- [ ] The live tool still loads for a client (nothing in v2 should have changed it)


---

# Resetting a client (fresh start in v2)

`python -m app.reset_client_data` clears one client's synced data and set-up data and keeps who they are and how they
connect. It is **not reversible**: take a Postgres backup first. It changes what the live tool shows for that client too,
because the database is shared.

| Cleared | Kept |
|---------|------|
| Search Console, GA4, SE Ranking, crawl, Bing and SERP facts, staging tables, sync jobs and watermarks | the client record (name, domain, tier, business model, competitors) |
| baselines and goals, conversions, completion patterns, feeds | people with access, Google and other integrations |
| watchlist, monthly focus, AI visibility prompts, settings and runs | the Bing site and Teamwork tasklist |
| Decision Engine tasks, actions, records, thresholds, overrides, excluded pages, page stages, keyword targets, topics, decisions, old watch targets | annotations (links to deleted decisions and topics are cleared), Copilot conversations |

```bash
# 1. See what would go, for every client. Deletes nothing.
python -m app.reset_client_data --all

# 2. One client: dry run, then delete (type the exact client name)
python -m app.reset_client_data --client-slug <slug>
python -m app.reset_client_data --client-slug <slug> --apply --confirm "<exact client name>"

# 3. Pull the data again: one job per connected source with long windows
python -m app.reset_client_data --client-slug <slug> --backfill
```

`--apply` takes one client at a time. A table that holds client data and is not in the tool's lists stops the run, so
a table added later gets decided, not guessed. The backfill asks Search Console for 13 months and GA4 for 26, then
the site crawl and the Bing pull; the worker runs them, and the crawl takes the longest.


---

# Admin (v2): add and remove clients

An **Admin** link appears in the v2 header for SMA admins. It lists every client with what is set up (Google and Bing
connected, watchlist, baseline, team) and how current its data is, with **Add a client**, **Settings**, **Open** and **Delete**.

- **Add** uses the Add client screen (`POST /clients`, admin only).
- **Delete** shows what will be removed (synced rows, set-up rows, connections, team access, annotations), then needs the
  client's exact name typed in. It removes the client from the live tool too, because the database is shared, and it cannot be
  undone: back up first. The delete uses the same table lists as the reset command, so it stops on any client table it has not
  been told about instead of leaving rows behind. (The old hand-kept list had fallen behind, so deleting a client that had a
  watchlist or a task would have failed.)
- Both routes are admin only: `GET /v2/admin/clients`, `GET /v2/admin/clients/{id}/delete-preview`, `DELETE /v2/admin/clients/{id}`.
