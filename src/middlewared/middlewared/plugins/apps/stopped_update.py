# AI-NOTICE:Schema-Version=0.1
# AI-NOTICE:Copyright-Holder=Transcend Spectrum Inc.
# AI-NOTICE:License=LGPL-3.0-only
# AI-NOTICE:Project=genasis
"""Digest and state checks for a stopped custom-app configuration update."""

import hashlib
import json


def config_digest(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def require_stopped_custom_app(app, current_config, expected_digest):
    if not app["custom_app"]:
        raise ValueError("Only a custom app supports a stopped configuration update")
    if app["state"] != "STOPPED":
        raise ValueError("Application must be stopped before its configuration is updated")
    if config_digest(current_config) != expected_digest:
        raise ValueError("Application configuration changed since recovery preparation")
