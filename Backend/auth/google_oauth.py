
"""Google OpenID Connect helpers for Learn2Play."""

import base64
import hashlib
import json
import secrets
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

import jwt


AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"

SESSION_KEY = "google_oauth"
STATE_TTL_SECONDS = 600
HTTP_TIMEOUT_SECONDS = 8
MAX_RESPONSE_BYTES = 65536
MAX_ID_TOKEN_LENGTH = 16384
MAX_CODE_LENGTH = 2048


class _RejectRedirects(HTTPRedirectHandler):
    """Prevent OAuth HTTP requests from following redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open_url(request, timeout):
    opener = build_opener(_RejectRedirects)
    return opener.open(request, timeout=timeout)


class GoogleOAuthError(Exception):
    """A Google authorization or identity-validation failure."""


class GoogleConfigurationError(GoogleOAuthError):
    """Missing or invalid Google OAuth configuration."""


def get_oauth_settings(config):
    client_id = (config.get("GOOGLE_CLIENT_ID") or "").strip()
    client_secret = (config.get("GOOGLE_CLIENT_SECRET") or "").strip()
    redirect_uri = (config.get("GOOGLE_REDIRECT_URI") or "").strip()

    if not client_id or not client_secret or not redirect_uri:
        raise GoogleConfigurationError("Google OAuth is not configured.")

    parsed = urlparse(redirect_uri)
    local_http = parsed.scheme == "http" and parsed.hostname in {
        "localhost", "127.0.0.1", "::1",
    }

    if (
        parsed.scheme != "https" and not local_http
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.fragment
    ):
        raise GoogleConfigurationError("Google redirect URI is invalid.")

    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
    }


def new_state_record():
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode("ascii")).digest()
        )
        .rstrip(b"=")
        .decode("ascii")
    )

    return {
        "state": secrets.token_urlsafe(32),
        "nonce": secrets.token_urlsafe(32),
        "code_verifier": verifier,
        "code_challenge": challenge,
        "expires_at": time.time() + STATE_TTL_SECONDS,
    }


def state_matches(expected, received):
    if not isinstance(expected, str) or not isinstance(received, str):
        return False
    return secrets.compare_digest(expected, received)


def build_authorize_url(settings, record):
    params = {
        "client_id": settings["client_id"],
        "redirect_uri": settings["redirect_uri"],
        "response_type": "code",
        "scope": "openid email profile",
        "state": record["state"],
        "nonce": record["nonce"],
        "code_challenge": record["code_challenge"],
        "code_challenge_method": "S256",
    }
    return AUTHORIZE_URL + "?" + urlencode(params)


def _read_json_response(request):
    try:
        with _open_url(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise GoogleOAuthError("Google authorization request failed.") from exc

    if len(raw) > MAX_RESPONSE_BYTES:
        raise GoogleOAuthError("Google response was too large.")

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GoogleOAuthError("Google returned an invalid response.") from exc

    if not isinstance(data, dict):
        raise GoogleOAuthError("Google returned an invalid response.")

    return data


def exchange_code(settings, code, code_verifier):
    if (
        not isinstance(code, str)
        or not 0 < len(code) <= MAX_CODE_LENGTH
        or not isinstance(code_verifier, str)
        or not 43 <= len(code_verifier) <= 128
    ):
        raise GoogleOAuthError("Google authorization code is invalid.")

    payload = urlencode({
        "code": code,
        "client_id": settings["client_id"],
        "client_secret": settings["client_secret"],
        "redirect_uri": settings["redirect_uri"],
        "grant_type": "authorization_code",
        "code_verifier": code_verifier,
    }).encode("ascii")

    request = Request(
        TOKEN_URL,
        data=payload,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )

    tokens = _read_json_response(request)
    id_token = tokens.get("id_token")

    if not isinstance(id_token, str) or not 1 <= len(id_token) <= MAX_ID_TOKEN_LENGTH:
        raise GoogleOAuthError("Google did not return a valid ID token.")

    return id_token


def _get_google_signing_key(id_token):
    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.InvalidTokenError as exc:
        raise GoogleOAuthError("Google ID token is invalid.") from exc

    if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
        raise GoogleOAuthError("Google ID token signing algorithm is invalid.")

    request = Request(JWKS_URL, headers={"Accept": "application/json"})
    jwks = _read_json_response(request)

    keys = jwks.get("keys")
    if not isinstance(keys, list):
        raise GoogleOAuthError("Google signing keys are unavailable.")

    matching_key = next(
        (
            key for key in keys
            if isinstance(key, dict)
            and key.get("kid") == header["kid"]
            and key.get("kty") == "RSA"
            and key.get("use") in (None, "sig")
            and key.get("alg") in (None, "RS256")
            and isinstance(key.get("n"), str)
            and isinstance(key.get("e"), str)
        ),
        None,
    )

    if matching_key is None:
        raise GoogleOAuthError("Google signing key was not found.")

    try:
        return jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(matching_key))
    except (jwt.PyJWTError, ValueError, TypeError, OverflowError) as exc:
        raise GoogleOAuthError("Google signing key is invalid.") from exc


def validate_identity(id_token, client_id, expected_nonce):
    if (
        not isinstance(id_token, str)
        or not 1 <= len(id_token) <= MAX_ID_TOKEN_LENGTH
        or not isinstance(expected_nonce, str)
    ):
        raise GoogleOAuthError("Google identity is invalid.")

    signing_key = _get_google_signing_key(id_token)

    try:
        claims = jwt.decode(
            id_token,
            signing_key,
            algorithms=["RS256"],
            audience=client_id,
            issuer=["https://accounts.google.com", "accounts.google.com"],
            options={
                "require": [
                    "iss", "aud", "exp", "iat", "sub",
                    "nonce", "email", "email_verified",
                ],
            },
            leeway=60,
        )
    except jwt.InvalidTokenError as exc:
        raise GoogleOAuthError("Google identity verification failed.") from exc

    if not state_matches(expected_nonce, claims.get("nonce")):
        raise GoogleOAuthError("Google identity verification failed.")

    # Google requires azp to identify the authorized party when present.
    if claims.get("azp") is not None and claims["azp"] != client_id:
        raise GoogleOAuthError("Google identity verification failed.")

    subject = claims.get("sub")
    email = claims.get("email")
    verified = claims.get("email_verified")

    if (
        not isinstance(subject, str)
        or not 1 <= len(subject) <= 255
        or not isinstance(email, str)
        or not email.strip()
        or len(email.strip()) > 120
        or verified is not True
    ):
        raise GoogleOAuthError("A verified Google email is required.")

    display_name = claims.get("name")
    if not isinstance(display_name, str):
        display_name = ""
    display_name = display_name.strip()[:80]

    return {
        "provider_user_id": subject,
        "email": email.strip().lower(),
        "email_verified": True,
        "display_name": display_name,
    }


def fetch_identity(settings, code, code_verifier, expected_nonce):
    id_token = exchange_code(settings, code, code_verifier)
    return validate_identity(
        id_token,
        settings["client_id"],
        expected_nonce,
    )
