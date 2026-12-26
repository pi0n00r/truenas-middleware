# AI-NOTICE:Schema-Version=0.1
# AI-NOTICE:Copyright-Holder=Transcend Spectrum Inc.
# AI-NOTICE:License=LGPL-3.0-only
# AI-NOTICE:Project=genasis
import hashlib
import json
import os
from pathlib import Path
import tempfile
from copy import deepcopy
import unittest

from middlewared.plugins.apps.nextcloud34_conversion import (
    ConversionRecoveryError, read_conversion_custody, read_private_conversion_bytes,
    read_reviewed_prestate, verify_conversion_recovery,
)
from middlewared.plugins.apps.stopped_update import config_digest


class ConversionRecoveryTests(unittest.TestCase):
    def fixture(self):
        app = {'id': 'nextcloud', 'custom_app': True, 'state': 'STOPPED', 'version': '1.0.0'}
        config = {'services': {
            'nextcloud': {'image': 'registry/nextcloud@sha256:' + 'a' * 64},
            'redis': {'image': 'registry/redis@sha256:' + 'b' * 64},
        }}
        metadata = b'custom_app: true\nversion: 1.0.0\n'
        mounts = {
            'bind:/mnt/saffron/users': {'requires_backup': True, 'dataset': 'saffron/users',
                                        'source_path': '/mnt/saffron/users'},
            'volume:redis-data': {'requires_backup': True, 'dataset': 'radish/ix-apps/redis',
                                  'source_path': '/mnt/radish/ix-apps/redis'},
        }
        volumes = {name: 'radish/ix-apps/app_mounts/nextcloud/' + name for name in (
            'data', 'postgres_data', 'harp-certs', 'talk-recording-data', 'html',
        )}
        datasets = set(volumes.values()) | {m['dataset'] for m in mounts.values()}
        snapshots = sorted(dataset + '@nc34-20261226' for dataset in datasets)
        guids = {snapshot: str(12345 + index) for index, snapshot in enumerate(snapshots)}
        images = {name: {'reference': service['image'], 'image_id': 'sha256:' + ('c' if name == 'nextcloud' else 'd') * 64}
                  for name, service in config['services'].items()}
        reviewed_prestate = {
            'schema': 1, 'app_name': 'nextcloud', 'old_version': '1.0.0',
            'config_sha256': config_digest(config),
            'metadata_sha256': hashlib.sha256(metadata).hexdigest(),
            'mounts': deepcopy(mounts), 'ix_volumes': deepcopy(volumes),
            'old_images': deepcopy(images), 'snapshot_name': 'nc34-20261226',
        }
        reviewed_sha256 = hashlib.sha256(
            json.dumps(reviewed_prestate, sort_keys=True, separators=(',', ':')).encode()
        ).hexdigest()
        report = {
            'reviewed_prestate_sha256': reviewed_sha256,
            'schema': 2, 'app_name': 'nextcloud', 'app_state': 'STOPPED', 'old_version': '1.0.0',
            'config_sha256': config_digest(config), 'rollback_config_sha256': config_digest(config),
            'metadata_sha256': hashlib.sha256(metadata).hexdigest(),
            'rollback_metadata_sha256': hashlib.sha256(metadata).hexdigest(),
            'snapshot_name': 'nc34-20261226', 'mounts': deepcopy(mounts), 'ix_volumes': deepcopy(volumes), 'snapshots': list(snapshots), 'snapshot_guids': dict(guids),
            'old_images': deepcopy(images),
        }
        return [app, config, metadata, config, metadata, report, mounts, volumes, guids,
                {name: item['image_id'] for name, item in images.items()},
                reviewed_prestate]

    def test_reviewed_prestate_custody_is_exact_and_private(self):
        record = self.fixture()[-1]
        payload = json.dumps(record, sort_keys=True, separators=(',', ':')).encode()
        digest = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / (digest + '.json')
            path.write_bytes(payload)
            path.chmod(0o400)
            self.assertEqual(read_reviewed_prestate(digest, custody_root=root, trusted_uid=os.getuid()), record)
            path.chmod(0o600)
            with self.assertRaisesRegex(ConversionRecoveryError, 'private regular file'):
                read_reviewed_prestate(digest, custody_root=root, trusted_uid=os.getuid())
            path.unlink()
            path.symlink_to(root / 'elsewhere')
            with self.assertRaisesRegex(ConversionRecoveryError, 'custody read failed'):
                read_reviewed_prestate(digest, custody_root=root, trusted_uid=os.getuid())

    def test_reviewed_prestate_duplicate_keys_are_rejected(self):
        payload = b'{"schema":1,"schema":1}'
        digest = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / (digest + '.json')
            path.write_bytes(payload)
            path.chmod(0o400)
            with self.assertRaisesRegex(ConversionRecoveryError, 'duplicate keys'):
                read_reviewed_prestate(digest, custody_root=root, trusted_uid=os.getuid())

    def test_conversion_custody_requires_external_digest_and_private_fixed_files(self):
        record = self.fixture()[-1]
        payload = json.dumps(record, sort_keys=True, separators=(',', ':')).encode()
        digest = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = {
                digest + '.json': payload,
                'recovery-report.json': b'{"schema":2}',
                'rollback-config.json': b'{"services":{}}',
                'rollback-metadata.yaml': b'custom_app: true\n',
            }
            for name, value in files.items():
                path = root / name
                path.write_bytes(value)
                path.chmod(0o400)
            self.assertEqual(
                read_conversion_custody(digest, custody_root=root, trusted_uid=os.getuid()),
                (record, {'schema': 2}, {'services': {}}, b'custom_app: true\n'),
            )
            with self.assertRaisesRegex(ConversionRecoveryError, 'custody read failed'):
                read_conversion_custody('0' * 64, custody_root=root, trusted_uid=os.getuid())
            with self.assertRaisesRegex(ConversionRecoveryError, 'Unsupported'):
                read_private_conversion_bytes('approved.sha256', custody_root=root, trusted_uid=os.getuid())
            path = root / 'recovery-report.json'
            path.chmod(0o600)
            with self.assertRaisesRegex(ConversionRecoveryError, 'private regular file'):
                read_conversion_custody(digest, custody_root=root, trusted_uid=os.getuid())
            path.write_bytes(b'{"schema":2,"schema":2}')
            path.chmod(0o400)
            with self.assertRaisesRegex(ConversionRecoveryError, 'duplicate keys'):
                read_conversion_custody(digest, custody_root=root, trusted_uid=os.getuid())
            path.unlink()
            path.symlink_to(root / 'rollback-config.json')
            with self.assertRaisesRegex(ConversionRecoveryError, 'custody read failed'):
                read_conversion_custody(digest, custody_root=root, trusted_uid=os.getuid())

    def test_exact_complete_recovery_passes(self):
        self.assertEqual(len(verify_conversion_recovery(*self.fixture())), 64)

    def test_inactive_volume_cannot_be_omitted(self):
        args = self.fixture()
        del args[5]['ix_volumes']['talk-recording-data']
        with self.assertRaisesRegex(ConversionRecoveryError, 'ix-volume'):
            verify_conversion_recovery(*args)

    def test_missing_inactive_volume_from_both_readbacks_is_rejected(self):
        args = self.fixture()
        del args[5]['ix_volumes']['talk-recording-data']
        del args[7]['talk-recording-data']
        with self.assertRaisesRegex(ConversionRecoveryError, 'reviewed pre-state'):
            verify_conversion_recovery(*args)

    def test_changed_inactive_dataset_in_both_live_and_report_is_rejected(self):
        args = self.fixture()
        old_dataset = args[7]['talk-recording-data']
        new_dataset = old_dataset + '-moved'
        args[5]['ix_volumes']['talk-recording-data'] = new_dataset
        args[7]['talk-recording-data'] = new_dataset
        old_snapshot = old_dataset + '@nc34-20261226'
        new_snapshot = new_dataset + '@nc34-20261226'
        args[5]['snapshots'].remove(old_snapshot)
        args[5]['snapshots'].append(new_snapshot)
        args[5]['snapshots'].sort()
        args[5]['snapshot_guids'][new_snapshot] = args[5]['snapshot_guids'].pop(old_snapshot)
        args[8][new_snapshot] = args[8].pop(old_snapshot)
        with self.assertRaisesRegex(ConversionRecoveryError, 'reviewed pre-state'):
            verify_conversion_recovery(*args)

    def test_self_consistent_old_state_drift_is_rejected(self):
        args = self.fixture()
        args[1]['services']['nextcloud']['environment'] = {'CHANGED': '1'}
        args[5]['config_sha256'] = config_digest(args[1])
        args[5]['rollback_config_sha256'] = config_digest(args[1])
        with self.assertRaisesRegex(ConversionRecoveryError, 'reviewed pre-state'):
            verify_conversion_recovery(*args)

        args = self.fixture()
        changed_metadata = b'custom_app: true\nversion: 1.0.0\nchanged: true\n'
        args[2] = args[4] = changed_metadata
        args[5]['metadata_sha256'] = hashlib.sha256(changed_metadata).hexdigest()
        args[5]['rollback_metadata_sha256'] = args[5]['metadata_sha256']
        with self.assertRaisesRegex(ConversionRecoveryError, 'reviewed pre-state'):
            verify_conversion_recovery(*args)

        args = self.fixture()
        args[6]['bind:/mnt/saffron/users']['dataset'] = 'saffron/users-moved'
        args[5]['mounts'] = deepcopy(args[6])
        with self.assertRaisesRegex(ConversionRecoveryError, 'reviewed pre-state'):
            verify_conversion_recovery(*args)

        args = self.fixture()
        changed_ref = 'registry/redis:mutable'
        args[1]['services']['redis']['image'] = changed_ref
        args[5]['old_images']['redis']['reference'] = changed_ref
        with self.assertRaisesRegex(ConversionRecoveryError, 'reviewed pre-state'):
            verify_conversion_recovery(*args)

    def test_mixed_snapshot_times_are_rejected(self):
        args = self.fixture()
        old = args[5]['snapshots'][0]
        different = old.split('@', 1)[0] + '@nc34-other'
        args[5]['snapshots'][0] = different
        args[5]['snapshots'].sort()
        args[5]['snapshot_guids'][different] = args[5]['snapshot_guids'].pop(old)
        args[8][different] = args[8].pop(old)
        with self.assertRaisesRegex(ConversionRecoveryError, 'one reviewed recovery point'):
            verify_conversion_recovery(*args)

    def test_changed_metadata_or_rollback_is_rejected(self):
        args = self.fixture()
        args[2] = b'custom_app: false\n'
        with self.assertRaisesRegex(ConversionRecoveryError, 'reviewed pre-state'):
            verify_conversion_recovery(*args)
        args = self.fixture()
        args[3] = {'services': {}}
        with self.assertRaisesRegex(ConversionRecoveryError, 'rollback'):
            verify_conversion_recovery(*args)

    def test_snapshot_guid_or_coverage_change_is_rejected(self):
        args = self.fixture()
        first = args[5]['snapshots'][0]
        args[8][first] = '99999'
        with self.assertRaisesRegex(ConversionRecoveryError, 'GUID'):
            verify_conversion_recovery(*args)
        args = self.fixture()
        args[5]['snapshots'].pop()
        with self.assertRaisesRegex(ConversionRecoveryError, 'snapshot set'):
            verify_conversion_recovery(*args)

    def test_retained_image_changed_or_missing_is_rejected(self):
        args = self.fixture()
        args[9]['redis'] = 'sha256:' + 'e' * 64
        with self.assertRaisesRegex(ConversionRecoveryError, 'image bytes'):
            verify_conversion_recovery(*args)
        args = self.fixture()
        del args[5]['old_images']['redis']
        with self.assertRaisesRegex(ConversionRecoveryError, 'reviewed pre-state'):
            verify_conversion_recovery(*args)

    def test_running_or_different_instance_is_rejected(self):
        args = self.fixture()
        args[0]['state'] = 'RUNNING'
        with self.assertRaisesRegex(ConversionRecoveryError, 'stopped'):
            verify_conversion_recovery(*args)
        args = self.fixture()
        args[0]['id'] = 'other'
        with self.assertRaisesRegex(ConversionRecoveryError, 'nextcloud'):
            verify_conversion_recovery(*args)


if __name__ == '__main__':
    unittest.main()
