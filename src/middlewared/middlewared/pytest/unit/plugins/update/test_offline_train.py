# AI-NOTICE:Schema-Version=0.1
# AI-NOTICE:Copyright-Holder=Transcend Spectrum Inc.
# AI-NOTICE:License=LGPL-3.0-only
# AI-NOTICE:Project=genasis
# AI-NOTICE:Repository=https://github.com/pi0n00r/truenas-middleware
"""An upgraded appliance must not retain an obsolete vendor train selection."""

import ast
import copy
from pathlib import Path
import unittest


SOURCE = Path(__file__).resolve().parents[4] / 'plugins/update.py'
SERVICE = next(
    node for node in ast.parse(SOURCE.read_text()).body
    if isinstance(node, ast.ClassDef) and node.name == 'UpdateService'
)
METHOD = copy.deepcopy(next(
    node for node in SERVICE.body
    if isinstance(node, ast.FunctionDef) and node.name == 'get_trains'
))
METHOD.decorator_list = []


class OfflineTrainTests(unittest.TestCase):
    def test_old_selected_train_resolves_to_installed_genasis_train(self):
        namespace = {
            'scale_update_server': lambda: None,
            'compare_trains': lambda current, candidate: None,
            'BAD_UPGRADES': set(),
        }
        exec(compile(ast.Module(body=[METHOD], type_ignores=[]), str(SOURCE), 'exec'), namespace)

        class Middleware:
            def call_sync(self, name, *args):
                if name == 'datastore.config':
                    return {'upd_train': 'TrueNAS-SCALE-Fangtooth-Nightlies'}
                if name == 'update.get_trains_data':
                    return {
                        'current_train': 'geNASis-GoldenGate-release',
                        'trains': {'geNASis-GoldenGate-release': {'description': 'Manual update files'}},
                        'trains_redirection': {},
                    }
                raise AssertionError(name)

        class Service:
            middleware = Middleware()

        result = namespace['get_trains'](Service())
        self.assertEqual(result['current'], 'geNASis-GoldenGate-release')
        self.assertEqual(result['selected'], 'geNASis-GoldenGate-release')
        self.assertFalse(result['feed_configured'])


if __name__ == '__main__':
    unittest.main()
