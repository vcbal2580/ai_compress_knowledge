from fastapi import APIRouter, Depends, HTTPException, Header
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...core.config import settings
from ...core.database import get_db
from ...core.models import Tenant, Quota, UsageDaily
from ...auth.api_key import generate_api_key
from ...storage.metadata_store import MetadataStore

router = APIRouter()


def _verify_admin(x_admin_secret: str = Header(...)) -> None:
    if x_admin_secret != settings.admin_secret:
        raise HTTPException(status_code=403, detail="Invalid admin secret")


class CreateTenantRequest(BaseModel):
    name: str
    email: str
    plan: str = "free"


@router.post("/admin/tenants", summary="[Admin] Create a new tenant and issue first API key")
async def create_tenant(
    request: CreateTenantRequest,
    db: AsyncSession = Depends(get_db),
    _: None = Depends(_verify_admin),
):
    store = MetadataStore(db)
    try:
        tenant = await store.create_tenant(
            name=request.name,
            email=request.email,
            plan=request.plan,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    raw_key, key_hash = generate_api_key(tenant_prefix=tenant.tenant_id)
    await store.create_api_key(
        tenant_id=tenant.tenant_id,
        key_hash=key_hash,
        name="default",
    )

    return {
        "tenant_id": tenant.tenant_id,
        "name": tenant.name,
        "email": tenant.email,
        "plan": tenant.plan,
        "api_key": raw_key,
        "warning": "Store the api_key securely — it will NOT be shown again.",
    }


@router.get("/admin/tenants", summary="[Admin] List all tenants")
async def list_tenants(
    db: AsyncSession = Depends(get_db),
    _: None = Depends(_verify_admin),
):
    result = await db.execute(select(Tenant).order_by(Tenant.created_at.desc()))
    tenants = result.scalars().all()
    return [
        {
            "tenant_id": t.tenant_id,
            "name": t.name,
            "email": t.email,
            "plan": t.plan,
            "is_active": t.is_active,
            "created_at": t.created_at.isoformat(),
        }
        for t in tenants
    ]


@router.patch("/admin/tenants/{tenant_id}/quota", summary="[Admin] Adjust tenant quota")
async def update_quota(
    tenant_id: str,
    max_api_calls_per_day: int | None = None,
    max_compression_per_day: int | None = None,
    max_chunks_stored: int | None = None,
    db: AsyncSession = Depends(get_db),
    _: None = Depends(_verify_admin),
):
    result = await db.execute(
        select(Quota).where(Quota.tenant_id == tenant_id)
    )
    quota = result.scalar_one_or_none()
    if not quota:
        raise HTTPException(status_code=404, detail="Tenant not found")

    if max_api_calls_per_day is not None:
        quota.max_api_calls_per_day = max_api_calls_per_day
    if max_compression_per_day is not None:
        quota.max_compression_per_day = max_compression_per_day
    if max_chunks_stored is not None:
        quota.max_chunks_stored = max_chunks_stored

    db.add(quota)
    await db.commit()
    return {"message": "Quota updated"}


@router.get("/admin/stats", summary="[Admin] Global usage statistics")
async def global_stats(
    db: AsyncSession = Depends(get_db),
    _: None = Depends(_verify_admin),
):
    from datetime import date

    today = date.today().isoformat()
    result = await db.execute(
        select(UsageDaily).where(UsageDaily.stat_date == today)
    )
    records = result.scalars().all()
    return {
        "date": today,
        "tenants_active_today": len(records),
        "total_api_calls": sum(r.api_calls for r in records),
        "total_compression_calls": sum(r.compression_calls for r in records),
    }
