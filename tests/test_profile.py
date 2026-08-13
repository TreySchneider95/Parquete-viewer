"""Column profiling."""

from __future__ import annotations

from pqview.core.engine import Engine
from pqview.core.filters import Condition, Op
from pqview.core.profile import profile_column
from pqview.core.query import QuerySpec, from_source
from pqview.core.schema import ColumnKind
from pqview.core.sources import Source


class TestNumeric:
    def test_basic_statistics(self, engine: Engine, people_source: Source):
        column = people_source.schema.get("score")
        p = profile_column(engine, from_source(people_source.name), column)
        assert p.total == 5
        assert p.nulls == 1
        assert p.non_null == 4
        assert p.minimum == 10.5
        assert p.maximum == 40.0
        assert p.mean == (10.5 + 20.0 + 30.25 + 40.0) / 4
        assert p.error is None

    def test_null_fraction(self, engine: Engine, people_source: Source):
        p = profile_column(engine, from_source(people_source.name), people_source.schema.get("score"))
        assert p.null_fraction == 0.2

    def test_low_cardinality_numbers_get_a_value_list_not_a_histogram(
        self, engine: Engine, people_source: Source
    ):
        p = profile_column(engine, from_source(people_source.name), people_source.schema.get("id"))
        # Five distinct ids is a category list, not a distribution.
        assert p.top_values and not p.buckets

    def test_buckets_cover_the_range(self, engine: Engine, snapshots_dir, tmp_path):
        source = engine.register(Source.from_path(str(snapshots_dir)))
        p = profile_column(engine, from_source(source.name), source.schema.get("amount"))
        if p.buckets:
            assert p.buckets[0].lo == p.minimum
            assert p.buckets[-1].hi == p.maximum
            assert sum(b.count for b in p.buckets) == p.non_null


class TestText:
    def test_top_values_and_lengths(self, engine: Engine, people_source: Source):
        column = people_source.schema.get("name")
        p = profile_column(engine, from_source(people_source.name), column)
        assert p.kind is ColumnKind.TEXT
        assert p.nulls == 1
        assert p.min_len == 3  # "ada"
        assert p.max_len == 6  # "edsger"
        values = {v for v, _ in p.top_values}
        assert "ada" in values and None in values


class TestBoolean:
    def test_counts_true_false_null(self, engine: Engine, people_source: Source):
        p = profile_column(engine, from_source(people_source.name), people_source.schema.get("active"))
        counts = dict(p.top_values)
        assert counts[True] == 3
        assert counts[False] == 1
        assert counts[None] == 1


class TestTemporal:
    def test_min_max_and_buckets(self, engine: Engine, people_source: Source):
        p = profile_column(engine, from_source(people_source.name), people_source.schema.get("seen_at"))
        assert p.minimum is not None and p.maximum is not None
        assert p.buckets
        assert sum(b.count for b in p.buckets) == 5


class TestNested:
    def test_nested_columns_report_lengths_without_erroring(
        self, engine: Engine, people_source: Source
    ):
        p = profile_column(engine, from_source(people_source.name), people_source.schema.get("tags"))
        assert p.error is None
        assert p.nulls == 1
        assert p.max_len == 2


class TestFilteredProfiling:
    def test_profile_describes_only_the_filtered_rows(
        self, engine: Engine, people_source: Source
    ):
        spec = QuerySpec(base=from_source(people_source.name))
        spec.filters.add(Condition("score", Op.GE, [20]))
        base = spec.filtered_base(people_source.schema)
        p = profile_column(engine, base, people_source.schema.get("score"))
        assert p.total == 3
        assert p.minimum == 20.0
