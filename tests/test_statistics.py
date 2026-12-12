import os

import pytest

from optimizer.catalog import Catalog
from optimizer.statistics import ColumnStats, IndexInfo, TableStats


def make_catalog() -> Catalog:
    cols = {
        "id": ColumnStats("id", "integer", 1000, 0, 1, 1000),
        "city": ColumnStats("city", "character varying", 20, 50, "Abbottabad", "Sukkur"),
        "signup_date": ColumnStats("signup_date", "date", 800, 0, "2018-01-01", "2024-12-31"),
    }
    stats = {"customers": TableStats("customers", 1000, 10, cols)}
    indexes = [IndexInfo("customers_pkey", "customers", ["id"], unique=True, primary=True)]
    return Catalog({"customers": ["id", "city", "signup_date"]}, stats, indexes)


def test_accessors():
    cat = make_catalog()
    assert cat.has_stats
    assert cat.table_stats("customers").row_count == 1000
    assert cat.table_stats("customers").rows_per_page == 100
    assert cat.column_stats("customers", "city").n_distinct == 20
    assert cat.table_stats("customers").null_fraction("city") == pytest.approx(0.05)


def test_index_lookup():
    cat = make_catalog()
    assert cat.index_on("customers", "id").name == "customers_pkey"
    assert cat.index_on("customers", "city") is None


def test_save_and_load_roundtrip(tmp_path):
    cat = make_catalog()
    path = tmp_path / "stats.json"
    cat.save(str(path))
    loaded = Catalog.load(str(path))
    assert loaded.to_dict() == cat.to_dict()
    assert loaded.column_stats("customers", "signup_date").max_value == "2024-12-31"
    assert loaded.has_table("customers")


def test_missing_stats_gives_clear_error():
    cat = Catalog({"t": ["a"]})
    assert not cat.has_stats
    with pytest.raises(KeyError, match="collect_stats"):
        cat.table_stats("t")


# ---- needs a real database: set OPT_TEST_DSN to run it ------------------------------
@pytest.mark.skipif(not os.environ.get("OPT_TEST_DSN"), reason="set OPT_TEST_DSN to test against PostgreSQL")
def test_collect_from_postgres_matches_database():
    import psycopg2
    dsn = os.environ["OPT_TEST_DSN"]
    cat = Catalog.from_postgres(dsn, with_stats=True)
    conn = psycopg2.connect(dsn)
    cur = conn.cursor()
    for table in cat.table_names():
        cur.execute(f'SELECT COUNT(*) FROM "{table}"')
        assert cat.table_stats(table).row_count == cur.fetchone()[0]
        assert cat.table_stats(table).page_count > 0
    conn.close()
    assert cat.index_on("customers", "id") is not None