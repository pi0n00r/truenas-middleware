# AI-NOTICE:Schema-Version=0.1
# AI-NOTICE:Copyright-Holder=Transcend Spectrum Inc.
# AI-NOTICE:License=LGPL-3.0-only
# AI-NOTICE:Project=genasis
"""Digest, state, and recoverable two-file write for stopped custom apps."""

import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile

import yaml


class StoppedUpdateError(RuntimeError):
    pass


def config_digest(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def require_stopped_custom_app(app, current_config, expected_digest):
    if not app["custom_app"]:
        raise ValueError("Only a custom app supports a stopped configuration update")
    if app["state"] != "STOPPED":
        raise ValueError("Application must be stopped before its configuration is updated")
    if config_digest(current_config) != expected_digest:
        raise ValueError("Application configuration changed since recovery preparation")


def _read_digest(path):
    value = yaml.safe_load(path.read_bytes())
    if not isinstance(value, dict):
        raise StoppedUpdateError("Custom application configuration is not a mapping")
    return config_digest(value)


def _sync_dir(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _restore(path, contents):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".stopped-update-restore-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(contents)
            stream.flush()
            os.fchmod(stream.fileno(), 0o600)
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        _sync_dir(path.parent)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_stopped_custom_config(config_path, compose_path, current_digest, desired_digest, writer, postcheck):
    """Fail closed on an interrupted write; restore both old files after a caught failure.

    A private journal remains after process loss or an unsuccessful restoration. It
    deliberately blocks later conditional writes until an operator reconciles it.
    """
    config_path, compose_path = Path(config_path), Path(compose_path)
    marker = config_path.parent / ".stopped-update-pending.json"
    if marker.exists() or marker.is_symlink():
        raise StoppedUpdateError("Previous stopped update requires recovery reconciliation")
    old_config, old_compose = config_path.read_bytes(), compose_path.read_bytes()
    if _read_digest(config_path) != current_digest or _read_digest(compose_path) != current_digest:
        raise StoppedUpdateError("Custom configuration and rendered Compose differ from expected current digest")

    record = json.dumps({
        "schema": 1,
        "expected_current_sha256": current_digest,
        "expected_new_sha256": desired_digest,
        "config": base64.b64encode(old_config).decode("ascii"),
        "compose": base64.b64encode(old_compose).decode("ascii"),
    }, sort_keys=True).encode()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    descriptor = os.open(marker, flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(record)
            stream.flush()
            os.fsync(stream.fileno())
        _sync_dir(marker.parent)
        try:
            writer()
            if _read_digest(config_path) != desired_digest or _read_digest(compose_path) != desired_digest:
                raise StoppedUpdateError("Custom configuration write readback differs from desired digest")
            postcheck()
        except BaseException as error:
            try:
                _restore(config_path, old_config)
                _restore(compose_path, old_compose)
                if config_path.read_bytes() != old_config or compose_path.read_bytes() != old_compose:
                    raise StoppedUpdateError("Custom configuration rollback readback failed")
            except BaseException as rollback_error:
                raise StoppedUpdateError(
                    "Stopped update is partial; private recovery journal retained"
                ) from rollback_error
            marker.unlink()
            _sync_dir(marker.parent)
            raise error
        marker.unlink()
        _sync_dir(marker.parent)
    except BaseException:
        # The marker intentionally survives a failed write or uncertain cleanup.
        raise
