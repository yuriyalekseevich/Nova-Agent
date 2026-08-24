from nova_agent.services.logs.notion_error_log import _normalize_notion_id


def test_normalize_notion_id_from_compact_form() -> None:
    assert _normalize_notion_id("3bc6ce400f9d80c8aad1e873d23924a2") == (
        "3bc6ce40-0f9d-80c8-aad1-e873d23924a2"
    )


def test_normalize_notion_id_keeps_dashed_form() -> None:
    dashed = "3bc6ce40-0f9d-80c8-aad1-e873d23924a2"
    assert _normalize_notion_id(dashed) == dashed
