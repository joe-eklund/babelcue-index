"""Signing in with a passkey. The first one is added with a link made on the server."""

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, Request
from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from webauthn import (
    base64url_to_bytes,
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from app.config import get_settings
from app.models import Passkey, Token

COOKIE = "session"
SETUP_MINUTES = 30
VERIFIED = UserVerificationRequirement.REQUIRED


def _hash(value: bytes) -> bytes:
    return hashlib.sha256(value).digest()


def _keep(s: Session, value: bytes, purpose: str, lasts: timedelta) -> None:
    now = datetime.now(UTC)
    s.execute(delete(Token).where(Token.expires_at < now))
    s.add(Token(hash=_hash(value), purpose=purpose, expires_at=now + lasts))


def _valid(s: Session, value: bytes, purpose: str) -> bool:
    return s.scalar(select(Token.hash).where(
        Token.hash == _hash(value), Token.purpose == purpose,
        Token.expires_at > datetime.now(UTC))) is not None


def _use_up(s: Session, value: bytes, purpose: str) -> bool:
    """True for one caller only, even if two send the same value at once."""
    return s.execute(delete(Token).where(
        Token.hash == _hash(value), Token.purpose == purpose,
        Token.expires_at > datetime.now(UTC))).rowcount == 1


def make_setup_token(s: Session) -> str:
    token = secrets.token_urlsafe(32)
    _keep(s, token.encode(), "setup", timedelta(minutes=SETUP_MINUTES))
    return token


def start_session(s: Session) -> str:
    token = secrets.token_urlsafe(32)
    _keep(s, token.encode(), "session", timedelta(days=get_settings().session_days))
    return token


def end_sessions(s: Session, token: str | None = None) -> None:
    query = delete(Token).where(Token.purpose == "session")
    s.execute(query.where(Token.hash == _hash(token.encode())) if token else query)


def signed_in(request: Request, s: Session) -> bool:
    token = request.cookies.get(COOKIE)
    return bool(token) and _valid(s, token.encode(), "session")


def _challenge_of(s: Session, credential: dict) -> bytes:
    """The challenge that the browser signed, if it is one of ours and was not used before."""
    try:
        data = json.loads(base64url_to_bytes(credential["response"]["clientDataJSON"]))
        challenge = base64url_to_bytes(data["challenge"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(400, "This is not a passkey response.") from exc
    if not _use_up(s, challenge, "challenge"):
        raise HTTPException(400, "This took too long. Please try again.")
    s.commit()
    return challenge


def setup_options(s: Session, token: str) -> str:
    if not _valid(s, token.encode(), "setup"):
        raise HTTPException(403, "This link has expired or was used already. Make a new one.")
    options = generate_registration_options(
        rp_id=get_settings().host, rp_name="Babelcue Index", user_name="admin",
        user_id=b"babelcue-index-admin",
        exclude_credentials=[PublicKeyCredentialDescriptor(id=c)
                             for c in s.scalars(select(Passkey.credential_id))],
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED, user_verification=VERIFIED))
    _keep(s, options.challenge, "challenge", timedelta(minutes=5))
    return options_to_json(options)


def finish_setup(s: Session, token: str, name: str, credential: dict) -> str:
    challenge = _challenge_of(s, credential)
    try:
        done = verify_registration_response(
            credential=credential, expected_challenge=challenge,
            expected_rp_id=get_settings().host, expected_origin=get_settings().origin,
            require_user_verification=True)
    except Exception as exc:  # the library raises several kinds for bad input
        raise HTTPException(400, "The passkey could not be checked.") from exc
    if not _use_up(s, token.encode(), "setup"):
        raise HTTPException(403, "This link has expired or was used already. Make a new one.")
    s.add(Passkey(credential_id=done.credential_id, public_key=done.credential_public_key,
                  sign_count=done.sign_count, name=name.strip()[:60] or "Passkey"))
    return start_session(s)


def sign_in_options(s: Session) -> str:
    options = generate_authentication_options(
        rp_id=get_settings().host, user_verification=VERIFIED)
    _keep(s, options.challenge, "challenge", timedelta(minutes=5))
    return options_to_json(options)


def finish_sign_in(s: Session, credential: dict) -> str:
    challenge = _challenge_of(s, credential)
    refused = HTTPException(403, "This passkey is not known here.")
    try:
        passkey = s.scalar(select(Passkey).where(
            Passkey.credential_id == base64url_to_bytes(credential["id"])).with_for_update())
        if not passkey:
            raise refused
        done = verify_authentication_response(
            credential=credential, expected_challenge=challenge,
            expected_rp_id=get_settings().host, expected_origin=get_settings().origin,
            credential_public_key=passkey.public_key,
            credential_current_sign_count=passkey.sign_count, require_user_verification=True)
    except Exception as exc:
        raise refused from exc
    passkey.sign_count, passkey.used_at = done.new_sign_count, datetime.now(UTC)
    return start_session(s)
