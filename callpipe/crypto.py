"""Encryption of raw transcripts, with a separate key per tenant.

The key per tenant is derived from one master key with HKDF, so a leaked tenant key
or a row copied into the wrong tenant stays unreadable.
"""

import base64
import os
from pathlib import Path

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


def load_or_create_master_key(path: Path) -> bytes:
    """PII_MASTER_KEY wins. Otherwise a generated key is kept in a private volume."""
    from_env = os.environ.get("PII_MASTER_KEY")
    if from_env:
        return from_env.encode()
    if path.exists():
        return path.read_bytes().strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key()
    try:
        # O_EXCL: when several workers start together, exactly one creates the key.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return _read_when_written(path)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return key


def _read_when_written(path: Path) -> bytes:
    import time

    for _ in range(50):
        key = path.read_bytes().strip()
        if key:
            return key
        time.sleep(0.1)
    raise RuntimeError(f"key file {path} stayed empty")


class TenantCipher:
    def __init__(self, master_key: bytes):
        self._master = master_key

    def _fernet(self, tenant_id: str) -> Fernet:
        derived = HKDF(
            algorithm=hashes.SHA256(), length=32, salt=None,
            info=b"raw-transcript:" + tenant_id.encode(),
        ).derive(self._master)
        return Fernet(base64.urlsafe_b64encode(derived))

    def encrypt(self, tenant_id: str, text: str) -> bytes:
        return self._fernet(tenant_id).encrypt(text.encode())

    def decrypt(self, tenant_id: str, token: bytes) -> str:
        return self._fernet(tenant_id).decrypt(bytes(token)).decode()
