import pytest
from e103_database import effective_e103_database_url, guard_e103_database_url


@pytest.mark.parametrize("url", [
    "postgresql://eidos_v08_app:synthetic@127.0.0.1:55441/eidos_v08_test",
    "postgresql://eidos_m7_e103_app:synthetic@127.0.0.1:55442/eidos_m7_e103_test?host=example.com",
    "postgresql://eidos_m7_e103_app:synthetic@127.0.0.1:55442/eidos_m7_e103_test#other",
    "postgresql://eidos_m7_e103_app:synthetic@example.com:55442/eidos_m7_e103_test",
    "postgresql://eidos_m7_e103_app:synthetic@127.0.0.1:bad/eidos_m7_e103_test",
])
def test_rejects_foreign_or_overridden_targets(url):
    with pytest.raises(RuntimeError, match="outside its fixed local target"):
        guard_e103_database_url(url)


def test_explicit_synthetic_url_works_without_private_config(monkeypatch):
    url = "postgresql://eidos_m7_e103_app:synthetic@127.0.0.1:55442/eidos_m7_e103_test"
    monkeypatch.setenv("EIDOS_DATABASE_URL", url)
    monkeypatch.setenv("DATABASE_URL", "postgresql://owner:synthetic@127.0.0.1:55441/owner")
    assert effective_e103_database_url() == url.replace("postgresql://", "postgresql+psycopg://")
