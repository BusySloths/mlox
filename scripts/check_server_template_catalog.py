#!/usr/bin/env python3
"""Exercise server template discovery/add using an isolated encrypted project.

Run with the project's Python environment. No SSH or external infrastructure
is used: both templates instantiate the virtual connector backend. --baseline
records the pre-fix catalog-ID failures instead of requiring successful adds.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


PLUGIN_ID = "t7-isolated-connector"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="mlox-catalog-check-") as temporary:
        root = Path(temporary)
        # A local distribution fixture makes importlib.metadata discover a real
        # entry point in each fresh CLI subprocess, without installing anything.
        (root / "catalog_fixture.py").write_text('''
from mlox.config import BuildConfig, ServiceConfig

def server_plugin():
    return ServiceConfig(
        id="t7-isolated-connector", name="Isolated connector", version="1.0",
        maintainer="test", description="Local catalog test fixture",
        description_short="Local fixture", links={},
        build=BuildConfig(
            class_name="mlox.servers.connector.virtual.VirtualConnectorServer",
            params={"ip": "${MLOX_IP}", "root": "local", "root_pw": ""},
        ),
    )
''')
        metadata = root / "catalog_fixture-1.0.dist-info"
        metadata.mkdir()
        (metadata / "METADATA").write_text("Metadata-Version: 2.1\nName: catalog-fixture\nVersion: 1.0\n")
        (metadata / "entry_points.txt").write_text(
            "[mlox.server_plugins]\nfixture = catalog_fixture:server_plugin\n"
        )
        env = dict(os.environ)
        for key in ("MLOX_ALLOW_PLAINTEXT_SQLITE", "MLOX_PROJECT_PATH", "MLOX_PROJECT_NAME", "MLOX_PROJECT_PASSWORD"):
            env.pop(key, None)
        env.update(
            PYTHONPATH=os.pathsep.join((str(args.source.resolve()), str(root))),
            XDG_CONFIG_HOME=str(root), XDG_STATE_HOME=str(root),
        )

        def cli(*command: str, expected: int = 0) -> dict:
            result = subprocess.run(
                [sys.executable, "-c", "from mlox.cli import app; app()", "--output", "json", *command],
                cwd=root, env=env, text=True, capture_output=True, timeout=60,
            )
            payload = json.loads(result.stdout)
            assert result.returncode == expected, (command, payload, result.stderr)
            assert payload["success"] == (expected == 0), payload
            return payload

        cli("project", "new", str(root / "project"), "--password", "isolated-test-password")
        env.update(MLOX_PROJECT_PATH=str(root / "project.mlox"), MLOX_PROJECT_PASSWORD="isolated-test-password")
        configs = cli("server", "templates")["data"]["configs"]
        assert {"connector-server", PLUGIN_ID} <= {config["id"] for config in configs}
        print("PASS: built-in and isolated entry-point plugin IDs are discoverable")

        def add(template: str, host: str, expected: int = 0) -> dict:
            return cli("server", "add", "--server-template", template,
                       "--ip", host, "--root-pw", "unused-local-password", expected=expected)

        if args.baseline:
            for template in ("connector-server", PLUGIN_ID):
                # The pre-fix CLI transforms catalog IDs into nonexistent Ubuntu
                # paths. The old mutation wrapper reports the file error as 1.
                add(template, "baseline-local", expected=1)
                print(f"BASELINE: listed catalog ID {template} cannot be added")
            assert not cli("server", "list")["data"]["servers"]
            return

        add("connector-server", "builtin-local")
        add(PLUGIN_ID, "plugin-local")
        add("connector/mlox-server.connector.yaml", "legacy-path-local")
        add("no-such-template", "missing-local", expected=3)
        add("postgres-16-bullseye-docker", "service-local", expected=3)
        add("connector-server", "builtin-local", expected=4)
        rows = cli("server", "list")["data"]["servers"]
        actual = {row["ip"]: row["service_config_id"] for row in rows}
        assert len(rows) == 3 and actual == {
            "builtin-local": "connector-server",
            "plugin-local": PLUGIN_ID,
            "legacy-path-local": "connector-server",
        }, rows
        print("PASS: built-in ID, plugin ID without a path, and legacy path register and reload")
        print("PASS: unknown/service IDs and duplicate registration fail without extra servers")
        print("All checks used SQLCipher encryption and virtual backends; no SSH was used.")


if __name__ == "__main__":
    main()
