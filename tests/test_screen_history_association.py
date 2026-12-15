# Offline integration tests for the SCREEN history association writer.

from __future__ import annotations

import asyncio
import base64
import hashlib
import inspect
import json
import os
import shutil
import sqlite3
import tempfile
import time
import unittest
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager, closing
from pathlib import Path
from unittest.mock import AsyncMock, patch

import libnacl

from moonraker.common import APITransport, RequestType, SCREEN_START_INTENT, WebRequest
from moonraker.common import KlippyState, UserInfo
from moonraker.components.database import MoonrakerDatabase
from moonraker.components.history import History
from moonraker.components.history_association import HistoryAssociation
from moonraker.components.job_state import JobState
from moonraker.components.klippy_apis import KlippyAPI
from moonraker.components.klippy_connection import KlippyConnection
from moonraker.confighelper import ConfigHelper, DictSourceWrapper
from moonraker.eventloop import EventLoop
from moonraker.utils import ServerError


ORIGIN = "http://127.0.0.1:17125"
FILENAME = "plate.gcode"
HISTORY_LIST = "/server/history/list"
HISTORY_JOB = "/server/history/job"
PROOF = "/server/history/association"
START = "/printer/print/start"
RECEIPT_KEY = "anyraid_start_receipt"
ISSUER_SEED = bytes.fromhex("12" * 32)
PROOF_SEED = bytes.fromhex("34" * 32)
DISPATCH_SEED = bytes.fromhex("56" * 32)
ED25519_SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")


def wire_message(prefix, values):
    return prefix + json.dumps(
        values, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def b64url(raw):
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def receipt_signed(fields, secret):
    message = wire_message(b"screen-history-start-receipt-v1\0", list(fields.values()))
    signature = libnacl.crypto_sign(message, secret)[:64]
    return {**fields, "signature": b64url(signature)}


class OfflineServer:
    error = ServerError

    def __init__(self, directory):
        self.loop = EventLoop()
        self.directory = directory
        self.components = {"file_manager": OfflineFileManager()}
        self.endpoints = {}
        self.handlers = defaultdict(list)
        self.pending_events = []

    def get_event_loop(self):
        return self.loop

    def is_running(self):
        return False

    def get_app_args(self):
        return {
            "data_path": str(self.directory),
            "is_default_data_path": False,
            "instance_uuid": "test-moonraker-instance",
        }

    def lookup_component(self, name, default=None):
        return self.components.get(name, default)

    def add_log_rollover_item(self, *_args):
        pass

    def register_notification(self, *_args):
        pass

    def register_endpoint(self, path, methods, callback, **_kwargs):
        self.endpoints[path] = (methods, callback)

    register_debug_endpoint = register_endpoint

    def register_event_handler(self, event, callback):
        self.handlers[event].append(callback)

    def send_event(self, event, *args):
        async def dispatch():
            for callback in self.handlers[event]:
                result = callback(*args)
                if inspect.isawaitable(result):
                    await result

        return self.schedule(dispatch())

    def schedule(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.pending_events.append(task)
        return task

    async def drain_events(self):
        while self.pending_events:
            events, self.pending_events = self.pending_events, []
            await asyncio.gather(*events)

    async def request(self, path, method=RequestType.GET, **args):
        methods, callback = self.endpoints[path]
        if method not in methods:
            raise AssertionError(f"Unexpected API method: {method}")
        return await callback(WebRequest(path, args, request_type=method))


class OfflineFileManager:
    def __init__(self):
        self.metadata = {}

    def get_metadata_storage(self):
        return self.metadata

    def check_file_exists(self, *_args):
        return True


class OfflineMoonraker:
    def __init__(self, directory, section):
        self.server = OfflineServer(directory)
        source = DictSourceWrapper()
        source.read_dict({"server": {}, **section})
        self.config = ConfigHelper(self.server, source, "server", {})
        self.database = MoonrakerDatabase(self.config)
        self.server.components["database"] = self.database
        self.job_state = JobState(self.config)
        self.server.components["job_state"] = self.job_state
        self.history = History(self.config)
        self.server.components["history"] = self.history
        with patch.object(self.config, "getpath", return_value=directory / "unused.sock"):
            self.klippy = KlippyConnection(self.config)
        self.server.components["klippy_connection"] = self.klippy
        self.server.components["klippy_apis"] = KlippyAPI(self.config)
        self.job_state.last_print_stats = {"state": "standby", "filename": ""}

    async def init(self):
        await self.database.component_init()
        await self.history.component_init()

    async def rows(self):
        return (await self.server.request(HISTORY_LIST))["jobs"]

    async def generation(self):
        return (await self.server.request(PROOF))["databaseGeneration"]

    async def status(self, state=None, **fields):
        if state is not None:
            fields["state"] = state
        await self.job_state._status_update({"print_stats": fields}, 0.0)
        await self.server.drain_events()

    async def start(self, receipt=None):
        fields = {"filename": FILENAME, "total_duration": 0.0}
        if receipt is not None:
            fields[RECEIPT_KEY] = receipt
        await self.status("printing", **fields)

    async def complete(self):
        await self.status("complete", filename=FILENAME, total_duration=1.0)

    async def proof(self, generation, row, **changes):
        request = {
            "origin": ORIGIN,
            "databaseGeneration": generation,
            "jobId": row["job_id"],
            "rowId": row["rowId"],
            "challenge": "ab" * 32,
        }
        request.update(changes)
        return await self.server.request(PROOF, RequestType.POST, **request)


class ScreenHistoryAssociationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="moonraker-history-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.issuer_public, self.issuer_secret = libnacl.crypto_sign_seed_keypair(
            ISSUER_SEED
        )
        self.proof_public, _ = libnacl.crypto_sign_seed_keypair(PROOF_SEED)
        self.dispatch_public, self.dispatch_secret = libnacl.crypto_sign_seed_keypair(
            DISPATCH_SEED
        )
        key_file = self.directory / "proof.key"
        key_file.write_text(PROOF_SEED.hex(), encoding="ascii")
        key_file.chmod(0o600)
        self.section = {"history screen_association": {
            "origin": ORIGIN,
            "issuer_public_key": self.issuer_public.hex(),
            "signing_key_path": str(key_file),
        }}

    @asynccontextmanager
    async def instance(self, directory=None, *, enabled=True):
        printer_data = directory or self.directory
        printer_data.mkdir(exist_ok=True)
        moon = OfflineMoonraker(printer_data, self.section if enabled else {})
        try:
            await moon.init()
            yield moon
        finally:
            await moon.database.close()

    def receipt(self, generation, **adjustment):
        fields = {
            "origin": ORIGIN,
            "databaseGeneration": generation,
            "backendEpoch": "test-backend-epoch",
            "taskId": "test-task-id",
            "startId": "e1522360-9539-41fc-8392-ae50d05b403d",
            "authorityKeyId": hashlib.sha256(
                ED25519_SPKI_PREFIX + self.proof_public
            ).hexdigest(),
            "filename": FILENAME,
            "fileSha256": hashlib.sha256(b"isolated test bytes").hexdigest(),
        }
        fields.update(adjustment)
        return receipt_signed(fields, self.issuer_secret)

    def signed_intent(self, generation, **adjustment):
        fields = self.receipt(generation)
        fields.pop("signature")
        fields["expiresAt"] = int(time.time()) + 120
        fields.update(adjustment)
        message = wire_message(
            b"screen-history-start-intent-v1\0", list(fields.values())
        )
        signature = libnacl.crypto_sign(message, self.dispatch_secret)[:64]
        return {**fields, "signature": b64url(signature)}

    def enable_dispatch(self):
        self.section["history screen_association"]["dispatch_public_key"] = (
            self.dispatch_public.hex()
        )

    @asynccontextmanager
    async def capture_klippy_start(self, moon, **mock_options):
        with (
            patch.object(moon.klippy, "is_connected", return_value=True),
            patch.object(moon.klippy, "_request_standard", **mock_options) as dispatch,
        ):
            try:
                yield dispatch
            finally:
                await moon.server.drain_events()

    async def test_signed_start_reaches_same_klippy_start_transport(self):
        self.enable_dispatch()
        async with self.instance() as moon:
            generation = await moon.generation()
            intent = self.signed_intent(generation, filename="目录/切片.gcode")
            async with self.capture_klippy_start(moon, return_value="ok") as dispatch:
                self.assertEqual(
                    await moon.server.request(
                        START, RequestType.POST, **{SCREEN_START_INTENT: intent}
                    ), "ok"
                )
                request = dispatch.await_args.args[0]
                self.assertEqual(request.get_endpoint(), "gcode/script")
                self.assertEqual(request.get_args(), {SCREEN_START_INTENT: intent})
                self.assertEqual(await moon.rows(), [])

                receipt = self.receipt(generation, filename=intent["filename"])
                await moon.status(
                    "printing", filename=intent["filename"], **{RECEIPT_KEY: receipt}
                )
                (row,) = await moon.rows()
                proof = await moon.proof(generation, row)
                self.assertEqual(proof["startId"], intent["startId"])
                self.assert_proof_signature(proof)

    async def dispatch_as(self, moon, intent, username):
        request = WebRequest(
            START, {SCREEN_START_INTENT: intent}, RequestType.POST,
            user=UserInfo(username, ""),
        )
        return await moon.server.endpoints[START][1](request)

    async def test_signed_user_follows_receipt_before_or_after_ack(self):
        self.enable_dispatch()
        for order in ("ack-first", "ack-last", "lost-ack"):
            with self.subTest(order=order):
                async with self.instance(self.directory / order) as moon:
                    generation = await moon.generation()
                    intent = self.signed_intent(generation)
                    receipt = self.receipt(generation)

                    async def notify(_request):
                        if order != "ack-first":
                            await moon.start(receipt)
                            await moon.complete()
                            # A second client starts the same file before the
                            # first HTTP caller receives its delayed response.
                            await moon.start()
                        if order == "lost-ack":
                            raise ServerError("Lost Klippy response", 503)
                        return "ok"

                    async with self.capture_klippy_start(moon, side_effect=notify):
                        if order == "lost-ack":
                            with self.assertRaises(ServerError):
                                await self.dispatch_as(moon, intent, "first")
                        else:
                            await self.dispatch_as(moon, intent, "first")
                    if order == "ack-first":
                        await moon.start(receipt)
                        await moon.complete()
                        await moon.start()
                    await moon.complete()
                    ordinary, signed = await moon.rows()
                    self.assert_unbound(ordinary)
                    self.assertEqual(ordinary["user"], "No User")
                    self.assertEqual(signed["user"], "first")
                    self.assert_proof_signature(await moon.proof(generation, signed))

    async def test_signed_user_needs_exact_receipt_and_a_new_binding(self):
        self.enable_dispatch()
        async with self.instance() as moon:
            generation = await moon.generation()
            intent = self.signed_intent(generation)
            async with self.capture_klippy_start(moon, return_value="ok"):
                await self.dispatch_as(moon, intent, "first")
            await moon.start(self.receipt(generation, fileSha256="a" * 64))
            await moon.complete()
            (different,) = await moon.rows()
            self.assertEqual(different["user"], "No User")
            async with self.capture_klippy_start(moon, return_value="ok"):
                await self.dispatch_as(moon, intent, "second")
            await moon.start(self.receipt(generation))
            await moon.complete()
            replay, _ = await moon.rows()
            self.assert_unbound(replay)
            self.assertEqual(replay["user"], "No User")

    async def test_signed_ack_does_not_set_username_without_receipt(self):
        self.enable_dispatch()
        async with self.instance() as moon:
            intent = self.signed_intent(await moon.generation())
            async with self.capture_klippy_start(moon, return_value="ok"):
                await self.dispatch_as(moon, intent, "signed-user")
            await moon.start()
            await moon.complete()
            async with self.capture_klippy_start(moon, return_value="ok"):
                await moon.server.components["klippy_apis"].start_print(
                    FILENAME, user=UserInfo("ordinary-user", "")
                )
            await moon.start()
            await moon.complete()
            legacy, unsigned = await moon.rows()
            self.assertEqual(unsigned["user"], "No User")
            self.assertEqual(legacy["user"], "ordinary-user")

    async def test_disconnect_expiry_and_duplicate_callers_clear_attribution(self):
        self.enable_dispatch()
        for case in ("disconnect", "expiry", "duplicate"):
            with self.subTest(case=case):
                async with self.instance(self.directory / case) as moon:
                    generation = await moon.generation()
                    intent = self.signed_intent(generation)
                    receipt = self.receipt(generation)
                    async with self.capture_klippy_start(moon, return_value="ok"):
                        await self.dispatch_as(moon, intent, "first")
                        if case == "duplicate":
                            await self.dispatch_as(moon, intent, "second")
                    if case == "disconnect":
                        await moon.klippy._on_connection_closed()
                        snapshot = {"print_stats": {
                            "state": "standby", "filename": FILENAME,
                            RECEIPT_KEY: receipt,
                        }}
                        with patch.object(
                            moon.klippy.klippy_apis, "subscribe_objects",
                            return_value=snapshot
                        ):
                            await moon.job_state._handle_started(KlippyState.READY)
                        self.assertNotIn(RECEIPT_KEY, moon.job_state.get_last_stats())
                        self.assertEqual(await moon.rows(), [])
                    if case == "expiry":
                        expiry = intent["expiresAt"]
                        with patch.object(time, "time", return_value=expiry):
                            await moon.start(receipt)
                    else:
                        await moon.start(receipt)
                    await moon.complete()
                    (bound,) = await moon.rows()
                    self.assertEqual(bound["user"], "No User")
                    self.assert_proof_signature(await moon.proof(generation, bound))

    async def test_legacy_completion_event_cannot_overwrite_signed_user(self):
        self.enable_dispatch()
        async with self.instance() as moon:
            generation = await moon.generation()
            async with self.capture_klippy_start(moon, return_value="ok"):
                await self.dispatch_as(moon, self.signed_intent(generation), "signed")
            await moon.start(self.receipt(generation))
            await moon.server.send_event(
                "klippy_apis:job_start_complete", UserInfo("unrelated", "")
            )
            await moon.complete()
            (bound,) = await moon.rows()
            self.assertEqual(bound["user"], "signed")
            self.assert_proof_signature(await moon.proof(generation, bound))

    async def test_invalid_signed_start_and_raw_metadata_are_never_forwarded(self):
        self.enable_dispatch()
        async with self.instance() as moon:
            generation = await moon.generation()
            intent = self.signed_intent(generation)
            now = int(time.time())
            requests = [
                {SCREEN_START_INTENT: intent, "filename": FILENAME},
                {SCREEN_START_INTENT: None},
                {SCREEN_START_INTENT: self.receipt(generation)},
                {SCREEN_START_INTENT: {**intent, "taskId": "confused"}},
                {SCREEN_START_INTENT: self.signed_intent(generation, expiresAt=now)},
                {SCREEN_START_INTENT: self.signed_intent(generation, expiresAt=True)},
                {SCREEN_START_INTENT: self.signed_intent(generation, expiresAt=now + 400)},
                {SCREEN_START_INTENT: self.signed_intent(generation, filename="../test")},
                {SCREEN_START_INTENT: self.signed_intent(str(uuid.uuid4()))},
                {SCREEN_START_INTENT: self.signed_intent(generation, authorityKeyId="a" * 64)},
            ]
            async with self.capture_klippy_start(moon, return_value="ok") as dispatch:
                for request in requests:
                    with self.subTest(request=request), self.assertRaises(ServerError):
                        await moon.server.request(START, RequestType.POST, **request)
                with self.assertRaises(ServerError):
                    await moon.klippy.request(WebRequest(
                        "gcode/script", {SCREEN_START_INTENT: intent}
                    ))
                dispatch.assert_not_awaited()

    async def test_unsigned_legacy_start_works_with_dispatch_disabled(self):
        async with self.instance() as moon:
            intent = self.signed_intent(await moon.generation())
            async with self.capture_klippy_start(moon, return_value="ok") as dispatch:
                with self.assertRaises(ServerError):
                    await moon.server.request(
                        START, RequestType.POST, **{SCREEN_START_INTENT: intent}
                    )
                dispatch.assert_not_awaited()
                self.assertEqual(
                    await moon.server.request(START, RequestType.POST, filename=FILENAME),
                    "ok"
                )
                dispatch.assert_awaited_once()
                self.assertEqual(dispatch.await_args.args[0].get_args(), {
                    "script": f'SDCARD_PRINT_FILE FILENAME="{FILENAME}"'
                })

    async def test_unavailable_klippy_never_falls_back_to_legacy_start(self):
        self.enable_dispatch()
        async with self.instance() as moon:
            intent = self.signed_intent(await moon.generation())
            # Stock Klippy requires the script argument in gcode/script.
            async with self.capture_klippy_start(
                moon, side_effect=ServerError("No value for 'script'", 400)
            ) as dispatch:
                with self.assertRaises(ServerError):
                    await moon.server.request(
                        START, RequestType.POST, **{SCREEN_START_INTENT: intent}
                    )
                dispatch.assert_awaited_once()
                self.assertEqual(
                    dispatch.await_args.args[0].get_args(), {SCREEN_START_INTENT: intent}
                )

    def assert_unbound(self, job):
        self.assertNotIn("rowId", job)
        self.assertNotIn("databaseGeneration", job)
        self.assertNotIn(RECEIPT_KEY, job)

    def cancel_receipt(self, start, **changes):
        fields = {k: v for k, v in start.items() if k != "signature"}
        fields.update(operationId="cancel-1", intentSha256="cd" * 32,
                      issuerEpoch=str(uuid.uuid4()), result="handler_returned")
        fields.update(changes)
        message = wire_message(
            b"screen-history-cancel-receipt-v1\0", list(fields.values())
        )
        sig = libnacl.crypto_sign(message, self.issuer_secret)[:64]
        return {**fields, "signature": b64url(sig)}

    def cancel_terminal(self, handler, **changes):
        fields = {k: v for k, v in handler.items() if k != "signature"}
        fields.update(
            configDigest="01" * 32, planDigest="02" * 32, sourceEpoch="source-1",
            deviceEpoch=str(uuid.uuid4()), heatIntentSha256="03" * 32,
            motion="fenced_stopped", heat="extruder=0,heater_bed=0",
            cleanupId=str(uuid.uuid4()), residual="none"
        )
        fields.update(changes)
        message = wire_message(
            b"screen-history-cancel-terminal-v1\0", list(fields.values())
        )
        sig = libnacl.crypto_sign(message, self.issuer_secret)[:64]
        return {**fields, "signature": b64url(sig)}

    async def cancel_proof(self, moon, row, *, terminal=False, **changes):
        args = dict(origin=ORIGIN, jobId=row["job_id"], challenge="ab" * 32,
                    databaseGeneration=row["databaseGeneration"], rowId=row["rowId"],
                    operationId="cancel-1")
        args.update(changes)
        path = "cancel_terminal" if terminal else "cancel_receipt"
        return await moon.server.request(
            "/server/history/" + path, RequestType.POST, **args
        )

    async def test_terminal_requires_matching_committed_handler_and_cancel(self):
        async with self.instance() as moon:
            association = moon.history.association
            submit = association.record_cancel_terminal
            start = self.receipt(await moon.generation())
            await moon.start(start)
            handler = self.cancel_receipt(start)
            terminal = self.cancel_terminal(handler)
            self.assertFalse(await submit(terminal))
            self.assertTrue(await association.record_cancel_receipt(handler))
            self.assertFalse(await submit(terminal))
            await moon.status("cancelled")
            row, = await moon.rows()
            self.assertEqual(row["status"], "cancelled")
            for changes in (
                {"filename": "other.gcode"}, {"fileSha256": "ce" * 32},
                {"operationId": "cancel-2"}, {"intentSha256": "ef" * 32},
                {"issuerEpoch": str(uuid.uuid4())}, {"result": "success"},
                {"startId": str(uuid.uuid4())}, {"taskId": "other"},
                {"databaseGeneration": str(uuid.uuid4())}, {"backendEpoch": "old"},
                {"configDigest": ""}, {"planDigest": "AF" * 32}, {"sourceEpoch": 1},
                {"deviceEpoch": "abc"}, {"heatIntentSha256": "bad"},
                {"motion": "queue_empty"}, {"heat": "extruder=0"},
                {"heat": "heater_bed=0"}, {"heat": "extruder=255,heater_bed=0"},
                {"cleanupId": None}, {"residual": "pending"}, {"extra": "field"},
            ):
                with self.subTest(changes=changes):
                    invalid = self.cancel_terminal(handler, **changes)
                    self.assertFalse(await submit(invalid))
            self.assertFalse(await submit(handler))
            self.assertFalse(await submit(dict(terminal, configDigest="ff" * 32)))
            with self.assertRaises(ServerError):
                await self.cancel_proof(moon, row, terminal=True)
            self.assertTrue(await submit(terminal))

    async def test_terminal_concurrency_restart_and_read_only_challenge(self):
        async with self.instance() as moon:
            start = self.receipt(await moon.generation())
            await moon.start(start)
            await moon.status("cancelled")
            row, = await moon.rows()
            handler = self.cancel_receipt(start)
            association = moon.history.association
            self.assertTrue(await association.record_cancel_receipt(handler))
            submit = association.record_cancel_terminal
            candidates = [self.cancel_terminal(handler) for _ in range(2)]
            saved = await asyncio.gather(*(submit(item) for item in candidates))
            self.assertEqual(saved.count(True), 1)
            winner = candidates[saved.index(True)]
        async with self.instance() as moon:
            submit = moon.history.association.record_cancel_terminal
            self.assertFalse(await submit(winner))
            self.assertFalse(await submit(self.cancel_terminal(handler)))
            proof = await self.cancel_proof(moon, row, terminal=True)
            fields = (
                "origin", "jobId", "challenge", "databaseGeneration", "rowId",
                "backendEpoch", "taskId", "startId", "operationId", "intentSha256",
                "issuerEpoch", "result", "filename", "fileSha256", "configDigest",
                "planDigest", "sourceEpoch", "deviceEpoch", "heatIntentSha256",
                "motion", "heat", "cleanupId", "residual"
            )
            self.assertEqual(set(proof), {*fields, "signature"})
            for key in fields[5:]:
                self.assertEqual(proof[key], winner[key])
            message = wire_message(
                b"screen-history-cancel-terminal-proof-v1\0",
                [proof[key] for key in fields]
            )
            signature = base64.urlsafe_b64decode(proof["signature"] + "==")
            self.assertEqual(
                libnacl.crypto_sign_open(signature + message, self.proof_public),
                message
            )
            fresh = await self.cancel_proof(
                moon, row, terminal=True, challenge="bc" * 32
            )
            self.assertNotEqual(proof["signature"], fresh["signature"])
            self.assertNotIn("motion", await self.cancel_proof(moon, row))
            for changes in (
                {"rowId": str(uuid.uuid4())}, {"databaseGeneration": str(uuid.uuid4())},
                {"jobId": "000002"}, {"operationId": "other"}, {"challenge": "bad"},
                {"cleanupId": winner["cleanupId"]},
            ):
                with self.assertRaises(ServerError):
                    await self.cancel_proof(moon, row, terminal=True, **changes)
            await moon.server.request(
                HISTORY_JOB, RequestType.DELETE, uid=row["job_id"]
            )
            with self.assertRaises(ServerError):
                await self.cancel_proof(moon, row, terminal=True)
            for operation, reused in (
                ("cancel-1", {}), ("cancel-2", {"cleanupId": winner["cleanupId"]})
            ):
                other = self.receipt(
                    await moon.generation(), startId=str(uuid.uuid4()), taskId=operation
                )
                await moon.start(other)
                await moon.status("cancelled")
                other_handler = self.cancel_receipt(other, operationId=operation)
                self.assertTrue(await moon.history.association.record_cancel_receipt(
                    other_handler
                ))
                conflict = self.cancel_terminal(other_handler, **reused)
                self.assertFalse(await submit(conflict))

    async def test_terminal_interruption_and_damaged_evidence(self):
        async with self.instance() as moon:
            start = self.receipt(await moon.generation())
            await moon.start(start)
            await moon.status("cancelled")
            row, = await moon.rows()
            handler = self.cancel_receipt(start)
            association = moon.history.association
            submit = association.record_cancel_terminal
            terminal = self.cancel_terminal(handler)
            self.assertFalse(await submit(terminal))
            self.assertTrue(await association.record_cancel_receipt(handler))
            with closing(sqlite3.connect(moon.database.database_path)) as conn:
                conn.execute(
                    "CREATE TRIGGER interrupt AFTER INSERT ON "
                    "screen_history_cancel_terminals BEGIN "
                    "SELECT RAISE(ABORT, 'interrupted'); END"
                )
                with self.assertRaises(sqlite3.Error):
                    await submit(terminal)
                conn.execute("DROP TRIGGER interrupt")
                with self.assertRaises(ServerError):
                    await self.cancel_proof(moon, row, terminal=True)
                self.assertEqual((await self.cancel_proof(moon, row))["result"],
                                 "handler_returned")
                self.assertTrue(await submit(terminal))
                handlers = "screen_history_cancellations"
                terminals = "screen_history_cancel_terminals"
                for table, column, value in (
                    ("job_history", "filename", "other.gcode"),
                    ("job_history", "status", "in_progress"),
                    (handlers, "start_fingerprint", b"bad"),
                    (handlers, "receipt", "invalid"),
                    (handlers, "receipt", json.dumps(self.cancel_receipt(start))),
                    (terminals, "cleanup_id", str(uuid.uuid4())),
                    (terminals, "receipt", "["),
                    (terminals, "receipt",
                     json.dumps(dict(terminal, planDigest="ab" * 32))),
                ):
                    original = conn.execute(
                        f"SELECT {column} FROM {table}"
                    ).fetchone()[0]
                    update = f"UPDATE {table} SET {column} = ?"
                    with conn:
                        conn.execute(update, (value,))
                    with self.subTest(column=column), self.assertRaises(ServerError):
                        await self.cancel_proof(moon, row, terminal=True)
                    with conn:
                        conn.execute(update, (original,))
                await self.cancel_proof(moon, row, terminal=True)

    async def test_terminal_revoked_by_restore(self):
        backup = self.directory / "backup.sqlite"
        async with self.instance() as moon:
            start = self.receipt(await moon.generation())
            await moon.start(start)
            await moon.status("cancelled")
            row, = await moon.rows()
            handler = self.cancel_receipt(start)
            association = moon.history.association
            self.assertTrue(await association.record_cancel_receipt(handler))
            terminal = self.cancel_terminal(handler)
            self.assertTrue(await association.record_cancel_terminal(terminal))
            await moon.database.backup_database(backup)
            await moon.database.restore_database(backup)
            with self.assertRaises(ServerError):
                await self.cancel_proof(moon, row, terminal=True)
        async with self.instance() as moon:
            self.assertNotEqual(row["databaseGeneration"], await moon.generation())
            submit = moon.history.association.record_cancel_terminal
            self.assertFalse(await submit(terminal))
            with self.assertRaises(ServerError):
                await self.cancel_proof(moon, row, terminal=True)

    async def test_cancel_challenge_survives_restart_without_replaying(self):
        async with self.instance() as moon:
            start = self.receipt(await moon.generation())
            await moon.start(start)
            await moon.complete()
            row, = await moon.rows()
            submit = moon.history.association.record_cancel_receipt
            for changes in (
                {"taskId": "other"}, {"backendEpoch": "replacement"},
                {"databaseGeneration": str(uuid.uuid4())},
                {"startId": str(uuid.uuid4())}, {"fileSha256": "ee" * 32},
                {"filename": "other.gcode"}, {"result": "stopped"},
                {"issuerEpoch": "bad"}, {"operationId": ""},
            ):
                self.assertFalse(await submit(self.cancel_receipt(start, **changes)))
            receipt = self.cancel_receipt(start)
            self.assertFalse(await submit(dict(receipt, operationId="changed")))
            self.assertTrue(await submit(receipt))
            self.assertFalse(await submit(receipt))
            self.assertFalse(await submit(self.cancel_receipt(start)))
        async with self.instance() as moon:
            proof = await self.cancel_proof(moon, row)
            fields = (
                "origin", "jobId", "challenge", "databaseGeneration", "rowId",
                "backendEpoch", "taskId", "startId", "operationId", "intentSha256",
                "issuerEpoch", "result"
            )
            self.assertEqual(set(proof), {*fields, "signature"})
            for key in fields[5:]:
                self.assertEqual(proof[key], receipt[key])
            message = wire_message(
                b"screen-history-cancel-proof-v1\0", [proof[key] for key in fields]
            )
            signature = base64.urlsafe_b64decode(proof["signature"] + "==")
            self.assertEqual(
                libnacl.crypto_sign_open(signature + message, self.proof_public),
                message
            )
            fresh = await self.cancel_proof(moon, row, challenge="ef" * 32)
            self.assertNotEqual(fresh["signature"], proof["signature"])
            for changes in (
                {"operationId": "cancel-2"}, {"jobId": "000002"},
                {"rowId": str(uuid.uuid4())}, {"challenge": "bad"},
                {"databaseGeneration": str(uuid.uuid4())}, {"extra": "field"}
            ):
                with self.assertRaises(ServerError):
                    await self.cancel_proof(moon, row, **changes)
            await moon.server.request(
                HISTORY_JOB, RequestType.DELETE, uid=row["job_id"]
            )
            with self.assertRaises(ServerError):
                await self.cancel_proof(moon, row)

    async def test_interrupted_cancel_write_and_corrupt_record_cannot_prove(self):
        async with self.instance() as moon:
            start = self.receipt(await moon.generation())
            await moon.start(start)
            row, = await moon.rows()
            receipt = self.cancel_receipt(start)
            submit = moon.history.association.record_cancel_receipt
            with closing(sqlite3.connect(moon.database.database_path)) as conn:
                conn.execute(
                    "CREATE TRIGGER interrupt BEFORE UPDATE ON "
                    "screen_history_cancellations BEGIN "
                    "SELECT RAISE(ABORT, 'interrupted'); END"
                )
                with self.assertRaises(sqlite3.Error):
                    await submit(receipt)
                conn.execute("DROP TRIGGER interrupt")
                for damage in (False, True):
                    if damage:
                        self.assertTrue(await submit(receipt))
                        with conn:
                            conn.execute(
                                "UPDATE screen_history_cancellations SET receipt=?",
                                (json.dumps(dict(receipt, intentSha256="ff" * 32)),)
                            )
                    with self.assertRaises(ServerError):
                        await self.cancel_proof(moon, row)

    def assert_proof_signature(self, proof):
        fields = (
            "origin", "jobId", "challenge", "databaseGeneration", "rowId",
            "backendEpoch", "taskId", "startId",
        )
        self.assertEqual(set(proof), {*fields, "signature"})
        message = wire_message(
            b"screen-isolated-history-binding-v1\0", [proof[key] for key in fields]
        )
        signature = base64.urlsafe_b64decode(proof["signature"] + "==")
        self.assertEqual(
            libnacl.crypto_sign_open(signature + message, self.proof_public), message
        )

    async def test_standard_history_available_without_association_config(self):
        async with self.instance(enabled=False) as moon:
            await moon.start()
            await moon.complete()
            (row,) = await moon.rows()
            self.assertEqual(row["filename"], FILENAME)
            self.assertEqual(row["status"], "completed")
            self.assert_unbound(row)
            self.assertNotIn(PROOF, moon.server.endpoints)
            path = moon.database.database_path

        # An installation without the optional section must still accept the
        # 12 positional values that the pre-feature release writes on rollback.
        async with self.instance(enabled=False) as moon:
            self.assertEqual(moon.history.history_table.version, 1)
            self.assertEqual(await moon.rows(), [row])
        with closing(sqlite3.connect(path)) as conn, conn:
            self.assertEqual(conn.execute(
                "SELECT version FROM table_registry WHERE name='job_history'"
            ).fetchone(), (1,))
            conn.execute(
                "REPLACE INTO job_history VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (None, "legacy", FILENAME, "completed", 1., 2., 0., 1., 0.,
                 b"{}", b"[]", "default")
            )
        async with self.instance(enabled=False) as moon:
            legacy, original = await moon.rows()
            self.assertEqual(original, row)
            self.assertEqual(legacy["user"], "legacy")
        async with self.instance() as moon:
            self.assertEqual(moon.history.history_table.version, 2)
            self.assertEqual(await moon.rows(), [legacy, row])

    async def test_disabled_writer_preserves_previously_enabled_history(self):
        async with self.instance() as moon:
            generation = await moon.generation()
            await moon.start(self.receipt(generation))
            await moon.complete()
            (bound,) = await moon.rows()
        async with self.instance(enabled=False) as moon:
            self.assertEqual(moon.history.history_table.version, 2)
            self.assertNotIn(PROOF, moon.server.endpoints)
            await moon.start()
            await moon.complete()
            ordinary, hidden = await moon.rows()
            self.assertEqual(ordinary["status"], "completed")
            for row in (ordinary, hidden):
                self.assert_unbound(row)
                self.assertNotIn("history_row_id", row)
        async with self.instance() as moon:
            self.assertEqual(generation, await moon.generation())
            self.assertEqual(await moon.rows(), [ordinary, bound])
            self.assert_proof_signature(await moon.proof(generation, bound))

    async def test_deleting_active_job_does_not_resurrect_it_on_finish(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                directory = self.directory / str(enabled)
                async with self.instance(directory, enabled=enabled) as moon:
                    await moon.start()
                    (active,) = await moon.rows()
                    await moon.server.request(
                        HISTORY_JOB, RequestType.DELETE, uid=active["job_id"]
                    )
                    await moon.complete()
                    self.assertEqual(await moon.rows(), [])
                    await moon.start()
                    await moon.complete()
                    (next_job,) = await moon.rows()
                    self.assertEqual(next_job["job_id"], active["job_id"])
                    self.assertEqual(next_job["status"], "completed")

    async def test_same_file_with_stale_receipt_never_claims_an_intent(self):
        async with self.instance() as moon:
            receipt = self.receipt(await moon.generation())
            await moon.status(**{RECEIPT_KEY: receipt})
            await moon.start()
            await moon.complete()
            (ordinary,) = await moon.rows()
            self.assert_unbound(ordinary)

    async def test_inferred_start_on_terminal_notification_cannot_bind(self):
        async with self.instance() as moon:
            receipt = self.receipt(await moon.generation())
            await moon.status("complete", filename=FILENAME, **{RECEIPT_KEY: receipt})
            (ordinary,) = await moon.rows()
            self.assert_unbound(ordinary)

    async def test_subscription_snapshot_cannot_supply_fresh_start_receipt(self):
        async with self.instance() as moon:
            receipt = self.receipt(await moon.generation())
            socket_path = self.directory / "unused.sock"
            with patch.object(moon.config, "getpath", return_value=socket_path):
                connection = KlippyConnection(moon.config)

            class HistorySubscriber(APITransport):
                def send_status(self, status, eventtime):
                    status_update = moon.job_state._status_update(status, eventtime)
                    moon.server.schedule(status_update)

            connection.subscriptions[HistorySubscriber()] = {"print_stats": None}
            connection.subscription_cache["print_stats"] = {
                "state": "standby", "filename": FILENAME, RECEIPT_KEY: None,
            }
            response = {
                "eventtime": 0.0,
                "status": {"print_stats": {
                    "state": "printing", "filename": FILENAME, RECEIPT_KEY: receipt,
                }},
            }
            request = WebRequest(
                "objects/subscribe", {"objects": {"print_stats": None}},
                transport=APITransport(),
            )
            klippy_request = AsyncMock(return_value=response)
            with patch.object(connection, "_request_standard", klippy_request):
                await connection._request_subscripton(request)
            await moon.server.drain_events()
            (ordinary,) = await moon.rows()
            self.assert_unbound(ordinary)

    @unittest.skipUnless(os.name == "posix", "POSIX private signing key checks")
    async def test_insecure_key_file_disables_writer_registration(self):
        async with self.instance(enabled=False) as moon:
            source = DictSourceWrapper()
            source.read_dict(self.section)
            config = ConfigHelper(moon.server, source, "history screen_association", {})
            key_file = Path(config.get("signing_key_path"))
            key_file.chmod(0o644)
            with self.assertRaises(ServerError):
                HistoryAssociation(config, moon.database, "job_history")
            self.assertNotIn(PROOF, moon.server.endpoints)

    async def test_unsigned_or_wrongly_addressed_receipt_cannot_bind(self):
        async with self.instance() as moon:
            generation = await moon.generation()
            valid = self.receipt(generation)
            invalid_receipts = (
                {**valid, "taskId": "modified-signed-field"},
                {k: v for k, v in valid.items() if k != "signature"},
                self.receipt(generation, origin="http://127.0.0.1:17126"),
                self.receipt(generation, authorityKeyId="0" * 64),
                self.receipt(generation, filename="other.gcode"),
                self.receipt(generation, databaseGeneration=str(uuid.uuid4())),
            )
            for invalid in invalid_receipts:
                with self.subTest(receipt=invalid):
                    await moon.start(invalid)
                    await moon.complete()
                    self.assert_unbound((await moon.rows())[0])

    async def test_binding_survives_completion_and_restart(self):
        async with self.instance() as moon:
            generation = await moon.generation()
            receipt = self.receipt(generation)
            await moon.start(receipt)
            (row,) = await moon.rows()
            self.assertEqual(row["databaseGeneration"], generation)
            self.assertNotIn(RECEIPT_KEY, row)
            self.assertNotIn("history_row_id", row)
            self.assertNotIn("taskId", row)
            self.assertEqual(await moon.server.request(PROOF), {
                "origin": ORIGIN,
                "databaseGeneration": generation,
                "authorityKeyId": receipt["authorityKeyId"],
            })
            await moon.complete()
            completed = (await moon.rows())[0]
            self.assertEqual(completed["rowId"], row["rowId"])
            self.assertEqual(completed["status"], "completed")

        async with self.instance() as moon:
            self.assertEqual(await moon.generation(), generation)
            (reopened,) = await moon.rows()
            self.assertEqual(reopened["rowId"], row["rowId"])
            proof = await moon.proof(generation, reopened)
            self.assertEqual(proof["taskId"], receipt["taskId"])
            self.assertEqual(proof["backendEpoch"], receipt["backendEpoch"])
            self.assertEqual(proof["startId"], receipt["startId"])
            self.assertEqual(proof["jobId"], reopened["job_id"])
            self.assertEqual(proof["rowId"], reopened["rowId"])
            self.assert_proof_signature(proof)
            fresh_proof = await moon.proof(generation, reopened, challenge="cd" * 32)
            self.assert_proof_signature(fresh_proof)
            self.assertNotEqual(fresh_proof["signature"], proof["signature"])
            for changes in (
                {"rowId": str(uuid.uuid4())},
                {"jobId": "000002"},
                {"challenge": "a" * 63},
                {"origin": "http://127.0.0.1:17126"},
                {"taskId": "client-supplied-task"},
            ):
                with self.subTest(changes=changes), self.assertRaises(ServerError):
                    await moon.proof(generation, reopened, **changes)

    async def test_replayed_receipt_leaves_original_as_the_only_bound_history(self):
        async with self.instance() as moon:
            generation = await moon.generation()
            receipt = self.receipt(generation)
            await moon.start(receipt)
            await moon.start(receipt)
            (original,) = await moon.rows()
            await moon.complete()
            for retry in (
                receipt,
                self.receipt(generation, taskId="another-task"),
                self.receipt(generation, startId=str(uuid.uuid4())),
            ):
                await moon.start(retry)
                await moon.complete()
            *replacements, bound = await moon.rows()
            self.assertEqual(len(replacements), 3)
            self.assertEqual(bound["rowId"], original["rowId"])
            for replacement in replacements:
                self.assert_unbound(replacement)
            self.assert_proof_signature(await moon.proof(generation, bound))

    async def test_database_error_between_row_and_binding_rolls_back(self):
        for table in ("job_history", "screen_history_bindings"):
            with self.subTest(table=table):
                async with self.instance(self.directory / table) as moon:
                    generation = await moon.generation()
                    receipt = self.receipt(generation)
                    database_path = moon.database.database_path
                    with closing(sqlite3.connect(database_path)) as monitor:
                        monitor.execute(
                            f"CREATE TRIGGER fail_insert BEFORE INSERT ON {table} "
                            "BEGIN SELECT RAISE(ABORT, 'injected write failure'); END"
                        )
                        with self.assertRaises(sqlite3.IntegrityError):
                            await moon.start(receipt)
                        self.assertEqual(await moon.rows(), [])
                        for name in ("job_history", "screen_history_bindings"):
                            (count,) = monitor.execute(
                                f"SELECT count(*) FROM {name}"
                            ).fetchone()
                            self.assertEqual(count, 0)
                        monitor.execute("DROP TRIGGER fail_insert")
                    await moon.complete()
                    await moon.start(receipt)
                    (bound,) = await moon.rows()
                    self.assert_proof_signature(await moon.proof(generation, bound))

    async def test_reused_job_number_cannot_reuse_binding_or_receipt(self):
        async with self.instance() as moon:
            generation = await moon.generation()
            receipt = self.receipt(generation)
            await moon.start(receipt)
            await moon.complete()
            (bound,) = await moon.rows()
            await moon.server.request(
                HISTORY_JOB, RequestType.DELETE, uid=bound["job_id"]
            )
            await moon.start(receipt)
            await moon.complete()
            (replacement,) = await moon.rows()
            self.assertEqual(replacement["job_id"], bound["job_id"])
            self.assert_unbound(replacement)
            with self.assertRaises(ServerError):
                await moon.proof(generation, bound)

    async def test_independent_database_rejects_receipt_with_reused_job_number(self):
        async with self.instance() as old:
            generation = await old.generation()
            receipt = self.receipt(generation)
            await old.start(receipt)
            (bound,) = await old.rows()

        async with self.instance(self.directory / "replacement") as moon:
            self.assertNotEqual(await moon.generation(), generation)
            await moon.start(receipt)
            (replacement,) = await moon.rows()
            self.assertEqual(replacement["job_id"], bound["job_id"])
            self.assert_unbound(replacement)
            with self.assertRaises(ServerError):
                await moon.proof(generation, bound)

    async def test_replacing_database_file_invalidates_copied_binding(self):
        backup = self.directory / "backup.sqlite"
        async with self.instance() as moon:
            generation = await moon.generation()
            await moon.start(self.receipt(generation))
            await moon.complete()
            (bound,) = await moon.rows()
            path = moon.database.database_path
            await moon.database.backup_database(backup)

        # Keep the old SQLite file alive while replacing its original path so the
        # filesystem cannot recycle its file identity for the replacement.
        path.rename(path.with_suffix(".original"))
        shutil.copyfile(backup, path)
        async with self.instance() as moon:
            self.assertNotEqual(await moon.generation(), generation)
            (copied,) = await moon.rows()
            self.assertEqual(copied["job_id"], bound["job_id"])
            self.assert_unbound(copied)
            with self.assertRaises(ServerError):
                await moon.proof(generation, bound)

    async def test_deleted_database_file_cannot_reuse_identity_from_backup(self):
        backup = self.directory / "backup.sqlite"
        async with self.instance() as moon:
            generation = await moon.generation()
            await moon.start(self.receipt(generation))
            await moon.complete()
            (bound,) = await moon.rows()
            path = moon.database.database_path
            pin = moon.database.db_provider.history_generation.pin_path
            self.assertTrue(pin.samefile(path))
            await moon.database.backup_database(backup)

        identity = pin.stat().st_ino
        path.unlink()
        self.assertFalse(path.exists())
        self.assertEqual(pin.stat().st_ino, identity)
        shutil.copyfile(backup, path)
        self.assertFalse(pin.samefile(path))

        async with self.instance() as moon:
            self.assertNotEqual(await moon.generation(), generation)
            self.assertTrue(pin.samefile(path))
            (copied,) = await moon.rows()
            self.assertEqual(copied["job_id"], bound["job_id"])
            self.assert_unbound(copied)
            with self.assertRaises(ServerError):
                await moon.proof(generation, bound)

    async def test_first_enable_rejects_provider_connection_to_replaced_database(self):
        source = DictSourceWrapper()
        source.read_dict({"server": {}})
        server = OfflineServer(self.directory)
        config = ConfigHelper(server, source, "server", {})
        old_path = self.directory / "old.sqlite"
        replacement = self.directory / "replacement.sqlite"
        connect = sqlite3.connect
        with closing(connect(replacement)) as conn, conn:
            conn.execute("CREATE TABLE replacement_marker (value TEXT)")

        def connect_before_path_swap(path, *args, **kwargs):
            # Model replacement after sqlite3.connect opens its file but before
            # the provider can observe the main pathname. The old connection
            # uses a retained pathname so SQLite can still commit to its inode.
            old_conn = connect(old_path, *args, **kwargs)
            try:
                os.link(old_path, path)
                replacement.replace(path)
            except OSError:
                old_conn.close()
                raise
            return old_conn

        with patch.object(sqlite3, "connect", connect_before_path_swap):
            database = MoonrakerDatabase(config)
        try:
            self.assertFalse(database.database_path.samefile(old_path))
            database.enable_history_generation()
            with self.assertRaises(ServerError) as unavailable:
                await database.queue_sql_callback(database.require_history_generation)
            self.assertEqual(unavailable.exception.status_code, 503)
            marker_sql = (
                "SELECT name FROM sqlite_master "
                "WHERE name = 'anyraid_history_database_generation'"
            )
            self.assertIsNotNone(database.db_provider.sync_conn.execute(
                marker_sql
            ).fetchone())
            with closing(connect(database.database_path)) as current:
                self.assertIsNone(current.execute(marker_sql).fetchone())
        finally:
            await database.close()
            database.db_provider.sync_conn.close()

    async def test_missing_or_replaced_pin_disables_association_after_reopen(self):
        for case in ("missing-pin", "replaced-pin"):
            with self.subTest(case=case):
                directory = self.directory / case
                async with self.instance(directory) as moon:
                    generation = await moon.generation()
                    await moon.start(self.receipt(generation))
                    await moon.complete()
                    (bound,) = await moon.rows()
                    self.assert_proof_signature(await moon.proof(generation, bound))
                    path = moon.database.database_path
                    pin = moon.database.db_provider.history_generation.pin_path

                pin.unlink()
                if case == "replaced-pin":
                    shutil.copyfile(path, pin)
                    self.assertFalse(pin.samefile(path))

                async with self.instance(directory) as moon:
                    with self.assertRaises(ServerError) as describe_error:
                        await moon.generation()
                    self.assertEqual(describe_error.exception.status_code, 503)
                    with self.assertRaises(ServerError) as proof_error:
                        await moon.proof(generation, bound)
                    self.assertEqual(proof_error.exception.status_code, 503)
                    (original,) = await moon.rows()
                    self.assertEqual(original["job_id"], bound["job_id"])
                    self.assert_unbound(original)
                    await moon.start()
                    await moon.complete()
                    ordinary, original = await moon.rows()
                    self.assert_unbound(ordinary)
                    self.assert_unbound(original)

                async with self.instance(directory) as moon:
                    with self.assertRaises(ServerError) as reopened_error:
                        await moon.proof(generation, bound)
                    self.assertEqual(reopened_error.exception.status_code, 503)

    async def test_restored_saved_rows_never_offer_old_binding(self):
        backup = self.directory / "backup.sqlite"
        async with self.instance() as moon:
            generation = await moon.generation()
            receipt = self.receipt(generation)
            await moon.start(receipt)
            await moon.complete()
            (bound,) = await moon.rows()
            await moon.database.backup_database(backup)
            await moon.database.restore_database(backup)
            with self.assertRaises(ServerError):
                await moon.proof(generation, bound)

        async with self.instance() as moon:
            new_generation = await moon.generation()
            self.assertNotEqual(new_generation, generation)
            (restored,) = await moon.rows()
            self.assertEqual(restored["job_id"], bound["job_id"])
            self.assertEqual(restored["status"], "completed")
            self.assert_unbound(restored)
            with self.assertRaises(ServerError):
                await moon.proof(generation, bound)

            new_receipt = self.receipt(
                new_generation, taskId="task-after-restore", startId=str(uuid.uuid4())
            )
            await moon.start(new_receipt)
            await moon.complete()
            new_job, old_job = await moon.rows()
            self.assertEqual(new_job["databaseGeneration"], new_generation)
            self.assertNotEqual(new_job["rowId"], bound["rowId"])
            self.assert_unbound(old_job)
            proof = await moon.proof(new_generation, new_job)
            self.assertEqual(proof["taskId"], new_receipt["taskId"])
            self.assertEqual(proof["startId"], new_receipt["startId"])
            self.assert_proof_signature(proof)

    async def test_interrupted_restore_copy_cannot_revive_revoked_generation(self):
        backup = self.directory / "before-job.sqlite"
        async with self.instance() as moon:
            generation = await moon.generation()
            await moon.database.backup_database(backup)
            await moon.start(self.receipt(generation))
            await moon.complete()
            (bound,) = await moon.rows()
            self.assert_proof_signature(await moon.proof(generation, bound))
            connect = sqlite3.connect

            class InterruptedRestoreSource(sqlite3.Connection):
                def backup(self, target, **kwargs):
                    raise sqlite3.OperationalError("injected restore copy failure")

            def connect_for_restore(path, *args, **kwargs):
                if path == str(backup):
                    kwargs["factory"] = InterruptedRestoreSource
                return connect(path, *args, **kwargs)

            with patch.object(sqlite3, "connect", connect_for_restore):
                with self.assertRaisesRegex(sqlite3.OperationalError, "restore copy"):
                    await moon.database.restore_database(backup)
            with self.assertRaises(ServerError):
                await moon.proof(generation, bound)

        async with self.instance() as moon:
            new_generation = await moon.generation()
            self.assertNotEqual(new_generation, generation)
            # The backup predated this row, so its presence proves that the old
            # SQLite contents survived the interruption at the copy boundary.
            (original,) = await moon.rows()
            self.assertEqual(original["job_id"], bound["job_id"])
            self.assertEqual(original["status"], "completed")
            self.assert_unbound(original)
            with self.assertRaises(ServerError):
                await moon.proof(generation, bound)
            with self.assertRaises(ServerError):
                await moon.proof(new_generation, bound)


if __name__ == "__main__":
    unittest.main()
