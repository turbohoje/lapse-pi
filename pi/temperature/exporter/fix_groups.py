#!/usr/bin/env python3
"""
fix_groups.py — Check and fix association groups for node 11 (ZWA039).

Adds node 1 (controller) to groups 2 (temperature) and 3 (humidity)
so the sensor sends threshold-triggered reports directly to the controller.

Usage:
    python fix_groups.py [--url ws://localhost:3000] [--dry-run]
"""

import argparse
import asyncio
import logging

import aiohttp
from zwave_js_server.client import Client
from zwave_js_server.model.association import AssociationAddress

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("fix_groups")

TARGET_NODE = 11
CONTROLLER_NODE = 1
# Group 6 = Air Temperature (Multilevel) — sends threshold-triggered sensor reports
# Groups 2-5 = alarm groups (High/Low temp, High/Low humidity)
GROUPS_TO_FIX = {6: "Multilevel sensor reports"}


async def run(url: str, dry_run: bool) -> None:
    async with aiohttp.ClientSession() as session:
        async with Client(url, session) as client:
            await client.connect()
            log.info("Connected — zwave-js-server %s", client.version)

            driver_ready = asyncio.Event()
            listen_task = asyncio.create_task(client.listen(driver_ready))
            await asyncio.wait_for(driver_ready.wait(), timeout=10)

            controller = client.driver.controller
            node = controller.nodes.get(TARGET_NODE)
            if node is None:
                log.error("Node %d not found", TARGET_NODE)
                listen_task.cancel()
                return

            source = AssociationAddress(controller=controller, node_id=TARGET_NODE)
            ctrl_addr = AssociationAddress(controller=controller, node_id=CONTROLLER_NODE)

            log.info("Fetching association groups for node %d…", TARGET_NODE)
            groups = await controller.async_get_association_groups(source)
            current = await controller.async_get_associations(source)

            print(f"\n── Association groups for node {TARGET_NODE} ──────────────────────")
            for gid in sorted(groups):
                g = groups[gid]
                members = [a.node_id for a in current.get(gid, [])]
                label = getattr(g, 'label', '') or getattr(g, 'name', '') or ''
                print(f"  Group {gid}: [{', '.join(str(m) for m in members) or 'empty'}]  ({label})")
            print()

            for gid, name in GROUPS_TO_FIX.items():
                members = [a.node_id for a in current.get(gid, [])]
                if CONTROLLER_NODE in members:
                    log.info("Group %d (%s): node 1 already present — skipping", gid, name)
                else:
                    if dry_run:
                        log.info("[DRY RUN] Would add node 1 to group %d (%s)", gid, name)
                    else:
                        log.info("Adding node 1 to group %d (%s)…", gid, name)
                        await controller.async_add_associations(source, gid, [ctrl_addr])
                        log.info("Done — queued for delivery on next wakeup")

            if not dry_run:
                print("\nTriple-press the tamper button on the sensor to wake it")
                print("and apply the group changes.\n")

                # Verify
                log.info("Re-fetching associations to verify…")
                updated = await controller.async_get_associations(source)
                print("── Updated groups ──────────────────────────────────────────────")
                for gid in sorted(groups):
                    members = [a.node_id for a in updated.get(gid, [])]
                    label = getattr(groups[gid], 'label', '') or getattr(groups[gid], 'name', '') or ''
                    print(f"  Group {gid}: [{', '.join(str(m) for m in members) or 'empty'}]  ({label})")
                print()

            listen_task.cancel()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="ws://zwave-js-ui:3000")
    parser.add_argument("--dry-run", action="store_true", help="Show what would change without applying")
    args = parser.parse_args()
    asyncio.run(run(args.url, args.dry_run))


if __name__ == "__main__":
    main()
