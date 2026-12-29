# AI-NOTICE:Schema-Version=0.1
# AI-NOTICE:Project=genasis
# AI-NOTICE:Modification=Fresh-install Nextcloud suggestion eligibility tests
from middlewared.alert.source.nextcloud34_suggestion import eligible


POOLS = [{"status": "ONLINE"}]
NETWORK = {"ips": {"eth0": {"IPV4": ["192.0.2.10/24"]}},
           "default_routes": ["192.0.2.1"], "nameservers": ["192.0.2.53"]}
CATALOG = {"preferred_trains": ["stable"]}
APPS = {"stable": {"current-package": {
    "name": "current-package", "title": "geNASis Nextcloud",
    "healthy": True, "latest_version": "9.9.9", "latest_app_version": "99.0",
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
    assert not check(catalog_apps={"stable": {"current-package": {
        **APPS["stable"]["current-package"], "healthy": False,
    }}})
    assert not check(catalog_apps={"stable": {"current-package": {
        **APPS["stable"]["current-package"], "latest_version": None,
    }}})


def test_existing_nextcloud_instances_are_excluded():
    assert not check(installed=[{"id": "nextcloud", "metadata": {"name": "custom-app"}}])
    assert not check(installed=[{"id": "another", "metadata": {"name": "current-package"}}])
    assert not check(installed=[{"id": "legacy", "metadata": {"name": "genasis-nextcloud34"}}])
    assert not check(installed=[{"id": "legacy", "metadata": {
        "name": "legacy-cloud", "title": "geNASis Nextcloud 34",
    }}])
    assert not check(installed=None)


def test_current_catalog_identity_and_version_are_not_pinned():
    assert check(catalog_apps={"stable": {"renamed-package": {
        "name": "renamed-package", "title": "geNASis Nextcloud 35",
        "healthy": True, "latest_version": "10.0.0",
    }}})


def test_ambiguous_or_other_catalog_result_withholds_offer():
    other = {"name": "other-package", "title": "geNASis Nextcloud Preview",
             "healthy": True, "latest_version": "1.0.0"}
    assert not check(catalog_apps={"stable": {**APPS["stable"], "other-package": other}})
    assert not check(catalog_apps={"stable": {"stock": {
        "name": "stock", "title": "Nextcloud", "healthy": True, "latest_version": "1.0",
    }}})
    assert not check(catalog_apps={"community": APPS["stable"]})
