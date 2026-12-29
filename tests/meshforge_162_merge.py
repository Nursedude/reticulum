# MeshForge fork tests (BIC-4): what the 1.3.9 -> 1.6.2 merge could silently lose.
# Runs as its own process (Reticulum is a singleton), random instance name.
import inspect
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

import RNS


def gone(pid, secs=8):
    end = time.time() + secs
    while time.time() < end:
        try:
            if os.waitpid(pid, os.WNOHANG)[0] == pid: return True
        except ChildProcessError:
            try: os.kill(pid, 0)
            except ProcessLookupError: return True
        time.sleep(0.05)
    os.kill(pid, signal.SIGKILL)
    return False


def state(pid):
    try:
        with open(f"/proc/{pid}/stat") as f: return f.read().rsplit(")", 1)[1].split()[0]
    except (FileNotFoundError, ProcessLookupError): return None


HOST = """
import sys, time, RNS
r = RNS.Reticulum(configdir=sys.argv[1])
d = RNS.Destination(RNS.Identity(), RNS.Destination.IN, RNS.Destination.SINGLE, "mf", "t")
d.announce()
while True: time.sleep(0.1)
"""


class StampWorkerLifeTest(unittest.TestCase):
    """The REAL workers of a real host (forked from the stamper thread, where
    Python signal handlers never run) die with it and free both @rns names."""

    def kill_host(self, sig):
        name = "mftest" + secrets.token_hex(4)
        d = tempfile.mkdtemp(prefix="mf-162w-"); self.addCleanup(shutil.rmtree, d, True)
        with open(os.path.join(d, "config"), "w") as f:
            f.write(f"[reticulum]\n  share_instance = Yes\n  instance_name = {name}\n  enable_transport = Yes\n"
                    "[stamps]\n  destination_value = 60\n[logging]\n  loglevel = 1\n[interfaces]\n")
        p = subprocess.Popen([sys.executable, "-", d], stdin=subprocess.PIPE, start_new_session=True)

        def reap():     # value 60 never finishes: a failed assert must not leave it burning
            try: os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError: pass
            p.wait(10)
        self.addCleanup(reap)
        p.stdin.write(HOST.encode()); p.stdin.close()

        def workers():
            with open(f"/proc/{p.pid}/task/{p.pid}/children") as f: main = f.read().split()
            for t in os.listdir(f"/proc/{p.pid}/task"):
                with open(f"/proc/{p.pid}/task/{t}/children") as f: main += f.read().split()
            return sorted({int(x) for x in main})
        end = time.time() + 60
        while time.time() < end and len(workers()) < os.cpu_count(): time.sleep(0.1)
        kids = workers()
        self.assertGreaterEqual(len(kids), os.cpu_count(), "no stamp workers: this test proves nothing")
        if sig == signal.SIGTERM:           # default signals: one worker dies on its own
            os.kill(kids[0], signal.SIGTERM)
            end = time.time() + 5
            while time.time() < end and state(kids[0]) not in ("Z", None): time.sleep(0.05)
            self.assertIn(state(kids[0]), ("Z", None), "a worker ignored SIGTERM")
        os.kill(p.pid, sig)                 # the host only, not the group
        p.wait(10)
        self.assertEqual([k for k in kids if not gone(k, 3)], [], "workers outlived the host")
        with open("/proc/net/unix") as f:
            self.assertEqual([l for l in f if "@rns/" + name in l and l.split()[5] == "01"], [])

    def test_sigterm(self): self.kill_host(signal.SIGTERM)

    def test_host_killed(self): self.kill_host(signal.SIGKILL)

    def test_all_workers_dead_is_an_error_not_a_hang(self):
        import multiprocessing
        from RNS import Stamps
        import threading
        got = []

        def call():
            try: Stamps._await_worker_result(multiprocessing.Queue(1), [mock.Mock(is_alive=lambda: False)])
            except RuntimeError as e: got.append(e)
        t = threading.Thread(target=call, daemon=True); t.start(); t.join(5)
        self.assertTrue(got, "waited forever for dead workers")


class StampQueueTest(unittest.TestCase):
    def test_a_slow_announce_stamp_does_not_hold_path_requests(self):
        import threading
        T = RNS.Transport
        hold, sent = threading.Event(), threading.Event()
        self.addCleanup(hold.set)
        dest = mock.Mock(hash=b"d" * 16, stamp=None)
        dest._announce.side_effect = lambda **k: hold.wait(10)
        with mock.patch.object(T, "stamp_path_request", side_effect=lambda *a, **k: sent.set()):
            T.enqueue_stamped_announce(dest)
            T.enqueue_stamped_announce(dest, path_response=True)    # no stamp yet
            time.sleep(0.3)
            T.enqueue_stamped_pr(b"p" * 16)
            self.assertTrue(sent.wait(3), "path request waited behind an announce stamp")
            for i in range(60): T.enqueue_stamped_announce(dest, path_response=True, tag=bytes([i]))
            other = mock.Mock(hash=b"o" * 16, stamp=None)
            T.enqueue_stamped_announce(other)
            hold.set()
            end = time.time() + 5
            while time.time() < end and not other._announce.called: time.sleep(0.05)
            self.assertTrue(other._announce.called, "path responses crowded out another first announce")


class LogFallbackTest(unittest.TestCase):
    def test_a_message_that_cannot_be_written_is_printed(self):
        import contextlib, io
        out = io.StringIO()
        with mock.patch.multiple(RNS, loglevel=3, logdest=RNS.LOG_FILE, logfile="/nonexistent-mf/x",
                                 _always_override_destination=False), contextlib.redirect_stdout(out):
            RNS.log("the first message", RNS.LOG_ERROR)
        self.assertIn("the first message", out.getvalue())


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

    def test_a_forked_child_leaves_the_parent_listener_alive(self):
        # forked from the MAIN thread the inherited handler runs: pid guard
        self.assertEqual(self.rpc_answers(), 0)
        pid = os.fork()
        if pid == 0:
            while True: time.sleep(0.05)
        time.sleep(0.3); os.kill(pid, signal.SIGTERM)
        self.assertTrue(gone(pid), "child ignored SIGTERM")
        self.assertEqual(self.rpc_answers(), 0)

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
