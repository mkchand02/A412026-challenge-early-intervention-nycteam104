"""Google-managed BigQuery MCP server, consumed by the network auditor (rubric requirement).

Auth: Application Default Credentials (the Cloud Run service account in production,
`gcloud auth application-default login` locally). The token is refreshed per request
through header_provider, so the connection keeps working after the 1-hour token expiry.

IAM the service account needs: MCP Tool User, BigQuery Job User, BigQuery Data Viewer
on the dataset. Check the "Use the BigQuery MCP server" doc for any enable step.
"""

from __future__ import annotations

import logging
import re
import threading

from . import config

log = logging.getLogger(__name__)

_lock = threading.Lock()
_creds = None

# Only read-only tools are exposed to the model. We filter by name pattern rather than by an
# exact list because the server's tool names may change; guards.py also refuses writes.
_UNSAFE_TOOL = re.compile(r"(insert|delete|update|create|drop|alter|write|append|load|copy|export)", re.IGNORECASE)


def _bearer_headers(_ctx=None) -> dict[str, str]:
    global _creds
    import google.auth
    import google.auth.transport.requests

    with _lock:
        if _creds is None:
            _creds, project = google.auth.default(scopes=["https://www.googleapis.com/auth/bigquery"])
            if not config.PROJECT and project:
                config.PROJECT = project
        if not _creds.valid:
            _creds.refresh(google.auth.transport.requests.Request())
        token = _creds.token
    headers = {"Authorization": f"Bearer {token}"}
    if config.PROJECT:
        headers["x-goog-user-project"] = config.PROJECT
    return headers


def _read_only(tool, _ctx=None) -> bool:
    return not _UNSAFE_TOOL.search(getattr(tool, "name", ""))


def bigquery_mcp_toolset():
    """Returns an McpToolset, or None if MCP is disabled or the libraries are missing."""
    if not config.USE_MCP:
        return None
    try:
        from google.adk.tools.mcp_tool.mcp_session_manager import StreamableHTTPConnectionParams
        from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
    except ImportError as e:  # pragma: no cover
        log.warning("MCP disabled: %s", e)
        return None
    return McpToolset(
        connection_params=StreamableHTTPConnectionParams(url=config.MCP_URL),
        header_provider=_bearer_headers,
        tool_filter=_read_only,
        tool_name_prefix="bq_mcp",
    )
