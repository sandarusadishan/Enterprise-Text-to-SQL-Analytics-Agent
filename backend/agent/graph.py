"""
Graph export module for OmniQuery Multi-Agent Workflow.
Provides backward-compatible export of compiled agent_app and node references.
"""
from .workflow import agent_app, workflow, route_after_execution
from .state import AgentState
from .nodes import (
    sql_specialist_agent_node as generate_sql_node,
    execute_sql_node,
    sql_fix_node as fix_sql_node,
    business_analyst_agent_node as generate_analytics_node,
    visualization_agent_node,
    combiner_node
)

# Alias for backward compatibility
decide_next_step = route_after_execution

__all__ = [
    "agent_app",
    "workflow",
    "AgentState",
    "generate_sql_node",
    "execute_sql_node",
    "fix_sql_node",
    "generate_analytics_node",
    "visualization_agent_node",
    "combiner_node",
    "decide_next_step"
]
