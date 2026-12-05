import sqlite3

import pytest

from app.database import QueryError, dataset_stats, execute_query, ingest, initialize, insert_rows
from app.examples import EXAMPLES
from app.netcdf import parse_netcdf


@pytest.fixture
def conn(make_nc):
    conn = sqlite3.connect(':memory:')
    initialize(conn)
    insert_rows(conn, parse_netcdf(make_nc(), 'test.nc'))
    yield conn
    conn.close()


@pytest.mark.parametrize('sql', [
    'DROP TABLE observations', 'DELETE FROM observations', 'UPDATE observations SET temperature_c=99',
    "ATTACH DATABASE 'secret.db' AS secret", 'SELECT * FROM observations; DROP TABLE observations',
    'SELECT * FROM sqlite_master', 'SELECT * FROM permanent.observations',
    'SELECT * FROM other_source', 'SELECT 25 AS invented_temperature', 'SELECT temperature_c * 1e999 FROM observations', "SELECT load_extension('evil') FROM observations", "SELECT readfile('secret.txt') FROM observations",
    "SELECT * FROM pragma_table_info('observations')", 'SELECT randomblob(99999999)',
    'WITH RECURSIVE x(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM x) SELECT * FROM x',
    'WITH observations AS (SELECT * FROM sqlite_master) SELECT * FROM observations',
])
def test_unsafe_sql_rejected_without_mutation(conn, sql):
    with pytest.raises(QueryError):
        execute_query(conn, sql)
    assert dataset_stats(conn)['observations'] == 3


@pytest.mark.parametrize('example', EXAMPLES)
def test_every_example_executes(conn, example):
    result = execute_query(conn, example['sql'])
    assert result['columns']


def test_cte_aggregate_and_result_cap(conn):
    result = execute_query(conn, 'WITH x AS (SELECT temperature_c FROM observations) SELECT AVG(temperature_c) AS mean FROM x')
    assert result['rows'][0]['mean'] == 20
    result = execute_query(conn, 'SELECT * FROM observations', limit=2)
    assert len(result['rows']) == 2 and result['truncated']


def test_timeout_and_duplicate_columns(conn):
    with pytest.raises(QueryError, match='time limit'):
        execute_query(conn, 'SELECT count(*) FROM observations a CROSS JOIN observations b CROSS JOIN observations c CROSS JOIN observations d CROSS JOIN observations e CROSS JOIN observations f CROSS JOIN observations g CROSS JOIN observations h', timeout=-1)
    with pytest.raises(QueryError, match='unique aliases'):
        execute_query(conn, 'SELECT temperature_c, temperature_c FROM observations')


def test_idempotent_import_is_atomic(make_nc, tmp_path):
    path = tmp_path / 'db.sqlite3'
    parsed = parse_netcdf(make_nc(), 'test.nc')
    assert ingest(path, parsed)
    assert not ingest(path, parsed)
    with sqlite3.connect(path) as conn:
        assert dataset_stats(conn)['observations'] == 3
