from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from ...core.database import get_db
from ...core.models import Tenant
from ...auth.middleware import get_current_tenant
from ...auth.api_key import generate_api_key
from ...storage.metadata_store import MetadataStore

router = APIRouter()


class CreateKeyRequest(BaseModel):
    name: str = ""


@router.get("/keys", summary="List all active API keys for your tenant")
async def list_keys(
    tenant: Tenant = Depends(get_current_tenant),
    db: AsyncSession = Depends(get_db),
):
    store = MetadataStore(db)
    keys = await store.list_api_keys(tenant.tenant_id)
    return [
        {
            "key_id": k.key_id,
            "name": k.name,
            "created_at": k.created_at.isoformat(),
            "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
        }
        for k in keys
    ]


@router.post("/keys", summary="Create a new API key")
async def create_key(
    request: CreateKeyRequest,
    tenant: Tenant = Depends(get_current_tenant),
    db: AsyncSession = Depends(get_db),
):
    raw_key, key_hash = generate_api_key(tenant_prefix=tenant.tenant_id)
    store = MetadataStore(db)
    api_key = await store.create_api_key(
        tenant_id=tenant.tenant_id,
        key_hash=key_hash,
        name=request.name,
    )
    return {
        "key_id": api_key.key_id,
        "raw_key": raw_key,
        "name": api_key.name,
        "message": "Store this key securely — it will NOT be shown again.",
    }


@router.delete("/keys/{key_id}", summary="Revoke an API key")
async def revoke_key(
    key_id: str,
    tenant: Tenant = Depends(get_current_tenant),
    db: AsyncSession = Depends(get_db),
):
    store = MetadataStore(db)
    if not await store.revoke_api_key(key_id=key_id, tenant_id=tenant.tenant_id):
        raise HTTPException(status_code=404, detail="Key not found")
    return {"message": "Key revoked"}
