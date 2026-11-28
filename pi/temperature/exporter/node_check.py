#!/usr/bin/env python3
"""
node_check.py — Inspect and configure a Z-Wave node.

Usage:
  # Read-only — show current state
  python node_check.py --node 11 --url ws://zwave-js-ui:3000

  # Queue writes (applied on next wakeup)
  python node_check.py --node 11 --url ws://zwave-js-ui:3000 \\
      --wakeup 3600 --set 1=1 --set 4=3600
"""

import argparse
import asyncio
import sys
import time
from datetime import datetime

import aiohttp
from zwave_js_server.client import Client


def fmt_ts(raw) -> str:
    try:
        if isinstance(raw, (int, float)):
            return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(raw / 1000))
        if isinstance(raw, str):
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    except Exception:
        pass
    return str(raw) if raw is not None else "?"


async def run(url: str, node_id: int, writes: dict[int, int], wakeup: int | None, dry_run: bool) -> None:
    async with aiohttp.ClientSession() as session:
        async with Client(url, session) as client:
            await client.connect()

            driver_ready = asyncio.Event()
            listen_task = asyncio.create_task(client.listen(driver_ready))
            await asyncio.wait_for(driver_ready.wait(), timeout=15)

            controller = client.driver.controller
            node = controller.nodes.get(node_id)
            if node is None:
                print(f"Node {node_id} not found. Known nodes: {sorted(controller.nodes)}")
                listen_task.cancel()
                return

            # ── Node summary ──────────────────────────────────────────────────
            dc = node.device_config
            print(f"\n{'─'*60}")
            print(f"Node {node_id}: {dc.manufacturer if dc else '?'} / {dc.label if dc else '?'}")
            print(f"  Status   : {node.status.name}")
            print(f"  Interview: {node.interview_stage}")

            # wakeup interval
            wakeup_val = None
            for v in node.values.values():
                if v.command_class == 0x84 and v.property_ == "wakeUpInterval":
                    wakeup_val = v
                    interval = v.value or 0
                    print(f"  Wakeup   : {interval}s  ({interval / 3600:.1f} hr)")
                    break

            # ── Sensor values (CC 49) ─────────────────────────────────────────
            print(f"\n{'─'*60}")
            print("Sensor values (CC 49):")
            for v in sorted(node.values.values(), key=lambda x: str(x.property_)):
                if v.command_class == 49 and v.property_key is None:
                    unit = getattr(v.metadata, "unit", "") or ""
                    print(f"  {str(v.property_):25s}  {str(v.value):10}  {unit}")

            # ── Configuration parameters (CC 112) ─────────────────────────────
            print(f"\n{'─'*60}")
            print("Configuration parameters (CC 112):")
            config_vals: dict[int, object] = {}
            for v in sorted(node.values.values(),
                            key=lambda x: x.property_ if isinstance(x.property_, int) else 999):
                if v.command_class != 112:
                    continue
                if v.property_key is not None:
                    continue
                if not isinstance(v.property_, int):
                    continue
                config_vals[v.property_] = v
                meta = v.metadata
                label = getattr(meta, "label", f"param #{v.property_}") or f"param #{v.property_}"
                unit = getattr(meta, "unit", "") or ""
                default = getattr(meta, "default", None)
                flag = "  ← non-default" if v.value != default else ""
                print(f"  Param {v.property_:3d}: {str(v.value):10} {unit:<20} [{label}]{flag}")

            if not writes and wakeup is None:
                print(f"\nNo writes requested. Use --set PARAM=VALUE or --wakeup SECONDS.")
                listen_task.cancel()
                return

            # ── Queue writes ──────────────────────────────────────────────────
            print(f"\n{'─'*60}")
            print(f"{'DRY RUN — ' if dry_run else ''}Queuing writes for node {node_id}:")

            if wakeup is not None:
                current = wakeup_val.value if wakeup_val else "?"
                print(f"  Wakeup interval: {current}s → {wakeup}s", end="  ", flush=True)
                if not dry_run:
                    if wakeup_val is None:
                        print("[SKIP — wakeUpInterval value not found]")
                    else:
                        await node.async_set_value(wakeup_val.value_id, wakeup)
                        print("[QUEUED]")
                else:
                    print("[dry-run]")

            for param, new_value in writes.items():
                v = config_vals.get(param)
                label = (getattr(v.metadata, "label", None) if v else None) or f"param #{param}"
                current = v.value if v else "?"
                print(f"  Param {param:3d} ({label}): {current} → {new_value}", end="  ", flush=True)
                if not dry_run:
                    if v is None:
                        print("[SKIP — param not found]")
                    else:
                        await node.async_set_value(v.value_id, new_value)
                        print("[QUEUED]")
                else:
                    print("[dry-run]")

            listen_task.cancel()
            print("\nDone. Changes queued — will apply on next wakeup.")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="ws://localhost:3001")
    parser.add_argument("--node", type=int, default=11)
    parser.add_argument("--set", action="append", metavar="PARAM=VALUE", dest="sets",
                        help="Queue a config param write, e.g. --set 4=3600 (repeatable)")
    parser.add_argument("--wakeup", type=int, metavar="SECONDS",
                        help="Set wakeup interval (CC 132)")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    writes: dict[int, int] = {}
    for item in (args.sets or []):
        try:
            p, v = item.split("=", 1)
            writes[int(p)] = int(v)
        except ValueError:
            print(f"Bad --set value: {item!r}  (expected PARAM=VALUE)", file=sys.stderr)
            sys.exit(1)

    asyncio.run(run(args.url, args.node, writes, args.wakeup, args.dry_run))


if __name__ == "__main__":
    main()
