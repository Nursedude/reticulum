# MeshForge fork test (REL-1 SD-card writes): a shared-instance CLIENT
# disconnecting triggers the "gracious" persist (LocalInterface.teardown ->
# Reticulum._should_persist_data, at most every GRACIOUS_PERSIST_INTERVAL =
# 5 min). Upstream that rewrote the WHOLE packet_hashlist (up to ~17 MB at
# 500k hashes) every time: measured 2026-12-13 on a busy transport node as
# 15.8 MB x 2 per 10 min = ~4.35 GB/day of SD writes, ~1/3 of the card's total.
#
# Fork rule: the gracious path still persists the path + tunnel tables and
# identities every time, but the packet hashlist at most once per
# GRACIOUS_HASHLIST_PERSIST_INTERVAL (1 h). The 12 h periodic persist and
# shutdown (Transport.persist_data() with no arguments) always write it.
# Local state only: no wire-format change.
#
# Builds the Reticulum object WITHOUT __init__ (no sockets, no config, no
# singleton) and stubs every save, so nothing touches disk or a live rnsd.
import time
import unittest
from unittest import mock

import RNS


class MeshForgeHashlistGraciousPersistTest(unittest.TestCase):
    def setUp(self):
        self.saved = []
        stubs = {
            (RNS.Transport, "save_packet_hashlist"): "hashlist",
            (RNS.Transport, "save_path_table"): "path_table",
            (RNS.Transport, "save_tunnel_table"): "tunnel_table",
            (RNS.Identity, "persist_data"): "identity",
        }
        for (owner, attr), tag in stubs.items():
            p = mock.patch.object(owner, attr,
                                  side_effect=lambda *a, _t=tag, **k: self.saved.append(_t))
            p.start()
            self.addCleanup(p.stop)
        self.r = object.__new__(RNS.Reticulum)
        now = time.time()
        self.r.last_data_persist = 0            # gracious gate open
        self.r.last_hashlist_persist = now      # hashlist saved just now

    def test_constant_is_one_hour(self):
        self.assertEqual(RNS.Reticulum.GRACIOUS_HASHLIST_PERSIST_INTERVAL, 60 * 60)
        self.assertGreater(RNS.Reticulum.GRACIOUS_HASHLIST_PERSIST_INTERVAL,
                           RNS.Reticulum.GRACIOUS_PERSIST_INTERVAL)

    def test_gracious_persist_skips_a_recent_hashlist(self):
        self.r._should_persist_data(background=False)
        self.assertIn("path_table", self.saved)
        self.assertIn("tunnel_table", self.saved)
        self.assertIn("identity", self.saved)
        self.assertNotIn("hashlist", self.saved)

    def test_gracious_persist_writes_a_stale_hashlist_and_restamps(self):
        self.r.last_hashlist_persist = time.time() - 3601
        self.r._should_persist_data(background=False)
        self.assertIn("hashlist", self.saved)
        self.saved.clear()
        self.r.last_data_persist = 0
        self.r._should_persist_data(background=False)   # second disconnect, same hour
        self.assertNotIn("hashlist", self.saved)
        self.assertIn("path_table", self.saved)

    def test_a_clock_step_backward_does_not_starve_the_hashlist(self):
        # RTC-less Pis: last_hashlist_persist far in the FUTURE must not block
        # hashlist saves for that long.
        self.r.last_hashlist_persist = time.time() + 10 * 86400
        self.r._should_persist_data(background=False)
        self.assertIn("hashlist", self.saved)

    def test_periodic_persist_always_writes_the_hashlist(self):
        self.r._Reticulum__persist_data(background=False)
        self.assertIn("hashlist", self.saved)

    def test_shutdown_persist_always_writes_the_hashlist(self):
        RNS.Transport.persist_data()
        self.assertIn("hashlist", self.saved)


if __name__ == "__main__":
    unittest.main()
