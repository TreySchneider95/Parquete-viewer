"""The engine and source layer, against real files on disk."""

from __future__ import annotations

from pathlib import Path

import pytest

from pqview.core.engine import Engine
from pqview.core.filters import Condition, Op
from pqview.core.query import QuerySpec, from_source
from pqview.core.schema import ColumnKind
from pqview.core.sources import Format, Source, SourceError, make_view_name, resolve_paths


class TestSourceResolution:
    def test_single_file(self, people_path: Path):
        paths, fmt = resolve_paths(str(people_path))
        assert paths == [str(people_path)]
        assert fmt is Format.PARQUET

    def test_directory_finds_every_parquet(self, snapshots_dir: Path):
        paths, fmt = resolve_paths(str(snapshots_dir))
        assert len(paths) == 3
        assert fmt is Format.PARQUET

    def test_glob(self, snapshots_dir: Path):
        paths, _ = resolve_paths(str(snapshots_dir / "snap_0*.parquet"))
        assert len(paths) == 3

    def test_missing_path_raises(self, tmp_path: Path):
        with pytest.raises(SourceError):
            resolve_paths(str(tmp_path / "nope.parquet"))

    def test_empty_directory_raises(self, tmp_path: Path):
        (tmp_path / "empty").mkdir()
        with pytest.raises(SourceError):
            resolve_paths(str(tmp_path / "empty"))

    def test_remote_uris_are_passed_through(self):
        paths, fmt = resolve_paths("s3://bucket/data.parquet")
        assert paths == ["s3://bucket/data.parquet"]
        assert fmt is Format.PARQUET

    def test_view_names_are_made_unique_and_safe(self):
        taken = {"my_data"}
        assert make_view_name("my data", taken) == "my_data_2"
        assert make_view_name("2024 sales") == "t_2024_sales"


class TestRegistration:
    def test_schema_is_classified(self, people_source: Source):
        schema = people_source.schema
        assert schema.get("id").kind is ColumnKind.NUMERIC
        assert schema.get("name").kind is ColumnKind.TEXT
        assert schema.get("active").kind is ColumnKind.BOOLEAN
        assert schema.get("joined").kind is ColumnKind.TEMPORAL
        assert schema.get("seen_at").kind is ColumnKind.TEMPORAL
        assert schema.get("tags").kind is ColumnKind.NESTED

    def test_row_count(self, engine: Engine, people_source: Source):
        assert engine.source_row_count(people_source) == 5

    def test_size_is_recorded(self, people_source: Source):
        assert people_source.size_bytes and people_source.size_bytes > 0

    def test_unregister_drops_the_view(self, engine: Engine, people_source: Source):
        engine.unregister(people_source.name)
        assert people_source.name not in engine.sources

    def test_bad_file_raises_rather_than_crashing(self, engine: Engine, tmp_path: Path):
        junk = tmp_path / "junk.parquet"
        junk.write_text("not a parquet file")
        with pytest.raises(SourceError):
            engine.register(Source.from_path(str(junk)))


class TestSchemaDrift:
    def test_union_by_name_fills_missing_columns_with_null(
        self, engine: Engine, snapshots_dir: Path
    ):
        # snap_03 has a "note" column the others lack; reading the directory as
        # one source should widen the schema rather than fail.
        source = engine.register(Source.from_path(str(snapshots_dir)))
        assert "note" in source.schema
        assert engine.source_row_count(source) == 9
        nulls = engine.scalar(
            f'SELECT count(*) FROM {from_source(source.name)} WHERE "note" IS NULL'
        )
        assert nulls == 7  # 6 from the first two files, 1 genuine null in snap_03


class TestQuerying:
    def test_filters_reach_the_data(self, engine: Engine, people_source: Source):
        spec = QuerySpec(base=from_source(people_source.name))
        spec.filters.add(Condition("score", Op.GE, [20]))
        assert engine.scalar(spec.count_sql(people_source.schema)) == 3

    def test_not_equals_includes_nulls(self, engine: Engine, people_source: Source):
        spec = QuerySpec(base=from_source(people_source.name))
        spec.filters.add(Condition("name", Op.NE, ["ada"]))
        # 5 rows, one is "ada", one is NULL -> NULL counts as "not ada".
        assert engine.scalar(spec.count_sql(people_source.schema)) == 4

    def test_search_matches_across_column_types(self, engine: Engine, people_source: Source):
        spec = QuerySpec(base=from_source(people_source.name))
        spec.search = "grace"
        assert engine.scalar(spec.count_sql(people_source.schema)) == 1

    def test_paging_is_stable_and_complete(self, engine: Engine, people_source: Source):
        """Every row appears exactly once when walked page by page."""
        spec = QuerySpec(base=from_source(people_source.name))
        seen: list[int] = []
        for offset in range(0, 5, 2):
            page = engine.fetch(spec.to_sql(people_source.schema, limit=2, offset=offset))
            seen.extend(page.table.column("id").to_pylist())
        assert sorted(seen) == [1, 2, 3, 4, 5]

    def test_sorting(self, engine: Engine, people_source: Source):
        spec = QuerySpec(base=from_source(people_source.name))
        spec.toggle_sort("score")
        spec.toggle_sort("score")  # descending
        rows = engine.fetch(spec.to_sql(people_source.schema, limit=5)).table.column("score")
        values = [v for v in rows.to_pylist() if v is not None]
        assert values == sorted(values, reverse=True)
        assert rows.to_pylist()[-1] is None  # nulls sort last

    def test_error_messages_are_trimmed(self, engine: Engine):
        from pqview.core.engine import EngineError

        with pytest.raises(EngineError) as info:
            engine.fetch("SELECT * FROM does_not_exist")
        message = str(info.value)
        assert "\n" not in message and len(message) < 400

    def test_arrow_types_are_classified(self, engine: Engine, people_source: Source):
        result = engine.fetch(f"SELECT * FROM {from_source(people_source.name)} LIMIT 1")
        assert result.schema.get("seen_at").kind is ColumnKind.TEMPORAL
        assert result.schema.get("tags").kind is ColumnKind.NESTED


class TestExport:
    def test_round_trip_through_parquet(self, engine: Engine, people_source: Source, tmp_path: Path):
        out = tmp_path / "out.parquet"
        spec = QuerySpec(base=from_source(people_source.name))
        spec.filters.add(Condition("score", Op.GE, [20]))
        engine.export(spec.to_sql(people_source.schema), str(out), "parquet")
        assert out.exists()
        reloaded = engine.register(Source.from_path(str(out), taken=engine.taken_names()))
        assert engine.source_row_count(reloaded) == 3

    def test_csv_export(self, engine: Engine, people_source: Source, tmp_path: Path):
        out = tmp_path / "out.csv"
        engine.export(f"SELECT * FROM {from_source(people_source.name)}", str(out), "csv")
        assert "id,name" in out.read_text().splitlines()[0]


class TestConcurrency:
    def test_child_engines_share_the_catalog(self, engine: Engine, people_source: Source):
        child = engine.child()
        assert child.scalar(f"SELECT count(*) FROM {from_source(people_source.name)}") == 5
        child.close()
