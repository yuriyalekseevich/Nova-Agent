from nova_agent.config.settings import Settings
from nova_agent.services.notes.notion import NotionService


def create_notes_service(settings: Settings) -> NotionService:
    """Return the cloud-native Notion backend."""
    return NotionService(
        api_key=settings.notion_api_key,
        databases=settings.notion_databases,
        timeout_seconds=settings.calendar_timeout_seconds,
    )
