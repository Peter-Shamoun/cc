from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import duckdb

from .reference_codes import CARC_DESCRIPTIONS, CATEGORY_OF_CARC, DENIAL_CARCS, PROCEDURE_CODES, RARC_DESCRIPTIONS
from .semantic_layer import APPEND_RELATIONS


@dataclass
class LakeViews:
    version: str
    view_sql_by_relation: dict[str, str]
    allowed_prefixes: list[str]
    secret_sql: Callable[[str, str], str] | None
    extensions_to_load: tuple[str, ...] = ("httpfs",)
    session_memory_limit: str = "2GB"
    preserve_insertion_order: bool = True


class IdentifierColumnExposed(PermissionError):
    pass


def open_hardened_connection(lake_views: LakeViews, escalate: bool,
                             before_configuration_lock=None) -> duckdb.DuckDBPyConnection:
    prefixes = lake_views.allowed_prefixes
    con = duckdb.connect(config={"autoinstall_known_extensions": False, "autoload_known_extensions": False,
                                 "allow_persistent_secrets": False})
    for extension in lake_views.extensions_to_load:
        con.execute(f"LOAD {extension}")
    if lake_views.secret_sql is not None:
        for i, prefix in enumerate(prefixes):
            con.execute(lake_views.secret_sql(prefix, f"s3_gold_{i}"))
    con.execute("CREATE SCHEMA gold")
    create_reference_tables(con)
    for relation, view_sql in lake_views.view_sql_by_relation.items():
        if relation.startswith("gold."):
            con.execute(f"CREATE VIEW {relation} AS {view_sql}")
    if escalate:
        con.execute("CREATE SCHEMA lossless")
        for rel in APPEND_RELATIONS:
            con.execute(f"CREATE VIEW {rel} AS {lake_views.view_sql_by_relation[rel]}")
        refuse_identifier_columns(con)
    con.execute("SET temp_directory = ''")
    con.execute(f"SET memory_limit = '{lake_views.session_memory_limit}'")
    if not lake_views.preserve_insertion_order:
        con.execute("SET preserve_insertion_order = false")
    con.execute("SET enable_external_file_cache = true")
    con.execute("SET parquet_metadata_cache = true")
    con.execute("SET allow_unredacted_secrets = false")
    if before_configuration_lock is not None:
        before_configuration_lock(con)
    con.execute("SET allowed_directories = ?", [prefixes])
    con.execute("SET enable_external_access = false")
    con.execute("SET lock_configuration = true")
    return con


def create_reference_tables(con: duckdb.DuckDBPyConnection) -> None:
    con.execute("CREATE TABLE gold.carc_code(cas_reason_code VARCHAR, description VARCHAR, "
                "is_denial_reason BOOLEAN, denial_category VARCHAR)")
    con.executemany("INSERT INTO gold.carc_code VALUES (?, ?, ?, ?)",
                    [(code, description, code in DENIAL_CARCS, CATEGORY_OF_CARC.get(code))
                     for code, description in CARC_DESCRIPTIONS.items()])
    con.execute("CREATE TABLE gold.rarc_code(remark_code VARCHAR, description VARCHAR)")
    con.executemany("INSERT INTO gold.rarc_code VALUES (?, ?)", list(RARC_DESCRIPTIONS.items()))
    con.execute("CREATE TABLE gold.procedure_code(procedure_code VARCHAR, description VARCHAR, category VARCHAR)")
    con.executemany("INSERT INTO gold.procedure_code VALUES (?, ?, ?)",
                    [(code, description, category) for code, (description, category) in PROCEDURE_CODES.items()])


def refuse_identifier_columns(con: duckdb.DuckDBPyConnection) -> None:
    from analyzer.tools import is_phi_column
    exposed = [f"{schema}.{table}.{column}" for schema, table, column in con.execute(
        "SELECT schema_name, table_name, column_name FROM duckdb_columns() WHERE schema_name = 'lossless'").fetchall()
        if is_phi_column(column)]
    if exposed:
        con.close()
        raise IdentifierColumnExposed(f"escalated session refused: identifier columns {exposed[:5]}")
