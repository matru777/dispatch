import os

import psycopg


def connection_options() -> dict[str, str | int]:
    return {
        "host": "127.0.0.1",
        "port": 55432,
        "dbname": os.environ["POSTGRES_DB"],
        "user": os.environ["POSTGRES_USER"],
        "password": os.environ["POSTGRES_PASSWORD"],
        "connect_timeout": 5,
    }


def connect() -> psycopg.Connection:
    return psycopg.connect(**connection_options())
