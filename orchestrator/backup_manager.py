"""Selective Single-Archive Backup & Restore Engine for Alfred (Host + Admin UI + CLI).

Creates and restores a single portable `.tar.gz` archive saved directly on the host
(`deploy/alfred-vm/data/backups` <-> `/data/backups`) containing:
  - `manifest.json` (schema v2, timestamp, tag, component inventory, counts, SHA-256 checksums,
    `includes_secrets` flag)
  - Independently selectable components:
      * `config`       — `.env` (safe non-secret JSON + optional full secrets `.env`) & router training tables
      * `integrations` — Google/ICS calendars, chat scope overrides, ignored chats, bridge health,
                         + optional paired bridge DBs (`synapse`, `mautrix_whatsapp`, `mautrix_meta`)
                         and bridge Docker volumes (`signal_cli_config`, `synapse_data` sans media_store,
                         `mautrix_whatsapp_data`, `mautrix_meta_data`, `bridge_registrations`)
      * `persons`      — Household & contacts directory (`persons`)
      * `memory_l1`    — L1 raw transcripts (`memory_l1`)
      * `memory_l2`    — L2 episodic conversation summaries (`memory_l2`)
      * `memory_l3`    — L3 semantic facts, sources, Knowledge Graph (`kg_*`), `kb_jobs`
      * `messages`     — Messenger / WhatsApp / Signal archive (`messages_archive`, `message_digests`)
      * `sentiment`    — Sentiment records, threads, reports, and learning examples (`sentiment_*`)
      * `proactive`    — Proactive reminders & notifications
      * `biometrics`   — Local voiceprints & WAV samples (`/data/voiceprints`)
      * `assets`       — Persistent local media assets: chat photos, receipts, voice notes (`/data/assets`)
      * `audit`        — Actions, egress, and vault access audit logs

Works identically from:
  1. Admin UI inside `alfred-admin-ui-1` (via `/var/run/docker.sock`)
  2. Host terminal CLI (`./deploy/alfred-vm/tools/alfred_backup.sh` or `python3 -m orchestrator.backup_manager`)
  3. Isolated unit tests (injectable transport & temp directories)
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import http.client
import io
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

log = logging.getLogger("alfred.backup")

BACKUP_ARCHIVE_SCHEMA = "alfred-archive-backup-v2"
DEFAULT_BACKUPS_DIR = "/data/backups"
DEFAULT_ASSETS_DIR = "/data/assets"
DEFAULT_VOICEPRINTS_DIR = "/data/voiceprints"
DEFAULT_ENV_FILE = "/config/.env"

# Bridge PostgreSQL DBs & Docker volumes paired with `integrations`
BRIDGE_PG_DATABASES: tuple[str, ...] = ("synapse", "mautrix_whatsapp", "mautrix_meta")
BRIDGE_DOCKER_VOLUMES: tuple[dict[str, Any], ...] = (
    {"volume": "alfred_signal_cli_config", "label": "Signal CLI (sparowane konto i klucze)", "excludes": ()},
    {
        "volume": "alfred_synapse_data",
        "label": "Matrix Synapse (klucz podpisu + homeserver.yaml, bez media_store)",
        "excludes": ("./media_store", "media_store"),
    },
    {"volume": "alfred_mautrix_whatsapp_data", "label": "Mostek WhatsApp (konfiguracja)", "excludes": ()},
    {"volume": "alfred_mautrix_meta_data", "label": "Mostek Messenger (konfiguracja)", "excludes": ()},
    {"volume": "alfred_bridge_registrations", "label": "Rejestracje mostków Matrix", "excludes": ()},
)
BRIDGE_SERVICES_TO_STOP: tuple[str, ...] = (
    "mautrix-whatsapp",
    "mautrix-meta",
    "matrix-synapse",
    "signal-api",
)

# Non-secret env keys safe to include in `config/env_safe.json` even when `include_secrets=False`.
# (Matches non-secret editable keys in admin_server.CONFIG_SCHEMA.)
_SECRET_ENV_SUBSTRINGS = ("TOKEN", "KEY", "SECRET", "PASSWORD", "PASS", "COOKIE", "CREDENTIAL", "SYNC_ACCOUNTS")


@dataclass(frozen=True)
class BackupComponentSpec:
    id: str
    label: str
    description: str
    group: str
    pg_tables: tuple[str, ...] = ()
    dir_kind: str | None = None  # "voiceprints" | "assets"
    includes_env: bool = False
    includes_bridges: bool = False
    contains_secrets: bool = False
    default_selected: bool = True
    restart_services: tuple[str, ...] = ()


# Deterministic order respects PostgreSQL table dependencies when restoring multiple components
BACKUP_COMPONENTS: tuple[BackupComponentSpec, ...] = (
    BackupComponentSpec(
        id="config",
        label="Konfiguracja (.env i router)",
        description="Ustawienia Alfreda (.env), progi STT/TTS/biometrii, proaktywność oraz przykłady treningowe routera.",
        group="system",
        pg_tables=("router_training_examples", "router_training_queue"),
        includes_env=True,
        contains_secrets=True,
        default_selected=True,
        restart_services=("orchestrator", "audio-gateway"),
    ),
    BackupComponentSpec(
        id="integrations",
        label="Integracje (sparowane konta i kalendarze)",
        description="Kalendarze Google/ICS (z tokenami OAuth), konta e-paragonów (Lidl Plus / Moja Biedronka), zakresy czatów, ignorowane czaty oraz sesje mostków WhatsApp, Messenger i Signal.",
        group="integrations",
        pg_tables=("calendar_accounts", "calendar_sources", "receipt_provider_accounts", "bridge_health", "chat_scope_overrides", "ignored_chats"),
        includes_bridges=True,
        contains_secrets=True,
        default_selected=True,
        restart_services=("orchestrator", "matrix-synapse", "mautrix-whatsapp", "mautrix-meta", "signal-api"),
    ),
    BackupComponentSpec(
        id="persons",
        label="Katalog osób",
        description="Profile domowników i kontaktów, numery telefonów, mapowania WhatsApp/Messenger/Signal, aliasy i odmiany imion.",
        group="knowledge",
        pg_tables=("persons",),
        default_selected=True,
    ),
    BackupComponentSpec(
        id="memory_l1",
        label="Pamięć L1 (transkrypcje)",
        description="Surowe i poprawione transkrypcje mowy (L1) w PostgreSQL.",
        group="memory",
        pg_tables=("memory_l1",),
        default_selected=True,
    ),
    BackupComponentSpec(
        id="memory_l2",
        label="Pamięć L2 (wątki rozmów)",
        description="Skondensowane wątki rozmów L2 wraz z embeddingami pgvector.",
        group="memory",
        pg_tables=("memory_l2",),
        default_selected=True,
    ),
    BackupComponentSpec(
        id="memory_l3",
        label="Pamięć L3 i Graf Wiedzy (KG)",
        description="Fakty długoterminowe L3 (wspólne + sejfy), powiązania źródłowe L2↔L3, encje i relacje Grafu Wiedzy oraz historia Dreaming.",
        group="memory",
        pg_tables=(
            "memory_l3",
            "memory_l3_sources",
            "kg_entities",
            "kg_relations",
            "kg_entity_links",
            "kg_duplicate_ignores",
            "kb_jobs",
        ),
        default_selected=True,
    ),
    BackupComponentSpec(
        id="messages",
        label="Historia komunikatorów (WA / Messenger / Signal)",
        description="Zarchiwizowane wiadomości tekstowe, głosówki (transkrypcje), metadane zdjęć oraz streszczenia czatów.",
        group="chats",
        pg_tables=("messages_archive", "message_digests"),
        default_selected=True,
    ),
    BackupComponentSpec(
        id="sentiment",
        label="Analiza sentymentu i uczenie",
        description="Oceny sentymentu wypowiedzi/wątków, raporty opisowe oraz Twoje korekty uczące (few-shot).",
        group="chats",
        pg_tables=("sentiment_records", "sentiment_threads", "sentiment_reports", "sentiment_training_examples"),
        default_selected=True,
    ),
    BackupComponentSpec(
        id="proactive",
        label="Proaktywność i powiadomienia",
        description="Przypomnienia proaktywne, kolejka alertów i historia powiadomień.",
        group="system",
        pg_tables=("proactive_reminders", "notifications"),
        default_selected=True,
    ),
    BackupComponentSpec(
        id="shopping_expenses",
        label="Lista zakupów, wydatki, opłaty i pojazdy",
        description="Pozycje listy zakupów, garaż pojazdów, zakupy/paragony/faktury, opłaty i kotwice edytowanych wiadomości Signal.",
        group="knowledge",
        pg_tables=("shopping_items", "vehicles", "recurring_expenses", "expenses", "product_category_examples", "signal_editable_messages"),
        default_selected=True,
    ),
    BackupComponentSpec(
        id="biometrics",
        label="Biometria głosu (wzorce i próbki WAV)",
        description="Lokalne wektory głosowe domowników/Osoba#, progi biometrii i nagrania WAV z /data/voiceprints.",
        group="media",
        dir_kind="voiceprints",
        default_selected=True,
        restart_services=("audio-gateway",),
    ),
    BackupComponentSpec(
        id="assets",
        label="Lokalne assety (zdjęcia czatów, paragony, głosówki)",
        description="Wszystkie lokalnie zapisane pliki multimedialne z /data/assets (zdjęcia z komunikatorów, paragony + OCR, głosówki).",
        group="media",
        dir_kind="assets",
        default_selected=True,
    ),
    BackupComponentSpec(
        id="audit",
        label="Logi audytu, akcji i egressu",
        description="Dziennik akcji Home Assistant, log zapytań chmurowych (egress) i dostępu do sejfów.",
        group="system",
        pg_tables=("actions_log", "egress_log", "vault_access_log"),
        default_selected=False,
    ),
)

COMPONENT_BY_ID: dict[str, BackupComponentSpec] = {c.id: c for c in BACKUP_COMPONENTS}
ALL_COMPONENT_IDS: tuple[str, ...] = tuple(c.id for c in BACKUP_COMPONENTS)

BACKUP_PRESETS: dict[str, dict[str, Any]] = {
    "full": {
        "label": "Pełny backup (wszystko)",
        "components": list(ALL_COMPONENT_IDS),
    },
    "core_no_media": {
        "label": "Lekki codzienny (bez mediów i logów audytu)",
        "components": [c.id for c in BACKUP_COMPONENTS if c.id not in ("assets", "audit")],
    },
    "config_and_integrations": {
        "label": "Konfiguracja + Integracje + Osoby",
        "components": ["config", "integrations", "persons"],
    },
    "memory_and_chats": {
        "label": "Pamięć L1–L3 + Czaty + Zakupy/Wydatki",
        "components": ["persons", "memory_l1", "memory_l2", "memory_l3", "messages", "sentiment", "shopping_expenses"],
    },
    "media_and_biometrics": {
        "label": "Tylko lokalne assety + biometria",
        "components": ["biometrics", "assets"],
    },
}


# ---------------------------------------------------------------------------
# Path & Env Helpers
# ---------------------------------------------------------------------------


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def resolve_default_backups_dir() -> Path:
    env_dir = os.environ.get("ALFRED_BACKUPS_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    if Path("/data").is_dir():
        return Path(DEFAULT_BACKUPS_DIR)
    return _repo_root() / "deploy" / "alfred-vm" / "data" / "backups"


def resolve_default_assets_dir() -> Path:
    env_dir = os.environ.get("ALFRED_ASSETS_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    if Path("/data").is_dir():
        return Path(DEFAULT_ASSETS_DIR)
    return _repo_root() / "deploy" / "alfred-vm" / "data" / "assets"


def resolve_default_voiceprints_dir() -> Path:
    vp_file = os.environ.get("ALFRED_VOICEPRINTS_FILE", "").strip()
    if vp_file:
        return Path(vp_file).parent
    if Path("/data/voiceprints").is_dir():
        return Path(DEFAULT_VOICEPRINTS_DIR)
    return _repo_root() / "deploy" / "alfred-vm" / "data" / "voiceprints"


def resolve_default_env_file() -> Path:
    env_f = os.environ.get("ALFRED_ENV_FILE", "").strip()
    if env_f and Path(env_f).exists():
        return Path(env_f)
    if Path(DEFAULT_ENV_FILE).exists():
        return Path(DEFAULT_ENV_FILE)
    return _repo_root() / "deploy" / "alfred-vm" / ".env"


def _parse_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
            v = v[1:-1]
        if k:
            out[k] = v
    return out


def _is_secret_env_key(key: str) -> bool:
    up = (key or "").strip().upper()
    return any(tok in up for tok in _SECRET_ENV_SUBSTRINGS)


def _update_env_file(path: Path, updates: Mapping[str, str]) -> list[str]:
    """Update/append keys in a `.env` file while preserving comments and unrelated keys."""
    if not updates:
        return []
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.is_file() else []
    remaining = {str(k): str(v) for k, v in updates.items()}
    out_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            out_lines.append(line)
            continue
        k, _ = stripped.split("=", 1)
        k = k.strip()
        if k in remaining:
            val = remaining.pop(k)
            out_lines.append(f"{k}={_format_env_val(val)}")
        else:
            out_lines.append(line)
    for k, val in sorted(remaining.items()):
        out_lines.append(f"{k}={_format_env_val(val)}")
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return sorted(updates.keys())


def _format_env_val(val: str) -> str:
    s = str(val)
    if any(ch in s for ch in (" ", "\t", "#", '"', "'")) and not (s.startswith('"') and s.endswith('"')):
        escaped = s.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return s


def _sanitize_archive_filename(name: str) -> str:
    base = Path(str(name or "").strip()).name
    if not base or base in (".", "..") or not re.fullmatch(r"[A-Za-z0-9._-]+\.tar\.gz", base):
        raise ValueError(f"Nieprawidłowa nazwa pliku archiwum: {name!r}")
    return base


def _sanitize_tag(tag: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "-", (tag or "").strip()).strip("-_")
    return clean[:32]


def _dir_usage(root: Path, *, exclude_top_dirs: Sequence[str] = ()) -> tuple[int, int]:
    """Return `(files_count, total_bytes)` under `root`."""
    if not root.is_dir():
        return 0, 0
    excl = set(exclude_top_dirs)
    files = 0
    total = 0
    root_res = root.resolve()
    for p in root_res.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(root_res)
        if rel.parts and rel.parts[0] in excl:
            continue
        if p.name.endswith(".tmp"):
            continue
        try:
            total += p.stat().st_size
            files += 1
        except OSError:
            continue
    return files, total


def _demux_docker_stream(raw: bytes) -> tuple[bytes, bytes]:
    """Split Docker Engine API 8-byte multiplexed frames into `(stdout_bytes, stderr_bytes)`."""
    if not raw:
        return b"", b""
    out = io.BytesIO()
    err = io.BytesIO()
    pos = 0
    n = len(raw)
    frames = 0
    while pos + 8 <= n:
        stype = raw[pos]
        if stype not in (0, 1, 2) or raw[pos + 1 : pos + 4] != b"\x00\x00\x00":
            break
        flen = int.from_bytes(raw[pos + 4 : pos + 8], "big")
        pos += 8
        if pos + flen > n:
            break
        chunk = raw[pos : pos + flen]
        if stype == 2:
            err.write(chunk)
        else:
            out.write(chunk)
        pos += flen
        frames += 1
    if frames == 0:
        return raw, b""
    return out.getvalue(), err.getvalue()


def _make_single_file_tar(arcname: str, data: bytes) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        ti = tarfile.TarInfo(name=arcname)
        ti.size = len(data)
        ti.mode = 0o600
        ti.mtime = int(dt.datetime.now(dt.timezone.utc).timestamp())
        tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Docker + PostgreSQL Transport (Unix socket inside container OR host `docker` CLI)
# ---------------------------------------------------------------------------


class _UnixSocketHTTP(http.client.HTTPConnection):
    def __init__(self, socket_path: str, timeout: float = 120.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


class DockerBackupTransport:
    """Executes `pg_dump`, `psql`, and Docker volume tar archive/restore via Docker Unix socket or `docker` CLI."""

    def __init__(
        self,
        *,
        socket_path: str = "/var/run/docker.sock",
        pg_container: str = "alfred-postgres-1",
        pg_user: str | None = None,
        pg_db: str | None = None,
        helper_image: str = "alpine:latest",
    ) -> None:
        self.socket_path = socket_path
        self.pg_container = pg_container
        self.pg_user = (pg_user or os.environ.get("POSTGRES_USER") or "alfred").strip()
        self.pg_db = (pg_db or os.environ.get("POSTGRES_DB") or "alfred").strip()
        self.helper_image = helper_image
        self._docker_cli = shutil.which("docker")

    def available(self) -> bool:
        return self._use_socket() or bool(self._docker_cli)

    def _use_socket(self) -> bool:
        return os.path.exists(self.socket_path) and os.access(self.socket_path, os.R_OK | os.W_OK)

    def _sock_req(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 180.0,
    ) -> tuple[int, bytes]:
        conn = _UnixSocketHTTP(self.socket_path, timeout=timeout)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    def _exec_container(
        self,
        container: str,
        cmd: list[str],
        *,
        stdin_bytes: bytes | None = None,
        timeout: float = 240.0,
    ) -> tuple[int, bytes, bytes]:
        if not self._use_socket():
            if not self._docker_cli:
                raise RuntimeError("Brak dostępu do Docker socket i polecenia docker")
            full_cmd = [self._docker_cli, "exec"]
            if stdin_bytes is not None:
                full_cmd.append("-i")
            full_cmd.append(container)
            full_cmd.extend(cmd)
            proc = subprocess.run(
                full_cmd,
                input=stdin_bytes,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
            return proc.returncode, proc.stdout, proc.stderr

        # Docker Engine Unix socket path (clean raw binary demux, no JSON log corruption)
        if stdin_bytes is not None:
            raise RuntimeError("Direct stdin over Unix socket is replaced by copy_file_to_container + -f")
        payload = json.dumps({"AttachStdout": True, "AttachStderr": True, "Tty": False, "Cmd": cmd}).encode("utf-8")
        st, raw = self._sock_req(
            "POST",
            f"/containers/{urllib.parse.quote(container, safe='')}/exec",
            body=payload,
            headers={"Content-Type": "application/json"},
            timeout=20.0,
        )
        if st not in (200, 201):
            raise RuntimeError(f"Docker exec create w {container} nie powiódł się (HTTP {st}): {raw[:300]!r}")
        exec_id = json.loads(raw.decode("utf-8")).get("Id")
        st2, stream = self._sock_req(
            "POST",
            f"/exec/{urllib.parse.quote(exec_id, safe='')}/start",
            body=b'{"Detach":false,"Tty":false}',
            headers={"Content-Type": "application/json"},
            timeout=timeout,
        )
        out_b, err_b = _demux_docker_stream(stream)
        if st2 != 200:
            raise RuntimeError(f"Docker exec start w {container} nie powiódł się (HTTP {st2}): {err_b[:300]!r}")
        rc = 0
        st3, insp = self._sock_req("GET", f"/exec/{urllib.parse.quote(exec_id, safe='')}/json", timeout=15.0)
        if st3 == 200:
            rc = int(json.loads(insp.decode("utf-8")).get("ExitCode") or 0)
        return rc, out_b, err_b

    def _put_file_in_container(self, container: str, dest_dir: str, filename: str, data: bytes) -> None:
        tar_bytes = _make_single_file_tar(filename, data)
        if self._use_socket():
            st, body = self._sock_req(
                "PUT",
                f"/containers/{urllib.parse.quote(container, safe='')}/archive?path={urllib.parse.quote(dest_dir, safe='')}",
                body=tar_bytes,
                headers={"Content-Type": "application/x-tar"},
                timeout=180.0,
            )
            if st not in (200, 204):
                raise RuntimeError(f"Docker PUT archive w {container} nie powiódł się (HTTP {st}): {body[:300]!r}")
            return
        # Host CLI fallback
        proc = subprocess.run(
            [self._docker_cli or "docker", "cp", "-", f"{container}:{dest_dir}"],
            input=tar_bytes,
            capture_output=True,
            timeout=180.0,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"docker cp do {container} nie powiódł się: {proc.stderr.decode('utf-8', 'replace')[:300]}")

    def list_existing_tables(self, database: str | None = None) -> set[str]:
        db = database or self.pg_db
        rc, out, _ = self._exec_container(
            self.pg_container,
            [
                "psql",
                "-U",
                self.pg_user,
                "-d",
                db,
                "-t",
                "-A",
                "-c",
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'",
            ],
            timeout=30.0,
        )
        if rc != 0:
            return set()
        return {ln.strip() for ln in out.decode("utf-8", "replace").splitlines() if ln.strip()}

    def list_existing_databases(self) -> set[str]:
        rc, out, _ = self._exec_container(
            self.pg_container,
            [
                "psql",
                "-U",
                self.pg_user,
                "-d",
                "postgres",
                "-t",
                "-A",
                "-c",
                "SELECT datname FROM pg_database WHERE datistemplate = false",
            ],
            timeout=30.0,
        )
        if rc != 0:
            return set()
        return {ln.strip() for ln in out.decode("utf-8", "replace").splitlines() if ln.strip()}

    def list_existing_volumes(self) -> set[str]:
        if self._use_socket():
            try:
                st, raw = self._sock_req("GET", "/volumes", timeout=15.0)
                if st == 200:
                    vols = (json.loads(raw.decode("utf-8")).get("Volumes") or [])
                    return {str(v.get("Name") or "") for v in vols if v.get("Name")}
            except Exception:
                return set()
        if self._docker_cli:
            proc = subprocess.run(
                [self._docker_cli, "volume", "ls", "--format", "{{.Name}}"],
                capture_output=True,
                timeout=15.0,
                check=False,
            )
            if proc.returncode == 0:
                return {ln.strip() for ln in proc.stdout.decode("utf-8", "replace").splitlines() if ln.strip()}
        return set()

    def dump_pg_tables(self, tables: Sequence[str], *, database: str | None = None) -> bytes:
        """Dump data-only SQL (`--column-inserts --on-conflict-do-nothing`) for a specific table subset."""
        db = database or self.pg_db
        existing = self.list_existing_tables(db)
        present = [t for t in tables if t in existing]
        if not present:
            return b"-- (brak tabel w bazie)\n"
        cmd = [
            "pg_dump",
            "-U",
            self.pg_user,
            "-d",
            db,
            "--data-only",
            "--column-inserts",
            "--on-conflict-do-nothing",
            "--no-owner",
            "--no-privileges",
        ]
        for t in present:
            cmd.extend(["-t", f"public.{t}"])
        rc, out, err = self._exec_container(self.pg_container, cmd, timeout=300.0)
        if rc != 0:
            raise RuntimeError(f"pg_dump tabel {present} nie powiódł się (rc={rc}): {err.decode('utf-8', 'replace')[:400]}")
        return out

    def dump_pg_database(self, database: str) -> bytes:
        """Dump a complete standalone PostgreSQL database (e.g. synapse, mautrix_whatsapp, mautrix_meta)."""
        cmd = [
            "pg_dump",
            "-U",
            self.pg_user,
            "-d",
            database,
            "--clean",
            "--if-exists",
            "--no-owner",
            "--no-privileges",
        ]
        rc, out, err = self._exec_container(self.pg_container, cmd, timeout=300.0)
        if rc != 0:
            raise RuntimeError(f"pg_dump bazy {database} nie powiódł się (rc={rc}): {err.decode('utf-8', 'replace')[:400]}")
        return out

    def execute_pg_sql(self, sql_bytes: bytes, *, database: str | None = None) -> None:
        """Execute a SQL script atomically via `psql -v ON_ERROR_STOP=1` inside `alfred-postgres-1`."""
        db = database or self.pg_db
        if not self._use_socket() and self._docker_cli:
            rc, _out, err = self._exec_container(
                self.pg_container,
                ["psql", "-U", self.pg_user, "-d", db, "-v", "ON_ERROR_STOP=1"],
                stdin_bytes=sql_bytes,
                timeout=360.0,
            )
            if rc != 0:
                raise RuntimeError(f"psql restore ({db}) nie powiódł się: {err.decode('utf-8', 'replace')[:500]}")
            return

        # Over Docker Unix socket: upload temp SQL via PUT /archive, execute with `psql -f`, always delete temp file
        tmp_name = f"alfred_restore_{os.getpid()}_{int(dt.datetime.now().timestamp() * 1000)}.sql"
        self._put_file_in_container(self.pg_container, "/tmp", tmp_name, sql_bytes)
        try:
            rc, _out, err = self._exec_container(
                self.pg_container,
                ["psql", "-U", self.pg_user, "-d", db, "-v", "ON_ERROR_STOP=1", "-f", f"/tmp/{tmp_name}"],
                timeout=360.0,
            )
            if rc != 0:
                raise RuntimeError(f"psql restore ({db}) nie powiódł się: {err.decode('utf-8', 'replace')[:500]}")
        finally:
            try:
                self._exec_container(self.pg_container, ["rm", "-f", f"/tmp/{tmp_name}"], timeout=15.0)
            except Exception:
                pass

    def archive_volume_bytes(self, volume_name: str, *, excludes: Sequence[str] = ()) -> bytes:
        """Read-only archive of a named Docker volume into raw POSIX tar bytes."""
        tar_cmd = ["tar", "-cf", "-"]
        for ex in excludes:
            tar_cmd.append(f"--exclude={ex}")
        tar_cmd.extend(["-C", "/vol", "."])

        if not self._use_socket():
            if not self._docker_cli:
                raise RuntimeError("Docker CLI niedostępny")
            cmd = [
                self._docker_cli,
                "run",
                "--rm",
                "-v",
                f"{volume_name}:/vol:ro",
                self.helper_image,
                *tar_cmd,
            ]
            proc = subprocess.run(cmd, capture_output=True, timeout=240.0, check=False)
            if proc.returncode != 0:
                raise RuntimeError(
                    f"Archiwizacja wolumenu {volume_name} nie powiodła się: {proc.stderr.decode('utf-8', 'replace')[:300]}"
                )
            return proc.stdout

        # Unix socket: ephemeral alpine helper container (`sleep 300`), exec tar -> raw binary stdout, remove
        cid: str | None = None
        try:
            create_body = json.dumps(
                {
                    "Image": self.helper_image,
                    "Cmd": ["sleep", "300"],
                    "HostConfig": {
                        "Binds": [f"{volume_name}:/vol:ro"],
                        "NetworkMode": "none",
                    },
                }
            ).encode("utf-8")
            st, raw = self._sock_req(
                "POST",
                "/containers/create",
                body=create_body,
                headers={"Content-Type": "application/json"},
                timeout=20.0,
            )
            if st not in (200, 201):
                raise RuntimeError(f"Nie udało się utworzyć kontenera pomocniczego dla {volume_name} (HTTP {st}): {raw[:250]!r}")
            cid = json.loads(raw.decode("utf-8"))["Id"]
            st_s, raw_s = self._sock_req("POST", f"/containers/{cid}/start", timeout=20.0)
            if st_s not in (200, 204):
                raise RuntimeError(f"Start kontenera pomocniczego nie powiódł się (HTTP {st_s}): {raw_s[:250]!r}")
            rc, out_b, err_b = self._exec_container(cid, tar_cmd, timeout=240.0)
            if rc != 0:
                raise RuntimeError(f"tar wolumenu {volume_name} nie powiódł się (rc={rc}): {err_b.decode('utf-8', 'replace')[:300]}")
            return out_b
        finally:
            if cid:
                try:
                    self._sock_req("DELETE", f"/containers/{cid}?force=1", timeout=20.0)
                except Exception:
                    pass

    def restore_volume_bytes(self, volume_name: str, tar_bytes: bytes, *, replace: bool = True) -> None:
        """Restore raw POSIX tar bytes into a named Docker volume."""
        shell_cmd = (
            "rm -rf /vol/* /vol/.[!.]* /vol/..?* 2>/dev/null || true; tar -xf /tmp/vol.tar -C /vol"
            if replace
            else "tar -xf /tmp/vol.tar -C /vol"
        )
        if not self._use_socket():
            if not self._docker_cli:
                raise RuntimeError("Docker CLI niedostępny")
            cli_sh = (
                "rm -rf /vol/* /vol/.[!.]* /vol/..?* 2>/dev/null || true; tar -xf - -C /vol"
                if replace
                else "tar -xf - -C /vol"
            )
            proc = subprocess.run(
                [self._docker_cli, "run", "--rm", "-i", "-v", f"{volume_name}:/vol", self.helper_image, "sh", "-c", cli_sh],
                input=tar_bytes,
                capture_output=True,
                timeout=240.0,
                check=False,
            )
            if proc.returncode != 0:
                raise RuntimeError(
                    f"Odtwarzanie wolumenu {volume_name} nie powiodło się: {proc.stderr.decode('utf-8', 'replace')[:300]}"
                )
            return

        cid: str | None = None
        try:
            create_body = json.dumps(
                {
                    "Image": self.helper_image,
                    "Cmd": ["sleep", "300"],
                    "HostConfig": {
                        "Binds": [f"{volume_name}:/vol"],
                        "NetworkMode": "none",
                    },
                }
            ).encode("utf-8")
            st, raw = self._sock_req(
                "POST",
                "/containers/create",
                body=create_body,
                headers={"Content-Type": "application/json"},
                timeout=20.0,
            )
            if st not in (200, 201):
                raise RuntimeError(f"Kontener pomocniczy restore {volume_name} nie powiódł się (HTTP {st})")
            cid = json.loads(raw.decode("utf-8"))["Id"]
            self._sock_req("POST", f"/containers/{cid}/start", timeout=20.0)
            self._put_file_in_container(cid, "/tmp", "vol.tar", tar_bytes)
            rc, _out, err_b = self._exec_container(cid, ["sh", "-c", shell_cmd], timeout=240.0)
            if rc != 0:
                raise RuntimeError(f"tar restore {volume_name} nie powiódł się (rc={rc}): {err_b.decode('utf-8', 'replace')[:300]}")
        finally:
            if cid:
                try:
                    self._sock_req("DELETE", f"/containers/{cid}?force=1", timeout=20.0)
                except Exception:
                    pass

    def stop_service(self, service: str) -> None:
        cname = f"alfred-{service}-1"
        if self._use_socket():
            self._sock_req("POST", f"/containers/{urllib.parse.quote(cname, safe='')}/stop?t=10", timeout=25.0)
        elif self._docker_cli:
            subprocess.run([self._docker_cli, "stop", "-t", "10", cname], capture_output=True, timeout=25.0, check=False)

    def start_service(self, service: str) -> None:
        cname = f"alfred-{service}-1"
        if self._use_socket():
            self._sock_req("POST", f"/containers/{urllib.parse.quote(cname, safe='')}/start", timeout=20.0)
        elif self._docker_cli:
            subprocess.run([self._docker_cli, "start", cname], capture_output=True, timeout=20.0, check=False)


# ---------------------------------------------------------------------------
# Component Inventory & Host Archive Listing
# ---------------------------------------------------------------------------


def normalize_components(
    include: Sequence[str] | None = None,
    *,
    preset: str | None = None,
    exclude: Sequence[str] | None = None,
) -> list[str]:
    """Resolve and validate a deterministic ordered list of backup component IDs."""
    if preset:
        pkey = str(preset).strip().lower()
        if pkey not in BACKUP_PRESETS:
            raise ValueError(f"Nieznany preset backupu: {preset!r} (dozwolone: {', '.join(BACKUP_PRESETS)})")
        chosen = list(BACKUP_PRESETS[pkey]["components"])
    elif include is not None:
        chosen = []
        for raw in include:
            for part in str(raw or "").split(","):
                cid = part.strip().lower()
                if not cid:
                    continue
                if cid == "all":
                    chosen.extend(ALL_COMPONENT_IDS)
                    continue
                if cid not in COMPONENT_BY_ID:
                    raise ValueError(f"Nieznany komponent backupu: {cid!r} (dozwolone: {', '.join(ALL_COMPONENT_IDS)})")
                chosen.append(cid)
    else:
        chosen = [c.id for c in BACKUP_COMPONENTS if c.default_selected]

    excl_set: set[str] = set()
    for raw in exclude or ():
        for part in str(raw or "").split(","):
            cid = part.strip().lower()
            if cid:
                excl_set.add(cid)

    # Preserve canonical dependency order and deduplicate
    chosen_set = set(chosen) - excl_set
    ordered = [c.id for c in BACKUP_COMPONENTS if c.id in chosen_set]
    if not ordered:
        raise ValueError("Wybierz przynajmniej jeden komponent do backupu")
    return ordered


def get_components_inventory(
    *,
    pg: Any = None,
    assets_dir: Path | None = None,
    voiceprints_dir: Path | None = None,
    env_file: Path | None = None,
    transport: DockerBackupTransport | None = None,
) -> list[dict[str, Any]]:
    """Return all 12 backup components annotated with live row counts and disk sizes."""
    a_dir = assets_dir or resolve_default_assets_dir()
    v_dir = voiceprints_dir or resolve_default_voiceprints_dir()
    e_file = env_file or resolve_default_env_file()

    table_counts: dict[str, int] = {}
    table_sizes: dict[str, int] = {}
    if pg is not None and hasattr(pg, "_tx"):
        all_tables = sorted({t for c in BACKUP_COMPONENTS for t in c.pg_tables})
        try:
            with pg._tx() as cur:
                for t in all_tables:
                    try:
                        cur.execute("SELECT to_regclass(%s)", (f"public.{t}",))
                        if cur.fetchone()[0] is None:
                            continue
                        cur.execute(f"SELECT COUNT(*), pg_total_relation_size(%s) FROM {t}", (f"public.{t}",))
                        row = cur.fetchone()
                        table_counts[t] = int(row[0] or 0)
                        table_sizes[t] = int(row[1] or 0)
                    except Exception:
                        continue
        except Exception as exc:
            log.debug("Could not query PG table stats for backup inventory: %s", exc)

    env_map = _parse_env_file(e_file)
    vp_files, vp_bytes = _dir_usage(v_dir)
    as_files, as_bytes = _dir_usage(a_dir, exclude_top_dirs=("thumbs",))
    thumbs_files, thumbs_bytes = _dir_usage(a_dir / "thumbs") if (a_dir / "thumbs").is_dir() else (0, 0)

    existing_vols: set[str] = set()
    if transport is not None and transport.available():
        try:
            existing_vols = transport.list_existing_volumes()
        except Exception:
            pass

    out: list[dict[str, Any]] = []
    for spec in BACKUP_COMPONENTS:
        item_count = sum(table_counts.get(t, 0) for t in spec.pg_tables)
        size_bytes = sum(table_sizes.get(t, 0) for t in spec.pg_tables)
        extra_meta: dict[str, Any] = {}
        if spec.includes_env:
            extra_meta["env_keys"] = len(env_map)
            extra_meta["env_secret_keys"] = sum(1 for k in env_map if _is_secret_env_key(k))
            if e_file.is_file():
                size_bytes += e_file.stat().st_size
        if spec.includes_bridges:
            present_vols = [v["volume"] for v in BRIDGE_DOCKER_VOLUMES if v["volume"] in existing_vols]
            extra_meta["bridge_databases"] = list(BRIDGE_PG_DATABASES)
            extra_meta["bridge_volumes_present"] = present_vols
        if spec.dir_kind == "voiceprints":
            item_count = vp_files
            size_bytes = vp_bytes
        elif spec.dir_kind == "assets":
            item_count = as_files
            size_bytes = as_bytes
            extra_meta["thumbs_files"] = thumbs_files
            extra_meta["thumbs_bytes"] = thumbs_bytes
        out.append(
            {
                "id": spec.id,
                "label": spec.label,
                "description": spec.description,
                "group": spec.group,
                "tables": list(spec.pg_tables),
                "contains_secrets": spec.contains_secrets,
                "default_selected": spec.default_selected,
                "items_count": item_count,
                "size_bytes": size_bytes,
                "size_mib": round(size_bytes / (1024 * 1024), 2),
                **extra_meta,
            }
        )
    return out


# ---------------------------------------------------------------------------
# Single-Archive Creation
# ---------------------------------------------------------------------------


def _add_bytes_to_tar(
    tf: tarfile.TarFile,
    arcname: str,
    data: bytes,
    *,
    component: str,
    file_records: list[dict[str, Any]],
    mode: int = 0o600,
) -> None:
    ti = tarfile.TarInfo(name=arcname)
    ti.size = len(data)
    ti.mode = mode
    ti.mtime = int(dt.datetime.now(dt.timezone.utc).timestamp())
    tf.addfile(ti, io.BytesIO(data))
    file_records.append(
        {
            "path": arcname,
            "component": component,
            "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
    )


def _add_dir_to_tar(
    tf: tarfile.TarFile,
    src_dir: Path,
    *,
    arc_prefix: str,
    component: str,
    file_records: list[dict[str, Any]],
    exclude_top_dirs: Sequence[str] = (),
) -> tuple[int, int]:
    if not src_dir.is_dir():
        return 0, 0
    excl = set(exclude_top_dirs)
    root_res = src_dir.resolve()
    count = 0
    total_bytes = 0
    for p in sorted(root_res.rglob("*")):
        if not p.is_file() or p.is_symlink():
            continue
        rel = p.relative_to(root_res)
        if rel.parts and rel.parts[0] in excl:
            continue
        if p.name.endswith(".tmp"):
            continue
        arcname = f"{arc_prefix.rstrip('/')}/{rel.as_posix()}"
        # Compute sha256 streaming so large media files never spike RAM
        h = hashlib.sha256()
        sz = 0
        with p.open("rb") as fh:
            while True:
                chunk = fh.read(1024 * 1024)
                if not chunk:
                    break
                h.update(chunk)
                sz += len(chunk)
        ti = tf.gettarinfo(str(p), arcname=arcname)
        ti.uid = 0
        ti.gid = 0
        ti.uname = "root"
        ti.gname = "root"
        with p.open("rb") as fh:
            tf.addfile(ti, fh)
        file_records.append(
            {
                "path": arcname,
                "component": component,
                "size_bytes": sz,
                "sha256": h.hexdigest(),
            }
        )
        count += 1
        total_bytes += sz
    return count, total_bytes


def create_backup_archive(
    components: Sequence[str] | None = None,
    *,
    preset: str | None = None,
    exclude: Sequence[str] | None = None,
    output_path: str | Path | None = None,
    backups_dir: str | Path | None = None,
    tag: str = "",
    include_secrets: bool = True,
    include_bridge_state: bool = True,
    include_thumbs: bool = False,
    env_file: str | Path | None = None,
    assets_dir: str | Path | None = None,
    voiceprints_dir: str | Path | None = None,
    transport: DockerBackupTransport | None = None,
    progress_cb: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Create a single atomic `.tar.gz` backup archive on the host containing ONLY the selected components."""
    selected = normalize_components(components, preset=preset, exclude=exclude)
    b_dir = Path(backups_dir) if backups_dir is not None else resolve_default_backups_dir()
    b_dir.mkdir(parents=True, exist_ok=True)
    e_file = Path(env_file) if env_file is not None else resolve_default_env_file()
    a_dir = Path(assets_dir) if assets_dir is not None else resolve_default_assets_dir()
    v_dir = Path(voiceprints_dir) if voiceprints_dir is not None else resolve_default_voiceprints_dir()
    tr = transport if transport is not None else DockerBackupTransport()

    now_utc = dt.datetime.now(dt.timezone.utc)
    clean_tag = _sanitize_tag(tag)
    if output_path is not None:
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
    else:
        stamp = now_utc.strftime("%Y%m%d-%H%M%S")
        suffix = f"-{clean_tag}" if clean_tag else ""
        dest = b_dir / f"alfred-backup-{stamp}{suffix}.tar.gz"

    tmp_dest = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
    file_records: list[dict[str, Any]] = []
    comp_stats: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    contains_secrets = False

    def _prog(msg: str) -> None:
        if progress_cb is not None:
            try:
                progress_cb(msg)
            except Exception:
                pass

    try:
        # Build payload members first into a temporary staging tar.gz, then prepend/include manifest.json cleanly
        # Note: placing manifest.json LAST is valid, OR putting manifest.json FIRST makes inspect instant!
        # Let's build into a staging directory/tmpfile and write manifest.json FIRST when assembling final tar.gz?
        # Even simpler and zero extra disk copy: write all payload members to tmp_dest, and append manifest.json
        # (tar.gz allows reading manifest.json via getmember("manifest.json")), OR stage metadata in memory and
        # build final `.tar.gz` cleanly. Since media assets can be hundreds of MiB, streaming directly once into
        # `tmp_dest` and appending `manifest.json` at the end uses O(1) RAM and 0 extra disk space!
        with tarfile.open(tmp_dest, mode="w:gz", compresslevel=6) as tf:
            for idx, cid in enumerate(selected, start=1):
                spec = COMPONENT_BY_ID[cid]
                _prog(f"[{idx}/{len(selected)}] Pakowanie: {spec.label}…")
                cstat: dict[str, Any] = {"label": spec.label, "files": 0, "bytes": 0}

                if spec.includes_env:
                    env_map = _parse_env_file(e_file)
                    safe_env = {k: v for k, v in env_map.items() if not _is_secret_env_key(k)}
                    safe_bytes = json.dumps(safe_env, ensure_ascii=False, indent=2).encode("utf-8")
                    _add_bytes_to_tar(tf, "config/env_safe.json", safe_bytes, component=cid, file_records=file_records)
                    cstat["files"] += 1
                    cstat["bytes"] += len(safe_bytes)
                    cstat["env_safe_keys"] = len(safe_env)
                    if include_secrets and e_file.is_file():
                        full_bytes = e_file.read_bytes()
                        _add_bytes_to_tar(tf, "config/env_full.env", full_bytes, component=cid, file_records=file_records)
                        cstat["files"] += 1
                        cstat["bytes"] += len(full_bytes)
                        cstat["env_full_included"] = True
                        contains_secrets = True
                    else:
                        cstat["env_full_included"] = False

                if spec.pg_tables:
                    if tr.available():
                        sql_bytes = tr.dump_pg_tables(spec.pg_tables)
                        _add_bytes_to_tar(tf, f"db/{cid}.sql", sql_bytes, component=cid, file_records=file_records)
                        cstat["files"] += 1
                        cstat["bytes"] += len(sql_bytes)
                        cstat["tables"] = list(spec.pg_tables)
                        if spec.contains_secrets and not spec.includes_env:
                            contains_secrets = True
                    else:
                        warnings.append(f"{cid}: pominięto dump PostgreSQL (brak połączenia z Docker/postgres)")

                if spec.includes_bridges and include_bridge_state:
                    if tr.available():
                        existing_dbs = tr.list_existing_databases()
                        dumped_dbs: list[str] = []
                        for bdb in BRIDGE_PG_DATABASES:
                            if bdb not in existing_dbs:
                                continue
                            try:
                                _prog(f"[{idx}/{len(selected)}] Dump bazy mostka: {bdb}…")
                                bsql = tr.dump_pg_database(bdb)
                                _add_bytes_to_tar(
                                    tf, f"integrations/pg_{bdb}.sql", bsql, component=cid, file_records=file_records
                                )
                                cstat["files"] += 1
                                cstat["bytes"] += len(bsql)
                                dumped_dbs.append(bdb)
                                contains_secrets = True
                            except Exception as exc:
                                warnings.append(f"integrations/pg_{bdb}: {exc}")
                        cstat["bridge_databases"] = dumped_dbs

                        existing_vols = tr.list_existing_volumes()
                        dumped_vols: list[str] = []
                        for vspec in BRIDGE_DOCKER_VOLUMES:
                            vname = vspec["volume"]
                            if vname not in existing_vols:
                                continue
                            try:
                                _prog(f"[{idx}/{len(selected)}] Pakowanie wolumenu: {vname}…")
                                vtar = tr.archive_volume_bytes(vname, excludes=vspec.get("excludes") or ())
                                _add_bytes_to_tar(
                                    tf, f"integrations/vol_{vname}.tar", vtar, component=cid, file_records=file_records
                                )
                                cstat["files"] += 1
                                cstat["bytes"] += len(vtar)
                                dumped_vols.append(vname)
                                contains_secrets = True
                            except Exception as exc:
                                warnings.append(f"integrations/vol_{vname}: {exc}")
                        cstat["bridge_volumes"] = dumped_vols
                    else:
                        warnings.append("integrations: pominięto bazy i wolumeny mostków (brak Docker)")

                if spec.dir_kind == "voiceprints":
                    n_files, n_bytes = _add_dir_to_tar(
                        tf, v_dir, arc_prefix="files/voiceprints", component=cid, file_records=file_records
                    )
                    cstat["files"] += n_files
                    cstat["bytes"] += n_bytes

                if spec.dir_kind == "assets":
                    excl_dirs = () if include_thumbs else ("thumbs",)
                    n_files, n_bytes = _add_dir_to_tar(
                        tf,
                        a_dir,
                        arc_prefix="files/assets",
                        component=cid,
                        file_records=file_records,
                        exclude_top_dirs=excl_dirs,
                    )
                    cstat["files"] += n_files
                    cstat["bytes"] += n_bytes
                    cstat["thumbs_included"] = bool(include_thumbs)

                comp_stats[cid] = cstat

            manifest: dict[str, Any] = {
                "schema": BACKUP_ARCHIVE_SCHEMA,
                "created_at": now_utc.isoformat(timespec="seconds"),
                "tag": clean_tag,
                "components": selected,
                "includes_secrets": bool(contains_secrets),
                "includes_bridge_state": bool(include_bridge_state and "integrations" in selected),
                "component_stats": comp_stats,
                "warnings": warnings,
                "total_payload_files": len(file_records),
                "total_payload_bytes": sum(int(f["size_bytes"]) for f in file_records),
                "files": file_records,
            }
            manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
            ti = tarfile.TarInfo(name="manifest.json")
            ti.size = len(manifest_bytes)
            ti.mode = 0o600
            ti.mtime = int(now_utc.timestamp())
            tf.addfile(ti, io.BytesIO(manifest_bytes))

        os.replace(tmp_dest, dest)
        try:
            os.chmod(dest, 0o600)
        except OSError:
            pass
    finally:
        if tmp_dest.exists():
            try:
                tmp_dest.unlink()
            except OSError:
                pass

    archive_size = dest.stat().st_size
    return {
        "ok": True,
        "filename": dest.name,
        "path": str(dest),
        "size_bytes": archive_size,
        "size_mib": round(archive_size / (1024 * 1024), 2),
        "created_at": manifest["created_at"],
        "tag": clean_tag,
        "components": selected,
        "includes_secrets": manifest["includes_secrets"],
        "total_payload_files": manifest["total_payload_files"],
        "total_payload_bytes": manifest["total_payload_bytes"],
        "warnings": warnings,
        "manifest": manifest,
    }


# ---------------------------------------------------------------------------
# Archive Inspection, Listing, Deletion, and Selective Restore
# ---------------------------------------------------------------------------


def _is_safe_tar_member(member: tarfile.TarInfo) -> bool:
    name = member.name or ""
    if not name or name.startswith("/") or name.startswith("\\"):
        return False
    parts = Path(name).parts
    if any(p in ("..", "") for p in parts):
        return False
    if member.issym() or member.islnk() or member.isdev():
        return False
    return True


def inspect_backup_archive(
    archive_path: str | Path,
    *,
    verify_checksums: bool = True,
    components_filter: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Read `manifest.json` from a `.tar.gz` archive and optionally verify SHA-256 checksums."""
    p = Path(archive_path)
    if not p.is_file():
        raise FileNotFoundError(f"Nie znaleziono archiwum backupu: {p}")

    filter_set = set(components_filter) if components_filter else None
    manifest: dict[str, Any] | None = None
    verified_files = 0
    checksum_errors: list[str] = []

    with tarfile.open(p, mode="r:gz") as tf:
        members = tf.getmembers()
        by_name: dict[str, tarfile.TarInfo] = {}
        for m in members:
            if not _is_safe_tar_member(m):
                raise ValueError(f"Wykryto niebezpieczną ścieżkę w archiwum: {m.name!r}")
            by_name[m.name] = m
        m_info = by_name.get("manifest.json")
        if m_info is None:
            raise ValueError("Archiwum nie zawiera manifest.json (nie jest to archiwum Alfred v2)")
        mf = tf.extractfile(m_info)
        if mf is None:
            raise ValueError("Nie udało się odczytać manifest.json")
        manifest = json.loads(mf.read().decode("utf-8"))
        if not isinstance(manifest, dict) or manifest.get("schema") != BACKUP_ARCHIVE_SCHEMA:
            raise ValueError(f"Nieobsługiwany schemat archiwum: {manifest.get('schema') if isinstance(manifest, dict) else None!r}")

        if verify_checksums:
            for frec in manifest.get("files") or []:
                fpath = str(frec.get("path") or "")
                fcomp = str(frec.get("component") or "")
                if filter_set is not None and fcomp not in filter_set:
                    continue
                mi = by_name.get(fpath)
                if mi is None:
                    checksum_errors.append(f"Brak pliku w archiwum: {fpath}")
                    continue
                fh = tf.extractfile(mi)
                if fh is None:
                    checksum_errors.append(f"Nie można otworzyć pliku: {fpath}")
                    continue
                h = hashlib.sha256()
                while True:
                    chunk = fh.read(1024 * 1024)
                    if not chunk:
                        break
                    h.update(chunk)
                expected = str(frec.get("sha256") or "")
                if expected and h.hexdigest() != expected:
                    checksum_errors.append(f"Niezgodna suma SHA-256: {fpath}")
                else:
                    verified_files += 1

    st = p.stat()
    return {
        "ok": len(checksum_errors) == 0,
        "filename": p.name,
        "path": str(p),
        "size_bytes": st.st_size,
        "size_mib": round(st.st_size / (1024 * 1024), 2),
        "verified": bool(verify_checksums),
        "verified_files": verified_files,
        "checksum_errors": checksum_errors,
        "manifest": manifest,
    }


def list_host_archives(backups_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """List all `.tar.gz` backup archives stored on the host (newest first)."""
    b_dir = Path(backups_dir) if backups_dir is not None else resolve_default_backups_dir()
    if not b_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in b_dir.glob("*.tar.gz"):
        if not p.is_file() or p.name.startswith("."):
            continue
        try:
            st = p.stat()
            info: dict[str, Any] = {
                "filename": p.name,
                "path": str(p),
                "size_bytes": st.st_size,
                "size_mib": round(st.st_size / (1024 * 1024), 2),
                "mtime": dt.datetime.fromtimestamp(st.st_mtime, tz=dt.timezone.utc).isoformat(timespec="seconds"),
                "valid": False,
                "components": [],
                "tag": "",
                "includes_secrets": False,
                "total_payload_files": 0,
                "created_at": dt.datetime.fromtimestamp(st.st_mtime, tz=dt.timezone.utc).isoformat(timespec="seconds"),
            }
            try:
                insp = inspect_backup_archive(p, verify_checksums=False)
                man = insp["manifest"]
                info.update(
                    {
                        "valid": True,
                        "created_at": man.get("created_at") or info["mtime"],
                        "tag": man.get("tag") or "",
                        "components": list(man.get("components") or []),
                        "includes_secrets": bool(man.get("includes_secrets", False)),
                        "includes_bridge_state": bool(man.get("includes_bridge_state", False)),
                        "total_payload_files": int(man.get("total_payload_files") or 0),
                        "component_stats": man.get("component_stats") or {},
                    }
                )
            except Exception as exc:
                info["error"] = str(exc)
            out.append(info)
        except OSError:
            continue
    out.sort(key=lambda x: str(x.get("created_at") or x.get("mtime") or ""), reverse=True)
    return out


def delete_host_archive(filename: str, *, backups_dir: str | Path | None = None) -> dict[str, Any]:
    """Safely delete a single `.tar.gz` backup archive inside `backups_dir`."""
    safe = _sanitize_archive_filename(filename)
    b_dir = (Path(backups_dir) if backups_dir is not None else resolve_default_backups_dir()).resolve()
    target = (b_dir / safe).resolve()
    if target.parent != b_dir:
        raise ValueError("Niedozwolona ścieżka pliku")
    if not target.is_file():
        raise FileNotFoundError(f"Nie znaleziono archiwum: {safe}")
    sz = target.stat().st_size
    target.unlink()
    return {"ok": True, "filename": safe, "freed_bytes": sz}


def _restore_dir_from_tar(
    tf: tarfile.TarFile,
    *,
    arc_prefix: str,
    dest_dir: Path,
    replace: bool,
) -> int:
    prefix = arc_prefix.rstrip("/") + "/"
    members = [m for m in tf.getmembers() if m.isfile() and _is_safe_tar_member(m) and m.name.startswith(prefix)]
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_res = dest_dir.resolve()
    if replace:
        # Remove existing files under dest_dir (preserving thumbs/ cache dir if assets)
        for child in list(dest_res.iterdir()):
            if child.name == "thumbs":
                continue
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                try:
                    child.unlink()
                except OSError:
                    pass
    restored = 0
    for m in members:
        rel = m.name[len(prefix) :].lstrip("/")
        if not rel or ".." in Path(rel).parts:
            continue
        target = (dest_res / rel).resolve()
        try:
            target.relative_to(dest_res)
        except ValueError:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        fh = tf.extractfile(m)
        if fh is None:
            continue
        tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        try:
            with tmp.open("wb") as out_f:
                shutil.copyfileobj(fh, out_f, length=1024 * 1024)
            os.replace(tmp, target)
            restored += 1
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
    return restored


def restore_backup_archive(
    archive_path: str | Path,
    *,
    components: Sequence[str] | None = None,
    mode: str = "merge",
    dry_run: bool = True,
    include_secrets: bool = False,
    restore_bridge_state: bool = True,
    env_file: str | Path | None = None,
    assets_dir: str | Path | None = None,
    voiceprints_dir: str | Path | None = None,
    transport: DockerBackupTransport | None = None,
    progress_cb: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Selectively preview (`dry_run=True`) or restore (`dry_run=False`) chosen components from a `.tar.gz` archive."""
    eff_mode = (mode or "merge").strip().lower()
    if eff_mode not in ("merge", "replace"):
        raise ValueError(f"Nieprawidłowy tryb przywracania: {mode!r} (dozwolone: merge, replace)")

    p = Path(archive_path)
    insp = inspect_backup_archive(p, verify_checksums=True)
    if not insp["ok"]:
        raise ValueError(f"Uszkodzone archiwum backupu: {'; '.join(insp['checksum_errors'][:5])}")

    manifest = insp["manifest"]
    avail_components: list[str] = list(manifest.get("components") or [])
    if components is None:
        selected = [c for c in ALL_COMPONENT_IDS if c in avail_components]
    else:
        wanted = normalize_components(components)
        missing = [c for c in wanted if c not in avail_components]
        if missing:
            raise ValueError(f"Wybrane komponenty nie występują w tym archiwum: {', '.join(missing)}")
        selected = wanted

    e_file = Path(env_file) if env_file is not None else resolve_default_env_file()
    a_dir = Path(assets_dir) if assets_dir is not None else resolve_default_assets_dir()
    v_dir = Path(voiceprints_dir) if voiceprints_dir is not None else resolve_default_voiceprints_dir()
    tr = transport if transport is not None else DockerBackupTransport()

    restart_recommended: list[str] = []
    for cid in selected:
        for svc in COMPONENT_BY_ID[cid].restart_services:
            if svc not in restart_recommended:
                restart_recommended.append(svc)

    comp_stats = manifest.get("component_stats") or {}
    plan_items: list[dict[str, Any]] = []
    for cid in selected:
        spec = COMPONENT_BY_ID[cid]
        st = comp_stats.get(cid) or {}
        plan_items.append(
            {
                "id": cid,
                "label": spec.label,
                "tables": list(spec.pg_tables),
                "files": int(st.get("files") or 0),
                "bytes": int(st.get("bytes") or 0),
                "bridge_databases": list(st.get("bridge_databases") or []) if restore_bridge_state else [],
                "bridge_volumes": list(st.get("bridge_volumes") or []) if restore_bridge_state else [],
                "env_full_available": bool(st.get("env_full_included", False)),
                "will_restore_secrets": bool(cid == "config" and include_secrets and st.get("env_full_included", False)),
            }
        )

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "mode": eff_mode,
            "archive": p.name,
            "verified_files": insp["verified_files"],
            "components": selected,
            "plan": plan_items,
            "restart_recommended": restart_recommended,
        }

    def _prog(msg: str) -> None:
        if progress_cb is not None:
            try:
                progress_cb(msg)
            except Exception:
                pass

    applied: dict[str, Any] = {}
    warnings: list[str] = []

    with tarfile.open(p, mode="r:gz") as tf:
        by_name = {m.name: m for m in tf.getmembers() if _is_safe_tar_member(m)}

        def _read_member(name: str) -> bytes | None:
            mi = by_name.get(name)
            if mi is None:
                return None
            fh = tf.extractfile(mi)
            return fh.read() if fh is not None else None

        # 1. Config (.env)
        if "config" in selected:
            _prog("Przywracanie konfiguracji (.env)…")
            env_restored_keys: list[str] = []
            if include_secrets and "config/env_full.env" in by_name:
                raw_env = _read_member("config/env_full.env") or b""
                if raw_env:
                    if eff_mode == "replace":
                        e_file.parent.mkdir(parents=True, exist_ok=True)
                        tmp_e = e_file.with_name(f".{e_file.name}.{os.getpid()}.tmp")
                        tmp_e.write_bytes(raw_env)
                        os.replace(tmp_e, e_file)
                        env_restored_keys = sorted(_parse_env_file(e_file).keys())
                    else:
                        parsed_full = {}
                        for ln in raw_env.decode("utf-8", "replace").splitlines():
                            s = ln.strip()
                            if not s or s.startswith("#") or "=" not in s:
                                continue
                            k, v = s.split("=", 1)
                            parsed_full[k.strip()] = v.strip().strip('"').strip("'")
                        env_restored_keys = _update_env_file(e_file, parsed_full)
            elif "config/env_safe.json" in by_name:
                safe_raw = _read_member("config/env_safe.json") or b"{}"
                safe_map = json.loads(safe_raw.decode("utf-8"))
                if isinstance(safe_map, dict):
                    env_restored_keys = _update_env_file(e_file, {str(k): str(v) for k, v in safe_map.items()})
            applied["config_env_keys"] = len(env_restored_keys)

        # 2. Main `alfred` PostgreSQL tables for all selected PG components (single ordered pass)
        pg_cids = [cid for cid in selected if COMPONENT_BY_ID[cid].pg_tables and f"db/{cid}.sql" in by_name]
        if pg_cids:
            if not tr.available():
                warnings.append("Pominięto przywracanie tabel PostgreSQL (brak połączenia z Docker/postgres)")
            else:
                existing_tables = tr.list_existing_tables()
                for idx, cid in enumerate(pg_cids, start=1):
                    spec = COMPONENT_BY_ID[cid]
                    _prog(f"PostgreSQL [{idx}/{len(pg_cids)}]: {spec.label}…")
                    sql_body = _read_member(f"db/{cid}.sql") or b""
                    if not sql_body.strip():
                        continue
                    prefix_lines = ["BEGIN;", "SET session_replication_role = replica;"]
                    if eff_mode == "replace":
                        # DELETE ONLY the exact selected tables (NEVER TRUNCATE CASCADE!)
                        for tbl in reversed(spec.pg_tables):
                            if tbl in existing_tables:
                                prefix_lines.append(f"DELETE FROM public.{tbl};")
                    wrapped = (
                        "\n".join(prefix_lines).encode("utf-8")
                        + b"\n"
                        + sql_body
                        + b"\nSET session_replication_role = origin;\nCOMMIT;\n"
                    )
                    tr.execute_pg_sql(wrapped)
                    applied[f"db:{cid}"] = list(spec.pg_tables)

        # 3. Local directories (voiceprints, assets)
        if "biometrics" in selected:
            _prog("Przywracanie biometrii głosu (/data/voiceprints)…")
            n_vp = _restore_dir_from_tar(
                tf, arc_prefix="files/voiceprints", dest_dir=v_dir, replace=(eff_mode == "replace")
            )
            applied["biometrics_files"] = n_vp

        if "assets" in selected:
            _prog("Przywracanie lokalnych assetów (/data/assets)…")
            n_as = _restore_dir_from_tar(
                tf, arc_prefix="files/assets", dest_dir=a_dir, replace=(eff_mode == "replace")
            )
            applied["assets_files"] = n_as

        # 4. Integrations bridge DBs & Docker volumes (when requested & present in archive)
        if "integrations" in selected and restore_bridge_state:
            bridge_sqls = [bdb for bdb in BRIDGE_PG_DATABASES if f"integrations/pg_{bdb}.sql" in by_name]
            bridge_vols = [v["volume"] for v in BRIDGE_DOCKER_VOLUMES if f"integrations/vol_{v['volume']}.tar" in by_name]
            if (bridge_sqls or bridge_vols) and tr.available():
                stopped: list[str] = []
                for svc in BRIDGE_SERVICES_TO_STOP:
                    try:
                        _prog(f"Zatrzymywanie mostka {svc} przed odtworzeniem…")
                        tr.stop_service(svc)
                        stopped.append(svc)
                    except Exception:
                        pass
                try:
                    existing_dbs = tr.list_existing_databases()
                    for bdb in bridge_sqls:
                        if bdb not in existing_dbs:
                            warnings.append(f"Pominięto bazę mostka {bdb} (nie istnieje w postgres)")
                            continue
                        _prog(f"Odtwarzanie bazy mostka: {bdb}…")
                        bsql = _read_member(f"integrations/pg_{bdb}.sql") or b""
                        if bsql.strip():
                            tr.execute_pg_sql(bsql, database=bdb)
                            applied[f"bridge_db:{bdb}"] = True
                    existing_vols = tr.list_existing_volumes()
                    for vname in bridge_vols:
                        if vname not in existing_vols:
                            warnings.append(f"Pominięto wolumen {vname} (nie istnieje w Docker)")
                            continue
                        _prog(f"Odtwarzanie wolumenu: {vname}…")
                        vtar = _read_member(f"integrations/vol_{vname}.tar") or b""
                        if vtar:
                            tr.restore_volume_bytes(vname, vtar, replace=(eff_mode == "replace"))
                            applied[f"bridge_vol:{vname}"] = True
                finally:
                    for svc in reversed(stopped):
                        try:
                            _prog(f"Uruchamianie mostka {svc}…")
                            tr.start_service(svc)
                        except Exception as exc:
                            warnings.append(f"Nie udało się ponownie uruchomić {svc}: {exc}")

    return {
        "ok": True,
        "dry_run": False,
        "mode": eff_mode,
        "archive": p.name,
        "components": selected,
        "applied": applied,
        "warnings": warnings,
        "restart_recommended": restart_recommended,
    }


# ---------------------------------------------------------------------------
# Terminal CLI (`python3 -m orchestrator.backup_manager`)
# ---------------------------------------------------------------------------


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="alfred-backup",
        description="Selektywny backup i odtwarzanie Alfreda do pojedynczego archiwum .tar.gz na hoście.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    p_comp = sub.add_parser("components", help="Wypisz dostępne komponenty i presety backupu")
    p_comp.add_argument("--json", action="store_true", help="Wynik w formacie JSON")

    p_list = sub.add_parser("list", help="Wypisz archiwa backupów zapisane na hoście")
    p_list.add_argument("--backups-dir", default="", help="Katalog archiwów (domyślnie /data/backups)")
    p_list.add_argument("--json", action="store_true", help="Wynik w formacie JSON")

    p_create = sub.add_parser("create", help="Utwórz selektywne archiwum .tar.gz na hoście")
    p_create.add_argument(
        "--include",
        default="",
        help=f"Lista komponentów po przecinku ({','.join(ALL_COMPONENT_IDS)}) lub 'all'",
    )
    p_create.add_argument("--preset", default="", help=f"Gotowy preset ({', '.join(BACKUP_PRESETS)})")
    p_create.add_argument("--exclude", default="", help="Komponenty do wykluczenia (po przecinku)")
    p_create.add_argument("--tag", default="", help="Opcjonalny tag w nazwie pliku archiwum")
    p_create.add_argument("-o", "--output", default="", help="Docelowa ścieżka pliku .tar.gz")
    p_create.add_argument("--backups-dir", default="", help="Katalog docelowy archiwów")
    p_create.add_argument("--no-secrets", action="store_true", help="Pomiń pełny plik .env z sekretami")
    p_create.add_argument("--no-bridge-state", action="store_true", help="Pomiń bazy i wolumeny mostków (WA/Msg/Signal)")
    p_create.add_argument("--include-thumbs", action="store_true", help="Dołącz wygenerowane miniatury (thumbs/)")
    p_create.add_argument("--json", action="store_true", help="Wynik w formacie JSON")

    p_insp = sub.add_parser("inspect", help="Zweryfikuj archiwum i wypisz jego zawartość (manifest + SHA-256)")
    p_insp.add_argument("archive", help="Ścieżka do archiwum .tar.gz (lub nazwa w katalogu backupów)")
    p_insp.add_argument("--no-verify", action="store_true", help="Pomiń sprawdzanie sum SHA-256")
    p_insp.add_argument("--backups-dir", default="", help="Katalog archiwów")
    p_insp.add_argument("--json", action="store_true", help="Wynik w formacie JSON")

    p_rest = sub.add_parser("restore", help="Selektywnie odtwórz wybrane komponenty z archiwum .tar.gz")
    p_rest.add_argument("archive", help="Ścieżka do archiwum .tar.gz (lub nazwa w katalogu backupów)")
    p_rest.add_argument("--include", default="", help="Lista komponentów do przywrócenia (domyślnie wszystkie z archiwum)")
    p_rest.add_argument("--mode", choices=("merge", "replace"), default="merge", help="Tryb: merge (scal) lub replace (nadpisz)")
    p_rest.add_argument("--include-secrets", action="store_true", help="Przywróć również sekrety z config/env_full.env")
    p_rest.add_argument("--no-bridge-state", action="store_true", help="Nie nadpisuj baz/wolumenów mostków WA/Msg/Signal")
    p_rest.add_argument("--apply", action="store_true", help="Wykonaj przywracanie (bez tej flagi działa bezpieczny dry-run)")
    p_rest.add_argument("--backups-dir", default="", help="Katalog archiwów")
    p_rest.add_argument("--json", action="store_true", help="Wynik w formacie JSON")

    p_sync = sub.add_parser("sync-assets", help="Pobierz lokalnie brakujące zdjęcia z czatów do /data/assets")
    p_sync.add_argument("--limit", type=int, default=200, help="Maks. liczba zdjęć do zbuforowania w jednym przebiegu")
    p_sync.add_argument("--json", action="store_true", help="Wynik w formacie JSON")

    return p


def _resolve_archive_arg(arg: str, backups_dir: str) -> Path:
    p = Path(arg)
    if p.is_file():
        return p
    b_dir = Path(backups_dir) if backups_dir else resolve_default_backups_dir()
    cand = b_dir / arg
    if cand.is_file():
        return cand
    raise FileNotFoundError(f"Nie znaleziono archiwum: {arg} (sprawdzono także {cand})")


def cli_main(argv: Sequence[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    as_json = bool(getattr(args, "json", False))

    if args.command == "components":
        inv = get_components_inventory(transport=DockerBackupTransport())
        payload = {"components": inv, "presets": BACKUP_PRESETS}
        if as_json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print("Dostępne komponenty backupu Alfreda:")
            for c in inv:
                sec = " [sekrety]" if c["contains_secrets"] else ""
                print(f"  - {c['id']:<14} {c['label']}{sec}")
            print("\nGotowe presety (--preset):")
            for k, v in BACKUP_PRESETS.items():
                print(f"  - {k:<24} {', '.join(v['components'])}")
        return 0

    if args.command == "list":
        items = list_host_archives(args.backups_dir or None)
        if as_json:
            print(json.dumps({"archives": items}, ensure_ascii=False, indent=2))
        elif not items:
            print("Brak archiwów backupów.")
        else:
            for it in items:
                comps = ",".join(it.get("components") or [])
                print(f"{it['filename']}  ({it['size_mib']} MiB)  [{it['created_at']}]  komponenty: {comps}")
        return 0

    if args.command == "create":
        inc = [args.include] if args.include else None
        exc = [args.exclude] if args.exclude else None
        res = create_backup_archive(
            components=inc,
            preset=args.preset or None,
            exclude=exc,
            output_path=args.output or None,
            backups_dir=args.backups_dir or None,
            tag=args.tag,
            include_secrets=not args.no_secrets,
            include_bridge_state=not args.no_bridge_state,
            include_thumbs=bool(args.include_thumbs),
            progress_cb=(None if as_json else lambda m: print(f"  -> {m}", file=sys.stderr)),
        )
        if as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"✅ Utworzono archiwum: {res['path']} ({res['size_mib']} MiB)")
            print(f"   Komponenty ({len(res['components'])}): {', '.join(res['components'])}")
            print(f"   Pliki w archiwum: {res['total_payload_files']} • Sekrety: {'TAK' if res['includes_secrets'] else 'NIE'}")
            for w in res.get("warnings") or []:
                print(f"   ⚠️  {w}")
        return 0

    if args.command == "inspect":
        arch = _resolve_archive_arg(args.archive, args.backups_dir)
        res = inspect_backup_archive(arch, verify_checksums=not args.no_verify)
        if as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            man = res["manifest"]
            status = "✅ OK" if res["ok"] else "❌ BŁĄD SUM KONTROLNYCH"
            print(f"{status} • {res['filename']} ({res['size_mib']} MiB)")
            print(f"   Data: {man.get('created_at')} • Tag: {man.get('tag') or '—'} • Sekrety: {'TAK' if man.get('includes_secrets') else 'NIE'}")
            print(f"   Komponenty: {', '.join(man.get('components') or [])}")
            print(f"   Zweryfikowane pliki: {res['verified_files']}/{man.get('total_payload_files', 0)}")
            for err in res.get("checksum_errors") or []:
                print(f"   ❌ {err}")
        return 0 if res["ok"] else 2

    if args.command == "restore":
        arch = _resolve_archive_arg(args.archive, args.backups_dir)
        inc = [args.include] if args.include else None
        res = restore_backup_archive(
            arch,
            components=inc,
            mode=args.mode,
            dry_run=not args.apply,
            include_secrets=bool(args.include_secrets),
            restore_bridge_state=not args.no_bridge_state,
            progress_cb=(None if as_json else lambda m: print(f"  -> {m}", file=sys.stderr)),
        )
        if as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            if res["dry_run"]:
                print(f"🔎 PODGLĄD (dry-run) odtwarzania z {res['archive']} (tryb: {res['mode']}):")
                for item in res["plan"]:
                    print(f"   • {item['id']:<14} ({item['label']}) — pliki: {item['files']}, tabele: {len(item['tables'])}")
                print("   Aby wykonać przywracanie, dodaj flagę --apply")
            else:
                print(f"✅ Przywrócono z {res['archive']} (tryb: {res['mode']}): {', '.join(res['components'])}")
                if res.get("restart_recommended"):
                    print(f"   Zalecany restart usług: {', '.join(res['restart_recommended'])}")
                for w in res.get("warnings") or []:
                    print(f"   ⚠️  {w}")
        return 0

    if args.command == "sync-assets":
        from orchestrator.admin_server import AlfredAdminContext  # noqa: PLC0415

        ctx = AlfredAdminContext(enable_embedder=False)
        res = ctx.sync_missing_chat_assets(limit=int(args.limit))
        if as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(
                f"✅ Zbuforowano lokalnie: {res['downloaded']} nowych ({res['downloaded_mib']} MiB), "
                f"już na dysku: {res['already_cached']}, pozostało: {res['remaining']}, błędów: {res['failed']}"
            )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(cli_main())
