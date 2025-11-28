from __future__ import annotations


class SessionError(Exception):
    pass


class SessionConnectionError(SessionError):
    pass


class SessionCommunicationError(SessionError):
    pass


class SessionTimeoutError(SessionError):
    pass


class SessionNotFoundError(SessionConnectionError):
    pass


class SessionConfigurationError(SessionError):
    pass

