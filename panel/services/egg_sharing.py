"""
Egg export/import in the PTDL file format, ported from
app/Actions/Eggs/Sharing/{ExportEgg,ImportEgg,UpdateEggFromImport}.

Exports are always PTDL_v2 and self-contained: config and install-script
inheritance is resolved so the file carries everything, which is why imports
never set config_from / copy_script_from. Imports accept PTDL_v1 and PTDL_v2.
"""

import json
import re
import uuid as uuid_module

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from panel.core.models import Egg, EggVariable, Tag, Taggable

EXPORT_VERSION = "PTDL_v2"
RESERVED_ENV_NAMES = {
    "SERVER_MEMORY", "SERVER_IP", "SERVER_PORT", "ENV", "HOME",
    "USER", "STARTUP", "SERVER_UUID", "UUID",
}
ENV_VARIABLE_REGEX = re.compile(r"^[\w]{1,191}$")


class InvalidEggFile(serializers.ValidationError):
    def __init__(self, field: str, reason: str = "missing or invalid"):
        super().__init__({"import_file": [f'The egg field "{field}" is {reason}.']})


# -- Export -------------------------------------------------------------------


def _inherit(egg: Egg, column: str):
    value = getattr(egg, column)
    if value is not None or egg.config_from_id is None:
        return value
    return getattr(egg.config_from, column)


def _copy_script(egg: Egg) -> dict:
    parent = egg.copy_script_from
    script = egg.script_install
    if script is None and parent is not None:
        script = parent.script_install
    return {
        "script": script,
        "container": parent.script_container if parent else egg.script_container,
        "entrypoint": parent.script_entry if parent else egg.script_entry,
    }


def export_egg(egg: Egg) -> dict:
    return {
        "_comment": "DO NOT EDIT: FILE GENERATED AUTOMATICALLY BY PTERODACTYL PANEL - PTERODACTYL.IO",
        "meta": {"version": EXPORT_VERSION, "update_url": egg.update_url},
        "exported_at": timezone.now().isoformat(timespec="seconds"),
        "name": egg.name,
        "author": egg.author,
        "description": egg.description,
        "features": egg.features,
        "tags": sorted(tag.slug for tag in egg.tags),
        "docker_images": egg.docker_images or {},
        "file_denylist": [
            entry for entry in (_inherit(egg, "file_denylist") or []) if entry
        ],
        "startup": egg.startup,
        "config": {
            "files": _inherit(egg, "config_files"),
            "startup": _inherit(egg, "config_startup"),
            "logs": _inherit(egg, "config_logs"),
            "stop": _inherit(egg, "config_stop"),
        },
        "scripts": {"installation": _copy_script(egg)},
        "variables": [
            {
                "name": variable.name,
                "description": variable.description,
                "env_variable": variable.env_variable,
                "default_value": variable.default_value,
                "user_viewable": variable.user_viewable,
                "user_editable": variable.user_editable,
                "rules": variable.rules or "",
                "field_type": "text",  # backwards compatibility; ignored on import
            }
            for variable in egg.variables.all()
        ],
    }


# -- Import -------------------------------------------------------------------


def _require(data: dict, path: str, expected, *, nullable: bool = False):
    current = data
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            if nullable:
                return None
            raise InvalidEggFile(path)
        current = current[part]
    if current is None:
        if nullable:
            return None
        raise InvalidEggFile(path)
    if not isinstance(current, expected):
        raise InvalidEggFile(path)
    return current


def _json_string(data: dict, path: str):
    value = _require(data, path, str, nullable=True)
    if value is not None:
        try:
            json.loads(value)
        except ValueError:
            raise InvalidEggFile(path)
    return value


def parse_egg_file(data) -> dict:
    """Validate an uploaded egg definition and normalize it to column values
    plus `variables` and `tags` (tags is None when the key was absent)."""
    if not isinstance(data, dict):
        raise InvalidEggFile("meta.version")

    version = _require(data, "meta.version", str)
    if version not in ("PTDL_v1", "PTDL_v2"):
        raise InvalidEggFile("meta.version")

    name = _require(data, "name", str)
    author = _require(data, "author", str)
    if "@" not in author:
        raise InvalidEggFile("author", "invalid: must be an email address")

    if version == "PTDL_v2":
        docker_images = _require(data, "docker_images", dict)
    else:
        images = data.get("images") or ([data["image"]] if data.get("image") else [])
        if not isinstance(images, list) or not images:
            raise InvalidEggFile("images")
        docker_images = {image: image for image in images if isinstance(image, str)}
    if not docker_images:
        raise InvalidEggFile("docker_images")

    denylist = data.get("file_denylist") or []
    if isinstance(denylist, str):
        denylist = [denylist]
    if not isinstance(denylist, list):
        raise InvalidEggFile("file_denylist")
    denylist = [entry for entry in denylist if isinstance(entry, str) and entry]

    variables = data.get("variables", [])
    if not isinstance(variables, list):
        raise InvalidEggFile("variables")
    seen_env = set()
    parsed_variables = []
    for index, raw in enumerate(variables):
        if not isinstance(raw, dict):
            raise InvalidEggFile(f"variables.{index}")
        parsed = {}
        for field, expected in (
            ("name", str), ("description", str), ("env_variable", str),
            ("default_value", str), ("user_viewable", bool),
            ("user_editable", bool), ("rules", str),
        ):
            if field not in raw or not isinstance(raw[field], expected):
                raise InvalidEggFile(f"variables.{index}.{field}")
            parsed[field] = raw[field]
        env = parsed["env_variable"]
        if (
            not ENV_VARIABLE_REGEX.match(env)
            or env.upper() in RESERVED_ENV_NAMES
            or env in seen_env
        ):
            raise InvalidEggFile(f"variables.{index}.env_variable", "invalid or reserved")
        seen_env.add(env)
        parsed_variables.append(parsed)

    tags = data.get("tags")
    if tags is not None:
        if not isinstance(tags, list):
            raise InvalidEggFile("tags")
        tags = sorted(
            {tag.strip() for tag in tags if isinstance(tag, str) and tag.strip()}
        )

    features = _require(data, "features", list, nullable=True)
    if features is not None:
        features = [entry for entry in features if isinstance(entry, str)]

    return {
        "attributes": {
            "name": name,
            "description": _require(data, "description", str, nullable=True),
            "features": features,
            "docker_images": docker_images,
            "file_denylist": denylist,
            "update_url": _require(data, "meta.update_url", str, nullable=True),
            "startup": _require(data, "startup", str, nullable=True),
            "config_files": _json_string(data, "config.files"),
            "config_startup": _json_string(data, "config.startup"),
            "config_logs": _json_string(data, "config.logs"),
            "config_stop": _require(data, "config.stop", str, nullable=True),
            "script_install": _require(data, "scripts.installation.script", str, nullable=True),
            "script_entry": _require(data, "scripts.installation.entrypoint", str),
            "script_container": _require(data, "scripts.installation.container", str),
        },
        "author": author,
        "variables": parsed_variables,
        "tags": tags,
    }


def _sync_tags(egg: Egg, slugs: list[str]):
    Taggable.objects.filter(taggable_type="egg", taggable_id=egg.id).delete()
    for slug in slugs:
        tag, _ = Tag.objects.get_or_create(
            slug=slug.lower(), defaults={"name": slug}
        )
        Taggable.objects.create(
            tag=tag, kind="egg", taggable_type="egg", taggable_id=egg.id
        )


def import_egg(parsed: dict) -> Egg:
    """Create a new, self-contained egg from a parsed definition."""
    with transaction.atomic():
        egg = Egg.objects.create(
            uuid=str(uuid_module.uuid4()),
            author=parsed["author"],
            **parsed["attributes"],
        )
        EggVariable.objects.bulk_create(
            [EggVariable(egg=egg, **variable) for variable in parsed["variables"]]
        )
        if parsed["tags"] is not None:
            _sync_tags(egg, parsed["tags"])
    return egg


def update_egg_from_import(egg: Egg, parsed: dict) -> Egg:
    """Update an existing egg in place. Variables are synced destructively:
    anything not in the file is deleted. Author and uuid are preserved."""
    with transaction.atomic():
        for field, value in parsed["attributes"].items():
            setattr(egg, field, value)
        egg.save()

        imported_envs = set()
        for variable in parsed["variables"]:
            imported_envs.add(variable["env_variable"])
            EggVariable.objects.update_or_create(
                egg=egg, env_variable=variable["env_variable"], defaults=variable
            )
        egg.variables.exclude(env_variable__in=imported_envs).delete()

        if parsed["tags"] is not None:
            _sync_tags(egg, parsed["tags"])
    egg.refresh_from_db()
    return egg
