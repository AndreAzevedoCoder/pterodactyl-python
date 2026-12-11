"""
The server configuration blobs Wings consumes, ported from
ServerConfigurationStructureService and EnvironmentService.

The shapes here are a wire contract with the Wings Go daemon — key names,
nesting and JSON types must not drift. ``settings`` is the modern blob served
from /api/remote/servers; the legacy blob feeds egg config-file placeholder
substitution (eggs reference ``{{server.build.memory}}`` etc. against it).
"""

from panel.core.models import Server


def environment_for_server(server: Server) -> dict:
    """Environment variables for the server. Values stay JSON scalars (no
    stringification): ints remain ints, bools remain bools."""
    environment = {}
    for variable in server.resolved_variables():
        value = variable.server_value
        if value is None:
            value = variable.default_value
        environment[variable.env_variable] = value

    environment["STARTUP"] = server.startup
    environment["P_SERVER_LOCATION"] = server.node.location.short
    environment["P_SERVER_UUID"] = server.uuid
    environment["P_SERVER_ALLOCATION_LIMIT"] = server.allocation_limit
    return environment


def allocation_mappings(server: Server) -> dict:
    """Ports keyed by IP. Allocations on a different node than the server
    (mid-transfer) are skipped."""
    mappings: dict[str, list[int]] = {}
    for allocation in server.allocations.all():
        if allocation.node_id != server.node_id:
            continue
        mappings.setdefault(allocation.ip, []).append(allocation.port)
    return mappings


def _inherited_file_denylist(egg):
    # Unlike the config_* accessors, the parent's denylist always wins when a
    # config parent is set.
    if egg.config_from_id is None:
        return egg.file_denylist
    return egg.config_from.file_denylist


def settings_for_server(server: Server) -> dict:
    egg = server.egg
    allocation = server.allocation
    return {
        "uuid": server.uuid,
        "meta": {"name": server.name, "description": server.description},
        "suspended": server.is_suspended(),
        "environment": environment_for_server(server),
        # The raw startup string; Wings substitutes {{VARS}} itself.
        "invocation": server.startup,
        "skip_egg_scripts": server.skip_scripts,
        "build": {
            "memory_limit": server.memory,
            "swap": server.swap,
            "io_weight": server.io,
            "cpu_limit": server.cpu,
            "threads": server.threads,
            "disk_space": server.disk,
            "oom_disabled": server.oom_disabled,
        },
        "container": {"image": server.image, "requires_rebuild": False},
        "allocations": {
            "force_outgoing_ip": egg.force_outgoing_ip,
            "default": {"ip": allocation.ip, "port": allocation.port},
            "mappings": allocation_mappings(server),
        },
        "mounts": [
            {"source": m.source, "target": m.target, "read_only": m.read_only}
            for m in server.mounts.all()
        ],
        "egg": {"id": egg.uuid, "file_denylist": _inherited_file_denylist(egg)},
    }


def legacy_structure_for_server(server: Server) -> dict:
    """The legacy blob egg config placeholders resolve against."""
    ports: dict[str, list[int]] = {}
    for allocation in server.allocations.all():
        ports.setdefault(allocation.ip, []).append(allocation.port)

    allocation = server.allocation
    return {
        "uuid": server.uuid,
        "build": {
            "default": {"ip": allocation.ip, "port": allocation.port},
            "ports": ports,
            "env": environment_for_server(server),
            "oom_disabled": server.oom_disabled,
            "memory": int(server.memory),
            "swap": int(server.swap),
            "io": int(server.io),
            "cpu": int(server.cpu),
            "threads": server.threads,
            "disk": int(server.disk),
            "image": server.image,
        },
        "service": {"egg": server.egg.uuid, "skip_scripts": server.skip_scripts},
        "rebuild": False,
        "suspended": 1 if server.is_suspended() else 0,
    }
