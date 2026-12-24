"""Tool arguments must survive the trip through provider schemas."""
import json

from rca.agent.schemas import NEXT_ACTION_SCHEMA, ORIENT_SCHEMA
from rca.llm.anthropic_client import _to_anthropic_schema
from rca.llm.base import BaseJSONLLMClient, _to_wire_schema


class Fake(BaseJSONLLMClient):
    def __init__(self, reply):
        self.reply, self.schema = reply, None

    def _call_once(self, system, user, schema):
        self.schema = schema
        return json.dumps(self.reply)


def test_tool_arguments_round_trip():
    llm = Fake({"calls": [{"tool": "get_schema", "args": '{"asset": "table:raw.orders"}', "reason": "r"}]})
    out = llm.complete_json("s", "u", ORIENT_SCHEMA)
    assert out["calls"][0]["args"] == {"asset": "table:raw.orders"}
    assert llm.schema["properties"]["calls"]["items"]["properties"]["args"]["type"] == "string"


def test_anthropic_schema_keeps_arguments_expressible():
    sent = _to_anthropic_schema(_to_wire_schema(NEXT_ACTION_SCHEMA))
    assert sent["properties"]["args"]["type"] == "string"
