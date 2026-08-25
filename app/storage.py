import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class StoredObject:
    key: str
    sha256: str
    size: int


class LocalStorage:
    def __init__(self, root: Path):
        self.root = root

    def put(self, tenant_id: str, content: bytes) -> StoredObject:
        digest = hashlib.sha256(content).hexdigest()
        key = f"{tenant_id}/{uuid.uuid4()}"
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return StoredObject(key, digest, len(content))

    def read(self, key: str) -> bytes:
        return (self.root / key).read_bytes()
