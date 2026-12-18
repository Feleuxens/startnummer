"""Authenticator apps, passkeys, and single-use authentication challenges."""

from datetime import timedelta
from uuid import uuid4

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from startnummer.adapters.db.accounts import utc
from startnummer.adapters.db.schema import AuthChallengeRow, InstanceRow, PasskeyRow, TotpFactorRow, UserRow
from startnummer.core.batch import Conflict, Missing, now

CHALLENGE_LIFETIME = timedelta(minutes=5)
MAX_FACTORS = 20


def summary(row, kind):
    return {
        "id": row.id,
        "kind": kind,
        "label": row.label,
        "created_at": utc(row.created_at),
        "last_used_at": utc(row.last_used_at) if row.last_used_at else None,
    }


class SecondFactors:
    def __init__(self, accounts):
        self.accounts = accounts
        self.engine = accounts.engine

    def overview(self, user_id):
        with Session(self.engine) as db:
            config = db.get(InstanceRow, 1)
            return {
                "required": bool(config and config.second_factor_required),
                "authenticators": [
                    summary(row, "totp")
                    for row in db.scalars(
                        select(TotpFactorRow).where(TotpFactorRow.user_id == user_id).order_by(TotpFactorRow.created_at)
                    )
                ],
                "passkeys": [
                    summary(row, "passkey")
                    for row in db.scalars(
                        select(PasskeyRow).where(PasskeyRow.user_id == user_id).order_by(PasskeyRow.created_at)
                    )
                ],
            }

    def has_any(self, user_id):
        with Session(self.engine) as db:
            return bool(self._count(db, user_id))

    @staticmethod
    def _count(db, user_id):
        return sum(
            db.scalar(select(func.count()).select_from(table).where(table.user_id == user_id))
            for table in (TotpFactorRow, PasskeyRow)
        )

    def _enrollable(self, db, user_id):
        user = db.get(UserRow, user_id)
        if user is None or user.disabled:
            raise Conflict("The account is disabled")
        if self._count(db, user_id) >= MAX_FACTORS:
            raise Conflict(f"Remove an authenticator app or passkey before adding more than {MAX_FACTORS}")

    # Authenticator apps

    def authenticators(self, user_id):
        with Session(self.engine) as db:
            return [
                (row.id, row.secret, row.last_step)
                for row in db.scalars(select(TotpFactorRow).where(TotpFactorRow.user_id == user_id))
            ]

    def add_authenticator(self, user_id, label, secret, step):
        with self.accounts.write() as db:
            self._enrollable(db, user_id)
            row = TotpFactorRow(
                id=uuid4(), user_id=user_id, label=label, secret=secret, last_step=step, created_at=now()
            )
            db.add(row)
            return summary(row, "totp")

    def accept_step(self, factor_id, step):
        """Record a used time step. False means the code was already used."""
        with self.accounts.write() as db:
            result = db.execute(
                update(TotpFactorRow)
                .where(TotpFactorRow.id == factor_id, TotpFactorRow.last_step < step)
                .values(last_step=step, last_used_at=now())
            )
            return result.rowcount == 1

    # Passkeys

    def passkeys(self, user_id):
        with Session(self.engine) as db:
            return [
                {"credential_id": row.credential_id, "transports": row.transports}
                for row in db.scalars(select(PasskeyRow).where(PasskeyRow.user_id == user_id))
            ]

    def passkey(self, credential_id):
        with Session(self.engine) as db:
            row = db.scalar(select(PasskeyRow).where(PasskeyRow.credential_id == credential_id))
            if row is None:
                return None
            return {"user_id": row.user_id, "public_key": row.public_key, "sign_count": row.sign_count}

    def add_passkey(self, user_id, label, credential_id, public_key, sign_count, transports):
        with self.accounts.write() as db:
            self._enrollable(db, user_id)
            if db.scalar(select(PasskeyRow.id).where(PasskeyRow.credential_id == credential_id)):
                raise Conflict("This passkey is already registered")
            row = PasskeyRow(
                id=uuid4(),
                user_id=user_id,
                label=label,
                credential_id=credential_id,
                public_key=public_key,
                sign_count=sign_count,
                transports=transports,
                created_at=now(),
            )
            db.add(row)
            return summary(row, "passkey")

    def accept_passkey(self, credential_id, sign_count):
        with self.accounts.write() as db:
            db.execute(
                update(PasskeyRow)
                .where(PasskeyRow.credential_id == credential_id)
                .values(sign_count=sign_count, last_used_at=now())
            )

    def remove(self, user_id, kind, factor_id):
        table = TotpFactorRow if kind == "totp" else PasskeyRow
        with self.accounts.write() as db:
            row = db.get(table, factor_id)
            if row is None or row.user_id != user_id:
                raise Missing("This sign-in method no longer exists")
            config = db.get(InstanceRow, 1)
            if config.second_factor_required and self._count(db, user_id) <= 1:
                raise Conflict("Two-factor authentication is required. Add another method before removing this one")
            db.delete(row)

    # Challenges

    def issue_challenge(self, token_hash, purpose, value, user_id=None):
        with self.accounts.write() as db:
            stamp = now()
            db.execute(
                delete(AuthChallengeRow)
                .where(AuthChallengeRow.expires_at <= stamp)
                .execution_options(synchronize_session=False)
            )
            if user_id is not None:
                # One pending ceremony of each kind per account.
                db.execute(
                    delete(AuthChallengeRow)
                    .where(AuthChallengeRow.user_id == user_id, AuthChallengeRow.purpose == purpose)
                    .execution_options(synchronize_session=False)
                )
            db.add(
                AuthChallengeRow(
                    token_hash=token_hash,
                    purpose=purpose,
                    user_id=user_id,
                    value=value,
                    expires_at=stamp + CHALLENGE_LIFETIME,
                )
            )

    def challenge(self, token_hash, purpose, *, consume=False):
        """Return (user_id, value) for an unexpired challenge, or None."""
        with self.accounts.write() as db:
            row = db.get(AuthChallengeRow, token_hash)
            if row is None or row.purpose != purpose:
                return None
            found = (row.user_id, row.value) if utc(row.expires_at) > now() else None
            if consume or found is None:
                db.delete(row)
            return found

    def discard_challenge(self, token_hash):
        with self.accounts.write() as db:
            db.execute(delete(AuthChallengeRow).where(AuthChallengeRow.token_hash == token_hash))
