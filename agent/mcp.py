"""Google-managed BigQuery MCP server (remote, streamable HTTP) as an ADK toolset.

Auth uses Application Default Credentials (your user locally, the service account
on Cloud Run). Tokens are refreshed per request through header_provider.
Kill switch: A4I_BQ_MCP_ENABLED=false (custom graph tools keep working).
"""

from __future__ import annotations

import logging
import re

from . import config

log = logging.getLogger(__name__)

_WRITE_SQL = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|CREATE|DROP|ALTER|TRUNCATE|GRANT|REVOKE|EXPORT)\b", re.I)


def bigquery_mcp_toolset():
    """Return an McpToolset for the BigQuery MCP server, or None if disabled/unavailable."""
    if not config.BQ_MCP_ENABLED or config.BACKEND == "local":
        return None
    try:
        import google.auth
        from google.auth.transport.requests import Request
        from google.adk.tools.mcp_tool import McpToolset, StreamableHTTPConnectionParams

        creds, adc_project = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        project = config.PROJECT or adc_project

        def headers(_ctx=None) -> dict[str, str]:
            if not creds.valid:
                creds.refresh(Request())
            h = {"Authorization": f"Bearer {creds.token}"}
            if project:
                h["x-goog-user-project"] = project
            return h

        return McpToolset(
            connection_params=StreamableHTTPConnectionParams(url=config.BQ_MCP_URL),
            header_provider=headers,
        )
    except Exception as e:  # noqa: BLE001
        log.warning("BigQuery MCP disabled: %s", e)
        return None


def _sql_args(args: dict) -> str:
    return " ".join(str(v) for v in args.values() if isinstance(v, str))


def readonly_sql_guard(tool, args, tool_context):
    """before_tool_callback: block writes through MCP."""
    if _WRITE_SQL.search(_sql_args(args)):
        return {"error": "Blocked: this assistant has read-only access to BigQuery."}
    return None


def readonly_no_audit_guard(tool, args, tool_context):
    """before_tool_callback for the network auditor: read-only and no audit_* columns."""
    blocked = readonly_sql_guard(tool, args, tool_context)
    if blocked:
        return blocked
    if "audit_" in _sql_args(args).lower():
        return {"error": "Blocked: audit_* demographic columns are reserved for the post-output Equity Audit."}
    return None
