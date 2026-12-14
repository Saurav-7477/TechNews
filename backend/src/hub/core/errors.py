"""Domain errors. Routers translate these to HTTP responses; lower layers never import FastAPI."""


class HubError(Exception):
    """Base class for errors raised by hub code."""


class NotFoundError(HubError):
    """A requested entity does not exist."""


class ConfigurationError(HubError):
    """A required setting is missing or invalid."""
