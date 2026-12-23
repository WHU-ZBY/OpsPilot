"""JWT access/reauth tokens, users and RBAC helpers (interface 00 §3)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, cast

from pydantic import BaseModel, Field

from opspilot.api.errors import ApiError
from opspilot.settings import Settings

RoleName = Literal["viewer", "on_call", "approver", "admin"]
ALL_ROLES: frozenset[str] = frozenset({"viewer", "on_call", "approver", "admin"})
AUTH_COOKIE = "opspilot_token"

READ_ROLES: frozenset[str] = ALL_ROLES
OPS_ROLES: frozenset[str] = frozenset({"on_call", "approver", "admin"})
APPROVER_ROLES: frozenset[str] = frozenset({"approver", "admin"})
ADMIN_ROLES: frozenset[str] = frozenset({"admin"})


class AuthError(ApiError):
    def __init__(self, message: str = "authentication required") -> None:
        super().__init__(401, "ERR_AUTH", message)


class ForbiddenError(ApiError):
    def __init__(self, message: str = "forbidden") -> None:
        super().__init__(403, "ERR_FORBIDDEN", message)


class ReauthRequiredError(ApiError):
    def __init__(self, message: str = "L2 reauthentication required") -> None:
        super().__init__(403, "ERR_REAUTH_REQUIRED", message)


class UserNotFoundError(ApiError):
    def __init__(self, message: str = "user not found") -> None:
        super().__init__(404, "ERR_NOT_FOUND", message)


class LastAdminError(ApiError):
    def __init__(self, message: str = "cannot remove the last admin") -> None:
        super().__init__(409, "ERR_CONFLICT", message)


class AuthUser(BaseModel):
    id: str
    name: str
    roles: list[RoleName] = Field(default_factory=list)

    def has_any(self, roles: frozenset[str]) -> bool:
        return bool(set(self.roles) & roles)


@dataclass
class UserAccount:
    id: str
    username: str
    name: str
    password: str
    roles: list[RoleName]


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_decode(segment: str) -> bytes:
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


class AuthService:
    """HS256 JWT issuer/verifier with mutable role directory and L2 reauth tokens."""

    def __init__(
        self,
        users: Sequence[UserAccount] | None = None,
        *,
        secret_key: str,
        token_ttl_s: float = 3600.0,
        reauth_ttl_s: float = 300.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not secret_key:
            raise ValueError("secret_key is required")
        self._secret = secret_key.encode("utf-8")
        self._token_ttl = timedelta(seconds=token_ttl_s)
        self._reauth_ttl = timedelta(seconds=reauth_ttl_s)
        self._clock = clock if clock is not None else _utc_now
        accounts = list(users) if users is not None else default_user_accounts()
        self._accounts: dict[str, UserAccount] = {}
        self._by_username: dict[str, UserAccount] = {}
        for account in accounts:
            self._accounts[account.id] = account
            self._by_username[account.username] = account

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> AuthService:
        accounts = parse_user_accounts(settings.auth_users)
        return cls(
            accounts if accounts else None,
            secret_key=settings.auth_secret_key,
            token_ttl_s=settings.auth_token_ttl_s,
            reauth_ttl_s=settings.auth_reauth_ttl_s,
            clock=clock,
        )

    def login(self, username: str, password: str) -> tuple[str, datetime, AuthUser]:
        account = self._by_username.get(username)
        if account is None or not hmac.compare_digest(account.password, password):
            raise AuthError("invalid username or password")
        token, expires_at = self._issue(account, typ="access", ttl=self._token_ttl)
        return token, expires_at, self._user(account)

    def reauth(self, user: AuthUser, password: str) -> tuple[str, datetime]:
        account = self._accounts.get(user.id)
        if account is None or not hmac.compare_digest(account.password, password):
            raise AuthError("invalid credentials for reauthentication")
        if not self._user(account).has_any(APPROVER_ROLES):
            raise ForbiddenError("reauth requires approver or admin")
        return self._issue(account, typ="reauth", ttl=self._reauth_ttl)

    def authenticate(self, token: str) -> AuthUser:
        claims = self._decode(token)
        if claims.get("typ") != "access":
            raise AuthError("invalid token type")
        return self._user_from_claims(claims)

    def verify_reauth(self, token: str | None, user: AuthUser) -> bool:
        if not token:
            return False
        try:
            claims = self._decode(token)
        except AuthError:
            return False
        return claims.get("typ") == "reauth" and claims.get("sub") == user.id

    def list_users(self) -> list[AuthUser]:
        return [self._user(account) for account in self._accounts.values()]

    def update_roles(self, user_id: str, roles: Sequence[str]) -> AuthUser:
        account = self._accounts.get(user_id)
        if account is None:
            raise UserNotFoundError(f"user {user_id} not found")
        if any(role not in ALL_ROLES for role in roles):
            raise ApiError(400, "ERR_INVALID", "unknown role")
        existing_admins = [
            item for item in self._accounts.values() if "admin" in item.roles
        ]
        if (
            "admin" in account.roles
            and "admin" not in roles
            and len(existing_admins) == 1
        ):
            raise LastAdminError()
        account.roles = [cast(RoleName, role) for role in roles if role in ALL_ROLES]
        return self._user(account)

    def _issue(
        self,
        account: UserAccount,
        *,
        typ: Literal["access", "reauth"],
        ttl: timedelta,
    ) -> tuple[str, datetime]:
        now = self._clock()
        expires_at = now + ttl
        header = {"alg": "HS256", "typ": "JWT"}
        payload = {
            "sub": account.id,
            "name": account.name,
            "roles": list(account.roles),
            "typ": typ,
            "iat": int(now.timestamp()),
            "exp": int(expires_at.timestamp()),
            "jti": uuid.uuid4().hex,
        }
        signing_input = (
            f"{_b64url(json.dumps(header, separators=(',', ':')).encode('utf-8'))}."
            f"{_b64url(json.dumps(payload, separators=(',', ':')).encode('utf-8'))}"
        )
        signature = hmac.new(
            self._secret, signing_input.encode("ascii"), hashlib.sha256
        ).digest()
        return f"{signing_input}.{_b64url(signature)}", expires_at

    def _decode(self, token: str) -> Mapping[str, object]:
        segments = token.split(".")
        if len(segments) != 3:
            raise AuthError("malformed token")
        signing_input = f"{segments[0]}.{segments[1]}"
        expected = hmac.new(
            self._secret, signing_input.encode("ascii"), hashlib.sha256
        ).digest()
        try:
            provided = _b64url_decode(segments[2])
            header = json.loads(_b64url_decode(segments[0]))
            payload = json.loads(_b64url_decode(segments[1]))
        except (ValueError, json.JSONDecodeError) as exc:
            raise AuthError("malformed token") from exc
        if not hmac.compare_digest(provided, expected):
            raise AuthError("invalid token signature")
        if not isinstance(header, Mapping) or header.get("alg") != "HS256":
            raise AuthError("unsupported token algorithm")
        if not isinstance(payload, Mapping):
            raise AuthError("malformed token payload")
        exp = payload.get("exp")
        if not isinstance(exp, int) or exp <= int(self._clock().timestamp()):
            raise AuthError("token expired")
        return payload

    def _user_from_claims(self, claims: Mapping[str, object]) -> AuthUser:
        subject = claims.get("sub")
        if not isinstance(subject, str) or subject not in self._accounts:
            raise AuthError("unknown token subject")
        account = self._accounts[subject]
        return self._user(account)

    def _user(self, account: UserAccount) -> AuthUser:
        return AuthUser(
            id=account.id,
            name=account.name,
            roles=list(account.roles),
        )


def default_user_accounts() -> list[UserAccount]:
    return [
        UserAccount("u-viewer", "viewer", "viewer", "viewer", ["viewer"]),
        UserAccount(
            "u-oncall", "oncall", "oncall", "oncall", ["viewer", "on_call"]
        ),
        UserAccount(
            "u-approver", "approver", "approver", "approver", ["viewer", "approver"]
        ),
        UserAccount(
            "u-admin",
            "admin",
            "admin",
            "admin",
            ["viewer", "on_call", "approver", "admin"],
        ),
        UserAccount(
            "u-sre", "sre", "sre", "sre", ["viewer", "on_call", "approver"]
        ),
    ]


def parse_user_accounts(raw: Sequence[Mapping[str, object]]) -> list[UserAccount]:
    accounts: list[UserAccount] = []
    for index, entry in enumerate(raw):
        username = str(entry.get("username") or entry.get("name") or f"user-{index}")
        roles = [
            cast(RoleName, str(role))
            for role in _as_list(entry.get("roles"))
            if str(role) in ALL_ROLES
        ]
        accounts.append(
            UserAccount(
                id=str(entry.get("id") or f"u-{username}"),
                username=username,
                name=str(entry.get("name") or username),
                password=str(entry.get("password") or ""),
                roles=roles,
            )
        )
    return accounts


def _as_list(value: object) -> list[object]:
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    return []


def ensure_capability(user: AuthUser, allowed: frozenset[str]) -> None:
    if not user.has_any(allowed):
        raise ForbiddenError()


def _utc_now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "ADMIN_ROLES",
    "ALL_ROLES",
    "APPROVER_ROLES",
    "AUTH_COOKIE",
    "OPS_ROLES",
    "READ_ROLES",
    "AuthError",
    "AuthService",
    "AuthUser",
    "ForbiddenError",
    "LastAdminError",
    "ReauthRequiredError",
    "RoleName",
    "UserAccount",
    "UserNotFoundError",
    "default_user_accounts",
    "ensure_capability",
    "parse_user_accounts",
]
