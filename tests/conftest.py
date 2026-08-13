"""Shared fixtures: small on-disk datasets the core layer can be run against."""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pqview.core.engine import Engine  # noqa: E402
from pqview.core.schema import Schema  # noqa: E402
from pqview.core.sources import Source  # noqa: E402


def _people_table(version: int = 1) -> pa.Table:
    """A tiny table with one column of every interesting kind."""
    ids = [1, 2, 3, 4, 5] if version == 1 else [2, 3, 4, 5, 6]
    return pa.table(
        {
            "id": pa.array(ids, pa.int64()),
            "name": pa.array(
                ["ada", "grace", "alan", None, "edsger"]
                if version == 1
                else ["grace", "alan", None, "edsger", "barbara"],
                pa.string(),
            ),
            "score": pa.array(
                [10.5, 20.0, 30.25, 40.0, None] if version == 1 else [20.0, 31.25, 40.0, None, 5.5],
                pa.float64(),
            ),
            "active": pa.array(
                [True, False, True, None, True]
                if version == 1
                else [False, False, True, None, True],
                pa.bool_(),
            ),
            "joined": pa.array(
                [dt.date(2020, 1, 1 + i) for i in range(5)],
                pa.date32(),
            ),
            "seen_at": pa.array(
                [dt.datetime(2024, 3, 1, 12, i) for i in range(5)],
                pa.timestamp("us"),
            ),
            "tags": pa.array([["a"], ["a", "b"], [], None, ["c"]], pa.list_(pa.string())),
        }
    )


@pytest.fixture
def people_path(tmp_path: Path) -> Path:
    path = tmp_path / "people.parquet"
    pq.write_table(_people_table(1), path)
    return path


@pytest.fixture
def people_v2_path(tmp_path: Path) -> Path:
    path = tmp_path / "people_v2.parquet"
    table = _people_table(2)
    table = table.append_column("extra", pa.array([1, 2, 3, 4, 5], pa.int32()))
    pq.write_table(table, path)
    return path


@pytest.fixture
def snapshots_dir(tmp_path: Path) -> Path:
    """Three monthly snapshots, the third with an extra column."""
    directory = tmp_path / "snapshots"
    directory.mkdir()
    for month in (1, 2, 3):
        columns = {
            "id": pa.array([1, 2, 3], pa.int64()),
            "region": pa.array(["north", "south", "north"], pa.string()),
            "amount": pa.array([month * 10.0, month * 20.0, month * 30.0], pa.float64()),
        }
        if month == 3:
            columns["note"] = pa.array(["x", None, "z"], pa.string())
        pq.write_table(pa.table(columns), directory / f"snap_{month:02d}.parquet")
    return directory


@pytest.fixture
def engine() -> Engine:
    eng = Engine()
    yield eng
    eng.close()


@pytest.fixture
def people_source(engine: Engine, people_path: Path) -> Source:
    return engine.register(Source.from_path(str(people_path)))


@pytest.fixture
def people_schema(people_source: Source) -> Schema:
    return people_source.schema
