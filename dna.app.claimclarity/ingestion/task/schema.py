"""The silver DDL as Arrow schemas: the task's only contract. schema/01_lossless_edi_schema.sql is the live LABCORP
silver; schema/02_a277_schema.sql adds the a277.* tables, written only where accept_277 is set (settings.py), and
schema/03_hl7_schema.sql the hl7.* tables, written only where accept_hl7 is set."""
from functools import lru_cache
from pathlib import Path

import duckdb
import pyarrow as pa

SCHEMA_VERSION = "2"                    # edi.ingest_run.schema_version of the live silver
DDL = "\n".join(path.read_text() for path in sorted(Path(__file__).with_name("schema").glob("*.sql")))


@lru_cache(maxsize=1)
def schemas() -> dict[str, pa.Schema]:
    with duckdb.connect() as connection:
        connection.execute(DDL)
        result = {}
        tables = connection.execute(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_type = 'BASE TABLE'"
        ).fetchall()
        for namespace, name in tables:
            table = f"{namespace}.{name}"
            arrow = connection.sql(f"SELECT * FROM {table} LIMIT 0").to_arrow_table().schema
            required = {row[0] for row in connection.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = ? AND table_name = ? AND is_nullable = 'NO'",
                [namespace, name],
            ).fetchall()}
            result[table] = pa.schema([
                pa.field(field.name, field.type, nullable=field.name not in required)
                for field in arrow
            ])
        return result


def conform(table: str, rows: list[dict] | pa.Table) -> pa.Table:
    schema = schemas()[table]
    if isinstance(rows, list):
        unknown = set().union(*(row.keys() for row in rows)) - set(schema.names)
        if unknown:
            raise ValueError(f"{table}: unknown columns {sorted(unknown)}")
        result = pa.Table.from_pylist(rows, schema=schema)
    else:
        unknown = set(rows.column_names) - set(schema.names)
        if unknown:
            raise ValueError(f"{table}: unknown columns {sorted(unknown)}")
        result = pa.Table.from_arrays([
            rows[field.name].cast(field.type, safe=True) if field.name in rows.column_names
            else pa.nulls(rows.num_rows, field.type) for field in schema
        ], schema=schema)
    missing = [field.name for field in schema if not field.nullable and result[field.name].null_count]
    if missing:
        raise ValueError(f"{table}: NULL in required columns {missing}")
    return result
