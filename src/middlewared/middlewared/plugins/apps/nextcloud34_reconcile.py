# AI-NOTICE:Schema-Version=0.1
# AI-NOTICE:Copyright-Holder=Transcend Spectrum Inc.
# AI-NOTICE:License=LGPL-3.0-only
# AI-NOTICE:Project=genasis
"""Fail-closed identity and durable receipt helpers for the opt-in NC34 train.

The host provisioner and lifecycle caller are separate, reviewed components. This
module does not register an ExApp or invoke Docker by itself.
"""

import hashlib
import json
import os
from pathlib import Path
import tempfile


TRAIN = "genasis-nextcloud34"
APP = "nextcloud"
CHART_VERSION = "1.2.7"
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
        metadata.get("name") != APP or metadata.get("train") != TRAIN or
        metadata.get("version") != CHART_VERSION
    ):
        raise ReconcileIdentityError("Installed application is not the pinned geNASis NC34 catalog package")
    if app.get("state") != "RUNNING":
        raise ReconcileIdentityError("Nextcloud application is not running")
    return app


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
