"""Minimal Hugging Face client for model installation ("paste a link and install").

Only public models are supported (no token). Two things happen, both triggered by an explicit
user action (AGENTS.md rule 5: model downloads are the only network traffic):

1. `parse_hf_url` turns a pasted link into a repo + revision + subfolder. Accepted forms:
   - `https://huggingface.co/<owner>/<repo>`
   - `https://huggingface.co/<owner>/<repo>/tree/<rev>[/<folder>]`
   - `https://huggingface.co/<owner>/<repo>/blob|resolve/<rev>/<folder>/<file>` (the file's
     containing folder is used)
   - `owner/repo` (short form)
2. `preview` resolves the revision to a commit sha (so every file URL is pinned to an immutable
   commit), calls the tree API (`?recursive=true`) and returns the files to download:
   - LFS files carry their sha256 (`lfs.oid`) and size;
   - small non-LFS files carry a git blob sha1 (`oid`) and size.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import httpx

from ..domain.engine import ModelFile, is_safe_relative_name
from ..domain.errors import DomainError, ErrorCode, ResourceExhaustedError

DEFAULT_HF_ENDPOINT = "https://huggingface.co"
USER_AGENT = "avakit-model-manager/0.1"

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
OWNER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
COMMIT_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
SUGGEST_CLEAN_RE = re.compile(r"[^A-Za-z0-9._-]+")

MAX_HF_FILES = 2048
MAX_HF_TOTAL_BYTES = 32 * 1024 * 1024 * 1024  # 32 GiB

# Hugging Face model cards give a short license id (e.g. "apache-2.0", "cc-by-nc-4.0").
# Known ids map to a commercial-use classification; anything else stays unknown (None) and the
# user can set it on the model card afterwards.
NON_COMMERCIAL_LICENSE_PREFIXES = ("cc-by-nc",)
COMMERCIAL_LICENSE_IDS = {
    "apache-2.0",
    "mit",
    "bsd",
    "bsd-2-clause",
    "bsd-3-clause",
    "isc",
    "zlib",
    "unlicense",
    "cc0-1.0",
    "cc-by-4.0",
    "cc-by-sa-4.0",
    "gpl-2.0",
    "gpl-3.0",
    "lgpl-2.1",
    "lgpl-3.0",
    "agpl-3.0",
    "mpl-2.0",
}


def commercial_use_for_license(license_id: str | None) -> bool | None:
    """Classify a model-card license id as commercial-use allowed / not allowed / unknown."""
    if not isinstance(license_id, str) or not license_id.strip():
        return None
    lic = license_id.strip().lower()
    if lic.startswith(NON_COMMERCIAL_LICENSE_PREFIXES):
        return False
    if lic in COMMERCIAL_LICENSE_IDS:
        return True
    return None


@dataclass(frozen=True)
class HfRef:
    repo: str                 # "owner/name"
    revision: str | None      # None = the repo's default branch
    subdir: str               # "" or a safe relative folder inside the repo


@dataclass(frozen=True)
class HfPreview:
    repo: str
    revision: str             # requested revision or "main"
    commit: str
    subdir: str
    suggested_model_id: str
    license: str | None
    files: tuple[ModelFile, ...]
    total_bytes: int
    commercial_use: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "repo": self.repo,
            "revision": self.revision,
            "commit": self.commit,
            "subdir": self.subdir,
            "suggested_model_id": self.suggested_model_id,
            "license": self.license,
            "commercial_use": self.commercial_use,
            "total_bytes": self.total_bytes,
            "files": [
                {"name": f.name, "size": f.size, "sha256": f.sha256} for f in self.files
            ],
        }


def _allowed_hosts(endpoint: str) -> set[str]:
    ep = urlsplit(endpoint)
    hosts = {"huggingface.co", "www.huggingface.co"}
    if ep.netloc:
        hosts.add(ep.netloc.lower())
    return hosts


def parse_hf_url(url: str, endpoint: str = DEFAULT_HF_ENDPOINT) -> HfRef:
    """Parse a Hugging Face model link into (repo, revision, subfolder)."""
    if not isinstance(url, str) or not url.strip():
        raise DomainError(ErrorCode.INVALID_INPUT, "Hugging Face URL is required")
    text = url.strip()
    allowed = _allowed_hosts(endpoint)
    if "://" not in text:
        first = text.split("/", 1)[0].lower()
        if first in allowed or "." in first or first == "localhost":
            text = "https://" + text
        else:
            text = "https://huggingface.co/" + text
    u = urlsplit(text)
    if u.scheme not in ("http", "https"):
        raise DomainError(ErrorCode.INVALID_INPUT, f"unsupported URL scheme: {url!r}")
    if u.netloc.lower() not in allowed:
        raise DomainError(
            ErrorCode.INVALID_INPUT,
            f"not a Hugging Face URL: {url!r} (expected https://huggingface.co/<owner>/<repo>)",
        )
    parts = [unquote(p) for p in u.path.split("/") if p]
    if len(parts) < 2:
        raise DomainError(
            ErrorCode.INVALID_INPUT,
            f"expected a model URL like https://huggingface.co/<owner>/<repo>, got {url!r}",
        )
    owner, name = parts[0], parts[1]
    if not OWNER_RE.match(owner) or not OWNER_RE.match(name):
        raise DomainError(ErrorCode.INVALID_INPUT, f"invalid Hugging Face repo: {owner}/{name}")
    repo = f"{owner}/{name}"
    rest = parts[2:]
    revision: str | None = None
    subdir = ""
    if not rest:
        pass
    elif rest[0] == "tree":
        if len(rest) >= 2:
            revision = rest[1]
            subdir = "/".join(rest[2:])
    elif rest[0] in ("blob", "resolve"):
        if len(rest) < 2:
            raise DomainError(ErrorCode.INVALID_INPUT, f"missing revision in {url!r}")
        revision = rest[1]
        path = "/".join(rest[2:])
        if "/" in path:
            subdir = path.rsplit("/", 1)[0]
    else:
        raise DomainError(ErrorCode.INVALID_INPUT, f"unsupported Hugging Face URL path: {url!r}")
    if revision is not None:
        if not revision or revision in (".", "..") or "/" in revision:
            raise DomainError(ErrorCode.INVALID_INPUT, f"invalid revision in {url!r}")
    subdir = subdir.strip("/")
    if subdir and not is_safe_relative_name(subdir):
        raise DomainError(ErrorCode.INVALID_INPUT, f"invalid folder path in {url!r}")
    return HfRef(repo=repo, revision=revision, subdir=subdir)


def suggest_model_id(ref: HfRef) -> str:
    """Proposed model id for the UI: the folder name, or the repo name at the repo root."""
    raw = ref.subdir.rsplit("/", 1)[-1] if ref.subdir else ref.repo.split("/", 1)[1]
    cleaned = SUGGEST_CLEAN_RE.sub("-", raw).strip(".-") or "model"
    return cleaned[:120]


def _quote_path(path: str) -> str:
    return "/".join(quote(seg, safe="") for seg in path.split("/"))


async def _get_json(client: httpx.AsyncClient, url: str, what: str) -> Any:
    try:
        resp = await client.get(url)
    except httpx.HTTPError as e:
        raise DomainError(
            ErrorCode.RUNTIME_ERROR, f"could not reach Hugging Face ({what}): {e}"
        ) from e
    if resp.status_code in (401, 403):
        raise DomainError(
            ErrorCode.INVALID_MODEL,
            f"Hugging Face repo is private or gated ({what}): HTTP {resp.status_code}",
        )
    if resp.status_code == 404:
        raise DomainError(
            ErrorCode.MODEL_NOT_FOUND, f"not found on Hugging Face ({what}): HTTP 404"
        )
    if resp.status_code >= 400:
        raise DomainError(
            ErrorCode.RUNTIME_ERROR,
            f"Hugging Face request failed ({what}): HTTP {resp.status_code}",
        )
    try:
        return resp.json()
    except ValueError as e:
        raise DomainError(
            ErrorCode.PROTOCOL_ERROR, f"invalid JSON from Hugging Face ({what})"
        ) from e


async def resolve_revision(
    client: httpx.AsyncClient, endpoint: str, ref: HfRef
) -> tuple[str, str | None]:
    """Resolve the branch/tag to a commit sha (and the model card license if present)."""
    if ref.revision:
        url = f"{endpoint}/api/models/{ref.repo}/revision/{quote(ref.revision, safe='')}"
    else:
        url = f"{endpoint}/api/models/{ref.repo}"
    info = await _get_json(client, url, f"{ref.repo} revision")
    if not isinstance(info, dict):
        raise DomainError(ErrorCode.PROTOCOL_ERROR, "unexpected Hugging Face model info")
    commit = info.get("sha")
    if not isinstance(commit, str) or not COMMIT_RE.match(commit):
        raise DomainError(
            ErrorCode.PROTOCOL_ERROR, "Hugging Face did not return a commit for this model"
        )
    license_id: str | None = None
    card = info.get("cardData")
    if isinstance(card, dict):
        lic = card.get("license")
        if isinstance(lic, str) and lic:
            license_id = lic
        elif isinstance(lic, list) and lic and isinstance(lic[0], str):
            license_id = lic[0]
    return commit.lower(), license_id


async def preview(
    client: httpx.AsyncClient, endpoint: str, ref: HfRef
) -> HfPreview:
    """Resolve `ref` to a commit and list the files under its folder."""
    commit, license_id = await resolve_revision(client, endpoint, ref)
    tree_url = f"{endpoint}/api/models/{ref.repo}/tree/{commit}"
    if ref.subdir:
        tree_url += "/" + _quote_path(ref.subdir)
    tree_url += "?recursive=true"
    data = await _get_json(client, tree_url, f"file list of {ref.subdir or ref.repo}")
    if not isinstance(data, list):
        raise DomainError(ErrorCode.PROTOCOL_ERROR, "unexpected Hugging Face file list")
    prefix = f"{ref.subdir}/" if ref.subdir else ""
    files: list[ModelFile] = []
    for entry in data:
        if not isinstance(entry, dict) or entry.get("type") != "file":
            continue
        path = entry.get("path")
        if not isinstance(path, str) or not path:
            continue
        if prefix:
            if not path.startswith(prefix):
                continue
            rel = path[len(prefix):]
        else:
            rel = path
        if not rel:
            continue
        segments = rel.split("/")
        if any(s.startswith(".") or s == "__MACOSX" for s in segments):
            continue
        if not is_safe_relative_name(rel):
            continue
        size = entry.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            size = None
        sha256: str | None = None
        git_sha1: str | None = None
        lfs = entry.get("lfs")
        if isinstance(lfs, dict) and isinstance(lfs.get("oid"), str):
            oid = lfs["oid"].lower()
            if SHA256_RE.match(oid):
                sha256 = oid
        if sha256 is None:
            oid = entry.get("oid")
            if isinstance(oid, str) and SHA1_RE.match(oid.lower()):
                git_sha1 = oid.lower()
        url = f"{endpoint}/{ref.repo}/resolve/{commit}/{_quote_path(path)}"
        files.append(
            ModelFile(name=rel, url=url, sha256=sha256, size=size, git_sha1=git_sha1)
        )
    if not files:
        raise DomainError(
            ErrorCode.INVALID_MODEL,
            f"no model files found in `{ref.subdir or ref.repo}` on Hugging Face",
        )
    files.sort(key=lambda f: f.name)
    if len(files) > MAX_HF_FILES:
        raise ResourceExhaustedError(
            f"the Hugging Face folder has too many files ({len(files)} > {MAX_HF_FILES})"
        )
    total = sum(f.size or 0 for f in files)
    if total > MAX_HF_TOTAL_BYTES:
        raise ResourceExhaustedError(
            f"the Hugging Face model is too large ({total} bytes > {MAX_HF_TOTAL_BYTES})"
        )
    return HfPreview(
        repo=ref.repo,
        revision=ref.revision or "main",
        commit=commit,
        subdir=ref.subdir,
        suggested_model_id=suggest_model_id(ref),
        license=license_id,
        files=tuple(files),
        total_bytes=total,
        commercial_use=commercial_use_for_license(license_id),
    )


def default_client(timeout: float = 60.0) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
        timeout=httpx.Timeout(timeout, connect=15.0),
    )
