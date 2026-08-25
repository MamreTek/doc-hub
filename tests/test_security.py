from app.security import hash_password, signed_download_token, verify_password


def test_password_round_trip():
    digest = hash_password("correct horse battery staple")
    assert verify_password("correct horse battery staple", digest)
    assert not verify_password("wrong", digest)


def test_download_token_is_tenant_bound():
    a = signed_download_token("file", "tenant-a", "secret")
    b = signed_download_token("file", "tenant-b", "secret")
    assert a != b
