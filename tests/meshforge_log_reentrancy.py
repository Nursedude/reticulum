# MeshForge fork test (mf.4, Issue #68-class): the rnsd-SIGTERM hang.
#
# Two coupled defects, both reproduced from a real captured stack on moc1
# (2026-05-31 23:09): a logfile-write failure self-deadlocked RNS.log() on a
# non-reentrant logging_lock (Part A), and the SIGTERM/SIGINT handlers ran
# detach_interfaces() — which joins a worker that calls RNS.log() — directly in
# signal context, deadlocking against that held lock (Part B).
#
# 1.6.2: upstream itself made logging_lock an RLock, which cures Part A, so the
# fork no longer patches log(). The tests stay: they pin deadlock-freedom.
import threading
import time
import unittest
from unittest import mock

import RNS
from RNS.Reticulum import Reticulum


class MeshForgeLogReentrancyTest(unittest.TestCase):
    # ---- Part A: log() must not self-deadlock on a write failure -----------
    def test_log_does_not_deadlock_on_logfile_write_failure(self):
        saved = (RNS.loglevel, RNS.logdest, RNS.logfile,
                 RNS._always_override_destination)
        try:
            RNS.loglevel = RNS.LOG_DEBUG
            RNS.logdest = RNS.LOG_FILE
            RNS.logfile = "/nonexistent_dir_mf4_reentrancy/rns.log"
            done = {}

            def call():
                RNS.log("trigger-mf4-defect-a", RNS.LOG_CRITICAL)
                done["ok"] = True

            th = threading.Thread(target=call, daemon=True)
            th.start()
            th.join(timeout=5)
            self.assertFalse(
                th.is_alive(),
                "log() deadlocked on a logfile-write failure (Part A regressed)",
            )
            self.assertTrue(done.get("ok"))
        finally:
            (RNS.loglevel, RNS.logdest, RNS.logfile,
             RNS._always_override_destination) = saved

    def test_log_does_not_deadlock_when_callback_re_logs(self):
        # 1.3.8 re-port coverage: a LOG_CALLBACK handler that calls RNS.log()
        # synchronously must NOT self-deadlock the plain (non-reentrant) Lock.
        # The original mf.4 RLock covered this reentry; the plain-Lock re-port
        # must preserve it structurally (dispatch the callback OUTSIDE the lock).
        saved = (RNS.loglevel, RNS.logdest, RNS.logfile,
                 RNS.logcall, RNS._always_override_destination)
        try:
            RNS.loglevel = RNS.LOG_DEBUG
            RNS.logdest = RNS.LOG_CALLBACK
            RNS._always_override_destination = False
            seen = []

            def handler(logstring):
                # A handler that re-enters log() while it runs.
                if len(seen) < 1:
                    seen.append(logstring)
                    RNS.log("reentrant-from-callback", RNS.LOG_DEBUG)

            RNS.logcall = handler
            done = {}

            def call():
                RNS.log("trigger-callback-reentry", RNS.LOG_CRITICAL)
                done["ok"] = True

            th = threading.Thread(target=call, daemon=True)
            th.start()
            th.join(timeout=5)
            self.assertFalse(
                th.is_alive(),
                "log() deadlocked when a LOG_CALLBACK handler re-logged",
            )
            self.assertTrue(done.get("ok"))
            self.assertEqual(len(seen), 1)
        finally:
            (RNS.loglevel, RNS.logdest, RNS.logfile,
             RNS.logcall, RNS._always_override_destination) = saved

    # ---- Part B: signal handlers must defer teardown off signal context ----
    def _reset_shutdown_guard(self):
        setattr(Reticulum, "_Reticulum__shutdown_started", False)

    def test_sigterm_handler_defers_and_returns_promptly(self):
        self._reset_shutdown_guard()
        detached = threading.Event()
        exited = threading.Event()

        def fake_detach():
            detached.set()

        def fake_exit(code=0):
            exited.set()

        with mock.patch.object(RNS.Transport, "detach_interfaces",
                               side_effect=fake_detach), \
                mock.patch.object(RNS, "exit", side_effect=fake_exit):
            t0 = time.time()
            Reticulum.sigterm_handler(15, None)   # must NOT block on teardown
            elapsed = time.time() - t0
            self.assertLess(
                elapsed, 0.5,
                "sigterm_handler blocked in signal context (Part B regressed)",
            )
            # Teardown still runs — just on its own thread.
            self.assertTrue(exited.wait(timeout=5))
            self.assertTrue(detached.is_set())

    def test_sigint_handler_also_defers(self):
        self._reset_shutdown_guard()
        exited = threading.Event()
        with mock.patch.object(RNS.Transport, "detach_interfaces"), \
                mock.patch.object(RNS, "exit", side_effect=lambda code=0: exited.set()):
            Reticulum.sigint_handler(2, None)
            self.assertTrue(exited.wait(timeout=5))

    def test_repeated_signals_spawn_one_shutdown(self):
        self._reset_shutdown_guard()
        calls = []
        with mock.patch.object(RNS.Transport, "detach_interfaces",
                               side_effect=lambda: calls.append(1)), \
                mock.patch.object(RNS, "exit", side_effect=lambda code=0: None):
            Reticulum.sigterm_handler(15, None)
            Reticulum.sigterm_handler(15, None)   # duplicate must be a no-op
            time.sleep(1)
            self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
