# Accounts and registration

Each account has a private workspace for its photos, rosters, and captions.
Administrators manage settings, invitations, registration, and Chevereto access.
They cannot browse other users' batches through the app. Server operators can
still access the underlying database and files.

Ordinary users can upload, analyze, and review photos. Chevereto imports,
connection settings, and publishing are available only to administrators.

## Create the first administrator

Start the deployment, then retrieve its one-time setup code:

```sh
docker compose --env-file .env.docker run --rm ops setup-code
```

Open Startnummer, enter the code, and choose a username and password. Usernames
use 3–64 letters, numbers, dots, underscores, or hyphens and are compared without
case. Passwords need at least 12 characters.

The first account becomes administrator. Setup is disabled once it exists;
concurrent requests cannot create several first administrators. The code is
available only through the local command while setup is incomplete. Share it
only with the person creating that account.

For a native installation, run `uv run --no-sync startnummer setup-code`.

## Invite a user

1. Open **Administration → Accounts and invitations**.
2. Enter an invitation label and an expiry in hours. The default is 48 hours;
   the allowed range is 1–168.
3. Choose **Create invitation link**, then **Copy link**.
4. Send the link privately to the person who should register.

The complete link is shown only when created. It creates one ordinary account
and cannot be reused after registration, expiry, or revocation. Invitations work
while public registration is closed. Use **Revoke invitation** to cancel a link;
creating another link does not cancel the old one.

## Open or close public registration

Under **Accounts and invitations**, change **Allow public registration** and
choose **Save registration**. Registration is closed by default.

Enabling it adds account creation to the sign-in page. Disabling it stops new
public sign-ups; existing accounts and unexpired invitations still work. New
accounts are ordinary users. This version has no SMTP delivery, email verification,
or forgotten-password flow.

## Change a password or revoke sessions

Open **Account** to change your password or choose **Sign out all sessions**.
Changing a password signs out other browsers and replaces the current session.
Ordinary **Sign out** ends only that browser's session. Administrators can also
use **Revoke sessions for…** in the account list.

These actions cancel that user's active analysis and discard temporary face data.
Saved albums and captions remain. The browser clears its workspace on the next
failed authentication check; open workspaces check every 30 seconds and when the
window regains focus. Offline browsers notice revocation when they reconnect.

Sessions expire after 12 hours. Session cookies are secure by default. Set
`STARTNUMMER_COOKIE_SECURE=0` only for local HTTP development. The setting accepts
`1` or `true` to enable secure cookies and `0` or `false` to disable them. Other
values stop startup with a configuration error. See
[authentication details](architecture.md#accounts-and-secrets) for password
storage, token handling, and rate limits.

Several failed sign-ins for the same username trigger a short wait, even when
they come from different addresses. The wait grows with repeated failures up to
one minute. A successful sign-in clears the username's failure streak. Each
source address can make up to 30 failed sign-ins in ten minutes across all API
instances.
If you see **Too many sign-in attempts**, wait the time shown before retrying.

## Add two-factor authentication

Open **Account → Two-factor authentication**. You can add several authenticator
apps and passkeys; add at least two so a lost phone doesn't lock you out.

To add an authenticator app such as Ente Auth:

1. Choose **Add authenticator app**, enter a name such as `Phone`, and confirm
   your current password.
2. Scan the QR code with the app. If you can't scan it, enter the key shown below
   the code.
3. Enter the 6-digit code from the app and choose **Add authenticator app**.

To add a passkey, choose **Add passkey**, enter a name, confirm your password,
and follow your browser's prompt. A passkey can be stored on the device, in a
password manager, on a phone, or on a security key.

From then on, signing in with your password asks for a code or a passkey under
**Confirm it's you**. **Sign in with a passkey** on the sign-in page skips the
password entirely.

Passkeys belong to the address you use to open Startnummer. They need HTTPS and
a hostname such as `startnummer.example.org`; `localhost` also works during
development. They do not work through an IP address, and a passkey created on one
hostname does not work on another. Authenticator apps work at any address.

To remove a method, choose **Remove…** next to it and confirm your password.
Removing a passkey here doesn't delete it from your device; delete it there too.

## Require two-factor authentication

Under **Administration → Accounts and invitations**, select **Require two-factor
authentication** and choose **Save two-factor settings**.

Accounts without an authenticator app or passkey, including yours, then see
**Protect your account** after signing in. They can only add a method or sign
out until they have one. This applies to new registrations, existing users at
their next sign-in, and browsers that are already signed in. While the policy is
on, nobody can remove their last method. The account list shows **Two-factor on**
or **No two-factor** for each user.

## Reset a user's two-factor authentication

When someone loses their devices, choose **Reset two-factor for…** next to their
account and confirm with your administrator password. This removes all of their
authenticator apps and passkeys and signs out their sessions. They sign in with
their password and, if two-factor authentication is required, add a new method.

Administrators can't reset their own methods in the app. If you lose yours, run
this on the server and sign in with your password:

```sh
docker compose --env-file .env.docker run --rm ops reset-second-factors USERNAME
```

For a native installation, run `uv run --no-sync startnummer reset-second-factors USERNAME`.

Authenticator app keys are encrypted with `STARTNUMMER_SESSION_SECRET`. If you
change that secret, existing authenticator apps stop working; reset them as above.
Passkeys are not affected.

## Recover a compromised user's account

1. Open **Administration → Accounts and invitations** and find the user.
2. Choose **Disable** to block sign-in and revoke all sessions immediately.
3. Verify who you are giving access back to. Choose **Reset password**, confirm
   with your administrator password, and set a new password for the user.
4. If the user had two-factor authentication, choose **Reset two-factor for…**.
   Someone with access may have added their own passkey, which signs in without
   the password.
5. Share the replacement privately and choose **Enable** when the user is ready.
   Ask them to choose their own password under **Account** after signing in.

Resetting a password also revokes all sessions. You can reset an active or
disabled user's password. The account keeps its albums, captions, and settings.
Administrators change their own passwords under **Account**.

Disabling an account or resetting its password also requests cancellation of
active analysis and removal of temporary face data. If the worker cannot confirm
cleanup, use **Revoke sessions for…** once the worker is reachable.

## Use an environment-configured account

To use the setup page, leave `STARTNUMMER_USERNAME` and `STARTNUMMER_PASSWORD`
unset on a new installation.

If both are already configured, Startnummer creates the administrator from those
credentials on first startup. Sign in once, then remove `STARTNUMMER_PASSWORD`
from server configuration and recreate the API. Make future password changes
under **Account**. Leaving the environment password configured does not override
the stored password.

This imports account credentials, not an older database schema. The first-release
baseline is revision `1`; older pre-release databases cannot be upgraded in place.
Use a fresh database, or [restore an archive](backups.md#test-a-recovery) into a
separate empty installation when you need to retain saved work.

## Recover an account

[Application archives](backups.md) preserve the username and original owner UUID,
but exclude password hashes, two-factor methods, sessions, invitations, and
registration policy.
Recovery requires an empty installation. Complete setup with the archived
username and a new password; that account becomes administrator of the recovered
installation. Archives cannot be merged into an existing multi-user deployment.

When using an old environment file for recovery, remove its legacy password or
retain the exact archived username. A mismatched legacy account is rejected
instead of creating an administrator without access to the recovered albums.
