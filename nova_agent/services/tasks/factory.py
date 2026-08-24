from nova_agent.config.settings import Settings
from nova_agent.services.tasks.google_tasks import GoogleTasksService


def create_tasks_service(settings: Settings) -> GoogleTasksService:
    """Return the cloud-native Google Tasks backend."""
    return GoogleTasksService(
        credentials_path=settings.google_credentials_path,
        delegated_user=settings.google_tasks_user_email,
        timeout_seconds=settings.calendar_timeout_seconds,
    )
