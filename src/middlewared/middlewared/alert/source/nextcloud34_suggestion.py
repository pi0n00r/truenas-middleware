# AI-NOTICE:Schema-Version=0.1
# AI-NOTICE:Project=genasis
# AI-NOTICE:Modification=Fresh-install Nextcloud 34 review suggestion
from datetime import timedelta

from middlewared.alert.base import (
    Alert, AlertCategory, AlertClass, AlertLevel, AlertSource, DismissableAlertClass,
)
from middlewared.alert.schedule import IntervalSchedule


PROFILE_KEY = "genasis:nextcloud_profile"
OFFER_KEY = "genasis:nextcloud34_suggestion_offer"
DISMISSED_KEY = "genasis:nextcloud34_suggestion_dismissed"


def eligible(profile, offer, dismissed, pools, network, catalog_config, catalog_apps, installed):
    """Fail closed on absent fresh-install intent, readiness, catalog, or app inventory."""
    if profile is not True or offer is not True or dismissed is True:
        return False
    if not isinstance(pools, list) or not any(
        pool.get("status") == "ONLINE" for pool in pools if isinstance(pool, dict)
    ):
        return False
    if not isinstance(network, dict) or not (
        network.get("ips") and network.get("default_routes") and network.get("nameservers")
    ):
        return False
    if not isinstance(catalog_config, dict) or "stable" not in catalog_config.get("preferred_trains", []):
        return False
    app = (catalog_apps or {}).get("stable", {}).get("genasis-nextcloud34", {})
    if not (app.get("healthy") is True and app.get("latest_version") == "1.2.8"
            and app.get("latest_app_version") == "34.0.7"):
        return False
    if not isinstance(installed, list) or any(
        item.get("id") == "nextcloud" or item.get("metadata", {}).get("name") in
        ("nextcloud", "genasis-nextcloud34")
        for item in installed if isinstance(item, dict)
    ):
        return False
    return True


class Nextcloud34SuggestionAlertClass(AlertClass, DismissableAlertClass):
    category = AlertCategory.APPLICATIONS
    level = AlertLevel.INFO
    title = "Nextcloud 34 Is Available for Review"
    text = (
        "This fresh geNASis installation was optimized for Nextcloud. "
        "Review Nextcloud 34.0.7 in the stable train under Applications > Discover. "
        "Opening the catalog does not install or start an app."
    )

    async def dismiss(self, alerts, alert):
        await self.middleware.call("keyvalue.set", DISMISSED_KEY, True)
        return [item for item in alerts if item.klass != alert.klass]


class Nextcloud34SuggestionAlertSource(AlertSource):
    schedule = IntervalSchedule(timedelta(hours=1))

    async def check(self):
        try:
            profile = await self.middleware.call("keyvalue.get", PROFILE_KEY, False)
            offer = await self.middleware.call("keyvalue.get", OFFER_KEY, False)
            dismissed = await self.middleware.call("keyvalue.get", DISMISSED_KEY, False)
            pools = await self.middleware.call("pool.query")
            network = await self.middleware.call("network.general.summary")
            catalog_config = await self.middleware.call("catalog.config")
            catalog_apps = await self.middleware.call(
                "catalog.apps", {"cache": True, "cache_only": True, "retrieve_all_trains": True, "trains": []}
            )
            installed = await self.middleware.call("app.query")
        except Exception:
            return []
        if eligible(profile, offer, dismissed, pools, network, catalog_config, catalog_apps, installed):
            return [Alert(Nextcloud34SuggestionAlertClass, key="fresh-install")]
        return []
