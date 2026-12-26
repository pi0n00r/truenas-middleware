# AI-NOTICE:Schema-Version=0.1
# AI-NOTICE:Copyright-Holder=Transcend Spectrum Inc.
# AI-NOTICE:License=LGPL-3.0-only
# AI-NOTICE:Project=genasis
"""Read-only, exact-state recovery gate for a stopped custom NC34 conversion.

The caller must collect live mount, ix-volume, snapshot GUID and retained-image
readbacks under the per-app mutation lock. This module performs no conversion.
"""

import hashlib
import json
import os
import re
import stat
from pathlib import Path

from .stopped_update import config_digest


class ConversionRecoveryError(ValueError):
    pass


REVIEWED_PRESTATE_ROOT = Path('/var/lib/genasis/nextcloud34/conversion')


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ConversionRecoveryError('Reviewed pre-state JSON has duplicate keys')
        result[key] = value
    return result


def read_reviewed_prestate(trusted_sha256, *, custody_root=REVIEWED_PRESTATE_ROOT, trusted_uid=0):
    """Read an exact approved record from a fixed private custody directory.

    The locked middleware caller supplies the independently approved digest.
    The filename is derived from that digest; no caller-supplied path is used.
    """
    if not isinstance(trusted_sha256, str) or not re.fullmatch(r'[0-9a-f]{64}', trusted_sha256):
        _fail('Reviewed pre-state digest is invalid')
    directory_fd = None
    file_fd = None
    try:
        directory_fd = os.open(custody_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        directory_stat = os.fstat(directory_fd)
        if directory_stat.st_uid != trusted_uid or directory_stat.st_mode & 0o077:
            _fail('Reviewed pre-state custody directory is not private')
        file_fd = os.open(
            trusted_sha256 + '.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory_fd,
        )
        file_stat = os.fstat(file_fd)
        if (not stat.S_ISREG(file_stat.st_mode) or file_stat.st_uid != trusted_uid or
            stat.S_IMODE(file_stat.st_mode) != 0o400 or file_stat.st_size > 1024 * 1024):
            _fail('Reviewed pre-state file is not an immutable private regular file')
        with os.fdopen(file_fd, 'rb', closefd=False) as stream:
            payload = stream.read(1024 * 1024 + 1)
        if len(payload) != file_stat.st_size or _digest(payload) != trusted_sha256:
            _fail('Reviewed pre-state bytes differ from approved digest')
        record = json.loads(payload, object_pairs_hook=_unique_object)
        canonical = json.dumps(record, sort_keys=True, separators=(',', ':')).encode()
        if canonical != payload:
            _fail('Reviewed pre-state JSON is not canonical')
        return record
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ConversionRecoveryError('Reviewed pre-state custody read failed') from error
    finally:
        if file_fd is not None:
            os.close(file_fd)
        if directory_fd is not None:
            os.close(directory_fd)


def _digest(value):
    return hashlib.sha256(value).hexdigest()


def _fail(message):
    raise ConversionRecoveryError(message)


def verify_conversion_recovery(
    app, config, metadata_bytes, rollback_config, rollback_metadata_bytes,
    report, current_mounts, ix_volumes, live_snapshot_guids, live_image_ids,
    reviewed_prestate,
):
    """Return an identity digest only when every old-state recovery input matches.

    ``ix_volumes`` maps every app.ix_volume.query name to its exact ZFS dataset.
    It includes inactive volumes. The caller independently derives that dataset
    from docker.config and checks it exists; it must not trust report paths.
    The reviewed pre-state record comes from separate operator-approved custody,
    not the recovery report or a current live query.
    """
    reviewed_keys = {
        'schema', 'app_name', 'old_version', 'config_sha256', 'metadata_sha256',
        'mounts', 'ix_volumes', 'old_images', 'snapshot_name',
    }
    if (not isinstance(reviewed_prestate, dict) or set(reviewed_prestate) != reviewed_keys or
        reviewed_prestate.get('schema') != 1 or reviewed_prestate.get('app_name') != 'nextcloud'):
        _fail('Reviewed pre-state identity is missing or invalid')
    reviewed_sha256 = _digest(json.dumps(reviewed_prestate, sort_keys=True, separators=(',', ':')).encode())
    if (not isinstance(app, dict) or app.get('id') != 'nextcloud' or
        app.get('custom_app') is not True or app.get('state') != 'STOPPED'):
        _fail('Conversion requires the stopped custom nextcloud instance')
    if not isinstance(config, dict) or not isinstance(config.get('services'), dict):
        _fail('Old custom Compose is unavailable')
    if (not isinstance(report, dict) or report.get('schema') != 2 or
        report.get('app_name') != 'nextcloud' or report.get('app_state') != 'STOPPED'):
        _fail('Conversion recovery report has the wrong identity')
    if report.get('reviewed_prestate_sha256') != reviewed_sha256:
        _fail('Recovery report is not bound to reviewed pre-state')
    if (not isinstance(metadata_bytes, bytes) or
        reviewed_prestate['old_version'] != app.get('version') or
        reviewed_prestate['config_sha256'] != config_digest(config) or
        reviewed_prestate['metadata_sha256'] != _digest(metadata_bytes)):
        _fail('Old app identity differs from reviewed pre-state')
    if report.get('old_version') != app.get('version'):
        _fail('Old app version changed since recovery preparation')
    if (report.get('config_sha256') != config_digest(config) or
        rollback_config != config or
        report.get('rollback_config_sha256') != config_digest(rollback_config)):
        _fail('Old Compose or rollback configuration changed')
    if (not isinstance(metadata_bytes, bytes) or not isinstance(rollback_metadata_bytes, bytes) or
        rollback_metadata_bytes != metadata_bytes or
        report.get('metadata_sha256') != _digest(metadata_bytes) or
        report.get('rollback_metadata_sha256') != _digest(rollback_metadata_bytes)):
        _fail('Old app metadata or rollback metadata changed')
    if not isinstance(current_mounts, dict) or report.get('mounts') != current_mounts:
        _fail('Active mount inventory changed since recovery preparation')
    if reviewed_prestate['mounts'] != current_mounts:
        _fail('Active mounts differ from reviewed pre-state')
    reviewed_ix_volumes = reviewed_prestate['ix_volumes']
    if (not isinstance(reviewed_ix_volumes, dict) or not reviewed_ix_volumes or
        not isinstance(ix_volumes, dict) or ix_volumes != reviewed_ix_volumes):
        _fail('App-owned ix-volume map differs from reviewed pre-state inventory')
    if report.get('ix_volumes') != ix_volumes:
        _fail('Complete app-owned ix-volume inventory changed')
    for name, dataset in ix_volumes.items():
        if (not isinstance(name, str) or not name or '/' in name or
            not isinstance(dataset, str) or not dataset or '@' in dataset):
            _fail('App-owned ix-volume identity is invalid')

    datasets = set(ix_volumes.values())
    for identity, mount in current_mounts.items():
        if not isinstance(identity, str) or not isinstance(mount, dict):
            _fail('Active mount record is invalid')
        if mount.get('requires_backup') is True:
            dataset = mount.get('dataset')
            if not isinstance(dataset, str) or not dataset or '@' in dataset:
                _fail('Backed mount has no ZFS dataset')
            datasets.add(dataset)
        elif mount.get('requires_backup') is not False:
            _fail('Mount backup requirement is unknown')
    reviewed_snapshot_name = reviewed_prestate['snapshot_name']
    if (not isinstance(reviewed_snapshot_name, str) or
        not re.fullmatch(r'nc34-[A-Za-z0-9][A-Za-z0-9_-]{0,60}', reviewed_snapshot_name) or
        report.get('snapshot_name') != reviewed_snapshot_name):
        _fail('Recovery snapshot name differs from reviewed recovery point')
    snapshots = report.get('snapshots')
    saved_guids = report.get('snapshot_guids')
    if (not isinstance(snapshots, list) or not all(isinstance(s, str) for s in snapshots) or
        not isinstance(saved_guids, dict) or not isinstance(live_snapshot_guids, dict) or
        len(snapshots) != len(datasets) or len(set(snapshots)) != len(snapshots) or
        set(saved_guids) != set(snapshots) or set(live_snapshot_guids) != set(snapshots)):
        _fail('Recovery snapshot set does not cover every dataset')
    if snapshots != sorted(snapshots):
        _fail('Recovery snapshot list is not canonical')
    for snapshot in snapshots:
        dataset, separator, name = snapshot.partition('@') if isinstance(snapshot, str) else ('', '', '')
        if separator != '@' or dataset not in datasets or not name:
            _fail('Recovery snapshot has the wrong dataset')
        if name != reviewed_snapshot_name:
            _fail('Snapshots do not belong to one reviewed recovery point')
        saved = saved_guids[snapshot]
        live = live_snapshot_guids[snapshot]
        if (not isinstance(saved, str) or not re.fullmatch(r'[0-9]+', saved) or
            int(saved) == 0 or saved != live):
            _fail('Recovery snapshot GUID changed')
    if {snapshot.split('@', 1)[0] for snapshot in snapshots} != datasets:
        _fail('Recovery snapshot dataset coverage differs')

    expected_images = {}
    for name, service in config['services'].items():
        if not isinstance(name, str) or not isinstance(service, dict) or not isinstance(service.get('image'), str):
            _fail('Old service lacks a retained image reference')
        expected_images[name] = service['image']
    retained = report.get('old_images')
    if reviewed_prestate['old_images'] != retained:
        _fail('Old service images differ from reviewed pre-state')
    if (not isinstance(retained, dict) or not isinstance(live_image_ids, dict) or
        set(retained) != set(expected_images) or set(live_image_ids) != set(retained)):
        _fail('Retained old image inventory is incomplete')
    for name, reference in expected_images.items():
        record = retained[name]
        if not isinstance(record, dict) or record.get('reference') != reference:
            _fail('Retained old image reference changed')
        image_id = record.get('image_id')
        if (not isinstance(image_id, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', image_id) or
            live_image_ids[name] != image_id):
            _fail('Retained old image bytes are unavailable')

    return _digest(json.dumps(report, sort_keys=True, separators=(',', ':')).encode())
