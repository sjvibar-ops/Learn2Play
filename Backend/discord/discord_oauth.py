"""Discord OAuth2 helpers (Batch 3.1A).

Everything that touches the Discord network lives in this module so tests can
mock ``fetch_identity`` (or ``_http_request``) without real network access.

Security rules enforced here:
- only the ``identify`` scope is ever requested;
- the redirect URI is always the configured value, never user input;
- network calls use bounded timeouts and bounded response sizes;
- authorization codes, tokens and the client secret are never logged and
  never placed into exception messages;
- OAuth tokens are discarded after the identity lookup and are never stored.
"""

import http.client
import json
import logging
import math
import re
import secrets
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

DISCORD_DIAGNOSTIC_STAGES = frozenset(
    {
        "oauth_configuration",
        "authorization_callback",
        "state_validation",
        "token_exchange",
        "identity_fetch",
        "identity_validation",
        "database_persistence",
        "guild_membership",
        "room_provisioning",
    }
)

DISCORD_DIAGNOSTIC_EVENTS = frozenset(
    {
        "configuration_error",
        "configuration_warning",
        "authorization_denied",
        "state_validation_failed",
        "missing_authorization_code",
        "token_exchange_failed",
        "token_exchange_invalid_client",
        "token_exchange_invalid_grant",
        "identity_request_failed",
        "identity_validation_failed",
        "discord_rate_limited",
        "network_timeout",
        "network_connection_error",
        "database_link_failed",
        "discord_account_already_linked",
        "discord_link_success",
        "guild_membership_failed",
        "room_provisioning_failed",
    }
)

ALLOWED_OAUTH_PROVIDER_ERRORS = frozenset(
    {
        "invalid_client",
        "invalid_grant",
        "invalid_request",
        "unauthorized_client",
        "unsupported_grant_type",
        "invalid_scope",
        "access_denied",
    }
)

ALLOWED_RATE_LIMIT_SCOPES = frozenset({"user", "global", "shared", "other"})
ALLOWED_RESPONSE_FORMATS = frozenset({"json", "html", "other", "empty"})
ALLOWED_UPSTREAM_PROXY_HINTS = frozenset(
    {
        "cloudflare_edge_429",
        "shared_or_global_scope",
        "discord_api_json",
        "cloudflare_proxied_unclassified",
        "insufficient_headers",
    }
)
ALLOWED_DISCORD_JSON_ERROR_CODES = frozenset(
    {
        0,
        1015,
        10003,
        10004,
        10007,
        10013,
        20016,
        20028,
        20029,
        40001,
        40002,
        50001,
        50013,
        50035,
    }
)
_SAFE_CONTENT_TYPE_RE = re.compile(r"^[a-z0-9.+/-]{1,64}$")

DISCORD_AUTHORIZE_URL = "https://discord.com/oauth2/authorize"
DISCORD_TOKEN_URL = "https://discord.com/api/v10/oauth2/token"
DISCORD_ME_URL = "https://discord.com/api/v10/users/@me"
DISCORD_GUILD_MEMBER_URL = "https://discord.com/api/v10/guilds/{guild_id}/members/{user_id}"
DISCORD_SCOPE = "identify"  # the ONLY scope this application requests

STATE_TTL_SECONDS = 600
SESSION_KEY = "discord_oauth"
NETWORK_TIMEOUT_SECONDS = 8
MAX_RESPONSE_BYTES = 64 * 1024
MAX_CODE_LENGTH = 512
MAX_STATE_LENGTH = 128

class NoDiscordRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


urlopen = build_opener(
    NoDiscordRedirects(),
    HTTPSHandler(context=ssl.create_default_context()),
).open

_USER_AGENT = "DiscordBot (https://github.com/sjvibar-ops/Learn2Play, 1.0)"
_SNOWFLAKE_RE = re.compile(r"^[0-9]{15,25}$")
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}


class DiscordConfigurationError(Exception):
    """Required Discord OAuth configuration is missing or unusable.

    The message only ever names setting names, never values.
    """

    def __init__(
        self,
        message,
        *,
        stage="oauth_configuration",
        error_code="invalid_configuration",
        event="configuration_error",
    ):
        super().__init__(message)
        self.stage = stage
        self.error_code = error_code
        self.event = event
        self.provider_error = None
        self.http_status = None
        self.retry_after = None


class DiscordOAuthError(Exception):
    """Discord rejected a request or returned an unusable response.

    Messages are generic on purpose: they never contain codes, tokens,
    secrets or raw provider responses.
    """

    def __init__(
        self,
        message,
        *,
        stage=None,
        error_code="discord_oauth_error",
        event=None,
        provider_error=None,
        http_status=None,
        retry_after=None,
        rate_limit_meta=None,
    ):
        super().__init__(message)
        self.stage = stage
        self.error_code = error_code
        self.event = event
        self.provider_error = (
            provider_error if provider_error in ALLOWED_OAUTH_PROVIDER_ERRORS else None
        )
        self.http_status = http_status
        self.retry_after = retry_after
        self.rate_limit_meta = dict(rate_limit_meta) if isinstance(rate_limit_meta, dict) else None


def new_correlation_id():
    """Return a short, non-sensitive correlation identifier for operator logs."""
    return secrets.token_hex(6)


def _has_surrounding_quotes(value):
    return isinstance(value, str) and len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"')


def log_discord_diagnostic(
    logger,
    *,
    stage,
    outcome="failed",
    event=None,
    error_code=None,
    provider_error=None,
    exc=None,
    http_status=None,
    retry_after=None,
    rate_limit_meta=None,
    correlation_id=None,
    level=logging.WARNING,
):
    """Emit a sanitized, structured diagnostic log entry for Discord flows.

    NEVER logs exception messages, secrets, tokens, OAuth codes, state values,
    cookies, callback URLs, raw provider responses, or request headers.
    """
    safe_stage = stage if stage in DISCORD_DIAGNOSTIC_STAGES else "oauth_configuration"
    safe_outcome = outcome if outcome in ("ok", "warning", "failed", "cancelled") else "failed"
    resolved_event = event if event is not None else getattr(exc, "event", None)
    safe_event = resolved_event if resolved_event in DISCORD_DIAGNOSTIC_EVENTS else None
    safe_code = (
        error_code
        if isinstance(error_code, str) and re.fullmatch(r"[a-z0-9_.-]{1,64}", error_code)
        else "unspecified"
    )
    resolved_provider_error = (
        provider_error if provider_error is not None else getattr(exc, "provider_error", None)
    )
    safe_provider_error = (
        resolved_provider_error if resolved_provider_error in ALLOWED_OAUTH_PROVIDER_ERRORS else None
    )
    exc_name = type(exc).__name__ if exc is not None else "None"
    resolved_status = http_status if http_status is not None else getattr(exc, "http_status", None)
    resolved_retry = retry_after if retry_after is not None else getattr(exc, "retry_after", None)
    resolved_meta = rate_limit_meta if isinstance(rate_limit_meta, dict) else getattr(exc, "rate_limit_meta", None)
    corr = correlation_id or new_correlation_id()

    parts = [
        "discord_diagnostic",
        f"stage={safe_stage}",
    ]
    if safe_event is not None:
        parts.append(f"event={safe_event}")
    parts.extend(
        [
            f"outcome={safe_outcome}",
            f"error_code={safe_code}",
            f"exception={exc_name}",
            f"correlation_id={corr}",
        ]
    )
    if safe_provider_error is not None:
        parts.append(f"provider_error={safe_provider_error}")
    if isinstance(resolved_status, int) and not isinstance(resolved_status, bool):
        parts.append(f"http_status={resolved_status}")
    if isinstance(resolved_retry, (int, float)) and not isinstance(resolved_retry, bool) and math.isfinite(resolved_retry):
        parts.append(f"retry_after={resolved_retry}")

    if isinstance(resolved_meta, dict):
        rl_limit = resolved_meta.get("rate_limit_limit")
        if isinstance(rl_limit, int) and not isinstance(rl_limit, bool) and rl_limit >= 0:
            parts.append(f"rate_limit_limit={rl_limit}")
        rl_rem = resolved_meta.get("rate_limit_remaining")
        if isinstance(rl_rem, int) and not isinstance(rl_rem, bool) and rl_rem >= 0:
            parts.append(f"rate_limit_remaining={rl_rem}")
        rl_reset = resolved_meta.get("rate_limit_reset_after")
        if isinstance(rl_reset, (int, float)) and not isinstance(rl_reset, bool) and math.isfinite(rl_reset):
            parts.append(f"rate_limit_reset_after={rl_reset}")
        rl_scope = resolved_meta.get("rate_limit_scope")
        if rl_scope in ALLOWED_RATE_LIMIT_SCOPES:
            parts.append(f"rate_limit_scope={rl_scope}")
        rl_global = resolved_meta.get("rate_limit_global")
        if isinstance(rl_global, bool):
            parts.append(f"rate_limit_global={str(rl_global).lower()}")
        ctype = resolved_meta.get("content_type")
        if isinstance(ctype, str) and _SAFE_CONTENT_TYPE_RE.fullmatch(ctype):
            parts.append(f"content_type={ctype}")
        resp_fmt = resolved_meta.get("response_format")
        if resp_fmt in ALLOWED_RESPONSE_FORMATS:
            parts.append(f"response_format={resp_fmt}")
        d_code = resolved_meta.get("discord_error_code")
        if isinstance(d_code, int) and not isinstance(d_code, bool) and d_code in ALLOWED_DISCORD_JSON_ERROR_CODES:
            parts.append(f"discord_error_code={d_code}")
        hint = resolved_meta.get("upstream_proxy_hint")
        if hint in ALLOWED_UPSTREAM_PROXY_HINTS:
            parts.append(f"upstream_proxy_hint={hint}")

    logger.log(level, " ".join(parts))
    return corr


def _http_error_code(status_code):
    if status_code == 400:
        return "provider_bad_request"
    if status_code == 401:
        return "provider_unauthorized"
    if status_code == 403:
        return "provider_forbidden"
    if status_code == 404:
        return "provider_not_found"
    if status_code == 429:
        return "provider_rate_limited"
    if 500 <= status_code < 600:
        return "provider_server_error"
    return "provider_http_error"


def _extract_allowlisted_provider_error(raw_bytes):
    """Extract only an allowlisted OAuth2 error identifier from a JSON body."""
    if not raw_bytes or len(raw_bytes) > MAX_RESPONSE_BYTES:
        return None
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    err = parsed.get("error")
    return err if isinstance(err, str) and err in ALLOWED_OAUTH_PROVIDER_ERRORS else None


def get_oauth_settings(config):
    """Validate and return the OAuth settings from a mapping (e.g. app.config).

    Raises DiscordConfigurationError if anything essential is missing. Called
    only when the authorization flow starts, never at application startup.
    """
    client_id = str(config.get("DISCORD_CLIENT_ID") or "").strip()
    client_secret = str(config.get("DISCORD_CLIENT_SECRET") or "").strip()
    redirect_uri = str(config.get("DISCORD_REDIRECT_URI") or "").strip()

    missing = [
        name
        for name, value in (
            ("DISCORD_CLIENT_ID", client_id),
            ("DISCORD_CLIENT_SECRET", client_secret),
            ("DISCORD_REDIRECT_URI", redirect_uri),
        )
        if not value
    ]
    if missing:
        raise DiscordConfigurationError(
            "Missing Discord settings: " + ", ".join(missing),
            stage="oauth_configuration",
            error_code="missing_oauth_settings",
            event="configuration_error",
        )

    quoted = [
        name
        for name, value in (
            ("DISCORD_CLIENT_ID", client_id),
            ("DISCORD_CLIENT_SECRET", client_secret),
            ("DISCORD_REDIRECT_URI", redirect_uri),
        )
        if _has_surrounding_quotes(value)
    ]
    if quoted:
        raise DiscordConfigurationError(
            "Discord settings must not include surrounding quotes: " + ", ".join(quoted),
            stage="oauth_configuration",
            error_code="quoted_configuration_value",
            event="configuration_error",
        )

    if any(ch.isspace() for ch in client_id) or any(ch.isspace() for ch in client_secret):
        raise DiscordConfigurationError(
            "Discord OAuth credentials contain invalid whitespace.",
            stage="oauth_configuration",
            error_code="invalid_oauth_credentials",
            event="configuration_error",
        )

    parsed = urlparse(redirect_uri)
    secure = parsed.scheme == "https"
    local_http = parsed.scheme == "http" and (parsed.hostname or "") in _LOOPBACK_HOSTS
    if (
        not (secure or local_http)
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise DiscordConfigurationError(
            "DISCORD_REDIRECT_URI is not a valid redirect URI.",
            stage="oauth_configuration",
            error_code="invalid_redirect_uri",
            event="configuration_error",
        )

    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
    }


def new_state_record(user_id, now=None):
    """Create a fresh (state, session_record) pair bound to ``user_id``."""
    now = int(time.time() if now is None else now)
    state = secrets.token_urlsafe(32)
    return state, {
        "state": state,
        "user_id": int(user_id),
        "expires_at": now + STATE_TTL_SECONDS,
    }


def build_authorize_url(settings, state):
    """Discord authorization URL: identify scope only, configured redirect only."""
    query = urlencode(
        {
            "client_id": settings["client_id"],
            "response_type": "code",
            "redirect_uri": settings["redirect_uri"],
            "scope": DISCORD_SCOPE,
            "state": state,
        }
    )
    return DISCORD_AUTHORIZE_URL + "?" + query


def state_matches(expected, received):
    """Constant-time state comparison that tolerates missing/odd input."""
    if not isinstance(expected, str) or not isinstance(received, str):
        return False
    if not expected or not received or len(received) > MAX_STATE_LENGTH:
        return False
    return secrets.compare_digest(expected.encode("utf-8"), received.encode("utf-8"))


def _header_get(headers, name):
    """Case-insensitive header lookup supporting both HTTPMessage and plain dicts."""
    if not headers:
        return None
    if hasattr(headers, "get"):
        direct = headers.get(name)
        if direct is not None:
            return direct
    target = name.lower()
    items = headers.items() if hasattr(headers, "items") else ()
    for k, v in items:
        if isinstance(k, str) and k.lower() == target:
            return v
    return None


def _parse_non_negative_int(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if 0 <= parsed <= 1_000_000 else None


def _parse_bounded_float(value, max_value=86400.0):
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) and 0.0 <= parsed <= max_value else None


def _parse_bool_header(value):
    if isinstance(value, bool):
        return value
    if not isinstance(value, str):
        return None
    lowered = value.strip().lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    return None


def _normalize_content_type(header_value):
    if not isinstance(header_value, str) or not header_value.strip():
        return None
    media_type = header_value.split(";", 1)[0].strip().lower()
    if _SAFE_CONTENT_TYPE_RE.fullmatch(media_type):
        return media_type
    return "unknown"


def extract_rate_limit_metadata(status_code, headers, raw_err):
    """Extract strictly sanitized response metadata for error/429 diagnostics.

    Never retains raw bodies, cookies, tokens, secrets, or arbitrary headers.
    Does not claim that missing headers prove a particular rate-limit source.
    """
    content_type = _normalize_content_type(_header_get(headers, "Content-Type"))
    err_payload = None
    body_trimmed = raw_err[:MAX_RESPONSE_BYTES] if isinstance(raw_err, (bytes, bytearray)) else b""
    if body_trimmed:
        try:
            parsed = json.loads(body_trimmed.decode("utf-8"))
            if isinstance(parsed, dict):
                err_payload = parsed
        except (UnicodeDecodeError, ValueError):
            err_payload = None

    body_prefix = body_trimmed.lstrip()[:256].lower()
    looks_html = (
        (content_type in ("text/html", "application/xhtml+xml"))
        or body_prefix.startswith(b"<!doctype html")
        or body_prefix.startswith(b"<html")
    )
    if err_payload is not None:
        response_format = "json"
    elif looks_html:
        response_format = "html"
    elif not body_trimmed:
        response_format = "empty"
    else:
        response_format = "other"

    rl_limit = _parse_non_negative_int(_header_get(headers, "X-RateLimit-Limit"))
    rl_remaining = _parse_non_negative_int(_header_get(headers, "X-RateLimit-Remaining"))
    rl_reset_after = _parse_bounded_float(_header_get(headers, "X-RateLimit-Reset-After"))

    raw_scope = _header_get(headers, "X-RateLimit-Scope")
    rl_scope = None
    if isinstance(raw_scope, str) and raw_scope.strip():
        normalized_scope = raw_scope.strip().lower()
        rl_scope = normalized_scope if normalized_scope in ("user", "global", "shared") else "other"

    rl_global = _parse_bool_header(_header_get(headers, "X-RateLimit-Global"))
    if rl_global is None and isinstance(err_payload, dict) and isinstance(err_payload.get("global"), bool):
        rl_global = err_payload["global"]

    discord_error_code = None
    if isinstance(err_payload, dict):
        raw_code = err_payload.get("code")
        if isinstance(raw_code, int) and not isinstance(raw_code, bool) and raw_code in ALLOWED_DISCORD_JSON_ERROR_CODES:
            discord_error_code = raw_code

    server_header = str(_header_get(headers, "Server") or "").strip().lower()
    has_cf_ray = bool(_header_get(headers, "CF-Ray"))
    has_cf_header = has_cf_ray or server_header.startswith("cloudflare")
    has_discord_rl_headers = any(
        val is not None for val in (rl_limit, rl_remaining, rl_reset_after, rl_scope)
    )
    body_mentions_cf_1015 = looks_html and (b"error 1015" in body_trimmed.lower() or b"cloudflare" in body_trimmed.lower())

    if status_code == 429 and looks_html and (has_cf_header or body_mentions_cf_1015) and not has_discord_rl_headers:
        upstream_proxy_hint = "cloudflare_edge_429"
    elif rl_scope in ("shared", "global") or rl_global is True:
        upstream_proxy_hint = "shared_or_global_scope"
    elif response_format == "json" and (has_discord_rl_headers or (isinstance(err_payload, dict) and "retry_after" in err_payload)):
        upstream_proxy_hint = "discord_api_json"
    elif has_cf_header:
        upstream_proxy_hint = "cloudflare_proxied_unclassified"
    else:
        upstream_proxy_hint = "insufficient_headers"

    meta = {
        "content_type": content_type,
        "response_format": response_format,
        "rate_limit_limit": rl_limit,
        "rate_limit_remaining": rl_remaining,
        "rate_limit_reset_after": rl_reset_after,
        "rate_limit_scope": rl_scope,
        "rate_limit_global": rl_global,
        "discord_error_code": discord_error_code,
        "upstream_proxy_hint": upstream_proxy_hint,
    }
    return meta, err_payload


def is_shared_rate_limit(rate_limit_meta):
    """Return True only when positive evidence indicates a shared/global/edge 429."""
    if not isinstance(rate_limit_meta, dict):
        return False
    if rate_limit_meta.get("rate_limit_global") is True:
        return True
    if rate_limit_meta.get("rate_limit_scope") in ("global", "shared"):
        return True
    if rate_limit_meta.get("upstream_proxy_hint") == "cloudflare_edge_429":
        return True
    return False


def _http_request(url, data=None, headers=None):
    """The single place that performs Discord HTTP. Returns parsed JSON (dict).

    Raises DiscordOAuthError with a generic message on any failure. Tests mock
    this function (or ``fetch_identity``) so no real network is used.
    """
    request_headers = {"Accept": "application/json", "User-Agent": _USER_AGENT}
    request_headers.update(headers or {})
    body = urlencode(data).encode("ascii") if data is not None else None
    if body is not None:
        request_headers["Content-Type"] = "application/x-www-form-urlencoded"
    try:
        req = Request(url, data=body, headers=request_headers, method="POST" if body is not None else "GET")
        with urlopen(req, timeout=NETWORK_TIMEOUT_SECONDS) as resp:  # noqa: S310 - fixed https URLs
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
    except HTTPError as exc:
        status_code = int(exc.code)
        retry_header = _header_get(exc.headers, "Retry-After")
        raw_err = b""
        try:
            raw_err = exc.read(MAX_RESPONSE_BYTES + 1)
        except (OSError, http.client.HTTPException):
            raw_err = b""
        finally:
            try:
                exc.close()
            except Exception:
                pass
        provider_error = _extract_allowlisted_provider_error(raw_err)
        rate_limit_meta, err_payload = extract_rate_limit_metadata(status_code, exc.headers, raw_err)
        retry_after = _parse_retry_after(retry_header, err_payload) if status_code == 429 else None
        event = "discord_rate_limited" if status_code == 429 else None
        raise DiscordOAuthError(
            "Discord rejected the request (HTTP %s)." % status_code,
            error_code=_http_error_code(status_code),
            event=event,
            provider_error=provider_error,
            http_status=status_code,
            retry_after=retry_after,
            rate_limit_meta=rate_limit_meta,
        ) from None
    except TimeoutError:
        raise DiscordOAuthError(
            "Could not reach Discord.",
            error_code="provider_timeout",
            event="network_timeout",
        ) from None
    except (URLError, OSError, http.client.HTTPException) as exc:
        is_timeout = isinstance(getattr(exc, "reason", None), TimeoutError)
        raise DiscordOAuthError(
            "Could not reach Discord.",
            error_code="provider_timeout" if is_timeout else "provider_network_error",
            event="network_timeout" if is_timeout else "network_connection_error",
        ) from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise DiscordOAuthError(
            "Discord response was too large.",
            error_code="provider_response_too_large",
        )
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise DiscordOAuthError(
            "Discord returned an unreadable response.",
            error_code="provider_invalid_json",
        ) from None
    if not isinstance(payload, dict):
        raise DiscordOAuthError(
            "Discord returned an unexpected response.",
            error_code="provider_unexpected_payload",
        )
    return payload


def exchange_code_for_token(settings, code):
    """Server-side authorization-code exchange. Returns the access token string."""
    try:
        payload = _http_request(
            DISCORD_TOKEN_URL,
            data={
                "client_id": settings["client_id"],
                "client_secret": settings["client_secret"],
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": settings["redirect_uri"],
            },
        )
    except DiscordOAuthError as exc:
        if not exc.stage:
            exc.stage = "token_exchange"
        if not exc.event:
            if exc.provider_error == "invalid_client" or exc.http_status == 401:
                exc.event = "token_exchange_invalid_client"
            elif exc.provider_error == "invalid_grant":
                exc.event = "token_exchange_invalid_grant"
            else:
                exc.event = "token_exchange_failed"
        raise
    token = payload.get("access_token")
    if not isinstance(token, str) or not token or str(payload.get("token_type", "")).lower() != "bearer":
        raise DiscordOAuthError(
            "Discord returned an invalid token response.",
            stage="token_exchange",
            error_code="invalid_token_response",
            event="token_exchange_failed",
        )
    return token


def validate_identity(payload):
    """Return the validated Discord user id string, or raise DiscordOAuthError."""
    discord_id = payload.get("id") if isinstance(payload, dict) else None
    if not isinstance(discord_id, str) or not _SNOWFLAKE_RE.match(discord_id):
        raise DiscordOAuthError(
            "Discord returned an invalid identity.",
            stage="identity_validation",
            error_code="invalid_identity",
            event="identity_validation_failed",
        )
    return discord_id


def fetch_identity(settings, code):
    """Exchange ``code`` and return the validated Discord identity.

    Returns ``{"id": <validated snowflake string>, "username": <raw str or None>}``.
    The username is raw provider text; callers must normalize it before use.

    The access token lives only inside this function and is never returned,
    logged or stored.
    """
    token = exchange_code_for_token(settings, code)
    try:
        payload = _http_request(DISCORD_ME_URL, headers={"Authorization": "Bearer " + token})
    except DiscordOAuthError as exc:
        if not exc.stage:
            exc.stage = "identity_fetch"
        if not exc.event:
            exc.event = "identity_request_failed"
        raise
    username = payload.get("username")
    return {
        "id": validate_identity(payload),
        "username": username if isinstance(username, str) else None,
    }


# ---------------------------------------------------------------------------
# Guild membership verification (Batch 3.1B-2A)
# ---------------------------------------------------------------------------
STATUS_VERIFIED_MEMBER = "VERIFIED_MEMBER"
STATUS_NOT_IN_GUILD = "NOT_IN_GUILD"
STATUS_CHECK_UNAVAILABLE = "CHECK_UNAVAILABLE"
STATUS_BOT_CONFIG_ERROR = "BOT_CONFIG_ERROR"

DISCORD_ERROR_UNKNOWN_GUILD = 10004
DISCORD_ERROR_UNKNOWN_MEMBER = 10007
MAX_RETRY_AFTER_SECONDS = 86400
_BOT_TOKEN_RE = re.compile(r"^[\x21-\x7e]{1,256}$")  # printable ASCII, no whitespace


def get_bot_settings(config):
    """Validate and return the bot settings from a mapping (e.g. app.config).

    Raises DiscordConfigurationError (message names setting names only, never
    values). Called only when a membership check runs, never at startup.
    """
    guild_id = str(config.get("DISCORD_GUILD_ID") or "").strip()
    bot_token = str(config.get("DISCORD_BOT_TOKEN") or "").strip()

    missing = [
        name
        for name, value in (
            ("DISCORD_GUILD_ID", guild_id),
            ("DISCORD_BOT_TOKEN", bot_token),
        )
        if not value
    ]
    if missing:
        raise DiscordConfigurationError(
            "Missing Discord bot settings: " + ", ".join(missing),
            stage="guild_membership",
            error_code="missing_bot_settings",
        )
    if not _SNOWFLAKE_RE.match(guild_id):
        raise DiscordConfigurationError(
            "DISCORD_GUILD_ID is not a valid Discord ID.",
            stage="guild_membership",
            error_code="invalid_guild_id",
        )
    if not _BOT_TOKEN_RE.match(bot_token):
        raise DiscordConfigurationError(
            "DISCORD_BOT_TOKEN is not usable.",
            stage="guild_membership",
            error_code="invalid_bot_token",
        )
    return {"guild_id": guild_id, "bot_token": bot_token}


def _parse_retry_after(header_value, payload):
    """Return a bounded, finite retry delay in seconds, or None. Never raises."""
    candidates = [header_value]
    if isinstance(payload, dict):
        candidates.append(payload.get("retry_after"))
    for value in candidates:
        if value is None or isinstance(value, bool):
            continue
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(seconds) and 0 <= seconds <= MAX_RETRY_AFTER_SECONDS:
            return seconds
    return None


def _bot_http_request(url, bot_token):
    """GET ``url`` as the bot. The single place that performs bot HTTP.

    Returns ``{"status": int, "payload": dict | None, "retry_after": float | None}``
    for ANY HTTP status (the caller classifies it). Raises DiscordOAuthError
    (generic message) only when Discord cannot be reached. Tests mock this
    function or ``urlopen``; no retries or sleeps happen here.

    Thin GET wrapper over ``_bot_api_request`` (Batch 3.2A-1); contract unchanged.
    """
    return _bot_api_request("GET", url, bot_token)


def _bot_api_request(method, url, bot_token, json_body=None):
    """Perform one bot-authenticated Discord request (GET, POST JSON or DELETE).

    Same return contract and error behaviour as ``_bot_http_request``. Exactly
    one attempt is made: no retries, no sleeps. ``json_body`` (a dict) is sent as
    UTF-8 JSON and is only meaningful for POST. Tests mock this function or
    ``urlopen``; no real network is used in tests.
    """
    if method not in ("GET", "POST", "DELETE"):
        raise ValueError("Unsupported HTTP method.")
    headers = {
        "Accept": "application/json",
        "User-Agent": _USER_AGENT,
    }
    data = None
    if json_body is not None:
        data = json.dumps(json_body, separators=(",", ":")).encode("utf-8")
        headers["Content-Type"] = "application/json"
    retry_header = None
    exc_headers = None
    try:
        req = Request(url, data=data, headers=headers, method=method)
        # urllib redirects copy normal headers, but not unredirected headers.
        # Never forward the bot credential to a redirected endpoint.
        req.add_unredirected_header("Authorization", "Bot " + bot_token)
        try:
            with urlopen(req, timeout=NETWORK_TIMEOUT_SECONDS) as resp:  # noqa: S310 - fixed https URL
                status = int(getattr(resp, "status", 200))
                raw = resp.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            status = int(exc.code)
            exc_headers = exc.headers
            retry_header = _header_get(exc.headers, "Retry-After")
            try:
                raw = exc.read(MAX_RESPONSE_BYTES + 1)
            except (OSError, http.client.HTTPException):
                raw = b""
            finally:
                exc.close()
    except (URLError, TimeoutError, OSError, http.client.HTTPException):
        raise DiscordOAuthError("Could not reach Discord.") from None

    payload = None
    if len(raw) <= MAX_RESPONSE_BYTES:
        try:
            parsed = json.loads(raw.decode("utf-8"))
            payload = parsed if isinstance(parsed, dict) else None
        except (UnicodeDecodeError, ValueError):
            payload = None
    result = {
        "status": status,
        "payload": payload,
        "retry_after": _parse_retry_after(retry_header, payload) if status == 429 else None,
    }
    if status == 429:
        rate_limit_meta, _ = extract_rate_limit_metadata(status, exc_headers, raw)
        result["rate_limit_meta"] = rate_limit_meta
    return result


def _membership_result(status, is_member, retry_after=None):
    result = {"status": status, "is_member": is_member}
    if retry_after is not None:
        result["retry_after"] = retry_after
    return result


def check_guild_membership(settings, discord_user_id):
    """Check whether ``discord_user_id`` is a member of the configured guild.

    Returns ``{"status": ..., "is_member": True | False | None}`` (plus
    ``retry_after`` seconds on HTTP 429). ``is_member`` is True only for
    VERIFIED_MEMBER and False only for a confirmed NOT_IN_GUILD. Every
    uncertain outcome fails closed as CHECK_UNAVAILABLE / BOT_CONFIG_ERROR
    (None). Never raises for Discord/network problems and never returns the
    bot token, headers or raw provider bodies.
    """
    if not isinstance(discord_user_id, str) or not _SNOWFLAKE_RE.match(discord_user_id):
        return _membership_result(STATUS_CHECK_UNAVAILABLE, None)

    url = DISCORD_GUILD_MEMBER_URL.format(guild_id=settings["guild_id"], user_id=discord_user_id)
    try:
        response = _bot_http_request(url, settings["bot_token"])
        status = response["status"]
        payload = response["payload"]
    except (DiscordOAuthError, KeyError, TypeError):
        return _membership_result(STATUS_CHECK_UNAVAILABLE, None)

    code = payload.get("code") if isinstance(payload, dict) else None
    code = code if isinstance(code, int) and not isinstance(code, bool) else None

    if status == 200:
        member_user = payload.get("user") if isinstance(payload, dict) else None
        well_formed = (
            isinstance(member_user, dict)
            and member_user.get("id") == discord_user_id
            and isinstance(payload.get("roles", []), list)
        )
        if well_formed:
            return _membership_result(STATUS_VERIFIED_MEMBER, True)
        return _membership_result(STATUS_CHECK_UNAVAILABLE, None)
    if status == 404:
        if code == DISCORD_ERROR_UNKNOWN_MEMBER:
            return _membership_result(STATUS_NOT_IN_GUILD, False)
        if code == DISCORD_ERROR_UNKNOWN_GUILD:
            return _membership_result(STATUS_BOT_CONFIG_ERROR, None)  # wrong guild id
        return _membership_result(STATUS_CHECK_UNAVAILABLE, None)  # never assume non-member
    if status in (401, 403):
        return _membership_result(STATUS_BOT_CONFIG_ERROR, None)
    if status == 429:
        return _membership_result(STATUS_CHECK_UNAVAILABLE, None, response.get("retry_after"))
    return _membership_result(STATUS_CHECK_UNAVAILABLE, None)


DISCORD_GUILD_CHANNELS_URL = "https://discord.com/api/v10/guilds/{guild_id}/channels"
DISCORD_CHANNEL_URL = "https://discord.com/api/v10/channels/{channel_id}"

CHANNEL_TYPE_GUILD_VOICE = 2
OVERWRITE_TYPE_ROLE = 0
OVERWRITE_TYPE_MEMBER = 1

PERMISSION_VIEW_CHANNEL = 1024
PERMISSION_CONNECT = 1048576
PERMISSION_SPEAK = 2097152
PERMISSION_STREAM = 512
PERMISSION_USE_VAD = 33554432

EVERYONE_DENY = PERMISSION_VIEW_CHANNEL | PERMISSION_CONNECT
PARTICIPANT_ALLOW = (
    PERMISSION_VIEW_CHANNEL
    | PERMISSION_CONNECT
    | PERMISSION_SPEAK
    | PERMISSION_STREAM
    | PERMISSION_USE_VAD
)

MAX_CHANNEL_NAME_LENGTH = 100  # Discord's own limit for channel names

# Result statuses (the ``status`` key of create/delete results).
VOICE_CHANNEL_CREATED = "CHANNEL_CREATED"
VOICE_CHANNEL_DELETED = "CHANNEL_DELETED"
VOICE_CHANNEL_ALREADY_ABSENT = "CHANNEL_ALREADY_ABSENT"
VOICE_REQUEST_REJECTED = "REQUEST_REJECTED"          # HTTP 400 / other 4xx: nothing created
VOICE_BOT_FORBIDDEN = "BOT_FORBIDDEN"                # HTTP 401 / 403
VOICE_GUILD_NOT_FOUND = "GUILD_NOT_FOUND"            # HTTP 404 on create
VOICE_RATE_LIMITED = "RATE_LIMITED"                  # HTTP 429
VOICE_UNAVAILABLE = "UNAVAILABLE"                    # HTTP 5xx / delete network failure
VOICE_OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"            # create may have succeeded on Discord

_CHANNEL_NAME_RE = re.compile(r"[A-Za-z0-9 _-]{1,%d}" % MAX_CHANNEL_NAME_LENGTH)
_STRICT_SNOWFLAKE_RE = re.compile(r"[0-9]{15,25}")  # always used with fullmatch()


class DiscordChannelValidationError(ValueError):
    """A channel name or Discord ID failed validation. Raised before any network call.

    Messages are fixed text: they never echo the rejected value.
    """


def _is_snowflake(value):
    return isinstance(value, str) and _STRICT_SNOWFLAKE_RE.fullmatch(value) is not None


def _validate_bot_settings(settings):
    """Return ``(guild_id, bot_token)`` from ``get_bot_settings`` output or raise."""
    guild_id = settings.get("guild_id") if isinstance(settings, dict) else None
    bot_token = settings.get("bot_token") if isinstance(settings, dict) else None
    if not _is_snowflake(guild_id):
        raise DiscordConfigurationError("DISCORD_GUILD_ID is not a valid Discord ID.")
    if not isinstance(bot_token, str) or _BOT_TOKEN_RE.fullmatch(bot_token) is None:
        raise DiscordConfigurationError("DISCORD_BOT_TOKEN is not usable.")
    return guild_id, bot_token


def validate_channel_name(channel_name):
    """Return ``channel_name`` if it is a safe generated name, else raise.

    Allowed: ASCII letters, digits, space, hyphen, underscore; 1-100 chars; no
    leading/trailing space; at least one letter or digit. Callers should build
    names from internal identifiers only, never booking notes or student details.
    """
    if (
        not isinstance(channel_name, str)
        or _CHANNEL_NAME_RE.fullmatch(channel_name) is None
        or channel_name != channel_name.strip()
        or not any(ch.isalnum() for ch in channel_name)
    ):
        raise DiscordChannelValidationError("Invalid voice channel name.")
    return channel_name


def build_private_voice_overwrites(guild_id, student_discord_id, provider_discord_id):
    """Return the three required private overwrites (decimal-string bitmasks).

    @everyone is denied VIEW_CHANNEL | CONNECT; the student and the provider are
    each explicitly allowed. Raises DiscordChannelValidationError for invalid
    IDs, identical participants, or a participant ID equal to the guild ID, so a
    permissive or malformed channel can never be built.
    """
    for value in (guild_id, student_discord_id, provider_discord_id):
        if not _is_snowflake(value):
            raise DiscordChannelValidationError("Invalid Discord ID.")
    if student_discord_id == provider_discord_id:
        raise DiscordChannelValidationError("Student and provider must be different Discord accounts.")
    if guild_id in (student_discord_id, provider_discord_id):
        raise DiscordChannelValidationError("Invalid Discord ID.")
    return [
        {"id": guild_id, "type": OVERWRITE_TYPE_ROLE, "allow": "0", "deny": str(EVERYONE_DENY)},
        {"id": student_discord_id, "type": OVERWRITE_TYPE_MEMBER, "allow": str(PARTICIPANT_ALLOW), "deny": "0"},
        {"id": provider_discord_id, "type": OVERWRITE_TYPE_MEMBER, "allow": str(PARTICIPANT_ALLOW), "deny": "0"},
    ]


def _voice_result(status, ok=False, channel_id=None, outcome_unknown=False, retry_after=None,
                  unverified_channel_id=None, already_absent=None):
    result = {"ok": ok, "status": status, "channel_id": channel_id, "outcome_unknown": outcome_unknown}
    if already_absent is not None:
        result["already_absent"] = already_absent
    if retry_after is not None:
        result["retry_after"] = retry_after
    if unverified_channel_id is not None:
        result["unverified_channel_id"] = unverified_channel_id
    return result


def _permission_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value):
        return int(value)
    return None


def _overwrite_set(items):
    """Normalise overwrites to a set of (id, type, allow, deny) or None if malformed."""
    if not isinstance(items, list):
        return None
    normalised = set()
    for item in items:
        if not isinstance(item, dict):
            return None
        overwrite_id, kind = item.get("id"), item.get("type")
        allow, deny = _permission_int(item.get("allow")), _permission_int(item.get("deny"))
        if not isinstance(overwrite_id, str) or isinstance(kind, bool) or not isinstance(kind, int):
            return None
        if allow is None or deny is None:
            return None
        normalised.add((overwrite_id, kind, allow, deny))
    return normalised if len(normalised) == len(items) else None


def _channel_matches(payload, guild_id, expected_overwrites):
    """True only if the created-channel object proves what we asked for."""
    if not isinstance(payload, dict) or not _is_snowflake(payload.get("id")):
        return False
    kind = payload.get("type")
    if isinstance(kind, bool) or kind != CHANNEL_TYPE_GUILD_VOICE:
        return False
    if payload.get("guild_id") != guild_id:
        return False
    actual = _overwrite_set(payload.get("permission_overwrites"))
    expected = _overwrite_set(expected_overwrites)
    return actual is not None and expected is not None and actual == expected


def create_private_voice_channel(settings, channel_name, student_discord_id, provider_discord_id):
    """Create a private guild voice channel for exactly two participants.

    ``settings`` is the output of ``get_bot_settings``. Returns a dict:
    ``{"ok", "status", "channel_id", "outcome_unknown"}`` (plus ``retry_after``
    on 429, ``unverified_channel_id`` when Discord answered 2xx but the channel
    could not be validated). ``ok`` is True and ``channel_id`` set ONLY for an
    HTTP 201 whose channel object validates (id, guild, type 2 and exactly the
    three expected overwrites).

    ``outcome_unknown`` is True whenever a channel may exist on Discord although
    success was not confirmed: timeouts/network failures, unreadable or
    unvalidated 2xx responses, and 5xx. Callers must treat that as a possible
    orphan (reconcile or clean up); this helper never retries and never sleeps.

    Raises DiscordConfigurationError / DiscordChannelValidationError for bad
    settings or input, before any network call. Never raises for Discord or
    network problems and never returns the bot token or raw provider bodies.
    """
    guild_id, bot_token = _validate_bot_settings(settings)
    name = validate_channel_name(channel_name)
    overwrites = build_private_voice_overwrites(guild_id, student_discord_id, provider_discord_id)
    body = {
        "name": name,
        "type": CHANNEL_TYPE_GUILD_VOICE,
        "permission_overwrites": overwrites,
    }
    url = DISCORD_GUILD_CHANNELS_URL.format(guild_id=guild_id)

    try:
        response = _bot_api_request("POST", url, bot_token, body)
        status = int(response["status"])
        payload = response.get("payload")
        retry_after = response.get("retry_after")
    except Exception:  # noqa: BLE001 - any failure after sending is an ambiguous outcome
        return _voice_result(VOICE_OUTCOME_UNKNOWN, outcome_unknown=True)

    if status == 201:
        if _channel_matches(payload, guild_id, overwrites) and payload.get("name") == name:
            return _voice_result(VOICE_CHANNEL_CREATED, ok=True, channel_id=payload["id"])
        unverified = payload.get("id") if isinstance(payload, dict) and _is_snowflake(payload.get("id")) else None
        return _voice_result(VOICE_OUTCOME_UNKNOWN, outcome_unknown=True, unverified_channel_id=unverified)
    if 200 <= status < 300:
        return _voice_result(VOICE_OUTCOME_UNKNOWN, outcome_unknown=True)
    if status in (401, 403):
        return _voice_result(VOICE_BOT_FORBIDDEN)
    if status == 404:
        return _voice_result(VOICE_GUILD_NOT_FOUND)
    if status == 429:
        return _voice_result(VOICE_RATE_LIMITED, retry_after=retry_after)
    if 400 <= status < 500:  # includes 400
        return _voice_result(VOICE_REQUEST_REJECTED)
    if 500 <= status < 600:
        return _voice_result(VOICE_UNAVAILABLE, outcome_unknown=True)
    return _voice_result(VOICE_OUTCOME_UNKNOWN, outcome_unknown=True)


def delete_voice_channel(settings, channel_id):
    """Delete the channel with snowflake ``channel_id`` (single attempt, no retries).

    Returns ``{"ok", "status", "channel_id", "outcome_unknown"}`` plus
    ``already_absent`` and, on 429, ``retry_after``. HTTP 204 (and 200, which is
    what Discord actually returns with the deleted channel object) -> deleted;
    404 -> ok / already absent (idempotent). The URL is always built from the
    fixed endpoint and a validated snowflake; arbitrary URLs are never accepted.

    LOW-LEVEL ONLY: callers must authorise the user and prove that Learn2Play
    created this channel before calling.
    """
    _, bot_token = _validate_bot_settings(settings)
    if not _is_snowflake(channel_id):
        raise DiscordChannelValidationError("Invalid Discord channel ID.")
    url = DISCORD_CHANNEL_URL.format(channel_id=channel_id)

    try:
        response = _bot_api_request("DELETE", url, bot_token)
        status = int(response["status"])
        payload = response.get("payload")
        retry_after = response.get("retry_after")
    except Exception:  # noqa: BLE001
        return _voice_result(VOICE_UNAVAILABLE, outcome_unknown=True, already_absent=False)

    if status == 204 or (status == 200 and isinstance(payload, dict) and payload.get("id") == channel_id):
        return _voice_result(VOICE_CHANNEL_DELETED, ok=True, channel_id=channel_id, already_absent=False)
    if status == 404:
        return _voice_result(VOICE_CHANNEL_ALREADY_ABSENT, ok=True, channel_id=channel_id, already_absent=True)
    if status in (401, 403):
        return _voice_result(VOICE_BOT_FORBIDDEN, already_absent=False)
    if status == 429:
        return _voice_result(VOICE_RATE_LIMITED, retry_after=retry_after, already_absent=False)
    if 400 <= status < 500:
        return _voice_result(VOICE_REQUEST_REJECTED, already_absent=False)
    return _voice_result(VOICE_UNAVAILABLE, outcome_unknown=status >= 500 or 200 <= status < 300, already_absent=False)
