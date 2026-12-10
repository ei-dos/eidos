from __future__ import annotations

import sys

from alembic.config import Config
from fastapi import FastAPI
from pydantic import BaseModel
from sqlalchemy import create_engine


def test_m1_python_stack_imports_and_interoperates() -> None:
    assert sys.version_info[:2] == (3, 14)

    class Source(BaseModel):
        source_id: str

    payload = Source.model_validate({"source_id": "synthetic-source"})
    app = FastAPI()
    engine = create_engine(
        "postgresql+psycopg://eidos_m1_app:local_only_not_a_secret"
        "@127.0.0.1:55439/eidos_m1_test"
    )
    try:
        assert payload.source_id == "synthetic-source"
        assert isinstance(app, FastAPI)
        assert engine.dialect.name == "postgresql"
        assert engine.dialect.driver == "psycopg"
        assert Config().get_main_option("script_location") is None
    finally:
        engine.dispose()
