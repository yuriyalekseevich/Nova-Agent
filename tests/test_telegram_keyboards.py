from typing import Any

import pytest
from telegram import InlineKeyboardMarkup

from nova_agent.models.response import AgentResponse, ResponseButton
from nova_agent.telegram.keyboards import build_reply_markup


def _button(label: str = "🟢 Approve", callback_data: str = "calendar_approve_abc") -> ResponseButton:
    return ResponseButton(label=label, callback_data=callback_data)


def test_a_plain_reply_carries_no_keyboard() -> None:
    assert build_reply_markup(AgentResponse(text="hi", provider="p").buttons) is None


def test_a_confirmation_pair_shares_one_row() -> None:
    markup = build_reply_markup((_button(), _button("🔴 Decline", "calendar_decline_abc")))

    assert isinstance(markup, InlineKeyboardMarkup)
    rows: Any = markup.inline_keyboard
    assert len(rows) == 1
    assert [button.text for button in rows[0]] == ["🟢 Approve", "🔴 Decline"]
    assert [button.callback_data for button in rows[0]] == [
        "calendar_approve_abc",
        "calendar_decline_abc",
    ]


def test_extra_buttons_wrap_onto_further_rows() -> None:
    markup = build_reply_markup(
        (
            _button("A", "calendar_approve_a"),
            _button("B", "calendar_approve_b"),
            _button("C", "calendar_approve_c"),
        )
    )

    assert markup is not None
    rows: Any = markup.inline_keyboard
    assert [len(row) for row in rows] == [2, 1]


def test_button_labels_may_not_be_blank() -> None:
    with pytest.raises(ValueError):
        _button(label="")


def test_callback_data_may_not_exceed_the_transport_budget() -> None:
    with pytest.raises(ValueError):
        _button(callback_data="x" * 65)
