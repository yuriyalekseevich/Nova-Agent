from pydantic import BaseModel, ConfigDict, Field

from nova_agent.models.callback import CALLBACK_DATA_MAX_LENGTH


class ResponseButton(BaseModel):
    """A single action offered to the user, rendered by whichever transport replies.

    The domain layer describes intent (``label`` plus opaque ``callback_data``);
    turning that into an inline keyboard, a quick reply or a web form stays the
    transport's job, so handlers never import a Telegram type.
    """

    model_config = ConfigDict(frozen=True)

    label: str = Field(min_length=1)
    callback_data: str = Field(min_length=1, max_length=CALLBACK_DATA_MAX_LENGTH)


class AgentResponse(BaseModel):
    """A handler's reply. Transports decide how to render it.

    ``toast`` / ``show_alert`` map to Telegram's ``answerCallbackQuery`` so a
    callback can surface a popup without rewriting the chat message. When
    ``update_message`` is false the transport acknowledges the press (optionally
    with a toast) and leaves the original card untouched — used for WIP triage
    options that must not consume their draft token.
    """

    text: str = ""
    provider: str
    buttons: tuple[ResponseButton, ...] = ()
    buttons_per_row: int = Field(default=2, ge=1, le=8)
    toast: str | None = None
    show_alert: bool = False
    update_message: bool = True
