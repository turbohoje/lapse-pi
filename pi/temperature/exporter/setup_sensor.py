#!/usr/bin/env python3
"""
setup_sensor.py — Guided remove + re-pair + configure for node 11 (ZWA039).

Drives the full sequence:
  1. Exclude (unpair) existing node
  2. Include insecure (re-pair)
  3. Dump values to confirm sensor types
  4. Set param 4 (auto-report interval) to 3600
  5. Add node 1 to group 6 (multilevel sensor reports)

Usage (run from host):
  docker compose run --no-deps --rm -it \\
    -v $(pwd)/exporter:/scripts \\
    zwave-exporter python /scripts/setup_sensor.py --url ws://zwave-js-ui:3000
"""

import argparse
import asyncio
import logging

import aiohttp
from zwave_js_server.client import Client
from zwave_js_server.model.controller import InclusionStrategy
from zwave_js_server.model.association import AssociationAddress

logging.basicConfig(level=logging.WARNING, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("setup")


def prompt(msg: str) -> None:
    input(f"\n>>> {msg}\n    Press ENTER when done: ")


def banner(msg: str) -> None:
    print(f"\n{'─' * 60}")
    print(f"  {msg}")
    print(f"{'─' * 60}")


async def step_exclude(controller, timeout: int = 45) -> bool:
    banner("STEP 1 — Exclude / unpair existing sensor")
    print("  This puts the controller into exclusion mode.")
    print("  You have 45 seconds to triple-press the tamper button.")
    prompt("Ready? Triple-press the tamper button on the sensor now")

    removed = asyncio.Event()

    def on_removed(event):
        nid = event.get("node") and event["node"].node_id
        print(f"\n  ✓ Node {nid} removed from network.")
        removed.set()

    controller.on("node removed", on_removed)

    ok = await controller.async_begin_exclusion()
    if not ok:
        print("  ✗ Controller refused exclusion — may already be in a mode.")
        return False

    print("  Exclusion mode active — waiting for sensor response…")
    try:
        await asyncio.wait_for(removed.wait(), timeout=timeout)
        return True
    except asyncio.TimeoutError:
        print("  ✗ Timed out — sensor not detected. Continuing anyway.")
        return False
    finally:
        await controller.async_stop_exclusion()
        print("  Exclusion mode stopped.")


async def step_force_remove(controller, node_id: int = 11) -> None:
    node = controller.nodes.get(node_id)
    if node is None:
        print(f"  Node {node_id} not in controller — nothing to force-remove.")
        return
    print(f"  Force-removing node {node_id}…")
    await controller.async_remove_failed_node(node)
    print(f"  ✓ Node {node_id} force-removed.")


async def step_include(controller, timeout: int = 60):
    banner("STEP 2 — Include insecure (re-pair)")
    print("  This puts the controller into inclusion mode for 60 seconds.")
    print("  You have 60 seconds to triple-press the tamper button.")
    prompt("Ready? Triple-press the tamper button on the sensor now")

    added_event = asyncio.Event()
    added_node = {}

    def on_added(event):
        node = event["node"]
        added_node["node"] = node
        print(f"\n  ✓ Node added: id={node.node_id}  name={node.name or '(unnamed)'}")
        added_event.set()

    def on_failed(event):
        print(f"\n  ✗ Inclusion failed: {event}")

    controller.on("node added", on_added)
    controller.on("inclusion failed", on_failed)

    ok = await controller.async_begin_inclusion(InclusionStrategy.INSECURE)
    if not ok:
        print("  ✗ Controller refused inclusion.")
        return None

    print("  Inclusion mode active — waiting for sensor…")
    try:
        await asyncio.wait_for(added_event.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        print("  ✗ Timed out — no device detected.")
        return None
    finally:
        await controller.async_stop_inclusion()
        print("  Inclusion mode stopped.")

    node = added_node.get("node")
    if node:
        print(f"  Waiting 10s for interview to complete…")
        await asyncio.sleep(10)
    return node


async def step_dump_values(node) -> None:
    banner(f"STEP 3 — Values for node {node.node_id}")
    sensor_types = []
    for val in sorted(node.values.values(), key=lambda v: (v.command_class, str(v.property_))):
        cc = val.command_class
        if cc in (49, 128, 112, 132, 133):
            unit = getattr(val.metadata, "unit", "") or ""
            print(f"  cc={cc:3d}  prop={str(val.property_):30s}  "
                  f"propKey={str(val.property_key):5s}  value={val.value}  {unit}")
            if cc == 49:
                sensor_types.append(str(val.property_))
    if sensor_types:
        print(f"\n  Sensor types present: {sensor_types}")
    else:
        print("\n  ⚠  No multilevel sensor values yet — interview may still be running.")


async def step_set_param4(node, value: int = 3600) -> None:
    banner("STEP 4 — Set config param 4 (auto-report interval) to 3600s")
    config_val = None
    for v in node.values.values():
        if v.command_class == 112 and v.property_ == 4 and v.property_key is None:
            config_val = v
            break
    if config_val is None:
        print("  ⚠  Param 4 not found — interview may be incomplete. Skipping.")
        return
    print(f"  Param 4 currently = {config_val.value}s → setting to {value}s")
    await node.async_set_value(config_val.value_id, value)
    print(f"  ✓ Queued — will apply on next wakeup.")


async def step_fix_groups(controller, node) -> None:
    banner("STEP 5 — Add node 1 to Group 6 (multilevel sensor reports)")
    source = AssociationAddress(controller=controller, node_id=node.node_id)
    ctrl_addr = AssociationAddress(controller=controller, node_id=1)

    try:
        current = await controller.async_get_associations(source)
    except Exception as e:
        print(f"  ⚠  Could not fetch associations: {e}")
        return

    members = [a.node_id for a in current.get(6, [])]
    if 1 in members:
        print("  Node 1 already in Group 6 — nothing to do.")
    else:
        await controller.async_add_associations(source, 6, [ctrl_addr])
        print("  ✓ Node 1 added to Group 6 — queued for next wakeup.")

    updated = await controller.async_get_associations(source)
    print("\n  Groups after change:")
    groups = await controller.async_get_association_groups(source)
    for gid in sorted(groups):
        m = [a.node_id for a in updated.get(gid, [])]
        label = getattr(groups[gid], 'label', '') or ''
        print(f"    Group {gid}: [{', '.join(str(x) for x in m) or 'empty'}]  ({label})")


async def run(url: str) -> None:
    async with aiohttp.ClientSession() as session:
        async with Client(url, session) as client:
            await client.connect()

            driver_ready = asyncio.Event()
            listen_task = asyncio.create_task(client.listen(driver_ready))
            await asyncio.wait_for(driver_ready.wait(), timeout=10)
            controller = client.driver.controller

            print(f"\n  Connected — {len(controller.nodes)} node(s) known.")

            # Step 1: exclude
            removed = await step_exclude(controller)
            if not removed:
                # If exclude timed out, check if node 9 still exists and force-remove
                if controller.nodes.get(11):
                    ans = input("\n  Node 11 still present. Force-remove it? [y/N]: ").strip().lower()
                    if ans == "y":
                        await step_force_remove(controller, 11)

            await asyncio.sleep(2)

            # Step 2: include
            node = await step_include(controller)
            if node is None:
                print("\n  ✗ Pairing failed — exiting.")
                listen_task.cancel()
                return

            # Step 3: dump values
            await step_dump_values(node)

            # Step 4: set param 4
            await step_set_param4(node)

            # Step 5: fix groups
            await step_fix_groups(controller, node)

            banner("DONE")
            print(f"  Sensor is node {node.node_id}")
            print("  Triple-press tamper to wake sensor and apply queued changes")
            print("  (param 4 = 3600s, group 6 = node 1).")
            print()

            listen_task.cancel()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="ws://zwave-js-ui:3000")
    args = parser.parse_args()
    asyncio.run(run(args.url))


if __name__ == "__main__":
    main()
