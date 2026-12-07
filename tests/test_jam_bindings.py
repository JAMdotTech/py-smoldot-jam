"""Offline native binding ownership and protocol-boundary checks."""

import base64
import gzip
import hashlib
from importlib.metadata import metadata, version
import json
from pathlib import Path
from queue import Queue
import threading
import unittest

from smoldot_jam import JamSmoldotClient


SPEC = Path(__file__).parent / "fixtures/gp081-dev-spec.json.gz"
EXPECTED_GENESIS = bytes.fromhex("ad0137b66da6dd0b13f7a1468fc28dfc4bba96eca9c8aa468752f81f325cb6ce")
EXPECTED_GENESIS_ROOT = bytes.fromhex("95fafd3f643868856b70a3c5c3c7a77a0e10263e2782bfb429461dd575d01ae2")


def specification():
    with gzip.open(SPEC, "rt", encoding="utf-8") as spec:
        value = json.load(spec)
    # This valid, public P-256 identity is a deterministic upstream TLS vector.
    # Port 9 has no node; these checks need no live chain or external peer.
    value["bootnodes_p256"] = [
        "vpd4xdkksbst3rws2vjgmol2bkibjlnenafxetaoak5k44kqskwfa@127.0.0.1:9"
    ]
    return json.dumps(value), EXPECTED_GENESIS


class JamBindingTests(unittest.TestCase):
    def test_installed_wheel_advertises_the_engine_protocol(self):
        self.assertEqual(version("smoldot-jam"), "0.1.2")
        python_range = metadata("smoldot-jam")["Requires-Python"]
        self.assertEqual({bound.strip() for bound in python_range.split(",")}, {">=3.12", "<3.16"})
        self.assertEqual(JamSmoldotClient.PROTOCOL_VERSION, "0.8.1")
        with gzip.open(SPEC, "rb") as spec:
            self.assertEqual(hashlib.sha256(spec.read()).hexdigest(),
                             "70c62c9a9ab40977ad08a47a1da79341b3fb735e3ec5772f8c2915053ace276e")

    def test_limits_and_callback_are_validated_before_startup(self):
        with self.assertRaises(TypeError):
            JamSmoldotClient(None)
        for option in ("max_pending_requests", "queue_size", "max_size"):
            with self.subTest(option=option):
                with self.assertRaises(ValueError):
                    JamSmoldotClient(lambda _: None, **{option: 0})

    def test_mismatched_genesis_cannot_add_a_chain(self):
        spec, expected = specification()
        client = JamSmoldotClient(lambda _: None)
        try:
            with self.assertRaisesRegex(ValueError, "expected genesis"):
                client.add_chain(spec, bytes([expected[0] ^ 1]) + expected[1:])
            with self.assertRaisesRegex(ValueError, "32 bytes"):
                client.add_chain(spec, b"short")
            with self.assertRaisesRegex(ValueError, "invalid JAM"):
                client.add_chain("{}", expected)
            partial = json.loads(spec)
            chapter_one = next(key for key in partial["genesis_state"]
                if bytes.fromhex(key.removeprefix("0x")) == b"\x01" + bytes(30))
            del partial["genesis_state"][chapter_one]
            with self.assertRaisesRegex(RuntimeError, "MissingTrustedStateRoot"):
                client.add_chain(json.dumps(partial), expected)
        finally:
            client.close()
        self.assertTrue(client.closed)
        self.assertIsNone(client.error)

    def test_owned_chain_can_respond_remove_and_close(self):
        spec, expected = specification()
        received = []
        ready = threading.Event()

        def callback(message):
            received.append(json.loads(message))
            ready.set()

        client = JamSmoldotClient(callback)
        try:
            chain = client.add_chain(spec, expected)
            with self.assertRaisesRegex(RuntimeError, "one JAM chain"):
                client.add_chain(spec, expected)
            with self.assertRaisesRegex(ValueError, "provisional"):
                client.json_rpc_request(chain, json.dumps({"jsonrpc": "2.0", "id": 1,
                    "method": "jam_verificationContext", "params": ["AA==", True]}))
            client.json_rpc_request(chain, json.dumps({"jsonrpc": "2.0", "id": 0,
                "method": "rpc_methods", "params": []}))
            self.assertTrue(ready.wait(10), "native RPC did not answer")
            self.assertEqual(received[0]["id"], 0)
            self.assertIn("result", received[0])
            self.assertEqual(client.pending_requests, 0)
            ready.clear()
            received.clear()
            client.json_rpc_request(chain, json.dumps({"jsonrpc": "2.0", "id": 1,
                "method": "jam_parameters", "params": []}))
            self.assertTrue(ready.wait(5), "native parameter query deadlocked")
            self.assertEqual(received[0]["id"], 1)
            parameters = received[0]["result"]["V1"]
            self.assertEqual(parameters["core_count"], 2)
            self.assertEqual(parameters["val_count"], 6)
            self.assertEqual(parameters["max_accumulate_gas"], 10_000_000)
            self.assertEqual(parameters["max_refine_gas"], 1_000_000_000)
            self.assertEqual(parameters["max_authorizer_code_size"], 196_608)
            client.remove_chain(chain)
            with self.assertRaises(KeyError):
                client.json_rpc_request(chain, '{"jsonrpc":"2.0","id":2,"method":"rpc_methods"}')
            with self.assertRaises(KeyError):
                client.remove_chain(chain)
            replacement = client.add_chain(spec, expected)
            self.assertGreater(replacement, chain)
        finally:
            client.close()
        client.close()
        self.assertTrue(client.closed)
        with self.assertRaisesRegex(RuntimeError, "closed"):
            client.add_chain(spec, expected)

    def test_peer_announcement_queries_use_the_native_rpc(self):
        spec, expected = specification()
        received = []
        ready = threading.Event()

        def callback(message):
            received.append(json.loads(message))
            ready.set()

        client = JamSmoldotClient(callback)
        try:
            chain = client.add_chain(spec, expected)

            def request(request_id, method, params):
                ready.clear()
                client.json_rpc_request(chain, json.dumps({"jsonrpc": "2.0", "id": request_id,
                    "method": method, "params": params}))
                self.assertTrue(ready.wait(5), f"{method} did not answer")
                response = received.pop()
                self.assertEqual(response["id"], request_id)
                return response

            blocks = "jam_peerAnnouncedBlocks"
            snapshot = request(0, blocks, [64])
            self.assertEqual(snapshot.get("result"), [], snapshot)
            self.assertEqual(request(1, blocks, [0])["error"]["code"], -32602)
            self.assertEqual(request(2, blocks, [65])["error"]["code"], -32602)

            history = "jam_peerAnnouncedHistory"
            genesis = base64.b64encode(expected).decode()
            self.assertEqual(request(3, history, [genesis, 64])["error"]["code"], -32044)
            self.assertEqual(request(4, history, [genesis.rstrip("="), 1])["error"]["code"], -32602)
            self.assertEqual(request(5, history, [genesis, 65])["error"]["code"], -32602)
            self.assertEqual(client.pending_requests, 0)
        finally:
            client.close()

    def test_cancel_releases_a_full_native_queue_and_allows_id_reuse(self):
        spec, expected = specification()
        received = []
        ready = threading.Event()

        def callback(message):
            received.append(json.loads(message))
            ready.set()

        client = JamSmoldotClient(callback, max_pending_requests=1)
        try:
            chain = client.add_chain(spec, expected)
            block = base64.b64encode(expected).decode()
            client.json_rpc_request(chain, json.dumps({"jsonrpc": "2.0", "id": 0,
                "method": "jam_verificationContext", "params": [block, False]}))
            self.assertTrue(ready.wait(5))
            context = received[0]["result"]
            self.assertEqual(context["level"], "trusted_anchor")
            self.assertEqual(base64.b64decode(context["state_root"]), EXPECTED_GENESIS_ROOT)
            key = base64.b64encode(b"k" * 31).decode()
            for request_id in (1, "1") * 8:
                ready.clear()
                received.clear()
                client.json_rpc_request(chain, json.dumps({"jsonrpc": "2.0", "id": request_id,
                    "method": "jam_stateValue", "params": [block, context["state_root"], key, False]}))
                client.cancel_request(chain, request_id)
                self.assertTrue(ready.wait(5), "native cancellation did not acknowledge termination")
                self.assertEqual(received[0]["id"], request_id)
                self.assertEqual(received[0]["error"]["code"], -32800)
                self.assertEqual(client.pending_requests, 0)

                ready.clear()
                received.clear()
                client.json_rpc_request(chain, json.dumps({"jsonrpc": "2.0", "id": request_id,
                    "method": "jam_parameters", "params": []}))
                self.assertTrue(ready.wait(5), "replacement request blocked after cancellation")
                self.assertEqual(received[0]["id"], request_id)
                self.assertIn("V1", received[0]["result"])
        finally:
            client.close()

    def test_callback_failure_stops_the_owned_runtime(self):
        spec, expected = specification()
        reached = threading.Event()

        def callback(_):
            reached.set()
            raise RuntimeError("consumer failed")

        client = JamSmoldotClient(callback)
        chain = client.add_chain(spec, expected)
        client.json_rpc_request(chain, '{"jsonrpc":"2.0","id":0,"method":"rpc_methods"}')
        self.assertTrue(reached.wait(10))
        with self.assertRaisesRegex(RuntimeError, "callback failed"):
            client.close()
        self.assertTrue(client.closed)

    def test_binary_submission_owns_its_id_until_queued_cancellation_settles(self):
        spec, expected = specification()
        held = threading.Event()
        release = threading.Event()
        replies = Queue()

        def callback(message):
            reply = json.loads(message)
            if reply.get("id") == "hold":
                held.set()
                if not release.wait(5):
                    raise TimeoutError("test failed to release native owner")
            else:
                replies.put(reply)

        client = JamSmoldotClient(callback)
        try:
            chain = client.add_chain(spec, expected)
            client.json_rpc_request(chain, '{"jsonrpc":"2.0","id":"hold","method":"rpc_methods"}')
            self.assertTrue(held.wait(5))
            # Together the two frames exceed the local JSON-RPC frontend cap.
            package = bytes(70 * 1024)
            extrinsics = bytes(128 * 1024)
            client.submit_work_package(chain, 0, 0, package, extrinsics, 10_000)
            read = '{"jsonrpc":"2.0","id":0,"method":"rpc_methods"}'
            with self.assertRaisesRegex(ValueError, "already owned"):
                client.json_rpc_request(chain, read)
            with self.assertRaisesRegex(BufferError, "submission capacity"):
                client.submit_work_package(chain, "0", 0, package, extrinsics, 10_000)

            client.cancel_request(chain, 0)
            with self.assertRaisesRegex(ValueError, "already owned"):
                client.json_rpc_request(chain, read)
            release.set()
            cancelled = replies.get(timeout=5)
            self.assertEqual(cancelled["id"], 0)
            self.assertEqual(cancelled["error"]["code"], -32800)
            self.assertIs(cancelled["error"]["data"]["sent"], False)
            client.json_rpc_request(chain, read)
            response = replies.get(timeout=5)
            self.assertEqual(response["id"], 0)
            self.assertIn("result", response)

            client.submit_work_package(chain, "invalid-core", 2, package, extrinsics, 10_000)
            invalid = replies.get(timeout=5)
            self.assertEqual(invalid["id"], "invalid-core")
            self.assertEqual(invalid["error"]["code"], -32602)
            self.assertIs(invalid["error"]["data"]["sent"], False)
        finally:
            release.set()
            client.close()


if __name__ == "__main__":
    unittest.main()
