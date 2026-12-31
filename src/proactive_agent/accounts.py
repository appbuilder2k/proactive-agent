"""SQLite-backed user accounts, auth sessions, and gateway profiles."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import hmac
import secrets
import sqlite3
from pathlib import Path
from typing import Any

from .models import utc_now


def _hash_password(password: str, salt: str | None = None) -> str:
    salt_val = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt_val.encode("utf-8"), 100_000
    ).hex()
    return f"{salt_val}${digest}"


def _verify_password(password: str, stored: str) -> bool:
    if "$" not in stored:
        return False
    salt_val, expected = stored.split("$", 1)
    actual = _hash_password(password, salt=salt_val).split("$", 1)[1]
    return hmac.compare_digest(actual, expected)


@dataclass(slots=True)
class UserAccount:
    id: str
    email: str
    name: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class GatewayProfile:
    id: str
    user_id: str
    name: str
    gateway_key: str
    upstream_url: str
    fallback_upstream_url: str | None
    allowed_scope: str | None
    redact_pii: bool
    cache_ttl_seconds: float
    min_idle_seconds: float
    cooldown_seconds: float
    test_mode: bool
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class AccountStore:
    """Zero-dependency SQLite store for accounts, sessions, and plug-and-play profiles."""

    def __init__(self, db_path: str | Path = "proactive_gateway.db") -> None:
        self.db_path = str(db_path)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS auth_sessions (
                token TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS gateway_profiles (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                name TEXT NOT NULL,
                gateway_key TEXT UNIQUE NOT NULL,
                upstream_url TEXT NOT NULL,
                fallback_upstream_url TEXT,
                allowed_scope TEXT,
                redact_pii INTEGER NOT NULL DEFAULT 0,
                cache_ttl_seconds REAL NOT NULL DEFAULT 0.0,
                min_idle_seconds REAL NOT NULL DEFAULT 30.0,
                cooldown_seconds REAL NOT NULL DEFAULT 120.0,
                test_mode INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def create_user(self, email: str, name: str, password: str) -> UserAccount:
        clean_email = email.strip().lower()
        if not clean_email or "@" not in clean_email:
            raise ValueError("Valid email is required")
        if len(password) < 4:
            raise ValueError("Password must be at least 4 characters")

        existing = self._conn.execute(
            "SELECT id FROM users WHERE email = ?", (clean_email,)
        ).fetchone()
        if existing is not None:
            raise ValueError("An account with this email already exists")

        user = UserAccount(
            id=f"usr_{secrets.token_hex(6)}",
            email=clean_email,
            name=name.strip() or clean_email.split("@")[0],
            created_at=utc_now().isoformat(),
        )
        self._conn.execute(
            "INSERT INTO users (id, email, name, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
            (user.id, user.email, user.name, _hash_password(password), user.created_at),
        )
        self._conn.commit()
        return user

    def authenticate(self, email: str, password: str) -> tuple[UserAccount, str] | None:
        row = self._conn.execute(
            "SELECT * FROM users WHERE email = ?", (email.strip().lower(),)
        ).fetchone()
        if row is None or not _verify_password(password, row["password_hash"]):
            return None
        user = UserAccount(
            id=row["id"],
            email=row["email"],
            name=row["name"],
            created_at=row["created_at"],
        )
        token = self.create_auth_token(user.id)
        return user, token

    def create_auth_token(self, user_id: str) -> str:
        token = f"sess_{secrets.token_urlsafe(24)}"
        self._conn.execute(
            "INSERT INTO auth_sessions (token, user_id, created_at) VALUES (?, ?, ?)",
            (token, user_id, utc_now().isoformat()),
        )
        self._conn.commit()
        return token

    def get_user_by_token(self, token: str) -> UserAccount | None:
        row = self._conn.execute(
            """
            SELECT u.id, u.email, u.name, u.created_at
            FROM auth_sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token = ?
            """,
            (token,),
        ).fetchone()
        if row is None:
            return None
        return UserAccount(
            id=row["id"],
            email=row["email"],
            name=row["name"],
            created_at=row["created_at"],
        )

    def revoke_token(self, token: str) -> None:
        self._conn.execute("DELETE FROM auth_sessions WHERE token = ?", (token,))
        self._conn.commit()

    def _row_to_profile(self, row: sqlite3.Row) -> GatewayProfile:
        return GatewayProfile(
            id=row["id"],
            user_id=row["user_id"],
            name=row["name"],
            gateway_key=row["gateway_key"],
            upstream_url=row["upstream_url"],
            fallback_upstream_url=row["fallback_upstream_url"],
            allowed_scope=row["allowed_scope"],
            redact_pii=bool(row["redact_pii"]),
            cache_ttl_seconds=float(row["cache_ttl_seconds"]),
            min_idle_seconds=float(row["min_idle_seconds"]),
            cooldown_seconds=float(row["cooldown_seconds"]),
            test_mode=bool(row["test_mode"]),
            created_at=row["created_at"],
        )

    def create_profile(
        self,
        user_id: str,
        name: str,
        upstream_url: str = "https://api.openai.com",
        fallback_upstream_url: str | None = None,
        allowed_scope: str | None = None,
        redact_pii: bool = False,
        cache_ttl_seconds: float = 0.0,
        min_idle_seconds: float = 30.0,
        cooldown_seconds: float = 120.0,
        test_mode: bool = True,
    ) -> GatewayProfile:
        profile = GatewayProfile(
            id=f"prof_{secrets.token_hex(6)}",
            user_id=user_id,
            name=name.strip() or "Default Profile",
            gateway_key=f"pl_live_{secrets.token_hex(16)}",
            upstream_url=upstream_url.rstrip("/"),
            fallback_upstream_url=(
                fallback_upstream_url.rstrip("/") if fallback_upstream_url else None
            ),
            allowed_scope=allowed_scope or None,
            redact_pii=redact_pii,
            cache_ttl_seconds=cache_ttl_seconds,
            min_idle_seconds=min_idle_seconds,
            cooldown_seconds=cooldown_seconds,
            test_mode=test_mode,
            created_at=utc_now().isoformat(),
        )
        self._conn.execute(
            """
            INSERT INTO gateway_profiles (
                id, user_id, name, gateway_key, upstream_url, fallback_upstream_url,
                allowed_scope, redact_pii, cache_ttl_seconds, min_idle_seconds,
                cooldown_seconds, test_mode, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                profile.id,
                profile.user_id,
                profile.name,
                profile.gateway_key,
                profile.upstream_url,
                profile.fallback_upstream_url,
                profile.allowed_scope,
                int(profile.redact_pii),
                profile.cache_ttl_seconds,
                profile.min_idle_seconds,
                profile.cooldown_seconds,
                int(profile.test_mode),
                profile.created_at,
            ),
        )
        self._conn.commit()
        return profile

    def list_profiles(self, user_id: str) -> list[GatewayProfile]:
        rows = self._conn.execute(
            "SELECT * FROM gateway_profiles WHERE user_id = ? ORDER BY created_at DESC",
            (user_id,),
        ).fetchall()
        return [self._row_to_profile(r) for r in rows]

    def get_profile(self, profile_id: str) -> GatewayProfile | None:
        row = self._conn.execute(
            "SELECT * FROM gateway_profiles WHERE id = ?", (profile_id,)
        ).fetchone()
        return self._row_to_profile(row) if row else None

    def get_profile_by_key(self, gateway_key: str) -> GatewayProfile | None:
        row = self._conn.execute(
            "SELECT * FROM gateway_profiles WHERE gateway_key = ?", (gateway_key,)
        ).fetchone()
        return self._row_to_profile(row) if row else None

    def update_profile(
        self, profile_id: str, user_id: str, updates: dict[str, Any]
    ) -> GatewayProfile | None:
        existing = self.get_profile(profile_id)
        if existing is None or existing.user_id != user_id:
            return None

        allowed_fields = {
            "name",
            "upstream_url",
            "fallback_upstream_url",
            "allowed_scope",
            "redact_pii",
            "cache_ttl_seconds",
            "min_idle_seconds",
            "cooldown_seconds",
            "test_mode",
        }
        set_clauses: list[str] = []
        values: list[Any] = []
        for key, val in updates.items():
            if key not in allowed_fields:
                continue
            if key in ("redact_pii", "test_mode"):
                val = int(bool(val))
            elif key in ("upstream_url", "fallback_upstream_url") and isinstance(val, str):
                val = val.rstrip("/") or None
            set_clauses.append(f"{key} = ?")
            values.append(val)

        if set_clauses:
            values.extend([profile_id, user_id])
            self._conn.execute(
                f"UPDATE gateway_profiles SET {', '.join(set_clauses)} WHERE id = ? AND user_id = ?",
                values,
            )
            self._conn.commit()
        return self.get_profile(profile_id)

    def delete_profile(self, profile_id: str, user_id: str) -> bool:
        cur = self._conn.execute(
            "DELETE FROM gateway_profiles WHERE id = ? AND user_id = ?",
            (profile_id, user_id),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def close(self) -> None:
        self._conn.close()
