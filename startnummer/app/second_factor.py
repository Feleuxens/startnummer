"""Authenticator-app codes and passkey ceremonies on top of password accounts."""

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass
from ipaddress import ip_address
from urllib.parse import urlparse

import pyotp
import segno
from cryptography.fernet import Fernet, InvalidToken
from webauthn import (
    base64url_to_bytes,
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import bytes_to_base64url, parse_authentication_credential_json
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from startnummer.adapters.db.second_factors import SecondFactors
from startnummer.core.batch import WorkflowError

ISSUER = "Startnummer"
CODE = re.compile(r"\d{6}")
TOTP_STEP = 30


class SecondFactorRejected(WorkflowError):
    pass


@dataclass(frozen=True)
class RelyingParty:
    id: str
    origin: str


def relying_party(origin):
    """Passkeys belong to the hostname the browser uses for this installation."""
    parsed = urlparse(origin or "")
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise WorkflowError("Passkeys need a browser request from this installation's address")
    try:
        ip_address(parsed.hostname)
    except ValueError:
        pass
    else:
        raise WorkflowError("Passkeys need a hostname such as startnummer.example.org, not an IP address")
    if parsed.scheme != "https" and parsed.hostname != "localhost":
        raise WorkflowError("Passkeys need HTTPS, or localhost during development")
    return RelyingParty(parsed.hostname, f"{parsed.scheme}://{parsed.netloc}")


def normalized_code(code):
    code = re.sub(r"\s", "", code or "")
    return code if CODE.fullmatch(code) else None


def credential_id(credential):
    try:
        return bytes_to_base64url(parse_authentication_credential_json(credential).raw_id)
    except (WebAuthnException, TypeError, ValueError, KeyError):
        return None


class SecondFactorMethods:
    def __init__(self, accounts, session_secret, digest):
        self.store = SecondFactors(accounts)
        self.digest = digest
        key = hmac.new(session_secret.encode(), b"startnummer:totp-secret", hashlib.sha256).digest()
        self.fernet = Fernet(base64.urlsafe_b64encode(key))

    def _ticket(self, purpose, value, user_id=None):
        ticket = secrets.token_urlsafe(32)
        self.store.issue_challenge(self.digest(ticket, "challenge"), purpose, json.dumps(value), user_id)
        return ticket

    def _claim(self, ticket, purpose, *, consume=False):
        found = self.store.challenge(self.digest(ticket or "", "challenge"), purpose, consume=consume)
        if found is None:
            raise SecondFactorRejected("This step expired. Start again.")
        user_id, value = found
        return user_id, json.loads(value)

    # Authenticator apps

    def start_authenticator(self, user):
        secret = pyotp.random_base32()
        uri = pyotp.TOTP(secret).provisioning_uri(name=user.username, issuer_name=ISSUER)
        ticket = self._ticket("totp-setup", {"secret": self.fernet.encrypt(secret.encode()).decode()}, user.id)
        qr = segno.make(uri, error="m").svg_data_uri(scale=5, border=3, dark="#111", light="#fff")
        return {"ticket": ticket, "secret": secret, "uri": uri, "qr_code": qr}

    def finish_authenticator(self, user, ticket, label, code):
        user_id, value = self._claim(ticket, "totp-setup")
        if user_id != user.id:
            raise SecondFactorRejected("This step expired. Start again.")
        secret = self.fernet.decrypt(value["secret"].encode()).decode()
        step = matching_step(secret, normalized_code(code), -1)
        if step is None:
            raise SecondFactorRejected("That code does not match. Check the time on your device and try again.")
        self.store.discard_challenge(self.digest(ticket, "challenge"))
        return self.store.add_authenticator(user.id, label, value["secret"], step)

    def verify_code(self, user_id, code):
        code = normalized_code(code)
        if code is None:
            return False
        for factor_id, encrypted, last_step in self.store.authenticators(user_id):
            try:
                secret = self.fernet.decrypt(encrypted.encode()).decode()
            except InvalidToken:
                continue  # Saved with another session secret; an administrator must reset it.
            step = matching_step(secret, code, last_step)
            if step is not None and self.store.accept_step(factor_id, step):
                return True
        return False

    # Passkeys

    def start_passkey(self, user, party):
        options = generate_registration_options(
            rp_id=party.id,
            rp_name=ISSUER,
            user_name=user.username,
            user_id=user.id.bytes,
            exclude_credentials=self._descriptors(user.id),
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
        )
        ticket = self._ticket(
            "passkey-setup",
            {"challenge": bytes_to_base64url(options.challenge), "rp": party.id, "origin": party.origin},
            user.id,
        )
        return {"ticket": ticket, "options": json.loads(options_to_json(options))}

    def finish_passkey(self, user, ticket, label, credential, party):
        user_id, value = self._claim(ticket, "passkey-setup", consume=True)
        if user_id != user.id or (value["rp"], value["origin"]) != (party.id, party.origin):
            raise SecondFactorRejected("This step expired. Start again.")
        try:
            verified = verify_registration_response(
                credential=credential,
                expected_challenge=base64url_to_bytes(value["challenge"]),
                expected_rp_id=party.id,
                expected_origin=party.origin,
                require_user_verification=True,
            )
        except (WebAuthnException, TypeError, ValueError, KeyError):
            raise SecondFactorRejected("The passkey could not be verified. Try again.") from None
        transports = credential.get("response", {}).get("transports") or []
        return self.store.add_passkey(
            user.id,
            label,
            bytes_to_base64url(verified.credential_id),
            verified.credential_public_key,
            verified.sign_count,
            [str(item) for item in transports if isinstance(item, str)][:8],
        )

    def _descriptors(self, user_id):
        known = {item.value for item in AuthenticatorTransport}
        return [
            PublicKeyCredentialDescriptor(
                id=base64url_to_bytes(item["credential_id"]),
                transports=[AuthenticatorTransport(value) for value in item["transports"] if value in known],
            )
            for item in self.store.passkeys(user_id)
        ]

    def passkey_options(self, party, *, purpose, user_id=None, extra=None):
        """Options for signing in with a passkey; user_id limits them to that account."""
        options = generate_authentication_options(
            rp_id=party.id,
            allow_credentials=self._descriptors(user_id) if user_id else [],
            user_verification=UserVerificationRequirement.REQUIRED
            if user_id is None
            else UserVerificationRequirement.PREFERRED,
        )
        value = {"challenge": bytes_to_base64url(options.challenge), "rp": party.id, "origin": party.origin}
        ticket = self._ticket(purpose, {**value, **(extra or {})}, user_id)
        return ticket, json.loads(options_to_json(options))

    def verify_passkey(self, value, credential, party, *, user_id=None):
        """Return the account that owns a valid assertion, or None."""
        if (value.get("rp"), value.get("origin")) != (party.id, party.origin):
            return None
        identity = credential_id(credential)
        stored = self.store.passkey(identity) if identity else None
        if stored is None or (user_id is not None and stored["user_id"] != user_id):
            return None
        try:
            verified = verify_authentication_response(
                credential=credential,
                expected_challenge=base64url_to_bytes(value["challenge"]),
                expected_rp_id=party.id,
                expected_origin=party.origin,
                credential_public_key=stored["public_key"],
                credential_current_sign_count=stored["sign_count"],
                require_user_verification=user_id is None,
            )
        except (WebAuthnException, TypeError, ValueError, KeyError):
            return None
        self.store.accept_passkey(identity, verified.new_sign_count)
        return stored["user_id"]

    # Pending password sign-ins

    def pending_login(self, user, password_digest, party):
        prompt = {"totp": False, "passkey_options": None}
        value = {"credential": password_digest}
        if any(True for _ in self.store.authenticators(user.id)):
            prompt["totp"] = True
        if party is not None and self.store.passkeys(user.id):
            ticket, prompt["passkey_options"] = self.passkey_options(
                party, purpose="login", user_id=user.id, extra=value
            )
            return {**prompt, "ticket": ticket}
        return {**prompt, "ticket": self._ticket("login", value, user.id)}

    def pending_user(self, ticket):
        return self._claim(ticket, "login")

    def passkey_login(self, ticket):
        return self._claim(ticket, "passkey-login", consume=True)[1]

    def finish_login(self, ticket):
        self.store.discard_challenge(self.digest(ticket, "challenge"))


def matching_step(secret, code, last_step, *, at=None):
    """Accept the current code and one step of clock drift in either direction."""
    if code is None:
        return None
    totp = pyotp.TOTP(secret)
    current = int((time.time() if at is None else at) // TOTP_STEP)
    for step in (current - 1, current, current + 1):
        if step > last_step and hmac.compare_digest(totp.generate_otp(step), code):
            return step
    return None
