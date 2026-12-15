# Signed Klippy start receipts and history row proofs.
#
# This file may be distributed under the terms of the GNU GPLv3 license.

from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import re
import sqlite3
import stat
import time
from typing import TYPE_CHECKING, Any, NamedTuple

from ..common import RequestType, SqlTableDefinition

if TYPE_CHECKING:
    from ..confighelper import ConfigHelper
    from ..common import WebRequest
    from .database import DBProviderWrapper, MoonrakerDatabase

CONFIG_SECTION = "history screen_association"
RECEIPT_FIELD = "anyraid_start_receipt"
BINDINGS_TABLE = "screen_history_bindings"
CANCEL_TABLE = "screen_history_cancellations"
TERMINAL_TABLE = "screen_history_cancel_terminals"
HISTORY_ROW_ID = "history_row_id"
_ORIGIN = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})")
_UUID4 = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
)
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")
_HEX32 = re.compile(r"[0-9a-f]{64}")
_SIGNATURE = re.compile(r"[A-Za-z0-9_-]{86}")
_JOB_ID = re.compile(r"[0-9A-F]{6,16}")
_RECEIPT_FIELDS = (
    "origin", "databaseGeneration", "backendEpoch", "taskId", "startId",
    "authorityKeyId", "filename", "fileSha256"
)
_INTENT_FIELDS = (*_RECEIPT_FIELDS, "expiresAt")
_MAX_INTENT_LIFETIME = 300
_PROOF_FIELDS = (
    "origin", "jobId", "challenge", "databaseGeneration", "rowId"
)
_CANCEL_FIELDS = ("operationId", "intentSha256", "issuerEpoch", "result")
_CANCEL_RECEIPT = (*_RECEIPT_FIELDS, *_CANCEL_FIELDS)
_CANCEL_PROOF = (*_PROOF_FIELDS, "backendEpoch", "taskId", "startId", *_CANCEL_FIELDS)
_TERMINAL_FIELDS = (
    "configDigest", "planDigest", "sourceEpoch", "deviceEpoch", "heatIntentSha256",
    "motion", "heat", "cleanupId", "residual"
)
_TERMINAL_RECEIPT = (*_CANCEL_RECEIPT, *_TERMINAL_FIELDS)
_TERMINAL_PROOF = (*_CANCEL_PROOF, "filename", "fileSha256", *_TERMINAL_FIELDS)
_SPKI_ED25519_PREFIX = bytes.fromhex("302a300506032b6570032100")


class _DispatchUser(NamedTuple):
    expires_at: int
    fingerprint: bytes
    username: str | None


class HistoryBindingsDefinition(SqlTableDefinition):
    name = BINDINGS_TABLE
    prototype = f"""
        {BINDINGS_TABLE} (
            row_id TEXT PRIMARY KEY NOT NULL,
            job_id INTEGER NOT NULL,
            origin TEXT NOT NULL,
            database_generation TEXT NOT NULL,
            backend_epoch TEXT NOT NULL,
            task_id TEXT NOT NULL,
            start_id TEXT NOT NULL,
            authority_key_id TEXT NOT NULL,
            issuer_key_id TEXT NOT NULL,
            UNIQUE (database_generation, start_id),
            UNIQUE (database_generation, backend_epoch, task_id)
        )
    """
    version = 1

    def migrate(self, last_version: int, db_provider: DBProviderWrapper) -> None:
        # The first schema is created by the database during registration.
        pass


class HistoryCancellationDefinition(SqlTableDefinition):
    name = CANCEL_TABLE
    prototype = f"""
        {CANCEL_TABLE} (
            row_id TEXT PRIMARY KEY NOT NULL,
            start_fingerprint BLOB NOT NULL,
            receipt TEXT
        )
    """
    version = 1

    def migrate(self, last_version: int, db_provider: DBProviderWrapper) -> None:
        # Older bindings lack signed file identity. Never backfill from filenames.
        pass


class HistoryCancelTerminalDefinition(SqlTableDefinition):
    name = TERMINAL_TABLE
    prototype = f"""
        {TERMINAL_TABLE} (
            row_id TEXT PRIMARY KEY NOT NULL,
            operation_id TEXT UNIQUE NOT NULL,
            cleanup_id TEXT UNIQUE NOT NULL,
            receipt TEXT NOT NULL
        )
    """
    version = 1

    def migrate(self, last_version: int, db_provider: DBProviderWrapper) -> None:
        # Existing handler receipts cannot supply terminal evidence.
        pass


def _matches(pattern: re.Pattern[str], value: Any) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _message(domain: bytes, fields: tuple[str, ...], value: dict[str, Any]) -> bytes:
    return domain + json.dumps(
        [value[field] for field in fields], ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def _base64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _start_fingerprint(value: dict[str, Any]) -> bytes:
    return hashlib.sha256(_message(b"", _RECEIPT_FIELDS, value)).digest()


def _verify_signature(
    verifier: Any, domain: bytes, fields: tuple[str, ...], value: dict[str, Any]
) -> bool:
    if not _matches(_SIGNATURE, value["signature"]):
        return False
    signature = base64.urlsafe_b64decode(value["signature"] + "==")
    if _base64url(signature) != value["signature"]:
        return False
    try:
        verifier.verify(signature + _message(domain, fields, value))
    except (ValueError, TypeError):
        return False
    return True


def _read_signing_seed(path: pathlib.Path) -> bytes:
    if not path.is_absolute():
        raise ValueError("Expected an absolute key path")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as key_file:
        info = os.fstat(key_file.fileno())
        if (
            not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077 or info.st_nlink != 1
        ):
            raise ValueError("Expected a private signing key")
        seed = key_file.read(67).decode("ascii")
        if seed.endswith("\n"):
            seed = seed[:-1]
    if not _matches(_HEX32, seed):
        raise ValueError("Expected a 32-byte signing seed")
    return bytes.fromhex(seed)


class HistoryAssociation:
    def __init__(
        self, config: ConfigHelper, database: MoonrakerDatabase, history_table: str
    ) -> None:
        from libnacl.sign import Signer, Verifier

        self.server = config.get_server()
        self.database = database
        self.history_table = history_table
        self._dispatch_users: dict[str, _DispatchUser] = {}
        self.origin: str = config.get("origin")
        origin_match = _ORIGIN.fullmatch(self.origin)
        port = int(origin_match[1]) if origin_match else 0
        if not 1 <= port <= 65535 or port == 80:
            raise self.server.error("Invalid screen history association origin")
        issuer_key: str = config.get("issuer_public_key")
        dispatch_key: str | None = config.get("dispatch_public_key", None)
        signing_key = pathlib.Path(config.get("signing_key_path")).expanduser()
        try:
            if not _matches(_HEX32, issuer_key):
                raise ValueError("Invalid issuer key")
            self.issuer = Verifier(issuer_key.encode("ascii"))
            self.signer = Signer(_read_signing_seed(signing_key))
            self.dispatch_verifier = None
            if dispatch_key is not None:
                if not _matches(_HEX32, dispatch_key):
                    raise ValueError("Invalid dispatch key")
                self.dispatch_verifier = Verifier(dispatch_key.encode("ascii"))
        except (OSError, ValueError, AttributeError):
            raise self.server.error("Invalid screen history association keys") from None
        if self.signer.vk.hex() == issuer_key:
            raise self.server.error("Screen history issuer and proof keys must differ")
        if dispatch_key in (issuer_key, self.signer.vk.hex()):
            raise self.server.error("Screen print dispatch requires a separate key")
        self.issuer_key_id = hashlib.sha256(bytes.fromhex(issuer_key)).hexdigest()
        self.authority_key_id = hashlib.sha256(
            _SPKI_ED25519_PREFIX + self.signer.vk
        ).hexdigest()
        self.database.enable_history_generation()
        self.database.register_table(HistoryBindingsDefinition())
        self.database.register_table(HistoryCancellationDefinition())
        self.database.register_table(HistoryCancelTerminalDefinition())
        self.server.register_endpoint(
            "/server/history/cancel_terminal", RequestType.POST,
            self._handle_terminal_proof
        )
        self.server.register_endpoint(
            "/server/history/cancel_receipt", RequestType.POST,
            self._handle_cancel_proof
        )
        self.server.register_endpoint(
            "/server/history/association", RequestType.GET | RequestType.POST,
            self._handle_request
        )

    def _matches_start_fields(self, fields: dict[str, Any]) -> bool:
        filename = fields["filename"]
        return (
            fields["origin"] == self.origin
            and fields["authorityKeyId"] == self.authority_key_id
            and isinstance(filename, str) and 1 <= len(filename) <= 4096
            and all(part not in ("", ".", "..") for part in filename.split("/"))
            and "\\" not in filename
            and all(ord(char) >= 32 and ord(char) != 127 for char in filename)
            and _matches(_HEX32, fields["fileSha256"])
            and _matches(_UUID4, fields["databaseGeneration"])
            and _matches(_UUID4, fields["startId"])
            and _matches(_IDENTIFIER, fields["backendEpoch"])
            and _matches(_IDENTIFIER, fields["taskId"])
        )

    def verify_receipt(self, receipt: Any, filename: str) -> dict[str, str] | None:
        if (
            isinstance(receipt, dict)
            and receipt.keys() == {*_RECEIPT_FIELDS, "signature"}
            and receipt["filename"] == filename
            and self._matches_start_fields(receipt)
            and _verify_signature(
                self.issuer, b"screen-history-start-receipt-v1\0", _RECEIPT_FIELDS,
                receipt
            )
        ):
            return dict(receipt)
        return None

    async def authenticate_dispatch(
        self, intent: Any, username: str | None = None
    ) -> dict[str, Any]:
        if self.dispatch_verifier is None:
            raise self.server.error("Screen print dispatch unavailable", 503)
        now = int(time.time())
        if (
            not isinstance(intent, dict)
            or intent.keys() != {*_INTENT_FIELDS, "signature"}
            or not self._matches_start_fields(intent)
            or type(intent["expiresAt"]) is not int
            or not now < intent["expiresAt"] <= now + _MAX_INTENT_LIFETIME
            or not _verify_signature(
                self.dispatch_verifier, b"screen-history-start-intent-v1\0",
                _INTENT_FIELDS, intent
            )
        ):
            raise self.server.error("Invalid screen print intent", 403)
        generation = await self.database.queue_sql_callback(
            self.database.require_history_generation
        )
        if intent["databaseGeneration"] != generation:
            raise self.server.error("Screen print history generation changed", 409)
        # The notification can precede the RPC response or outlive it. Keep
        # attribution local to the exact signed request, never the next job.
        self._dispatch_users = {
            key: entry for key, entry in self._dispatch_users.items()
            if entry.expires_at > now
        }
        start_id = intent["startId"]
        if start_id in self._dispatch_users:
            # Two callers presented the same start. Neither can claim it.
            username = None
        self._dispatch_users[start_id] = _DispatchUser(
            intent["expiresAt"], _start_fingerprint(intent), username
        )
        return dict(intent)

    def clear_dispatch_users(self) -> None:
        self._dispatch_users.clear()

    def take_dispatch_user(self, receipt: dict[str, str]) -> str | None:
        entry = self._dispatch_users.pop(receipt["startId"], None)
        if entry is None or entry.expires_at <= int(time.time()):
            return None
        if entry.fingerprint != _start_fingerprint(receipt):
            return None
        return entry.username

    def record_binding(
        self, conn: sqlite3.Connection, row_id: str, job_id: int,
        receipt: dict[str, str]
    ) -> bool:
        try:
            generation = self.database.require_history_generation(conn)
        except self.server.error:
            return False
        if generation != receipt["databaseGeneration"]:
            return False
        # Keep consumed receipts after deletion. An old job ID can be reused,
        # but it cannot match the immutable row ID on a new history row.
        consumed = conn.execute(
            f"SELECT 1 FROM {BINDINGS_TABLE} WHERE database_generation = ? "
            "AND (start_id = ? OR (backend_epoch = ? AND task_id = ?))",
            (generation, receipt["startId"], receipt["backendEpoch"], receipt["taskId"])
        ).fetchone()
        if consumed is not None:
            return False
        cursor = conn.execute(
            f"INSERT INTO {BINDINGS_TABLE} VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                row_id, job_id, self.origin, generation, receipt["backendEpoch"],
                receipt["taskId"], receipt["startId"], self.authority_key_id,
                self.issuer_key_id
            )
        )
        if cursor.rowcount != 1:
            raise self.server.error("Unable to insert screen history binding", 500)
        conn.execute(
            f"INSERT INTO {CANCEL_TABLE} (row_id, start_fingerprint) VALUES (?, ?)",
            (row_id, _start_fingerprint(receipt))
        )
        return True

    def _valid_cancel(self, value: Any, *, terminal: bool = False) -> bool:
        fields: tuple[str, ...] = _TERMINAL_RECEIPT if terminal else _CANCEL_RECEIPT
        domain = (
            b"screen-history-cancel-terminal-v1\0" if terminal
            else b"screen-history-cancel-receipt-v1\0"
        )
        return (
            isinstance(value, dict)
            and value.keys() == {*fields, "signature"}
            and self._matches_start_fields(value)
            and _matches(_IDENTIFIER, value["operationId"])
            and _matches(_HEX32, value["intentSha256"])
            and _matches(_UUID4, value["issuerEpoch"])
            and value["result"] == "handler_returned"
            and (not terminal or (
                _matches(_HEX32, value["configDigest"])
                and _matches(_HEX32, value["planDigest"])
                and _matches(_IDENTIFIER, value["sourceEpoch"])
                and _matches(_UUID4, value["deviceEpoch"])
                and _matches(_HEX32, value["heatIntentSha256"])
                and value["motion"] == "fenced_stopped"
                and value["heat"] == "extruder=0,heater_bed=0"
                and _matches(_UUID4, value["cleanupId"])
                and value["residual"] == "none"
            ))
            and _verify_signature(self.issuer, domain, fields, value)
        )

    async def record_cancel_receipt(self, receipt: Any) -> bool:
        return await self._save_cancel(receipt, terminal=False)

    async def record_cancel_terminal(self, receipt: Any) -> bool:
        return await self._save_cancel(receipt, terminal=True)

    async def _save_cancel(self, receipt: Any, *, terminal: bool) -> bool:
        if not self._valid_cancel(receipt, terminal=terminal):
            return False
        value = dict(receipt)

        def save(conn: sqlite3.Connection) -> bool:
            if conn.in_transaction:
                return False
            conn.execute("BEGIN IMMEDIATE")
            with conn:
                generation = self.database.require_history_generation(conn)
                if generation != value["databaseGeneration"]:
                    return False
                row = conn.execute(
                    f"SELECT row_id, job_id FROM {BINDINGS_TABLE} "
                    "WHERE database_generation = ? AND start_id = ? "
                    "AND backend_epoch = ? AND task_id = ?",
                    (generation, value["startId"], value["backendEpoch"],
                     value["taskId"])
                ).fetchone()
                if row is None or self._lookup_binding(
                    conn, row["job_id"], row["row_id"], generation
                ) is None:
                    return False
                if terminal:
                    handler = self._read_handler(conn, row["row_id"], value, True)
                    if handler is None or any(
                        value[key] != handler[key] for key in _CANCEL_RECEIPT
                    ):
                        return False
                    cursor = conn.execute(
                        f"INSERT INTO {TERMINAL_TABLE} "
                        "(row_id, operation_id, cleanup_id, receipt) "
                        "VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
                        (row["row_id"], value["operationId"], value["cleanupId"],
                         json.dumps(value))
                    )
                    return cursor.rowcount == 1
                cursor = conn.execute(
                    f"UPDATE {CANCEL_TABLE} SET receipt = ? WHERE row_id = ? "
                    "AND start_fingerprint = ? AND receipt IS NULL",
                    (json.dumps(value), row["row_id"], _start_fingerprint(value))
                )
                return cursor.rowcount == 1

        return await self.database.queue_sql_callback(save)

    def _read_handler(
        self, conn: sqlite3.Connection, row_id: str, binding: dict[str, str],
        require_cancelled: bool
    ) -> dict[str, str] | None:
        row = conn.execute(
            "SELECT c.start_fingerprint, c.receipt, j.filename, j.status "
            f"FROM {CANCEL_TABLE} AS c JOIN {BINDINGS_TABLE} AS b USING(row_id) "
            f"JOIN {self.history_table} AS j "
            f"ON j.{HISTORY_ROW_ID} = c.row_id AND j.job_id = b.job_id "
            "WHERE c.row_id = ? AND c.receipt IS NOT NULL", (row_id,)
        ).fetchone()
        if row is None or (require_cancelled and row["status"] != "cancelled"):
            return None
        try:
            receipt = json.loads(row["receipt"])
        except (ValueError, TypeError, RecursionError):
            return None
        if (
            not self._valid_cancel(receipt)
            or receipt["filename"] != row["filename"]
            or _start_fingerprint(receipt) != row["start_fingerprint"]
            or any(receipt[key] != binding[key] for key in (
                "databaseGeneration", "backendEpoch", "taskId", "startId", "operationId"
            ))
        ):
            return None
        return receipt

    def read_jobs(
        self, conn: sqlite3.Connection, sql: str, args: list[Any]
    ) -> list[dict[str, Any]]:
        rows = [dict(row) for row in conn.execute(sql, args)]
        try:
            generation = self.database.require_history_generation(conn)
        except self.server.error:
            return rows
        for row in rows:
            row_id = row.get(HISTORY_ROW_ID)
            if row_id is None:
                continue
            result = self._lookup_binding(conn, row["job_id"], row_id, generation)
            if result is not None:
                row["rowId"] = row_id
                row["databaseGeneration"] = generation
        return rows

    def _lookup_binding(
        self, conn: sqlite3.Connection, job_id: int, row_id: str, generation: str
    ) -> sqlite3.Row | None:
        return conn.execute(
            f"SELECT binding.* FROM {BINDINGS_TABLE} AS binding "
            f"JOIN {self.history_table} AS job "
            f"ON job.{HISTORY_ROW_ID} = binding.row_id "
            "AND job.job_id = binding.job_id "
            "WHERE binding.job_id = ? AND binding.row_id = ? AND binding.origin = ? "
            "AND binding.database_generation = ? AND binding.authority_key_id = ? "
            "AND binding.issuer_key_id = ?",
            (
                job_id, row_id, self.origin, generation,
                self.authority_key_id, self.issuer_key_id
            )
        ).fetchone()

    async def _handle_request(self, request: WebRequest) -> dict[str, str]:
        args = request.get_args()
        if request.get_request_type() == RequestType.GET:
            if args:
                raise self.server.error("Invalid history association request", 400)
            return await self.database.queue_sql_callback(self._describe)
        job_id = self._challenge_job(args)
        return await self.database.queue_sql_callback(
            lambda conn: self._prove(conn, job_id, args)
        )

    def _challenge_job(self, args: dict[str, Any]) -> int:
        if (
            args.keys() != set(_PROOF_FIELDS) or args["origin"] != self.origin
            or not _matches(_UUID4, args["databaseGeneration"])
            or not _matches(_UUID4, args["rowId"])
            or not _matches(_JOB_ID, args["jobId"])
            or not _matches(_HEX32, args["challenge"])
        ):
            raise self.server.error("Invalid screen history association challenge", 400)
        job_id = int(args["jobId"], 16)
        if not 1 <= job_id <= 0x7FFFFFFFFFFFFFFF or f"{job_id:06X}" != args["jobId"]:
            raise self.server.error("Invalid screen history association challenge", 400)
        return job_id

    async def _handle_cancel_proof(self, request: WebRequest) -> dict[str, str]:
        return await self._cancel_proof(request, terminal=False)

    async def _handle_terminal_proof(self, request: WebRequest) -> dict[str, str]:
        return await self._cancel_proof(request, terminal=True)

    async def _cancel_proof(
        self, request: WebRequest, *, terminal: bool
    ) -> dict[str, str]:
        args = dict(request.get_args())
        operation = args.pop("operationId", None)
        if not _matches(_IDENTIFIER, operation):
            raise self.server.error("Invalid cancellation challenge", 400)
        job_id = self._challenge_job(args)

        def prove(conn: sqlite3.Connection) -> dict[str, str]:
            unavailable = self.server.error("Cancellation receipt unavailable", 404)
            if conn.in_transaction:
                raise unavailable
            # Both receipts and the live job must share one committed snapshot.
            conn.execute("BEGIN")
            with conn:
                binding = self._binding(conn, job_id, args)
                binding["operationId"] = operation
                handler = self._read_handler(conn, args["rowId"], binding, terminal)
                if handler is None:
                    raise unavailable
                binding.update({key: handler[key] for key in _CANCEL_FIELDS})
                fields: tuple[str, ...] = _CANCEL_PROOF
                domain = b"screen-history-cancel-proof-v1\0"
                if terminal:
                    row = conn.execute(
                        f"SELECT cleanup_id, receipt FROM {TERMINAL_TABLE} "
                        "WHERE row_id = ? AND operation_id = ?",
                        (args["rowId"], operation)
                    ).fetchone()
                    if row is None:
                        raise unavailable
                    try:
                        receipt = json.loads(row["receipt"])
                    except (ValueError, TypeError, RecursionError):
                        raise unavailable from None
                    if (
                        not self._valid_cancel(receipt, terminal=True)
                        or receipt["cleanupId"] != row["cleanup_id"]
                        or any(receipt[k] != handler[k] for k in _CANCEL_RECEIPT)
                    ):
                        raise unavailable
                    fields = _TERMINAL_PROOF
                    domain = b"screen-history-cancel-terminal-proof-v1\0"
                    binding.update({key: receipt[key] for key in (
                        "filename", "fileSha256", *_TERMINAL_FIELDS
                    )})
            message = _message(domain, fields, binding)
            binding["signature"] = _base64url(self.signer.signature(message))
            return binding

        return await self.database.queue_sql_callback(prove)

    def _describe(self, conn: sqlite3.Connection) -> dict[str, str]:
        return {
            "origin": self.origin,
            "databaseGeneration": self.database.require_history_generation(conn),
            "authorityKeyId": self.authority_key_id
        }

    def _binding(
        self, conn: sqlite3.Connection, job_id: int, args: dict[str, str]
    ) -> dict[str, str]:
        generation = self.database.require_history_generation(conn)
        if generation != args["databaseGeneration"]:
            raise self.server.error("Screen history association unavailable", 404)
        result = self._lookup_binding(conn, job_id, args["rowId"], generation)
        if result is None:
            raise self.server.error("Screen history association unavailable", 404)
        return {
            **args,
            "backendEpoch": result["backend_epoch"],
            "taskId": result["task_id"],
            "startId": result["start_id"]
        }

    def _prove(
        self, conn: sqlite3.Connection, job_id: int, args: dict[str, str]
    ) -> dict[str, str]:
        binding = self._binding(conn, job_id, args)
        message = _message(
            b"screen-isolated-history-binding-v1\0",
            (*_PROOF_FIELDS, "backendEpoch", "taskId", "startId"),
            binding
        )
        binding["signature"] = _base64url(self.signer.signature(message))
        return binding
