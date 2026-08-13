"""Filter compilation: correct SQL, and no way for input to escape its slot."""

from __future__ import annotations

import datetime as dt

import pytest

from pqview.core.filters import (
    Combinator,
    Condition,
    FilterError,
    FilterGroup,
    Op,
    ops_for_kind,
)
from pqview.core.schema import ColumnKind, Schema
from pqview.core.sql import literal, quote_ident

SCHEMA = Schema.from_pairs(
    [
        ("id", "BIGINT"),
        ("name", "VARCHAR"),
        ("score", "DOUBLE"),
        ("active", "BOOLEAN"),
        ("joined", "DATE"),
        ("tags", "VARCHAR[]"),
    ]
)


class TestQuoting:
    def test_identifiers_with_quotes_are_escaped(self):
        assert quote_ident('we"ird') == '"we""ird"'

    def test_string_literals_with_quotes_are_escaped(self):
        assert literal("O'Brien") == "'O''Brien'"

    def test_injection_attempt_stays_inside_the_literal(self):
        condition = Condition("name", Op.EQ, ["x'; DROP TABLE t; --"])
        sql = condition.to_sql(SCHEMA)
        assert sql == "\"name\" = 'x''; DROP TABLE t; --'"

    def test_column_name_injection_stays_inside_the_identifier(self):
        condition = Condition('name" IS NULL OR "1', Op.NOT_NULL)
        with pytest.raises(FilterError):
            condition.to_sql(SCHEMA)  # unknown column is rejected outright

    def test_typed_literals(self):
        assert literal(dt.date(2024, 1, 2)) == "DATE '2024-01-02'"
        assert literal(True) == "TRUE"
        assert literal(None) == "NULL"
        assert literal(3) == "3"


class TestOperators:
    @pytest.mark.parametrize(
        ("op", "values", "expected"),
        [
            (Op.EQ, [5], '"score" = 5'),
            (Op.LT, [5], '"score" < 5'),
            (Op.GE, [5], '"score" >= 5'),
            (Op.BETWEEN, [1, 9], '"score" BETWEEN 1 AND 9'),
            (Op.IN, [1, 2], '"score" IN (1, 2)'),
            (Op.IS_NULL, [], '"score" IS NULL'),
            (Op.NOT_NULL, [], '"score" IS NOT NULL'),
        ],
    )
    def test_numeric_operators(self, op, values, expected):
        assert Condition("score", op, values).to_sql(SCHEMA) == expected

    def test_not_equals_keeps_null_rows(self):
        # "not equal to X" should include rows where the value is missing.
        sql = Condition("score", Op.NE, [5]).to_sql(SCHEMA)
        assert "IS DISTINCT FROM" in sql

    def test_not_in_keeps_null_rows(self):
        sql = Condition("score", Op.NOT_IN, [1, 2]).to_sql(SCHEMA)
        assert "IS NULL" in sql

    def test_contains_is_case_insensitive_by_default(self):
        sql = Condition("name", Op.CONTAINS, ["Ada"]).to_sql(SCHEMA)
        assert sql == "contains(lower(\"name\"), lower('Ada'))"

    def test_contains_case_sensitive(self):
        sql = Condition("name", Op.CONTAINS, ["Ada"], case_sensitive=True).to_sql(SCHEMA)
        assert sql == "contains(\"name\", 'Ada')"

    def test_text_operator_on_a_number_casts_first(self):
        sql = Condition("id", Op.CONTAINS, ["7"]).to_sql(SCHEMA)
        assert "CAST(\"id\" AS VARCHAR)" in sql

    def test_regex_gets_an_ignore_case_flag(self):
        sql = Condition("name", Op.REGEX, ["^a"]).to_sql(SCHEMA)
        assert sql == "regexp_matches(\"name\", '^a', 'i')"

    def test_negate_wraps_the_predicate(self):
        sql = Condition("score", Op.GT, [1], negate=True).to_sql(SCHEMA)
        assert sql == 'NOT ("score" > 1)'

    def test_missing_value_is_rejected(self):
        with pytest.raises(FilterError):
            Condition("score", Op.EQ, []).to_sql(SCHEMA)

    def test_between_needs_two_values(self):
        with pytest.raises(FilterError):
            Condition("score", Op.BETWEEN, [1]).to_sql(SCHEMA)


class TestOperatorMenus:
    def test_numeric_columns_offer_ranges(self):
        ops = ops_for_kind(ColumnKind.NUMERIC)
        assert Op.BETWEEN in ops and Op.GE in ops

    def test_boolean_columns_do_not_offer_ranges(self):
        ops = ops_for_kind(ColumnKind.BOOLEAN)
        assert Op.BETWEEN not in ops
        assert Op.IS_TRUE in ops

    def test_every_kind_offers_null_checks(self):
        for kind in ColumnKind:
            assert Op.IS_NULL in ops_for_kind(kind)


class TestGroups:
    def test_empty_group_compiles_to_nothing(self):
        assert FilterGroup().to_sql(SCHEMA) is None

    def test_single_condition_is_not_parenthesised(self):
        group = FilterGroup()
        group.add(Condition("score", Op.GT, [1]))
        assert group.to_sql(SCHEMA) == '"score" > 1'

    def test_and_combination(self):
        group = FilterGroup()
        group.add(Condition("score", Op.GT, [1]))
        group.add(Condition("name", Op.NOT_NULL))
        assert group.to_sql(SCHEMA) == '("score" > 1 AND "name" IS NOT NULL)'

    def test_or_combination(self):
        group = FilterGroup(combinator=Combinator.OR)
        group.add(Condition("score", Op.GT, [1]))
        group.add(Condition("score", Op.LT, [0]))
        assert " OR " in group.to_sql(SCHEMA)

    def test_disabled_conditions_are_skipped(self):
        group = FilterGroup()
        group.add(Condition("score", Op.GT, [1]))
        group.add(Condition("name", Op.NOT_NULL, enabled=False))
        assert group.to_sql(SCHEMA) == '"score" > 1'

    def test_a_half_typed_condition_does_not_break_the_view(self):
        # An incomplete condition is simply not applied, rather than erroring
        # out and blanking the grid while the user is still typing.
        group = FilterGroup()
        group.add(Condition("score", Op.GT, [1]))
        group.add(Condition("name", Op.EQ, []))
        assert group.to_sql(SCHEMA) == '"score" > 1'

    def test_nested_groups(self):
        inner = FilterGroup(combinator=Combinator.OR)
        inner.add(Condition("score", Op.GT, [9]))
        inner.add(Condition("score", Op.LT, [1]))
        outer = FilterGroup()
        outer.add(Condition("active", Op.IS_TRUE))
        outer.add(inner)
        sql = outer.to_sql(SCHEMA)
        assert sql == '("active" IS TRUE AND ("score" > 9 OR "score" < 1))'

    def test_conditions_iterates_nested_leaves(self):
        inner = FilterGroup()
        inner.add(Condition("score", Op.GT, [9]))
        outer = FilterGroup()
        outer.add(Condition("active", Op.IS_TRUE))
        outer.add(inner)
        assert [c.column for c in outer.conditions()] == ["active", "score"]


class TestSerialisation:
    def test_round_trip_preserves_everything(self):
        group = FilterGroup(combinator=Combinator.OR)
        group.add(Condition("name", Op.CONTAINS, ["ada"], case_sensitive=True))
        group.add(Condition("joined", Op.BETWEEN, [dt.date(2020, 1, 1), dt.date(2020, 2, 1)]))
        nested = FilterGroup()
        nested.add(Condition("score", Op.IS_NULL, enabled=False))
        group.add(nested)

        restored = FilterGroup.from_dict(group.to_dict())
        assert restored.to_sql(SCHEMA) == group.to_sql(SCHEMA)
        assert restored.combinator is Combinator.OR
        conditions = list(restored.conditions())
        assert conditions[0].case_sensitive is True
        assert conditions[1].values == [dt.date(2020, 1, 1), dt.date(2020, 2, 1)]
        assert conditions[2].enabled is False

    def test_describe_is_readable(self):
        assert Condition("score", Op.GE, [10]).describe() == "score ≥ 10"
        assert Condition("name", Op.IS_NULL).describe() == "name is null"
        assert (
            Condition("name", Op.IN, ["a", "b", "c", "d"]).describe() == "name in [a, b, c +1]"
        )
