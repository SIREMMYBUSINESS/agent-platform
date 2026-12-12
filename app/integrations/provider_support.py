"""Shared tenant-scoped configuration, HTTP, and audit contracts for adapters."""

from __future__ import annotations

import json
import hashlib
import os
import stat
from collections.abc import Callable, Mapping
import errno
import socket
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class ProviderConfigurationError(RuntimeError):
    pass


_PROVIDER_CONFIGURATION_REASON_CODES = {
    "provider scope is required": "scope_missing",
    "provider configuration is unavailable for tenant scope": "scope_unconfigured",
    "provider secret directory is unavailable": "secret_directory_unavailable",
    "provider configuration is ambiguous": "scope_file_ambiguous",
    "provider configuration is unavailable": "scope_file_unavailable",
    "provider secret file permissions are too broad": "scope_file_permissions",
    "provider configuration is invalid": "scope_file_invalid",
}


def safe_provider_configuration_reason_code(error: ProviderConfigurationError) -> str:
    """Return a stable, non-sensitive reason code for provider config failures."""
    message = str(error)
    if message.startswith("unsupported ") and message.endswith(" provider"):
        return "provider_selector_unsupported"
    return _PROVIDER_CONFIGURATION_REASON_CODES.get(message, "configuration_error")


DEFAULT_PROVIDER_TIMEOUT_SECONDS = 10


class ProviderRequestError(RuntimeError):
    """Sanitized provider failure with a delivery-safety classification."""

    def __init__(self, code: str, *, outcome: str, status_code: int | None = None,
                 retry_after_seconds: int | None = None) -> None:
        super().__init__(code)
        self.outcome = outcome
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        self.error_code = code


def parse_retry_after(value: str | None) -> int | None:
    """Parse Retry-After seconds or HTTP-date into a bounded delay."""
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    try:
        if value.isdigit():
            delay = max(1, int(value))
        else:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=UTC)
            delay = max(1, int((retry_at - datetime.now(UTC)).total_seconds()))
        # Do not shorten a provider's requested delay. An excessive value is
        # treated as unusable and left for operator-controlled retry.
        return delay if delay <= 604800 else None
    except (TypeError, ValueError, OverflowError):
        return None


class ProviderHTTPError(ProviderRequestError):
    def __init__(self, status_code: int, *, retryable: bool | None = None,
                 retry_after_seconds: int | None = None) -> None:
        if status_code == 429:
            outcome = "retryable"
        elif 500 <= status_code <= 599:
            outcome = "outcome_unknown"
        else:
            outcome = "definite_failure"
        super().__init__(f"provider_http_error:{status_code}", outcome=outcome,
                         status_code=status_code,
                         retry_after_seconds=retry_after_seconds if outcome == "retryable" else None)
        self.retryable = retryable if retryable is not None else outcome == "retryable"


class ProviderTransportError(ProviderRequestError):
    pass


@dataclass(frozen=True)
class ProviderAuditEvent:
    tenant_id: str
    business_id: str
    provider: str
    operation: str
    idempotency_key: str
    outcome: str
    error_code: str | None = None
    occurred_at: datetime = datetime.min.replace(tzinfo=UTC)


class ProviderAuditSink(Protocol):
    def emit(self, event: ProviderAuditEvent) -> None: ...


class TenantConfigResolver(Protocol):
    def resolve(self, *, tenant_id: str, business_id: str) -> Mapping[str, str]: ...


class MappingTenantConfig:
    """Explicit per-tenant/business configuration; missing scopes fail closed."""

    def __init__(self, values: Mapping[tuple[str, str], Mapping[str, str]]) -> None:
        self._values = {key: dict(value) for key, value in values.items()}

    def resolve(self, *, tenant_id: str, business_id: str) -> Mapping[str, str]:
        if not tenant_id.strip() or not business_id.strip():
            raise ProviderConfigurationError("provider scope is required")
        value = self._values.get((tenant_id, business_id))
        if value is None:
            raise ProviderConfigurationError("provider configuration is unavailable for tenant scope")
        return dict(value)


class DirectoryTenantConfigResolver:
    """Resolve tenant credentials from read-only, scope-hashed mounted secret files.

    A file is named by SHA-256 of the tenant/business scope, never by caller text.
    The contents are a JSON object of string configuration values. It is intended
    for a secret volume (for example, a Kubernetes projected Secret volume).
    """

    def __init__(self, root: str | Path, *, max_bytes: int = 65536) -> None:
        try:
            self._root = Path(root).resolve(strict=True)
        except OSError:
            raise ProviderConfigurationError("provider secret directory is unavailable") from None
        if not self._root.is_dir() or max_bytes < 1:
            raise ProviderConfigurationError("provider secret directory is unavailable")
        self._max_bytes = max_bytes

    def resolve(self, *, tenant_id: str, business_id: str) -> Mapping[str, str]:
        if not tenant_id.strip() or not business_id.strip():
            raise ProviderConfigurationError("provider scope is required")
        scope = hashlib.sha256(f"{tenant_id}\0{business_id}".encode()).hexdigest()
        path = self._root / f"{scope}.json"
        # Render rejects secret filenames beginning with a digit. Preserve the
        # legacy name and use the same tenant-scoped hash with a fixed prefix.
        # Existing invalid or unsafe legacy files must still fail closed.
        if not path.exists() and not path.is_symlink():
            path = self._root / f"scope-{scope}.json"
        try:
            if path.is_symlink():
                raise ProviderConfigurationError("provider configuration is unavailable")
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(path, flags)
            try:
                metadata = os.fstat(descriptor)
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > self._max_bytes:
                    raise ProviderConfigurationError("provider configuration is unavailable")
                if os.name != "nt":
                    mode = stat.S_IMODE(metadata.st_mode)
                    groups = set(os.getgroups()) | {os.getgid()}
                    if (mode & 0o007 or mode & 0o222
                            or not mode & 0o400 and not (mode & 0o040 and metadata.st_gid in groups)):
                        raise ProviderConfigurationError("provider secret file permissions are too broad")
                with os.fdopen(descriptor, "rb", closefd=False) as secret_file:
                    raw = secret_file.read(self._max_bytes + 1)
            finally:
                os.close(descriptor)
        except ProviderConfigurationError:
            raise
        except OSError:
            raise ProviderConfigurationError("provider configuration is unavailable") from None
        if len(raw) > self._max_bytes:
            raise ProviderConfigurationError("provider configuration is unavailable")
        try:
            values = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ProviderConfigurationError("provider configuration is invalid") from None
        if (not isinstance(values, dict) or not values
                or any(not isinstance(key, str) or not isinstance(value, str)
                       for key, value in values.items())):
            raise ProviderConfigurationError("provider configuration is invalid")
        return values


class JSONHTTPTransport(Protocol):
    def request(self, method: str, url: str, *, headers: Mapping[str, str],
                body: bytes | None = None, timeout: float = 10.0) -> tuple[int, Mapping[str, Any]]: ...


class UrllibJSONTransport:
    """Small synchronous JSON transport with sanitized errors."""

    def request(self, method: str, url: str, *, headers: Mapping[str, str],
                body: bytes | None = None, timeout: float = 10.0) -> tuple[int, Mapping[str, Any]]:
        request = Request(url, data=body, headers=dict(headers), method=method)
        try:
            with urlopen(request, timeout=timeout) as response:
                raw = response.read()
                decoded = dict(self._decode(raw))
                provider_headers = {}
                provider_id = response.headers.get("X-Message-Id")
                retry_after = response.headers.get("Retry-After")
                if provider_id:
                    provider_headers["x-message-id"] = provider_id
                if retry_after:
                    provider_headers["retry-after"] = retry_after
                if provider_headers:
                    decoded["provider_response_headers"] = provider_headers
                return response.status, decoded
        except HTTPError as exc:
            try:
                retry_after = parse_retry_after(exc.headers.get("Retry-After"))
            except AttributeError:
                retry_after = None
            raise ProviderHTTPError(exc.code, retry_after_seconds=retry_after) from None
        except URLError as exc:
            reason = exc.reason
            if (isinstance(reason, (socket.gaierror, ConnectionRefusedError))
                    or isinstance(reason, OSError) and reason.errno in {
                        errno.ECONNREFUSED, errno.ENETUNREACH, errno.EHOSTUNREACH,
                        errno.EADDRNOTAVAIL,
                    }):
                raise ProviderTransportError(
                    "provider_connection_not_established", outcome="definite_failure",
                ) from None
            raise ProviderTransportError(
                "provider_transport_ambiguous", outcome="outcome_unknown",
            ) from None
        except TimeoutError:
            raise ProviderTransportError(
                "provider_timeout_ambiguous", outcome="outcome_unknown",
            ) from None
        except ConnectionRefusedError:
            raise ProviderTransportError(
                "provider_connection_not_established", outcome="definite_failure",
            ) from None
        except OSError:
            raise ProviderTransportError(
                "provider_transport_ambiguous", outcome="outcome_unknown",
            ) from None

    @staticmethod
    def _decode(raw: bytes) -> Mapping[str, Any]:
        if not raw:
            return {}
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {}
        return value if isinstance(value, Mapping) else {}


class CallableAuditSink:
    def __init__(self, callback: Callable[[ProviderAuditEvent], None]) -> None:
        self._callback = callback

    def emit(self, event: ProviderAuditEvent) -> None:
        self._callback(event)


def emit_audit(sink: ProviderAuditSink, *, tenant_id: str, business_id: str,
               provider: str, operation: str, idempotency_key: str,
               outcome: str, error_code: str | None = None) -> None:
    sink.emit(ProviderAuditEvent(
        tenant_id=tenant_id, business_id=business_id, provider=provider,
        operation=operation, idempotency_key=idempotency_key,
        outcome=outcome, error_code=error_code, occurred_at=datetime.now(UTC),
    ))


def json_request(transport: JSONHTTPTransport, method: str, url: str, *,
                headers: Mapping[str, str], payload: Mapping[str, Any] | None = None,
                timeout: float = 10.0) -> Mapping[str, Any]:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8") if payload is not None else None
    status, response = transport.request(
        method, url, headers={"Content-Type": "application/json", **headers},
        body=body, timeout=timeout,
    )
    if not 200 <= status < 300:
        raise ProviderHTTPError(status, retryable=status == 429 or status >= 500)
    return response


__all__ = [
    "CallableAuditSink", "DirectoryTenantConfigResolver", "JSONHTTPTransport", "MappingTenantConfig",
    "ProviderAuditEvent", "ProviderAuditSink", "ProviderConfigurationError",
    "ProviderHTTPError", "ProviderRequestError", "ProviderTransportError",
    "TenantConfigResolver", "UrllibJSONTransport", "emit_audit", "parse_retry_after",
    "json_request", "safe_provider_configuration_reason_code",
]
