from app.security import (
    hash_password,
    signed_download_token,
    verify_download_token,
    verify_password,
)


def test_password_round_trip():
    digest = hash_password("correct horse battery staple")
    assert verify_password("correct horse battery staple", digest)
    assert not verify_password("wrong", digest)


def test_download_token_is_tenant_bound():
    a = signed_download_token("file", "tenant-a", "secret")
    b = signed_download_token("file", "tenant-b", "secret")
    assert a != b


def test_download_token_verification_rejects_tampering_and_wrong_secret():
    token = signed_download_token("file-1", "tenant-a", "secret")
    assert verify_download_token(token, "secret", 300) == {
        "file_id": "file-1",
        "tenant_id": "tenant-a",
    }
    assert verify_download_token(f"{token}x", "secret", 300) is None
    assert verify_download_token(token, "different-secret", 300) is None
    assert verify_download_token(token, "secret", -1) is None
