"""Unit tests for mcp_stdio.py (JSON-RPC 2.0 MCP stdio 2-tool server)."""

from __future__ import annotations

import io
import json

from gemdelegate.mcp_stdio import PROTOCOL_VERSION, handle_jsonrpc_message, run_stdio_server
from gemdelegate.task_queue import enqueue_task, read_task_report


def test_initialize_ping_notification_and_tools_list():
    init = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init is not None
    assert init["id"] == 1
    assert init["result"]["protocolVersion"] == PROTOCOL_VERSION
    assert init["result"]["serverInfo"]["name"] == "gemdelegate"
    assert "tools" in init["result"]["capabilities"]

    assert handle_jsonrpc_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    ping = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})
    assert ping == {"jsonrpc": "2.0", "id": 2, "result": {}}

    listed = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert listed is not None
    tools = {t["name"]: t for t in listed["result"]["tools"]}
    assert set(tools.keys()) == {"get_pending_task", "report_task_done"}
    assert tools["get_pending_task"]["annotations"]["readOnlyHint"] is True
    assert tools["get_pending_task"]["annotations"]["destructiveHint"] is False
    assert tools["report_task_done"]["annotations"]["readOnlyHint"] is False
    assert tools["report_task_done"]["annotations"]["destructiveHint"] is False
    assert tools["report_task_done"]["annotations"]["idempotentHint"] is True


def test_tools_call_full_lifecycle_and_errors(tmp_path):
    rec = enqueue_task(
        "Refactor foo.py",
        repo_path=tmp_path,
        workspace_roots={"": str(tmp_path.parent)},
        ttl_s=600,
        now=5000.0,
    )

    # 1. get_pending_task succeeds once
    get_resp = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "get_pending_task", "arguments": {"task_id": rec.task_id}},
        },
        now_fn=lambda: 5005.0,
    )
    assert get_resp is not None
    assert get_resp["result"]["isError"] is False
    payload = json.loads(get_resp["result"]["content"][0]["text"])
    assert payload["task_id"] == rec.task_id
    assert payload["prompt"] == "Refactor foo.py"
    assert "gmd__report_task_done" in payload["instructions"]

    # 2. Replay get_pending_task returns tool error
    replay_resp = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {"name": "get_pending_task", "arguments": {"task_id": rec.task_id}},
        },
        now_fn=lambda: 5006.0,
    )
    assert replay_resp is not None
    assert replay_resp["result"]["isError"] is True
    assert "already claimed" in replay_resp["result"]["content"][0]["text"]

    # 3. report_task_done persists report
    rep_resp = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": {
                "name": "report_task_done",
                "arguments": {
                    "task_id": rec.task_id,
                    "outcome": "completed",
                    "summary": "Refactored cleanly",
                    "changed_files": ["foo.py"],
                    "commands_run": ["pytest"],
                },
            },
        },
        now_fn=lambda: 5010.0,
    )
    assert rep_resp is not None
    assert rep_resp["result"]["isError"] is False
    rep_payload = json.loads(rep_resp["result"]["content"][0]["text"])
    assert rep_payload["ok"] is True
    saved = read_task_report(rec.task_id)
    assert saved is not None
    assert saved.summary == "Refactored cleanly"

    # 4. Unknown tool -> isError=True
    unknown = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 13,
            "method": "tools/call",
            "params": {"name": "delete_everything", "arguments": {}},
        }
    )
    assert unknown is not None
    assert unknown["result"]["isError"] is True
    assert "unknown tool" in unknown["result"]["content"][0]["text"]

    # 5. Unknown method -> JSON-RPC -32601
    bad_method = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 14, "method": "resources/list"})
    assert bad_method is not None
    assert bad_method["error"]["code"] == -32601


def test_run_stdio_server_stdout_purity_and_parse_error():
    stdin = io.StringIO(
        "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                "{not valid json",
            ]
        )
        + "\n"
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    run_stdio_server(stdin=stdin, stdout=stdout, stderr=stderr)

    out_lines = stdout.getvalue().splitlines()
    assert len(out_lines) == 2
    first = json.loads(out_lines[0])
    second = json.loads(out_lines[1])
    assert first == {"jsonrpc": "2.0", "id": 1, "result": {}}
    assert second["error"]["code"] == -32700
    assert "parse error" in stderr.getvalue()
