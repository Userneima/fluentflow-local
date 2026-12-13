"""JSON stdin bridge for already connected clients with a stale tool list."""
import json
import sys

from fluentflow_mcp_server import TOOL_FUNCTIONS


if __name__ == "__main__":
    args = json.load(sys.stdin)
    keys = ("title", "revision", "publish", "run", "part", "step", "answer")
    result = TOOL_FUNCTIONS["topic_note"](**{k: args[k] for k in keys if k in args})
    print(json.dumps(result, ensure_ascii=False))
