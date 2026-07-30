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
    text: str
    provider: str
    buttons: tuple[ResponseButton, ...] = ()
