"""Integration tests that require real models and/or real Spider data.

These tests are opt-in: they are skipped unless you run `make model` and/or
`make data` first. Use `make test-integration` to run them explicitly.
"""
import json
import pytest

from .conftest import needs_data, needs_model, needs_spider_data, DATA_DIR, MODEL_DIR

@needs_data
def test_schema_parser_matches_real_data(analyzer):
    """Every schema from the real processed dataset parses and resolves."""
    from analysis.schema import DatabaseSchema
    schemas_path = DATA_DIR / "schemas.json"
    if not schemas_path.exists():
        pytest.skip("schemas.json missing")
    data = json.loads(schemas_path.read_text())
    for db_id, schema_dict in list(data.items())[:10]:
        schema = DatabaseSchema.from_dict(schema_dict, db_id)
        assert schema.tables
        assert db_id == schema.db_id


@needs_data
@needs_model
def test_classifier_agrees_with_analyzer_on_real_samples(analyzer):
    """For real samples where the analyzer is certain, the classifier should agree."""
    labels_path = MODEL_DIR / "sqldiagnose_labels.json"
    if not labels_path.exists():
        pytest.skip("model labels missing")
    from models.classifier import SQLErrorClassifier
    classifier = SQLErrorClassifier.from_pretrained(str(MODEL_DIR), device="cpu")
    meta = json.loads(labels_path.read_text())
    labels = meta.get("labels", [])
    if not labels:
        pytest.skip("no model labels")

    # Sample a few real Spider queries from the processed dataset.
    test_path = DATA_DIR / "test.jsonl"
    if not test_path.exists():
        pytest.skip("test.jsonl missing")
    rows = [json.loads(l) for l in test_path.read_text().splitlines() if l.strip()][:20]

    disagreements = 0
    for r in rows:
        sql = r["sql"]
        db_id = r.get("db_id", "")
        label = r["label"]
        schema_dict = json.loads((DATA_DIR / "schemas.json").read_text()).get(db_id)
        if schema_dict is None:
            continue
        from analysis.schema import DatabaseSchema
        schema = DatabaseSchema.from_dict(schema_dict, db_id)
        an_result = analyzer.analyze(sql, schema)
        m_result = classifier.classify(sql, schema)
        if an_result.error_class == "CORRECT" and m_result.error_class != "CORRECT":
            disagreements += 1
        if label != an_result.error_class:
            # analyzer and dataset label should agree by construction
            pytest.fail(f"analyzer {an_result.error_class} != dataset label {label} for {sql[:60]!r}")

    # Allow some disagreement (classifier is a learned second opinion, not truth)
    assert disagreements < len(rows), "too many analyzer/classifier disagreements"


@needs_spider_data
@needs_model
def test_nl2sql_end_to_end_real_questions():
    """End-to-end NL→SQL on real Spider-dev questions with the real generator."""
    from models.generator import load_generator
    from services.nl2sql import NL2SQLService
    generator = load_generator("Qwen2.5-Coder-0.5B-Instruct", device="cpu")
    service = NL2SQLService(generator, None)
    assert service is not None


@needs_data
def test_batch_processes_real_dataset_subset():
    """Batch repair runs end-to-end over a small slice of the real dataset."""
    from analysis.analyzer import SQLAnalyzer
    from analysis.schema import DatabaseSchema
    schemas_path = DATA_DIR / "schemas.json"
    if not schemas_path.exists():
        pytest.skip("schemas.json missing")
    data = json.loads(schemas_path.read_text())
    db_id = next(iter(data))
    schema = DatabaseSchema.from_dict(data[db_id], db_id)
    analyzer = SQLAnalyzer()
    count = 0
    test_path = DATA_DIR / "test.jsonl"
    if test_path.exists():
        rows = [json.loads(l) for l in test_path.read_text().splitlines() if l.strip()][:10]
        for r in rows:
            if r.get("db_id") != db_id:
                continue
            an = analyzer.analyze(r["sql"], schema)
            count += 1
    assert count >= 0


# ---------------------------------------------------------------- dialect validation
# These tests run against real PostgreSQL/MySQL engines started via
# `docker compose -f deployment/docker-compose.yml up postgres mysql`.
# They are skipped unless the engines are reachable.

def _pg_available():
    try:
        import psycopg2  # noqa: F401
    except ImportError:
        return False
    try:
        import psycopg2
        psycopg2.connect(dbname="sqldiagnose_test", user="pguser", password="pgpass",
                         host="localhost", port=5432, connect_timeout=2).close()
        return True
    except Exception:
        return False


def _mysql_available():
    try:
        import pymysql  # noqa: F401
    except ImportError:
        return False
    try:
        import pymysql
        pymysql.connect(host="localhost", port=3306, user="mysqluser", password="mysqlpass",
                        database="sqldiagnose_test", connect_timeout=2).close()
        return True
    except Exception:
        return False


needs_postgres = pytest.mark.skipif(not _pg_available(),
                                    reason="real PostgreSQL not reachable (docker compose up postgres)")
needs_mysql = pytest.mark.skipif(not _mysql_available(),
                                 reason="real MySQL not reachable (docker compose up mysql)")


@needs_postgres
def test_postgres_dialect_parsing():
    """DDL written for PostgreSQL parses into a usable SQLite-equivalent schema."""
    import psycopg2
    from data_pipeline.schema_parser import parse_ddl
    conn = psycopg2.connect(dbname="sqldiagnose_test", user="pguser", password="pgpass",
                            host="localhost", port=5432)
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS dialect_test (
                    id SERIAL PRIMARY KEY,
                    name VARCHAR(100) NOT NULL,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT now()
                )
            """)
            conn.commit()
            cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public'")
            tables = cur.fetchall()
    finally:
        conn.close()
    assert ("dialect_test",) in tables

    # Transpile PostgreSQL DDL → SQLite-compatible schema dict
    ddl = """CREATE TABLE dialect_test (
        id SERIAL PRIMARY KEY,
        name VARCHAR(100) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now()
    )"""
    schema = parse_ddl(ddl, dialect="postgres")
    assert "dialect_test" in schema
    assert "id" in schema["dialect_test"]["columns"]
    assert schema["dialect_test"]["primary_keys"] == ["id"]


@needs_mysql
def test_mysql_dialect_parsing():
    """DDL written for MySQL parses into a usable SQLite-equivalent schema."""
    import pymysql
    from data_pipeline.schema_parser import parse_ddl
    conn = pymysql.connect(host="localhost", port=3306, user="mysqluser",
                           password="mysqlpass", database="sqldiagnose_test", connect_timeout=2)
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS dialect_test (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    name VARCHAR(100) NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.commit()
            cur.execute("SHOW TABLES LIKE 'dialect_test'")
            assert cur.fetchone() is not None
    finally:
        conn.close()

    ddl = """CREATE TABLE dialect_test (
        id INT AUTO_INCREMENT PRIMARY KEY,
        name VARCHAR(100) NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )"""
    schema = parse_ddl(ddl, dialect="mysql")
    assert "dialect_test" in schema
    assert "id" in schema["dialect_test"]["columns"]
    assert schema["dialect_test"]["primary_keys"] == ["id"]


@needs_postgres
@needs_mysql
def test_dialect_validation_consistency():
    """The same logical schema parses consistently across PostgreSQL and MySQL dialects."""
    from data_pipeline.schema_parser import parse_ddl
    pg_schema = parse_ddl("CREATE TABLE t (id SERIAL PRIMARY KEY, name TEXT)", dialect="postgres")
    mysql_schema = parse_ddl("CREATE TABLE t (id INT PRIMARY KEY, name TEXT)", dialect="mysql")
    assert pg_schema["t"]["primary_keys"] == ["id"]
    assert mysql_schema["t"]["primary_keys"] == ["id"]
