# Architecture

Startnummer keeps imported inputs and reviewed work independently of Chevereto.
The app owns batches, jobs, and accounts; the gallery adapter updates descriptions
on explicitly mapped remote images.

## Follow the dependency boundaries

Dependencies point inward: `app` → `adapters` → `core`. Import-linter checks this.

| Area                                              | Responsibility                                                            |
| ------------------------------------------------- | ------------------------------------------------------------------------- |
| `core/pipeline.py`                                | Synchronous album analysis with injected detector, OCR, and face adapters |
| `core/batch.py` and analysis models               | Photo identity, revisions, approvals, jobs, and publication records       |
| `app/api.py`, `account_routes.py`, `contracts.py` | HTTP boundary, authentication dependencies, and generated contracts       |
| `app/services.py`                                 | Import, review, and publication use cases                                 |
| `adapters/db/` and `adapters/blob/`               | Owner-scoped records and original photo bytes                             |
| `app/worker.py` and `app/inference.py`            | Durable queue, disposable inference, and temporary review sessions        |
| `core/analysis_setup.py`                          | Selectable models, their licenses, and thresholds                         |
| `app/model_tests.py`, `app/model_test_worker.py`  | Model comparisons on a saved album                                        |
| `app/tune.py` and `core/tuning.py`                | Unattended search for the best settings on a backup                       |
| `app/integrations.py` and `adapters/chevereto.py` | Connection snapshots, gallery routing, and Chevereto SQL                  |
| `adapters/leafshutter.py`                         | Leafshutter API imports and conditional description updates               |
| `startnummer-web/`                                | Astro/React workspace and review UI                                       |

Database sessions are synchronous and transactions belong to a use case. FastAPI
runs database handlers in its threadpool. API imports and startup do not load
ML runtimes. Keep provider-specific SQL and native runtime details in adapters.

The older `AlbumStore`, `MetadataStore`, and `Exporter` ports are experimental
scaffolding, not application persistence. The old `(owner_id, content_hash)` key
cannot identify an individual photo's review state.

## Keep saved inputs and review decisions separate

Import saves a fixed photo manifest, normalized roster, stable photo UUIDs, and
readable byte references before queueing analysis. Retries use these saved inputs.
Fetching and uploading a roster share the same parser. `adapters/entrylist/sources.py`
lists every roster source with its host, file type, and sports; the import form reads
that list. Add a parser there to support another site.
Every source uses the same name-order rules. New rosters retain the source name,
chosen name order, and uncertain automatic decisions beside their athlete entries.
A preview digest binds per-entry name corrections to the parsed roster and its
order; a changed URL cannot apply an index correction to a different athlete.
Manual roster assignment uses a saved roster index, including entries without
bibs. Legacy bib-based correction requests remain supported. Existing roster
documents load without name-parsing metadata and are not reparsed on reopening.

my.raceresult.com events are read through the public, undocumented JSON lists behind
the event page. `adapters/entrylist/raceresult.py` locates columns by expression and
label because every organizer arranges them differently. All its requests go through
the service's roster download, which enforces the host allowlist and size limit.

A running album stores its races, and photos and roster entries refer to them by ID.
Renaming a race therefore changes captions without touching assignments. Published
placings are saved on the album and linked by bib and race, separate from the roster,
so refreshing them cannot change identities or the preview digest. A photo stores only
which ranking to include. Settings changes and refreshed results share the album
settings revision and revoke approval only where a suggestion changes.

Imports without a roster save an empty entry list. The worker passes no roster
to inference, preserving OCR evidence and face grouping without roster matching.
Manual naming and confirmed face propagation use the same review flow.

Identical photo bytes can share storage within an account, while each photo keeps
its own identity, destination, caption, and approval. Cleanup deletes bytes only
after their last retained reference is released. Failed deletion is retried.

Analysis recommendations, reviewed captions/approvals, and publication outcomes
are separate records. Confidence is not approval. Reruns preserve manual captions,
identity and discipline decisions, explicit bib removal, and caption exclusions.
Retained subject layouts do not receive fresh face selectors because detection
indexes can change.

## Team numbers

A match roster sets `team_numbers`: a number is unique within a club, not across the
roster. Matching never picks between two owners by number alone. After face grouping,
`core/teams.py` combines the group's reads, then compares shirt colours with players
whose number only one team uses. It skips colours that cannot tell those known players
apart. Matches decided by colour always need review. Thresholds are not yet tuned on
real matches.

## Face-data lifetime

Embeddings, extracted face geometry, keypoints, shirt colours, match-group lookup data, and undo
records must not enter databases, files, logs, browser storage, backups, or an
identity gallery. Durable assigned names, roster decisions, and captions are
separate review data. Imported original photos are retained inputs.

For each album, the worker starts a fresh inference process. ML imports, model
buffers, embeddings, and decoded photos stay in that child. A pipe returns
analysis records, progress, and typed review boxes/groups, not embeddings or
decoded pixels. The worker waits for child exit and cache cleanup before
publishing completed results.

Cancellation, lease loss, and crashes stop and join inference before removing
staged inputs. Linux uses a parent-death signal. On macOS, a separate model-free
watchdog observes a pipe owned by the queue worker and kills orphaned inference.
It runs independently because native inference can hold the Python GIL.
Injected synthetic adapters use `InlineAnalyzer`, which clears caches in `finally`.
The image cache's generation counter prevents a decode from repopulating a cache
that was cleared while decoding.

After inference, only temporary review boxes, match groups, and undo remain in
worker memory. Sessions own and return copies. Finishing, cancellation, deletion,
expiry, sign-out, password change, session revocation, and shutdown discard them.
Ordinary caption saves retain the session. Both wall and monotonic deadlines
prevent laptop suspend from extending its original lifetime.

A compatible API restart can retain a running worker's session. A worker restart
or `--once` exit loses every session it holds. API responses identify protocol
compatibility and propagation availability; inspect those before changing match
thresholds. Process exit releases allocations but does not promise physical
RAM/VRAM zeroization. See [Operations](operations.md#check-persistent-storage)
for tmpfs and swap configuration.

### Model tests

Model tests and [tuning](#tuning) are the exceptions to discarding embeddings when inference
ends. A model test never gives them to the queue worker, the API, or the database:

1. Each selected model runs over the album in its own disposable process, which exits
   before the next one starts. It uses the lowest allowed thresholds.
2. It sends detections, embeddings, and shirt colours through a pipe straight to one
   comparison process, which loads no models.
3. The comparison process returns names, unmatched numbers, and counts for the thresholds
   it is asked about. It returns no embeddings or face geometry.

`core/pipeline.py` separates reading photos from deciding who is who, so the comparison
applies the same rules as a normal analysis. The worker holds at most one test. It ends the
comparison process at the chosen time, measured by both clocks, or within about a second of the
test being closed in the database by the administrator, a sign-out, or album deletion.
Shutdown ends it too, and the parent-lifetime guard covers a worker crash.

`sn_model_tests` keeps the settings, counts, and timings. Results for individual photos
are shown while the test is open and never saved. Backups include the table; restoring
closes any test that was active. The counts stay when the album is deleted.

### Tuning

`startnummer tune` works on a backup, outside any installation. It unpacks the photos into a
temporary folder and removes them when it ends. Each model reads all albums in its own disposable
process and sends the readings through pipes to one process per album. That process compares
the faces, keeps only the similarities, and drops the embeddings. It returns counts, and names
for the list of disputed people. All of it stays in memory and ends with the command.

`core/tuning.py` holds the search and works on counts only. Reports for sharing contain no names,
photos, or album titles.

## Resolve identities conservatively

Caption name overrides are private per-account display rules in the existing
settings document. They replace a full name only while building the caption;
roster entries and matched athlete identities retain their original values.
Runtime settings reads ignore caption preferences, and updates preserve each
other's fields under the shared settings revision. Backups validate and retain
both kinds of settings without including credentials or face records.

Analysis takes a snapshot of the owner's rules when the worker starts the job.
Review regeneration uses current rules. Discipline and face-propagation previews
carry the settings revision so applying a stale preview cannot change its caption
silently. Saving rules does not rewrite saved photos. An explicit suggestion
refresh preserves manual text, revokes approval only when the suggestion changes,
and leaves the temporary face session intact.

With a roster, exact roster bibs and manual corrections constrain face groups and
donate bibs to other photos. Unsupported machine reads remain uncertain evidence,
even with high OCR confidence. They must not split a valid face group or spread an identity.
Without a roster, confident bib reads can constrain face groups and propagate;
conflicting reads still require review. Names are assigned manually.
A confident propagated bib can replace a tentative name; confirmed/manual
identities and genuine roster conflicts remain protected.

Review acknowledgements confirm warnings and tentative replacements. They do not
bypass manual decisions, revisions, or face-session checks. Propagation undo is
session-only, refuses later edits, and never restores approval.

## Models and thresholds

The administrator's settings document holds one `AnalysisSetup` under its own revision, so
saving it does not invalidate caption previews. The worker reads it when an album starts and
saves the setup and device with the batch. Lower bounds of the thresholds are also what a
model test records; lowering one means tests must keep more detections.

`adapters/models.py` downloads the replacement models from fixed revisions and checks their
SHA-256. CoreML needs a fixed input size, so Apple uses copies of the ONNX files with that
size filled in; their weights are unchanged.

## Protect queue completion

One queue worker dispatches album-wide jobs up to the limit set in Administration.
A model test takes one of these slots while its models run, after all waiting albums.
Each active job uses its own disposable inference process. Model initialization
takes a shared lock because model runtimes can download or compile files into
the same cache. The worker keeps one owner- and batch-scoped face-session service
for all completed albums.

PostgreSQL leases and fencing tokens prevent expired claims from saving results.
Heartbeats continue during online backups. Cancellation interrupts the affected
job and ends its review session. Worker shutdown interrupts active jobs and
discards all of that worker's temporary sessions. Running several worker services
would require routing review requests to the service that owns each session.

## Publish conditionally

Gallery imports retain the gallery kind, remote image ID, and the exact imported
description; Chevereto imports also retain installation identity. Uploads have no
inferred destination. Each operation takes a connection snapshot of the gallery
its destination names; worker processes receive no gallery credentials.

Each photo records its source (an upload or a gallery photo) and its placements:
the photo and its last seen description in each gallery. A batch publishes to one
target gallery. Review compares captions with the target's placement; the others
are kept unchanged until that gallery is the target again. Switching the target
keeps an approval unless the photo has a different, unreviewed description there.
Publishing outcomes update the placement of the gallery they were written to.

When the target is Leafshutter, photos it doesn't have are created there: every
photo of the batch, with its caption only when approved. They go to the target's
album, which the first such Apply creates when none was chosen; Leafshutter
imports default to their own album. Creation uploads the retained original
through tus. The publication saves the upload address before any bytes are sent,
so a retry resumes it and **Check gallery outcome** only asks Leafshutter what the
upload did. Each upload carries the publication's ID as its external ID, which
Leafshutter keeps unique per owner, so a retried or restarted upload never makes a
second photo. A photo already in the album with the same bytes is adopted and
compared like any existing photo. Restoring a created photo moves it to
Leafshutter's trash, only while it still has the description Startnummer wrote.
Chevereto receives new photos when its connection has a user's API key, through
API v1 upload into an existing album that user owns; it can't create albums.
Chevereto knows no external ID, so each attempt first saves a marker: the newest
photo ID and the attempt's time. A retry or check looks for a newer photo of that
user with the album and original filename, and a new upload starts only after the
earlier attempt can no longer arrive. Chevereto has no trash, so created photos
can't be restored.

Publishing records intent before parameterized SQL updates an existing image.
The update compares the exact expected live value, including `NULL`, independently
of MariaDB text collation. Each photo records applied, unchanged, conflict, or
failure results and before/after values. Retries reuse the publication record.
Restore also compares the live value with what Startnummer wrote.

Leafshutter compares and changes a description in one request
(`expected_description`); a `409` answer carries the live value. Its API token is
valid only on the installation that issued it, so Leafshutter destinations pin no
identity. The token reaches only URLs below the configured gallery URL.

Gallery identity is derived from Chevereto's installation salt. A clone retaining
the salt shares identity; older unbound albums need explicit confirmation. See
[Chevereto](chevereto.md) for configuration and [Review](review.md#5-apply-to-the-gallery)
for conflict recovery.

## Accounts and secrets

Authentication supplies the owner UUID for every domain read/write; callers
cannot select another owner. Administrator access does not grant access to other
users' batches. Passwords are Argon2id hashes. Random session tokens are held in
HttpOnly, SameSite=Strict cookies; the database stores keyed digests and expiry.
Every authenticated request checks its session record.

First-admin creation, invitation claims, and registration-policy changes are
serialized in database transactions. Setup codes derive from the session secret
and are available only through the CLI while unclaimed. Invitations use random,
expiring single-use tokens; their URL fragments stay out of HTTP paths and proxy
access logs. Their database records contain keyed digests, not usable links.

Changing the session secret invalidates sessions and unused invitations, resets
the sign-in keys, and changes an unclaimed setup code. Sign-in limits share
short-lived, keyed source and normalized username counters in PostgreSQL. A short
transaction reserves a slot before Argon2 runs. Success refunds the source slot
and clears the username's failures. Password verification holds no database lock.
Expired counters are pruned during sign-in and are excluded from backups.
Setup, registration, and password changes use separate process-local limits.
The API uses the client address resolved by Uvicorn's trusted proxy settings.

Second factors are authenticator apps (TOTP, RFC 6238) and WebAuthn passkeys.
A password sign-in for an account with either returns a random, single-use ticket
instead of a session; the database keeps its keyed digest, the account, a digest
of the password hash, and the WebAuthn challenge for five minutes. Code checks share
the sign-in limits, keyed by account. Each authenticator remembers its last accepted
time step, so a code cannot be used twice. Its key is encrypted with a key derived
from the session secret. Passkeys require resident keys and user verification and
may also sign in without a password. Their relying-party ID and expected origin
come from the request's `Origin`, which the same-origin check has already matched
to `Host`. Adding a method or removing one requires the current password.

When the installation requires a second factor, an account without one keeps a
valid session, but every endpoint except session info, sign-out, and its own
second-factor management returns 403. This is evaluated on each request, so the
policy applies to existing sessions immediately and lifts once a method exists.

Gallery credentials saved through Administration are encrypted with a separate
Fernet key. Environment connections take precedence when either connection
variable exists, including empty values; broken configuration cannot select a
fallback silently. See [Accounts](accounts.md) and [Chevereto](chevereto.md).

## Database and recovery

Startnummer uses PostgreSQL; Chevereto uses its separate MariaDB database.
SQLite is for disposable tests and offline development. Revision `1` is the
first-release baseline. Later migrations upgrade existing installations in place.
Earlier pre-release revision IDs require a fresh database.

Application archive format 3 retains one account's username, owner UUID, saved
records, photo bytes, and checksums. Formats 1 and 2 remain readable. Authentication
state (including second factors), integrations, keys, and temporary face data are
excluded. Restore creates
a pending account for setup into an empty destination; it cannot merge users.
Prepared bytes remain after an uncertain commit to protect possibly committed
references. See [Backups](backups.md) for the recovery procedure.

## Frontend state ownership

`Workspace` owns authentication and navigation. Screens own their forms;
`BatchReview` coordinates the viewer, queue, editor, dialogs, and publication
history. `useBatch` rejects stale responses. `useFaceSession` owns in-memory face
selectors, propagation previews, and expiry. `usePhotoSelection` owns filters
and ranges. Shared hooks provide feedback and unsaved-change guards.

Review remains mounted while hidden so polling and expiry continue. Opening an
album resets selection, and screen-opening state contains no face geometry.
A 401 clears private workspace state. Forms retain drafts across status refreshes
and integration-panel collapse. Python contracts generate the frontend schema;
see [Development](development.md#work-on-the-frontend).
