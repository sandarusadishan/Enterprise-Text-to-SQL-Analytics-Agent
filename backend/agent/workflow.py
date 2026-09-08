from langgraph.graph import StateGraph, END
from .state import AgentState
from .nodes import (
    sql_specialist_agent_node,
    execute_sql_node,
    sql_fix_node,
    business_analyst_agent_node,
    visualization_agent_node,
    combiner_node
)

def route_after_execution(state: AgentState):
    """
    Evaluates execution result:
    - If execution failed and retry limit not reached: routes to sql_fix_agent for self-correction.
    - If execution failed and retry limit reached: routes to combiner_node to package error message.
    - If execution succeeded: parallel fan-out simultaneously to business_analyst_agent and visualization_agent.
    """
    if state.get("sql_error") or state.get("error_message"):
        if state.get("retry_count", 0) >= 3:
            print("⛔ Max retries reached. Routing to Combiner.")
            return ["combiner_node"]
        return ["sql_fix_agent"]
    return ["business_analyst_agent", "visualization_agent"]

# Instantiate Multi-Agent StateGraph
workflow = StateGraph(AgentState)

# 1. Register Multi-Agent Specialist Nodes
workflow.add_node("sql_specialist_agent", sql_specialist_agent_node)
workflow.add_node("execute_sql", execute_sql_node)
workflow.add_node("sql_fix_agent", sql_fix_node)
workflow.add_node("business_analyst_agent", business_analyst_agent_node)
workflow.add_node("visualization_agent", visualization_agent_node)
workflow.add_node("combiner_node", combiner_node)

# 2. Set Entry Point
workflow.set_entry_point("sql_specialist_agent")

# 3. Transitions
workflow.add_edge("sql_specialist_agent", "execute_sql")

# Conditional Edge from execute_sql: Self-Healing Loop OR Parallel Fan-Out
workflow.add_conditional_edges(
    "execute_sql",
    route_after_execution,
    ["sql_fix_agent", "business_analyst_agent", "visualization_agent", "combiner_node"]
)

# Self-Correction loop back to DB Execution
workflow.add_edge("sql_fix_agent", "execute_sql")

# Parallel Fan-In to Combiner Node
workflow.add_edge("business_analyst_agent", "combiner_node")
workflow.add_edge("visualization_agent", "combiner_node")

# Terminal Edge
workflow.add_edge("combiner_node", END)

# Compile Multi-Agent Workflow
agent_app = workflow.compile()
