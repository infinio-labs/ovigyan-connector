# Ovigyan connector design

## Status

Phase 1 implementation: eSSL X2008/ZK-compatible TCP pull adapter, signed
HTTPS delivery, durable local outbox, and cross-platform test matrix.

Paired mode: the connector pairs once with a one-time key from Ovigyan, receives its own credential,
reports the terminals added on its PC, and polls only those an administrator approved, with configuration
(interval, per-terminal start date) taken from the cloud. `state.py`, `cloud.py`, `devices.py` and
`service.py` hold this with no user interface, so a local page, tray icon and CLI can share one core.

## Responsibilities

The connector is a deep edge module with a deliberately small interface:

```text
read device → normalize envelope → enqueue → deliver → report failure
```

It owns:

- vendor protocol and device connection
- local device credentials
- event batching and retry
- local cursor/deduplication queue
- connector process health

It does not own:

- tenant or branch authorization
- student/teacher identity mapping
- punch interpretation policy
- attendance corrections or ledger decisions
- notification decisions

## Adapter seam

The common runtime depends on `DeviceAdapter.read_events()`. A manufacturer
adapter converts device records into `EventEnvelope`. Future adapters can use
TCP pull, HTTP push, ADMS, vendor cloud, USB, or file import without changing
the outbox or cloud contract.

The adapter declares model capabilities in the next phase. Unsupported
operations are explicit; the runtime must not assume that every device can
read users, write users, set its clock, or clear logs.

## Event contract

```json
{
  "eventId": "device-native-id-or-content-hash",
  "deviceUserId": "42",
  "timestamp": "2026-09-10T03:45:00.000Z",
  "punch": 255,
  "verify": 1,
  "raw": {}
}
```

`eventId` is stable per device event. `punch=255` maps to `unknown`; the
connector preserves the raw value. Ovigyan deduplicates by device and event ID,
then applies an administrator-created user mapping. Unmapped or ambiguous
events never create ledger rows.

## Reliability

SQLite WAL is the local outbox. Enqueue is idempotent. A batch is acknowledged
only after a successful HTTP response. A failed request leaves rows queued.
The device log is never cleared automatically, so rereads are safe through
cloud idempotency even after connector loss or restart.

Phase 2 adds a connector cursor, bounded retention, encrypted local storage,
clock-drift reporting, and explicit acknowledgement IDs from the cloud.

## Security

The first compatibility path uses an environment-held HMAC secret and exact
raw-body signing. It is a bootstrap mechanism, not the fleet end state.

Phase 2 replaces the shared environment secret with one-time pairing and a
device-scoped mTLS credential. The connector makes outbound connections only;
the cloud never opens a connection into the branch LAN. Updates are signed,
versioned, staged, and rollback-capable.

## Packaging

The repository is independent because it produces OS-specific artifacts and
has a different release cadence from the Next.js control plane. The web app
owns the versioned event contract and server-side projection. CI tests the
connector on Windows, macOS, and Linux. Production releases must publish signed
per-OS installers; macOS distribution is deferred until Apple Developer signing
and notarization are enabled. Windows now ships an Inno Setup installer
(`packaging/windows/installer.iss`) built and smoke-tested in CI; it is signed when the signing secrets are set and
unsigned (with a CI warning) otherwise, so production use still requires them. Linux is a bare executable plus the
systemd unit. Customers do not install Python manually.

The Windows installer asks nothing: it registers a never-timing-out SYSTEM task running `ovigyan-connector run`, which
serves the local page, and adds shortcuts to open it plus a status icon (`tray.py`, a separate per-user process that
reads the secret-free `status.json`). The Linux kit is `install.sh` plus the systemd unit.

## Roadmap

1. Validate X2008 against the client terminal.
2. Add one-time pairing and per-connector credentials.
3. Add Windows/macOS/Linux signed installers and auto-update rollback.
4. Add capabilities, health, desired/reported state, and remote diagnostics.
5. Add ZKTeco ADMS, eSSL push, Suprema, Anviz, and Hikvision adapters.

## Known trade-offs

- **The page's secret on Windows.** `ui-token` is readable by every local account (setup gives the Users group read
  access), because staff open the page from a shortcut under their own sign-in. Anyone who can sign in to the PC can
  therefore open the page and change what the background service connects to. The page cannot read or show the cloud
  credential or terminal passwords, and an update is still accepted only when its manifest is signed. Keep the PC for
  staff only. Narrowing the token to named accounts needs a per-user grant at install time.
- **Going back to an older build on Linux.** The unprivileged service asks the root-only `apply-update` step to go back
  after a failed update. Root allows it only to the exact version it recorded as the one it replaced
  (`ovigyan-connector.replaced-version`, next to the executable), so a compromised service cannot stage any other old
  build. The version it replaced is still an allowed target by design.
- **The logo address comes from the site.** The connector downloads it (a small PNG, size and type checked) and follows
  redirects; the answer is never shown unless it is a valid PNG, but the request itself reaches whatever address the
  school's site names.
