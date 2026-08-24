from nova_agent.config.settings import Settings
from nova_agent.services.notes.notion import NotionService


def create_notes_service(settings: Settings) -> NotionService:
    """Return the single Notion client used for notes, spends and the error log."""
    return NotionService(
        api_key=settings.notion_api_key,
        databases=settings.notion_databases,
        timeout_seconds=settings.notion_timeout_seconds,
        logs_database_id=settings.notion_logs_database_id,
    )
