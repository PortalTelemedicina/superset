# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
"""SQL injection hardening tests for the dashboard freshness service."""

from collections import defaultdict
from unittest.mock import MagicMock

import pytest

from superset.extensions.portal.services.dashboard_freshness import (
    _build_bigquery_metadata_query,
    _collect_bigquery_tables,
    _query_bigquery_metadata,
)

MALICIOUS_TABLES = [
    "t\\') OR TRUE; DROP TABLE ds.x; --",
    "t'; SELECT 1; --",
    "t` WHERE 1=1; --",
    "t.u",
    "t u",
    "",
]
MALICIOUS_SCHEMAS = [
    "ds`.__TABLES__; DROP TABLE `p.ds.x`; SELECT 1 FROM `p.ds",
    "ds-1",
    "ds.x",
    "",
]
MALICIOUS_PROJECTS = [
    "proj`; DELETE FROM x WHERE TRUE; --",
    "Proj-123",
    "p",
]


def test_build_query_uses_bind_params_and_quoted_identifiers() -> None:
    query, params = _build_bigquery_metadata_query(
        "my-project", "my_dataset", {"b_table", "a-table"}
    )
    assert query == (
        "SELECT table_id, last_modified_time, type "
        "FROM `my-project`.`my_dataset`.__TABLES__ "
        "WHERE table_id IN (:table_id_0, :table_id_1)"
    )
    assert params == {"table_id_0": "a-table", "table_id_1": "b_table"}


def test_build_query_accepts_domain_scoped_project() -> None:
    query, _ = _build_bigquery_metadata_query("example.com:my-project", "ds", {"t"})
    assert "`example.com:my-project`.`ds`.__TABLES__" in query


@pytest.mark.parametrize("table_name", MALICIOUS_TABLES)
def test_build_query_rejects_malicious_table(table_name: str) -> None:
    with pytest.raises(ValueError, match="Invalid BigQuery"):
        _build_bigquery_metadata_query("my-project", "ds", {table_name})


@pytest.mark.parametrize("schema", MALICIOUS_SCHEMAS)
def test_build_query_rejects_malicious_schema(schema: str) -> None:
    with pytest.raises(ValueError, match="Invalid BigQuery"):
        _build_bigquery_metadata_query("my-project", schema, {"t"})


@pytest.mark.parametrize("catalog", MALICIOUS_PROJECTS)
def test_build_query_rejects_malicious_project(catalog: str) -> None:
    with pytest.raises(ValueError, match="Invalid BigQuery"):
        _build_bigquery_metadata_query(catalog, "ds", {"t"})


def test_query_metadata_does_not_execute_malicious_input() -> None:
    database = MagicMock()
    result = _query_bigquery_metadata(
        database, "my-project", "ds", {MALICIOUS_TABLES[0]}
    )
    assert result is None
    database.get_sqla_engine.assert_not_called()


def test_query_metadata_executes_with_bound_values() -> None:
    database = MagicMock()
    engine = database.get_sqla_engine.return_value.__enter__.return_value
    engine.execute.return_value.fetchall.return_value = []
    assert _query_bigquery_metadata(database, "my-project", "ds", {"t1"}) == []
    clause = engine.execute.call_args.args[0]
    assert "t1" not in str(clause)
    assert clause.compile().params == {"table_id_0": "t1"}


def _dataset(
    *,
    table_name: str = "t",
    schema: str = "ds",
    sql: str | None = None,
    extra: dict | None = None,
    dataset_id: int = 1,
) -> MagicMock:
    dataset = MagicMock()
    dataset.id = dataset_id
    dataset.table_name = table_name
    dataset.schema = schema
    dataset.catalog = None
    dataset.sql = sql
    dataset.extra_dict = extra or {}
    dataset.database.id = 10
    dataset.database.backend = "bigquery"
    dataset.database.get_default_catalog.return_value = "my-project"
    return dataset


def test_collect_skips_malicious_physical_table_name() -> None:
    skipped: dict[str, int] = defaultdict(int)
    tables, _ = _collect_bigquery_tables(
        [_dataset(table_name=MALICIOUS_TABLES[0]), _dataset(dataset_id=2)],
        skipped,
    )
    assert dict(tables) == {(10, "my-project", "ds"): {"t"}}
    assert skipped["missing"] == 1


def test_collect_skips_malicious_freshness_table_override() -> None:
    skipped: dict[str, int] = defaultdict(int)
    tables, _ = _collect_bigquery_tables(
        [
            _dataset(
                sql="SELECT 1",
                extra={"freshness_table": "proj`; DROP TABLE x; --.ds.t"},
            )
        ],
        skipped,
    )
    assert dict(tables) == {}
    assert skipped["missing"] == 1


def test_collect_accepts_valid_freshness_table_override() -> None:
    skipped: dict[str, int] = defaultdict(int)
    tables, _ = _collect_bigquery_tables(
        [_dataset(sql="SELECT 1", extra={"freshness_table": "other-proj.ds2.t2"})],
        skipped,
    )
    assert dict(tables) == {(10, "other-proj", "ds2"): {"t2"}}
