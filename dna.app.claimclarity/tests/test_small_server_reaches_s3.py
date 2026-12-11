"""The small DuckDB server sends requests to the simulated S3 endpoint (SigV4, over HTTP) and reads a parquet file."""

import duckdb
import pytest

from tests.conftest import TINY_BUCKET, TINY_PARQUET_KEY

PARQUET_URL = f"s3://{TINY_BUCKET}/{TINY_PARQUET_KEY}"


def test_s3_refuses_a_read_without_credentials(tiny_s3):
    aws, _ = tiny_s3
    server = duckdb.connect()
    server.execute("LOAD httpfs")
    server.execute(f"CREATE SECRET no_key (TYPE s3, KEY_ID 'AKIAUNKNOWN', SECRET 'x', ENDPOINT '{aws.serve().host_port}', "
                   "URL_STYLE 'path', USE_SSL false)")
    with pytest.raises(duckdb.Error):
        server.execute(f"SELECT * FROM read_parquet('{PARQUET_URL}')").fetchall()
