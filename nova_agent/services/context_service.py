from nova_agent.models.message import IncomingMessage


class ContextService:
    async def build_context(self, message: IncomingMessage) -> dict[str, str]:
        # Placeholder for future memory, profile and RAG context stitching.
        return {"user_id": str(message.user_id), "chat_id": str(message.chat_id)}
