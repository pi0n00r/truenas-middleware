# AI-NOTICE:Schema-Version=0.1
# AI-NOTICE:Copyright-Holder=Transcend Spectrum Inc.
# AI-NOTICE:License=LGPL-3.0-only
# AI-NOTICE:Project=genasis
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from middlewared.plugins.apps.nextcloud34_conversion import (
    ConversionRecoveryError, collect_live_conversion_inputs,
)


class FakeMiddleware:
    def __init__(self, mountpoint, names):
        self.mountpoint = mountpoint
        self.names = names
        self.calls = []

    def call_sync(self, name, *args):
        self.calls.append((name, args))
        if name == 'docker.config':
            return {'dataset': 'radish/ix-apps'}
        if name == 'app.ix_volume.query':
            return [{'app_name': 'nextcloud', 'name': value} for value in self.names]
        if name == 'zfs.dataset.query':
            if args:
                dataset = args[0][0][2]
                return [{'id': dataset}]
            return [{
                'id': 'radish/test', 'properties': {'mountpoint': {'value': str(self.mountpoint)}},
            }]
        raise AssertionError(name)


class FakeResources:
    def __init__(self, mountpoint):
        self.mountpoint = mountpoint

    def get(self, name):
        if name.startswith('ix-nextcloud_'):
            return SimpleNamespace(attrs={'Mountpoint': str(self.mountpoint / 'redis')})
        return SimpleNamespace(id='sha256:' + 'a' * 64)


class ConversionInputTests(unittest.TestCase):
    def config(self, root):
        return {
            'volumes': {'redis-data': {}},
            'services': {
                'nextcloud': {
                    'image': 'registry/nextcloud@sha256:' + 'b' * 64,
                    'volumes': [
                        {'type': 'bind', 'source': str(root / 'users'), 'target': '/nc-data'},
                        {'type': 'volume', 'source': 'redis-data', 'target': '/redis'},
                        {'type': 'bind', 'source': '/var/run/docker.sock', 'target': '/var/run/docker.sock'},
                    ],
                },
            },
        }

    def test_collects_full_app_inventory_and_exact_mounts(self):
        names = ['data', 'postgres_data', 'harp-certs', 'talk-recording-data', 'html']
        with tempfile.TemporaryDirectory(dir='/mnt/oc-build') as directory:
            root = Path(directory)
            (root / 'users').mkdir()
            (root / 'redis').mkdir()
            middleware = FakeMiddleware(root, names)
            resources = SimpleNamespace(volumes=FakeResources(root), images=FakeResources(root))
            snapshot = 'radish/test@nc34-20261226'
            mounts, ix, guids, images = collect_live_conversion_inputs(
                middleware, self.config(root), [snapshot], resources, lambda value: '12345',
            )
            self.assertEqual(set(ix), set(names))
            self.assertEqual(ix['talk-recording-data'], 'radish/ix-apps/app_mounts/nextcloud/talk-recording-data')
            self.assertEqual(mounts['bind:' + str(root / 'users')]['dataset'], 'radish/test')
            self.assertEqual(mounts['volume:redis-data']['source_path'], str(root / 'redis'))
            self.assertFalse(mounts['bind:/var/run/docker.sock']['requires_backup'])
            self.assertEqual(guids, {snapshot: '12345'})
            self.assertEqual(images['nextcloud'], 'sha256:' + 'a' * 64)
            self.assertEqual(sum(name == 'zfs.dataset.query' for name, _ in middleware.calls), len(names) + 1)

    def test_missing_backed_source_fails_closed(self):
        with tempfile.TemporaryDirectory(dir='/mnt/oc-build') as directory:
            root = Path(directory)
            (root / 'redis').mkdir()
            middleware = FakeMiddleware(root, ['data'])
            resources = SimpleNamespace(volumes=FakeResources(root), images=FakeResources(root))
            with self.assertRaisesRegex(ConversionRecoveryError, 'unavailable or indirect'):
                collect_live_conversion_inputs(
                    middleware, self.config(root), [], resources, lambda value: '12345',
                )


if __name__ == '__main__':
    unittest.main()
