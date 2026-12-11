"""
Remote MySQL user/database management on a configured database host, ported
from app/Actions/Databases/*.

Connects to the host with its stored (Laravel-encrypted) credentials and runs
the same statements the PHP panel issues. Requires the ``mysql`` extra
(mysqlclient); the views treat an ImportError as a configuration problem.
"""

import secrets
import string

from panel.core.laravel import encrypter

PASSWORD_ALPHABET = string.ascii_letters + string.digits + "!@#$%^&*"


def generate_password(length: int = 24) -> str:
    return "".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(length))


def _connect(host):
    import MySQLdb

    return MySQLdb.connect(
        host=host.host,
        port=host.port,
        user=host.username,
        passwd=encrypter().decrypt(host.password),
    )


def _ident(name: str) -> str:
    """Quote a MySQL identifier; names are panel-generated but quote anyway."""
    return "`" + name.replace("`", "``") + "`"


def create_database(host, database_name: str, username: str, remote: str, password: str,
                    max_connections: int = 0):
    connection = _connect(host)
    try:
        cursor = connection.cursor()
        cursor.execute(
            f"CREATE DATABASE IF NOT EXISTS {_ident(database_name)}"
        )
        cursor.execute(
            "CREATE USER %s@%s IDENTIFIED BY %s", (username, remote, password)
        )
        grant = (
            f"GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, DROP, REFERENCES, INDEX, "
            f"ALTER, CREATE TEMPORARY TABLES, CREATE VIEW, SHOW VIEW, CREATE ROUTINE, "
            f"ALTER ROUTINE, EXECUTE, EVENT, TRIGGER ON {_ident(database_name)}.* TO %s@%s"
        )
        if max_connections:
            grant += f" WITH MAX_USER_CONNECTIONS {int(max_connections)}"
        cursor.execute(grant, (username, remote))
        cursor.execute("FLUSH PRIVILEGES")
        connection.commit()
    finally:
        connection.close()


def rotate_password(host, username: str, remote: str, new_password: str):
    connection = _connect(host)
    try:
        cursor = connection.cursor()
        cursor.execute(
            "ALTER USER %s@%s IDENTIFIED BY %s", (username, remote, new_password)
        )
        cursor.execute("FLUSH PRIVILEGES")
        connection.commit()
    finally:
        connection.close()


def delete_database(host, database_name: str, username: str, remote: str):
    connection = _connect(host)
    try:
        cursor = connection.cursor()
        cursor.execute(f"DROP DATABASE IF EXISTS {_ident(database_name)}")
        cursor.execute("DROP USER IF EXISTS %s@%s", (username, remote))
        cursor.execute("FLUSH PRIVILEGES")
        connection.commit()
    finally:
        connection.close()
