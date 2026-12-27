"""ArtifactStore tests: SQLite schema/migration, file-backed artifacts, parent chain, delete."""
from pathlib import Path

import pytest

from avakit.domain.artifact import ArtifactKind
from avakit.domain.errors import ArtifactNotFoundError, DomainError, ErrorCode
from avakit.infrastructure.artifact_store import ArtifactStore, is_safe_artifact_id, new_artifact_id
from avakit.infrastructure.db import Database


@pytest.fixture()
def store(tmp_path: Path):
    db = Database(tmp_path / "avakit.db")
    store = ArtifactStore(db, tmp_path / "artifacts")
    yield store
    db.close()


def test_migration_sets_schema_version_and_tables(tmp_path):
    from avakit.infrastructure.db import SCHEMA_VERSION

    db = Database(tmp_path / "avakit.db")
    assert db.schema_version() == SCHEMA_VERSION >= 2
    cols = [r["name"] for r in db.conn.execute("PRAGMA table_info(artifacts)").fetchall()]
    for c in ["id", "kind", "path", "text", "meta_json", "parent_id", "engine_id", "created_at"]:
        assert c in cols
    # migration 2 adds model_state; migration 3 adds settings and pipelines
    mcols = [r["name"] for r in db.conn.execute("PRAGMA table_info(model_state)").fetchall()]
    assert "state" in mcols and "downloaded_bytes" in mcols
    for table in ("settings", "pipelines"):
        cols = [r["name"] for r in db.conn.execute(f"PRAGMA table_info({table})").fetchall()]
        assert cols, table
    # re-opening an existing database is idempotent
    db2 = Database(tmp_path / "avakit.db")
    assert db2.schema_version() == SCHEMA_VERSION
    db.close()
    db2.close()


def test_id_validation():
    aid = new_artifact_id()
    assert is_safe_artifact_id(aid)
    for bad in ["", "../x", "ABCDEF", "a" * 31, "g" * 32, "@/etc/passwd", None, 123]:
        assert not is_safe_artifact_id(bad)


def test_create_text_artifact(store):
    a = store.create(ArtifactKind.TEXT, {"language": "fa"}, text="سلام دنیا")
    assert is_safe_artifact_id(a.id)
    assert a.kind == ArtifactKind.TEXT
    assert a.text == "سلام دنیا"
    assert a.path is None
    assert a.size_bytes == len("سلام دنیا".encode("utf-8"))
    got = store.get(a.id)
    assert got.text == "سلام دنیا"
    assert got.meta_json["language"] == "fa"
    assert got.meta_json["mime"] == "text/plain; charset=utf-8"
    assert got.valid is True


def test_create_audio_artifact_writes_file(store):
    data = b"RIFF" + bytes(100)
    a = store.create(ArtifactKind.AUDIO, {"sample_rate": 16000}, data=data, ext="wav", engine_id="dpdfnet")
    assert a.path is not None
    p = Path(a.path)
    assert p.is_file()
    assert p.parent == store.artifacts_dir
    assert p.read_bytes() == data
    assert a.size_bytes == len(data)
    assert a.mime == "audio/wav"
    assert a.engine_id == "dpdfnet"


def test_create_image_from_source_path(store, tmp_path):
    src = tmp_path / "page.png"
    src.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 10)
    a = store.create(ArtifactKind.IMAGE, {}, source_path=src, artifact_id="a" * 32)
    assert Path(a.path) == store.artifacts_dir / f"{'a' * 32}.png"
    assert Path(a.path).read_bytes() == src.read_bytes()
    assert a.mime == "image/png"


def test_create_rejects_bad_extension_and_id(store):
    with pytest.raises(DomainError) as ei:
        store.create(ArtifactKind.AUDIO, {}, data=b"x", ext="../evil")
    assert ei.value.code == ErrorCode.INVALID_REQUEST
    with pytest.raises(DomainError) as ei:
        store.create(ArtifactKind.AUDIO, {}, data=b"x", artifact_id="../../etc/passwd")
    assert ei.value.code == ErrorCode.INVALID_REQUEST
    with pytest.raises(DomainError) as ei:
        store.create(ArtifactKind.AUDIO, {})  # neither data nor source_path
    assert ei.value.code == ErrorCode.ARTIFACT_WRITE_FAILED


def test_create_with_missing_source_raises_invalid_input(store, tmp_path):
    with pytest.raises(DomainError) as ei:
        store.create(ArtifactKind.PDF, {}, source_path=tmp_path / "nope.pdf")
    assert ei.value.code == ErrorCode.INVALID_INPUT
    assert list(store.artifacts_dir.glob("*")) == []


def test_parent_chain_and_children(store):
    root = store.create(ArtifactKind.AUDIO, {}, data=b"a", ext="wav")
    mid = store.create(ArtifactKind.TEXT, {}, text="t", parent_id=root.id)
    leaf = store.create(ArtifactKind.AUDIO, {}, data=b"b", ext="wav", parent_id=mid.id)
    chain = store.chain(leaf.id)
    assert [a.id for a in chain] == [root.id, mid.id, leaf.id]
    assert [a.id for a in store.children(root.id)] == [mid.id]
    assert [a.id for a in store.children(mid.id)] == [leaf.id]
    assert store.children(leaf.id) == []


def test_chain_with_missing_parent_stops_gracefully(store, tmp_path):
    root = store.create(ArtifactKind.TEXT, {}, text="r")
    child = store.create(ArtifactKind.TEXT, {}, text="c", parent_id=root.id)
    # simulate a vanished parent row (foreign_keys temporarily off in raw connection)
    with store.db.lock, store.db.conn:
        store.db.conn.execute("PRAGMA foreign_keys=OFF")
        store.db.conn.execute("DELETE FROM artifacts WHERE id = ?", (root.id,))
    assert [a.id for a in store.chain(child.id)] == [child.id]
    assert store.get(child.id).parent_id == root.id


def test_list_filter_order_limit(store):
    ids = []
    for i in range(5):
        kind = ArtifactKind.TEXT if i % 2 == 0 else ArtifactKind.AUDIO
        kwargs = {"text": f"t{i}"} if kind == ArtifactKind.TEXT else {"data": b"x", "ext": "wav"}
        ids.append(store.create(kind, {"i": i}, **kwargs).id)
    all_items = store.list()
    assert len(all_items) == 5
    texts = store.list(kind="text")
    assert len(texts) == 3 and all(a.kind == ArtifactKind.TEXT for a in texts)
    audios = store.list(kind=ArtifactKind.AUDIO)
    assert len(audios) == 2
    limited = store.list(limit=2, offset=1)
    assert len(limited) == 2
    assert store.count() == 5
    assert store.count("audio") == 2
    with pytest.raises(DomainError):
        store.list(kind="video")


def test_get_missing_and_invalid_id(store):
    with pytest.raises(ArtifactNotFoundError) as ei:
        store.get("f" * 32)
    assert ei.value.code == ErrorCode.ARTIFACT_NOT_FOUND
    with pytest.raises(ArtifactNotFoundError):
        store.get("../../etc/passwd")
    assert not store.exists("f" * 32)
    assert not store.exists("../x")


def test_delete_removes_row_and_file_and_detaches_children(store):
    parent = store.create(ArtifactKind.AUDIO, {}, data=b"123", ext="wav")
    child = store.create(ArtifactKind.TEXT, {}, text="derived", parent_id=parent.id)
    p = Path(parent.path)
    assert p.is_file()
    store.delete(parent.id)
    assert not p.exists()
    assert not store.exists(parent.id)
    c = store.get(child.id)
    assert c.parent_id is None
    with pytest.raises(ArtifactNotFoundError):
        store.delete(parent.id)


def test_valid_false_when_file_missing(store):
    a = store.create(ArtifactKind.AUDIO, {}, data=b"abc", ext="wav")
    Path(a.path).unlink()
    got = store.get(a.id)
    assert got.valid is False
    assert store.verify_files() == 1
    rows = store.db.conn.execute("SELECT valid FROM artifacts WHERE id = ?", (a.id,)).fetchone()
    assert rows["valid"] == 0


def test_persistence_across_reopen(tmp_path):
    db = Database(tmp_path / "avakit.db")
    s1 = ArtifactStore(db, tmp_path / "artifacts")
    a = s1.create(ArtifactKind.TEXT, {"k": "v"}, text="hello")
    db.close()
    db2 = Database(tmp_path / "avakit.db")
    s2 = ArtifactStore(db2, tmp_path / "artifacts")
    got = s2.get(a.id)
    assert got.text == "hello"
    assert got.meta_json["k"] == "v"
    db2.close()


def test_kind_check_constraint(store):
    import sqlite3

    with pytest.raises(sqlite3.IntegrityError):
        with store.db.lock, store.db.conn:
            store.db.conn.execute(
                "INSERT INTO artifacts(id, kind, meta_json, created_at) VALUES (?,?,?,?)",
                ("b" * 32, "video", "{}", 1),
            )
