from collections.abc import Sequence

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from nova_agent.models.response import ResponseButton

BUTTONS_PER_ROW = 2


def build_reply_markup(buttons: Sequence[ResponseButton]) -> InlineKeyboardMarkup | None:
    """Translate transport-agnostic buttons into an inline keyboard.

    This is the only place the domain's button model meets Telegram's, so handlers
    stay portable. Returns ``None`` for a plain reply, which is what
    ``reply_text`` expects when there is no keyboard.
    """
    if not buttons:
        return None

    rows = [
        [InlineKeyboardButton(text=button.label, callback_data=button.callback_data) for button in chunk]
        for chunk in _chunk(buttons, BUTTONS_PER_ROW)
    ]
    return InlineKeyboardMarkup(rows)


def _chunk(
    buttons: Sequence[ResponseButton],
    size: int,
) -> list[Sequence[ResponseButton]]:
    return [buttons[index : index + size] for index in range(0, len(buttons), size)]
