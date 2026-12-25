from hashlib import sha256

import pytest

from booklint.storage import DEFAULT_TENANT_ID, FileStore, StorageError
from booklint.storage.files import MAX_OBJECT_BYTES


def test_put_get_and_dedupe(tmp_path):
    store = FileStore(tmp_path)
    payload = b"PK\x03\x04minimal-epub-bytes"

    first = store.put(DEFAULT_TENANT_ID, payload)
    assert first.tenant_id == DEFAULT_TENANT_ID
    assert first.version == sha256(payload).hexdigest()
    assert first.size_bytes == len(payload)
    assert not first.object_key.startswith("/")
    assert str(tmp_path) not in first.object_key
    assert store.exists(DEFAULT_TENANT_ID, first.version)
    assert store.get(DEFAULT_TENANT_ID, first.version) == payload

    second = store.put(DEFAULT_TENANT_ID, payload)
    assert second == first

    tmp_dir = tmp_path / "tenants" / DEFAULT_TENANT_ID / "tmp"
    assert list(tmp_dir.iterdir()) == []


def test_tenant_isolation(tmp_path):
    store = FileStore(tmp_path)
    payload = b"tenant-a-book"
    stored = store.put("tenant-a", payload)

    assert store.exists("tenant-a", stored.version)
    assert not store.exists("tenant-b", stored.version)
    with pytest.raises(StorageError):
        store.get("tenant-b", stored.version)


@pytest.mark.parametrize(
    "bad_tenant", ["", "../other", "TenantA", "a/b", "a\\b", "-bad", "a" * 65]
)
def test_invalid_tenant_rejected(tmp_path, bad_tenant):
    store = FileStore(tmp_path)
    with pytest.raises(StorageError):
        store.put(bad_tenant, b"content")


@pytest.mark.parametrize("bad_version", ["", "../abc", "abc", "Z" * 64, "a" * 63])
def test_invalid_version_rejected(tmp_path, bad_version):
    store = FileStore(tmp_path)
    with pytest.raises(StorageError):
        store.exists("default", bad_version)
    with pytest.raises(StorageError):
        store.get("default", bad_version)


def test_empty_and_oversized_rejected(tmp_path):
    store = FileStore(tmp_path)
    with pytest.raises(StorageError):
        store.put("default", b"")
    with pytest.raises(StorageError):
        store.put("default", b"x" * (MAX_OBJECT_BYTES + 1))


def test_corrupted_object_detected(tmp_path):
    store = FileStore(tmp_path)
    stored = store.put("default", b"original-bytes")
    target = tmp_path / stored.object_key
    target.write_bytes(b"tampered-bytes")

    with pytest.raises(StorageError):
        store.get("default", stored.version)
