# AI-NOTICE:Schema-Version=0.1
# AI-NOTICE:Copyright-Holder=Transcend Spectrum Inc.
# AI-NOTICE:License=LGPL-3.0-only
# AI-NOTICE:Project=genasis
"""Fail-closed identity and durable receipt helpers for the NC34 stable package.

The host provisioner and lifecycle caller are separate, reviewed components. This
module does not register an ExApp or invoke Docker by itself.
"""

import hashlib
import json
import os
import re
from pathlib import Path
import tempfile
import subprocess
import sys
from datetime import datetime, timezone
from uuid import uuid4

import yaml

from .stopped_update import config_digest


TRAIN = "stable"
PACKAGE = "genasis-nextcloud34"
APP = "nextcloud"
CHART_VERSION = "1.2.8"
HTML_ROOT = "/var/www/html"
CUSTOM_APPS = f"{HTML_ROOT}/custom_apps"
RECEIPT_NAME = "genasis-nextcloud34-reconcile.json"


class ReconcileIdentityError(ValueError):
    pass


def require_catalog_identity(app):
    metadata = app.get("metadata")
    if (
        app.get("id") != APP or app.get("custom_app") is not False or
        app.get("version") != CHART_VERSION or not isinstance(metadata, dict) or
        metadata.get("name") != PACKAGE or metadata.get("train") != TRAIN or
        metadata.get("version") != CHART_VERSION
    ):
        raise ReconcileIdentityError("Installed application is not the pinned geNASis NC34 catalog package")
    if app.get("state") != "RUNNING":
        raise ReconcileIdentityError("Nextcloud application is not running")
    return app


def expected_runtime_image(config, locked_image):
    """Reproduce the pinned chart 1.2.8 OCR builder image identity."""
    try:
        languages = config["nextcloud"]["build"]["tesseract_languages"]
    except (KeyError, TypeError) as error:
        raise ReconcileIdentityError("NC34 OCR build configuration is unavailable") from error
    if not isinstance(languages, list):
        raise ReconcileIdentityError("NC34 OCR languages must be a list")
    if not languages:
        return locked_image, None
    if any(not isinstance(lang, str) or not re.fullmatch(r"[A-Za-z0-9_-]{3,7}", lang) for lang in languages):
        raise ReconcileIdentityError("NC34 OCR language code is invalid")
    lines = [f"FROM {locked_image}"]
    lines.append("RUN apt-get update -o APT::Update::Error-Mode=any || "
                 "{ echo 'Failed to update apt cache. Exiting...'; exit 1; }")
    for lang in languages:
        package = "tesseract-ocr-" + lang.replace("_", "-")
        lines.append(f"RUN apt-get install -y --no-install-recommends {package} || "
                     f"{{ echo 'Failed to install [{package}]. Exiting...'; exit 1; }}")
    dockerfile = "\n".join(lines) + "\n"
    digest = hashlib.sha256(dockerfile.encode()).hexdigest()
    return f"ix-{locked_image.split('@', 1)[0]}_{digest}", digest


def select_nextcloud_container(app, locked_image):
    details = app.get("active_workloads", {}).get("container_details", [])
    candidates = [item for item in details if item.get("service_name") == APP]
    if len(candidates) != 1:
        raise ReconcileIdentityError("Nextcloud container identity is ambiguous")
    container = candidates[0]
    if container.get("state") != "running" or container.get("image") != locked_image:
        raise ReconcileIdentityError("Nextcloud container state or image differs from the lock")
    identifier = container.get("id")
    if not isinstance(identifier, str) or len(identifier) != 64 or any(c not in "0123456789abcdef" for c in identifier):
        raise ReconcileIdentityError("Nextcloud container ID is unavailable")
    return container


def resolve_custom_apps_host_path(container):
    mounts = container.get("volume_mounts", [])
    eligible = []
    for mount in mounts:
        destination = mount.get("destination")
        source = mount.get("source")
        if not isinstance(destination, str) or not isinstance(source, str):
            continue
        if CUSTOM_APPS == destination or CUSTOM_APPS.startswith(destination.rstrip("/") + "/"):
            eligible.append((len(destination), destination, source))
    if not eligible:
        raise ReconcileIdentityError("Nextcloud custom_apps has no mounted host source")
    longest = max(item[0] for item in eligible)
    winners = [item for item in eligible if item[0] == longest]
    if len(winners) != 1:
        raise ReconcileIdentityError("Nextcloud custom_apps mount is ambiguous")
    _, destination, source = winners[0]
    path = Path(source) / CUSTOM_APPS[len(destination):].lstrip("/")
    normalized = os.path.normpath(str(path))
    if not normalized.startswith("/mnt/") or normalized != str(path):
        raise ReconcileIdentityError("Nextcloud custom_apps host path is not canonical")
    if not path.is_dir() or os.path.realpath(path) != str(path):
        raise ReconcileIdentityError("Nextcloud custom_apps host path is missing or indirect")
    return str(path)


def generation_digest(identity):
    required = (
        "app_name", "train", "chart_version", "deployment_lock_sha256",
        "catalog_package_sha256", "config_sha256", "common_image_digest",
    )
    if set(identity) != set(required) or any(not isinstance(identity[key], str) or not identity[key] for key in required):
        raise ReconcileIdentityError("Nextcloud reconciliation generation is incomplete")
    if (identity["app_name"], identity["train"], identity["chart_version"]) != (APP, TRAIN, CHART_VERSION):
        raise ReconcileIdentityError("Nextcloud reconciliation generation targets another package")
    payload = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(payload).hexdigest()


def write_private_receipt(path, receipt):
    """Atomically persist a non-secret receipt before/after host-side effects."""
    path = Path(path)
    if path.name != RECEIPT_NAME or not path.parent.is_dir() or path.parent.is_symlink():
        raise ReconcileIdentityError("Nextcloud reconciliation receipt path is invalid")
    if receipt.get("state") not in ("pending", "qualified", "failed"):
        raise ReconcileIdentityError("Nextcloud reconciliation receipt state is invalid")
    data = json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".nextcloud34-reconcile-", delete=False) as stream:
            temporary = Path(stream.name)
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def build_manifest(app, current_config, source_root, cache_dir, trusted_lock_sha256, require_root=True):
    """Bind the runtime manifest to the recipe-reviewed lock and host scripts."""
    require_catalog_identity(app)
    source_root = Path(source_root)
    if source_root.is_symlink() or not source_root.is_dir() or source_root.resolve() != source_root:
        raise ReconcileIdentityError("Pinned NC34 source root is unavailable or indirect")
    if require_root and (source_root.stat().st_uid != 0 or source_root.stat().st_mode & 0o022):
        raise ReconcileIdentityError("Pinned NC34 source root is writable outside root")
    lock_path = source_root / "deployment.lock.yaml"
    app_lock_path = source_root / "app-packages.lock.yaml"
    for path in (lock_path, app_lock_path):
        if not path.is_file() or path.is_symlink() or (require_root and (path.stat().st_uid != 0 or path.stat().st_mode & 0o022)):
            raise ReconcileIdentityError("Pinned NC34 host source is unavailable or not root-owned")
    deployment_bytes = lock_path.read_bytes()
    if hashlib.sha256(deployment_bytes).hexdigest() != trusted_lock_sha256:
        raise ReconcileIdentityError("NC34 deployment lock differs from the reviewed recipe digest")
    lock = yaml.safe_load(deployment_bytes)
    if not isinstance(lock, dict) or lock.get("status") != "selected" or lock.get("schema") != 1:
        raise ReconcileIdentityError("NC34 deployment lock is not selected")
    scripts = lock.get("host_reconciler", {}).get("scripts", {})
    expected_scripts = {"reconcile_nc34.py", "provision_apps.py", "provision_context_agent.py"}
    if not isinstance(scripts, dict) or set(scripts) != expected_scripts:
        raise ReconcileIdentityError("NC34 host script inventory differs from the lock")
    for name, digest in scripts.items():
        path = source_root / name
        if (not path.is_file() or path.is_symlink() or
            (require_root and (path.stat().st_uid != 0 or path.stat().st_mode & 0o022)) or
            hashlib.sha256(path.read_bytes()).hexdigest() != digest):
            raise ReconcileIdentityError("NC34 host script differs from the reviewed lock")
    catalog = lock.get("catalog", {})
    package_rel = catalog.get("package_path")
    if package_rel != "trains/stable/genasis-nextcloud34/1.2.8":
        raise ReconcileIdentityError("NC34 deployment lock selects another catalog package")
    package_path = source_root / package_rel
    xml_path = source_root / "extras/context_agent/2.13.0/info.xml"
    if not package_path.is_dir() or package_path.is_symlink() or not xml_path.is_file() or xml_path.is_symlink():
        raise ReconcileIdentityError("NC34 catalog or Context Agent source is unavailable")
    if require_root and (package_path.stat().st_uid != 0 or xml_path.stat().st_uid != 0):
        raise ReconcileIdentityError("NC34 catalog or Context Agent source is not root-owned")
    image = lock.get("nextcloud", {}).get("image", "")
    if "@sha256:" not in image:
        raise ReconcileIdentityError("NC34 common image lacks an immutable digest")
    common_digest = image.rsplit("@sha256:", 1)[1]
    if len(common_digest) != 64 or any(c not in "0123456789abcdef" for c in common_digest):
        raise ReconcileIdentityError("NC34 common image digest is invalid")
    configured_image, dockerfile_sha256 = expected_runtime_image(current_config, image)
    container = select_nextcloud_container(app, configured_image)
    app_dir = resolve_custom_apps_host_path(container)
    cache_dir = Path(cache_dir)
    if not cache_dir.is_dir() or cache_dir.is_symlink() or cache_dir.resolve() != cache_dir:
        raise ReconcileIdentityError("NC34 package cache is unavailable or indirect")
    context_entry = yaml.safe_load(app_lock_path.read_bytes()).get("context_agent", {})
    context_image = context_entry.get("image")
    if not isinstance(context_image, str) or "@sha256:" not in context_image:
        raise ReconcileIdentityError("NC34 Context Agent image lock is invalid")
    identity = {
        "app_name": APP, "train": TRAIN, "chart_version": CHART_VERSION,
        "deployment_lock_sha256": hashlib.sha256(deployment_bytes).hexdigest(),
        "catalog_package_sha256": catalog.get("package_sha256"),
        "config_sha256": config_digest(current_config),
        "common_image_digest": common_digest,
    }
    generation = generation_digest(identity)
    return {
        "schema": 1, **identity, "generation_sha256": generation,
        "deployment_lock_path": str(lock_path),
        "catalog_package_path": str(package_path),
        "app_dir": app_dir, "cache_dir": str(cache_dir),
        "container_id": container["id"],
        "configured_image": configured_image, "dockerfile_sha256": dockerfile_sha256,
        "context_agent_xml_path": str(xml_path),
        "context_agent_xml_sha256": hashlib.sha256(xml_path.read_bytes()).hexdigest(),
        "context_agent_image": context_image,
    }


def reconcile_once(app, current_config, source_root, cache_dir, receipt_path, trusted_lock_sha256,
                   mode, *, timeout=900, require_root=True):
    """Run one bounded host reconcile, preserving unknown outcomes for exact verification."""
    if mode not in ("verify", "install_missing", "repair_runtime"):
        raise ReconcileIdentityError("Unsupported NC34 reconcile mode")
    manifest = build_manifest(
        app, current_config, source_root, cache_dir, trusted_lock_sha256, require_root=require_root,
    )
    receipt_path = Path(receipt_path)
    if receipt_path.exists():
        if receipt_path.is_symlink():
            raise ReconcileIdentityError("NC34 receipt path is indirect")
        existing = json.loads(receipt_path.read_text())
        if existing.get("state") not in ("pending", "qualified", "failed"):
            raise ReconcileIdentityError("NC34 previous receipt state is invalid")
        if existing.get("state") in ("pending", "failed"):
            if existing.get("generation") != manifest["generation_sha256"]:
                raise ReconcileIdentityError("An earlier NC34 generation is unresolved")
            # Verify the same generation before any further side effect.
            mode = "verify"
    attempt_id = uuid4().hex
    pending = {
        "schema": 1, "generation": manifest["generation_sha256"],
        "state": "pending", "mode": mode, "attempt_id": attempt_id,
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    write_private_receipt(receipt_path, pending)
    manifest_path = None
    try:
        with tempfile.NamedTemporaryFile(dir=receipt_path.parent, prefix=".nextcloud34-manifest-", delete=False) as stream:
            manifest_path = Path(stream.name)
            os.fchmod(stream.fileno(), 0o600)
            stream.write(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode() + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        completed = subprocess.run(
            [sys.executable, "-B", str(Path(source_root) / "reconcile_nc34.py"),
             "--manifest", str(manifest_path), "--mode", mode],
            capture_output=True, text=True, check=False, timeout=timeout,
        )
        if completed.returncode:
            write_private_receipt(receipt_path, pending | {
                "state": "failed", "error_code": "HOST_RECONCILE_FAILED",
                "finished_at": datetime.now(timezone.utc).isoformat(),
            })
            raise ReconcileIdentityError("NC34 host reconciliation failed; inspect private local logs")
        try:
            result = json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            raise ReconcileIdentityError("NC34 host reconciliation receipt is invalid") from error
        expected_apps = yaml.safe_load((Path(source_root) / "app-packages.lock.yaml").read_bytes())["apps"]
        required_apps = ("assistant", "calendar", "calendar_dashboard", "deck", "notify_push", "bridgette")
        if (not isinstance(result, dict) or result.get("schema") != 1 or
            result.get("nextcloud_version") != "34.0.7" or
            result.get("chart_version") != CHART_VERSION or
            result.get("generation_sha256") != manifest["generation_sha256"] or
            result.get("mode") != mode or
            result.get("configured_image") != manifest["configured_image"] or
            result.get("dockerfile_sha256") != manifest["dockerfile_sha256"] or
            not isinstance(result.get("container_image_id"), str) or
            not re.fullmatch(r"sha256:[a-f0-9]{64}", result["container_image_id"]) or
            result.get("config_sha256") != manifest["config_sha256"] or
            result.get("catalog_package_sha256") != manifest["catalog_package_sha256"] or
            result.get("common_image_digest") != manifest["common_image_digest"] or
            not isinstance(result.get("context_agent_network_id"), str) or
            not result["context_agent_network_id"] or
            result.get("php_apps") != {name: expected_apps[name]["version"] for name in required_apps} or
            result.get("context_agent_version") != "2.13.0"):
            raise ReconcileIdentityError("NC34 host reconciliation readback differs from the request")
        qualified = pending | {
            "state": "qualified", "finished_at": datetime.now(timezone.utc).isoformat(),
            "php_apps": result["php_apps"],
            "context_agent_version": result["context_agent_version"],
            "context_agent_network_id": result.get("context_agent_network_id"),
            "catalog_package_sha256": result["catalog_package_sha256"],
            "config_sha256": result["config_sha256"],
            "common_image_digest": result["common_image_digest"],
            "configured_image": result["configured_image"],
            "container_image_id": result["container_image_id"],
            "dockerfile_sha256": result["dockerfile_sha256"],
        }
        write_private_receipt(receipt_path, qualified)
        return qualified
    finally:
        if manifest_path is not None:
            manifest_path.unlink(missing_ok=True)
