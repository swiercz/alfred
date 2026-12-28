"""Persistent local asset store for Alfred (chat photos, receipts, voice notes, thumbnails).

Stores every downloaded or uploaded media asset permanently on the host bind-mount
(`/data/assets` <-> `deploy/alfred-vm/data/assets`) so assets survive container restarts,
image rebuilds, and bridge resets, and are NEVER re-downloaded from Matrix/Synapse/Signal.

Directory layout under `root_dir`:
  chats/<aa>/<bb>/<key>.<ext>       + <key>.meta.json   (chat photos & attachments)
  thumbs/<aa>/<bb>/<key>_WxH.jpg                        (locally cached resized thumbnails)
  receipts/YYYY/MM/<key>.<ext>      + <key>.meta.json   (receipt photos + Gemma OCR metadata)
  voice/<aa>/<bb>/<key>.<ext>       + <key>.meta.json   (Signal / chat voice notes)
  media/<aa>/<bb>/<key>.<ext>       + <key>.meta.json   (other persistent local assets)

URIs stored in `messages_archive.media_url` may be either:
  - `local://<relative_path>` (direct persistent host file)
  - `mxc://<server>/<media_id>` (transparently indexed by deterministic `source_key(mxc_url)` on disk)
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

log = logging.getLogger("alfred.assets")

DEFAULT_ASSETS_DIR = "/data/assets"
LOCAL_URI_PREFIX = "local://"

_MIME_TO_EXT: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
    "image/heic": ".heic",
    "audio/ogg": ".ogg",
    "audio/opus": ".ogg",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/webm": ".webm",
    "application/pdf": ".pdf",
    "application/json": ".json",
    "text/html": ".html",
    "text/plain": ".txt",
}

_EXT_TO_MIME: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".avif": "image/avif",
    ".heic": "image/heic",
    ".ogg": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".wav": "audio/wav",
    ".webm": "audio/webm",
    ".pdf": "application/pdf",
    ".json": "application/json",
    ".html": "text/html",
    ".txt": "text/plain",
}

_SAFE_CATS = frozenset({"chats", "thumbs", "receipts", "voice", "media"})


@dataclass(frozen=True)
class StoredAsset:
    """Descriptor for a locally persisted asset file."""

    local_uri: str
    rel_path: str
    abs_path: Path
    mime: str
    size_bytes: int
    category: str
    source_ref: str | None = None
    sha256: str = ""
    metadata: dict[str, Any] | None = None


def resolve_default_assets_dir() -> Path:
    env_dir = os.environ.get("ALFRED_ASSETS_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    if Path("/data").is_dir():
        return Path(DEFAULT_ASSETS_DIR)
    # Host fallback when invoked directly from repo root
    repo_root = Path(__file__).resolve().parent.parent
    return repo_root / "deploy" / "alfred-vm" / "data" / "assets"


def source_key(source_ref: str) -> str:
    """Deterministic 32-hex key for an upstream URI (`mxc://...`, `signal:...`, etc.)."""
    return hashlib.sha256(str(source_ref).strip().encode("utf-8")).hexdigest()[:32]


def _normalize_mime(mime: str | None, fallback: str = "application/octet-stream") -> str:
    raw = str(mime or "").split(";", 1)[0].strip().lower()
    return raw or fallback


def _ext_for_mime(mime: str) -> str:
    return _MIME_TO_EXT.get(mime, ".bin")


def _mime_for_path(path: Path, fallback: str = "application/octet-stream") -> str:
    return _EXT_TO_MIME.get(path.suffix.lower(), fallback)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


class LocalAssetStore:
    """Persistent, crash-safe, sharded local filesystem store for Alfred's media assets."""

    def __init__(self, root_dir: str | Path | None = None) -> None:
        self.root = Path(root_dir) if root_dir is not None else resolve_default_assets_dir()
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            log.warning("Could not create assets root %s: %s", self.root, exc)

    def _safe_resolve(self, rel_path: str) -> Path | None:
        clean = str(rel_path or "").strip().lstrip("/")
        if not clean or ".." in Path(clean).parts:
            return None
        root_res = self.root.resolve()
        cand = (root_res / clean).resolve()
        try:
            cand.relative_to(root_res)
        except ValueError:
            return None
        return cand

    def _meta_path_for(self, data_path: Path) -> Path:
        return data_path.with_suffix(data_path.suffix + ".meta.json")

    def _read_meta(self, data_path: Path) -> dict[str, Any]:
        mp = self._meta_path_for(data_path)
        if not mp.is_file():
            return {}
        try:
            raw = json.loads(mp.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}

    def _target_rel_path(
        self,
        *,
        category: str,
        key: str,
        ext: str,
        occurred_at: dt.datetime | None = None,
    ) -> str:
        cat = category if category in _SAFE_CATS else "media"
        safe_key = re.sub(r"[^a-zA-Z0-9._-]", "_", key)[:80]
        if cat == "receipts":
            ts = occurred_at or dt.datetime.now(dt.timezone.utc)
            return f"receipts/{ts.strftime('%Y')}/{ts.strftime('%m')}/{safe_key}{ext}"
        return f"{cat}/{safe_key[:2]}/{safe_key[2:4]}/{safe_key}{ext}"

    def save_bytes(
        self,
        data: bytes,
        *,
        category: str = "chats",
        mime: str = "image/jpeg",
        source_ref: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        occurred_at: dt.datetime | None = None,
    ) -> StoredAsset:
        """Persist `data` atomically on host disk and return its `StoredAsset` descriptor."""
        if not data:
            raise ValueError("Cannot persist empty asset bytes")
        cat = category if category in _SAFE_CATS else "media"
        eff_mime = _normalize_mime(mime, "image/jpeg" if cat in ("chats", "receipts") else "application/octet-stream")
        ext = _ext_for_mime(eff_mime)
        content_sha = hashlib.sha256(data).hexdigest()
        key = source_key(source_ref) if source_ref else content_sha[:32]
        rel = self._target_rel_path(category=cat, key=key, ext=ext, occurred_at=occurred_at)
        abs_p = self._safe_resolve(rel)
        if abs_p is None:
            raise ValueError(f"Unsafe asset path: {rel}")

        if not abs_p.is_file():
            _atomic_write_bytes(abs_p, data)

        meta_obj: dict[str, Any] = {
            "category": cat,
            "mime": eff_mime,
            "size_bytes": len(data),
            "sha256": content_sha,
            "saved_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        }
        if source_ref:
            meta_obj["source_ref"] = str(source_ref)
        if metadata:
            meta_obj["extra"] = dict(metadata)
        _atomic_write_bytes(
            self._meta_path_for(abs_p),
            json.dumps(meta_obj, ensure_ascii=False, indent=2).encode("utf-8"),
        )

        # Also maintain a lightweight O(1) source-ref pointer for receipts (which are date-sharded)
        if source_ref and cat == "receipts":
            idx_rel = f"receipts/.by_source/{key[:2]}/{key}.json"
            idx_p = self._safe_resolve(idx_rel)
            if idx_p is not None:
                _atomic_write_bytes(
                    idx_p,
                    json.dumps({"rel_path": rel, "mime": eff_mime, "source_ref": source_ref}, ensure_ascii=False).encode("utf-8"),
                )

        return StoredAsset(
            local_uri=f"{LOCAL_URI_PREFIX}{rel}",
            rel_path=rel,
            abs_path=abs_p,
            mime=eff_mime,
            size_bytes=len(data),
            category=cat,
            source_ref=source_ref,
            sha256=content_sha,
            metadata=dict(metadata) if metadata else None,
        )

    def update_metadata(self, local_uri: str, extra_updates: Mapping[str, Any]) -> bool:
        """Merge additional metadata (e.g. Gemma OCR receipt fields) into an existing asset's sidecar JSON."""
        asset = self.resolve_asset(local_uri)
        if asset is None:
            return False
        meta = self._read_meta(asset.abs_path)
        extra = dict(meta.get("extra") or {}) if isinstance(meta.get("extra"), dict) else {}
        extra.update(extra_updates)
        meta["extra"] = extra
        _atomic_write_bytes(
            self._meta_path_for(asset.abs_path),
            json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        return True

    def resolve_asset(self, local_uri: str) -> StoredAsset | None:
        """Resolve a `local://...` URI to an existing on-disk `StoredAsset` (or None)."""
        raw = str(local_uri or "").strip()
        if not raw.startswith(LOCAL_URI_PREFIX):
            return None
        rel = raw[len(LOCAL_URI_PREFIX) :].lstrip("/")
        abs_p = self._safe_resolve(rel)
        if abs_p is None or not abs_p.is_file():
            return None
        meta = self._read_meta(abs_p)
        mime = _normalize_mime(meta.get("mime"), _mime_for_path(abs_p))
        cat = str(meta.get("category") or (Path(rel).parts[0] if Path(rel).parts else "media"))
        return StoredAsset(
            local_uri=f"{LOCAL_URI_PREFIX}{rel}",
            rel_path=rel,
            abs_path=abs_p,
            mime=mime,
            size_bytes=abs_p.stat().st_size,
            category=cat,
            source_ref=meta.get("source_ref"),
            sha256=str(meta.get("sha256") or ""),
            metadata=meta.get("extra") if isinstance(meta.get("extra"), dict) else None,
        )

    def read_local_uri(self, local_uri: str) -> tuple[bytes, str] | None:
        asset = self.resolve_asset(local_uri)
        if asset is None:
            return None
        return asset.abs_path.read_bytes(), asset.mime

    def find_by_source(
        self,
        source_ref: str,
        *,
        categories: Sequence[str] = ("chats", "receipts", "voice", "media"),
    ) -> StoredAsset | None:
        """O(1) lookup of a previously cached asset by its upstream URI (`mxc://...`, `signal:...`)."""
        ref = str(source_ref or "").strip()
        if not ref:
            return None
        if ref.startswith(LOCAL_URI_PREFIX):
            return self.resolve_asset(ref)
        key = source_key(ref)
        for cat in categories:
            if cat == "receipts":
                idx_p = self._safe_resolve(f"receipts/.by_source/{key[:2]}/{key}.json")
                if idx_p is not None and idx_p.is_file():
                    try:
                        info = json.loads(idx_p.read_text(encoding="utf-8"))
                        rel = str(info.get("rel_path") or "")
                        if rel:
                            found = self.resolve_asset(f"{LOCAL_URI_PREFIX}{rel}")
                            if found is not None:
                                return found
                    except Exception:
                        pass
                continue
            shard = self._safe_resolve(f"{cat}/{key[:2]}/{key[2:4]}")
            if shard is None or not shard.is_dir():
                continue
            for cand in shard.glob(f"{key}.*"):
                if cand.name.endswith(".meta.json") or cand.name.endswith(".tmp"):
                    continue
                if cand.is_file():
                    rel = cand.relative_to(self.root.resolve()).as_posix()
                    return self.resolve_asset(f"{LOCAL_URI_PREFIX}{rel}")
        return None

    def get_or_create_thumbnail(
        self,
        data: bytes,
        mime: str,
        *,
        cache_key: str,
        width: int = 320,
        height: int = 320,
    ) -> tuple[bytes, str]:
        """Return a locally cached resized JPEG thumbnail, generating it once via ffmpeg if needed."""
        w = max(48, min(int(width or 320), 1024))
        h = max(48, min(int(height or 320), 1024))
        ck = re.sub(r"[^a-zA-Z0-9_-]", "_", source_key(cache_key))[:32]
        thumb_rel = f"thumbs/{ck[:2]}/{ck[2:4]}/{ck}_{w}x{h}.jpg"
        thumb_p = self._safe_resolve(thumb_rel)
        if thumb_p is not None and thumb_p.is_file():
            try:
                return thumb_p.read_bytes(), "image/jpeg"
            except OSError:
                pass

        eff_mime = _normalize_mime(mime, "image/jpeg")
        # Small images or animated GIFs don't need resizing
        if len(data) <= 48 * 1024 or eff_mime == "image/gif":
            return data, eff_mime

        ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin:
            try:
                vf = f"scale='min({w},iw)':'min({h},ih)':force_original_aspect_ratio=decrease"
                proc = subprocess.run(
                    [
                        ffmpeg_bin,
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-i",
                        "pipe:0",
                        "-vf",
                        vf,
                        "-vframes",
                        "1",
                        "-q:v",
                        "4",
                        "-f",
                        "image2pipe",
                        "-vcodec",
                        "mjpeg",
                        "pipe:1",
                    ],
                    input=data,
                    capture_output=True,
                    timeout=8.0,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout:
                    if thumb_p is not None:
                        try:
                            _atomic_write_bytes(thumb_p, proc.stdout)
                        except OSError:
                            pass
                    return proc.stdout, "image/jpeg"
            except Exception as exc:
                log.debug("Local thumbnail generation skipped (%s): %s", cache_key, exc)

        return data, eff_mime

    def list_receipts(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """List locally stored receipt assets (newest first) with parsed OCR metadata."""
        rdir = self._safe_resolve("receipts")
        if rdir is None or not rdir.is_dir():
            return []
        root_res = self.root.resolve()
        items: list[tuple[float, dict[str, Any]]] = []
        for p in rdir.rglob("*"):
            if not p.is_file() or ".by_source" in p.parts:
                continue
            if p.name.endswith(".meta.json") or p.name.endswith(".tmp"):
                continue
            try:
                st = p.stat()
                rel = p.relative_to(root_res).as_posix()
                meta = self._read_meta(p)
                items.append(
                    (
                        st.st_mtime,
                        {
                            "local_uri": f"{LOCAL_URI_PREFIX}{rel}",
                            "rel_path": rel,
                            "mime": _normalize_mime(meta.get("mime"), _mime_for_path(p)),
                            "size_bytes": st.st_size,
                            "saved_at": meta.get("saved_at"),
                            "extra": meta.get("extra") if isinstance(meta.get("extra"), dict) else {},
                        },
                    )
                )
            except OSError:
                continue
        items.sort(key=lambda t: t[0], reverse=True)
        return [x for _, x in items[: max(1, int(limit))]]

    def summary(self) -> dict[str, Any]:
        """Compute per-category counts and disk usage of all locally persisted assets."""
        cats = {c: {"files": 0, "size_bytes": 0} for c in ("chats", "receipts", "voice", "thumbs", "media")}
        total_files = 0
        total_bytes = 0
        if self.root.is_dir():
            root_res = self.root.resolve()
            for p in root_res.rglob("*"):
                if not p.is_file():
                    continue
                if p.name.endswith(".meta.json") or p.name.endswith(".tmp") or ".by_source" in p.parts:
                    continue
                try:
                    sz = p.stat().st_size
                except OSError:
                    continue
                rel_parts = p.relative_to(root_res).parts
                cat = rel_parts[0] if rel_parts and rel_parts[0] in cats else "media"
                cats[cat]["files"] += 1
                cats[cat]["size_bytes"] += sz
                total_files += 1
                total_bytes += sz
        return {
            "root_dir": str(self.root),
            "exists": self.root.is_dir(),
            "total_files": total_files,
            "total_bytes": total_bytes,
            "total_mib": round(total_bytes / (1024 * 1024), 2),
            "categories": {
                k: {**v, "size_mib": round(v["size_bytes"] / (1024 * 1024), 2)} for k, v in cats.items()
            },
        }


_DEFAULT_STORE: LocalAssetStore | None = None


def get_default_asset_store() -> LocalAssetStore:
    global _DEFAULT_STORE
    desired = resolve_default_assets_dir()
    if _DEFAULT_STORE is None or _DEFAULT_STORE.root != desired:
        _DEFAULT_STORE = LocalAssetStore(desired)
    return _DEFAULT_STORE
