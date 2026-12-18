"""Endpoints for authenticator apps, passkeys, and the second-factor policy."""

from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request, Response

from startnummer.adapters.db.accounts import Account
from startnummer.adapters.db.login_attempts import LoginThrottled
from startnummer.app.contracts import (
    AccountAccessResult,
    AdminConfirmation,
    AuthenticatorConfirmation,
    AuthenticatorSetup,
    PasskeyChallenge,
    PasskeyLogin,
    PasskeyRegistration,
    PasswordConfirmation,
    SecondFactorInfo,
    SecondFactorLogin,
    SecondFactorOverview,
    SecondFactorPolicy,
    SessionInfo,
)
from startnummer.app.second_factor import credential_id, relying_party

REJECTED = "That code or passkey was not accepted. Try again."


def second_factor_routes(app, authentication, *, session_user, administrator, signed_in, throttled, access_result):
    methods = authentication.second_factors
    Enrolling = Annotated[Account, Depends(session_user)]
    Admin = Annotated[Account, Depends(administrator)]

    def peer(request):
        # Uvicorn resolves the client address only from explicitly trusted proxies.
        return request.client.host if request.client else None

    def limited(request, kind, key, check):
        try:
            return authentication.attempt(kind, key, peer(request), check)
        except LoginThrottled as exc:
            raise HTTPException(
                429,
                f"Too many sign-in attempts. Try again in {exc.seconds} seconds.",
                headers={"Retry-After": str(exc.seconds)},
            ) from None

    def confirm_password(user, body, request):
        throttled(request, "password", 120)
        if authentication.login(user.username, body.password.get_secret_value()) is None:
            raise HTTPException(400, "The current password is incorrect")

    def party(request):
        return relying_party(request.headers.get("origin"))

    @app.post("/api/session/second-factor", response_model=SessionInfo)
    def second_factor_login(body: SecondFactorLogin, request: Request, response: Response):
        ticket = body.ticket.get_secret_value()
        user_id, pending = methods.pending_user(ticket)
        user = authentication.accounts.get(user_id)
        if user.disabled or authentication.credential_digest(user) != pending["credential"]:
            methods.finish_login(ticket)
            raise HTTPException(401, "Sign in again")

        def check():
            if body.code is not None:
                return methods.verify_code(user.id, body.code)
            if body.passkey is not None and pending.get("challenge"):
                return methods.verify_passkey(pending, body.passkey, party(request), user_id=user.id) == user.id
            return False

        if not limited(request, "second-factor", str(user.id), check):
            raise HTTPException(401, REJECTED)
        methods.finish_login(ticket)
        return signed_in(user, response)

    @app.post("/api/passkeys/login/options", response_model=PasskeyChallenge)
    def passkey_login_options(request: Request):
        throttled(request, "passkey-options", 120)
        ticket, options = methods.passkey_options(party(request), purpose="passkey-login")
        return {"ticket": ticket, "options": options}

    @app.post("/api/passkeys/login", response_model=SessionInfo)
    def passkey_login(body: PasskeyLogin, request: Request, response: Response):
        pending = methods.passkey_login(body.ticket.get_secret_value())
        current = party(request)

        def check():
            user_id = methods.verify_passkey(pending, body.credential, current)
            if user_id is None:
                return None
            user = authentication.accounts.get(user_id)
            return None if user.disabled or not user.credential_hash else user

        user = limited(request, "passkey", credential_id(body.credential) or "", check)
        if user is None:
            raise HTTPException(401, "This passkey was not accepted. Try again or sign in with your password.")
        return signed_in(user, response)

    @app.get("/api/account/second-factors", response_model=SecondFactorOverview)
    def overview(user: Enrolling):
        return methods.store.overview(user.id)

    @app.post("/api/account/authenticators/setup", response_model=AuthenticatorSetup)
    def start_authenticator(body: PasswordConfirmation, user: Enrolling, request: Request):
        confirm_password(user, body, request)
        return methods.start_authenticator(user)

    @app.post("/api/account/authenticators", response_model=SecondFactorInfo)
    def add_authenticator(body: AuthenticatorConfirmation, user: Enrolling, request: Request):
        throttled(request, "authenticator", 60)
        label = body.label.strip() or "Authenticator app"
        return methods.finish_authenticator(user, body.ticket.get_secret_value(), label, body.code)

    @app.delete("/api/account/authenticators/{factor_id}", response_model=SecondFactorOverview)
    def remove_authenticator(factor_id: UUID, body: PasswordConfirmation, user: Enrolling, request: Request):
        confirm_password(user, body, request)
        methods.store.remove(user.id, "totp", factor_id)
        return methods.store.overview(user.id)

    @app.post("/api/account/passkeys/setup", response_model=PasskeyChallenge)
    def start_passkey(body: PasswordConfirmation, user: Enrolling, request: Request):
        current = party(request)
        confirm_password(user, body, request)
        return methods.start_passkey(user, current)

    @app.post("/api/account/passkeys", response_model=SecondFactorInfo)
    def add_passkey(body: PasskeyRegistration, user: Enrolling, request: Request):
        label = body.label.strip() or "Passkey"
        return methods.finish_passkey(user, body.ticket.get_secret_value(), label, body.credential, party(request))

    @app.delete("/api/account/passkeys/{factor_id}", response_model=SecondFactorOverview)
    def remove_passkey(factor_id: UUID, body: PasswordConfirmation, user: Enrolling, request: Request):
        confirm_password(user, body, request)
        methods.store.remove(user.id, "passkey", factor_id)
        return methods.store.overview(user.id)

    @app.put("/api/admin/second-factor-policy", response_model=SecondFactorPolicy)
    def second_factor_policy(body: SecondFactorPolicy, user: Admin):
        return authentication.accounts.set_second_factor_policy(body.revision, body.second_factor_required)

    @app.delete("/api/admin/users/{user_id}/second-factors", response_model=AccountAccessResult)
    def reset_second_factors(user_id: UUID, body: AdminConfirmation, user: Admin, request: Request):
        throttled(request, "admin-password", 20)
        if not user.credential_hash or not authentication.verify(
            user.credential_hash, body.administrator_password.get_secret_value()
        ):
            raise HTTPException(400, "The administrator password is incorrect")
        target = authentication.accounts.reset_second_factors(user_id, admin=user)
        return access_result(target, clear=True)
