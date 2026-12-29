# MeshForge fork tests (BIC-4): what the 1.3.9 -> 1.6.2 merge could silently lose.
# Runs as its own process (Reticulum is a singleton), random instance name.
import inspect
import os
import re
import secrets
import shutil
import signal
import tempfile
import time
import types
import unittest
from unittest import mock

import RNS


class StampPolicyTest(unittest.TestCase):
    """Stamps are SENT (stock 1.6.2 hears us), not REQUIRED (we hear old nodes)."""

    def test_defaults(self):
        T = RNS.Transport
        self.assertTrue(T.STAMPS_ENABLED and T.STAMP_DESTINATIONS and T.STAMP_PRS
                        and T.STAMP_LRS and T.ALWAYS_STAMP_LRS)
        self.assertFalse(T.STAMPS_ENFORCED)
        self.assertFalse(T.LR_STAMPS_ENFORCED)


class RpcClientTest(unittest.TestCase):
    def client(self):
        r = object.__new__(RNS.Reticulum)
        r.is_connected_to_shared_instance = True
        return r

    def test_a_failed_rpc_raises_and_never_reads_as_empty(self):
        r = self.client()
        wedged = mock.Mock()
        wedged.poll.return_value = False
        r.get_rpc_client = lambda: wedged
        for call in (r.get_interface_stats, r.get_path_table, r.get_rate_table):
            with self.subTest(call=call.__name__), self.assertRaises(TimeoutError):
                call()
        wedged.recv_bytes.assert_not_called()

    def test_every_client_receive_is_bounded(self):
        src = inspect.getsource(RNS.Reticulum)
        opens = len(re.findall(r"= self\.get_rpc_client\(\)", src))
        self.assertGreaterEqual(opens, 30)
        self.assertEqual(len(re.findall(r"self\._rpc_recv\(", src)), opens)
        # the only raw receive on a client connection is inside _rpc_recv
        self.assertEqual(src.count("rpc_connection.recv_bytes()"), 1)


class LiveInstanceTest(unittest.TestCase):
    """A real shared instance: a forked child must not kill the parent's RPC."""

    @classmethod
    def setUpClass(cls):
        cls.name = "mftest" + secrets.token_hex(4)
        cls.dir = tempfile.mkdtemp(prefix="mf-162-")
        with open(os.path.join(cls.dir, "config"), "w") as f:
            f.write(f"[reticulum]\n  share_instance = Yes\n  instance_name = {cls.name}\n"
                    "  enable_transport = Yes\n[logging]\n  loglevel = 1\n[interfaces]\n")
        cls.r = RNS.Reticulum(configdir=cls.dir)
        assert cls.r.is_shared_instance

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, True)

    def rpc_answers(self):
        c = self.r.get_rpc_client()
        c.send_bytes(RNS.vendor.umsgpack.packb({"get": "link_count"}))
        return self.r._rpc_recv(c)

    def fork_and_term(self):
        pid = os.fork()
        if pid == 0:                       # a stamp worker inherits the handler
            while True: time.sleep(0.05)
        time.sleep(0.3)
        os.kill(pid, signal.SIGTERM)
        end = time.time() + 8
        while time.time() < end:
            if os.waitpid(pid, os.WNOHANG)[0] == pid: return True
            time.sleep(0.05)
        os.kill(pid, signal.SIGKILL); os.waitpid(pid, 0)
        return False

    def test_a_terminated_child_leaves_the_parent_listener_alive(self):
        self.assertEqual(self.rpc_answers(), 0)
        self.assertTrue(self.fork_and_term(), "child ignored SIGTERM")
        self.assertEqual(self.rpc_answers(), 0)

    def test_a_child_forked_mid_shutdown_still_dies(self):
        with mock.patch.object(RNS.Reticulum, "_Reticulum__shutdown_started", True):
            self.assertTrue(self.fork_and_term(), "child inherited the flag and ignored SIGTERM")

    def test_exit_saves_every_table_even_when_a_persist_is_wedged(self):
        T = RNS.Transport
        saved = []
        names = ("save_packet_hashlist", "save_path_table", "save_tunnel_table", "save_announce_rate_table")
        ps = [mock.patch.object(T, n, side_effect=lambda *a, _n=n, **k: saved.append(_n)) for n in names]
        ps += [mock.patch.object(T, "EXIT_PERSIST_LOCK_TIMEOUT", 0.2),
               mock.patch.object(T, "void_queues"), mock.patch.object(T, "_should_run", True)]
        for p in ps: p.start(); self.addCleanup(p.stop)
        with T.persist_lock:
            T.exit_handler()
        self.assertEqual(sorted(saved), sorted(names))
        self.assertEqual(inspect.getsource(T).count("def exit_handler"), 1)


if __name__ == "__main__":
    unittest.main()
