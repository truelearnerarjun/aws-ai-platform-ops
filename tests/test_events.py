from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from aiops import events
from helpers import FakeAWS, client_error

NOW = datetime(2026, 12, 16, 14, 0, 0, tzinfo=UTC)


def _item(event_id: str, type_: str, created_at: str, details: dict) -> dict:
    return {
        "pk": {"S": "EVENT"},
        "sk": {"S": f"{created_at}#{event_id}"},
        "event_id": {"S": event_id},
        "type": {"S": type_},
        "severity": {"S": "info"},
        "title": {"S": "t"},
        "summary": {"S": "s"},
        "details": {"S": json.dumps(details)},
        "source": {"S": "ops-api"},
        "created_at": {"S": created_at},
        "ttl": {"N": "1"},
    }


def test_put_event_writes_contract_item(fake_aws: FakeAWS) -> None:
    dynamodb = fake_aws.register("dynamodb")
    event = events.put_event(
        "deploy",
        "info",
        "Deployed  abc1234\n",
        "x" * 5000,
        source="codepipeline",
        details={"commit": "abc1234"},
        now=NOW,
    )

    item = dynamodb.put_item.call_args.kwargs["Item"]
    assert dynamodb.put_item.call_args.kwargs["TableName"] == "aiops-events"
    assert item["pk"] == {"S": "EVENT"}
    assert item["sk"]["S"] == f"2026-12-16T14:00:00.000Z#{event['event_id']}"
    assert len(event["event_id"]) == 12
    assert item["ttl"]["N"] == str(int((NOW + timedelta(days=30)).timestamp()))
    assert len(item["summary"]["S"]) <= 4000
    assert json.loads(item["details"]["S"]) == {"commit": "abc1234"}
    assert event["title"] == "Deployed abc1234"


def test_put_event_rejects_unknown_type(fake_aws: FakeAWS) -> None:
    with pytest.raises(ValueError, match="unknown event type"):
        events.put_event("party", "info", "t", "s", source="ops-api")


def test_list_events_pages_until_enough_filtered_matches(fake_aws: FakeAWS) -> None:
    dynamodb = fake_aws.register("dynamodb")
    dynamodb.query.side_effect = [
        {"Items": [_item("a", "incident", "2026-12-16T13:00:00.000Z", {"x": 1})], "LastEvaluatedKey": {"k": 1}},
        {"Items": [_item("b", "incident", "2026-12-16T12:00:00.000Z", {})]},
    ]
    found = events.list_events(limit=5, type="incident")

    assert [e["event_id"] for e in found] == ["a", "b"]
    assert found[0]["details"] == {"x": 1}
    assert "pk" not in found[0]
    first = dynamodb.query.call_args_list[0].kwargs
    assert first["ScanIndexForward"] is False
    assert first["FilterExpression"] == "#type = :type"
    assert dynamodb.query.call_args_list[1].kwargs["ExclusiveStartKey"] == {"k": 1}


def test_increment_chat_usage_is_atomic_and_capped(fake_aws: FakeAWS) -> None:
    dynamodb = fake_aws.register("dynamodb")
    dynamodb.update_item.return_value = {"Attributes": {"count": {"N": "7"}}}
    assert events.increment_chat_usage(150, now=NOW) == 7
    call = dynamodb.update_item.call_args.kwargs
    assert call["Key"] == {"pk": {"S": "USAGE"}, "sk": {"S": "chat#2026-12-16"}}
    assert call["UpdateExpression"].startswith("ADD #count :one")
    assert call["ExpressionAttributeValues"][":limit"] == {"N": "150"}

    dynamodb.update_item.side_effect = client_error("ConditionalCheckFailedException")
    with pytest.raises(events.ChatCapReached):
        events.increment_chat_usage(150, now=NOW)


def test_remediated_within_counts_only_done(fake_aws: FakeAWS) -> None:
    dynamodb = fake_aws.register("dynamodb")
    dynamodb.query.return_value = {
        "Items": [_item("r1", "remediation", "2026-12-16T13:55:00.000Z", {"status": "skipped"})]
    }
    assert events.remediated_within(timedelta(minutes=10), now=NOW) is False
    query = dynamodb.query.call_args.kwargs
    assert query["KeyConditionExpression"] == "pk = :pk AND sk >= :since"
    assert query["ExpressionAttributeValues"][":since"] == {"S": "2026-12-16T13:50:00.000Z"}

    dynamodb.query.return_value = {
        "Items": [_item("r2", "remediation", "2026-12-16T13:55:00.000Z", {"status": "done"})]
    }
    assert events.remediated_within(timedelta(minutes=10), now=NOW) is True
