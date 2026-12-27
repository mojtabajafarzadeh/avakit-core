"""Unit tests for the Hugging Face URL parser and file-list preview (no real network)."""
import asyncio
import hashlib

import httpx
import pytest

from avakit.domain.errors import DomainError, ErrorCode
from avakit.infrastructure.huggingface import (
    HfRef,
    commercial_use_for_license,
    parse_hf_url,
    preview,
    resolve_revision,
    suggest_model_id,
)

EP = "https://huggingface.co"
COMMIT = "b446ce463298e0b45565b8885c6ab5d74b5e141e"


def _git_sha1(data: bytes) -> str:
    h = hashlib.sha1()
    h.update(f"blob {len(data)}\0".encode())
    h.update(data)
    return h.hexdigest()


def test_parse_hf_url_accepts_repo_tree_blob_and_shorthand():
    assert parse_hf_url("https://huggingface.co/bgub/pokka") == HfRef("bgub/pokka", None, "")
    assert parse_hf_url("bgub/pokka") == HfRef("bgub/pokka", None, "")
    assert parse_hf_url("huggingface.co/bgub/pokka/tree/main/pokka-q8") == HfRef(
        "bgub/pokka", "main", "pokka-q8"
    )
    assert parse_hf_url("https://huggingface.co/bgub/pokka/tree/v1/") == HfRef(
        "bgub/pokka", "v1", ""
    )
    assert parse_hf_url(
        f"https://huggingface.co/bgub/pokka/resolve/{COMMIT}/pokka-q8/model.safetensors"
    ) == HfRef("bgub/pokka", COMMIT, "pokka-q8")
    assert parse_hf_url("https://huggingface.co/bgub/pokka/blob/main/config.json") == HfRef(
        "bgub/pokka", "main", ""
    )


@pytest.mark.parametrize(
    "url",
    [
        "",
        "https://example.com/bgub/pokka",
        "https://huggingface.co/onlyowner",
        "https://huggingface.co/bgub/pokka/tree/main/../x",
        "ftp://huggingface.co/a/b",
        "https://huggingface.co/bgub/pokka/issues/1",
    ],
)
def test_parse_hf_url_rejects_invalid(url):
    with pytest.raises(DomainError) as ei:
        parse_hf_url(url)
    assert ei.value.code == ErrorCode.INVALID_INPUT


def test_suggest_model_id():
    assert suggest_model_id(HfRef("bgub/pokka", None, "pokka-q8")) == "pokka-q8"
    assert suggest_model_id(HfRef("bgub/pokka", None, "")) == "pokka"
    assert suggest_model_id(HfRef("o/r", None, "a/b bubble!")) == "b-bubble"


@pytest.mark.parametrize(
    ("license_id", "expected"),
    [
        ("apache-2.0", True),
        ("MIT", True),
        ("cc-by-4.0", True),
        ("cc-by-nc-4.0", False),
        ("CC-BY-NC-SA-4.0", False),
        ("cc-by-nc-nd-4.0", False),
        ("other", None),
        ("", None),
        (None, None),
    ],
)
def test_commercial_use_for_license(license_id, expected):
    assert commercial_use_for_license(license_id) is expected


def test_preview_lists_tree_files_and_skips_hidden():
    files = {
        "folder/model.safetensors": b"LFS-DATA",
        "folder/config.json": b'{"a":1}',
        "folder/.hidden": b"x",
        "folder/__MACOSX/junk": b"y",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path in ("/api/models/owner/repo", "/api/models/owner/repo/revision/main"):
            return httpx.Response(200, json={"sha": COMMIT, "cardData": {"license": "apache-2.0"}})
        if request.url.path == f"/api/models/owner/repo/tree/{COMMIT}/folder":
            assert request.url.params.get("recursive") == "true"
            entries = [{"type": "directory", "path": "folder/sub", "size": 0}]
            for path, data in files.items():
                entry = {
                    "type": "file",
                    "path": path,
                    "size": len(data),
                    "oid": _git_sha1(data),
                }
                if path.endswith(".safetensors"):
                    entry["lfs"] = {"oid": hashlib.sha256(data).hexdigest(), "size": len(data)}
                entries.append(entry)
            return httpx.Response(200, json=entries)
        return httpx.Response(404, json={"error": "not found"})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await preview(c, EP, HfRef("owner/repo", "main", "folder"))

    p = asyncio.run(go())
    assert p.commit == COMMIT and p.license == "apache-2.0" and p.repo == "owner/repo"
    assert p.commercial_use is True
    assert p.subdir == "folder" and p.suggested_model_id == "folder"
    names = [f.name for f in p.files]
    assert names == ["config.json", "model.safetensors"]
    assert p.total_bytes == sum(len(files[f"folder/{n}"]) for n in names)
    lfs = next(f for f in p.files if f.name == "model.safetensors")
    assert lfs.sha256 == hashlib.sha256(files["folder/model.safetensors"]).hexdigest()
    assert lfs.git_sha1 is None
    assert lfs.url == f"{EP}/owner/repo/resolve/{COMMIT}/folder/model.safetensors"
    blob = next(f for f in p.files if f.name == "config.json")
    assert blob.sha256 is None and blob.git_sha1 == _git_sha1(files["folder/config.json"])
    d = p.to_dict()
    assert d["suggested_model_id"] == "folder"
    assert d["commercial_use"] is True
    assert d["files"][0] == {
        "name": "config.json",
        "size": len(files["folder/config.json"]),
        "sha256": None,
    }


def test_resolve_revision_uses_revision_endpoint_and_maps_errors():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.path == "/api/models/owner/repo/revision/v2":
            return httpx.Response(200, json={"sha": COMMIT, "cardData": {}})
        return httpx.Response(404)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await resolve_revision(c, EP, HfRef("owner/repo", "v2", ""))

    sha, lic = asyncio.run(go())
    assert sha == COMMIT and lic is None
    assert calls == [f"{EP}/api/models/owner/repo/revision/v2"]

    async def go_status(status: int, fn):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(status))
        ) as c:
            return await fn(c)

    with pytest.raises(DomainError) as ei:
        asyncio.run(go_status(404, lambda c: resolve_revision(c, EP, HfRef("o/r", None, ""))))
    assert ei.value.code == ErrorCode.MODEL_NOT_FOUND

    with pytest.raises(DomainError) as ei:
        asyncio.run(go_status(403, lambda c: preview(c, EP, HfRef("o/r", None, ""))))
    assert ei.value.code == ErrorCode.INVALID_MODEL


def test_preview_empty_folder_is_invalid_model():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/models/o/r":
            return httpx.Response(200, json={"sha": COMMIT})
        return httpx.Response(200, json=[{"type": "directory", "path": "empty", "size": 0}])

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await preview(c, EP, HfRef("o/r", None, "empty"))

    with pytest.raises(DomainError) as ei:
        asyncio.run(go())
    assert ei.value.code == ErrorCode.INVALID_MODEL
