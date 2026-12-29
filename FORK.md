# MeshForge fork of Reticulum (RNS)

A fork of [Reticulum](https://github.com/markqvist/Reticulum) by Mark Qvist, maintained by
MeshForge (Nursedude / WH6GXZ) so RNS runs reliably in the MeshForge domain. Developed with
an AI assistant (Claude) under the maintainer's direction. The full record of every change,
measurement and decision is in [`FORK_HISTORY.md`](FORK_HISTORY.md).

## Now

- **Shipped:** `1.3.9+mf.1`, on branch `meshforge`, on the MeshForge fleet.
- **Next:** `1.6.2+mf.0`, on branch `bic4`. Not tagged, not canaried, not rolled. Base is
  upstream `1.6.2`, taken from the PyPI sdist because upstream publishes off-GitHub.
- **Why it matters:** stock `1.6.2` does not hear announces from `1.3.9+mf.1`, and direct
  messages between the two fail. `1.6.2+mf.0` works both ways with stock `1.6.2`, stock
  `1.6.1` and our `1.3.9+mf.1` (loopback, one pass per pair, 2026-12-29).
- **Branches:** `meshforge` is the shipped line. `pipe-arc-paused` holds a paused, unreleased
  PipeInterface arc (`mf.6`–`mf.10`) that no shipped tag after `mf.5` contains. `master` is
  upstream's `1.2.5` base.
- **Versions:** `<upstream base>+mf.N`. `N` resets to 0 on a new upstream base.

## Why

Upstream became a read-only mirror in December 2025: no issue tracker and no
security-disclosure channel. MeshForge depends on RNS and kept hitting a class of rnsd RPC
fragility. With the fork, a version bump is a reviewed decision, and fragility gets fixed
at the source.

## Rules

- **Never change the crypto primitives** (Ed25519 / X25519 / AES-256-CBC / Fernet) **or the
  packet / announce / path-table wire format.** That forks the network, not the code.
  Changes are limited to reliability fixes, packaging and provenance.
- **License:** the upstream Reticulum License is kept (`LICENSE`); our changes are listed in
  `NOTICE`. On its AI/ML-training-dataset clause:
  - No RNS or LXMF source goes into any dataset, eval fixture or fine-tune.
  - Model training is off on every account whose AI sessions read or patch this fork
    (operator-confirmed 2026-10-13).
  - The project is non-commercial.
  - MeshForge and MeshAnchor (GPL-3.0) combine with this fork under a GPL §7 additional
    permission (their `LICENSE-EXCEPTION.md`).

## Changes new in `1.6.2+mf.0`: what / why / our solution

| Change | What broke | Our solution |
|---|---|---|
| Stamps sent, not required | Stock 1.6.2 drops every announce, path request and link request without a stamp, so a node older than 1.6.0 goes silent | We send stamps and check them, but accept traffic without one (`STAMPS_ENFORCED = False`, `LR_STAMPS_ENFORCED = False`). `enforce_stamps = yes` under `[stamps]` turns the requirement on |
| Stamp workers end with their host | Workers forked from the stamp thread ignored SIGTERM, outlived rnsd and kept both `@rns` names bound. Stock 1.6.2 has this too | Workers use default signals and exit when their parent is gone; the host stops waiting when all workers are dead |
| One stamp thread per queue | A first announce stamp, minutes on a small Pi, held back every path request | Path requests and announces each have a thread. Waiting path responses keep one slot per destination and interface |
| Failed RPC raises | 1.6 returns an empty value when rnsd does not answer, so a stuck rnsd reads as an empty table | `get_interface_stats`, `get_path_table` and `get_rate_table` raise |

## Changes carried from earlier versions

| Change | What broke | Our solution |
|---|---|---|
| Bounded local connect (#68) | A stuck rnsd that accepts nothing hung the connecting thread | `CONNECT_TIMEOUT`, 5 s |
| Bounded RPC receive (#72) | A stuck rnsd hung every client: the RPC client used a bare blocking `recv` | `_rpc_recv` polls first (`RPC_TIMEOUT`, 8 s) at every client receive site |
| Exit on host loss (#69) | An rnsd that lost the race for `@rns` stayed a client of a dead host forever | Opt-in `RNS_EXIT_ON_HOST_LOSS=1`: exit 75 when no listener remains, so systemd restarts it |
| Shutdown off signal context, bounded detach | A SIGTERM could deadlock on the log lock, or hang on one interface | Teardown runs in its own thread, limited by `RNS_DETACH_TIMEOUT` (5 s) |
| AutoInterface at boot | rnsd exited 255 when started while the IPv6 link-local address was still `tentative` | Retry the bind for up to 10 s; undo a half-adopted interface |
| `interface_mode = gateway` | `KeyError('mode')` stopped rnsd at startup | Read the key the stanza sets |
| `require_shared_instance` | A refused client kept `@rns/<instance>` bound, and a retry in the same process failed | Join-only never binds the name; a refusal clears the singleton (`MF_REQUIRE_SHARED_RETRYABLE`) |
| External interface panic | A plugin calling `RNS.panic()` or `sys.exit()` while loading took down rnsd | Only that interface is refused; its detach is bounded |
| RPC name on teardown | A process that outlived its teardown kept `@rns/<instance>/rpc`, and the next host died with `EADDRINUSE` | Teardown releases the RPC listener first |
| Packet hashlist writes | Every client disconnect rewrote the whole list, about 4.35 GB/day of SD writes on a busy node | On a client disconnect it is written at most hourly; the 12 h job and shutdown always attempt it |

Dropped: our `log()` lock patch, because upstream now uses an `RLock`. Upstream's fallback for
a failed log write is kept.

Trade-off of the hashlist change: an unclean kill can lose about 1 h of duplicate-detection
state (about 13 h on a quiet node). Local state only.

## Before you upgrade from `1.3.9`

- **Back up the storage directory first.** 1.6 renames `known_destinations` to `.imported`
  and deletes the ratchet files. Going back without a backup loses the address book.
- **A node is not heard until its first stamp is ready.** One stamp per destination, saved in
  `storage/stamps`. Calculated from a measured hash rate: mean 2 min, 95 % within 7 min on a
  Pi with 4 cores.
- **The packet hashlist starts empty** (new file format).
- **Upgrade every relay.** A `1.3.9` node behind an upgraded relay is still not heard by stock
  1.6.2, because its announces carry no stamp.

## Known limits

- The receive bound starts after the RPC handshake. An rnsd stopped with SIGSTOP still blocks
  `get_rpc_client()`. Older than this merge.
- `rnpath -t` and `-r` print a traceback when rnsd does not answer.
- Nodes older than 1.6 see 18 extra bytes after an announce's app data, so names can show a
  garbage tail. Stock 1.6 nodes cause the same.
- With LXMF, a direct message to a vanished peer failed after 33 s, against 45 s on stock
  (one run). Not tested over slow LoRa.

## Evidence for `1.6.2+mf.0` (2026-12-29)

- Loopback, direct and opportunistic, both ways, one pass per pair: the three versions above,
  through an old and a new relay, and through shared instances. Control: `1.3.9+mf.1` with
  stock 1.6.2 fails.
- Real NomadNet 1.5.2 on stock 1.6.2: messages arrive and a reply comes back (one run each).
- All 16 `tests/meshforge_*` files pass; upstream's 1.6.2 tests pass in a network namespace.
  `test_03a_packets` loses packets in about 3 of 16 runs, on upstream's source too.
- Two non-author reviews by running the code: r1 found three faults, fixed; r2 confirmed those
  fixes and found two small ones, fixed in `f396eb94`. That last fix has had no second reader.
- **Not tested:** Python 3.14, stopping under a real systemd unit, a stamp at Pi speed, RNode
  or TCP links, the public network.

## Adopting a new upstream release

1. Merge the new release into a branch cut from the **shipped tag** (`meshforge`), never from
   `pipe-arc-paused`.
2. Re-validate every carried patch against the new base; an auto-merge is not proof.
3. Public-network interop proof (a stock announce plus an LXMF round trip), a one-box
   canary, then the fleet roll.
4. Set the base to the new upstream version and reset `+mf` to 0.
