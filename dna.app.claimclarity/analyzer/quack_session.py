from __future__ import annotations

import datetime as dt
import json
import math
import re
import socket
import weakref
from decimal import Decimal

import duckdb

QUACK_CATALOG = "query_service_session"
CONTROL_RESPONSE_MAX_BYTES = 64 * 1024
_QUACK_URI = re.compile(r"quack:localhost:(\d{1,5})")
_QUACK_TOKEN = re.compile(r"[A-Za-z0-9_-]{20,128}")
_PARAMETER_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[1-9][0-9]*")


class QueryServiceRefused(PermissionError):
    pass


class QueryServiceClient:
    def __init__(self, control_socket_path):
        self.control_socket_path = str(control_socket_path)

    def request(self, payload: dict) -> dict:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.connect(self.control_socket_path)
            connection.sendall(json.dumps(payload).encode() + b"\n")
            response = connection.makefile("rb").readline(CONTROL_RESPONSE_MAX_BYTES)
        if not response:
            raise QueryServiceRefused("query service closed the control connection")
        decoded = json.loads(response)
        if "error" in decoded:
            raise QueryServiceRefused(f"{decoded['error']['type']}: {decoded['error']['message']}")
        return decoded

    def open_session(self, customer: str, user: str, escalate: bool, request_id: str) -> dict:
        return self.request({"action": "open_session", "customer": customer, "user": user, "escalate": escalate,
                             "request_id": request_id})["session"]

    def close_session(self, session_id: str, quack_token: str) -> bool:
        return self.request({"action": "close_session", "session_id": session_id,
                             "quack_token": quack_token})["closed"]


def _close_local_and_remote(local, close_remote_session) -> None:
    try:
        local.close()
    finally:
        try:
            close_remote_session()
        except (OSError, QueryServiceRefused):
            pass


class QuackSessionConnection:
    def __init__(self, quack_uri: str, quack_token: str, close_remote_session=lambda: None):
        port = _QUACK_URI.fullmatch(quack_uri)
        if port is None or _QUACK_TOKEN.fullmatch(quack_token) is None:
            raise QueryServiceRefused("the query service returned an unexpected Quack URI or token")
        local = duckdb.connect(config={"autoinstall_known_extensions": False, "autoload_known_extensions": False,
                                       "allow_persistent_secrets": False})
        local.execute("LOAD httpfs")
        local.execute("LOAD quack")
        local.execute(f"ATTACH '{quack_uri}' AS {QUACK_CATALOG} (TYPE quack, TOKEN '{quack_token}', DISABLE_SSL true)")
        local.execute("SET allowed_directories = ?", [[f"http://localhost:{port.group(1)}/"]])
        local.execute("SET enable_external_access = false")
        local.execute("SET lock_configuration = true")
        self._connection_id = local.execute("SELECT quack_connection_id(?)", [QUACK_CATALOG]).fetchone()[0]
        self._local = local
        self._quack_uri, self._quack_token = quack_uri, quack_token
        self._cursors: list[QuackSessionConnection] = []
        self._finalizer = weakref.finalize(self, _close_local_and_remote, local, close_remote_session)

    def execute(self, sql: str, parameters: dict | list | tuple | None = None):
        return self._local.execute("FROM quack_query_by_name(?, ?)", [QUACK_CATALOG, inline_parameters(sql, parameters)])

    def cursor(self) -> "QuackSessionConnection":
        made = QuackSessionConnection(self._quack_uri, self._quack_token)
        self._cursors.append(made)
        return made

    def interrupt(self) -> None:
        self._local.cursor().execute("FROM quack_cancel(?, ?)", [QUACK_CATALOG, self._connection_id]).fetchall()
        for made in list(self._cursors):
            made.interrupt()

    def close(self) -> None:
        for made in list(self._cursors):
            made.close()
        self._finalizer()


def render_sql_literal(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "'nan'::DOUBLE"
        if math.isinf(value):
            return "'inf'::DOUBLE" if value > 0 else "'-inf'::DOUBLE"
        return f"{value!r}::DOUBLE"
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("a non-finite Decimal has no SQL literal")
        _sign, digits, exponent = value.as_tuple()
        scale = max(0, -exponent)
        if max(len(digits) + max(exponent, 0), scale) > 38:
            raise ValueError("a Decimal wider than DECIMAL(38) has no exact SQL literal")
        return f"{format(value, 'f')}::DECIMAL(38, {scale})"
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError("a string parameter may not contain NUL")
        return "'" + value.replace("'", "''") + "'"
    if isinstance(value, dt.datetime):
        return f"{'TIMESTAMPTZ' if value.tzinfo else 'TIMESTAMP'} '{value.isoformat(sep=' ')}'"
    if isinstance(value, dt.date):
        return f"DATE '{value.isoformat()}'"
    if isinstance(value, dt.time) and value.tzinfo is None:
        return f"TIME '{value.isoformat()}'"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(render_sql_literal(item) for item in value) + "]"
    raise TypeError(f"no SQL literal for a parameter of type {type(value).__name__}")


def _placeholders(sql: str) -> list[tuple[int, int, str | int | None]]:
    tokens = duckdb.tokenize(sql)
    found = []
    for index, (start, kind) in enumerate(tokens):
        if kind != duckdb.token_type.operator:
            continue
        end = tokens[index + 1][0] if index + 1 < len(tokens) else len(sql)
        text = sql[start:end].rstrip()
        if text == "?":
            found.append((start, start + 1, None))
        elif text == "$":
            if index + 1 >= len(tokens) or tokens[index + 1][0] != start + 1:
                raise ValueError("a '$' that is not a parameter placeholder")
            name_end = tokens[index + 2][0] if index + 2 < len(tokens) else len(sql)
            name = sql[start + 1:name_end].rstrip()
            if not _PARAMETER_NAME.fullmatch(name):
                raise ValueError(f"unsupported parameter placeholder ${name[:40]}")
            found.append((start, start + 1 + len(name), int(name) if name.isdigit() else name))
        elif "?" in text or "$" in text:
            raise ValueError(f"unsupported operator {text[:20]!r} next to a parameter placeholder")
    return found


def inline_parameters(sql: str, parameters: dict | list | tuple | None) -> str:
    placeholders = _placeholders(sql)
    if not placeholders:
        if parameters:
            raise ValueError("parameters were given but the statement has no placeholder")
        return sql
    if parameters is None:
        raise ValueError("the statement has placeholders but no parameters were given")
    kinds = {type(key) for _, _, key in placeholders}
    if isinstance(parameters, dict):
        if kinds != {str}:
            raise ValueError("named parameters need $name placeholders only")
        used = {key for _, _, key in placeholders}
        if used != set(parameters):
            raise ValueError(f"parameters {sorted(set(parameters) ^ used)} are missing or unused")
        values = lambda key, position: parameters[key]
    elif isinstance(parameters, (list, tuple)):
        if len(kinds) != 1 or kinds == {str}:
            raise ValueError("positional parameters need either ? or $N placeholders")
        used = set(range(len(placeholders))) if kinds == {type(None)} else {key - 1 for _, _, key in placeholders}
        if used != set(range(len(parameters))):
            raise ValueError(f"{len(parameters)} positional parameters for placeholders {sorted(used)}")
        values = lambda key, position: parameters[position if key is None else key - 1]
    else:
        raise TypeError("parameters are a dict, list or tuple")
    pieces, cursor = [], 0
    for position, (start, end, key) in enumerate(placeholders):
        pieces += [sql[cursor:start], render_sql_literal(values(key, position))]
        cursor = end
    rendered = "".join(pieces) + sql[cursor:]
    if _placeholders(rendered):
        raise ValueError("a rendered parameter produced a placeholder")
    return rendered
