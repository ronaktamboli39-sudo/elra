"""Allow exactly one read query over known tables. Fails closed.

The returned SQL is regenerated from the validated syntax tree, so what runs is
what was checked (comments and parser oddities are not carried through).
"""
from __future__ import annotations

import re

MAX_SQL_CHARS = 20_000

_DENY_NODES = (
    "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "AlterTable", "TruncateTable",
    "Command", "Copy", "Pragma", "Set", "Use", "Attach", "Detach", "Grant", "Revoke", "Into", "Lock",
    "Transaction", "Commit", "Rollback", "LoadData", "Describe", "Show", "Kill", "Export", "Install",
    "Analyze", "Refresh", "Comment", "Declare", "IfBlock", "Execute", "Put",
)
# Functions sqlglot has no class for must be named here; everything else is rejected.
_SAFE_UNKNOWN = frozenset("""
date_trunc strftime strptime epoch epoch_ms median mad quantile quantile_cont quantile_disc approx_quantile
approx_count_distinct approx_quantiles len length datediff date_diff datepart date_part regexp_matches
format_date format_timestamp timestamp_trunc datetime_trunc safe_divide countif count_if ifnull nullif
to_json_string farm_fingerprint md5 isodow dayofweek week year month day hour arg_max arg_min max_by min_by
bool_and bool_or logical_and logical_or string_agg list_aggregate isnan isinf
""".split())
_DENY_FUNC = re.compile(
    r"^(read|scan|write|load|glob|external|ml[_.]|ai[_.]|predict|duckdb_|pragma|getenv|getvariable|"
    r"current_setting|sniff|parquet_|iceberg|delta_|query|sleep|generate_series|range|generate_(?!date|timestamp))|_scan$",
    re.I,
)


class SQLRejected(ValueError):
    pass


def guard_sql(sql: str, dialect: str, allowed_tables: set[str], project: str = "") -> str:
    """Return safe SQL or raise SQLRejected. `allowed_tables` holds "dataset.table"."""
    try:
        import sqlglot
        from sqlglot import exp
    except ImportError as err:
        raise SQLRejected("sqlglot is not installed; refusing to run SQL") from err

    if not isinstance(sql, str) or not sql.strip() or len(sql) > MAX_SQL_CHARS:
        raise SQLRejected("SQL is empty or too long")
    try:
        parsed = sqlglot.parse(sql, read=dialect)
    except Exception as err:  # any parser failure means "do not run"
        raise SQLRejected(f"could not parse SQL: {err}") from err
    semicolon = getattr(exp, "Semicolon", ())
    statements = [s for s in parsed if s is not None and not isinstance(s, semicolon)]
    if len(statements) != 1:
        raise SQLRejected("exactly one statement is allowed")
    root = statements[0]
    if not isinstance(root, (exp.Select, exp.Union, exp.Except, exp.Intersect)):
        raise SQLRejected("only SELECT queries are allowed")

    deny = tuple(getattr(exp, n) for n in _DENY_NODES if hasattr(exp, n))
    withs = list(root.find_all(exp.With))
    if len(withs) > 1 or (withs and (withs[0].parent is not root or withs[0].args.get("recursive"))):
        raise SQLRejected("only one top-level, non-recursive WITH clause is allowed")
    ctes = list(withs[0].expressions) if withs else []
    cte_names = [c.alias.lower() for c in ctes]
    allowed = {t.lower() for t in allowed_tables}

    for node in root.find_all(exp.Expression):
        if isinstance(node, deny):
            raise SQLRejected(f"{type(node).__name__} is not allowed")
        if isinstance(node, exp.Anonymous):
            name = str(node.this).lower()
            if isinstance(node.parent, exp.Dot) or name not in _SAFE_UNKNOWN:
                raise SQLRejected(f"function {name!r} is not allowed")
        elif isinstance(node, exp.Func):
            name = node.sql_name()
            if _DENY_FUNC.search(name):
                raise SQLRejected(f"function {name!r} is not allowed")
        if isinstance(node, exp.Table):
            if not isinstance(node.this, exp.Identifier):
                raise SQLRejected("table functions and external sources are not allowed")
            name, db, catalog = node.name.lower(), node.db.lower(), node.catalog.lower()
            if not db and not catalog:
                # a CTE is only visible after it is defined
                visible = cte_names
                walker = node
                while walker is not None:
                    if walker in ctes and isinstance(walker, exp.CTE):
                        visible = cte_names[: next(i for i, c in enumerate(ctes) if c is walker)]
                        break
                    walker = walker.parent
                if name in visible:
                    continue
            if f"{db}.{name}" not in allowed or catalog not in ("", project.lower()):
                raise SQLRejected(f"unknown table {node.sql()!r}; use dataset.table from list_tables")
    return root.sql(dialect=dialect, comments=False)
