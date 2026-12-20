"""Documented public route contract for the implemented gateway."""

PUBLIC_ROUTES = {
    "POST /v1/videos": "multipart upload -> VideoUploadResponse",
    "POST /v1/sessions": "SessionCreateRequest -> SessionCreateResponse",
    "POST /v1/sessions/{session_id}/turns": "TurnRequest -> SSE(meta|token|metrics|done|error)",
    "GET /v1/sessions/{session_id}": "-> SessionResponse",
    "DELETE /v1/sessions/{session_id}": "-> deletion result",
    "GET /healthz": "-> HealthResponse",
    "GET /readyz": "-> HealthResponse",
    "GET /metrics": "reserved for a later stage",
}
