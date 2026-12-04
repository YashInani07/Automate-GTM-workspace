import pytest

from app.services.llm import format_bibliography, parse_llm_json


def test_parse_plain_json():
    assert parse_llm_json('{"a": 1}') == {"a": 1}


def test_parse_fenced_json():
    assert parse_llm_json('```json\n{"a": 1}\n```') == {"a": 1}


def test_parse_invalid_raises():
    with pytest.raises(ValueError):
        parse_llm_json("not json")


def test_bibliography():
    assert format_bibliography({}) == ""
    assert format_bibliography({"0": "https://a.com"}) == "\n\nSources:\n[0] https://a.com"
