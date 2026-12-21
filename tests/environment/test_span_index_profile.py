from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[2]


def test_default_product_database_has_pinned_pgvector_and_no_airflow_service() -> None:
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert "pgvector/pgvector:0.8.7-pg18-bookworm@sha256:38681dc6eaf55308e2a4c6de392d131652dcfac70e1263e35cd9b5ea3fe39782" in compose
    assert "CREATE EXTENSION IF NOT EXISTS vector;" in (ROOT / "tests/environment/init_app_role.sh").read_text(
        encoding="utf-8"
    )
    services = compose.split("services:", 1)[1].split("volumes:", 1)[0]
    blocks = re.split(r"(?m)^  ([a-z][a-z0-9-]*):\s*$", services)
    service_blocks = dict(zip(blocks[1::2], blocks[2::2], strict=True))
    assert "db" in service_blocks and "profiles:" not in service_blocks["db"]
    assert all("profiles:" in body for name, body in service_blocks.items() if name != "db")
