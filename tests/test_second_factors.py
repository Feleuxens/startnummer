"""Authenticator apps, passkeys, enforcement, and administrator recovery."""

import base64
import hashlib
import json
import os
import time
from uuid import UUID, uuid4

import pytest

pytest.importorskip("webauthn")

import cbor2
import pyotp
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from startnummer.adapters.db.schema import Base, PasskeyRow, SessionRow, TotpFactorRow
from startnummer.adapters.db.store import Store
from startnummer.adapters.face.sessions import FaceSessions
from startnummer.app.api import create_app
from startnummer.app.second_factor import matching_step, relying_party
from startnummer.app.settings import Settings
from startnummer.core.batch import WorkflowError

ORIGIN = "http://localhost"
HEADERS = {"X-Requested-With": "Startnummer", "Origin": ORIGIN}
PASSWORD = "synthetic-account-password"


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Authenticator:
    """A software passkey provider that signs like a platform authenticator."""

    def __init__(self, rp_id="localhost"):
        self.rp_id = rp_id
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = os.urandom(32)
        self.count = 0
        self.user_handle = None

    def _auth_data(self, flags, extra=b""):
        self.count += 1
        rp_hash = hashlib.sha256(self.rp_id.encode()).digest()
        return rp_hash + bytes([flags]) + self.count.to_bytes(4, "big") + extra

    def _client_data(self, kind, options, origin):
        return json.dumps({"type": kind, "challenge": options["challenge"], "origin": origin}).encode()

    def create(self, options, origin=ORIGIN):
        self.user_handle = options["user"]["id"]
        numbers = self.key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: numbers.x.to_bytes(32, "big"), -3: numbers.y.to_bytes(32, "big")})
        attested = bytes(16) + len(self.credential_id).to_bytes(2, "big") + self.credential_id + cose
        # User present, user verified, attested credential data.
        auth_data = self._auth_data(0x45, attested)
        client_data = self._client_data("webauthn.create", options, origin)
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        return {
            "id": b64(self.credential_id),
            "rawId": b64(self.credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": b64(client_data),
                "attestationObject": b64(attestation),
                "transports": ["internal", "hybrid"],
            },
            "clientExtensionResults": {},
        }

    def get(self, options, origin=ORIGIN, *, verified=True):
        auth_data = self._auth_data(0x05 if verified else 0x01)
        client_data = self._client_data("webauthn.get", options, origin)
        signature = self.key.sign(auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256()))
        return {
            "id": b64(self.credential_id),
            "rawId": b64(self.credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": b64(client_data),
                "authenticatorData": b64(auth_data),
                "signature": b64(signature),
                "userHandle": self.user_handle,
            },
            "clientExtensionResults": {},
        }


@pytest.fixture
def app(tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "factors.db"), connect_args={"timeout": 15})
    Base.metadata.create_all(engine)
    settings = Settings(
        database_url=str(engine.url),
        blob_root=tmp_path / "photos",
        password="",
        session_secret="s" * 32,
        worker_secret="w" * 32,
        cookie_secure=False,
        owner_id=uuid4(),
    )
    yield create_app(settings, store=Store(engine), sessions=FaceSessions())
    engine.dispose()


def browser(app):
    return TestClient(app, base_url=ORIGIN, headers=HEADERS)


def administrator(app):
    admin = browser(app)
    code = app.state.authentication.setup_code()
    response = admin.post("/api/auth/setup", json={"username": "admin", "password": PASSWORD, "code": code})
    assert response.status_code == 200, response.text
    return admin


def member(app, admin, username="athlete"):
    token = admin.post("/api/admin/invitations", json={"label": "Synthetic", "hours": 1}).json()["token"]
    user = browser(app)
    response = user.post("/api/auth/register", json={"username": username, "password": PASSWORD, "invitation": token})
    assert response.status_code == 200, response.text
    return user


def add_authenticator(client, label="Phone"):
    setup = client.post("/api/account/authenticators/setup", json={"password": PASSWORD})
    assert setup.status_code == 200, setup.text
    body = setup.json()
    assert body["uri"].startswith("otpauth://totp/Startnummer:") and body["qr_code"].startswith("data:image/svg+xml")
    totp = pyotp.TOTP(body["secret"])
    added = client.post(
        "/api/account/authenticators", json={"ticket": body["ticket"], "label": label, "code": totp.now()}
    )
    assert added.status_code == 200, added.text
    return totp, added.json()


def add_passkey(client, label="Laptop"):
    setup = client.post("/api/account/passkeys/setup", json={"password": PASSWORD})
    assert setup.status_code == 200, setup.text
    options = setup.json()["options"]
    assert options["rp"]["id"] == "localhost"
    assert options["authenticatorSelection"]["residentKey"] == "required"
    device = Authenticator()
    added = client.post(
        "/api/account/passkeys",
        json={"ticket": setup.json()["ticket"], "label": label, "credential": device.create(options)},
    )
    assert added.status_code == 200, added.text
    return device, added.json()


def next_code(totp):
    """A code for the following time step, which the server accepts as clock drift."""
    return totp.at(time.time() + 30)


def password_login(client, username):
    response = client.post("/api/session", json={"username": username, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return response.json()


def test_authenticator_app_is_required_after_password_and_codes_cannot_be_replayed(app):
    admin = administrator(app)
    user = member(app, admin)
    totp, factor = add_authenticator(user)
    assert factor["kind"] == "totp" and factor["label"] == "Phone"

    visitor = browser(app)
    pending = password_login(visitor, "athlete")
    assert pending["session"] is None and visitor.cookies.get("startnummer_session") is None
    prompt = pending["second_factor"]
    assert prompt["totp"] and prompt["passkey_options"] is None
    assert visitor.get("/api/session").status_code == 401

    wrong = visitor.post("/api/session/second-factor", json={"ticket": prompt["ticket"], "code": "000000"})
    assert wrong.status_code == 401
    code = next_code(totp)
    response = visitor.post("/api/session/second-factor", json={"ticket": prompt["ticket"], "code": code})
    assert response.status_code == 200, response.text
    assert visitor.get("/api/session").json()["username"] == "athlete"
    # The ticket is single-use, and so is each code.
    again = visitor.post("/api/session/second-factor", json={"ticket": prompt["ticket"], "code": code})
    assert again.status_code == 400

    other = browser(app)
    ticket = password_login(other, "athlete")["second_factor"]["ticket"]
    replay = other.post("/api/session/second-factor", json={"ticket": ticket, "code": code})
    assert replay.status_code == 401
    assert other.get("/api/session").status_code == 401


def test_repeated_wrong_codes_are_throttled(app):
    admin = administrator(app)
    user = member(app, admin)
    add_authenticator(user)
    visitor = browser(app)
    ticket = password_login(visitor, "athlete")["second_factor"]["ticket"]
    statuses = [
        visitor.post("/api/session/second-factor", json={"ticket": ticket, "code": "000000"}).status_code
        for _ in range(6)
    ]
    assert statuses[:5] == [401] * 5 and statuses[5] == 429


def test_secrets_are_encrypted_and_setup_requires_the_password(app):
    admin = administrator(app)
    assert admin.post("/api/account/authenticators/setup", json={"password": "wrong-password"}).status_code == 400
    assert admin.post("/api/account/passkeys/setup", json={"password": "wrong-password"}).status_code == 400
    totp, _ = add_authenticator(admin)
    with Session(app.state.authentication.accounts.engine) as db:
        stored = db.scalar(select(TotpFactorRow.secret))
    assert totp.secret not in stored


def test_users_can_keep_several_methods_and_remove_them(app):
    admin = administrator(app)
    add_authenticator(admin, "Phone")
    add_authenticator(admin, "Tablet")
    _, first = add_passkey(admin, "Laptop")
    add_passkey(admin, "Security key")
    overview = admin.get("/api/account/second-factors").json()
    assert [item["label"] for item in overview["authenticators"]] == ["Phone", "Tablet"]
    assert [item["label"] for item in overview["passkeys"]] == ["Laptop", "Security key"]
    assert not overview["required"]

    path = f"/api/account/passkeys/{first['id']}"
    assert admin.request("DELETE", path, json={"password": "wrong-password"}).status_code == 400
    removed = admin.request("DELETE", path, json={"password": PASSWORD})
    assert removed.status_code == 200
    assert [item["label"] for item in removed.json()["passkeys"]] == ["Security key"]
    assert admin.request("DELETE", path, json={"password": PASSWORD}).status_code == 404
    for item in removed.json()["authenticators"]:
        response = admin.request("DELETE", f"/api/account/authenticators/{item['id']}", json={"password": PASSWORD})
        assert response.status_code == 200
    assert admin.get("/api/account/second-factors").json()["authenticators"] == []


def test_passkey_signs_in_without_a_password_and_completes_a_password_sign_in(app):
    admin = administrator(app)
    user = member(app, admin)
    device, _ = add_passkey(user)

    visitor = browser(app)
    challenge = visitor.post("/api/passkeys/login/options").json()
    assert challenge["options"]["userVerification"] == "required"
    assert challenge["options"].get("allowCredentials", []) == []
    response = visitor.post(
        "/api/passkeys/login", json={"ticket": challenge["ticket"], "credential": device.get(challenge["options"])}
    )
    assert response.status_code == 200, response.text
    assert response.json()["username"] == "athlete"
    assert visitor.get("/api/session").status_code == 200
    # A challenge is single-use.
    replay = visitor.post(
        "/api/passkeys/login", json={"ticket": challenge["ticket"], "credential": device.get(challenge["options"])}
    )
    assert replay.status_code == 400

    # Without user verification a passkey cannot replace the password.
    challenge = browser(app).post("/api/passkeys/login/options").json()
    unverified = browser(app).post(
        "/api/passkeys/login",
        json={"ticket": challenge["ticket"], "credential": device.get(challenge["options"], verified=False)},
    )
    assert unverified.status_code == 401

    second = browser(app)
    prompt = password_login(second, "athlete")["second_factor"]
    assert not prompt["totp"]
    allowed = prompt["passkey_options"]["allowCredentials"]
    assert [item["id"] for item in allowed] == [b64(device.credential_id)]
    response = second.post(
        "/api/session/second-factor",
        json={"ticket": prompt["ticket"], "passkey": device.get(prompt["passkey_options"])},
    )
    assert response.status_code == 200, response.text
    with Session(app.state.authentication.accounts.engine) as db:
        assert db.scalar(select(PasskeyRow.sign_count)) == device.count


def test_passkeys_reject_other_origins_and_disabled_accounts(app):
    admin = administrator(app)
    user = member(app, admin)
    device, _ = add_passkey(user)

    challenge = browser(app).post("/api/passkeys/login/options").json()
    forged = device.get(challenge["options"], origin="https://phishing.example")
    assert (
        browser(app).post("/api/passkeys/login", json={"ticket": challenge["ticket"], "credential": forged}).status_code
        == 401
    )

    athlete = next(item for item in admin.get("/api/admin/accounts").json()["users"] if item["username"] == "athlete")
    assert admin.put(f"/api/admin/users/{athlete['id']}/access", json={"disabled": True}).status_code == 200
    challenge = browser(app).post("/api/passkeys/login/options").json()
    response = browser(app).post(
        "/api/passkeys/login", json={"ticket": challenge["ticket"], "credential": device.get(challenge["options"])}
    )
    assert response.status_code == 401


def test_enforcement_restricts_new_and_existing_users_until_they_add_a_method(app):
    admin = administrator(app)
    existing = member(app, admin, "existing")
    revision = admin.get("/api/admin/accounts").json()["revision"]
    # Registration and second-factor settings share one revision.
    assert admin.put("/api/admin/registration", json={"revision": revision, "registration_enabled": False}).is_success
    stale = admin.put("/api/admin/second-factor-policy", json={"revision": revision, "second_factor_required": True})
    assert stale.status_code == 409
    current = {"revision": revision + 1, "second_factor_required": True}
    response = admin.put("/api/admin/second-factor-policy", json=current)
    assert response.status_code == 200 and response.json() == {"revision": revision + 2, "second_factor_required": True}

    # Existing sessions and the next sign-in are limited to enrollment.
    assert admin.get("/api/session").json()["second_factor_setup_required"]
    assert admin.get("/api/batches").status_code == 403
    assert admin.get("/api/admin/accounts").status_code == 403
    session = password_login(browser(app), "existing")["session"]
    assert session["second_factor_setup_required"]
    assert existing.get("/api/batches").status_code == 403

    add_authenticator(admin)
    assert not admin.get("/api/session").json()["second_factor_setup_required"]
    assert admin.get("/api/batches").status_code == 200
    accounts = admin.get("/api/admin/accounts").json()
    assert accounts["second_factor_required"]
    assert {user["username"]: user["second_factor"] for user in accounts["users"]} == {
        "admin": True,
        "existing": False,
    }

    newcomer = member(app, admin, "newcomer")
    assert newcomer.get("/api/session").json()["second_factor_setup_required"]
    assert newcomer.get("/api/batches").status_code == 403
    _, passkey = add_passkey(newcomer)
    assert newcomer.get("/api/batches").status_code == 200
    # The last method cannot be removed while the policy requires one.
    response = newcomer.request("DELETE", f"/api/account/passkeys/{passkey['id']}", json={"password": PASSWORD})
    assert response.status_code == 409
    assert newcomer.get("/api/account/second-factors").json()["required"]


def test_administrator_reset_removes_methods_and_sessions(app):
    admin = administrator(app)
    user = member(app, admin)
    add_authenticator(user)
    add_passkey(user)
    athlete = next(item for item in admin.get("/api/admin/accounts").json()["users"] if item["username"] == "athlete")
    path = f"/api/admin/users/{athlete['id']}/second-factors"

    assert user.request("DELETE", path, json={"administrator_password": PASSWORD}).status_code == 403
    assert admin.request("DELETE", path, json={"administrator_password": "wrong-password"}).status_code == 400
    response = admin.request("DELETE", path, json={"administrator_password": PASSWORD})
    assert response.status_code == 200 and response.json()["review_cleared"]
    assert user.get("/api/session").status_code == 401
    with Session(app.state.authentication.accounts.engine) as db:
        for table in (TotpFactorRow, PasskeyRow):
            assert db.scalar(select(func.count()).select_from(table)) == 0
        assert (
            db.scalar(select(func.count()).select_from(SessionRow).where(SessionRow.user_id == UUID(athlete["id"])))
            == 0
        )
    assert password_login(browser(app), "athlete")["session"]["username"] == "athlete"

    me = next(item for item in admin.get("/api/admin/accounts").json()["users"] if item["username"] == "admin")
    own = admin.request(
        "DELETE", f"/api/admin/users/{me['id']}/second-factors", json={"administrator_password": PASSWORD}
    )
    assert own.status_code == 400


def test_command_line_reset_recovers_an_administrator(app):
    admin = administrator(app)
    add_authenticator(admin)
    accounts = app.state.authentication.accounts
    accounts.reset_second_factors(accounts.find("ADMIN")[0].id)
    assert admin.get("/api/session").status_code == 401
    assert password_login(browser(app), "admin")["session"]["is_admin"]


def test_codes_allow_one_step_of_clock_drift():
    secret = pyotp.random_base32()
    totp = pyotp.TOTP(secret)
    now = 1_800_000_000
    step = now // 30
    assert matching_step(secret, totp.at(now), -1, at=now) == step
    assert matching_step(secret, totp.at(now - 30), -1, at=now) == step - 1
    assert matching_step(secret, totp.at(now + 30), -1, at=now) == step + 1
    assert matching_step(secret, totp.at(now - 60), -1, at=now) is None
    assert matching_step(secret, totp.at(now), step, at=now) is None


@pytest.mark.parametrize(
    "origin", ["http://startnummer.example.org", "https://192.168.1.10", "https://[::1]:8000", None]
)
def test_passkeys_need_a_secure_hostname(origin):
    with pytest.raises(WorkflowError):
        relying_party(origin)
    assert relying_party("https://startnummer.example.org").id == "startnummer.example.org"
    assert relying_party("http://localhost:4321").origin == "http://localhost:4321"
