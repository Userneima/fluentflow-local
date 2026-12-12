"""Discovery probes must allow clients to negotiate via initialize."""

from scripts.fluentflow_mcp_server import handle_jsonrpc_message


def test_discovery_falls_back_to_initialize_and_lists_tools():
    def request(number, method, **params):
        return handle_jsonrpc_message(
            {"jsonrpc": "2.0", "id": number, "method": method, "params": params}
        )

    assert request(1, "server/discover")["error"]["code"] == -32601
    result = request(2, "initialize", protocolVersion="2025-06-18")["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert "tools" in result["capabilities"]
    assert handle_jsonrpc_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert request(3, "tools/list")["result"]["tools"]
