from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from pwdlib import PasswordHash

passwords = PasswordHash.recommended()


def hash_password(value: str) -> str:
    return passwords.hash(value)


def verify_password(value: str, digest: str) -> bool:
    return passwords.verify(value, digest)


def signed_download_token(file_id: str, tenant_id: str, secret: str) -> str:
    serializer = URLSafeTimedSerializer(secret, salt="source-download")
    return serializer.dumps({"file_id": file_id, "tenant_id": tenant_id})


def verify_download_token(token: str, secret: str, max_age: int) -> dict[str, str] | None:
    serializer = URLSafeTimedSerializer(secret, salt="source-download")
    try:
        payload = serializer.loads(token, max_age=max_age)
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(payload, dict) or set(payload) != {"file_id", "tenant_id"}:
        return None
    return payload
