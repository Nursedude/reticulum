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
import os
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
            (RNS.Transport, "save_announce_rate_table"): "announce_rate_table",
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
        # set by Reticulum.__init__ in production; this object skips __init__
        p = mock.patch.object(RNS.Reticulum, "_Reticulum__transport_enabled", True, create=True)
        p.start()
        self.addCleanup(p.stop)

        p = mock.patch.object(RNS.Transport, "owner", types.SimpleNamespace(
            is_connected_to_shared_instance=False), create=True)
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

    def test_shutdown_writes_all_three_tables(self):
        # r1 #3 / r2 F3: drive the real shutdown caller, all three files
        self._owner()
        RNS.Transport.exit_handler()
        for tag in ("hashlist", "path_table", "tunnel_table"):
            self.assertIn(tag, self.saved)

    def test_a_client_instance_saves_nothing_at_shutdown(self):
        p = mock.patch.object(RNS.Transport, "owner",
                              types.SimpleNamespace(is_connected_to_shared_instance=True),
                              create=True)
        p.start()
        self.addCleanup(p.stop)
        RNS.Transport.exit_handler()
        self.assertEqual(self.saved, [])

    def test_a_lock_refused_persist_reports_no_hashlist_write(self):
        # r2 F3 p13: a refused persist must not be stamped as a write
        RNS.Transport.persist_lock.acquire()
        try:
            self.assertIs(RNS.Transport.persist_data(include_hashlist=True), False)
        finally:
            RNS.Transport.persist_lock.release()
        self.assertEqual(self.saved, [])

    def test_shutdown_skips_a_file_a_wedged_persist_is_writing(self):
        # r2 F1: lock missed + that file's saving_* flag set -> skip it, no
        # second per-file wait; total wait stays at the lock timeout.
        self._owner()
        RNS.Transport.persist_lock.acquire()
        self.addCleanup(RNS.Transport.persist_lock.release)
        p = mock.patch.object(RNS.Transport, "saving_packet_hashlist", True, create=True)
        p.start()
        self.addCleanup(p.stop)
        t0 = time.monotonic()
        with mock.patch.object(RNS.Transport, "EXIT_PERSIST_LOCK_TIMEOUT", 0.3):
            RNS.Transport.exit_handler()
        self.assertLess(time.monotonic() - t0, 1.5)
        self.assertNotIn("hashlist", self.saved)
        self.assertIn("path_table", self.saved)
        self.assertIn("tunnel_table", self.saved)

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


def _hashlist(n):
    from RNS.Storage import PacketHashlist
    h = PacketHashlist()
    for i in range(n): h.add(bytes([i]) * 32)
    return h


class MeshForgeHashlistRealSaveTest(unittest.TestCase):
    """r2 F2: the REAL save_packet_hashlist + persist_data, into a temp dir.
    The stubbed class above cannot see the return-value seam; this one can."""

    def setUp(self):
        import tempfile, shutil
        self.dir = tempfile.mkdtemp(prefix="mf-hashlist-real-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        for owner, attr, val in (
                (RNS.Reticulum, "storagepath", self.dir),
                (RNS.Reticulum, "_Reticulum__transport_enabled", True),
                (RNS.Transport, "owner", types.SimpleNamespace(is_connected_to_shared_instance=False)),
                (RNS.Transport, "packet_hashlist", _hashlist(50)),
                (RNS.Transport, "saving_packet_hashlist", False)):
            p = mock.patch.object(owner, attr, val, create=True)
            p.start()
            self.addCleanup(p.stop)
        self.counts = {"path": 0, "tunnel": 0, "identity": 0, "rate": 0}
        for owner, attr, key in ((RNS.Transport, "save_path_table", "path"),
                                 (RNS.Transport, "save_tunnel_table", "tunnel"),
                                 (RNS.Transport, "save_announce_rate_table", "rate"),
                                 (RNS.Identity, "persist_data", "identity")):
            p = mock.patch.object(owner, attr,
                                  side_effect=lambda *a, _k=key, **k: self.counts.__setitem__(_k, self.counts[_k] + 1))
            p.start()
            self.addCleanup(p.stop)

    def test_real_save_returns_true_and_writes_the_file(self):
        self.assertIs(RNS.Transport.save_packet_hashlist(), True)
        self.assertEqual(os.path.getsize(os.path.join(self.dir, "packet_hashlist.raw")), 50 * 32)

    def test_real_save_into_an_unwritable_place_returns_false(self):
        with mock.patch.object(RNS.Reticulum, "storagepath", os.path.join(self.dir, "no", "such")):
            self.assertIs(RNS.Transport.save_packet_hashlist(), False)

    def test_real_save_on_a_client_returns_none(self):
        with mock.patch.object(RNS.Transport, "owner",
                               types.SimpleNamespace(is_connected_to_shared_instance=True)):
            self.assertIsNone(RNS.Transport.save_packet_hashlist())

    def test_non_transport_skip_leaves_the_hashlist_alone(self):
        # 1.6 no longer clears it on a non-transport host, and it is an object
        # with swap(): replacing it by a set() (our 1.3.9 code) broke that.
        with mock.patch.object(RNS.Reticulum, "_Reticulum__transport_enabled", False):
            RNS.Transport.persist_data(include_hashlist=False)
        self.assertEqual(len(RNS.Transport.packet_hashlist), 50)
        RNS.Transport.packet_hashlist.swap()
        self.assertFalse(os.path.exists(os.path.join(self.dir, "packet_hashlist.raw")))

    def test_thirteen_hours_of_disconnects_write_the_hashlist_hourly(self):
        # END state over simulated time with the real save: a client
        # disconnect every 5 min for 13 h -> path table every time, hashlist
        # about once an hour (r2 measured 13 vs the 145 of a broken seam).
        writes = []
        real = RNS.Transport.save_packet_hashlist

        def counting(*a, **k):
            r = real(*a, **k)
            writes.append(r)
            return r
        clock = [1_800_000_000.0]
        r = object.__new__(RNS.Reticulum)
        r.last_data_persist = clock[0]
        r.last_hashlist_persist = clock[0]
        with mock.patch.object(RNS.Transport, "save_packet_hashlist", side_effect=counting), \
             mock.patch("time.time", lambda: clock[0]):
            for _ in range(156):
                clock[0] += 5 * 60 + 1
                r._should_persist_data(background=False)
                # r3 N6 p19: a second disconnect at the same instant is gated
                r._should_persist_data(background=False)
        self.assertEqual(self.counts["path"], 156)
        self.assertTrue(all(w is True for w in writes), writes)
        self.assertGreaterEqual(len(writes), 12)
        self.assertLessEqual(len(writes), 14)
        # r3 N1: a TRANSPORT node keeps its in-memory dedup set through skips
        self.assertEqual(len(RNS.Transport.packet_hashlist), 50)

    def test_exit_budget_stays_under_the_stop_cap(self):
        # r3 N6 p21: rnsd's systemd stop cap is 15 s (TimeoutStopUSec, moc/moc3)
        self.assertLessEqual(RNS.Transport.EXIT_PERSIST_LOCK_TIMEOUT, 5)


if __name__ == "__main__":
    unittest.main()
