"""QuerySpec: the SQL it produces and the state it round-trips."""

from __future__ import annotations

from pqview.core.filters import Condition, Op
from pqview.core.query import DerivedColumn, QuerySpec, SortKey, from_source, from_sql
from pqview.core.schema import Schema

SCHEMA = Schema.from_pairs(
    [("id", "BIGINT"), ("name", "VARCHAR"), ("score", "DOUBLE"), ("blob", "BLOB")]
)


def spec() -> QuerySpec:
    return QuerySpec(base=from_source("t"))


class TestSelect:
    def test_default_selects_everything(self):
        assert spec().to_sql(SCHEMA).startswith('SELECT *\nFROM "t"')

    def test_explicit_columns_are_quoted(self):
        s = spec()
        s.columns = ["id", "name"]
        assert 'SELECT "id", "name"' in s.to_sql(SCHEMA)

    def test_hiding_every_column_still_produces_valid_sql(self):
        s = spec()
        s.columns = []
        assert "NULL AS __empty" in s.to_sql(SCHEMA)

    def test_derived_columns_are_appended(self):
        s = spec()
        s.derived.append(DerivedColumn("total", "score * 2"))
        assert '(score * 2) AS "total"' in s.to_sql(SCHEMA)


class TestWhere:
    def test_no_filters_means_no_where_clause(self):
        assert "WHERE" not in spec().to_sql(SCHEMA)

    def test_filters_appear_in_where(self):
        s = spec()
        s.filters.add(Condition("score", Op.GT, [1]))
        assert 'WHERE "score" > 1' in s.to_sql(SCHEMA)

    def test_search_covers_every_searchable_column(self):
        s = spec()
        s.search = "ada"
        where = s.where_sql(SCHEMA)
        assert '"id"' in where and '"name"' in where and '"score"' in where

    def test_search_skips_binary_columns(self):
        s = spec()
        s.search = "ada"
        assert '"blob"' not in s.where_sql(SCHEMA)

    def test_search_is_case_insensitive(self):
        s = spec()
        s.search = "AdA"
        assert "'ada'" in s.where_sql(SCHEMA)

    def test_search_value_is_escaped(self):
        s = spec()
        s.search = "o'brien"
        assert "'o''brien'" in s.where_sql(SCHEMA)

    def test_raw_where_is_anded(self):
        s = spec()
        s.filters.add(Condition("score", Op.GT, [1]))
        s.raw_where = "id % 2 = 0"
        where = s.where_sql(SCHEMA)
        assert where == '"score" > 1 AND (id % 2 = 0)'

    def test_blank_search_is_ignored(self):
        s = spec()
        s.search = "   "
        assert s.where_sql(SCHEMA) is None


class TestOrdering:
    def test_sort_key_renders_direction_and_nulls(self):
        assert SortKey("a", descending=True).to_sql() == '"a" DESC NULLS LAST'

    def test_toggle_cycles_asc_desc_off(self):
        s = spec()
        s.toggle_sort("score")
        assert s.sort_state("score") == (False, 0)
        s.toggle_sort("score")
        assert s.sort_state("score") == (True, 0)
        s.toggle_sort("score")
        assert s.sort_state("score") is None

    def test_plain_sort_replaces_previous_key(self):
        s = spec()
        s.toggle_sort("score")
        s.toggle_sort("name")
        assert [k.column for k in s.order_by] == ["name"]

    def test_additive_sort_keeps_previous_key(self):
        s = spec()
        s.toggle_sort("score")
        s.toggle_sort("name", additive=True)
        assert [k.column for k in s.order_by] == ["score", "name"]
        assert s.sort_state("name") == (False, 1)


class TestCounting:
    def test_count_avoids_materialising_rows(self):
        s = spec()
        s.filters.add(Condition("score", Op.GT, [1]))
        assert s.count_sql(SCHEMA) == 'SELECT count(*) FROM "t" WHERE "score" > 1'

    def test_count_wraps_when_derived_columns_exist(self):
        s = spec()
        s.derived.append(DerivedColumn("x", "1"))
        assert s.count_sql(SCHEMA).startswith("SELECT count(*) FROM (")

    def test_count_wraps_for_distinct(self):
        s = spec()
        s.distinct = True
        assert s.count_sql(SCHEMA).startswith("SELECT count(*) FROM (")


class TestPaging:
    def test_limit_and_offset(self):
        sql = spec().to_sql(SCHEMA, limit=100, offset=200)
        assert sql.endswith("LIMIT 100 OFFSET 200")

    def test_offset_zero_is_omitted(self):
        assert spec().to_sql(SCHEMA, limit=100, offset=0).endswith("LIMIT 100")


class TestFilteredBase:
    def test_unfiltered_base_is_passed_through(self):
        assert spec().filtered_base(SCHEMA) == '"t"'

    def test_filtered_base_wraps_the_query(self):
        s = spec()
        s.filters.add(Condition("score", Op.GT, [1]))
        base = s.filtered_base(SCHEMA)
        assert base.startswith("(SELECT") and base.endswith('AS "f"')


class TestSerialisation:
    def test_round_trip(self):
        s = spec()
        s.columns = ["id", "name"]
        s.filters.add(Condition("score", Op.GE, [3]))
        s.order_by = [SortKey("name", descending=True)]
        s.search = "x"
        s.raw_where = "id > 0"
        s.derived.append(DerivedColumn("dbl", "score * 2"))
        restored = QuerySpec.from_dict(s.to_dict())
        assert restored.to_sql(SCHEMA) == s.to_sql(SCHEMA)

    def test_clone_is_independent(self):
        s = spec()
        s.filters.add(Condition("score", Op.GE, [3]))
        clone = s.clone()
        clone.filters.children.clear()
        assert len(s.filters.children) == 1


def test_from_sql_aliases_the_subquery():
    assert from_sql("SELECT 1", "q") == '(SELECT 1) AS "q"'
