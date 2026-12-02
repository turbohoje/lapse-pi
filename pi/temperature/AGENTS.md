# Node 11 (aërQ temp/humidity sensor) — fast-path config fix

If this device's config has drifted again, read this first. Full saga/history is in `NODE11_NOTES.md` — this file is just the fast correction procedure.

## The actual mechanism (found 2026-11-19, after days of confusion)

The device is **not** going dark for long stretches as previously assumed. It sends
autonomous unsolicited sensor reports (Multilevel Sensor CC 49) fairly regularly —
but those reports do **not** include a proper Wake Up Notification (CC 132) handshake.

zwave-js only flushes **queued Config CC (112) writes** when it sees a real Wake Up
Notification from the node — not on ordinary sensor reports, not on "value updated"
events, not on anything else. So:

- `node.async_set_value(...)` against this node while it's `ASLEEP` always appears to
  succeed (`api returned None`) but the value **silently queues** and does not apply.
- Any readback immediately after (even several seconds later) will still show the old
  value — this is not a bug in the readback, the write genuinely hasn't been
  transmitted yet.
- The write finally lands only when the device does its real Wake Up handshake, which
  happens roughly once per Wake Up Interval (currently the hardware floor, 3600s / 1hr).

**Do not** interpret "queued but not yet confirmed" as a failure requiring retries —
retrying just re-queues the same write. Queue it once, then wait (or watch) for the
next real wake-up event.

## Current target config (updated 2026-11-20 — device confirmed on wall power, not battery)

Since this unit is on continuous wall power, battery life is not a constraint. Desired
cadence: as fast as this device's firmware will go.

| Param | Purpose | Target value |
|---|---|---|
| 1 | Temp change report threshold | 1 (0.1°C — hardware floor, can't go lower without hitting 0/disabled) |
| 2 | Humidity change report threshold | 1 (1% — hardware floor, can't go lower without hitting 0/disabled) |
| 3 | Threshold check interval | 1 min (hardware floor) |
| 4 | Automatic reporting interval | **30s** (true spec floor — range is 30-65535s; 60 was an earlier conservative guess, since bumped down) |
| 16 | Check interval for params 5-8 (alarm groups) | 5 min (set per user request; note — groups 2-5 are empty/inert, so this param has **zero actual effect** on reporting no matter how low it's set) |

Wake Up Interval (CC 132) stays at **3600s** — confirmed hardware floor on this unit, do not retry lowering it.

**Every other lever has been checked and ruled out** (as of 2026-11-20):
- No standalone "battery report threshold" exists on this device — battery level is
  only reported passively alongside a real wake-up/interview, not on a timer or
  threshold. Nothing to configure here.
- Dew point is a derived value (from temp + humidity), not independently configurable
  — it rides along automatically whenever Param 1/2 trigger a report.
- Params 1/2/3 are already at floor; Param 4 at 30s is the true floor. There is no
  further tightening available within this device's parameter set.

If asked to "make it check in more" again in the future, the honest answer is: this
is already the fastest this device's firmware supports. Any further improvement has
to come from fixing *why* real Wake Up Notifications are infrequent/irregular (see
mechanism section above), not from further parameter tightening.

## Recurring symptom: only Humidity reports, Air Temperature goes silent (found 2026-11-28)

User has seen this happen more than once: the device "checks in" (sends some report)
but the temperature value specifically stops updating for days, while humidity keeps
updating fine. Confirmed on 2026-11-28: Air temperature froze at 6.8°C from
2026-11-24 17:31:29 onward; meanwhile a Humidity report (65→68%) came through fine on
2026-11-28. Metadata/scale for both CC49 channels is normal (no caching bug) — this is
real, device-side behavior.

**Root structural cause identified:** this device's associations are NOT symmetric
between the two sensor types:

| Group | Label | Lifeline? |
|---|---|---|
| 1 | Lifeline | **yes** (mandatory, auto-maintained by zwave-js) |
| 6 | Air Temperature (Multilevel) | no (optional) |

Humidity multilevel reports ride the Lifeline (Group 1) — the only group Z-Wave
guarantees gets automatically re-associated by the controller on every interview/
health check. Air Temperature multilevel reports route through a separate, **optional**
Group 6, which has no such automatic protection. There is no equivalent dedicated
group for Humidity — it's genuinely asymmetric in this device's own config schema
(`associations` block in `zwa039.json`), not a misconfiguration on our end.

This means Temperature is structurally the more fragile channel: anything that
disrupts optional (non-Lifeline) associations — a driver restart, a re-interview,
a borderline RF condition during a wake window — can silently drop Group 6's member
while Lifeline (and therefore Humidity) keeps working untouched. This plausibly
explains the recurring pattern perfectly.

**As of 2026-11-28:** checked live associations — Group 6 still shows `node 1` as a
member (not actually empty this time), so this specific drop wasn't *this* instance's
direct cause. Re-asserted Group 6 → node 1 anyway as cheap insurance (queued, same as
any other sleeping-node write — applies on next real wake-up).

**Fast-path check/fix if this happens again:**

```python
# inside a zwave_js_server client session, with `controller` in scope:
from zwave_js_server.model.association import AssociationAddress
source = AssociationAddress(controller=controller, node_id=11, endpoint=0)
groups = await controller.async_get_association_groups(source)
assocs = await controller.async_get_associations(source)
# check assocs.get(6, []) — if empty, re-add:
await controller.async_add_associations(source, 6, [AssociationAddress(controller=controller, node_id=1)])
```

If Group 6 is ever found empty while Group 1 still has a member, that's a direct
confirmation of this exact failure mode — re-add it and the next real wake-up should
restore Air Temperature reporting.

## FIXED at the zwave-js level (2026-11-28): Group 6 is now a Lifeline group

Rather than relying on manually re-adding Group 6's association every time it drops,
Group 6 has been made permanently self-maintaining using zwave-js's own device config
override mechanism — no device-side change, no Config CC write involved.

**Mechanism:** zwave-js-ui already runs with `deviceConfigPriorityDir` set to
`/usr/src/app/store/config` (confirmed in `store/settings.json` →
`zwave.deviceConfigPriorityDir`). Any device config JSON placed there takes priority
over the packaged `@zwave-js/config` entry for a matching manufacturerId/productType/
productId/firmwareVersion, without touching `node_modules`.

A copy of this device's packaged config
(`node_modules/@zwave-js/config/config/devices/0x0371/zwa039.json`) was placed at
`/usr/src/app/store/config/0x0371/zwa039.json` inside the `zwave-js-ui` container (a
named Docker volume, not a host bind-mount — use `docker cp` to inspect/update it),
with exactly one change: `associations["6"].isLifeline` set to `true`.

Confirmed (via a direct `ConfigManager.lookupDevice()` call inside the container,
bypassing the driver) that after restarting `zwave-js-ui`:
- The override loads with zero validation errors (`isEmbedded: false`, filename
  points at the override).
- `dev.associations.get(6)` now returns `isLifeline: true`, matching Group 1.

**Why this matters:** zwave-js's own `configureLifelineAssociations()` (in
`@zwave-js/cc`'s `lib/utils.js`, called from `AssociationCC`'s `interview()`) only
auto-assigns/restores the controller to groups where `isLifeline === true` in the
device config — this is also confirmed directly in that function's source
(`getLifelineGroupIds(ctx, node)` filters on exactly this field). Group 6 was
previously invisible to this mechanism entirely. Now it's included, so **any future
full re-interview of node 11** (triggered manually via zwave-js-ui's "Re-interview"
action, or by any automatic health-check/recovery path zwave-js runs) will
re-associate Group 6 to the controller automatically, exactly like Lifeline — instead
of silently leaving it empty.

**Caveat (be honest about this if it recurs):** this protection applies specifically
at *interview* time. It's not confirmed that an ordinary Wake Up Notification alone
(without a full re-interview) re-triggers this logic — `updateNodeInfo()` in
`lib/node/Node.js` (which runs on NIF receipt during wake) only checks Lifeline health
to decide whether to *poll values*, not to re-run association assignment. So if Group
6 ever drops again, the fast fix is still: re-add the association directly (see
command above), or trigger a manual re-interview from the zwave-js-ui UI (Node 11 →
actions → re-interview) — which should now be a one-time fix instead of something that
can silently regress on its own weirdness, since the device config itself no longer
treats Group 6 as optional.

**Status as of 2026-11-28 ~15:06 MST:** a full re-interview of node 11 has been
queued (via `node.async_refresh_info()`) specifically so this new `isLifeline: true`
config actually takes effect in zwave-js's live association tracking, not just in
the config loader. Like every other command against this sleeping node, it won't run
until the next real Wake Up handshake. After it completes, re-check Group 6's
membership and confirm `Interview` status cycles through and returns to `Complete`.

**UPDATE 2026-11-30 — confirmed working, with one side effect to know about:**

The re-interview ran overnight on 2026-11-29 (~17:39-17:43 MST). Confirmed directly
in the log — `node.async_refresh_info()` triggers a **full** re-interview from
scratch (`"last completed stage: None"`, `"new node, doing a full interview..."`),
not a lightweight refresh. Good news: the Association CC phase explicitly logged
`Checking/assigning lifeline groups: 1, 6` and `Lifeline group #6 is already assigned
with a node association` / `hasLifeline: true` — **the Group 6 fix is confirmed
working through zwave-js's own official mechanism**, not just the earlier manual
association call.

**Side effect:** the Configuration CC step of that same interview failed —
`finding first configuration parameter...` → `Finding first configuration parameter
timed out, skipping interview`. zwave-js clears a CC's cached values at the start of
its interview step, so this left every Config CC param (1-16, 64, 92, 255) showing
`None`/unknown in zwave-js's cache. This is **not** evidence the device itself lost
its settings — it's a zwave-js-side read failure, most likely because the node went
back to sleep or was otherwise unreachable for that one probe within the interview's
retry window. The overall interview still reports `Complete` since zwave-js doesn't
fail the whole interview over one skipped sub-step.

Re-queued Params 1/2/3/4/16 (`--set 1=1 --set 2=1 --set 3=1 --set 4=30 --set 16=5`) on
2026-11-30 to repopulate the cache on the next real wake — this also serves as a
correctness check: if the device already holds these values, the write is a no-op;
if it reverted, this restores them.

**Lesson for future re-interview triggers:** `async_refresh_info()` is not a safe
"just re-check associations" operation — it resets *everything*, including Config CC
values, and any individual CC's interview sub-step can fail/skip silently on a
sleeping node without failing the overall interview. Prefer the targeted manual fix
(direct `async_add_associations` call on the specific group) over a full re-interview
unless you specifically need zwave-js's own interview-time logic to run — and if you
do, expect to need to re-populate Config CC values afterward.

**UPDATE 2026-12-02 — confirmed stable and healthy.** Params 1/2/3/4/16 confirmed
holding at 1/1/1/30/5 (re-queued values landed on a real wake). Air temperature
reporting fresh values normally. Params 5-15/64/92/255 still show `None` in
zwave-js's cache (the benign Config CC interview gap from 11-30) — cosmetic only,
left as-is. See `NODE11_NOTES.md`'s "RECOVERY RUNBOOK" section for the condensed
checklist to use if a future power cycle causes problems again.

**If the `zwave-js-ui` image is ever upgraded or the volume is recreated:** this
override lives in the `zwave-config` Docker volume (`store/config/0x0371/zwa039.json`
inside it), not in `node_modules`, so it survives image updates. If the volume itself
is ever recreated from scratch, re-apply by copying the packaged config file out,
adding `"isLifeline": true` to `associations["6"]`, and `docker cp`-ing it back to
`/usr/src/app/store/config/0x0371/zwa039.json` inside the container, then restarting
`zwave-js-ui`.

## Fast-path command to re-apply all of this in one shot

```bash
cd /home/turbohoje/lapse-pi/pi/temperature
docker compose run --no-deps --rm zwave-exporter python node_check.py --node 11 \
  --url ws://zwave-js-ui:3000 \
  --set 1=1 --set 2=1 --set 3=1 --set 4=30 --set 16=5
```

This queues all 5 writes in one call. No need to catch the device mid-transmission —
queuing works regardless of current node status, it just won't apply until the next
real Wake Up Notification.

## How to confirm it actually landed

```bash
docker compose run --no-deps --rm zwave-exporter python node_check.py --node 11 --url ws://zwave-js-ui:3000
```

Check Params 1/2/3/4/16 read back as 1/1/1/30/5 with no `← non-default` oddities beyond
expected. If they still show the old drifted values, the real wake-up hasn't happened
yet — don't re-queue, just wait or watch the log for a genuine wake event:

```bash
docker exec zwave-js-ui sh -c "grep -n 'ode 011' /usr/src/app/store/logs/zwavejs_current.log" | tail -40
```

Look for a line distinct from the routine `[~] [Multilevel Sensor] ... =>` reports —
an actual Wake Up Notification will show differently (e.g. mentions of "Wake Up" or a
node status transition to `awake`/`alive`), not just a sensor value change.
