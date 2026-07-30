import re

import pytest

from nova_agent.core.exceptions import InvalidCallbackDataError
from nova_agent.models.callback import (
    CALLBACK_DATA_MAX_LENGTH,
    CallbackAction,
    build_callback_data,
    build_callback_pattern,
    parse_callback_data,
)

TOKEN = "v9BQUbyBsKcuCUvKGan1uQ"
TOKEN_WITH_URLSAFE_CHARS = "ab_cd-ef_gh-ij_klmnop"


@pytest.mark.parametrize("action", list(CallbackAction))
def test_callback_data_round_trips_for_every_action(action: CallbackAction) -> None:
    callback = parse_callback_data(
        user_id=7,
        chat_id=9,
        data=build_callback_data(action, TOKEN),
    )

    assert callback.action is action
    assert callback.token == TOKEN
    assert (callback.user_id, callback.chat_id) == (7, 9)


def test_tokens_containing_the_separator_survive_a_round_trip() -> None:
    data = build_callback_data(CallbackAction.CALENDAR_APPROVE, TOKEN_WITH_URLSAFE_CHARS)

    assert parse_callback_data(user_id=1, chat_id=1, data=data).token == TOKEN_WITH_URLSAFE_CHARS


def test_callback_data_fits_the_transport_budget() -> None:
    data = build_callback_data(CallbackAction.CALENDAR_DECLINE, TOKEN)

    assert len(data.encode("utf-8")) <= CALLBACK_DATA_MAX_LENGTH


def test_building_rejects_a_token_that_is_not_url_safe() -> None:
    with pytest.raises(ValueError):
        build_callback_data(CallbackAction.CALENDAR_APPROVE, "token with spaces!!")


def test_building_rejects_a_token_that_would_overflow_the_budget() -> None:
    with pytest.raises(ValueError):
        build_callback_data(CallbackAction.CALENDAR_APPROVE, "a" * 48)


def test_parsing_rejects_data_from_another_feature() -> None:
    with pytest.raises(InvalidCallbackDataError):
        parse_callback_data(user_id=1, chat_id=1, data=f"expense_approve_{TOKEN}")


def test_parsing_rejects_a_known_action_with_a_malformed_token() -> None:
    with pytest.raises(InvalidCallbackDataError):
        parse_callback_data(user_id=1, chat_id=1, data="calendar_approve_../../etc/passwd")


def test_parsing_rejects_a_prefix_without_a_token() -> None:
    with pytest.raises(InvalidCallbackDataError):
        parse_callback_data(user_id=1, chat_id=1, data="calendar_approve_")


def test_pattern_matches_our_actions_and_nothing_else() -> None:
    pattern = re.compile(build_callback_pattern())

    for action in CallbackAction:
        assert pattern.match(build_callback_data(action, TOKEN))
    assert pattern.match(f"expense_approve_{TOKEN}") is None


def test_no_action_value_is_a_prefix_of_another() -> None:
    """Prefix matching is only unambiguous while this holds."""
    values = [action.value for action in CallbackAction]

    for value in values:
        others = [other for other in values if other != value]
        assert not any(other.startswith(value) for other in others)


def test_indexed_callback_data_round_trips_with_option() -> None:
    data = build_callback_data(CallbackAction.CALENDAR_SELECT_ALT, TOKEN, index=3)

    callback = parse_callback_data(user_id=7, chat_id=9, data=data)

    assert callback.action is CallbackAction.CALENDAR_SELECT_ALT
    assert callback.token == TOKEN
    assert callback.option == 3
    assert len(data.encode("utf-8")) <= CALLBACK_DATA_MAX_LENGTH


def test_indexed_callback_data_survives_underscores_in_the_token() -> None:
    data = build_callback_data(
        CallbackAction.CALENDAR_SELECT_ALT, TOKEN_WITH_URLSAFE_CHARS, index=0
    )

    callback = parse_callback_data(user_id=1, chat_id=1, data=data)

    assert callback.token == TOKEN_WITH_URLSAFE_CHARS
    assert callback.option == 0


def test_building_rejects_an_out_of_range_index() -> None:
    with pytest.raises(ValueError):
        build_callback_data(CallbackAction.CALENDAR_SELECT_ALT, TOKEN, index=10)
