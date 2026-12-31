# AI-NOTICE:Schema-Version=0.1
# AI-NOTICE:Project=genasis
# AI-NOTICE:Modification=Fresh-install catalog-resolved Nextcloud review suggestion
from datetime import timedelta
import re

from middlewared.alert.base import (
    Alert, AlertCategory, AlertClass, AlertLevel, AlertSource, DismissableAlertClass,
)
from middlewared.alert.schedule import IntervalSchedule


PROFILE_KEY = "genasis:nextcloud_profile"
# Preserve these persisted keys so prior dismissals and fresh-install intent survive updates.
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
    if not isinstance(catalog_apps, dict) or not isinstance(catalog_apps.get("stable"), dict):
        return False
    # Resolve the current offering from catalog metadata. Never pin its package name or version here.
    matches = [
        app for app in catalog_apps["stable"].values()
        if isinstance(app, dict) and app.get("healthy") is True
        and isinstance(app.get("latest_version"), str) and app["latest_version"]
        and isinstance(app.get("name"), str) and app["name"]
        and isinstance(app.get("title"), str)
        and re.search(r"\bgenasis\b.*\bnextcloud\b", app["title"], re.IGNORECASE)
    ]
    if len(matches) != 1 or not isinstance(installed, list):
        return False
    selected_name = matches[0]["name"]
    for item in installed:
        if not isinstance(item, dict) or not isinstance(item.get("metadata"), dict):
            return False
        metadata = item["metadata"]
        identifiers = (item.get("id"), metadata.get("name"), metadata.get("title"))
        if any(
            isinstance(value, str) and (
                value == selected_name or re.search("nextcloud", value, re.IGNORECASE)
            )
            for value in identifiers
        ):
            return False
    return True


class ReviewNextcloudAlertClass(AlertClass, DismissableAlertClass):
    category = AlertCategory.APPLICATIONS
    level = AlertLevel.NOTICE
    title = "Nextcloud Is Available for Review"
    text = (
        "This fresh geNASis installation was optimized for Nextcloud. "
        "Review the current geNASis Nextcloud offering in the stable Apps catalog. "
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
            return [Alert(ReviewNextcloudAlertClass, key="fresh-install")]
        return []
