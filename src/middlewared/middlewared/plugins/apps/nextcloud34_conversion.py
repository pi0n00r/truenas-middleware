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
import subprocess
from pathlib import Path, PurePosixPath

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


def read_private_conversion_bytes(name, *, custody_root=REVIEWED_PRESTATE_ROOT, trusted_uid=0):
    """Read only one fixed root-owned recovery artifact from the private directory."""
    allowed = {'recovery-report.json', 'rollback-config.json', 'rollback-metadata.yaml'}
    if name not in allowed:
        _fail('Unsupported conversion custody artifact')
    directory_fd = None
    file_fd = None
    try:
        directory_fd = os.open(custody_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        directory_stat = os.fstat(directory_fd)
        if directory_stat.st_uid != trusted_uid or directory_stat.st_mode & 0o077:
            _fail('Conversion custody directory is not private')
        file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=directory_fd)
        file_stat = os.fstat(file_fd)
        if (not stat.S_ISREG(file_stat.st_mode) or file_stat.st_uid != trusted_uid or
            stat.S_IMODE(file_stat.st_mode) != 0o400 or file_stat.st_size > 1024 * 1024):
            _fail('Conversion custody artifact is not an immutable private regular file')
        with os.fdopen(file_fd, 'rb', closefd=False) as stream:
            payload = stream.read(1024 * 1024 + 1)
        if len(payload) != file_stat.st_size:
            _fail('Conversion custody artifact changed during read')
        return payload
    except OSError as error:
        raise ConversionRecoveryError('Conversion custody read failed') from error
    finally:
        if file_fd is not None:
            os.close(file_fd)
        if directory_fd is not None:
            os.close(directory_fd)


def _canonical_json_object(payload):
    try:
        value = json.loads(payload, object_pairs_hook=_unique_object)
        if not isinstance(value, dict) or json.dumps(value, sort_keys=True, separators=(',', ':')).encode() != payload:
            _fail('Conversion custody JSON is not a canonical object')
        return value
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ConversionRecoveryError('Conversion custody JSON is invalid') from error


def read_conversion_custody(trusted_sha256, *, custody_root=REVIEWED_PRESTATE_ROOT, trusted_uid=0):
    """Read fixed recovery artifacts against an independently approved pre-state hash.

    The caller must obtain ``trusted_sha256`` from an immutable approval source
    outside this recovery directory. No artifact here may approve itself.
    """
    reviewed = read_reviewed_prestate(
        trusted_sha256, custody_root=custody_root, trusted_uid=trusted_uid,
    )
    report = _canonical_json_object(read_private_conversion_bytes(
        'recovery-report.json', custody_root=custody_root, trusted_uid=trusted_uid,
    ))
    rollback_config = _canonical_json_object(read_private_conversion_bytes(
        'rollback-config.json', custody_root=custody_root, trusted_uid=trusted_uid,
    ))
    rollback_metadata = read_private_conversion_bytes(
        'rollback-metadata.yaml', custody_root=custody_root, trusted_uid=trusted_uid,
    )
    return reviewed, report, rollback_config, rollback_metadata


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


def read_live_snapshot_guid(snapshot):
    """Read one exact live ZFS snapshot GUID with bounded local commands."""
    if (not isinstance(snapshot, str) or
        not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:/-]*@nc34-[A-Za-z0-9][A-Za-z0-9_-]{0,60}', snapshot)):
        _fail('Recovery snapshot identity is invalid')
    try:
        listed = subprocess.run(
            ['zfs', 'list', '-H', '-o', 'name', '-t', 'snapshot', snapshot],
            capture_output=True, text=True, check=False, timeout=20,
        )
        guid = subprocess.run(
            ['zfs', 'get', '-H', '-o', 'value', 'guid', snapshot],
            capture_output=True, text=True, check=False, timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ConversionRecoveryError('Recovery snapshot GUID read failed') from error
    value = guid.stdout.strip()
    if (listed.returncode != 0 or listed.stdout.strip() != snapshot or
        guid.returncode != 0 or not re.fullmatch(r'[0-9]+', value) or int(value) == 0):
        _fail('Recovery snapshot GUID readback is unavailable')
    return value


def _mountinfo_unescape(value):
    return re.sub(r'\\([0-7]{3})', lambda match: chr(int(match.group(1), 8)), value)


def read_live_zfs_mounts():
    """Read actual host mount-table identities; reject incomplete/ambiguous data."""
    try:
        with open('/proc/self/mountinfo', 'rb') as stream:
            raw = stream.read(4 * 1024 * 1024 + 1)
    except OSError as error:
        raise ConversionRecoveryError('Host mount table is unavailable') from error
    if len(raw) > 4 * 1024 * 1024:
        _fail('Host mount table exceeds bounded read')
    try:
        lines = raw.decode('utf-8').splitlines()
    except UnicodeError as error:
        raise ConversionRecoveryError('Host mount table encoding is invalid') from error
    mounts = {}
    for line in lines:
        left, separator, right = line.partition(' - ')
        before, after = left.split(), right.split()
        if not separator or len(before) < 5 or len(after) < 2:
            _fail('Host mount table record is malformed')
        target = _mountinfo_unescape(before[4])
        source = _mountinfo_unescape(after[1])
        mounts.setdefault(target, []).append((after[0], source))
    return mounts


def collect_live_conversion_inputs(
    config, docker_config, ix_rows, datasets, snapshots, docker_client,
    snapshot_guid_reader=None, mount_table_reader=None,
):
    """Validate independently fetched middleware/ZFS/Docker recovery readbacks.

    The locked caller bounds each middleware request before invoking this helper.
    It must still recheck state before any later mutation. Query failures abort.
    """
    if not isinstance(config, dict) or not isinstance(config.get('services'), dict):
        _fail('Old custom Compose is unavailable')
    named = config.get('volumes', {})
    if not isinstance(named, dict):
        _fail('Named volume definitions are unavailable')

    inventory = {}
    for service_name, service in config['services'].items():
        if not isinstance(service_name, str) or not isinstance(service, dict):
            _fail('Old service definition is invalid')
        mounts = service.get('volumes', [])
        if not isinstance(mounts, list):
            _fail('Old service mount list is invalid')
        for mount in mounts:
            if not isinstance(mount, dict) or not isinstance(mount.get('source'), str):
                _fail('Old service mount is invalid')
            source, kind = mount['source'], mount.get('type')
            if kind == 'bind':
                path = PurePosixPath(source)
                if not path.is_absolute() or '..' in path.parts or str(path) != source:
                    _fail('Bind source is not canonical')
                identity = 'bind:' + source
                needs_backup = source != '/var/run/docker.sock'
            elif kind == 'volume':
                if source not in named:
                    _fail('Named volume lacks a definition')
                identity = 'volume:' + source
                needs_backup = True
            else:
                _fail('Unsupported old service mount type')
            if not isinstance(mount.get('read_only', False), bool):
                _fail('Old service mount mode is invalid')
            record = inventory.setdefault(identity, {
                'requires_backup': needs_backup, 'services': set(), 'writable': False,
            })
            record['services'].add(service_name)
            record['writable'] |= not mount.get('read_only', False)

    docker_dataset = docker_config.get('dataset') if isinstance(docker_config, dict) else None
    if (not isinstance(docker_dataset, str) or not docker_dataset or
        docker_dataset.startswith('/') or '..' in docker_dataset.split('/') or '@' in docker_dataset):
        _fail('Docker dataset identity is unavailable')
    if not isinstance(ix_rows, list) or not ix_rows:
        _fail('App-owned ix-volume inventory is unavailable')
    ix_volumes = {}
    for row in ix_rows:
        name = row.get('name') if isinstance(row, dict) else None
        if (not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', name) or
            row.get('app_name') != 'nextcloud' or name in ix_volumes):
            _fail('App-owned ix-volume row is invalid')
        dataset = docker_dataset.rstrip('/') + '/app_mounts/nextcloud/' + name
        ix_volumes[name] = dataset

    if not isinstance(datasets, list):
        _fail('ZFS dataset inventory is unavailable')
    dataset_names = [row.get('id') for row in datasets if isinstance(row, dict)]
    if len(dataset_names) != len(set(dataset_names)) or not set(ix_volumes.values()).issubset(dataset_names):
        _fail('App-owned ix-volume ZFS dataset is unavailable')
    mountpoints = []
    for dataset in datasets:
        if not isinstance(dataset, dict):
            continue
        properties = dataset.get('properties', {})
        mountpoint = properties.get('mountpoint', {}) if isinstance(properties, dict) else {}
        path = mountpoint.get('value') if isinstance(mountpoint, dict) else None
        mounted = properties.get('mounted', {}) if isinstance(properties, dict) else {}
        mounted_value = mounted.get('value') if isinstance(mounted, dict) else None
        name = dataset.get('id')
        if isinstance(name, str) and isinstance(path, str) and path.startswith('/mnt/'):
            mountpoints.append((path.rstrip('/'), name, mounted_value))
    if not mountpoints:
        _fail('ZFS mountpoint inventory is unavailable')

    live_mounts = (mount_table_reader or read_live_zfs_mounts)()
    if not isinstance(live_mounts, dict):
        _fail('Host mount table is unavailable')
    current_mounts = {}
    for identity, record in inventory.items():
        base = {
            'requires_backup': record['requires_backup'],
            'services': sorted(record['services']),
            'writable': record['writable'],
        }
        if not record['requires_backup']:
            current_mounts[identity] = base | {'source_path': '/var/run/docker.sock', 'dataset': None}
            continue
        kind, source = identity.split(':', 1)
        if kind == 'volume':
            volume = docker_client.volumes.get('ix-nextcloud_' + source)
            source = volume.attrs.get('Mountpoint') if isinstance(volume.attrs, dict) else None
        if (not isinstance(source, str) or not source.startswith('/mnt/') or
            os.path.normpath(source) != source or '..' in PurePosixPath(source).parts or
            not os.path.exists(source) or os.path.realpath(source) != source):
            _fail('Backed source is unavailable or indirect')
        matches = [(path, dataset, mounted) for path, dataset, mounted in mountpoints
                   if source == path or source.startswith(path + '/')]
        if not matches:
            _fail('Backed source has no ZFS dataset')
        path, dataset, mounted = max(matches, key=lambda item: len(item[0]))
        if mounted != 'yes' or live_mounts.get(path) != [('zfs', dataset)]:
            _fail('Backed ZFS dataset is not mounted at its reviewed path')
        current_mounts[identity] = base | {
            'source_path': source, 'dataset': dataset, 'dataset_mountpoint': path,
        }

    if not isinstance(snapshots, list) or not all(isinstance(name, str) for name in snapshots):
        _fail('Recovery snapshot list is invalid')
    reader = snapshot_guid_reader or read_live_snapshot_guid
    live_snapshot_guids = {name: reader(name) for name in snapshots}
    live_image_ids = {}
    for name, service in config['services'].items():
        reference = service.get('image')
        if not isinstance(reference, str) or not reference:
            _fail('Old service image reference is unavailable')
        image_id = docker_client.images.get(reference).id
        if not isinstance(image_id, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', image_id):
            _fail('Old service image ID is unavailable')
        live_image_ids[name] = image_id
    return current_mounts, ix_volumes, live_snapshot_guids, live_image_ids
