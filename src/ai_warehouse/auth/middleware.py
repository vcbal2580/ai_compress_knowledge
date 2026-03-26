from datetime import datetime

from fastapi import Security, HTTPException, status, Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from ..core.database import get_db
from ..core.models import ApiKey, Tenant
from .api_key import hash_api_key

_bearer = HTTPBearer()


async def get_current_tenant(
    credentials: HTTPAuthorizationCredentials = Security(_bearer),
    db: AsyncSession = Depends(get_db),
) -> Tenant:
    """FastAPI dependency: validate API key → return Tenant."""
    key_hash = hash_api_key(credentials.credentials)

    result = await db.execute(
        select(ApiKey).where(
            ApiKey.key_hash == key_hash,
            ApiKey.is_active == True,  # noqa: E712
        )
    )
    api_key = result.scalar_one_or_none()
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired API key",
        )

    result = await db.execute(
        select(Tenant).where(
            Tenant.tenant_id == api_key.tenant_id,
            Tenant.is_active == True,  # noqa: E712
        )
    )
    tenant = result.scalar_one_or_none()
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Tenant not found or suspended",
        )

    # Update last_used_at (best-effort, no raise on failure)
    try:
        api_key.last_used_at = datetime.utcnow()
        db.add(api_key)
        await db.commit()
    except Exception:
        pass

    return tenant
