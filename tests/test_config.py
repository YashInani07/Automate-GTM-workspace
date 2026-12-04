from app.core.config import clean_asyncpg_url, clean_psycopg2_url

NEON = "postgresql://u:p@ep-x.aws.neon.tech/db?sslmode=require&channel_binding=require"


def test_asyncpg_url_from_neon():
    assert clean_asyncpg_url(NEON) == "postgresql+asyncpg://u:p@ep-x.aws.neon.tech/db?ssl=require"


def test_asyncpg_url_from_heroku_style_scheme():
    assert clean_asyncpg_url("postgres://u:p@h/db").startswith("postgresql+asyncpg://")


def test_psycopg2_url_from_asyncpg():
    url = clean_psycopg2_url("postgresql+asyncpg://u:p@h/db?ssl=require")
    assert url == "postgresql+psycopg2://u:p@h/db?sslmode=require"
