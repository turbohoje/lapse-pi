# Node 11 (aërQ temp/humidity sensor) — ongoing connectivity debug notes

Last updated: 2026-12-02 — sensor confirmed healthy and reporting normally as of this date.

## RECOVERY RUNBOOK — read this first if a power cycle causes this again

Everything below this section is historical investigation. This section is the
condensed checklist for "the temp sensor stopped working again after a power
cycle" — what's already permanently fixed vs. what you may need to re-apply.

**1. Confirm what's actually wrong first** — don't assume, check:
```bash
cd /home/turbohoje/lapse-pi/pi/temperature
docker compose run --no-deps --rm zwave-exporter python node_check.py --node 11 --url ws://zwave-js-ui:3000
```
Look at: is `Air temperature` fresh/updating, are Config CC Params 1/2/3/4/16
at the target values below, is `zwave-js-ui` itself healthy (`docker compose ps`).

**2. Permanently fixed already — should survive any power cycle, no action needed:**
- **Group 6 (Air Temperature) is now a Lifeline association group** at the
  zwave-js level (device config override, not a device-side setting — lives in
  the `zwave-config` Docker volume, survives power cycles and image upgrades).
  This was the actual root cause of temperature-specifically-going-silent while
  humidity kept working: Group 6 previously had no automatic protection the way
  the mandatory Lifeline (Group 1) does. Confirmed working via a real
  zwave-js-triggered interview on 2026-11-29 (`hasLifeline: true` logged).
  **If this protection is ever found to have regressed** (check via the
  association-dump snippet further below), see "FIXED at the zwave-js level"
  section further down for how to reapply the override — but this should not
  need to be redone; it's not device state, so power-cycling the sensor itself
  can't undo it.

**3. Device-side config that CAN drift after a power cycle / needs re-applying:**
A power cycle doesn't reset the device's Config CC parameters by itself (they're
stored in the device's own non-volatile memory), but if the device ever factory
resets, gets re-paired, or a stale write silently failed, re-apply the known-good
values in one shot:
```bash
docker compose run --no-deps --rm zwave-exporter python node_check.py --node 11 \
  --url ws://zwave-js-ui:3000 \
  --set 1=1 --set 2=1 --set 3=1 --set 4=30 --set 16=5
```
Target values: Param1=1 (0.1°C threshold), Param2=1 (1% threshold), Param3=1 min
(check interval), Param4=30s (fastest reporting interval, true spec floor),
Param16=5 min (inert — only affects empty alarm groups 2-5, set per user
preference, not functionally important).

This command is **safe to run speculatively any time** — it's a no-op if the
device already holds these values, and queues harmlessly if the device is asleep
(applies on the next real Wake Up handshake, which can take up to ~1hr — see
"Writes silently queue" mechanism below, this is normal, not a failure).

**4. Known benign loose end (not worth fixing unless curious):** Params 5-15,
64, 92, 255 currently show `None`/unknown in zwave-js's cache (as of
2026-11-30, from an interrupted Configuration CC re-interview — see "UPDATE
2026-11-30" below for why). These are all inert/write-only/calibration params
that don't affect reporting behavior, so this is cosmetic. If you want to clean
it up: do NOT use a full `refresh_info()` re-interview (see the lesson learned
below about why that's risky) — instead use `--set` for each specific param you
care about, which both confirms and documents the real value in one step.

**5. If temperature specifically goes silent again while humidity keeps working:**
This is the exact symptom Group 6's fix targets. Check group 6's live
association (snippet in AGENTS.md "Fast-path check/fix") — if it's empty while
Group 1 still has a member, that confirms this exact failure mode recurring
despite the fix (meaning something undid the override, worth investigating
rather than just re-adding the association band-aid again).

**6. If it's full silence (no reports of any kind) for many hours:** this is
most likely the still-unresolved cold-weather power brownout (see root cause
theory below) or just an irregular real Wake Up Notification cycle (confirmed
to genuinely vary from the nominal 3600s interval — don't assume something is
broken just because it's been quiet for an hour or two; it's only worth
investigating past ~2-3x the Wake Up Interval, i.e. several hours).

## RESOLVED mechanism (2026-11-19/20) — see AGENTS.md for the fast-path fix

The "device goes dark" framing below (2026-11-05 through 2026-11-17) turned out to be
wrong. The device was never really dead for long stretches — it sends autonomous
unsolicited sensor reports fairly regularly, but those reports don't include a proper
Wake Up Notification (CC 132) handshake. zwave-js only flushes **queued Config CC
writes** on that real handshake, not on ordinary sensor reports — so every config
write attempt across this entire saga appeared to succeed but silently queued and
never applied, for weeks. This is why the config kept reading back as drifted no
matter how many times it was "fixed."

As of 2026-11-20: a real Wake Up Notification finally occurred overnight and all
queued values landed (Param1=1, Param2=1, Param3=1, Param4→30 (was 60), Param16=5).
Reporting is now noticeably more regular, though still irregular at times (worst case
observed: ~1hr gaps). Every available config lever has now been checked and tightened
to its floor — see AGENTS.md "Every other lever has been checked and ruled out" for
the full list of what was considered and ruled out (battery threshold, dew point,
etc). Further improvement would require understanding why real Wake Up handshakes
are themselves irregular — that remains open.

## Current state (superseded by above, kept for history)
- Node 11 is unreachable. Last metrics value: 1.7°C, cached — not fresh.
- `zwave-js-ui` and `zwave-exporter` containers are healthy; this is not a driver/USB/controller problem. Confirmed repeatedly via raw serial log (background RSSI polling succeeds normally) and live `async_ping()`/`is_failed_node` checks.
- Node 11 device class is a sleeping battery node (`isListening=False`, `isFrequentListening=False`) regardless of what actually powers it.

## Root cause theory (leading hypothesis, unconfirmed)
Device repeatedly goes dark for hours-to-days at a time, historically correlating with:
- Power cycles/outages of the sensor or the Pi stack.
- Cold ambient temperature at the sensor (failures observed when its own reading was ~1.7–3°C, i.e. near freezing).

No Z-Wave config parameter on this device causes a documented "low temperature sleep/alarm" mode — checked official Aeotec aërQ (ZWA039) manual explicitly. The temperature/humidity "Basic Set" trigger params (5–12) only send automation commands to Association Groups 2–5, which are empty on this node, so they're inert and don't affect the device's own sleep/power behavior.

Leading real theory: this is a **cold-weather power brownout**, not a software/config bug. The aërQ is stock battery-only (CR2450 coin cell, no mains option); if this unit is riding a wired power source for continuous power, that supply's voltage margin shrinks in near-freezing temps, which can brown out the MCU. Lithium cell discharge curves are notoriously flat until a cliff, so the `100%` battery level reported in metrics is not a reliable early warning.

**Not yet done:** triggering Param 92 (Battery Calibration Check) to get a truer battery reading next time it's reachable. User was asked whether to do this on 2026-11-17 and hadn't answered when this note was written — revisit next session.

## Config parameters (Aeotec ZWA039, Config CC 112) — reference table

| Param | Purpose | Device spec range / default | Floor (max chattiness) target | Last confirmed live value (2026-11-17) |
|---|---|---|---|---|
| 1 | Temp change report threshold | 0–100 (0.1°C), default 20 (2.0°C) | 1 (0.1°C) | **5** (0.5°C) — drifted, needs restore |
| 2 | Humidity change report threshold | 0–20%, default 5% | 1 (1%) | **5%** — drifted, needs restore |
| 3 | Threshold check interval | 1–255 min, default 15 | 1 min (hardware floor) | **5 min** — drifted, needs restore |
| 4 | Automatic (unconditional) reporting interval | 30–65535s, default 43200 (12h) | 60s (fastest practical; have not tried below 60) | **300s** — drifted, needs restore |
| 5/6 | High/Low temp Basic Set threshold | sends to Assoc Group 2/3 | n/a — Groups 2/3 are empty, inert | 0 / 1 |
| 9/10 | Basic Set value sent on threshold cross | n/a | n/a — inert | 0 / 0 |
| 16 | Check interval for params 5–8 | 1–255 min, default 15 | Only affects inert alarm-group checks, not real reporting — user doesn't need this forced to 1 | 15 (left at default intentionally) |
| 64 | Temperature unit | 1=C, 2=F | n/a | 1 (Celsius) |
| 92 | Battery Calibration Check | write-only trigger | fire opportunistically for a truer battery reading | never triggered |
| Wake Up Interval (CC 132) | Governs flush of queued controller→device commands only — **does NOT govern autonomous sensor reports** (Param 4 does that, independently) | Device-reported hard floor via live Wake Up Interval Capabilities Report | **3600s is the real hardware minimum** — confirmed via UI-displayed min AND a live `Set(120)` that returned explicit `Fail` | 3600s |

Associations (confirmed correct and stable across every re-check so far):
- Group 1 (Lifeline) → `[1]`
- Group 6 (Air Temperature / Multilevel) → `[1]`
- Groups 2–5 (High/Low Temp/Humidity alarms) → empty by design, not a bug

## What happened to the config (important!)
On 2026-11-05, a watcher was armed to test whether our aggressive reporting settings (Params 1/2/3/4) were contributing to battery brownout, by dialing them back to Param1=5, Param2=5, Param3=5, Param4=300, Param16=15. The user decided against this test almost immediately ("leave tx frequency high") and the watcher was stopped — but its "initial attempt" apparently fired against a real check-in in the brief window before cancellation, and the loosened values were actually written and confirmed. A follow-up watcher to restore the floor values (1/1/1/60) was armed but never got a chance to fire before that session ended (no check-in happened in time), so **the loosened config has been sitting live on the device since 2026-11-05**, unnoticed until this re-check on 2026-11-17.

**Lesson learned:** a watcher's "initial attempt" can fire and succeed in the seconds between arming and a cancel instruction — don't assume "I stopped it quickly" means "nothing was written." Always re-verify live config at the start of a new session rather than trusting the last-known values from a prior session's summary.

## Standing instructions for next session
1. User wants max communication frequency restored: Param 1=1, Param 2=1, Param 3=1, Param 4=60. (Param 16 intentionally left at 15 — it only affects inert alarm-group checks.)
2. Wake Up Interval cannot go below 3600s — confirmed hardware floor, don't retry.
3. A watcher script for this exact restore job already exists this session at:
   `/tmp/claude-1000/-home-turbohoje/edc0d97d-0155-4b85-a25a-b46f2bc4bf2c/scratchpad/watch_and_restore_highfreq.py`
   (pass `--battery-cal` as an arg to also trigger Param 92 when the device wakes — awaiting user's go-ahead on this)
   Note: scratchpad paths are session-specific and get cleared, so this file will likely need to be rewritten in a fresh session — the logic is simple and fully described above if it needs to be recreated.
4. User said they'll try powering the sensor on again "in a few hours" — no watcher is currently armed. Re-arm (background bash + Monitor live tail) when they say they're about to power it on.
5. Always re-run `node_check.py --node 11` at the start of any new attempt to see true current state before assuming anything from prior notes.

## Useful commands
```bash
cd /home/turbohoje/lapse-pi/pi/temperature

# Full config dump
docker compose run --no-deps --rm zwave-exporter python node_check.py --node 11 --url ws://zwave-js-ui:3000

# Current exported metrics
curl -s http://localhost:9100/metrics | grep 'node_id="11"'

# Raw serial/protocol log, filtered to node 11 traffic only
docker exec zwave-js-ui sh -c "grep -n 'ode 011\]' /usr/src/app/store/logs/zwavejs_current.log" | tail -n 40

# Live tail while waiting for a check-in
docker exec zwave-js-ui sh -c "tail -F -n0 /usr/src/app/store/logs/zwavejs_current.log" | grep --line-buffered -E "Node 011"
```
