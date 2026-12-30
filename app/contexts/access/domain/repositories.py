"""The repositories this context depends on (see `app.repositories.protocols` for
the contract they all share)."""

import uuid
from datetime import datetime
from typing import Protocol

from app.contexts.access.domain.grants import NewAccessToken, TokenGrant
from app.contexts.access.domain.tenant import (
    NewTenantKey,
    TenantKeyRecord,
    TenantRecord,
)
from app.enums import TenantStatus


class TenantRepository(Protocol):
    """Tenants and their keys. Not tenant-scoped: this is what tenancy is made of."""

    async def get_by_id(self, tenant_id: uuid.UUID) -> TenantRecord | None: ...

    async def get_by_issuer(self, issuer: str) -> TenantRecord | None: ...

    async def list_all(self) -> list[TenantRecord]:
        """Every tenant, oldest first."""
        ...

    async def create(
        self,
        name: str,
        issuer: str,
        host_origin: str,
        asset_quota_bytes: int,
        key: NewTenantKey,
    ) -> TenantRecord:
        """The tenant and its first key, in ONE transaction. Raises
        `TenantIssuerTakenError` if the issuer is registered."""
        ...

    async def set_status(
        self, tenant_id: uuid.UUID, status: TenantStatus
    ) -> TenantRecord | None:
        """None if there is no such tenant."""
        ...

    async def set_widgets_enabled(
        self, tenant_id: uuid.UUID, enabled: bool
    ) -> TenantRecord | None:
        """None if there is no such tenant."""
        ...

    async def add_key(self, tenant_id: uuid.UUID, key: NewTenantKey) -> TenantKeyRecord:
        """Raises `TenantNotFoundError`, or `TenantKeyTakenError` if the tenant
        has a key with that `kid` already (revoked ones count: a `kid` is never
        reused)."""
        ...

    async def revoke_key(
        self, tenant_id: uuid.UUID, kid: str
    ) -> TenantKeyRecord | None:
        """Marks the key revoked (idempotent). None if there is no such key."""
        ...

    async def list_keys(self, tenant_id: uuid.UUID) -> list[TenantKeyRecord]:
        """Every key of the tenant, oldest first."""
        ...

    async def active_key(
        self, tenant_id: uuid.UUID, kid: str
    ) -> TenantKeyRecord | None:
        """The tenant's key with this `kid`, only if it is active."""
        ...

    async def active_host_origins(self) -> list[str]:
        """The distinct `host_origin` of every active tenant, sorted. The legacy
        tenant, which is no Moodle site, is left out."""
        ...


class AuthRepository(Protocol):
    """Bearer tokens and redeemed `jti`s. Not tenant-scoped: a token is how a
    request gets its tenant in the first place."""

    async def register_launch(
        self,
        tenant_id: uuid.UUID,
        jti: str,
        jti_expires_at: datetime,
        token: NewAccessToken,
    ) -> None:
        """Redeems the `jti` and stores the token in ONE transaction. Raises
        `LaunchReplayedError` (nothing stored) if the `jti` was redeemed."""
        ...

    async def find_grant(self, token_hash: str, now: datetime) -> TokenGrant | None:
        """The grant behind a token, only while the token has not expired and its
        tenant is active."""
        ...

    async def purge_expired(self, now: datetime) -> tuple[int, int]:
        """Deletes expired tokens and `jti`s; returns how many of each."""
        ...
