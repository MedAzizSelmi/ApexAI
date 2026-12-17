from apex_core.intelligence.tools import f1, race_data
from apex_core.intelligence.tools.base import Tool, ToolError, ToolResult

TOOLS: list[Tool] = [*f1.TOOLS, *race_data.TOOLS]
TOOLS_BY_NAME = {tool.name: tool for tool in TOOLS}

__all__ = ["TOOLS", "TOOLS_BY_NAME", "Tool", "ToolError", "ToolResult"]
