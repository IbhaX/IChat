"""Weak models write tool calls as JSON text; the adapter must run them."""

import json

import pytest

from app.agents.model import extract_text_tool_calls

OFFERED = {"web_search", "fetch_url"}


def _calls(text: str) -> list[tuple[str, dict]]:
    return [(c["function"]["name"], json.loads(c["function"]["arguments"]))
            for c in extract_text_tool_calls(text, OFFERED)]


@pytest.mark.parametrize("text, expected", [
    # escaped inside a nova-response code component (seen in production)
    ('```nova-response\n{"response_type":"general","content":"x","components":'
     '[{"type":"code","data":{"language":"json","code":"{\\n  \\"name\\": '
     '\\"web_search\\",\\n  \\"arguments\\": {\\"query\\": \\"Albin Anthony '
     'Nagarro\\"}\\n}"}}]}\n```',
     [("web_search", {"query": "Albin Anthony Nagarro"})]),
    ('Searching.\n```json\n{"name": "web_search", "arguments": {"query": "x"}}\n```',
     [("web_search", {"query": "x"})]),
    ('{"name":"web_search","parameters":{"query":"y","max_results":5}}',
     [("web_search", {"query": "y", "max_results": 5})]),
    ('{"tool_calls":[{"function":{"name":"fetch_url",'
     '"arguments":"{\\"url\\":\\"https://a.b\\"}"}}]}',
     [("fetch_url", {"url": "https://a.b"})]),
])
def test_text_tool_calls_are_recovered(text: str, expected: list) -> None:
    assert _calls(text) == expected


@pytest.mark.parametrize("text", [
    '{"name": "rm_rf", "arguments": {}}',              # not an offered tool
    "Albin Anthony is an engineer at Nagarro.",        # a real answer
    '{"response_type": "general", "content": "hi", "components": []}',
])
def test_non_calls_are_left_alone(text: str) -> None:
    assert _calls(text) == []
