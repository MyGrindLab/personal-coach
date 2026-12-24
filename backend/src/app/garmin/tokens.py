"""`TokenStore` backed by `credentials` (bearer Fernet-encrypted in `bearer_enc`)."""

from __future__ import annotations

from datetime import UTC

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Credential, Provider
from app.garmin.base import GarminToken
from app.logging import register_secret


class CredentialTokenStore:
    """Reads/writes the Garmin bearer of one user inside the caller's session (flush only)."""

    def __init__(self, session: AsyncSession, user_id: int) -> None:
        self._session = session
        self._user_id = user_id

    async def _credential(self) -> Credential | None:
        return await self._session.get(Credential, (self._user_id, Provider.GARMIN))

    async def load(self) -> GarminToken | None:
        credential = await self._credential()
        if credential is None or not credential.bearer_enc or credential.bearer_expires_at is None:
            return None
        expires_at = credential.bearer_expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        register_secret(credential.bearer_enc)
        return GarminToken(bearer=credential.bearer_enc, expires_at=expires_at)

    async def save(self, token: GarminToken) -> None:
        credential = await self._credential()
        if credential is None:
            return
        register_secret(token.bearer)
        credential.bearer_enc = token.bearer
        credential.bearer_expires_at = token.expires_at
        await self._session.flush()
