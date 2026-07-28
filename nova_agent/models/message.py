from pydantic import BaseModel, Field

from nova_agent.models.intent import Intent


class IncomingMessage(BaseModel):
    user_id: int
    chat_id: int
    text: str = Field(min_length=1)


class RoutedMessage(BaseModel):
    message: IncomingMessage
    intent: Intent
