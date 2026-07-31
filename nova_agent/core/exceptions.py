class NovaAgentError(Exception):
    """Base application exception."""


class ConfigurationError(NovaAgentError):
    """Raised when configuration is invalid or missing."""


class AIProviderError(NovaAgentError):
    """Raised when AI provider fails."""


class MessageHandlingError(NovaAgentError):
    """Raised when message processing fails."""


class EventParsingError(NovaAgentError):
    """Raised when a model reply cannot be turned into a calendar request."""


class CaptureParsingError(NovaAgentError):
    """Raised when a model reply cannot be turned into a capture draft."""


class CalendarError(NovaAgentError):
    """Base error for the calendar integration."""


class CalendarUnavailableError(CalendarError):
    """Raised when the calendar backend rejects a call or cannot be reached."""


class InvalidCallbackDataError(NovaAgentError):
    """Raised when inline-keyboard callback data cannot be routed."""
