# AI-NOTICE:Schema-Version=0.1
# AI-NOTICE:Copyright-Holder=Transcend Spectrum Inc.
# AI-NOTICE:License=LGPL-3.0-only
# AI-NOTICE:Project=genasis
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from middlewared.plugins.apps.nextcloud34_reconcile import (
    ReconcileIdentityError, generation_digest, require_catalog_identity,
    resolve_custom_apps_host_path, select_nextcloud_container, write_private_receipt,
)


class Nextcloud34ReconcileTests(unittest.TestCase):
    def app(self):
        return {
            "id": "nextcloud", "custom_app": False, "version": "1.2.7", "state": "RUNNING",
            "metadata": {"name": "nextcloud", "train": "genasis-nextcloud34", "version": "1.2.7"},
            "active_workloads": {"container_details": [
                {"id": "a" * 64, "service_name": "nextcloud", "state": "running",
                 "image": "example@sha256:123", "volume_mounts": []},
            ]},
        }

    def test_only_exact_catalog_identity_passes(self):
        require_catalog_identity(self.app())
        for change in ({"custom_app": True}, {"version": "1.2.8"}, {"state": "STOPPED"}):
            app = self.app() | change
            with self.assertRaises(ReconcileIdentityError):
                require_catalog_identity(app)
        app = self.app()
        app["metadata"]["train"] = "stable"
        with self.assertRaises(ReconcileIdentityError):
            require_catalog_identity(app)

    def test_container_is_unique_running_and_locked(self):
        app = self.app()
        self.assertEqual(select_nextcloud_container(app, "example@sha256:123")["id"], "a" * 64)
        app["active_workloads"]["container_details"].append(app["active_workloads"]["container_details"][0].copy())
        with self.assertRaisesRegex(ReconcileIdentityError, "ambiguous"):
            select_nextcloud_container(app, "example@sha256:123")

    def test_mount_uses_most_specific_and_rejects_indirect(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "nextcloud"
            custom = root / "custom_apps"
            custom.mkdir(parents=True)
            container = {"volume_mounts": [
                {"destination": "/var/www/html", "source": str(root)},
                {"destination": "/var/www/html/custom_apps", "source": str(custom)},
            ]}
            with patch("middlewared.plugins.apps.nextcloud34_reconcile.os.path.normpath", side_effect=lambda value: value), patch(
                "middlewared.plugins.apps.nextcloud34_reconcile.os.path.realpath", side_effect=lambda value: str(value)
            ):
                with self.assertRaisesRegex(ReconcileIdentityError, "canonical"):
                    resolve_custom_apps_host_path(container)
            container["volume_mounts"][1]["source"] = "/mnt/nc34/custom_apps"
            with patch("middlewared.plugins.apps.nextcloud34_reconcile.Path.is_dir", return_value=True), patch(
                "middlewared.plugins.apps.nextcloud34_reconcile.os.path.realpath", return_value="/mnt/nc34/custom_apps"
            ):
                self.assertEqual(resolve_custom_apps_host_path(container), "/mnt/nc34/custom_apps")
            with patch("middlewared.plugins.apps.nextcloud34_reconcile.Path.is_dir", return_value=True), patch(
                "middlewared.plugins.apps.nextcloud34_reconcile.os.path.realpath", return_value="/mnt/other"
            ):
                with self.assertRaisesRegex(ReconcileIdentityError, "indirect"):
                    resolve_custom_apps_host_path(container)

    def test_generation_and_private_receipt(self):
        identity = {
            "app_name": "nextcloud", "train": "genasis-nextcloud34", "chart_version": "1.2.7",
            "deployment_lock_sha256": "a" * 64, "catalog_package_sha256": "b" * 64,
            "config_sha256": "c" * 64, "common_image_digest": "d" * 64,
        }
        self.assertEqual(len(generation_digest(identity)), 64)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "genasis-nextcloud34-reconcile.json"
            write_private_receipt(path, {"state": "pending", "generation": generation_digest(identity)})
            self.assertEqual(json.loads(path.read_text())["state"], "pending")
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            write_private_receipt(path, {"state": "qualified", "generation": generation_digest(identity)})
            self.assertEqual(json.loads(path.read_text())["state"], "qualified")
