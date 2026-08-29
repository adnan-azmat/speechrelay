"""Errors safe to expose through the public protocol."""


class ServiceError(Exception):
    code = "internal"
    retryable = False


class NotReady(ServiceError):
    code = "not_ready"
    retryable = True


class Overloaded(ServiceError):
    code = "overload"
    retryable = True


class InvalidRequest(ServiceError):
    code = "validation"


class Unauthorized(ServiceError):
    code = "unauthorized"


class Forbidden(ServiceError):
    code = "forbidden"


class QuotaExhausted(ServiceError):
    code = "quota_exhausted"
    retryable = False


class SessionNotFound(ServiceError):
    code = "not_found"
