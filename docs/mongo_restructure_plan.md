# MongoDB Restructure Plan v2

Date: 2026-11-16. All times IST. Supersedes v1 (static analysis, 2026-11-15). Counts are exact from the inventory; re-run it before every group (R13).
Sources: `docs/mongo_prod_inventory_2026-11-16.md` (prod, read-only), `docs/mongo_index_registry.md`, `backend/db.py`.

**Status: no data has been moved.** No data move happens without the owner's go-ahead per group. Groups B and C are each approved as a group. Each group D item is approved on its own (section 10).

## 0. Summary

- Prod: 17 databases, 5,029 MB of data, 6.8 GiB on disk. email_automation alone has 1,073,816 docs.
- Seven retired databases are already absent on prod (internal_db, gmail_archive, prompt_management, cpx_db, cint_db, leads, ai_enrichment).
- Large live data stays put: panel (3.76M docs), survey_allocation (5.54M), traffic url_parameters (793k), cint_surveys (94,793), torpedo_gmail.email_metadata (392,803).

## 1. Status

### 1.1 A. DONE (2026-11-16)

| Item | Result |
|---|---|
| Single Mongo factory `backend/db.py` | crm(), finance(), mail(), outreach(), panel(), settings(), legacy(), cint(), cpx(), traffic(), by_name() |
| Per-call Mongo clients | Removed |
| Index registry `backend/indexes.py` | 423 entries, 11 databases |
| Missing indexes | 32 built on prod (list: `/root/backups/index_built_20261116.json` on the VM) |
| Finance, traffic, sales-dashboard tasks | Routed to the databases their collections live in |
| Bedrock, Qwen, OpenAI paths | Removed |

## 2. Target topology (corrected to prod)

### 2.1 Surviving databases

| Database | Role | On prod now (colls, docs, MB) | Target change | Status |
|---|---|---|---|---|
| crm_db | CRM truth | 17, 123,387, 16.7 | Receives D1 to D4 and D9 users/relationships | Keep |
| finance_db | Money | 18, 18,960, 7.3 | No moves. Add `account_id` links (D2) | Keep |
| torpedo_gmail | Mail store | 17, 392,817, 3,185.9 | Receives mail derivatives (D6) | Keep |
| torpedo | Outreach, lead-gen | 18, 152,774, 27.1 | Receives leads_raw, leads_enriched (D1); suppression target (D5) | Keep |
| campaign_platform | Panel only | 35, 3,758,007, 446.9 | Non-panel empties leave (C); decision 13 | Keep |
| cint_research | Routing | 8, 102,968, 412.0 | No moves (holds cint_metrics, 8,099) | Keep |
| cpx_research | Routing | 2, 0, 0.0 | No moves. Empty; cpx data is in traffic_flow_db | Keep |
| traffic_flow_db | Routing | 13, 870,280, 374.7 | No moves | Keep |
| torpedo_settings | Config | 12, 73, 0.2 | Receives D9 | Keep |
| ai_governance | AI guard | 4 (table lists 3), 31,132, 2.9 | No moves. ladder_* stays (decision 12) | Keep |
| survey_allocation | Allocation | 4, 5,538,044, 338.7 | Not moved, not retired (D8) | Keep |

### 2.2 Other databases

| Database | Status | Decision |
|---|---|---|
| email_automation | Legacy, shrinking. 185 colls: 77 empty, 29 stale, 61 live, 18 unknown | Shrinks via B, C, D2 to D6, D9. Marketing (D7) stays |
| operations_db | mystery_shopping_audits, 36 docs (2026-11-10) | Decision 13 |
| marketing_db | websites, 3 docs (2026-10-26) | Decision 13 |
| surveyfieldwork | 13 colls, 0 docs. Not in owner topology | Decision 15 |
| linkedin_db | 3 colls, 0 docs | B4 re-points code; C archives the 3 colls |
| Absent on prod | internal_db, gmail_archive, prompt_management, cpx_db, cint_db, leads, ai_enrichment | B1 removes code references |

### 2.3 Corrections to v1 (checked against prod)

| v1 said | Prod fact | v2 handling |
|---|---|---|
| Marketing canonical in crm_db | No marketing collections in crm_db. Live copies are in email_automation | Stays in email_automation (D7) |
| torpedo_gmail.mail_pool canonical, about 142k mails | mail_pool absent. email_metadata: 392,803 docs, 3,185.7 MB | Canonical is torpedo_gmail.email_metadata. It does not move |
| survey_allocation retires to traffic_flow_db | surveys and survey_metrics written today | Keep the database (D8) |
| scheduler_config canonical | Absent | Canonical is torpedo_settings.app_settings and config |
| ladder_* and user_profiles to torpedo_settings | ladder_jobs (29,583), ladder_spend live in ai_governance. user_profiles absent | ladder stays in ai_governance |
| cint_metrics in torpedo_settings | cint_research.cint_metrics, 8,099 docs | Stays in cint_research |
| email_automation.rfqs merges into opportunities | rfqs 0 docs; rfq_candidates and crm_db.rfqs absent | Only rfq_decisions (43) and rfq_review_queue (2) move (D4) |
| 944 vendor_leads already copied to crm_db.vendor_leads | crm_db.vendor_leads absent. EA vendor_leads: 2,848 live | Move all 2,848 (D1) |
| contact_history, email_extractions, email_conversations, emails, gmail_archive.emails, activities, audit_log, email_audit_log, panel_vendors merges | Absent or 0 docs | Moot. Empty copies go to group C |
| users to crm_db.users | crm_db.users absent. EA users: 1 doc | Moves with auth (D3) |
| Duplicate check on accounts.domain_normalized | Field does not exist; writers use `domain` | Use `domain` (section 7) |
| Registry: cint_research has surveys, survey_metrics, respondents, allocation_log | Those 4 live in survey_allocation | Re-home the entries (B5) |
| "Ten live dbs" | 11 surviving, plus email_automation (shrinking), plus 3 undecided | Topology in 2.1 |

## 3. Standing rules (every group)

| Rule | Detail |
|---|---|
| Move, do not rename | A collection keeps its name when it changes db. Renames only for archive (C) |
| Route table | `db.py` gets `ROUTES = {"leads_raw": ("torpedo", "leads_raw"), ...}` and `coll(name)`, resolved through `by_name()`. Mode per group from env `DB_ROUTE_<GROUP>` = `old` (default), `dual`, `new`. Call sites change mechanically: `client["email_automation"]["x"]` becomes `coll("x")` |
| Provenance | Each copied doc gets `_mig: {src, batch, at}`. Business `source` field on every merge. `$unset` of `_mig` after cutover plus 30 days |
| _id policy | Moves keep `_id` exactly, type included. Merges get a fresh ObjectId plus `legacy_id` and `legacy_coll`. Never coerce string ids (R1) |
| Copy mechanics | Script, `bulk_write` of `ReplaceOne(upsert=True)` keyed by `_id`. Batches of 500, `sleep(0.2)`, one collection at a time, sorted by `_id`, resumable |
| Archive, never drop | `renameCollection` in the same db to `_archived_<name>_<YYYYMMDD>`. Dump first (section 8). Drop only after 30 days, off-VM copy, owner go-ahead |
| Deploy | By hand: pull, check venv imports, restart backend, sales worker and linkedin-beat together |
| Prod safety | `--apply` required. Print every resolved `(db, coll)` first. Never run tests or smoke against the VM |
| Plan drift | Re-run the inventory before every group. Stop and re-plan if a count moved more than 10% or a collection has a newer write (R13) |

## 4. Group B: code only, no data touched

Rollback for every B item: `git revert` of the deploy commit, deploy by hand.

| ID | Work | Modules and references | Check before |
|---|---|---|---|
| B1 | Remove references to absent databases (internal_db, gmail_archive, prompt_management, cpx_db, cint_db, ai_enrichment, and `leads` used as a db name) | Grep string literals. Known reader: routers/gmail.py:1755 reads gmail_archive and silently returns nothing. Default: delete it if no UI calls it, else point it at torpedo_gmail.email_metadata | Typo fixes for cpx_db and cint_db landed. CI grep fails on these names (R5) |
| B2 | Retire outreach v1 code | Writers from v1 list: routers/campaigns, routers/campaign_automation, automation/*, agents/campaign_autopilot, campaigns/*, leads/campaign_integration. Confirm `Depends(get_database)` is gone from outreach/router.py. Step 1: return 410 at each mount. Step 2 (7 days, no 410 hits in logs): delete | Routers may be mounted in main.py (grep include_router). UI check: grep frontend for `/campaigns` before step 1 |
| B3 | Retire the dormant v1 sales pipeline. Never re-point it | sales/outreach_pipeline.py. Its collection campaign_platform.leads (193 docs, 2026-04-13) goes to C row 19. Four live modules also read it via db_pools (sales/validation.py, sales/tasks.py, routers/sales_outreach.py, app/services/crm_service.py). Their change waits for decision 2 | UI check on sales pages |
| B4 | Re-point LinkedIn code to torpedo | linkedin_db (3 colls) and email_automation.linkedin_* (5 colls): all 0 docs. Target torpedo.linkedin_* (automation_jobs becomes torpedo.linkedin_automation_jobs). linkedin_automation/database.py, service.py | None (no data) |
| B5 | Fix the index registry (no data touched) | (a) Move entries for surveys, survey_metrics, respondents, allocation_log from cint_research to survey_allocation. (b) Re-attribute the conflict at survey_allocation_service.py:95 to survey_allocation.survey_metrics. (c) Keep billing_vendors indexes until C archives it. (d) Resolve the five conflicts in the registry | Must land before `AUTO_CREATE_INDEXES=true` |
| B6 | Env drift | Remove per-package `MONGO_DB_NAME` defaults (email_sync defaults to campaign_platform while services write torpedo_gmail; R2, R3) | Check prod env files for stale values. Startup log prints resolved `(db, coll)` |

## 5. Group C: small data, archive in place

Approval: owner go-ahead for the group. Each row also passes C0.

**C0 (per collection):** (1) its B item is deployed; (2) grep finds no writer; (3) inventory re-run shows newest write older than 60 days (or 0 docs) and nothing newer than the B deploy; (4) latest nightly backup has its OK marker (section 8).

**C1 (action):** `db.getSiblingDB("<db>").getCollection("<name>").renameCollection("_archived_<name>_<YYYYMMDD>")`

**C2 (rollback):** rename back. If a writer re-created the old name, stop and merge by hand. Never overwrite. Or `mongorestore --nsFrom/--nsTo` from the nightly dump.

### 5.1 Stale non-empty collections (last write before 2026-09-17), and rows 19 to 24
| # | db.collection | Docs | MB | Last write | Action |
|---|---|---:|---:|---|---|
| 1 | email_automation.ai_review_queue | 15 | 0.0 | 2026-08-02 | Archive (live queue: torpedo_gmail.ai_review_queue, 6) |
| 2 | email_automation.web_search_jobs_archive | 14 | 0.0 | 2026-06-16 | Archive |
| 3 | email_automation.auto_classifier_stats | 1 | 0.0 | 2026-01-19 | Archive |
| 4 | email_automation.company_enrichment_logs | 1 | 0.0 | 2026-01-26 | Archive |
| 5 | email_automation.enrichment_logs | 1,000 | 0.0 | 2026-01-26 | Archive |
| 6 | email_automation.crm_sync_logs | 200 | 0.0 | 2026-01-26 | Archive |
| 7 | email_automation.agent_execution_logs | 20 | 0.0 | 2026-01-26 | Archive |
| 8 | email_automation.scheduler_logs | 2,033 | 0.1 | 2026-05-02 | Archive |
| 9 | email_automation.search_cache_metrics | 1,357 | 0.1 | 2026-05-02 | Archive |
| 10 | email_automation.gemini_quota | 358 | 0.0 | 2026-04-28 | Archive |
| 11 | email_automation.openai_quota | 16 | 0.0 | 2026-04-30 | Archive |
| 12 | email_automation.openai_requests | 189 | 0.1 | 2026-04-30 | Archive |
| 13 | email_automation.potential_client_leads | 53 | 0.0 | 2026-02-20 | Archive |
| 14 | email_automation.reports | 2 | 0.0 | 2026-08-01 | Archive |
| 15 | email_automation.templates | 10 | 0.0 | 2026-02-13 | Archive (v1 target torpedo.templates does not exist) |
| 16 | email_automation.warm_outreach_queue | 1,210 | 0.2 | 2026-09-01 | Archive. C0 must confirm no send reader |
| 17 | email_automation.mail_followup_drafts | 6,296 | 2.3 | 2026-09-02 | Archive |
| 18 | Six cleanup logs: contact_identity 736, fabricated_domain 7, person_fallback 3,159, placeholder_accounts 4, rfq_backfill 668, websearch_accounts 1,368 | 5,942 | 0.6 | 2026-08-29 | Archive each (v1 said drop). email_recovery_log is absent |
| 19 | campaign_platform.leads | 193 | 0.1 | 2026-04-13 | Archive after B3 |
| 20 | campaign_platform.panelists_dedupe_backup | 2,974 | 0.3 | 2026-05-31 | Archive |
| 21 | torpedo.outreach_campaigns_v2_backup_20261015 | 5 | 0.0 | 2026-04-09 | Archive |
| 22 | torpedo.traffic | 494 | 0.2 | 2026-02-05 | Archive after C0 (traffic lives in traffic_flow_db) |
| 23 | torpedo.vendors | 1 | 0.0 | 2026-02-04 | Archive |
| 24 | crm_db.panel_mirror | 45,708 | 2.8 | 2026-06-08 | Archive after C0 finds no reader. If read, move to D (decision 4) |

Rows 1 to 24: **68,092 docs, about 7 MB.**

Conditional (archive only if no write after the B deploy; OpenAI path removed in A): campaign_platform.openai_requests (20,218 docs, last 2026-11-16 00:13) and campaign_platform.openai_quota (186, 2026-11-15 14:13).

### 5.2 Empty collections: archive when their group retires them

| Where | Collections | Count |
|---|---|---:|
| linkedin_db | accounts, automation_jobs, opportunities | 3 |
| email_automation, outreach v1 | campaigns, campaign_sends, campaign_recipients, campaign_send_queue, sends | 5 |
| email_automation, mailbox copies | mailboxes, imap_accounts, gmail_account_usage | 3 |
| email_automation, stray copies | emails, email_metadata, email_leads, clients, rfqs, panel_vendors, audit_log, email_audit_log | 8 |
| torpedo_gmail | mailboxes, imap_accounts | 2 |
| torpedo | app_settings | 1 |
| finance_db | billing_vendors (after B5(c)) | 1 |
| campaign_platform, non-panel | aliases, campaign_clay_configs, categorization_queue, cost_ledgers, cpx_callback_logs, email_metadata, emails, execution_logs, import_sessions, mailboxes, rate_limits, sources, sync_state, sync_states, url_parameters, workbook_cells, workbook_columns, workbook_rows, workbooks, workflow_tasks, workflows, ai_review_queue | 22 |

Total: **45 empties.** Other empty collections stay in place (no data, no cost).

### 5.3 Stale but kept (no action)

cint_research.cint_entry_links (50, 2026-02-17); traffic_flow_db.survey_transactions (2) and cpx_entry_guards (1,270); torpedo.outreach_campaigns_v2 (5), outreach_mailboxes (1), torpedo_gmail.workspace_mailboxes (5); finance_db.vendors (36); survey_allocation.respondents (346, 2026-02-03); email_automation.dedup_index (8,626, read by ingest); icp_configs, icp_segments, csv_column_mappings, agent_configurations (config). The four `projects_*backup*` collections (24 docs, 2026-10-15 to 10-22) become stale about 2026-12-14. Already-archived names: crm_db._archived_records_20261003 (1,565) is decision 16; the 2026-10-24 `_archived_purged_leads` copies wait until 2026-11-23.

## 6. Group D: large or live, each item needs its own approval

**Procedure (D1 to D9):**
1. Pre-flight (read-only): inventory re-run, `_id` histogram, natural-key duplicate report.
2. Owner approval recorded in section 10.
3. Dual-write: `DB_ROUTE_<GROUP>=dual`. Old side authoritative. New side `update_one(..., upsert=True)` keyed by `_id`. New-side failures counted in `torpedo_settings.config.dualwrite_fail`, never raised. Exit: 48 h with 0 failures.
4. Copy: script with `--apply`, off-peak, backup first (section 8).
5. Verify: section 7. All must pass. If not, the group stays in `dual`.
6. Cutover: `DB_ROUTE_<GROUP>=new`, deploy by hand, watch 7 days.
7. Archive old side (group C rules) after 7 quiet days.

**Rollback at any step:** `DB_ROUTE_<GROUP>=old` and restart. New-side writes are inert. Remove with `deleteMany({"_mig.batch": "<run_id>"})` or drop the fresh collection.

| Group | Item | Docs | MB | Last write | Action |
|---|---|---:|---:|---|---|
| D1 Leads | torpedo.outreach_leads_v2 | 44,938 | 12.3 | 2026-11-02 | Canonical cold prospects. Never moves |
| D1 | crm_db.leads | 13,238 | 1.5 | 2026-10-26 | Canonical qualified leads. Stays |
| D1 | email_automation.leads_raw | 28,656 | 14.8 | 2026-10-26 | Move to torpedo.leads_raw |
| D1 | email_automation.leads_enriched | 30,526 | 27.7 | 2026-11-09 | Move to torpedo.leads_enriched |
| D1 | email_automation.leads | 339 | 0.2 | 2026-11-12 | Fill-only merge into crm_db.leads (`source: legacy_leads`) |
| D1 | email_automation.vendor_leads | 2,848 | 1.1 | 2026-11-15 | Move to crm_db.vendor_leads (created fresh) |
| D2 Accounts | crm_db.accounts | 10,390 | 2.0 | 2026-11-04 | Canonical. Dedupe via crm_service.get_or_create_account |
| D2 | email_automation.sales_accounts | 5,983 | 0.5 | 2026-11-04 | Fill-only merge by normalized domain, then name. Unmatched become `prospect`. Owner review if unmatched above 1,000 |
| D2 | email_automation.accounts (85), vendors (6) | 91 | 0.0 | 2026-10-19 / 10-31 | Same rule. No client or vendor type inferred on import |
| D2 | finance_db.customers, finance_db.vendors | 2,500 | 0.8 | 2026-10-27 / 08-01 | Stay as separate entities. Link `account_id` |
| D3 Contacts | crm_db.contacts | 4,388 | 0.7 | 2026-11-04 | Canonical |
| D3 | email_automation.contacts | 5,706 | 0.7 | 2026-11-05 | Fill-only merge by lowercased email. `source: email_automation` |
| D3 | email_automation.party_relationships | 19 | 0.0 | 2026-10-26 | Move to crm_db.party_relationships (created). Override list: Hansa client, Cint vendor |
| D3 | email_automation.users | 1 | 0.0 | 2026-01-16 | Move to crm_db.users (created), same commit as the auth re-point |
| D4 Projects | crm_db.projects, crm_db.opportunities | 1,963, 1,960 | 2.8 | 2026-11-05 | Canonical. Opportunity is not project: link, do not merge |
| D4 | email_automation.projects | 503 | 0.3 | 2026-11-06 | Merge into crm_db.projects (`source: ops_projects`). No won opportunity: `opportunity_id: null`, review list |
| D4 | email_automation.rfq_decisions, rfq_review_queue | 43, 2 | 0.1 | 2026-11-05 / 09-20 | Move to crm_db (created) |
| D5 Suppression | torpedo.outreach_bounce_suppression | 40,942 | 1.8 | 2026-11-15 | Canonical cold-mail suppression. Unique email index exists |
| D5 | email_automation.suppression_list | 40,797 | 2.3 | 2026-10-25 | Fill-only merge, lowercased key, `source: suppression_list` |
| D5 | campaign_platform.panel_email_suppression | 29,427 | 1.4 | 2026-10-27 | Stays. Separate scope. Not merged |
| D6 Mail | torpedo_gmail.email_metadata | 392,803 | 3,185.7 | 2026-11-16 08:22 | Canonical mail store. Does not move |
| D6 | email_automation.classified_emails | 560,741 | 37.5 | 2026-11-16 04:47 | Move to torpedo_gmail.classified_emails |
| D6 | email_automation.mail_summaries | 193,897 | 37.1 | 2026-11-16 07:47 | Move to torpedo_gmail.mail_summaries |
| D6 | email_automation.classified_gmail | 6,939 | 4.2 | 2026-11-16 04:37 | Move to torpedo_gmail.classified_gmail |
| D6 | email_automation.mail_decisions | 5,926 | 0.6 | 2026-11-16 08:17 | Recommended: include |
| D6 | email_automation.mail_sender_analysis | 7,023 | 8.9 | no timestamp | Stays until R1 resolved (string ids) |
| D7 Marketing | 14 live collections in email_automation (review_queue_items 1,331; touchpoints 14,673; keyword_positions 756; seo_issues 166; and others) | about 17,400 | about 20 | 2026-10-25 to 11-16 | Stays in email_automation. v1 crm_db target on hold |
| D8 survey_allocation | surveys, survey_metrics | 2,745,990, 2,791,708 | 246.9, 91.5 | 2026-11-16 08:28 | Not moved. A move is a full 5.5M-doc copy, not a rename |
| D9 Settings | torpedo_settings.app_settings (5), config (2) | 7 | 0.0 | n/a (string ids) | Canonical |
| D9 | email_automation.app_settings (1), scheduler_settings (1) | 2 | 0.0 | n/a | Merge key by key into torpedo_settings. Conflicts to `app_settings_conflicts` |
| D9 | email_automation.scheduler_state (2) | 2 | 0.0 | n/a | Merge last, inside dual-write window |
| D10 Stays | ladder_jobs (ai_governance) | 29,583 | 1.7 | 2026-11-16 08:07 | Stays |
| D10 | panel_invitation_log, panelists (campaign_platform) | 3,480,809, 224,010 | 429.5, 14.0 | 2026-11-15 / 10-31 | Stays (panel) |
| D10 | cint_surveys, url_parameters, routing_sessions | 94,793, 793,175, 71,170 | 411.6, 366.1, 7.3 | 2026-11-16 / 11-13 | Stays (routing) |
| D10 | extraction_backlog, email_address_structures | 2,634, 51,550 | 29.4, 10.6 | n/a (string ids) | Stays until R1 |

Group D totals to move: D1 62,369 docs; D2 6,074 rows; D3 5,726 docs; D4 548 docs; D5 40,797 rows; D6 761,577 docs (78.8 MB, plus 5,926 mail_decisions); D9 11 docs.

Gates: D5 flip only with `torpedo.outreach_kill_switch` on. D6 copy only when no mail reanalysis run is active (`backfill_runs`, last 2026-11-16 03:45). D7 cannot start until `marketing/*` and `web_tracking/*` write targets are confirmed (R17).

## 7. Verification (mongosh on the VM; save to `docs/archive/verify_<run_id>.txt`)

```
// 1. Counts: dst tagged rows equal src count (D1 example)
db.getSiblingDB("email_automation").leads_enriched.countDocuments({})
db.getSiblingDB("torpedo").leads_enriched.countDocuments({"_mig.src":"email_automation.leads_enriched"})

// 2. _id type histogram, src and dst must match (string ids reported)
db.leads_enriched.aggregate([{$group:{_id:{$type:"$_id"},n:{$sum:1}}}])

// 3. Missing ids: page src ids 50k at a time, $in against dst, expect 0

// 4. Freshness: max(updated_at) dst >= src
db.leads_enriched.aggregate([{$group:{_id:null,m:{$max:"$updated_at"}}}])

// 5. Sample equality: 200 docs via $sample on src, fetch by _id on dst, compare minus _mig. Mismatches 0

// 6. Natural-key duplicates on merge destinations
db.accounts.aggregate([{$group:{_id:"$domain",n:{$sum:1}}},{$match:{n:{$gt:1}}},{$count:"dups"}])
db.outreach_bounce_suppression.aggregate([{$group:{_id:{$toLower:"$email"},n:{$sum:1}}},{$match:{n:{$gt:1}}},{$count:"dups"}])

// 7. Provenance coverage on merges
db.accounts.aggregate([{$group:{_id:"$source",n:{$sum:1}}}])

// 8. D6: tagged copy count equals src; email_metadata count unchanged
db.getSiblingDB("torpedo_gmail").classified_emails.countDocuments({"_mig.src":"email_automation.classified_emails"})
db.getSiblingDB("torpedo_gmail").email_metadata.estimatedDocumentCount()
```

## 8. Backups

**Nightly (existing):** `/var/www/campaign_platform/backups/<timestamp>/full.archive.gz`, `latest` symlink. Latest: `20261115T213001Z`, 1,385,875,451 bytes, OK marker and dump.log present (2026-11-16 03:00 IST). Before any C or D group: confirm OK marker and age under 24 h. Disk: 120 GB free on `/`.

**Per group:**
```
nice -n 19 ionice -c3 mongodump --uri="$MONGO_URI" --db=<db> --collection=<coll> --gzip --archive=/var/www/campaign_platform/backups/<run_id>/<db>_<coll>.archive.gz
```
Exclude from any full dump: traffic_flow_db.url_parameters, campaign_platform.panel_invitation_log, survey_allocation.surveys, survey_allocation.survey_metrics. One dump at a time. Check `df -h` and `free -m` first.

## 9. Risk register (updated to prod)

| # | Risk | Likelihood / impact | Mitigation |
|---|---|---|---|
| R1 | String vs ObjectId `_id`. Sample shows strings in email_address_structures (51,550), company_types (13,307), skrapp_companies (13,230), email_domain_structures (7,780), mail_sender_analysis (7,023), contact_icp_checks (3,265), extraction_backlog (2,634). Earlier phantoms: 4 project copies re-IDed 2026-10-03 | Medium / high | Histogram in pre-flight. Moves keep type. Merges add `legacy_id`. Skip and report 24-hex collisions. Remove string fallbacks (cpx_api, traffic) only at zero string ids |
| R2 | email_sync defaults to campaign_platform, services write torpedo_gmail. campaign_platform.email_metadata is 0 docs today | Low now / medium | B6. Startup log of resolved routes. Freshness check |
| R3 | `MONGO_DB_NAME` means different dbs per package; MONGODB_DB, MONGODB_DATABASE also exist. An empty MONGO_URI env file once crash-looped linkedin celery | High / high | Route table is the only selector (B6). Deploy checks env files |
| R4 | Shared 8 GB VM with v2 and llama servers | Medium / high | One collection at a time, batches of 500, sleeps, nice and ionice, off-peak, abort on swap above 60% or load above 3 |
| R5 | Tests never exercise db selection | High / medium | `tests/test_routes.py` asserts routes. CI grep fails on retired names |
| R6 | Unique indexes on dirty data. Conflicts: outreach_leads_v2 (unique lead_id and email vs registry non-unique), leads_raw email, panelists email (unique intended), email_automation.leads email (339 rows), search_cache name | High / medium | Duplicate report first. partialFilterExpression for nulls. Create on new collection only. Resolve in B5(d) |
| R7 | No transactions; crash mid-copy leaves partial state | Medium / medium | Idempotent upsert by `_id`. `_mig.batch` undo. Merges fill-only |
| R8 | Semantic over-merge: prospect treated as client, REJECT lead mailed, panel opt-out lost | Medium / high | Links not merges. No client or vendor inferred on import |
| R9 | Two sessions share tree and VM | High / medium | One group per deploy. Explicit-path staging. Verify deployed commit |
| R10 | Live sends depend on suppression, kill switch, v2 leads. outreach_sends_v2 idle since 2026-10-23 | Low / very high | v2 leads, sends, campaigns never change db. Suppression flips only with kill switch on |
| R11 | Import-time clients cache old route after flip | Medium / medium | Workers restart with backend. Mode logged at import. Heartbeat compares modes |
| R12 | Dump disk space | Low / medium | 120 GB free. `df -h` per group. Off-VM copy before C3 |
| R13 | **Plan drift from prod.** The 2026-11-16 inventory contradicted v1 in at least 12 places | High / high | Re-run inventory before every group. Stop if a count moved more than 10% or a newer write exists. Inventory older than 7 days is stale |
| R14 | Readers of absent dbs return nothing silently (routers/gmail.py:1755) | High / low today | B1 removes or re-points them |
| R15 | Archive rename, then a writer re-creates the old name (split brain) | Medium / medium | C0 steps 2 and 3. C2 never overwrites |
| R16 | Registry builds indexes in the wrong db (cint_research.surveys, survey_metrics, respondents, allocation_log do not exist there). Building them creates empty collections | Medium / low | B5(a). AUTO_CREATE_INDEXES stays false until B5 |
| R17 | Marketing code targets crm_db; data lives in email_automation. Writes could land in a new crm_db collection | Medium / medium | Confirm write target of marketing/* and web_tracking/* before D7 |
| R18 | ai_governance per-db total says 4 collections (31,132 docs); table lists 3 (30,944) | Known / low | Re-run inventory with the 4th collection named before C touches ai_governance |

## 10. What the owner must decide

| # | Decision | Options | Recommendation | Data involved |
|---|---|---|---|---|
| 1 | Approve group B (code-only; deploy by hand) | Approve all / per item / defer | Approve all. Campaign routes return 410 first | 0 docs |
| 2 | Legacy v1 sales pipeline modules (sales/outreach_pipeline.py, sales/validation.py, sales/tasks.py, routers/sales_outreach.py, crm_service.py lead update) use campaign_platform.leads | Retire the pipeline / keep it isolated on campaign_platform.leads / point at crm_db.leads | Keep isolated now (done in code 2026-11-16), then retire. Never point it at crm_db.leads or email_automation.leads: this pipeline sends mail and has been dormant since 2026-04 | 193 docs, last write 2026-04-13 |
| 3 | Approve group C (rows 1 to 24, 45 empties) | Approve all / per row after C0 / defer | Per row after C0 | 68,092 stale docs (about 7 MB) |
| 4 | crm_db.panel_mirror | Archive after C0 / keep / move to campaign_platform | Archive after C0 if no reader; else keep | 45,708 docs, 2.8 MB |
| 5 | D1 leads move | Move / leave | Move | 62,369 docs, 43.8 MB |
| 6 | D2 accounts merge | Merge fill-only / leave | Merge fill-only | 6,074 rows into 10,390 |
| 7 | D3 contacts, relationships, users | Merge / leave | Merge. Users move with auth | 5,726 docs, 1 user |
| 8 | D4 projects and RFQ rows | Merge / leave | Merge. Review list for unmatched ops projects | 548 docs |
| 9 | D5 suppression merge | Merge / keep two stores | Merge fill-only. Panel stays separate. Kill switch on for the flip | 40,797 rows into 40,942 |
| 10 | D6 mail derivatives into torpedo_gmail; D7 marketing location | D6: move / leave (EA keeps 1.0M docs). D7: stay / move to crm_db | D6: move, include mail_decisions. D7: stay in email_automation | D6 761,577 docs, 78.8 MB (+5,926). D7 about 17,400 docs |
| 11 | D8 survey_allocation | Keep / move to traffic_flow_db (v1) | Keep. Not moved, not retired | 5,538,044 docs, 338.7 MB |
| 12 | D9 settings; ladder_* location | Merge; ladder in ai_governance / move ladder to torpedo_settings (v1) | Merge settings. Ladder stays in ai_governance | 11 docs. Ladder 29,583 docs |
| 13 | Tiny live: operations_db (36), marketing_db (3), campaign_platform.sales_dashboards (5), sales_reports (4) | Move to crm_db / keep | Move to crm_db (mystery_shopping_audits, site_websites, sales_dashboards, sales_reports). Drop source dbs only with owner go-ahead | 48 docs |
| 14 | crm_db.invoices (297) vs finance_db.invoices (290) | finance canonical / crm canonical | finance_db.invoices canonical. Archive crm_db.invoices after diff | 587 docs |
| 15 | surveyfieldwork (13 empty colls, not in owner topology) | Keep / archive now | Keep until its owner confirms it is unused | 0 docs |
| 16 | Archived leftovers: crm_db._archived_records_20261003, finance_db._removed_test_residue_20261002, crm_db._archived_test_leads_20261026 | Drop after off-VM copy / keep | Drop first two after off-VM copy. Drop the 10-26 archive on or after 2026-11-25 | 1,590 docs |
| 17 | AUTO_CREATE_INDEXES | Keep false / true now | Keep false until B5 merged | 0 docs |
