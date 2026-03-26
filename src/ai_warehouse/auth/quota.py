from datetime import date, timedelta

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..core.models import Quota, UsageDaily, Tenant, _uuid
from ..core.exceptions import QuotaExceededError


async def _get_or_create_usage(tenant_id: str, db: AsyncSession) -> UsageDaily:
    today = date.today().isoformat()
    result = await db.execute(
        select(UsageDaily).where(
            UsageDaily.tenant_id == tenant_id,
            UsageDaily.stat_date == today,
        )
    )
    usage = result.scalar_one_or_none()
    if usage:
        return usage

    # Create today's record (handle race condition gracefully)
    usage = UsageDaily(
        id=_uuid(),
        tenant_id=tenant_id,
        stat_date=today,
        api_calls=0,
        compression_calls=0,
    )
    db.add(usage)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        result = await db.execute(
            select(UsageDaily).where(
                UsageDaily.tenant_id == tenant_id,
                UsageDaily.stat_date == today,
            )
        )
        usage = result.scalar_one()
    return usage


async def check_and_increment_api_calls(tenant: Tenant, db: AsyncSession) -> None:
    result = await db.execute(
        select(Quota).where(Quota.tenant_id == tenant.tenant_id)
    )
    quota = result.scalar_one_or_none()
    max_calls = quota.max_api_calls_per_day if quota else 1000

    usage = await _get_or_create_usage(tenant.tenant_id, db)

    if usage.api_calls >= max_calls:
        reset_at = (date.today() + timedelta(days=1)).isoformat()
        raise QuotaExceededError("Daily API call limit reached", reset_at=reset_at)

    usage.api_calls += 1
    db.add(usage)
    await db.commit()


async def increment_compression_calls(tenant_id: str, db: AsyncSession) -> None:
    usage = await _get_or_create_usage(tenant_id, db)
    usage.compression_calls += 1
    db.add(usage)
    await db.commit()
