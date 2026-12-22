"""build_mcp — generate a standalone MCP server (stdio or Streamable HTTP).

Usage:
    python manage.py build_mcp --api-host https://admin.example.com
                               [--transport stdio|http]
                               [--out ./mcp_admin_server.py]
                               [--schema schema.json]
                               [--server-name admineverywhere-mcp]
                               [--token-env ADMINEVERYWHERE_API_TOKEN]
                               [--path-prefix /api/]
                               [--allow-tools orders_list,orders_transition]
                               [--attribution-header X-Acted-By]
"""
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from admineverywhere import mcp_gen, schema_resources
from admineverywhere.branding import normalize_api_host


def _plugin_version() -> str:
    try:
        from importlib.metadata import version
        return version("admineverywhere")
    except Exception:                                    # pragma: no cover
        return "dev"


def _generate_schema() -> dict:
    try:
        from drf_spectacular.generators import SchemaGenerator
    except ImportError as exc:
        raise CommandError(
            "drf-spectacular is required to generate the schema; "
            "pass --schema <file> to use a saved document instead") from exc
    return SchemaGenerator().get_schema(public=True)


class Command(BaseCommand):
    help = ("Generate a standalone MCP admin server (stdio or Streamable HTTP) "
            "from the project's OpenAPI schema")

    def add_arguments(self, parser):
        parser.add_argument("--api-host", required=True,
                            help="Deployed API origin, e.g. https://admin.example.com")
        parser.add_argument("--transport", choices=["stdio", "http"], default="stdio",
                            help="Server transport mode (default: stdio)")
        parser.add_argument("--out", default="./mcp_admin_server.py",
                            help="Output path for the generated server")
        parser.add_argument("--schema", default=None,
                            help="OpenAPI JSON file (default: generate from URLconf)")
        parser.add_argument("--server-name", default="admineverywhere-mcp",
                            help="serverInfo name advertised over MCP")
        parser.add_argument("--token-env", default="ADMINEVERYWHERE_API_TOKEN",
                            help="Env var for stdio mode API token")
        parser.add_argument("--path-prefix", default="/api/",
                            help="API path prefix that scopes admin resources")
        parser.add_argument("--allow-tools", default=None,
                            help="Optional comma-separated tool name allowlist (http mode)")
        parser.add_argument("--attribution-header", default="X-Acted-By",
                            help="Header carrying the signed-in staff username (http mode)")

    def handle(self, *args, **options):
        api_host_arg = options["api_host"]
        transport = options["transport"]
        out_path = Path(options["out"])
        server_name = options["server_name"]
        token_env = options["token_env"]
        path_prefix = options["path_prefix"]
        allow_tools_raw = options["allow_tools"]
        attribution_header = options["attribution_header"]

        if options["schema"]:
            schema_file = Path(options["schema"])
            if not schema_file.is_file():
                raise CommandError(f"schema file not found: {schema_file}")
            schema = json.loads(schema_file.read_text())
        else:
            schema = _generate_schema()

        try:
            api_host = normalize_api_host(api_host_arg)
        except ValueError as exc:
            raise CommandError(str(exc)) from exc

        if transport == "http":
            allow_list = (
                [t.strip() for t in allow_tools_raw.split(",") if t.strip()]
                if allow_tools_raw else None
            )
            tools = schema_resources.build_tools_from_openapi(
                schema, prefix=path_prefix, allowlist=set(allow_list) if allow_list else None,
            )
            if not tools:
                raise CommandError(
                    f"no tools generated under {path_prefix} — check --path-prefix, --allow-tools, or the schema"
                )
            out_path.write_text(mcp_gen.render_http_server(
                tools=tools,
                api_host=api_host,
                server_name=server_name,
                version=_plugin_version(),
                allowed_tool_names=allow_list,
                attribution_header=attribution_header,
            ))
            self.stdout.write(self.style.SUCCESS(
                f"HTTP MCP server written: {out_path} ({len(tools)} tools) -> {api_host}"
            ))
            return

        resources = schema_resources.derive_resources(
            schema.get("paths", {}), prefix=path_prefix)
        if not resources:
            raise CommandError(
                f"no resources found under {path_prefix} — check "
                "--path-prefix or the schema")
        tools = schema_resources.build_tools(resources)
        out_path.write_text(mcp_gen.render_server(
            tools, resources, api_host, server_name,
            token_env, _plugin_version()))
        self.stdout.write(self.style.SUCCESS(
            f"MCP server written: {out_path} "
            f"({len(resources)} resources, {len(tools)} tools) -> {api_host}"))
        self.stdout.write(
            f"  run: {token_env}=<token> python3 {out_path}")
