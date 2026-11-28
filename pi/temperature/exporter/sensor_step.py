#!/usr/bin/env python3
"""
sensor_step.py — Run one step of the sensor setup.

Steps:
  exclude   — put controller in exclusion mode, wait for removal (45s)
  force     — force-remove node 11 without needing the physical device
  include   — put controller in insecure inclusion mode, wait for pairing (60s)
  dump      — print all values for the newly paired node
  configure — set param 4 = 3600, add node 1 to group 6

Usage:
  python sensor_step.py <step> [--node NODE_ID] [--url URL]
"""

import argparse
import asyncio
import logging

import aiohttp
from zwave_js_server.client import Client
from zwave_js_server.model.controller import InclusionStrategy
from zwave_js_server.model.association import AssociationAddress

logging.basicConfig(level=logging.WARNING)


async def connect(url):
    session = aiohttp.ClientSession()
    client = Client(url, session)
    await client.connect()
    driver_ready = asyncio.Event()
    listen_task = asyncio.create_task(client.listen(driver_ready))
    await asyncio.wait_for(driver_ready.wait(), timeout=10)
    return session, client, listen_task


async def step_exclude(url, timeout=45):
    print(f"Starting exclusion mode ({timeout}s)...")
    session, client, listen_task = await connect(url)
    controller = client.driver.controller

    removed = asyncio.Event()
    removed_id = {}

    def on_removed(event):
        nid = event.get("node") and event["node"].node_id
        removed_id["id"] = nid
        removed.set()

    controller.on("node removed", on_removed)
    await controller.async_begin_exclusion()

    try:
        await asyncio.wait_for(removed.wait(), timeout=timeout)
        print(f"✓ Node {removed_id.get('id')} removed successfully.")
    except asyncio.TimeoutError:
        print("✗ Timed out — no device excluded. Run 'force' if node 11 still exists.")
    finally:
        await controller.async_stop_exclusion()
        listen_task.cancel()
        await session.close()


async def step_force(url, node_id):
    print(f"Force-removing node {node_id}...")
    session, client, listen_task = await connect(url)
    controller = client.driver.controller
    node = controller.nodes.get(node_id)
    if node is None:
        print(f"Node {node_id} not found — already gone.")
    else:
        await controller.async_remove_failed_node(node)
        print(f"✓ Node {node_id} force-removed.")
    listen_task.cancel()
    await session.close()


async def step_include(url, timeout=60):
    print(f"Starting insecure inclusion mode ({timeout}s)...")
    session, client, listen_task = await connect(url)
    controller = client.driver.controller

    added_event = asyncio.Event()
    added_node = {}

    def on_added(event):
        node = event["node"]
        added_node["node"] = node
        added_event.set()

    def on_failed(event):
        print(f"Inclusion failed event: {event}")

    controller.on("node added", on_added)
    controller.on("inclusion failed", on_failed)
    await controller.async_begin_inclusion(InclusionStrategy.INSECURE)

    try:
        await asyncio.wait_for(added_event.wait(), timeout=timeout)
        node = added_node["node"]
        print(f"✓ Node {node.node_id} paired — waiting 10s for interview...")
        await asyncio.sleep(10)
        print(f"✓ Done. Node ID = {node.node_id}")
    except asyncio.TimeoutError:
        print("✗ Timed out — no device paired.")
    finally:
        await controller.async_stop_inclusion()
        listen_task.cancel()
        await session.close()


async def step_dump(url, node_id):
    session, client, listen_task = await connect(url)
    controller = client.driver.controller
    node = controller.nodes.get(node_id)
    if node is None:
        print(f"Node {node_id} not found.")
    else:
        print(f"\nValues for node {node_id}:")
        for val in sorted(node.values.values(), key=lambda v: (v.command_class, str(v.property_))):
            if val.command_class in (49, 112, 128, 132, 133):
                unit = getattr(val.metadata, "unit", "") or ""
                print(f"  cc={val.command_class:3d}  prop={str(val.property_):30s}"
                      f"  key={str(val.property_key):5s}  value={val.value}  {unit}")
    listen_task.cancel()
    await session.close()


async def step_configure(url, node_id):
    session, client, listen_task = await connect(url)
    controller = client.driver.controller
    node = controller.nodes.get(node_id)
    if node is None:
        print(f"Node {node_id} not found.")
        listen_task.cancel()
        await session.close()
        return

    # Param 4 = auto-report interval
    cfg = next((v for v in node.values.values()
                if v.command_class == 112 and v.property_ == 4 and v.property_key is None), None)
    if cfg:
        print(f"Param 4: {cfg.value}s → setting to 3600s")
        await node.async_set_value(cfg.value_id, 3600)
        print("✓ Param 4 queued.")
    else:
        print("⚠  Param 4 not found — interview may be incomplete.")

    # Group 6 = multilevel sensor reports
    source = AssociationAddress(controller=controller, node_id=node_id)
    ctrl_addr = AssociationAddress(controller=controller, node_id=1)
    try:
        current = await controller.async_get_associations(source)
        groups = await controller.async_get_association_groups(source)
        members_6 = [a.node_id for a in current.get(6, [])]
        if 1 in members_6:
            print("Group 6: node 1 already present.")
        else:
            await controller.async_add_associations(source, 6, [ctrl_addr])
            print("✓ Node 1 added to group 6 — queued.")

        print("\nFinal association groups:")
        updated = await controller.async_get_associations(source)
        for gid in sorted(groups):
            m = [a.node_id for a in updated.get(gid, [])]
            label = getattr(groups[gid], 'label', '') or ''
            print(f"  Group {gid}: [{', '.join(str(x) for x in m) or 'empty'}]  ({label})")
    except Exception as e:
        print(f"⚠  Association error: {e}")

    listen_task.cancel()
    await session.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=["exclude", "force", "include", "dump", "configure"])
    parser.add_argument("--node", type=int, default=11)
    parser.add_argument("--url", default="ws://zwave-js-ui:3000")
    args = parser.parse_args()

    steps = {
        "exclude": lambda: step_exclude(args.url),
        "force": lambda: step_force(args.url, args.node),
        "include": lambda: step_include(args.url),
        "dump": lambda: step_dump(args.url, args.node),
        "configure": lambda: step_configure(args.url, args.node),
    }
    asyncio.run(steps[args.step]())


if __name__ == "__main__":
    main()
