"""
The ``process_configuration`` blob Wings consumes, ported from
EggConfigurationService. Parses the egg's config_startup / config_stop /
config_files (with one-level config_from inheritance), converts them to the
modern Wings format, and substitutes ``{{server.*}}`` / ``{{env.*}}``
placeholders against the legacy server structure. ``{{config.*}}``
placeholders are left for Wings to resolve.

Malformed egg JSON is deliberately tolerated (one broken community egg must
not break GET /api/remote/servers for the whole node).
"""

import json
import logging
import re

from panel.services.server_configuration import legacy_structure_for_server

logger = logging.getLogger(__name__)

PLACEHOLDER = re.compile(r"\{\{([\w.\-]*)\}\}")

LEGACY_REWRITES = {
    "config.docker.interface": "config.docker.network.interface",
    "server.build.env.SERVER_MEMORY": "server.build.memory",
    "env.SERVER_MEMORY": "server.build.memory",
    "server.build.env.SERVER_IP": "server.build.default.ip",
    "env.SERVER_IP": "server.build.default.ip",
    "server.build.env.SERVER_PORT": "server.build.default.port",
    "env.SERVER_PORT": "server.build.default.port",
}


def _inherit(egg, column: str):
    """Own value if non-null, else the config parent's (one level only)."""
    value = getattr(egg, column)
    if value is not None or egg.config_from_id is None:
        return value
    return getattr(egg.config_from, column)


def _json_object(raw) -> dict:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        decoded = json.loads(raw)
    except (TypeError, ValueError) as exc:
        logger.warning("Ignoring malformed egg configuration JSON: %s", exc)
        return {}
    if not isinstance(decoded, dict):
        return {}
    return {key: value for key, value in decoded.items() if isinstance(key, str)}


def _dig(structure, path: str, default=""):
    current = structure
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return default
    return current


def _placeholder_value(value) -> str:
    """Stringification contract for substituted placeholders."""
    if isinstance(value, bool):
        return "1" if value else ""
    if isinstance(value, (dict, list)):
        return "Array"  # mimics PHP's historical array-to-string cast
    if value is None:
        return ""
    return str(value)


def substitute_placeholders(text: str, legacy: dict) -> str:
    def replace(match):
        key = match.group(1)
        if not key.startswith(("server.", "env.", "config.")):
            return match.group(0)

        rewritten = LEGACY_REWRITES.get(key, key)
        if key.startswith("config."):
            # The panel cannot resolve docker config; Wings does.
            return "{{" + rewritten + "}}"
        if rewritten.startswith("server."):
            value = _dig(legacy, rewritten[len("server."):])
        else:
            value = _dig(legacy, "build.env." + key[len("env."):])
        return _placeholder_value(value)

    return PLACEHOLDER.sub(replace, text)


def _convert_startup(raw) -> dict:
    startup = _json_object(raw)
    done = startup.get("done")
    if isinstance(done, str):
        done = [done]
    return {
        "done": done,
        "user_interaction": [],
        "strip_ansi": startup.get("strip_ansi", False),
    }


def _convert_stop(raw) -> dict:
    stop = raw or ""
    if stop.startswith("^"):
        return {"type": "signal", "value": stop[1:].upper()}
    return {"type": "command", "value": stop}


def _convert_files(raw, legacy: dict) -> list:
    configs = []
    for path, entry in _json_object(raw).items():
        if not isinstance(entry, dict):
            continue
        find = entry.get("find")
        if not isinstance(find, dict):
            continue

        replace = []
        for match_key, leaf in find.items():
            if isinstance(leaf, dict):
                for condition, conditional_leaf in leaf.items():
                    replace.append(
                        {
                            "match": match_key,
                            "if_value": condition,
                            "replace_with": _substitute_leaf(conditional_leaf, legacy),
                        }
                    )
            else:
                replace.append(
                    {"match": match_key, "replace_with": _substitute_leaf(leaf, legacy)}
                )

        config = {k: v for k, v in entry.items() if k != "find" and isinstance(k, str)}
        config["file"] = path
        config["replace"] = replace
        configs.append(config)
    return configs


def _substitute_leaf(leaf, legacy: dict):
    """Only string leaves are substituted; other JSON types pass through."""
    if isinstance(leaf, str):
        return substitute_placeholders(leaf, legacy)
    return leaf


def process_configuration(server) -> dict:
    egg = server.egg
    legacy = legacy_structure_for_server(server)
    return {
        "startup": _convert_startup(_inherit(egg, "config_startup")),
        "stop": _convert_stop(_inherit(egg, "config_stop")),
        "configs": _convert_files(_inherit(egg, "config_files"), legacy),
    }
