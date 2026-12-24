# Workspace design

Use this guide when changing the interface. Keep the photographer's photos and
review decisions easy to inspect, with explicit actions for saves and publishing.

## Surfaces and feedback

Use neutral dark surfaces and locally served Inter. Photos provide most of the
color. Lime marks approved captions and completed work; red marks errors.
Counts come from saved data, and empty accounts show zeros. Use semantic native
controls and the existing styles before adding a UI dependency.

Write action labels that identify their scope. Keep loading, empty, success,
and error states visible near the relevant control. Forms preserve drafts during
status refreshes, and navigation asks before discarding unsaved changes.

## Review layout

Keep the contact sheet, selected photo, and caption evidence together.
Previous/next controls are centered below the image and follow the current filter.
Filename order is the default. Sort changes retain the open photo and its drafts;
navigation and range selection use the same order. Clear checked photos and range
endpoints when changing either the filter or sort.
On narrow screens, a thumbnail opens its detail view; **Back to photos** returns
to the contact sheet.

**Approve this photo** also acknowledges uncertain evidence, affecting only the
open photo. **Approve all eligible** skips unacknowledged uncertainty and previews
every affected photo, including filtered-out ones. Publishing requires its own
preview and confirmation.

The Apply dialog names its gallery under **Publish to** and in the confirm label.
Choosing another gallery or album is an explicit step inside the dialog, saved
before the preview refreshes; Apply stays disabled while choosing. Count new photos
apart from description changes. Apply shows its progress, and after a failure the
preview reloads to show what's left. The photo panel links to each gallery that
has the photo.

## Model tests

Show counts before details: the comparison table first, then thresholds, then photos.
Open a photo large with the approved caption and every compared result beside it;
previous/next follow the current filter. Mark a change against the starting thresholds with its sign as well as its color.
Name what stays and what is deleted when a test closes. Saving a setup as the default
is a separate, confirmed step.

## Roster and discipline selection

Imports can omit the roster. Keep manual naming and face propagation available;
hide empty roster selectors and explain the next step in the import preview.

Roster search matches name, bib, and club, including combined terms. Results show
all three fields. Searching does not save a correction. Keep a pending athlete
selection visible even when a new search would exclude it.
Roster choices include people without bibs and use their saved entry index.

The import name preview compares source and parsed names, with twenty entries per
page, search, and a filter for uncertain automatic decisions. Auto detects each
name independently; explicit formats override it. Detect order from the original
text, then normalize uppercase name parts. Preserve surname initials and mixed-case
spellings, and keep the source text visible. Name corrections stay in the import draft and are
saved with the batch; changing the format confirms discarding those corrections.

Discipline selection uses contact-sheet checkboxes, Shift-click, and From/Through
controls. Ranges follow the selected sort within the filter; changing filters clears
the selection. Preview caption changes, identify replaced manual disciplines,
and retain manually edited captions. Roster suggestions must leave the full
discipline list available. Keep undetermined discipline distinct from **No event**.

Running albums offer their own races in place of the discipline list and label the
field **Race**. Show the placing option only when a named person has one, beside the
published rank and category, and leave it off by default. Imported races show
their published name next to the editable one.

Handball albums hide discipline controls. When a number fits players of both teams,
show each player with their team as a choice below the person; choosing one is an
unsaved correction like any other.

Subject drafts belong to each person, so selecting another face or subject never
discards them. One save applies all corrections atomically. Each subject has a
reversible Exclude/Include control for caption inclusion; keep its evidence and
face index intact. Preserve manually edited captions and offer the regenerated
caption explicitly.
Place identity fields directly below the selected person's row. Pin the photo's
Save and Approve/Unapprove controls to the bottom of the viewport, with room for
content to scroll above them. Hide them when the review is hidden or the mobile
contact sheet is open. Keep their dimensions stable across action states.

## Temporary face review

Face propagation has its own preview, matching-face highlights, photo selection,
and resulting captions. Keep confirmation controls visible while the list scrolls.
Already-named matches show a status. Eligible matches have checkboxes; tentative
name replacements need confirmation. Protected matches link to individual review.

Session closure or expiry removes the preview and geometry. Caption saves keep
the session; finishing review discards it. Reopening an album retains saved names
and captions without restoring face data.

## Administration

Place **Account**, **Administration**, and **Sign out** at the bottom of the
sidebar with matching widths. Show Administration only to administrators. Use
the same surfaces and typography for status rows, integrations, and numeric limits.

Integration panels start collapsed. Their headers show the configuration source,
state, unsaved changes, and connection errors. Collapsing preserves drafts and
navigation guards. Environment-managed connections have read-only fields and a
test action; editable connections use an explicit save. Never prefill a saved
password. Concurrent edits require a reload.

## Account forms

Caption name overrides belong to each account. Use explicit save and reload
actions, preserve drafts on errors, and combine their unsaved state with the
password form's state. Explain that rules affect generated text only. Caption
refresh is an explicit photo action, disabled with unsaved edits; preserve manual
captions and offer the updated suggestion before replacement.

Setup, sign-in, and registration share the compact login layout. Account creation
includes password confirmation and minimum-length guidance; errors stay near the
form. Invitation links are selectable and copyable, with expiry and revocation
beside the list. Registration policy has an explicit save and an unsaved-change
guard.

Two-factor methods live under **Account** in one list per kind. Adding or removing
one confirms the current password in an inline form. The second sign-in step keeps
the compact login layout, offers the code field and the passkey button the account
can use, and returns to sign-in. Show **Sign in with a passkey** only when the
browser supports passkeys. When an administrator requires two-factor
authentication, an account without a method sees only the setup screen and
**Sign out**; the workspace opens as soon as a method is added.

Ordinary users start imports with uploads and see no Chevereto controls. Private
workspace state is cleared on session rejection. Keep temporary face data out of
browser storage and screen-opening state.
