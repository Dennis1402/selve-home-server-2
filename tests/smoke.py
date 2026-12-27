"""Start a complete Home Assistant with the integration, and look at the result.

The test helpers appear some time after each Home Assistant release. This script
needs none of them, so it can check the newest version. Run it from the root of
the repository with ``python -m tests.smoke``.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import shutil
import signal
import sys
import tempfile
from typing import Any

from tests.gateway import MAC, PASSWORD, Gateway

DOMAIN = "selve_home_server"
START_TIMEOUT = 240
EXPECTED = {
    f"{MAC}_cm_0000006d",
    f"{MAC}_cm_0000006d_position_1",
    f"{MAC}_cm_007fe604",
    f"{MAC}_cm_00d88019_illuminance",
    f"{MAC}_group_cm_00000002",
    f"{MAC}_iv_01",
    f"{MAC}_iv_01_opening_time",
    f"{MAC}_iv_01_position_1",
    f"{MAC}_iv_01_device_type",
}


def write_config(folder: Path, host: str) -> None:
    """Write a configuration with the integration already set up."""
    shutil.copytree(
        f"custom_components/{DOMAIN}", folder / "custom_components" / DOMAIN
    )
    (folder / "configuration.yaml").write_text("logger:\n  default: warning\n")
    now = "2026-01-01T00:00:00+00:00"
    entry: dict[str, Any] = {
        "created_at": now,
        "data": {"host": host, "password": PASSWORD},
        "disabled_by": None,
        "discovery_keys": {},
        "domain": DOMAIN,
        "entry_id": "smoke",
        "minor_version": 1,
        "modified_at": now,
        "options": {},
        "pref_disable_new_entities": False,
        "pref_disable_polling": False,
        "source": "user",
        "subentries": [],
        "title": "SELVE-Home",
        "unique_id": MAC,
        "version": 1,
    }
    storage = folder / ".storage"
    storage.mkdir()
    (storage / "core.config_entries").write_text(
        json.dumps(
            {
                "version": 1,
                "minor_version": 5,
                "key": "core.config_entries",
                "data": {"entries": [entry]},
            }
        )
    )


async def run(folder: Path) -> list[str]:
    """Run Home Assistant and return what is wrong."""
    gateway = Gateway()
    await gateway.server.start_server()
    write_config(folder, gateway.host)
    process = await asyncio.create_subprocess_exec(
        *(sys.executable, "-m", "homeassistant", "--config", str(folder)),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    output = asyncio.create_task(process.communicate())
    for _ in range(START_TIMEOUT):
        await asyncio.sleep(1)
        # The second request comes from regular polling
        if gateway.count("GetStates") >= 2 or output.done():
            break
    if not output.done():
        # Let the start finish, because only then everything is saved
        await asyncio.sleep(20)
    if not output.done():
        process.send_signal(signal.SIGTERM)
    log = (await output)[0].decode(errors="replace")
    await gateway.server.close()
    print(log)

    registry = folder / ".storage" / "core.entity_registry"
    if not registry.exists():
        stored = sorted(file.name for file in registry.parent.iterdir())
        updates = gateway.count("GetStates")
        code = process.returncode
        return [f"No entities. Exit code {code}, {updates} updates, files: {stored}"]
    problems = []
    entities = json.loads(registry.read_text())["data"]["entities"]
    found = {e["unique_id"] for e in entities if e["platform"] == DOMAIN}
    print(f"{len(found)} entities, {gateway.count('GetStates')} updates")
    problems += [f"{key} is missing" for key in sorted(EXPECTED - found)]
    if gateway.count("GetStates") < 2:
        problems.append("the state was not fetched regularly")
    problems += [
        line
        for line in log.splitlines()
        if DOMAIN in line and "has not been tested by Home Assistant" not in line
    ]
    if PASSWORD in log:
        problems.append("the password is in the log")
    return problems


def main() -> int:
    """Print the problems and return the exit code."""
    with tempfile.TemporaryDirectory() as folder:
        problems = asyncio.run(run(Path(folder)))
    for problem in problems:
        print(f"PROBLEM: {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
