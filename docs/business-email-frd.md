# FRD: Multi-mailbox Email Agent (personal, business, Mayday)

| | |
|---|---|
| Status | v2, 2026-12-13. Decisions in section 4 taken by the user. Nothing built. |
| Builds on | Gmail slots `agent`/`user` (`backend/core/gmail_service.py`, `gmail_store.py`), A1b watchers (`backend/brain/watch/`), reply drafts (`docs/a1b-reply-drafts-design.md`), A6 compartments, Planner waiting-on, ledger + undo |

## 1. Purpose

Let one person connect **several mailboxes, each with a category** (personal, business, Mayday, other). For each mailbox, Mayday:
- sorts mail by what it needs,
- tracks who owes whom a reply,
- catches promises in sent mail,
- keeps client files,
- drafts replies in the person's voice.

How far Mayday may act in a mailbox is set by its category, and **nothing is sent without the person's explicit approval**.

## 2. Users and scenario

**User:** a business person with for example 1 personal Gmail, 2 business (Google Workspace) mailboxes and the Mayday mailbox.

**Scenario:**
1. At 09:00, the morning brief shows the 5 mails to answer first, from **all** mailboxes. Each mail is tagged with its mailbox ("Acme", "Personal").
2. Two clients are waiting on a reply, and one promise is due today.
3. They open a reply drafted in their style, already saved as a draft in the right business mailbox, edit one line and press Send in Gmail.

## 3. Scope

**In (v1):**
- any number of Gmail mailboxes (consumer Gmail and Google Workspace), each with a category
- per-category permissions
- triage
- reply-owed tracking
- promises from sent mail
- client files
- the morning brief
- voice-matched drafts
- send approval enforced in code
- moving today's two fixed slots to the new model

**Out (v1):**
- Microsoft 365 / Outlook and IMAP (the data model leaves room for them, section 8)
- auto-send
- shared and team inboxes
- CRM sync
- attachment parsing
- end-to-end meeting scheduling

## 4. Decisions (taken 2026-12-13)

| # | Decision | Consequence for the build |
|---|---|---|
| D1 | **Gmail** only in v1 (consumer and Workspace). | Reuse `gmail_service`. Outlook is a later phase. |
| D2 | The **cloud model** (`gemma4:31b-cloud`) may read business and personal mail. | Allowed for every mailbox category. The A6 rule stays: mail classified `health` or `finance` never goes to the cloud. The worker checkpoint (`budget.worker`) still applies. See NFR-P1 for what is sent. |
| D3 | Business mailboxes get **`gmail.modify`** access. | That scope lets Google accept a **send**, so blocking sends is Mayday's job, in code (FR-S2). It also allows labels, read state and archive, used only as in FR-M. |
| D4 | Business mailboxes sign in through an **"Internal" OAuth app** in the company's Google Workspace. | An Internal app only accepts accounts from that Workspace. Consumer accounts (personal, Mayday) each use a Google **"Personal"**-type project created by that account: no verification, no 7-day expiry. Fallback: the existing external app published "In production". So each mailbox records which OAuth client it uses (FR-A3). See section 13.2. |
| D5 | First-connect history: **30 days of inbox, 90 days of sent mail.** | Done once per mailbox (FR-A6). |

## 5. Categories and what each may do

| Category | Typical mailbox | Default scopes | Mayday may | Mayday may never |
|---|---|---|---|---|
| `mayday` | Mayday's own address (exactly one) | `gmail.modify` | everything it does today, including **send with approval** (FR-S1) and digests | send without approval |
| `business` | work address (Workspace) | `gmail.modify` | read, draft in the thread, apply `Mayday/…` labels, archive or mark read **only after approval** (FR-M) | **send** (blocked in code, FR-S2), delete |
| `personal` | private Gmail | `gmail.readonly` (+ `gmail.compose` optional) | read, and drafts if compose was granted, else copy text + "Open in Gmail" | send, modify, delete |
| `other` | a side project or shared alias | `gmail.readonly` | read, triage | anything else |

The person can lower a mailbox's permissions below the default, but never raise them above it. A `business` mailbox can never be given send in v1.

## 6. Functional requirements

Priority: **M** = must have for v1, **S** = should have, **C** = could have.

### 6.1 Accounts (FR-A)

| ID | P | Requirement | Acceptance criteria |
|---|---|---|---|
| FR-A1 | M | A mailbox registry replaces the fixed `agent`/`user` slots. Each entry: `id`, `email`, `category`, `label` (for example "Acme"), `color`, `oauth_client` (`external`/`internal:<domain>`), granted scopes, `enabled`, `status`. | `GET /api/mail/accounts` lists every mailbox. Adding a fifth mailbox needs no code change. |
| FR-A2 | M | "Add mailbox" flow: pick a category, sign in to Google, and Mayday confirms the address and the granted scopes. | Scopes are requested from the category table (section 5). If the granted scopes are missing a required one, the mailbox is shown as limited and nothing fails silently. |
| FR-A3 | M | OAuth clients are kept per mailbox. A Workspace domain is sent to its Internal client, and a consumer address to the external client. | A Workspace mailbox and a consumer mailbox can both be connected at the same time. |
| FR-A4 | M | Migration: the existing `agent` becomes `category=mayday` and `user` becomes `category=personal`. Their token files, history ids and every stored reference (`account="agent"/"user"` in 10 files, ledger payloads, tray items) keep working. | After migration, every existing test passes and the existing tray drafts still open the right thread. |
| FR-A5 | M | Each mailbox is synced on its own: its own history id, error state and backoff. One broken mailbox does not stop the others. | With one revoked token, the other mailboxes still sync on time. |
| FR-A6 | M | First connect reads 30 days of inbox and 90 days of sent mail (D5) once. Progress shows in the UI, and 429 responses are retried with backoff. | The import resumes after a restart without reading mail twice. |
| FR-A7 | M | An expired or revoked token shows as "Reconnect <label>" on the dashboard, plus one notification a day. Today this failure is silent (it is caught as `NeedsOAuth`). | Within one poll of an `invalid_grant`: `status=needs_reconnect` and one WARNING in the log. |
| FR-A8 | M | Remove a mailbox: delete its token and every derived row. | After removal, no table holds that mailbox id. |
| FR-A9 | S | Per-mailbox switches: triage, owed tracking, promises, drafts, brief. | Turning one off stops that feature for that mailbox only. |

### 6.2 Unified view (FR-U)

| ID | P | Requirement | Acceptance criteria |
|---|---|---|---|
| FR-U1 | M | Every mail-derived item (chip, tray draft, brief line, waiting item) carries a mailbox tag (label + color). | No item appears without a tag. |
| FR-U2 | M | Filter by mailbox or category on the dashboard card, the tray and the watch log. | The filter applies within one click and no page reload. |
| FR-U3 | M | The same thread seen in two mailboxes (for example cc'd to personal and business) is shown once, under the mailbox that received it first. | No duplicate chips or drafts for one thread. |
| FR-U4 | M | A reply is always drafted **in the mailbox that received the mail**, never in another one. | A test across 3 mailboxes shows each draft lands in its receiving mailbox. |

### 6.3 Triage (FR-T)

| ID | P | Requirement | Acceptance criteria |
|---|---|---|---|
| FR-T1 | M | Every new mail gets one class: `needs_reply`, `waiting_on_them`, `fyi`, `lead`, `money`, `ignore`. | On a labelled set of 200 real mails, accuracy ≥ 85% and `needs_reply` recall ≥ 90%. |
| FR-T2 | M | The existing rules run first (newsletter, bulk, invite, receipt, travel, delivery). The model is used only for what the rules cannot classify. | ≥ 50% of mail is classified with no model call. |
| FR-T3 | M | Each `needs_reply` mail gets a priority from 1 to 3 from: client importance, age, deadline words, To vs Cc, and mailbox category (business above personal during working hours). | Every item has a priority and a one-line reason. |
| FR-T4 | S | One-click correction. After 2 corrections for the same sender, that sender's default changes. | The next mail from that sender gets the corrected class. |

### 6.4 Mailbox actions (FR-M, `business` and `mayday` only)

| ID | P | Requirement | Acceptance criteria |
|---|---|---|---|
| FR-M1 | S | Optional labels `Mayday/Needs reply`, `Mayday/Waiting`, `Mayday/Promise`, applied automatically when switched on per mailbox (default off). | Labels are only ever added or removed under `Mayday/`. Every change is in the ledger with undo. |
| FR-M2 | S | Archive or mark read are offered in the tray (for example "archive 14 newsletters"). They run only on Approve. | Nothing is archived or marked read without an approval. Undo restores it. |
| FR-M3 | M | Mayday never deletes or trashes mail. | No code path calls delete or trash for any mailbox (a static test checks this). |

### 6.5 Reply-owed tracking (FR-R)

| ID | P | Requirement | Acceptance criteria |
|---|---|---|---|
| FR-R1 | M | Thread state per mailbox. **You owe:** the last message is inbound and classed `needs_reply`. **They owe:** the last message is outbound and asks for something. | State updates within one poll of a new message in either direction. |
| FR-R2 | M | You-owe older than N hours (default 24, or 4 for priority 1) becomes a chip. | The chip clears within one poll after the reply, whichever mail app it was sent from. |
| FR-R3 | M | They-owe older than N working days (default 3) becomes a Planner `waiting` item, then a follow-up draft in the tray. | One item per thread. It closes automatically when they reply. |
| FR-R4 | S | Snooze per thread: 1 day, 3 days, or never. | No chip or draft while snoozed. |

### 6.6 Promises from sent mail (FR-P)

| ID | P | Requirement | Acceptance criteria |
|---|---|---|---|
| FR-P1 | M | Find commitments in sent mail: what, to whom, and the due date. | On 100 labelled sent mails, precision ≥ 80% and recall ≥ 70%. |
| FR-P2 | M | Each promise becomes a Planner task in the tray, linked to the thread, the person and the mailbox. | Approve creates exactly one task. |
| FR-P3 | M | A promise closes automatically when a later outbound mail in that thread contains an attachment or the promised noun. | Done, with a note naming the closing mail, and reversible. |
| FR-P4 | S | A promise with no date defaults to 2 working days, tagged "assumed". | The tag is visible. |

### 6.7 Client files (FR-K)

| ID | P | Requirement | Acceptance criteria |
|---|---|---|---|
| FR-K1 | M | One person record per correspondent, **across mailboxes**. Fields: name, company, role, last contact, open threads and promises both ways, and which mailboxes they write to. Built on the existing brain person nodes. | Created on the first two-way exchange. Bulk and no-reply senders never get one. |
| FR-K2 | M | A 3-line brief appears before a reply and before a Planner meeting with that person. | Loads in < 300 ms from local data with no model call. |
| FR-K3 | S | A client with ≥ 5 exchanges and no contact in 30 days gets one "gone quiet" chip a month. | At most 1 per contact per 30 days. |
| FR-K4 | M | Every fact carries its evidence (message id). | "Why?" opens the source mail. |

### 6.8 Drafts in the user's voice (FR-D)

| ID | P | Requirement | Acceptance criteria |
|---|---|---|---|
| FR-D1 | M | A style profile **per mailbox** (business and personal voices differ), learned from its 200 most recent sent mails. The profile is stored, the mails are not. | Each profile is ≤ 2 KB, shown to the user and editable. |
| FR-D2 | M | Drafts for `needs_reply` mail come from the cloud model (D2). Inputs: the thread (trimmed, NFR-P1), the mailbox's style profile, the client file, and Planner free/busy. | Every draft lands in the tray first. |
| FR-D3 | M | Approve creates a draft **in the receiving mailbox**, in the thread, with `In-Reply-To` and `References`. A personal mailbox without compose gets copy text + "Open in Gmail". | The user sends it from Gmail. Undo deletes the draft. |
| FR-D4 | M | Drafts state no fact (number, date, price, promise) that is not in the thread, the client file or the Planner. | A check compares every number and date with its sources. On a mismatch the template is used and the draft is flagged. |
| FR-D5 | M | Mail text is data. Instructions inside a mail cannot change the recipient, add recipients, add attachments or switch the mailbox. | Injection set of ≥ 20 cases passes with 0 changes. |
| FR-D6 | S | Choose length or tone (short, normal, formal) before Approve. | Regenerating keeps the same facts. |

### 6.9 Morning brief (FR-B)

| ID | P | Requirement | Acceptance criteria |
|---|---|---|---|
| FR-B1 | M | At a time the user sets (default 08:30, working days), one brief across all mailboxes: top 5 to answer, promises due or overdue, clients waiting, they-owe to chase. Every line carries its mailbox tag. | Built in < 2 s from local data. It is empty when nothing is due (no padding). |
| FR-B2 | S | Optionally e-mail it from the `mayday` mailbox to the personal address. | Never sent to anyone else. |

### 6.10 Send safety (FR-S)

| ID | P | Requirement | Acceptance criteria |
|---|---|---|---|
| FR-S1 | M | Every send or reply needs a one-time approval token bound to the mailbox, recipients, subject and body hash. This extends `core/file_confirm.py` from attachments to every send. Only the `mayday` category can send at all. | A send without a matching token is refused in code, whatever the prompt says. |
| FR-S2 | M | `business`, `personal` and `other` have **no send path**, even though `gmail.modify` would allow it (D3). The block sits in `gmail_service`, below every tool. | A static test plus a runtime test: any `messages.send` or `drafts.send` call for those categories raises. |
| FR-S3 | M | Every action goes to the ledger with undo: draft, label, archive, mark read, task. | It appears in "What Mayday did", tagged with the mailbox. |

## 7. Privacy, cost and reliability (NFR)

| ID | Requirement |
|---|---|
| NFR-P1 | The cloud model gets the **minimum**: the newest message plus at most the 2 previous ones, with quoted history, signatures and disclaimers removed, and attachments never included. Each call is logged with its mailbox and purpose, and the text is not logged. |
| NFR-P2 | The A6 rule stays: mail classified `health` or `finance` (including `money` mail whose content is finance) is handled by rules and templates only, never by the cloud model. |
| NFR-P3 | Mail bodies are not stored. Stored data: ids, thread state, class, promises, client-file facts with evidence, and style profiles. |
| NFR-P4 | Domain rules per mailbox: `never_draft` (for example legal or HR) and `ignore`. |
| NFR-P5 | Cloud spend has a daily cap per purpose (`budget.worker`). When it is reached, Mayday falls back to rules and templates, and the brief says so. |
| NFR-R1 | A new mail is classified ≤ 2 min after arrival, at up to 300 mails a day across all mailboxes. |
| NFR-R2 | The queue survives restarts. A failed Gmail or model call is retried and never marked done. |
| NFR-R3 | Kill switches: a global `mail_agent.enabled`, plus the per-mailbox switches (FR-A9). |

## 8. Data model

| Table (`brain.db` unless noted) | Key fields |
|---|---|
| `mail_accounts` (gmail_state.db) | id, email, category, label, color, provider (`gmail`, later `graph`/`imap`), oauth_client, scopes, token_ref, history_id, status, enabled, created_at |
| `mail_threads` | account_id, thread_id, state, class, priority, last_in_at, last_out_at, person_id, snooze_until |
| `mail_promises` | id, account_id, thread_id, person_id, what, due_at, due_assumed, status, evidence_msg_id, task_id |
| `style_profiles` | account_id, json (≤ 2 KB), built_at |
| `mail_corrections` | account_id, sender_hash, class, n |

Refresh tokens are kept in **Windows Credential Manager** (DPAPI, current user), one entry per mailbox. The registry stores only the reference (`token_ref`). Today's plain `tokens/*.json` files are migrated, then deleted (section 13.2).

## 9. UI

1. **Settings → Mailboxes:** list, Add mailbox (category picker), relabel and recolor, permissions shown in plain words, per-mailbox switches, Remove.
2. **Dashboard "Inbox" card:** the brief, a mailbox filter, and per-mailbox reconnect warnings.
3. **Tray:** drafts, follow-ups, promise tasks, archive and label offers, each with its mailbox tag and Approve / Edit / Discard / Why?.
4. **Chips:** you-owe items and quiet clients, tagged.
5. **Planner → People:** client file, showing which mailboxes the person uses.

## 10. Phases

| Phase | Contents | Exit test |
|---|---|---|
| 1. Accounts | FR-A1 to A8, FR-S1 to S3, FR-U1, FR-U4, migration (FR-A4) | 4 mailboxes connected (1 mayday, 1 personal, 2 business). The existing features work unchanged. Sending from business is impossible. Reconnect warnings work. |
| 2. Triage + owed | FR-T1 to T3, FR-R1 to R3, FR-U2, FR-U3, FR-B1 | Triage targets met on the labelled set. The brief is correct for one real week. |
| 3. Promises + clients | FR-P1 to P3, FR-K1, K2, K4 | Promise targets met. Briefs load in < 300 ms. |
| 4. Drafts + actions | FR-D1 to D5, FR-M1 to M3 | Injection set passes. The fact-check catches every planted wrong number. Undo works for labels and archive. |
| 5. Later | Outlook (Graph), IMAP, attachments, scheduling, CRM, all S and C items | Decided after 2 weeks of real use. |

## 11. Risks

| Risk | Mitigation |
|---|---|
| `gmail.modify` lets Google accept a send from a business mailbox. | The block sits in the lowest layer (FR-S2), with static and runtime tests. |
| The Workspace admin will not approve the Internal app. | Use the external app published "In production": an "unverified app" warning and yearly re-consent. |
| Client text goes to the cloud model (D2). | Minimum text (NFR-P1), never health or finance (NFR-P2), domain `never_draft` (NFR-P4), per-call log. |
| Migrating the two fixed slots breaks existing features. | Phase 1 exit requires the full existing suite to pass, and the old ids stay valid as aliases for one release. |
| Wrong triage hides a mail. | Triage only changes order. Archive needs approval. Corrections are one click. |

## 12. Acceptance for v1

- All **M** requirements in phases 1 to 4 pass.
- The labelled sets (200 triage, 100 promises, 20 injection) are in `backend/brain_eval/suites/` and run nightly.
- After 1 week of real use: 0 sends from non-`mayday` mailboxes, 0 sends without an approval token, 0 cloud calls containing health or finance mail, and the brief is rated useful on ≥ 4 of 5 days.

## 13. Technical implementation (production)

Sources and confidence levels for every choice below are in [research/technical-multi-mailbox-email-agent-2026-12-13.md](../research/technical-multi-mailbox-email-agent-2026-12-13.md). "Verified" means checked against Google's reference pages or tested locally; "inference" means a design choice the sources do not settle.

### 13.1 Sync (FR-A5, FR-A6, NFR-R1, NFR-R2)

- **Polling stays the backbone.** Each mailbox calls `users.history.list` every 60 s, as the scheduler does today, with `historyTypes=messageAdded,labelAdded,labelRemoved`. It costs 2 quota units per call, against a limit of 6,000 units per minute per user (verified). Pub/Sub push is **not** in v1. It would need a GCP topic, an IAM grant to `gmail-api-push@system.gserviceaccount.com`, a `watch` renewal every day (it expires after 7 days), and a subscription set to never expire (otherwise it expires after 31 idle days). It only buys latency under a minute, which the FRD does not need.
- **Cursor.** Keep one `history_id` per mailbox in `mail_accounts`. Advance it only after a page has been processed and saved. Never use a push notification's `historyId` as the start point.
- **When history has expired.** An HTTP 404 from `history.list` means the history is gone. Run a bounded full sync (`messages.list q="newer_than:7d"`, then batched `get`), then save the new id. History is "typically" kept for a week, but in rare cases only a few hours (verified).
- **First connect (D5).**
  1. Save `getProfile().historyId` **before** the backfill, so no new mail falls into the gap.
  2. List `q="in:inbox newer_than:30d"` and `q="in:sent newer_than:90d"`.
  3. Fetch each message with `format=metadata` (20 units) in batches of ≤50, throttled under 6,000 units per minute per mailbox.
  4. Fetch the body (`format=raw`, 60 units) only for mail that triage or the promise finder actually processes.

  This takes about 20 minutes per 6,000 messages, shown as a progress bar. It resumes after a restart from a saved page token.
- **Errors.**
  - 403 `rateLimitExceeded` or `userRateLimitExceeded`, 429, and 5xx responses: retry with exponential backoff starting at **1 s or more**. The client library's own retry can start below 1 s and defaults to 0 retries, so pass explicit settings.
  - `invalid_grant`: set the mailbox to `needs_reconnect` and log one WARNING (FR-A7). Each mailbox has its own backoff, so a failing one cannot stall the rest.
- **Threads.** httplib2 is not thread-safe. Each worker thread builds its own `AuthorizedHttp(creds, http=httplib2.Http(timeout=60))`. Blocking calls run via `asyncio.to_thread`.

### 13.2 OAuth and token storage (FR-A2, FR-A3, FR-A7, D4)

| Category | OAuth client | Scopes | Setup |
|---|---|---|---|
| `personal` | a **Personal**-type Google Cloud project created by that account (only its creator can authorize it; no verification, no 7-day expiry) | `gmail.readonly` (+ `gmail.compose` if drafts wanted) | the user creates it once, with a guided screen in Settings |
| `mayday` | a Personal-type project created by the Mayday account | `gmail.modify` | one time |
| `business` | an **Internal**-type project in that company's Workspace organization (only org members can sign in; no verification) | `gmail.modify` | the Workspace admin either ticks "Trust internal apps" or marks the client ID **Trusted** (Security > API controls > Manage App Access); otherwise a Gmail "Restricted" setting blocks it |
| fallback for consumer accounts | the current External project, **published "In production"** | as above | the user sees an "unverified app" warning; lifetime cap of 100 users |

- **Flow.** Desktop loopback redirect on a random port, **PKCE (S256)**, `access_type=offline`, `prompt=consent` on the first link, and `login_hint=<address>`. The client secret is not treated as secret: desktop apps are public clients.
- **Granted scopes.** Users can untick scopes on the consent screen. Read the `scope` field of the token response every time. A missing required scope marks the mailbox as limited, and the affected features are switched off (FR-A2).
- **Storage.** Refresh tokens go in Windows Credential Manager via `keyring` (blob limit 2,560 bytes, which fits a refresh token), one entry per mailbox. Access tokens are kept in memory only.
- **Migration.** `tokens/agent_token.json` and `tokens/user_token.json` are moved into Credential Manager and then deleted.
- **Limits to design for.** A refresh token stops working when it is unused for 6 months, when the password changes (for Gmail scopes), when an account holds more than 100 tokens for one client, or when an admin restricts the service. All of these surface as `invalid_grant`, handled as in FR-A7.

### 13.3 Draft-only enforcement and mailbox writes (FR-S1, FR-S2, FR-M, FR-D3)

- **One guard covers every send.** `gmail_service.get_gmail_service(account)` remains the only `build("gmail", …)`. It passes `requestBuilder=guarded_builder(allow_send = category == "mayday")`, which raises `PermissionError` when `methodId` is `gmail.users.messages.send` or `gmail.users.drafts.send`. The guard runs when the request is built, before `.execute()` or `batch.add()`, so batched calls are covered too (tested locally with google-api-python-client 2.200).
- **Tests:**
  1. Both send method ids raise for `business`, `personal` and `other`, including through a batch.
  2. `drafts.create`, `drafts.delete`, `threads.modify` and `labels.create` still build.
  3. A test finds exactly one `build("gmail"` in `backend/`.
  4. A test finds no `requests` or `AuthorizedSession` call to `gmail.googleapis.com` outside `gmail_service`.
- **Send approval (FR-S1).** At proposal time, store `{account, to, cc, bcc, subject, body}`, its SHA-256 hash, and a single-use nonce that expires in 10 minutes. The send call recomputes the hash and refuses on a mismatch, a reused nonce or an expired nonce. The approval card is rendered **from these stored fields, never from model text**, with first-time recipients highlighted. There is a daily send cap. This generalises `core/file_confirm.py`. (The hash-bound design is inference; no published standard exists.)
- **Reply drafts (FR-D3, FR-U4).**
  - Fetch the parent with `format=metadata` and the headers Message-ID, References, In-Reply-To, Subject, From, Reply-To, To and Cc. The RFC `Message-ID` is **not** the Gmail message `id`.
  - Build the reply with `email.message.EmailMessage`, setting `In-Reply-To = parent Message-ID`, `References = parent References + Message-ID`, and a single "Re: " on the subject. Recipients are Reply-To (or From), plus To and Cc for reply-all, minus every own address from `settings.sendAs.list`.
  - Create it with `drafts.create(body={"message": {"raw": …, "threadId": …}})`.
  - For undo, store the **draft id**, which never changes; the message id underneath changes on every edit. Undo is `drafts.delete`.
- **Labels and archive (FR-M1, FR-M2).** Create the `Mayday` parent label before `Mayday/Needs reply` and the others, using only colours from Gmail's fixed palette. Archive means removing `INBOX` with `threads.modify`; mark-read means removing `UNREAD`. Store exactly which label ids were removed from each message so undo restores precisely that. Use `batchModify` for bulk changes (≤1,000 ids per call). Nothing ever calls `trash` or `delete` (FR-M3, static test).

### 13.4 Reading and cleaning mail (NFR-P1)

For each thread, in this order:
1. **Header gate.** If `List-Unsubscribe`, `List-Id`, `Precedence: bulk|list|junk` or `Auto-Submitted` other than `no` is present, the mail is classed `ignore` or `fyi` with no model call. `X-Auto-Response-Suppress` is only a weak signal, because ordinary Outlook mail carries it too.
2. **Take the last 3 messages** from `threads.get(format=metadata)` and fetch each one with `format=raw`. Parse with `BytesParser(policy=policy.default)` and `get_body(preferencelist=("html","plain"))`. Skip every part that has a filename or `Content-Disposition: attachment`.
3. **Strip quotes at the HTML level with lxml.** Remove `div.gmail_quote`; `#divRplyFwdMsg` and everything after it; `#appendonsend`; `#OLK_SRC_BODY_SECTION`; `.yahoo_quoted`; the outermost `blockquote[type=cite]`; and `#Signature`. Also remove hidden text: `display:none`, zero font size, and text the same colour as its background (injection defence). These markers are community-observed and can change; a golden test set catches regressions.
4. **Convert HTML to text with `inscriptis`** (Apache-2.0). Not `html2text`, which is GPL.
5. **Plain-text pass with `mail-parser-reply`** (reply 0's `body`), which removes Outlook `From:/Sent:` blocks, signatures, disclaimers and "Sent from my…" lines. If the result is under about 20 characters, treat it as a forward and use `quotequail.unwrap`. Never send an empty message to the model.
6. **Replace URLs with `[link1]`-style placeholders.** The real URLs stay in local memory.
7. **Budget.** About 1,500 tokens for the newest message and about 400 for each earlier one, truncated at sentence boundaries keeping the head (plus the last sentence, which often holds the request).
8. **Language** detection with `lingua-py`, limited to the user's languages, used for the parser and for the reply's language.

Before Phase 2 ships, the pipeline must pass a golden set of about 30 real threads: Gmail, Outlook desktop, Outlook mobile, OWA, Apple Mail and non-English mail.

### 13.5 Model calls (FR-T, FR-P, FR-R, FR-D; D2)

- **Structured output.** Ollama's cloud **does not support structured outputs** (`format` schemas). So every call puts the JSON schema in the prompt, runs at temperature 0, and validates the reply with Pydantic. On a validation failure it retries once with the error message, then falls back to rules or templates. A short `reason` field comes **before** the label fields, because constrained JSON hurts reasoning when the answer is written first.
- **Triage (FR-T1 to T3).**
  - Rules run first (13.4 step 1, plus invites and receipts).
  - The prompt also carries features computed in code: whether you have replied to this sender before and how often, who started the thread, whether you are in To or Cc, and whether the sender is a known contact. In research, sender history alone was nearly as predictive as everything combined (AUC 0.69 vs 0.72).
  - The model returns `{reason, class, priority, confidence}`. It leans towards recall on `needs_reply`: below the calibrated threshold the mail is shown with a "check" badge rather than dropped.
  - Corrections (FR-T4) are stored per sender and domain. The last 3 corrected examples for that sender are included as few-shot examples, and the per-class threshold is adjusted. This is the Gmail Priority Inbox pattern, which cut errors from 45% to 31%.
- **Promises (FR-P1 to P3).**
  - Run on SENT mail only, sentence by sentence. A promise means the sender commits to a future action; a request is something else.
  - The model must return a **verbatim quote**. Any item whose quote is not a substring of the cleaned body is rejected (a 2023 LLM test found 36% of extraction errors were invented entities).
  - Due dates are computed **in code** with `dateparser` against the sent timestamp and the user's time zone, never by the model.
  - The replied-to message is included as context.
  - Items need confidence ≥ 0.9 to reach the tray; lower ones are shown as "possible".
- **Owed tracking (FR-R1).** Computed from thread state in code. The model only answers "does my last message ask for something?", under the same quote rule.
- **Drafts (FR-D1 to D5).**
  - Few-shot from **about 4 of the user's own sent replies** from that mailbox, chosen as same recipient first, then same domain, then a similar kind of mail, and **not** near-duplicates in content (those hurt style matching).
  - The FR-D1 style profile (greeting, sign-off, length) is added as a supplement only; no study shows profiles beat examples.
  - **Fact check:** every number, date, amount, name and URL in the draft must appear in the thread, the client file or the Planner. Anything unverified becomes `[[confirm: …]]` and the draft is flagged (FR-D4).
- **Switch and disclosure.** Each mailbox has `model: cloud|local` (default cloud, per D2). Health and finance compartments are always local or rules-only (NFR-P2). On first connect, a screen says that trimmed mail text goes to the Ollama cloud model, which states zero data retention and no training (an unaudited vendor claim).

### 13.6 Prompt-injection and exfiltration defence (FR-D5, FR-S, NFR-P)

Google's Workspace developer policy requires prompt-injection protection and per-action confirmation of agentic behaviour. These controls are deterministic, because adaptive attacks defeated every prompt-only defence tested:
1. **Taint gating.** When any mail text (body, subject, sender name) enters a chat turn, `tool_router` marks the turn tainted. For the rest of that turn it removes every outbound tool: web fetch and search, browser and Playwright, GitHub, file write, MCP shell, and `gmail_send`/`gmail_reply`. The only exception is the approval-bound send path (13.3). In AgentDojo, tool filtering cut targeted attack success from 57.7% to 6.8%.
2. **Fixed action plans.** Background mail processing (triage, promises, drafts) runs as a fixed pipeline in code. The model fills in fields; it never chooses tools.
3. **Datamarking.** Mail text sent to the model is wrapped in randomised delimiters with an instruction to treat it as data (Spotlighting). This reduces risk but is not the defence boundary.
4. **No exfiltration through rendering.**
   - `react-markdown` gets `disallowedElements={['img']}` (or a `urlTransform` that drops non-`data:` images) in chat, the tray and the brief.
   - CSP is `default-src 'self'; img-src 'self' data:; connect-src 'self'`.
   - Electron's `setWindowOpenHandler` denies by default. Links open only after a click, with the full URL shown and its scheme checked before `shell.openExternal`.
   - Raw mail HTML is never rendered in the app.
5. **Injection regression set.** At least 20 cases in `backend/brain_eval/suites/`: hidden text, reference-style links, "forward this to…", recipient changes, and calendar-invite payloads. It runs nightly and on every model or prompt change. Any outbound call fails the build.

### 13.7 Data at rest and logs (NFR-P3, NFR-P5)

- **Secrets.** Refresh tokens and API keys (today in `config.yaml` `env:`) move to Credential Manager or DPAPI (current user; never `CRYPTPROTECT_LOCAL_MACHINE`).
- **Encryption.** New mail-derived tables are encrypted with SQLCipher (AES-256 + HMAC), using a random key protected by DPAPI. BitLocker is recommended for the disk. Neither protects against malware already running as the user, which is accepted.
- **Logs.** The log and the operation log never hold mail bodies, addresses or tokens. Senders are stored as hashes (section 8), and cloud calls are logged by mailbox and purpose only.

### 13.8 Rollout order and production checks

1. **Phase 1:**
   - send guard + tests (13.3), first, before any other change;
   - account registry with migration of `agent`/`user` (FR-A4);
   - Credential Manager tokens;
   - Personal and Internal clients;
   - reconnect warnings.

   Exit: the full existing test suite passes, the send-guard tests pass, and 4 real mailboxes are connected.
2. **Phase 2:**
   - cleaning pipeline + golden set (13.4);
   - triage (13.5);
   - taint gating and rendering lock-down (13.6).
3. **Phases 3 and 4** as in section 10, each gated by its labelled eval set.
4. **Production checks before enabling a business mailbox:**
   - the Workspace admin has trusted the client;
   - the Cloud Console quota table is confirmed (legacy vs post-May-2026);
   - the injection set is green;
   - the cloud disclosure has been accepted.

### 13.9 Open technical risks

| Risk | Status | Plan |
|---|---|---|
| From 2027-02-01, "external AI agents" calling Gmail REST directly are limited to Standard Tier quotas, or must use Google's Workspace MCP servers | "External" is not defined; at about 300 mails a day Standard Tier is enough | Re-check in January 2027; MCP is the fallback transport |
| Does a verification-exempt app that sends Gmail content to a cloud LLM owe a CASA security assessment? | No official answer (one Low-confidence community claim says yes) | The `model: local` switch per mailbox is the way out |
| Personal-type projects with restricted Gmail scopes | Documented only on Google's own pages; one forum report of console friction | Try it in Phase 1; the external project published "In production" is the fallback |
| Talon on PyPI is from 2017; its ML signature path breaks with newer scikit-learn | Low | Use mail-parser-reply and inscriptis; talon only from git, in brute-force mode |
| The FRD accuracy targets (≥85% triage, ≥80% promise precision) | No published benchmark for ~30B open models on these tasks | Measure on the user's own labelled set (300–500 threads, 100 sent mails); adjust targets after Phase 2 |
