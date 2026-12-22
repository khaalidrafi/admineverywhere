"""Tests for the upgraded OpenAPI tool generator and Streamable HTTP MCP server.

Covers reused protocol handling (item B), exclusions (item C), fixes
D8-D12, and dual-app rules F4/F5/F8/F9.
"""
import io
import json
import os
import subprocess
import sys
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, override_settings
from rest_framework.authtoken.models import Token

from admineverywhere import mcp_gen, schema_resources
from admineverywhere.mcp_oauth.models import McpOAuthClient, McpOAuthToken

RESOURCE_URL = "https://admin.example.com/mcp"
PUBLIC_URL = "https://admin.example.com"
CLAUDE_CB = "https://claude.ai/api/mcp/auth_callback"

# Sample OpenAPI schema with $ref, query params, custom action (orders_transition
# requiring expected_status — D11), and CRUD endpoints (D12).
SAMPLE_OPENAPI = {
    "openapi": "3.0.3",
    "info": {"title": "Sample Store API", "version": "1.0.0"},
    "paths": {
        "/api/orders/": {
            "get": {
                "operationId": "orders_list",
                "summary": "List orders",
                "parameters": [
                    {"name": "status", "in": "query", "schema": {"type": "string", "enum": ["pending", "shipped"]}},
                    {"name": "search", "in": "query", "schema": {"type": "string"}},
                    {"name": "page", "in": "query", "schema": {"type": "integer"}},
                    {"name": "page_size", "in": "query", "schema": {"type": "integer"}},
                    {"name": "ordering", "in": "query", "schema": {"type": "string"}},
                ],
            },
            "post": {
                "operationId": "orders_create",
                "summary": "Create order",
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/OrderCreateRequest"}
                        }
                    },
                },
            },
        },
        "/api/orders/{id}/": {
            "get": {"operationId": "orders_retrieve", "summary": "Get order"},
            "patch": {
                "operationId": "orders_partial_update",
                "summary": "Update order",
                "requestBody": {
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/OrderPatchRequest"}
                        }
                    }
                },
            },
            "delete": {"operationId": "orders_destroy", "summary": "Delete order"},
        },
        "/api/orders/{id}/transition/": {
            "post": {
                "operationId": "orders_transition",
                "summary": "Transition order status",
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/OrderTransitionRequest"}
                        }
                    },
                },
            }
        },
        "/api/orders/{id}/history/": {
            "get": {"operationId": "orders_history", "summary": "Order history"},
        },
    },
    "components": {
        "schemas": {
            "OrderCreateRequest": {
                "type": "object",
                "properties": {
                    "customer": {"type": "integer"},
                    "total": {"type": "string"},
                    "notes": {"type": "string"},
                },
                "required": ["customer", "total"],
            },
            "OrderPatchRequest": {
                "type": "object",
                "properties": {
                    "notes": {"type": "string"},
                    "status": {"type": "string"},
                },
            },
            "OrderTransitionRequest": {
                "type": "object",
                "properties": {
                    "transition": {"type": "string", "enum": ["confirmed", "shipped", "cancelled"]},
                    "expected_status": {"type": "string", "enum": ["pending", "confirmed", "shipped"]},
                },
                "required": ["transition", "expected_status"],
            },
        }
    },
}


def test_d11_d12_f9_openapi_typed_tools_annotations_and_vendor_neutral():
    tools = schema_resources.build_tools_from_openapi(SAMPLE_OPENAPI, prefix="/api/")
    by_name = {t["name"]: t for t in tools}

    # D11: orders_transition uses expected_status directly from OpenAPI (NOT expected)
    trans = by_name["orders_transition"]
    props = trans["inputSchema"]["properties"]
    assert "expected_status" in props
    assert "expected" not in props
    assert "transition" in props
    assert "id" in props
    assert set(trans["inputSchema"]["required"]) == {"id", "transition", "expected_status"}

    # D12: typed fields, NOT free-form data object; query params preserved
    create_t = by_name["orders_create"]
    assert "data" not in create_t["inputSchema"]["properties"]
    assert set(create_t["inputSchema"]["properties"]) == {"customer", "total", "notes"}
    assert set(create_t["inputSchema"]["required"]) == {"customer", "total"}

    list_t = by_name["orders_list"]
    assert {"status", "search", "page", "page_size", "ordering"} <= set(
        list_t["inputSchema"]["properties"]
    )

    # D12: annotations set by operation semantics
    assert list_t["annotations"]["readOnlyHint"] is True
    assert list_t["annotations"]["destructiveHint"] is False
    assert by_name["orders_retrieve"]["annotations"]["readOnlyHint"] is True
    assert by_name["orders_history"]["annotations"]["readOnlyHint"] is True
    assert by_name["orders_destroy"]["annotations"]["readOnlyHint"] is False
    assert by_name["orders_destroy"]["annotations"]["destructiveHint"] is True
    assert by_name["orders_create"]["annotations"]["readOnlyHint"] is False
    assert by_name["orders_update"]["annotations"]["idempotentHint"] is True

    # F9: no Gemini or Claude specific wording in tool names, schemas, or annotations
    serialized = json.dumps(tools).lower()
    assert "gemini" not in serialized
    assert "claude" not in serialized


def test_branding_tools_do_not_double_prepend_api_host(tmp_path):
    out = tmp_path / "stdio_mcp.py"
    call_command(
        "build_mcp",
        out=str(out),
        api_host="https://admin.example.com",
        stdout=io.StringIO(),
    )
    src = out.read_text()
    assert "_call(\"GET\", API_HOST +" not in src
    assert "_call(\"PUT\", API_HOST +" not in src
    assert "_call(\"GET\", \"/admineverywhere/branding/\")" in src


def test_build_mcp_http_mode_protocol_versions_batches_origin_and_https_forwarding(tmp_path):
    schema_file = tmp_path / "schema.json"
    schema_file.write_text(json.dumps(SAMPLE_OPENAPI))
    out = tmp_path / "http_mcp.py"
    call_command(
        "build_mcp",
        out=str(out),
        schema=str(schema_file),
        api_host="https://admin.example.com",
        transport="http",
        allow_tools="orders_list,orders_transition",
        stdout=io.StringIO(),
    )
    ns = {}
    exec(compile(out.read_text(), str(out), "exec"), ns)

    # D9: 2024-11-05 must NOT be offered over HTTP; 2025-03-26/06-18/11-25 supported
    assert "2024-11-05" not in ns["HTTP_SUPPORTED_PROTOCOLS"]
    for ver in ("2025-11-25", "2025-06-18", "2025-03-26"):
        assert ver in ns["HTTP_SUPPORTED_PROTOCOLS"]

    # Fake token validator returning (username, token_env)
    def validator(raw_tok, expected_resource):
        if raw_tok == "aemcp_at_valid" and expected_resource == RESOURCE_URL:
            return ("alice", "AGENT_TOKEN_CLAUDE")
        return None

    # Fake HTTPS API caller to verify C (calls HTTPS API with agent token + attribution)
    recorded = []
    def fake_api(method, path, body=None, token="", acted_by=""):
        recorded.append({
            "method": method, "path": path, "body": body,
            "token": token, "acted_by": acted_by,
        })
        return {"ok": True, "path": path}

    handler = ns["make_http_handler"](
        resource_url=RESOURCE_URL,
        public_url=PUBLIC_URL,
        allowed_origins=["https://claude.ai"],
        token_validator=validator,
        api_caller=fake_api,
    )

    with mock.patch.dict(os.environ, {"AGENT_TOKEN_CLAUDE": "cla-secret-tok"}):
        # 401 with WWW-Authenticate resource_metadata (B, F5)
        st, hdrs, body = handler("POST", "/mcp", {"Content-Type": "application/json"}, b"{}")
        assert st == 401
        assert "resource_metadata=" in hdrs["WWW-Authenticate"]
        assert "/.well-known/oauth-protected-resource/mcp" in hdrs["WWW-Authenticate"]

        # C: ordinary DRF staff token rejected on /mcp
        st, _, _ = handler(
            "POST", "/mcp",
            {"Authorization": "Bearer drf_staff_token_raw", "Content-Type": "application/json"},
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode(),
        )
        assert st == 401

        auth_hdrs = {
            "Authorization": "Bearer aemcp_at_valid",
            "Content-Type": "application/json",
        }

        # D10: disallowed Origin rejected; missing Origin allowed; allowed Origin echoed
        st, hdrs, _ = handler(
            "POST", "/mcp",
            {**auth_hdrs, "Origin": "https://evil.example.com"},
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode(),
        )
        assert st == 403
        assert "Access-Control-Allow-Origin" not in hdrs

        st, hdrs, _ = handler(
            "POST", "/mcp",
            {**auth_hdrs, "Origin": "https://claude.ai"},
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode(),
        )
        assert st == 200
        assert hdrs["Access-Control-Allow-Origin"] == "https://claude.ai"

        # B: GET -> 405
        st, hdrs, _ = handler("GET", "/mcp", auth_hdrs, b"")
        assert st == 405
        assert "POST" in hdrs["Allow"]

        # B: Notification -> 202
        st, _, _ = handler(
            "POST", "/mcp", auth_hdrs,
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode(),
        )
        assert st == 202

        # B: >1 MB limit -> 413
        st, _, _ = handler("POST", "/mcp", auth_hdrs, b" " * (1024 * 1024 + 5))
        assert st == 413

        # B: parse error -> 400 / -32700
        st, _, body = handler("POST", "/mcp", auth_hdrs, b"{not json")
        assert st == 400
        assert json.loads(body)["error"]["code"] == -32700

        # D9: initialize requesting 2024-11-05 over HTTP does NOT echo 2024-11-05
        st, _, body = handler(
            "POST", "/mcp", auth_hdrs,
            json.dumps({
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"},
            }).encode(),
        )
        assert st == 200
        assert json.loads(body)["result"]["protocolVersion"] != "2024-11-05"

        # D9: batch allowed on 2025-03-26, rejected on 2025-06-18 and 2025-11-25
        batch = json.dumps([
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        ]).encode()
        st, _, body = handler(
            "POST", "/mcp", {**auth_hdrs, "MCP-Protocol-Version": "2025-03-26"}, batch
        )
        assert st == 200
        assert len(json.loads(body)) == 2

        for modern in ("2025-06-18", "2025-11-25"):
            st, _, body = handler(
                "POST", "/mcp", {**auth_hdrs, "MCP-Protocol-Version": modern}, batch
            )
            assert st == 400
            assert json.loads(body)["error"]["code"] == -32600

        # B: allowlist filters tools/list and blocks disallowed tools/call
        st, _, body = handler(
            "POST", "/mcp", auth_hdrs,
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode(),
        )
        names = {t["name"] for t in json.loads(body)["result"]["tools"]}
        assert names == {"orders_list", "orders_transition"}

        st, _, body = handler(
            "POST", "/mcp", auth_hdrs,
            json.dumps({
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "orders_destroy", "arguments": {"id": "1"}},
            }).encode(),
        )
        assert json.loads(body)["error"]["code"] == -32602

        # C & F8: tool call forwards over HTTPS with agent token + attribution header
        st, _, body = handler(
            "POST", "/mcp", auth_hdrs,
            json.dumps({
                "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {
                    "name": "orders_transition",
                    "arguments": {"id": "7", "transition": "shipped", "expected_status": "confirmed"},
                },
            }).encode(),
        )
        assert st == 200
        assert json.loads(body)["result"]["isError"] is False
        assert recorded[-1] == {
            "method": "POST",
            "path": "/api/orders/7/transition/",
            "body": {"transition": "shipped", "expected_status": "confirmed"},
            "token": "cla-secret-tok",
            "acted_by": "alice",
        }


def test_django_mcp_endpoint_rejects_raw_staff_drf_token():
    User = get_user_model()
    User.objects.filter(username="staff1").delete()
    staff = User.objects.create_user(username="staff1", password="pw", is_staff=True)
    drf_tok = Token.objects.create(user=staff)

    # Create minimal generated HTTP server and mount its Django view
    from admineverywhere.mcp_oauth.views import make_django_mcp_view

    c = Client()
    with override_settings(
        DEBUG=False,
        ALLOWED_HOSTS=["testserver", "admin.example.com"],
        MCP_PUBLIC_URL=PUBLIC_URL,
    ):
        view = make_django_mcp_view(
            tools=schema_resources.build_tools_from_openapi(SAMPLE_OPENAPI),
            api_host="https://admin.example.com",
        )
        from django.test import RequestFactory
        rf = RequestFactory()
        req = rf.post(
            "/mcp",
            data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {drf_tok.key}",
        )
        resp = view(req)
        assert resp.status_code == 401
        assert "resource_metadata=" in resp["WWW-Authenticate"]
