"""node_slack_publish_effect declares its result model in published_events."""

from pathlib import Path

import yaml

CONTRACT = (
    Path(__file__).parent.parent
    / "src/omnimarket/nodes/node_slack_publish_effect/contract.yaml"
)


def test_published_events_declares_slack_publish_result() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    declared = {e["event_type"]: e["topic"] for e in contract["published_events"]}
    assert (
        declared.get("ModelSlackPublishResult")
        == "onex.evt.omnimarket.slack-published.v1"
    )
