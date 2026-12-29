"""Pure OpenAPI -> resource and MCP tool derivation.

No Django imports in this module: everything here is a pure function over
an OpenAPI ``paths`` document, so the generators (and their tests) run
without a project or a live server.

Provides:
- ``derive_resources(paths, prefix)`` and ``build_tools(resources)`` for
  backward-compatible CRUD resource specs (shared by Emacs and stdio MCP).
- ``build_tools_from_openapi(openapi_doc, prefix, allowlist)`` for typed,
  annotated MCP tools derived directly from the OpenAPI schema — resolves
  ``$ref`` request bodies, query parameters, and custom actions (D11, D12,
  F9). Never uses hardcoded ``TOOL_SPECS``.
"""
from __future__ import annotations

import copy
import re

_DETAIL_PARAM_RE = re.compile(r"^\{[^/]+\}$")
_PARAM_NAME_RE = re.compile(r"\{([^/]+)\}")
_NON_RESOURCE_SEGMENTS = frozenset({"schema"})
_HTTP_METHODS = ("get", "post", "put", "patch", "delete")


def derive_resources(paths: dict, prefix: str = "/api/") -> list[dict]:
    """Pair OpenAPI collection/detail paths into resource specs."""
    if not prefix.startswith("/"):
        prefix = "/" + prefix
    if not prefix.endswith("/"):
        prefix += "/"
    collections: dict[str, dict] = {}
    details: dict[str, str] = {}
    for path, ops in paths.items():
        if not path.startswith(prefix) or not path.endswith("/"):
            continue
        rest = path[len(prefix):-1]
        segments = rest.split("/")
        if len(segments) == 1 and segments[0] and segments[0] not in _NON_RESOURCE_SEGMENTS:
            collections[segments[0]] = ops or {}
        elif len(segments) == 2 and _DETAIL_PARAM_RE.match(segments[1]):
            details[segments[0]] = path
    resources = []
    for name in sorted(collections):
        col_ops = collections[name]
        detail_path = details.get(name)
        det_ops = paths.get(detail_path, {}) if detail_path else {}
        resources.append({
            "name": name,
            "list_path": prefix + name + "/",
            "detail_path": detail_path,
            "list": "get" in col_ops,
            "create": "post" in col_ops,
            "retrieve": "get" in det_ops,
            "update": "put" in det_ops or "patch" in det_ops,
            "destroy": "delete" in det_ops,
        })
    return resources


def _tool(name: str, description: str, properties: dict, required: list,
          annotations: dict | None = None) -> dict:
    """One MCP tool definition (JSON-Schema input + optional annotations)."""
    t = {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required,
        },
    }
    if annotations is not None:
        t["annotations"] = annotations
    return t


def build_tools(resources: list[dict]) -> list[dict]:
    """Turn resource specs into legacy CRUD MCP tool definitions."""
    tools: list[dict] = []
    for r in resources:
        n = r["name"]
        if r["list"]:
            tools.append(_tool(
                f"{n}_list", f"List {n} (paginated).",
                {"page": {"type": "integer"}, "page_size": {"type": "integer"}}, [],
                {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
            ))
        if r["retrieve"]:
            tools.append(_tool(
                f"{n}_retrieve", f"Fetch one {n} record by id.",
                {"id": {"type": "string"}}, ["id"],
                {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
            ))
        if r["create"]:
            tools.append(_tool(
                f"{n}_create", f"Create a {n} record.",
                {"data": {"type": "object"}}, ["data"],
                {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
            ))
        if r["update"]:
            tools.append(_tool(
                f"{n}_update", f"Edit a {n} record (partial body is fine).",
                {"id": {"type": "string"}, "data": {"type": "object"}},
                ["id", "data"],
                {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
            ))
        if r["destroy"]:
            tools.append(_tool(
                f"{n}_destroy", f"Delete a {n} record by id.",
                {"id": {"type": "string"}}, ["id"],
                {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False},
            ))
    tools.append(_tool(
        "api_overview", "List the resources this server exposes.", {}, [],
        {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    ))
    tools.append(_tool(
        "branding_get", "Read the live admin branding (name, colors, logo).", {}, [],
        {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    ))
    tools.append(_tool(
        "branding_set", "Update the live admin branding (applied without rebuild).",
        {"data": {"type": "object"}}, ["data"],
        {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    ))
    return tools


def _resolve_ref(doc: dict, schema: dict, _seen: frozenset = frozenset()) -> dict:
    """Resolve local OpenAPI ``$ref`` pointers (with cycle guard)."""
    if not isinstance(schema, dict):
        return {}
    ref = schema.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/") or ref in _seen:
        return copy.deepcopy(schema)
    node = doc
    for part in ref[2:].split("/"):
        if not isinstance(node, dict) or part not in node:
            return {}
        node = node[part]
    resolved = _resolve_ref(doc, node, _seen | {ref})
    for k, v in schema.items():
        if k != "$ref" and k not in resolved:
            resolved[k] = copy.deepcopy(v)
    return resolved


def _annotations_for_method(method: str) -> dict:
    m = method.lower()
    if m == "get":
        return {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
    if m == "delete":
        return {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False}
    if m in ("put", "patch"):
        return {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
    return {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}


def _clean_schema_prop(doc: dict, prop_schema: dict) -> dict:
    resolved = _resolve_ref(doc, prop_schema)
    out = {}
    for key in ("type", "enum", "description", "format", "items", "properties",
                "required", "oneOf", "anyOf", "nullable", "default"):
        if key in resolved:
            val = resolved[key]
            if key == "items" and isinstance(val, dict):
                val = _clean_schema_prop(doc, val)
            elif key == "properties" and isinstance(val, dict):
                val = {pk: _clean_schema_prop(doc, pv) for pk, pv in val.items()}
            elif key in ("oneOf", "anyOf") and isinstance(val, list):
                val = [_clean_schema_prop(doc, item) for item in val if isinstance(item, dict)]
            out[key] = val
    return out or {"type": "string"}


def _derive_tool_name(prefix: str, path: str, method: str) -> str:
    rest = path[len(prefix):].strip("/")
    segments = [s for s in rest.split("/") if s and not _DETAIL_PARAM_RE.match(s)]
    base_name = "_".join(re.sub(r"[^a-zA-Z0-9]+", "_", s).strip("_").lower() for s in segments)
    has_detail_param = any(_DETAIL_PARAM_RE.match(s) for s in rest.split("/"))
    action_tail = len(rest.split("/")) >= 3
    m = method.lower()
    if action_tail:
        return base_name
    if m == "get":
        return f"{base_name}_retrieve" if has_detail_param else f"{base_name}_list"
    if m == "post":
        return f"{base_name}_create"
    if m in ("put", "patch"):
        return f"{base_name}_update"
    if m == "delete":
        return f"{base_name}_destroy"
    return f"{base_name}_{m}"


def build_tools_from_openapi(
    openapi_doc: dict,
    prefix: str = "/api/",
    allowlist: set[str] | frozenset[str] | None = None,
) -> list[dict]:
    """Generate typed, annotated MCP tools directly from an OpenAPI schema.

    Fixes D11 (never hand-writes mismatched fields like ``expected`` instead
    of ``expected_status``) and D12 (typed schemas + MCP annotations instead
    of free-form ``data`` objects). Tool names, schemas, and annotations
    contain nothing specific to any AI vendor (F9).
    """
    if not prefix.startswith("/"):
        prefix = "/" + prefix
    if not prefix.endswith("/"):
        prefix += "/"

    paths = openapi_doc.get("paths") or {}
    tools: list[dict] = []
    seen_names: set[str] = set()

    for path in sorted(paths):
        if not path.startswith(prefix):
            continue
        head = path[len(prefix):].strip("/").split("/")[0]
        if not head or head in _NON_RESOURCE_SEGMENTS:
            continue
        ops = paths.get(path) or {}
        path_params = _PARAM_NAME_RE.findall(path)

        # Prefer PATCH over PUT when both map to <resource>_update.
        methods = [m for m in _HTTP_METHODS if m in ops]
        if "patch" in methods and "put" in methods:
            methods = [m for m in methods if m != "put"]

        for method in methods:
            op = ops.get(method) or {}
            name = _derive_tool_name(prefix, path, method)
            if name in seen_names:
                continue
            if allowlist is not None and name not in allowlist:
                continue
            seen_names.add(name)

            properties: dict[str, dict] = {}
            required: list[str] = []
            query_params: list[str] = []
            body_fields: list[str] = []

            for p in path_params:
                properties[p] = {"type": "string", "description": f"Path parameter {p}."}
                required.append(p)

            for param in op.get("parameters") or []:
                param = _resolve_ref(openapi_doc, param)
                p_name = param.get("name")
                p_in = param.get("in")
                if not p_name or p_in not in ("query", "path"):
                    continue
                p_schema = _clean_schema_prop(openapi_doc, param.get("schema") or {"type": "string"})
                if param.get("description") and "description" not in p_schema:
                    p_schema["description"] = param["description"]
                properties[p_name] = p_schema
                if p_in == "query":
                    query_params.append(p_name)
                if param.get("required") and p_name not in required:
                    required.append(p_name)

            req_body = _resolve_ref(openapi_doc, op.get("requestBody") or {})
            content = req_body.get("content") or {}
            json_media = content.get("application/json") or {}
            body_schema = _resolve_ref(openapi_doc, json_media.get("schema") or {})
            body_props = body_schema.get("properties") or {}
            body_req = body_schema.get("required") or []

            for field_name, field_schema in body_props.items():
                resolved_field = _resolve_ref(openapi_doc, field_schema)
                if resolved_field.get("readOnly"):
                    continue
                properties[field_name] = _clean_schema_prop(openapi_doc, resolved_field)
                body_fields.append(field_name)
                if field_name in body_req and field_name not in required:
                    required.append(field_name)

            description = (op.get("summary") or op.get("description") or f"{method.upper()} {path}").strip()
            tool = _tool(
                name,
                description,
                properties,
                required,
                annotations=_annotations_for_method(method),
            )
            tool["_dispatch"] = {
                "method": method.upper(),
                "path": path,
                "path_params": path_params,
                "query_params": query_params,
                "body_fields": body_fields,
            }
            tools.append(tool)

    return tools


def public_tool(tool: dict) -> dict:
    """Strip internal dispatch metadata before returning a tool in ``tools/list``."""
    out = {
        "name": tool["name"],
        "description": tool["description"],
        "inputSchema": tool["inputSchema"],
    }
    if "annotations" in tool:
        out["annotations"] = tool["annotations"]
    return out
