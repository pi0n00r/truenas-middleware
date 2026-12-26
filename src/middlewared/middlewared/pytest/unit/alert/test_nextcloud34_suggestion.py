# AI-NOTICE:Schema-Version=0.1
# AI-NOTICE:Project=genasis
# AI-NOTICE:Modification=Fresh-install Nextcloud suggestion eligibility tests
from middlewared.alert.source.nextcloud34_suggestion import eligible


POOLS = [{"status": "ONLINE"}]
NETWORK = {"ips": {"eth0": {"IPV4": ["192.0.2.10/24"]}},
           "default_routes": ["192.0.2.1"], "nameservers": ["192.0.2.53"]}
CATALOG = {"preferred_trains": ["stable"]}
APPS = {"stable": {"genasis-nextcloud34": {
    "healthy": True, "latest_version": "1.2.8", "latest_app_version": "34.0.7",
}}}


def check(**changes):
    values = dict(profile=True, offer=True, dismissed=False, pools=POOLS, network=NETWORK,
                  catalog_config=CATALOG, catalog_apps=APPS, installed=[])
    values.update(changes)
    return eligible(**values)


def test_fresh_optimized_eligible():
    assert check()


def test_older_system_and_unoptimized_install_not_eligible():
    assert not check(offer=False)
    assert not check(profile=False)
    assert not check(offer=None)


def test_dismissal_is_independent():
    assert not check(dismissed=True)
    assert check(dismissed=False)


def test_pool_network_and_catalog_require_readiness():
    assert not check(pools=[])
    assert not check(network={**NETWORK, "nameservers": []})
    assert not check(catalog_config={"preferred_trains": ["community"]})
    assert not check(catalog_apps={})
    assert not check(catalog_apps={"stable": {"genasis-nextcloud34": {
        **APPS["stable"]["genasis-nextcloud34"], "latest_version": "1.2.7",
    }}})


def test_existing_nextcloud_instances_are_excluded():
    assert not check(installed=[{"id": "nextcloud", "metadata": {"name": "custom-app"}}])
    assert not check(installed=[{"id": "another", "metadata": {"name": "genasis-nextcloud34"}}])
    assert not check(installed=None)
