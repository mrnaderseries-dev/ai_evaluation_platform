"""Tenant boundaries, membership lifecycle and legacy ownership attestation.

Nothing in this package reads a tenant from a request header, a token claim or
an event payload. A scope is constructed from a membership row and passed
explicitly to whatever needs it.
"""

from __future__ import annotations

from .context import (
    Actor,
    DataScope,
    ScopeError,
    SystemScope,
    TenantScope,
    require_tenant_scope,
    system_scope,
)

__all__ = [
    "Actor",
    "DataScope",
    "ScopeError",
    "SystemScope",
    "TenantScope",
    "require_tenant_scope",
    "system_scope",
]
