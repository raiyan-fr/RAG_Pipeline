"""The done frame tells the server which stage the reply was (the app shows practice time chips)."""
import json

from app.models.schemas import WSDoneMessage
from app.services import chat_flow


def test_done_carries_base_stage():
    msg = json.loads(WSDoneMessage(stage=chat_flow.base_stage(chat_flow.PRACTICE)).model_dump_json())
    assert msg == {"type": "done", "stage": "practice", "trophy": None}


def test_done_without_stage_still_plain():
    assert json.loads(WSDoneMessage().model_dump_json())["type"] == "done"
