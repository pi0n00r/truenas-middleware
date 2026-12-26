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
    ReconcileIdentityError, build_manifest, expected_runtime_image, generation_digest, reconcile_once, require_catalog_identity,
    resolve_custom_apps_host_path, select_nextcloud_container, write_private_receipt,
)


class Nextcloud34ReconcileTests(unittest.TestCase):
    def app(self):
        return {
            "id": "nextcloud", "custom_app": False, "version": "1.2.8", "state": "RUNNING",
            "metadata": {"name": "genasis-nextcloud34", "train": "stable", "version": "1.2.8"},
            "active_workloads": {"container_details": [
                {"id": "a" * 64, "service_name": "nextcloud", "state": "running",
                 "image": "example@sha256:123", "volume_mounts": []},
            ]},
        }

    def test_ocr_runtime_identity_matches_pinned_chart_render(self):
        image = ("ghcr.io/pi0n00r/nextcloud-fpm:34.0.7-fpm-7f943c50@sha256:"
                 "671ec32a8ad28325fe7097b18b7f92d021e105617b05b72528804334bcbe0b79")
        plain = {"nextcloud": {"build": {"tesseract_languages": []}}}
        self.assertEqual(expected_runtime_image(plain, image), (image, None))
        plain["nextcloud"]["build"]["tesseract_languages"] = ["eng"]
        configured, dockerfile = expected_runtime_image(plain, image)
        self.assertEqual(configured, "ix-ghcr.io/pi0n00r/nextcloud-fpm:34.0.7-fpm-7f943c50_"
                         "341526d43118a3cb67daa9676a4cdb0a866de68b19783d7caa59a209cca6e8fb")
        self.assertEqual(dockerfile, "341526d43118a3cb67daa9676a4cdb0a866de68b19783d7caa59a209cca6e8fb")
        plain["nextcloud"]["build"]["tesseract_languages"] = ["eng;rm"]
        with self.assertRaisesRegex(ReconcileIdentityError, "invalid"):
            expected_runtime_image(plain, image)

    def test_only_exact_catalog_identity_passes(self):
        require_catalog_identity(self.app())
        for change in ({"custom_app": True}, {"version": "1.2.7"}, {"state": "STOPPED"}):
            app = self.app() | change
            with self.assertRaises(ReconcileIdentityError):
                require_catalog_identity(app)
        app = self.app()
        app["metadata"]["train"] = "community"
        with self.assertRaises(ReconcileIdentityError):
            require_catalog_identity(app)
        app = self.app()
        app["metadata"]["name"] = "nextcloud"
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

    def test_manifest_uses_recipe_bound_script_and_exact_runtime(self):
        import hashlib
        import yaml
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            package = source / "trains/stable/genasis-nextcloud34/1.2.8"
            package.mkdir(parents=True)
            (package / "app.yaml").write_text("train: stable\n")
            xml = source / "extras/context_agent/2.13.0/info.xml"
            xml.parent.mkdir(parents=True)
            xml.write_text("<info/>")
            scripts = {}
            for name in ("reconcile_nc34.py", "provision_apps.py", "provision_context_agent.py"):
                path = source / name
                path.write_text("# reviewed " + name + "\n")
                scripts[name] = hashlib.sha256(path.read_bytes()).hexdigest()
            (source / "app-packages.lock.yaml").write_text(yaml.safe_dump({
                "context_agent": {"image": "registry/context:2.13.0@sha256:" + "a" * 64},
            }))
            image = "registry/nextcloud:34@sha256:" + "b" * 64
            (source / "deployment.lock.yaml").write_text(yaml.safe_dump({
                "schema": 1, "status": "selected", "nextcloud": {"image": image},
                "host_reconciler": {"scripts": scripts},
                "catalog": {"package_path": "trains/stable/genasis-nextcloud34/1.2.8",
                            "package_sha256": "c" * 64},
            }))
            html = root / "html"
            (html / "custom_apps").mkdir(parents=True)
            cache = root / "cache"
            cache.mkdir()
            app = self.app()
            container = app["active_workloads"]["container_details"][0]
            container["image"] = image
            container["volume_mounts"] = [{"destination": "/var/www/html", "source": str(html)}]
            lock_hash = hashlib.sha256((source / "deployment.lock.yaml").read_bytes()).hexdigest()
            with patch("middlewared.plugins.apps.nextcloud34_reconcile.resolve_custom_apps_host_path", return_value=str(html / "custom_apps")):
                manifest = build_manifest(app, {"nextcloud": {"build": {"tesseract_languages": []}}}, source, cache, lock_hash, require_root=False)
            self.assertEqual(manifest["app_dir"], str(html / "custom_apps"))
            self.assertEqual(manifest["common_image_digest"], "b" * 64)
            self.assertEqual(manifest["generation_sha256"], generation_digest({
                key: manifest[key] for key in (
                    "app_name", "train", "chart_version", "deployment_lock_sha256",
                    "catalog_package_sha256", "config_sha256", "common_image_digest",
                )
            }))
            with self.assertRaisesRegex(ReconcileIdentityError, "reviewed recipe digest"):
                build_manifest(app, {"nextcloud": {"build": {"tesseract_languages": []}}}, source, cache, "0" * 64, require_root=False)
            (source / "provision_apps.py").write_text("# tampered\n")
            with self.assertRaisesRegex(ReconcileIdentityError, "reviewed lock"):
                build_manifest(app, {"nextcloud": {"build": {"tesseract_languages": []}}}, source, cache, lock_hash, require_root=False)

    def test_reconcile_persists_pending_and_reconciles_same_generation(self):
        from subprocess import CompletedProcess, TimeoutExpired
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            (source / "app-packages.lock.yaml").write_text(
                "apps:\n  assistant: {version: 3.5.3}\n  calendar: {version: 6.7.2}\n"
                "  calendar_dashboard: {version: 0.1.0}\n  deck: {version: 1.18.7}\n"
                "  notify_push: {version: 1.5.1}\n  bridgette: {version: 0.5.3}\n"
            )
            receipt = root / "genasis-nextcloud34-reconcile.json"
            manifest = {"generation_sha256": "a" * 64, "config_sha256": "b" * 64,
                        "configured_image": "example@sha256:" + "d" * 64, "dockerfile_sha256": None,
                        "catalog_package_sha256": "c" * 64, "common_image_digest": "d" * 64}
            expected_apps = {"assistant": "3.5.3", "calendar": "6.7.2",
                             "calendar_dashboard": "0.1.0", "deck": "1.18.7",
                             "notify_push": "1.5.1", "bridgette": "0.5.3"}
            def send(command, **kwargs):
                self.assertEqual(json.loads(receipt.read_text())["state"], "pending")
                self.assertEqual(os.stat(receipt).st_mode & 0o777, 0o600)
                mode = command[-1]
                result = {"schema": 1, "generation_sha256": manifest["generation_sha256"],
                          "mode": mode, "nextcloud_version": "34.0.7", "chart_version": "1.2.8",
                          "configured_image": manifest["configured_image"],
                          "dockerfile_sha256": None, "container_image_id": "sha256:" + "e" * 64,
                          "config_sha256": manifest["config_sha256"],
                          "catalog_package_sha256": manifest["catalog_package_sha256"],
                          "common_image_digest": manifest["common_image_digest"],
                          "context_agent_network_id": "e" * 64,
                          "context_agent_version": "2.13.0", "php_apps": expected_apps}
                return CompletedProcess(command, 0, stdout=json.dumps(result))
            with patch("middlewared.plugins.apps.nextcloud34_reconcile.build_manifest", return_value=manifest), patch(
                "middlewared.plugins.apps.nextcloud34_reconcile.subprocess.run", side_effect=send
            ) as run:
                first = reconcile_once(self.app(), {}, source, root, receipt, "f" * 64,
                                       "install_missing", require_root=False)
                self.assertEqual(first["state"], "qualified")
                self.assertEqual(run.call_args.args[0][-1], "install_missing")
                write_private_receipt(receipt, {"state": "pending", "generation": manifest["generation_sha256"]})
                second = reconcile_once(self.app(), {}, source, root, receipt, "f" * 64,
                                        "install_missing", require_root=False)
                self.assertEqual(second["mode"], "verify")
                self.assertEqual(run.call_args.args[0][-1], "verify")
                write_private_receipt(receipt, {"state": "failed", "generation": manifest["generation_sha256"]})
                reconcile_once(self.app(), {}, source, root, receipt, "f" * 64,
                               "install_missing", require_root=False)
                self.assertEqual(run.call_args.args[0][-1], "verify")
                write_private_receipt(receipt, {"state": "pending", "generation": "0" * 64})
                with self.assertRaisesRegex(ReconcileIdentityError, "unresolved"):
                    reconcile_once(self.app(), {}, source, root, receipt, "f" * 64,
                                   "install_missing", require_root=False)
                self.assertEqual(run.call_count, 3)
                write_private_receipt(receipt, {"state": "pending", "generation": manifest["generation_sha256"]})
                with patch("middlewared.plugins.apps.nextcloud34_reconcile.subprocess.run",
                           side_effect=TimeoutExpired("host", 1)):
                    with self.assertRaises(TimeoutExpired):
                        reconcile_once(self.app(), {}, source, root, receipt, "f" * 64,
                                       "install_missing", require_root=False)
                self.assertEqual(json.loads(receipt.read_text())["state"], "pending")

    def test_generation_and_private_receipt(self):
        identity = {
            "app_name": "nextcloud", "train": "stable", "chart_version": "1.2.8",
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
