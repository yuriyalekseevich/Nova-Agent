class NovaAgentError(Exception):
    """Base application exception."""


class ConfigurationError(NovaAgentError):
    """Raised when configuration is invalid or missing."""


class AIProviderError(NovaAgentError):
    """Raised when AI provider fails."""


class MessageHandlingError(NovaAgentError):
    """Raised when message processing fails."""
