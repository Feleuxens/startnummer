# Connect Leafshutter

Startnummer imports Leafshutter albums, updates the descriptions of their photos,
and adds photos that aren't in Leafshutter yet, through Leafshutter's API. It needs the gallery URL and an API token. Only the
administrator can use this connection.

## Create an API token

1. Sign in to Leafshutter as the **owner of the albums** you want to caption, or as
   an admin.
2. Open **Settings → Profile → API tokens**.
3. Enter a **Name** such as `Startnummer`.
4. Choose these **Scopes**:

   | Scope             | What Startnummer does with it                         |
   | ----------------- | ----------------------------------------------------- |
   | `albums:read`     | Reads albums, photos, and their descriptions          |
   | `albums:write`    | Updates descriptions                                  |
   | `media:originals` | Downloads the original files, with their capture time |
   | `media:upload`    | Adds photos that aren't in Leafshutter yet (optional) |

5. Choose **Create token** and copy the value that starts with `lsh_`. Leafshutter
   shows it only once.

The originals contain every metadata field, including GPS positions that the album
may hide from visitors. Startnummer keeps them with its own copy of the album, like
uploaded photos.

Use a token of the album owner. Leafshutter gives originals only to the album's
owner and to admins. For an album that is only shared with the token's user, the
import stops with "Could not download the original". Create the token as the owner
instead.

## Configure the connection in Administration

1. Check that `STARTNUMMER_INTEGRATION_KEY` is set on the API. The
   [Docker quick start](docker.md#2-set-passwords-and-secrets) generates this key.
2. Sign in to Startnummer and open **Administration → Configured integrations →
   Leafshutter**.
3. Enter the **Gallery URL**, such as `https://photos.example.org`, and paste the
   **API token**.
4. Choose **Test connection**. You should see "Token and scopes verified. No
   descriptions were written."
5. Choose **Save connection**.

To change the URL later, leave **API token** blank to keep the saved token. The
browser never receives it.

If you revoke the token in Leafshutter, imports and publishing fail with
"Leafshutter refused the API token". Create a new token and save it here; saved
albums keep working with it.

## Import an album

In **New batch**, choose **Gallery album** and paste the album's address from your
browser, such as `https://photos.example.org/a/stadtlauf-2026`. An address with an
unlisted link (`…/a/stadtlauf-2026~…`) or of a single photo works too.

Startnummer imports the album's processed photos. Videos and photos that Leafshutter
is still processing are skipped; import again once they are ready.

## Publish photos to Leafshutter

Albums imported from Leafshutter publish back to it. To publish uploaded photos or
a Chevereto album, choose **Preview Apply → Change gallery → Leafshutter**. New
photos go to a new album or to one you choose. This needs the `media:upload`
scope. See [Publish to another gallery](review.md#publish-to-another-gallery).

Without `media:upload`, Apply stops with "Leafshutter refused the upload; check
the token's media:upload scope". Create a token with that scope and save it in
Administration.

## Configure the connection through the environment

Set both values in `.env.docker` or the native API's environment:

```dotenv
STARTNUMMER_LEAFSHUTTER_URL=https://photos.example.org
STARTNUMMER_LEAFSHUTTER_TOKEN=lsh_…
```

The panel will show **Managed by environment** and its fields will be read-only.
Setting either variable selects this mode, including an empty or incomplete value.
Removing both variables reactivates a saved connection.

The API container must reach the gallery URL. The worker needs no gallery access.

## How publishing stays safe

Each imported photo remembers its Leafshutter photo and album. When you apply a
description, Leafshutter changes it only if it is still the description Startnummer
read. If someone edited it in Leafshutter in the meantime, the photo shows a
conflict instead, and nothing is overwritten. See
[Review an album](review.md#5-apply-to-the-gallery) for resolving
conflicts.

New photos are safe to retry. Each upload carries an ID of its publication, so
Leafshutter never makes a second photo for it, even after an interrupted upload. A
photo that is already in the album with the same file is reused and compared like
any other.

An API token works only on the Leafshutter installation that issued it, so a saved
album can't be redirected to another gallery by changing the URL.

[Application backups](backups.md) exclude the connection and its token. Save the
connection again after restoring.
