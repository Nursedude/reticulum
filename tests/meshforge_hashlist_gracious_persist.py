# MeshForge fork test (REL-1 SD-card writes): a shared-instance CLIENT
# disconnecting triggers the "gracious" persist (LocalInterface.teardown ->
# Reticulum._should_persist_data, at most every GRACIOUS_PERSIST_INTERVAL =
# 5 min). Upstream that rewrote the WHOLE packet_hashlist (up to ~17 MB at
# 500k hashes) every time: measured 2026-12-13 on a busy transport node as
# 15.8 MB x 2 per 10 min = ~4.35 GB/day of SD writes, ~1/3 of the card's total.
#
# Fork rule: the gracious path still persists the path + tunnel tables and
# identities every time, but the packet hashlist at most once per
# GRACIOUS_HASHLIST_PERSIST_INTERVAL (1 h), stamped only when a save really
# happened. The 12 h periodic persist and shutdown (Transport.exit_handler)
# always write it; shutdown waits (bounded) for an in-flight persist instead
# of returning early. Local state only: no wire-format change.
#
# Builds the Reticulum object WITHOUT __init__ (no sockets, no config, no
# singleton) and stubs every save, so nothing touches disk or a live rnsd.
import threading
import time
import types
import unittest
from unittest import mock

import RNS


class MeshForgeHashlistGraciousPersistTest(unittest.TestCase):
    def setUp(self):
        self.saved = []
        self.hashlist_result = True     # what a real save returns on success
        stubs = {
            (RNS.Transport, "save_path_table"): "path_table",
            (RNS.Transport, "save_tunnel_table"): "tunnel_table",
            (RNS.Identity, "persist_data"): "identity",
        }
        for (owner, attr), tag in stubs.items():
            p = mock.patch.object(owner, attr,
                                  side_effect=lambda *a, _t=tag, **k: self.saved.append(_t))
            p.start()
            self.addCleanup(p.stop)

        def hashlist(*a, **k):
            self.saved.append("hashlist")
            return self.hashlist_result
        p = mock.patch.object(RNS.Transport, "save_packet_hashlist", side_effect=hashlist)
        p.start()
        self.addCleanup(p.stop)

        self.r = object.__new__(RNS.Reticulum)
        self.now = time.time()
        self.r.last_data_persist = 0            # gracious gate open
        self.r.last_hashlist_persist = self.now # hashlist saved just now

    def gracious(self):
        self.r.last_data_persist = 0
        self.r._should_persist_data(background=False)

    def test_constant_is_one_hour(self):
        self.assertEqual(RNS.Reticulum.GRACIOUS_HASHLIST_PERSIST_INTERVAL, 60 * 60)
        self.assertGreater(RNS.Reticulum.GRACIOUS_HASHLIST_PERSIST_INTERVAL,
                           RNS.Reticulum.GRACIOUS_PERSIST_INTERVAL)

    def test_gracious_persist_skips_a_recent_hashlist(self):
        self.gracious()
        self.assertIn("path_table", self.saved)
        self.assertIn("tunnel_table", self.saved)
        self.assertIn("identity", self.saved)
        self.assertNotIn("hashlist", self.saved)

    def test_a_30_minute_old_hashlist_is_still_skipped(self):
        # pins the 1 h interval IN USE, not just the constant (r1 #4)
        self.r.last_hashlist_persist = self.now - 30 * 60
        self.gracious()
        self.assertNotIn("hashlist", self.saved)

    def test_a_skipped_persist_leaves_the_stamp_alone(self):
        # r1 #2: an unconditional stamp would push the hashlist out forever
        # on a node whose clients disconnect more often than hourly.
        stamp = self.now - 50 * 60
        self.r.last_hashlist_persist = stamp
        for _ in range(3):
            self.gracious()
        self.assertNotIn("hashlist", self.saved)
        self.assertEqual(self.r.last_hashlist_persist, stamp)
        self.r.last_hashlist_persist = stamp - 11 * 60     # now 61 min old
        self.gracious()
        self.assertIn("hashlist", self.saved)

    def test_gracious_persist_writes_a_stale_hashlist_and_restamps(self):
        self.r.last_hashlist_persist = self.now - 3601
        self.gracious()
        self.assertIn("hashlist", self.saved)
        self.assertGreaterEqual(self.r.last_hashlist_persist, self.now)
        self.saved.clear()
        self.gracious()                                     # second disconnect, same hour
        self.assertNotIn("hashlist", self.saved)
        self.assertIn("path_table", self.saved)

    def test_a_failed_hashlist_save_is_not_stamped(self):
        # r1 #5: a failed or refused save retries at the next gracious persist
        stamp = self.now - 3601
        self.r.last_hashlist_persist = stamp
        self.hashlist_result = False
        self.gracious()
        self.assertIn("hashlist", self.saved)
        self.assertEqual(self.r.last_hashlist_persist, stamp)

    def test_a_future_stamp_counts_as_stale(self):
        # Defensive only: in production the upstream last_data_persist gate
        # blocks every persist after a backward clock step first.
        self.r.last_hashlist_persist = self.now + 10 * 86400
        self.gracious()
        self.assertIn("hashlist", self.saved)

    def test_periodic_persist_always_writes_the_hashlist(self):
        self.r._Reticulum__persist_data(background=False)
        self.assertIn("hashlist", self.saved)

    def _owner(self):
        p = mock.patch.object(RNS.Transport, "owner",
                              types.SimpleNamespace(is_connected_to_shared_instance=False),
                              create=True)
        p.start()
        self.addCleanup(p.stop)

    def test_shutdown_writes_the_hashlist(self):
        # r1 #3: drive the real shutdown caller, not persist_data()'s default
        self._owner()
        RNS.Transport.exit_handler()
        self.assertIn("hashlist", self.saved)

    def test_shutdown_during_an_in_flight_persist_still_writes_the_hashlist(self):
        # r1 #1: a gracious persist that skipped the hashlist holds
        # persist_lock; upstream's try-lock return then lost the hashlist.
        self._owner()
        held = threading.Event()
        release = threading.Event()

        def holder():
            with RNS.Transport.persist_lock:
                held.set()
                release.wait(5)
        t = threading.Thread(target=holder, daemon=True)
        t.start()
        self.assertTrue(held.wait(5))
        threading.Timer(0.3, release.set).start()
        with mock.patch.object(RNS.Transport, "EXIT_PERSIST_LOCK_TIMEOUT", 3):
            RNS.Transport.exit_handler()
        t.join(5)
        self.assertIn("hashlist", self.saved)
        self.assertFalse(RNS.Transport.persist_lock.locked())

    def test_shutdown_saves_even_if_the_lock_never_frees(self):
        self._owner()
        RNS.Transport.persist_lock.acquire()
        self.addCleanup(RNS.Transport.persist_lock.release)
        with mock.patch.object(RNS.Transport, "EXIT_PERSIST_LOCK_TIMEOUT", 0.2):
            RNS.Transport.exit_handler()
        self.assertIn("hashlist", self.saved)


if __name__ == "__main__":
    unittest.main()
