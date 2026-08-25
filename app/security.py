import hashlib
import hmac

from pwdlib import PasswordHash

passwords = PasswordHash.recommended()


def hash_password(value: str) -> str:
    return passwords.hash(value)


def verify_password(value: str, digest: str) -> bool:
    return passwords.verify(value, digest)


def signed_download_token(file_id: str, tenant_id: str, secret: str) -> str:
    return hmac.new(secret.encode(), f"{tenant_id}:{file_id}".encode(), hashlib.sha256).hexdigest()
