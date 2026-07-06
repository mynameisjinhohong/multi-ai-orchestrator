"""Shared exceptions for the orchestrator."""


class OrchestratorError(Exception):
    """Base class for orchestrator errors."""


class ConfigurationError(OrchestratorError):
    """Raised when required configuration is missing or invalid."""


class WorkflowConfigurationError(ConfigurationError):
    """Raised when the external workflow configuration does not match orchestrator expectations."""


class IntegrationError(OrchestratorError):
    """Raised when an external integration fails."""


class RetriableIntegrationError(IntegrationError):
    """Raised when an external integration failure may succeed on retry."""


class CommandError(OrchestratorError):
    """Raised when a shell command returns a non-zero exit code."""


class LockBusyError(OrchestratorError):
    """Raised when a lock is already held by another process."""


class ValidationError(OrchestratorError):
    """Raised when structured model output fails validation."""
