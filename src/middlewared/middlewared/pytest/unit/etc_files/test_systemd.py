import builtins
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest

from middlewared.etc_files import systemd as systemd_file
from middlewared.plugins.service_.services.pseudo.misc import NVMETargetService
from middlewared.plugins.service_.systemd_linux import ServiceService


@pytest.mark.asyncio
async def test_pseudo_nvmet_does_not_block_enabled_ssh(tmp_path, monkeypatch):
    services = {
        'nvmet': NVMETargetService(None),
        'ssh': SimpleNamespace(systemd_unit='ssh', systemd_extra_units=AsyncMock(return_value=[])),
    }

    class Middleware:
        async def call(self, method, *args):
            if method == 'datastore.query':
                return [
                    {'service': 'nvmet', 'enable': True},
                    {'service': 'ssh', 'enable': True},
                ]
            if method == 'service.object':
                return services[args[0]]
            if method == 'service.systemd_units':
                return await ServiceService.systemd_units(SimpleNamespace(middleware=self), args[0])
            raise AssertionError(method)

    run = AsyncMock(side_effect=[SimpleNamespace(stdout='disabled\n', stderr=''), SimpleNamespace()])
    monkeypatch.setattr(systemd_file, 'run', run)
    output = tmp_path / 'user-services.json'
    monkeypatch.setattr(systemd_file, 'open', lambda path, mode: builtins.open(output, mode), raising=False)

    await systemd_file.render(None, Middleware())

    assert run.await_args_list == [
        call(['systemctl', 'is-enabled', 'ssh'], check=False, encoding='utf-8', errors='ignore'),
        call(['systemctl', 'enable', 'ssh']),
    ]
    assert output.read_text() == '{"ssh": true}'
