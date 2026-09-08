from typing import TypedDict, Optional, List, Dict, Any

class AgentState(TypedDict, total=False):
    """
    Enterprise-Grade Multi-Agent Shared State for OmniQuery.
    Maintains context, artifacts, and outputs across specialized agents.
    """
    # Core inputs & session context
    question: str
    session_id: Optional[str]
    history: Optional[str]
    pii_replacements: Optional[Dict[str, str]]
    
    # SQL Specialist Agent artifacts
    sql_query: Optional[str]
    column_names: Optional[List[str]]
    query_result: Optional[List[Any]]
    sql_error: Optional[str]
    error_message: Optional[str]  # Backward compatibility alias for sql_error
    retry_count: int
    
    # Business Analyst Agent artifacts
    business_insights: Optional[str]
    insights: Optional[str]  # Backward compatibility alias for business_insights
    
    # Visualization Specialist Agent artifacts
    chart_config: Optional[Dict[str, Any]]
    chart_json: Optional[Any]  # Backward compatibility alias for chart_config
    
    # Aggregated payload from Combiner Node
    final_response: Optional[Dict[str, Any]]
