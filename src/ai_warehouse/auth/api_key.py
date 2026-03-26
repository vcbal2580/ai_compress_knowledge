import hashlib
import secrets

_PREFIX = "aiw_"


def generate_api_key(tenant_prefix: str = "") -> tuple[str, str]:
    """
    Generate a raw API key and its SHA-256 hash.

    Returns:
        (raw_key, key_hash) — raw_key is shown to user exactly once;
        only key_hash is stored in the database.
    """
    suffix = secrets.token_hex(24)
    if tenant_prefix:
        raw = f"{_PREFIX}{tenant_prefix[:8]}_{suffix}"
    else:
        raw = f"{_PREFIX}{suffix}"
    return raw, hash_api_key(raw)


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode()).hexdigest()
