"""Home Assistant MCP OAuth client and local connection settings."""
import asyncio
import json
import os
import re
import webbrowser
from contextlib import AsyncExitStack
from urllib.parse import parse_qs, urlsplit, urlunsplit

from mcp.client.auth import TokenStorage
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken


from common.paths import ENV_PATH, OAUTH_TOKEN_PATH
CALLBACK_HOST = "127.0.0.1"
CALLBACK_PORT = 8765
CALLBACK_PATH = "/oauth/callback"
DEFAULT_MCP_PATH = "/api/mcp/assist"
MAIN_MCP_PATH = "/api/mcp"
CLIENT_METADATA_PATH = "/local/apex-mcp-client.json"
ASSIST_CONTEXT_SNAPSHOT_URI = "homeassistant://assist/context-snapshot"
_SCHEMA_KEYS = {
    "type", "description", "enum", "properties", "required", "items",
    "minimum", "maximum", "minLength", "maxLength", "format",
}


def load_config():
    value = os.getenv("HA_MCP_URL")
    if value:
        return _default_mcp_endpoint(value)
    if not os.path.exists(ENV_PATH):
        return ""
    with open(ENV_PATH, encoding="utf-8") as file:
        for line in file:
            if line.startswith("HA_MCP_URL="):
                return _default_mcp_endpoint(
                    line.split("=", 1)[1].strip().strip("\"'"))
    return ""


def _default_mcp_endpoint(url):
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return url
    if parsed.path in ("", "/"):
        path = DEFAULT_MCP_PATH
    elif parsed.path.rstrip("/") == MAIN_MCP_PATH:
        path = DEFAULT_MCP_PATH
    else:
        return url
    return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, ""))
    return url


def _client_metadata_endpoint(url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError(
            "Home Assistant OAuth에는 HTTPS 주소와 공개 CIMD 파일이 필요합니다.")
    return urlunsplit((
        parsed.scheme, parsed.netloc, CLIENT_METADATA_PATH, "", ""))


def _format_exception(error):
    nested = getattr(error, "exceptions", None)
    if nested:
        return "; ".join(_format_exception(item) for item in nested)
    return f"{type(error).__name__}: {error}"


def save_config(url):
    url = url.strip()
    if url:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("MCP URL은 http:// 또는 https:// 주소여야 합니다.")
        if any(char.isspace() for char in url):
            raise ValueError("MCP URL에 공백을 사용할 수 없습니다.")
        url = _default_mcp_endpoint(url)

    _set_env_value("HA_MCP_URL", url)
    return url


def _set_env_value(name, value):
    """.env 의 NAME=value 줄을 갱신한다. value 가 비어 있고 remove_if_empty 면 줄을 삭제."""
    existing = []
    if os.path.exists(ENV_PATH):
        with open(ENV_PATH, encoding="utf-8") as file:
            existing = file.readlines()
    output = []
    written = False
    for line in existing:
        key, separator, _ = line.partition("=")
        if separator and key.strip() == name:
            if not written and value:
                output.append(f"{name}={value}\n")
                written = True
        else:
            output.append(line)
    if not written and (value or name == "HA_MCP_URL"):
        if output and not output[-1].endswith(("\n", "\r")):
            output[-1] += "\n"
        output.append(f"{name}={value}\n")

    temporary_path = ENV_PATH + ".tmp"
    try:
        with open(temporary_path, "w", encoding="utf-8") as file:
            file.writelines(output)
        os.replace(temporary_path, ENV_PATH)
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)


def load_token():
    """장기 액세스 토큰 (환경변수 > .env). 없으면 빈 문자열 = OAuth 사용."""
    value = os.getenv("HA_MCP_TOKEN")
    if value:
        return value.strip()
    if not os.path.exists(ENV_PATH):
        return ""
    with open(ENV_PATH, encoding="utf-8") as file:
        for line in file:
            if line.startswith("HA_MCP_TOKEN="):
                return line.split("=", 1)[1].strip().strip("\"'")
    return ""


def save_token(token):
    token = token.strip()
    if any(char.isspace() for char in token):
        raise ValueError("토큰에 공백을 사용할 수 없습니다.")
    _set_env_value("HA_MCP_TOKEN", token)
    return token


def clear_oauth_credentials():
    """OAuth 토큰 파일과 저장된 장기 액세스 토큰을 모두 삭제한다."""
    OAuthTokenStorage().clear()
    if os.path.exists(ENV_PATH):
        _set_env_value("HA_MCP_TOKEN", "")


def _gemini_schema(schema, require_object=False):
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}
    result = {
        key: value for key, value in schema.items()
        if key in _SCHEMA_KEYS and key not in ("properties", "items")
    }
    if isinstance(schema.get("properties"), dict):
        result["properties"] = {
            key: _gemini_schema(value)
            for key, value in schema["properties"].items()
            if isinstance(key, str)
        }
    if isinstance(schema.get("items"), dict):
        result["items"] = _gemini_schema(schema["items"])
    if require_object and result.get("type") != "object":
        return {"type": "object", "properties": {}}
    return result


class OAuthTokenStorage(TokenStorage):
    def __init__(self, path=OAUTH_TOKEN_PATH):
        self.path = path
        self._lock = asyncio.Lock()

    def _read(self):
        if not os.path.exists(self.path):
            return {}
        with open(self.path, encoding="utf-8") as file:
            data = json.load(file)
        if not isinstance(data, dict):
            raise ValueError("OAuth token file must contain a JSON object.")
        return data

    def _write(self, data):
        temporary_path = self.path + ".tmp"
        try:
            with open(temporary_path, "w", encoding="utf-8") as file:
                json.dump(data, file, ensure_ascii=False, indent=2)
            os.replace(temporary_path, self.path)
        finally:
            if os.path.exists(temporary_path):
                os.remove(temporary_path)

    async def get_tokens(self) -> OAuthToken | None:
        async with self._lock:
            value = self._read().get("tokens")
            return OAuthToken.model_validate(value) if value else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        async with self._lock:
            data = self._read()
            data["tokens"] = tokens.model_dump(mode="json")
            self._write(data)

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        async with self._lock:
            value = self._read().get("client_info")
            return OAuthClientInformationFull.model_validate(value) if value else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        async with self._lock:
            data = self._read()
            data["client_info"] = client_info.model_dump(mode="json")
            self._write(data)

    def clear(self):
        for path in (self.path, self.path + ".tmp"):
            if os.path.exists(path):
                os.remove(path)


class OAuthLoopback:
    def __init__(self, on_status):
        self.redirect_uri = (
            f"http://{CALLBACK_HOST}:{CALLBACK_PORT}{CALLBACK_PATH}")
        self.on_status = on_status
        self.server = None
        self.callback_future = None

    async def start(self):
        try:
            self.server = await asyncio.start_server(
                self._handle_request, CALLBACK_HOST, CALLBACK_PORT)
        except OSError as error:
            raise RuntimeError(
                f"OAuth 콜백 포트 {CALLBACK_PORT}을 열 수 없습니다: {error}") from error

    async def _handle_request(self, reader, writer):
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=10)
            parts = request_line.decode("ascii", "replace").split()
            while await asyncio.wait_for(reader.readline(), timeout=10) not in (
                    b"\r\n", b"\n", b""):
                pass
            if len(parts) < 2 or parts[0] != "GET":
                await self._respond(writer, "400 Bad Request", "Invalid request.")
                return

            request_url = urlsplit(parts[1])
            if request_url.path != CALLBACK_PATH:
                await self._respond(writer, "404 Not Found", "Not found.")
                return

            params = parse_qs(request_url.query)
            if params.get("error"):
                error = params["error"][0]
                description = params.get("error_description", [error])[0]
                if self.callback_future is not None and not self.callback_future.done():
                    self.callback_future.set_exception(
                        RuntimeError(f"Home Assistant OAuth 오류: {description}"))
                await self._respond(
                    writer, "400 Bad Request",
                    "Home Assistant authorization was not completed. You can close this tab.")
            elif params.get("code") and self.callback_future is not None:
                if not self.callback_future.done():
                    self.callback_future.set_result((
                        params["code"][0], params.get("state", [None])[0]))
                self.on_status("OAuth 로그인 완료, 연결을 설정 중입니다.")
                await self._respond(
                    writer, "200 OK",
                    "Home Assistant connected to APEX. You can close this tab.")
            else:
                if self.callback_future is not None and not self.callback_future.done():
                    query_keys = sorted(
                        set(params) & {"code", "state", "error", "error_description"})
                    detail = "OAuth callback did not include an authorization code"
                    if query_keys:
                        detail += f" (query parameters: {', '.join(query_keys)})"
                    else:
                        detail += " (no recognized query parameters)"
                    self.callback_future.set_exception(RuntimeError(detail))
                await self._respond(
                    writer, "400 Bad Request",
                    "Missing OAuth authorization code.")
        except (UnicodeDecodeError, asyncio.TimeoutError):
            await self._respond(writer, "400 Bad Request", "Invalid callback request.")
        finally:
            writer.close()
            await writer.wait_closed()

    @staticmethod
    async def _respond(writer, status, message):
        body = (
            "<!doctype html><meta charset=utf-8>"
            "<title>APEX Home Assistant</title>"
            f"<p>{message}</p>"
        ).encode("utf-8")
        writer.write(
            f"HTTP/1.1 {status}\r\n"
            "Content-Type: text/html; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n".encode("ascii") + body)
        await writer.drain()

    async def redirect_handler(self, auth_url):
        self.callback_future = asyncio.get_running_loop().create_future()
        self.on_status("브라우저에서 Home Assistant OAuth 로그인을 진행하세요.")
        if not await asyncio.to_thread(webbrowser.open, auth_url, 1, True):
            raise RuntimeError("OAuth 로그인 브라우저를 열 수 없습니다.")

    async def callback_handler(self):
        future = self.callback_future
        if future is None:
            raise RuntimeError("OAuth 콜백을 기다리는 중이 아닙니다.")
        try:
            return await asyncio.wait_for(future, timeout=300)
        finally:
            if self.callback_future is future:
                self.callback_future = None

    async def close(self):
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
            self.server = None


class HomeAssistantMCP:
    def __init__(self, url, on_status):
        self.url = _default_mcp_endpoint(url)
        self.on_status = on_status
        self._stack = None
        self.session = None
        self.oauth_callback = OAuthLoopback(on_status)
        self.token_storage = OAuthTokenStorage()
        self.tool_aliases = {}
        self.gemini_tools = []
        self.home_assistant_context = ""
        self.inventory_error = None

    async def connect(self):
        import httpx
        from mcp import ClientSession
        from mcp.client.auth import OAuthClientProvider
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared.auth import OAuthClientMetadata

        token = load_token()
        oauth = None
        if not token:
            client_metadata_url = _client_metadata_endpoint(self.url)
            await self.oauth_callback.start()
            oauth = OAuthClientProvider(
                server_url=self.url,
                client_metadata=OAuthClientMetadata(
                    client_name="APEX Home Assistant",
                    redirect_uris=[self.oauth_callback.redirect_uri],
                    grant_types=["authorization_code", "refresh_token"],
                    response_types=["code"],
                ),
                storage=self.token_storage,
                redirect_handler=self.oauth_callback.redirect_handler,
                callback_handler=self.oauth_callback.callback_handler,
                client_metadata_url=client_metadata_url,
            )
        else:
            self.on_status("장기 액세스 토큰으로 연결합니다 (OAuth 로그인 없음).")
            await self._check_token(token)
        self._stack = AsyncExitStack()
        await self._stack.__aenter__()
        try:
            http_client = httpx.AsyncClient(
                auth=oauth,
                headers=({"Authorization": f"Bearer {token}"} if token else None),
                timeout=httpx.Timeout(30.0, read=300.0),
            )
            http_client = await self._stack.enter_async_context(http_client)
            read_stream, write_stream, _ = await self._stack.enter_async_context(
                streamable_http_client(self.url, http_client=http_client))
            self.session = await self._stack.enter_async_context(
                ClientSession(read_stream, write_stream))
            await self.session.initialize()
            result = await self.session.list_tools()
            self._create_gemini_tools(result.tools)
            await self._load_initial_context()
        except Exception:
            await self.close()
            raise

    async def _check_token(self, token):
        """MCP 연결 전에 토큰을 검사한다.

        거부된 토큰으로 MCP 세션을 열면 SDK 가 초기화 중에 CancelledError 로 멈춰
        연결 루프 전체가 종료될 수 있으므로, 먼저 REST 엔드포인트로 확인한다.
        """
        import httpx

        parts = urlsplit(self.url)
        base = f"{parts.scheme}://{parts.netloc}"
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                f"{base}/api/", headers={"Authorization": f"Bearer {token}"})
        if response.status_code in (401, 403):
            raise RuntimeError(
                "장기 액세스 토큰이 거부되었습니다(만료/삭제/오타). "
                "H 패널에서 새 토큰을 입력하세요.")

    async def _load_initial_context(self):
        try:
            resources = await self.session.list_resources()
            snapshot = next(
                (resource for resource in resources.resources
                 if str(resource.uri) == ASSIST_CONTEXT_SNAPSHOT_URI),
                None,
            )
            if snapshot is None:
                self.inventory_error = (
                    "Home Assistant did not provide a context snapshot.")
                return

            result = await self.session.read_resource(snapshot.uri)
            text = [
                content.text for content in result.contents
                if isinstance(getattr(content, "text", None), str)
                and content.text
            ]
            if not text:
                self.inventory_error = (
                    "Home Assistant returned an empty context snapshot.")
                return
            self.home_assistant_context = "\n".join(text)
        except Exception as error:
            self.inventory_error = _format_exception(error)

    def _create_gemini_tools(self, tools):
        declarations = []
        aliases = set()
        for tool in tools:
            base = "ha_" + re.sub(r"[^a-zA-Z0-9_]", "_", tool.name)
            base = base[:60]
            alias = base
            suffix = 2
            while alias in aliases:
                tail = f"_{suffix}"
                alias = base[:64 - len(tail)] + tail
                suffix += 1
            aliases.add(alias)
            self.tool_aliases[alias] = tool.name
            declarations.append({
                "name": alias,
                "description": (
                    f"Home Assistant MCP tool '{tool.name}'. "
                    f"{tool.description or ''}"
                ).strip(),
                "parameters": _gemini_schema(tool.inputSchema, require_object=True),
            })
        self.gemini_tools = declarations

    async def call_tool(self, name, arguments):
        if self.session is None:
            raise RuntimeError("Home Assistant MCP is not connected.")
        result = await self.session.call_tool(name, arguments)
        if result.structuredContent is not None:
            payload = result.structuredContent
        else:
            payload = [
                getattr(item, "text", f"[{type(item).__name__}]")
                for item in result.content
            ]
        if result.isError:
            return {"error": payload}
        return {"result": payload}

    async def close(self):
        errors = []
        if self._stack is not None:
            stack, self._stack = self._stack, None
            try:
                await stack.aclose()
            except Exception as error:
                errors.append(error)
        self.session = None
        try:
            await self.oauth_callback.close()
        except Exception as error:
            errors.append(error)
        if errors:
            self.on_status(
                "MCP 연결 정리 오류: "
                + "; ".join(_format_exception(error) for error in errors))
