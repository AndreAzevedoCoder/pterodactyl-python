"""
The Wings config.yml blob for a node, ported from Node::getConfiguration().
Wings consumes this verbatim (via the admin UI or POST /api/update), so key
names and nesting must not drift.
"""

from django.conf import settings

from panel.core.laravel import encrypter


def node_configuration(node) -> dict:
    return {
        "debug": False,
        "uuid": node.uuid,
        "token_id": node.daemon_token_id,
        "token": encrypter().decrypt(node.daemon_token),
        "api": {
            "host": "0.0.0.0",
            "port": node.daemon_listen,
            "ssl": {
                "enabled": (not node.behind_proxy) and node.scheme == "https",
                "cert": f"/etc/letsencrypt/live/{node.fqdn.lower()}/fullchain.pem",
                "key": f"/etc/letsencrypt/live/{node.fqdn.lower()}/privkey.pem",
            },
            "upload_limit": node.upload_size,
        },
        "system": {
            "data": node.daemon_base,
            "sftp": {"bind_port": node.daemon_sftp},
        },
        "allowed_mounts": [mount.source for mount in node.mounts.all()],
        "remote": settings.APP_URL.rstrip("/"),
    }
