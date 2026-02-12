"""
Módulo del Agente LangGraph para NL to SQL
Implementa un agente básico con herramientas estructuradas usando LangGraph
"""

import os
import time
import json
import hashlib
import threading
from typing import TypedDict, Optional, List, Dict, Any, Annotated, Sequence
from langchain_core.tools import tool
from langchain_core.messages import BaseMessage, HumanMessage, AIMessage, ToolMessage
from langchain_google_vertexai import ChatVertexAI
from langgraph.graph import StateGraph, END
from langgraph.prebuilt import ToolNode
from langgraph.graph.message import add_messages

from app.db import get_table_schema, get_dimensions_info, execute_query
from app.llm import nl_to_sql, recommend_chart_type
from app.prompts import get_prompt
from app.logger import log_info, log_error, log_warning
from app.langfuse_integration import (
    trace_conversation,
    get_langfuse_callback_handler,
    is_langfuse_enabled,
    flush_langfuse,
)


# ============================================================================
# Estado del Agente
# ============================================================================


class AgentState(TypedDict):
    """Estado del agente durante la ejecución"""

    messages: Annotated[Sequence[BaseMessage], add_messages]
    question: str
    conversation_history: Optional[List[Dict]]
    schema: Optional[str]
    table_full_id: Optional[str]
    dimensions_info: Optional[Dict]
    sql: Optional[str]
    query_result: Optional[Dict]
    chart_recommendation: Optional[Dict]
    error: Optional[str]
    steps: List[Dict]
    request_id: str


# ============================================================================
# Herramientas del Agente
# ============================================================================


@tool
def get_schema_tool() -> str:
    """
    Obtiene el schema de la tabla principal de BigQuery.
    Esta herramienta debe ser llamada primero para obtener la estructura de la tabla.

    Returns:
        JSON string con 'schema' (texto del schema) y 'table_id' (ID completo de la tabla)
    """
    import json

    try:
        log_info("🔧 [Tool] Getting schema from BigQuery...")
        schema_text, table_id = get_table_schema(use_cache=True)
        log_info(f"✅ [Tool] Schema obtained: {table_id}")
        result = {"schema": schema_text, "table_id": table_id, "success": True}
        return json.dumps(result)
    except Exception as e:
        log_error(f"❌ [Tool] Error getting schema", e)
        result = {"schema": None, "table_id": None, "success": False, "error": str(e)}
        return json.dumps(result)


@tool
def get_dimensions_tool() -> str:
    """
    Obtiene información de las tablas de dimensiones disponibles.
    Estas tablas contienen información descriptiva (nombres, descripciones) que se pueden usar en JOINs.

    Returns:
        JSON string con información de dimensiones o None si no hay disponibles
    """
    import json

    try:
        log_info("🔧 [Tool] Getting dimension information...")
        dimensions_info = get_dimensions_info(use_cache=True, force_refresh=False)

        if dimensions_info.get("dimensions") and len(dimensions_info["dimensions"]) > 0:
            dim_names = list(dimensions_info["dimensions"].keys())
            log_info(
                f"✅ [Tool] {len(dim_names)} dimension tables available: {', '.join(dim_names)}"
            )
            result = {
                "dimensions": dimensions_info,
                "success": True,
                "count": len(dimensions_info["dimensions"]),
            }
        else:
            log_info("ℹ️  [Tool] No dimension tables available")
            result = {"dimensions": None, "success": True, "count": 0}
        return json.dumps(result)
    except Exception as e:
        log_warning(f"⚠️  [Tool] Error getting dimensions: {e}")
        result = {"dimensions": None, "success": False, "error": str(e)}
        return json.dumps(result)


@tool
def generate_sql_tool(
    question: str,
    schema: str,
    table_id: str,
    dimensions_info: Optional[str] = None,
    conversation_history: Optional[str] = None,
) -> str:
    """
    Genera SQL desde una pregunta en lenguaje natural usando Gemini.

    Args:
        question: Pregunta del usuario en lenguaje natural
        schema: Schema de la tabla principal (obtenido con get_schema_tool, como JSON string)
        table_id: ID completo de la tabla (project.dataset.table)
        dimensions_info: Información de tablas de dimensiones (opcional, como JSON string)
        conversation_history: Historial de conversación anterior (opcional, como JSON string)

    Returns:
        JSON string con 'sql' generado y metadata
    """
    import json

    try:
        log_info(f"🔧 [Tool] Generating SQL for: {question[:50]}...")

        # Parsear inputs JSON
        schema_data = json.loads(schema) if isinstance(schema, str) else schema
        schema_text = (
            schema_data.get("schema") if isinstance(schema_data, dict) else schema
        )

        dim_info = None
        if dimensions_info:
            dim_data = (
                json.loads(dimensions_info)
                if isinstance(dimensions_info, str)
                else dimensions_info
            )
            dim_info = (
                dim_data.get("dimensions") if isinstance(dim_data, dict) else dim_data
            )

        conv_history = None
        if conversation_history:
            conv_history = (
                json.loads(conversation_history)
                if isinstance(conversation_history, str)
                else conversation_history
            )

        # Extraer project_id, dataset, table del table_id
        parts = table_id.split(".")
        if len(parts) != 3:
            raise ValueError(
                f"table_id debe tener formato project.dataset.table, recibido: {table_id}"
            )

        project_id, dataset, table = parts

        # Construir prompt
        prompt = get_prompt(
            question=question,
            schema=schema_text,
            project_id=project_id,
            dataset=dataset,
            table=table,
            dimensions_info=dim_info,
            conversation_history=conv_history,
        )

        # Generar SQL
        llm_result = nl_to_sql(prompt)
        sql = llm_result["sql"]

        log_info(f"✅ [Tool] SQL generated: {sql[:100]}...")

        result = {
            "sql": sql,
            "success": True,
            "duration_ms": llm_result.get("duration_ms"),
            "tokens_used": llm_result.get("tokens_used"),
            "usage": llm_result.get("usage"),
            "cost_estimate": llm_result.get("cost_estimate"),
            "model_used": llm_result.get("model_used"),
            "prompt": prompt,
            "raw_response": llm_result.get("raw_response"),
            "retry_count": llm_result.get("retry_count", 0),
        }
        return json.dumps(result)
    except Exception as e:
        log_error(f"❌ [Tool] Error generating SQL", e)
        result = {"sql": None, "success": False, "error": str(e)}
        return json.dumps(result)


@tool
def execute_query_tool(sql: str, max_rows: int = 100) -> str:
    """
    Ejecuta una consulta SQL en BigQuery.

    Args:
        sql: Consulta SQL a ejecutar (puede venir como JSON string con campo "sql" o directamente)
        max_rows: Número máximo de filas a retornar (default: 100)

    Returns:
        JSON string con resultados de la consulta (columns, rows, total_rows, etc.)
    """
    import json

    try:
        log_info(f"🔧 [Tool] Executing SQL in BigQuery...")

        # Parsear SQL si viene como JSON
        sql_query = sql
        if isinstance(sql, str) and sql.strip().startswith("{"):
            try:
                sql_data = json.loads(sql)
                sql_query = sql_data.get("sql", sql)
            except:
                pass

        log_info(f"SQL: {sql_query[:200]}...")

        result = execute_query(sql_query, max_rows=max_rows)

        log_info(f"✅ [Tool] Query executed: {result['total_rows']} rows returned")

        output = {
            "success": True,
            "columns": result.get("columns", []),
            "rows": result.get("rows", []),
            "total_rows": result.get("total_rows", 0),
            "bytes_processed": result.get("bytes_processed"),
        }
        return json.dumps(output)
    except Exception as e:
        log_error(f"❌ [Tool] Error executing query", e)
        output = {
            "success": False,
            "error": str(e),
            "columns": [],
            "rows": [],
            "total_rows": 0,
        }
        return json.dumps(output)


@tool
def recommend_chart_tool(
    question: str, columns: str, rows: str, max_rows_sample: int = 20
) -> str:
    """
    Analiza los resultados de una consulta y recomienda el tipo de gráfico más apropiado.

    Args:
        question: Pregunta original del usuario
        columns: Lista de nombres de columnas (como JSON string)
        rows: Lista de filas de datos (como JSON string)
        max_rows_sample: Número máximo de filas a analizar (default: 20)

    Returns:
        JSON string con 'chart_type' y 'chart_config' o None si no se recomienda gráfico
    """
    import json

    try:
        # Parsear inputs JSON
        cols = json.loads(columns) if isinstance(columns, str) else columns
        rws = json.loads(rows) if isinstance(rows, str) else rows

        if not cols or not rws or len(rws) == 0:
            result = {"success": True, "chart_type": None, "chart_config": None}
            return json.dumps(result)

        log_info(f"🔧 [Tool] Analyzing data for chart recommendation...")

        recommendation = recommend_chart_type(
            question=question, columns=cols, rows=rws, max_rows_sample=max_rows_sample
        )

        chart_type = recommendation.get("chart_type")
        if chart_type:
            log_info(f"✅ [Tool] Chart recommended: {chart_type}")
        else:
            log_info("ℹ️  [Tool] Visualization not recommended for this data")

        result = {
            "success": True,
            "chart_type": chart_type,
            "chart_config": recommendation.get("chart_config"),
            "duration_ms": recommendation.get("duration_ms"),
            "tokens_used": recommendation.get("tokens_used"),
            "usage": recommendation.get("usage"),
            "cost_estimate": recommendation.get("cost_estimate"),
            "model_used": recommendation.get("model_used"),
            "raw_response": recommendation.get("raw_response"),
            "analysis_prompt": recommendation.get("analysis_prompt"),
        }
        return json.dumps(result)
    except Exception as e:
        log_warning(f"⚠️  [Tool] Error recommending chart: {e}")
        result = {
            "success": False,
            "chart_type": None,
            "chart_config": None,
            "error": str(e),
        }
        return json.dumps(result)


# Lista de todas las herramientas disponibles
TOOLS = [
    get_schema_tool,
    get_dimensions_tool,
    generate_sql_tool,
    execute_query_tool,
    recommend_chart_tool,
]


def _safe_preview(value: Any, limit: int = 4000) -> Any:
    """Recorta strings grandes para evitar traces gigantes."""
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + f"... [truncated {len(value) - limit} chars]"
    return value


def _aggregate_usage(
    current: Dict[str, int], usage: Optional[Dict[str, Any]]
) -> Dict[str, int]:
    if not usage:
        return current
    return {
        "input": current.get("input", 0) + int(usage.get("input", 0) or 0),
        "output": current.get("output", 0) + int(usage.get("output", 0) or 0),
        "total": current.get("total", 0) + int(usage.get("total", 0) or 0),
    }


def _aggregate_cost(
    current: Dict[str, float], cost: Optional[Dict[str, Any]]
) -> Dict[str, float]:
    if not cost:
        return current
    return {
        "input_usd": current.get("input_usd", 0.0)
        + float(cost.get("input_usd", cost.get("input", 0.0)) or 0.0),
        "output_usd": current.get("output_usd", 0.0)
        + float(cost.get("output_usd", cost.get("output", 0.0)) or 0.0),
        "total_usd": current.get("total_usd", 0.0)
        + float(cost.get("total_usd", cost.get("total", 0.0)) or 0.0),
    }


# ============================================================================
# Caché de resultados de preguntas
# ============================================================================

_QUERY_CACHE: Dict[str, Dict[str, Any]] = {}
_QUERY_CACHE_LOCK = threading.Lock()
_MAX_QUERY_CACHE_SIZE = int(os.getenv("QUERY_CACHE_MAX_SIZE", "100"))
_QUERY_CACHE_TTL_SECONDS = int(os.getenv("QUERY_CACHE_TTL_SECONDS", "600"))
_QUERY_CACHE_INFINITE_TTL = _QUERY_CACHE_TTL_SECONDS <= 0
_QUERY_CACHE_HITS = 0
_QUERY_CACHE_MISSES = 0


def _make_cache_key(question: str, conversation_history: Optional[List[Dict]]) -> str:
    """
    Construye una clave de caché estable para una pregunta + contexto.
    Incluye el identificador de la tabla para evitar mezclar entornos.
    """
    base = {
        "project_id": os.getenv("PROJECT_ID"),
        "dataset": os.getenv("BQ_DATASET"),
        "table": os.getenv("BQ_TABLE"),
        "question": question,
        "conversation_history": conversation_history or [],
    }
    serialized = json.dumps(base, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _get_from_query_cache(cache_key: str) -> Optional[Dict[str, Any]]:
    """Obtiene un resultado del caché si no ha expirado."""
    global _QUERY_CACHE_HITS, _QUERY_CACHE_MISSES
    now = time.time()
    with _QUERY_CACHE_LOCK:
        entry = _QUERY_CACHE.get(cache_key)
        if not entry:
            _QUERY_CACHE_MISSES += 1
            return None
        if (not _QUERY_CACHE_INFINITE_TTL) and entry["expires_at"] <= now:
            # Expirado, eliminar y tratar como miss
            del _QUERY_CACHE[cache_key]
            _QUERY_CACHE_MISSES += 1
            return None
        _QUERY_CACHE_HITS += 1
        return entry["result"]


def _save_to_query_cache(cache_key: str, result: Dict[str, Any]) -> None:
    """Guarda un resultado en caché respetando tamaño máximo y TTL."""
    if _QUERY_CACHE_INFINITE_TTL:
        expires_at = float("inf")
    else:
        expires_at = time.time() + _QUERY_CACHE_TTL_SECONDS
    entry = {"expires_at": expires_at, "result": result}
    with _QUERY_CACHE_LOCK:
        if len(_QUERY_CACHE) >= _MAX_QUERY_CACHE_SIZE:
            # Eliminar la entrada más antigua (FIFO)
            oldest_key = next(iter(_QUERY_CACHE))
            del _QUERY_CACHE[oldest_key]
            log_info("🧹 Query cache full, removed oldest entry")
        _QUERY_CACHE[cache_key] = entry


def clear_query_cache() -> int:
    """Limpia el caché de resultados de preguntas y retorna cuántas entradas se borraron."""
    global _QUERY_CACHE_HITS, _QUERY_CACHE_MISSES
    with _QUERY_CACHE_LOCK:
        size = len(_QUERY_CACHE)
        _QUERY_CACHE.clear()
        _QUERY_CACHE_HITS = 0
        _QUERY_CACHE_MISSES = 0
    log_info(f"🧹 Query cache cleared ({size} entries)")
    return size


def get_query_cache_stats() -> Dict[str, Any]:
    """Devuelve estadísticas básicas del caché de preguntas."""
    with _QUERY_CACHE_LOCK:
        return {
            "query_cache_size": len(_QUERY_CACHE),
            "query_cache_max": _MAX_QUERY_CACHE_SIZE,
            "query_cache_ttl_seconds": _QUERY_CACHE_TTL_SECONDS,
            "query_cache_hits": _QUERY_CACHE_HITS,
            "query_cache_misses": _QUERY_CACHE_MISSES,
        }


# ============================================================================
# Nodos del Grafo
# ============================================================================


def start_node(state: AgentState) -> AgentState:
    """Nodo inicial: prepara el estado del agente"""
    request_id = state.get("request_id", "unknown")
    log_info(f"[{request_id}] 🚀 Starting LangGraph agent")

    # Inicializar mensajes si no existen
    if "messages" not in state or not state["messages"]:
        state["messages"] = [HumanMessage(content=state["question"])]

    # Inicializar steps si no existe
    if "steps" not in state:
        state["steps"] = []

    return state


def agent_node(state: AgentState, model: ChatVertexAI) -> AgentState:
    """
    Nodo principal del agente: el LLM decide qué herramienta usar
    """
    request_id = state.get("request_id", "unknown")
    log_info(f"[{request_id}] 🤖 Agent deciding next action...")

    messages = state.get("messages", [])

    # Llamar al modelo con las herramientas disponibles
    response = model.invoke(messages)

    # Agregar respuesta del agente al estado
    state["messages"] = list(messages) + [response]

    return state


def should_continue(state: AgentState) -> str:
    """
    Función de enrutamiento: decide si continuar con herramientas o finalizar
    """
    request_id = state.get("request_id", "unknown")
    messages = state.get("messages", [])
    last_message = messages[-1] if messages else None

    # Si el último mensaje tiene tool_calls, ejecutar herramientas
    if hasattr(last_message, "tool_calls") and last_message.tool_calls:
        log_info(
            f"[{request_id}] 🔧 Agent decided to use tools: {[tc['name'] for tc in last_message.tool_calls]}"
        )
        return "tools"

    # Si no hay tool_calls, finalizar
    log_info(f"[{request_id}] ✅ Agent completed without more tools")
    return "end"


def finalize_node(state: AgentState) -> AgentState:
    """
    Nodo final: prepara la respuesta final del agente
    """
    request_id = state.get("request_id", "unknown")
    log_info(f"[{request_id}] 📦 Finalizing agent response...")

    messages = state.get("messages", [])

    # Extraer información del estado y mensajes
    # Buscar resultados de herramientas en los mensajes
    for msg in reversed(messages):
        if isinstance(msg, ToolMessage):
            # Los resultados de herramientas están en ToolMessage
            # Extraer información relevante según la herramienta usada
            pass

    # El estado ya tiene toda la información necesaria
    return state


# ============================================================================
# Construcción del Grafo
# ============================================================================


def create_agent_graph() -> StateGraph:
    """
    Crea y retorna el grafo del agente LangGraph
    """
    # Inicializar el modelo LLM con Vertex AI Gemini
    project_id = os.getenv("PROJECT_ID")
    location = os.getenv("VERTEX_LOCATION", "us-central1")
    model_name = os.getenv("GEMINI_MODEL", "gemini-2.0-flash-exp")

    model = ChatVertexAI(
        model_name=model_name,
        project=project_id,
        location=location,
        temperature=0,
        max_tokens=1024,
    )

    # Bindear herramientas al modelo
    model_with_tools = model.bind_tools(TOOLS)

    # Crear grafo
    workflow = StateGraph(AgentState)

    # Agregar nodos
    workflow.add_node("start", start_node)
    workflow.add_node("agent", lambda state: agent_node(state, model_with_tools))
    workflow.add_node("tools", ToolNode(TOOLS))
    workflow.add_node("finalize", finalize_node)

    # Definir edges
    workflow.set_entry_point("start")
    workflow.add_edge("start", "agent")
    workflow.add_conditional_edges(
        "agent", should_continue, {"tools": "tools", "end": "finalize"}
    )
    workflow.add_edge(
        "tools", "agent"
    )  # Después de ejecutar herramientas, volver al agente
    workflow.add_edge("finalize", END)

    return workflow.compile()


# ============================================================================
# Función Principal para Ejecutar el Agente
# ============================================================================


def run_agent(
    question: str,
    conversation_history: Optional[List[Dict]] = None,
    request_id: str = "unknown",
    user_id: Optional[str] = None,
    session_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Ejecuta el agente LangGraph para procesar una pregunta y generar resultados.

    Por ahora, usa un enfoque simplificado que ejecuta las herramientas en secuencia
    pero usando LangGraph como orquestador. Esto asegura compatibilidad mientras
    el agente se ajusta para tomar decisiones más inteligentes.

    Args:
        question: Pregunta del usuario en lenguaje natural
        conversation_history: Historial de conversación anterior (opcional)
        request_id: ID único del request para logging
        user_id: ID del usuario (opcional, para Langfuse)
        session_id: ID de la sesión (opcional, para Langfuse)

    Returns:
        Dict con los resultados: sql, columns, rows, total_rows, chart_type, chart_config, etc.
    """
    # Intentar servir la respuesta desde caché antes de hacer trabajo pesado
    cache_key = _make_cache_key(question, conversation_history)
    cached_result = _get_from_query_cache(cache_key)
    if cached_result is not None:
        log_info(
            f"[{request_id}] ⚡ Returning cached result for repeated question (cache hit)"
        )
        # Marcamos que viene de caché solo para logging/observabilidad
        cached_result_with_flag = dict(cached_result)
        cached_result_with_flag["from_cache"] = True
        return cached_result_with_flag

    start_time = time.time()
    log_info(f"[{request_id}] 🎯 Running LangGraph agent for: {question[:50]}...")

    # Usar trace de Langfuse para observabilidad
    with trace_conversation(question, request_id, user_id, session_id) as trace:
        try:
            # Por ahora, usar flujo secuencial pero estructurado con herramientas
            # Esto permite migración gradual a un agente más inteligente
            steps = []
            import json

            total_model_usage = {"input": 0, "output": 0, "total": 0}
            total_model_cost = {"input_usd": 0.0, "output_usd": 0.0, "total_usd": 0.0}

            trace.event(
                name="conversation_received",
                input={
                    "question": question,
                    "request_id": request_id,
                    "user_id": user_id,
                    "session_id": session_id,
                    "conversation_history": conversation_history or [],
                },
                metadata={
                    "history_messages": len(conversation_history or []),
                    "langgraph_mode": "sequential_tools",
                },
            )

            # Paso 1: Obtener schema
            step_start = time.time()
            log_info(f"[{request_id}] Step 1: Getting schema...")

            # Registrar span en Langfuse
            schema_span = trace.span("get_schema", input={"use_cache": True})
            schema_result_str = get_schema_tool.invoke({})
            schema_result = json.loads(schema_result_str)
            schema = schema_result.get("schema")
            table_full_id = schema_result.get("table_id")
            step_duration = (time.time() - step_start) * 1000
            steps.append({"name": "Get Schema", "duration_ms": step_duration})
            schema_span.end(output={"table_id": table_full_id, "success": bool(schema)})

            if not schema:
                raise Exception("No se pudo obtener el schema de la tabla")

            # Paso 2: Obtener dimensiones (opcional)
            step_start = time.time()
            log_info(f"[{request_id}] Step 2: Getting dimensions...")

            dim_span = trace.span("get_dimensions")
            dim_result_str = get_dimensions_tool.invoke({})
            dim_result = json.loads(dim_result_str)
            dimensions_info = (
                dim_result.get("dimensions") if dim_result.get("success") else None
            )
            step_duration = (time.time() - step_start) * 1000
            steps.append({"name": "Get Dimensions", "duration_ms": step_duration})
            dim_span.end(output={"has_dimensions": bool(dimensions_info)})

            # Paso 3: Generar SQL
            step_start = time.time()
            log_info(f"[{request_id}] Step 3: Generating SQL...")

            # Preparar inputs para generate_sql_tool
            schema_json = json.dumps({"schema": schema, "table_id": table_full_id})
            dim_json = (
                json.dumps({"dimensions": dimensions_info}) if dimensions_info else None
            )
            conv_json = (
                json.dumps(conversation_history) if conversation_history else None
            )

            # Registrar generación de SQL en Langfuse
            model_name = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
            sql_generation = trace.generation(
                name="generate_sql",
                model=model_name,
                input={
                    "question": question,
                    "table_id": table_full_id,
                    "has_dimensions": bool(dimensions_info),
                    "has_history": bool(conversation_history),
                },
            )

            sql_result_str = generate_sql_tool.invoke(
                {
                    "question": question,
                    "schema": schema_json,
                    "table_id": table_full_id,
                    "dimensions_info": dim_json,
                    "conversation_history": conv_json,
                }
            )
            sql_result = json.loads(sql_result_str)
            sql = sql_result.get("sql")
            sql_usage = sql_result.get("usage")
            sql_cost = sql_result.get("cost_estimate")
            step_duration = (time.time() - step_start) * 1000
            steps.append({"name": "Generate SQL", "duration_ms": step_duration})

            # Registrar output de generación
            sql_generation.end(
                output={
                    "success": bool(sql),
                    "sql": sql,
                    "raw_model_response": _safe_preview(
                        sql_result.get("raw_response"), limit=5000
                    ),
                },
                usage=sql_usage,
                cost=sql_cost,
                metadata={
                    "duration_ms": sql_result.get("duration_ms"),
                    "retry_count": sql_result.get("retry_count", 0),
                    "tokens_used": sql_result.get("tokens_used"),
                    "prompt": _safe_preview(sql_result.get("prompt"), limit=15000),
                },
            )

            total_model_usage = _aggregate_usage(total_model_usage, sql_usage)
            total_model_cost = _aggregate_cost(total_model_cost, sql_cost)

            if not sql:
                raise Exception(
                    f"Error generando SQL: {sql_result.get('error', 'Unknown error')}"
                )

            # Paso 4: Ejecutar query
            step_start = time.time()
            log_info(f"[{request_id}] Step 4: Executing query...")

            query_span = trace.span("execute_query", input={"sql": sql[:500]})
            query_result_str = execute_query_tool.invoke({"sql": sql})
            query_result = json.loads(query_result_str)
            step_duration = (time.time() - step_start) * 1000
            steps.append({"name": "Execute Query", "duration_ms": step_duration})
            query_span.end(
                output={
                    "success": query_result.get("success"),
                    "total_rows": query_result.get("total_rows", 0),
                    "bytes_processed": query_result.get("bytes_processed"),
                }
            )

            trace.event(
                name="query_result_generated",
                input={"sql": sql},
                output={
                    "columns": query_result.get("columns", []),
                    "rows": query_result.get("rows", []),
                    "total_rows": query_result.get("total_rows", 0),
                    "bytes_processed": query_result.get("bytes_processed"),
                },
            )

            if not query_result.get("success"):
                raise Exception(
                    f"Error ejecutando query: {query_result.get('error', 'Unknown error')}"
                )

            # Paso 5: Recomendar chart (opcional, solo si hay resultados)
            chart_recommendation = None
            if (
                query_result.get("total_rows", 0) > 0
                and query_result.get("total_rows", 0) <= 100
            ):
                step_start = time.time()
                log_info(f"[{request_id}] Step 5: Recommending chart...")

                chart_generation = trace.generation(
                    name="recommend_chart",
                    model=model_name,
                    input={
                        "question": question,
                        "columns": query_result.get("columns", []),
                        "row_count": len(query_result.get("rows", [])),
                    },
                )

                chart_result_str = recommend_chart_tool.invoke(
                    {
                        "question": question,
                        "columns": json.dumps(query_result.get("columns", [])),
                        "rows": json.dumps(query_result.get("rows", [])),
                    }
                )
                chart_result = json.loads(chart_result_str)
                chart_recommendation = (
                    chart_result if chart_result.get("success") else None
                )
                chart_usage = chart_result.get("usage")
                chart_cost = chart_result.get("cost_estimate")
                step_duration = (time.time() - step_start) * 1000
                steps.append({"name": "Recommend Chart", "duration_ms": step_duration})

                chart_generation.end(
                    output={
                        "chart_type": chart_result.get("chart_type"),
                        "success": chart_result.get("success"),
                        "raw_model_response": _safe_preview(
                            chart_result.get("raw_response"), limit=5000
                        ),
                    },
                    usage=chart_usage,
                    cost=chart_cost,
                    metadata={
                        "duration_ms": chart_result.get("duration_ms"),
                        "tokens_used": chart_result.get("tokens_used"),
                        "analysis_prompt": _safe_preview(
                            chart_result.get("analysis_prompt"), limit=15000
                        ),
                    },
                )

                total_model_usage = _aggregate_usage(total_model_usage, chart_usage)
                total_model_cost = _aggregate_cost(total_model_cost, chart_cost)

            # Preparar respuesta final
            total_time_ms = (time.time() - start_time) * 1000

            result = {
                "sql": sql,
                "columns": query_result.get("columns", []),
                "rows": query_result.get("rows", []),
                "total_rows": query_result.get("total_rows", 0),
                "chart_type": chart_recommendation.get("chart_type")
                if chart_recommendation
                else None,
                "chart_config": chart_recommendation.get("chart_config")
                if chart_recommendation
                else None,
                "duration_ms": total_time_ms,
                "steps": steps,
                "usage": total_model_usage,
                "cost_estimate": {
                    "currency": "USD",
                    "input_usd": round(total_model_cost["input_usd"], 10),
                    "output_usd": round(total_model_cost["output_usd"], 10),
                    "total_usd": round(total_model_cost["total_usd"], 10),
                },
            }

            # Guardar resultado en caché para futuras repeticiones de la misma pregunta/contexto
            _save_to_query_cache(cache_key, result)

            trace.update(
                output={
                    "question": question,
                    "sql": sql,
                    "query_result": {
                        "columns": query_result.get("columns", []),
                        "rows": query_result.get("rows", []),
                        "total_rows": query_result.get("total_rows", 0),
                        "bytes_processed": query_result.get("bytes_processed"),
                    },
                    "chart": {
                        "chart_type": chart_recommendation.get("chart_type")
                        if chart_recommendation
                        else None,
                        "chart_config": chart_recommendation.get("chart_config")
                        if chart_recommendation
                        else None,
                    },
                    "steps": steps,
                    "usage": result["usage"],
                    "cost_estimate": result["cost_estimate"],
                    "conversation_history": conversation_history or [],
                },
                metadata={
                    "success": True,
                    "rows_returned": query_result.get("total_rows", 0),
                    "bytes_processed": query_result.get("bytes_processed"),
                    "total_time_ms": total_time_ms,
                    "model_usage": result["usage"],
                    "model_cost_usd": result["cost_estimate"]["total_usd"],
                },
            )

            # Registrar evento de éxito
            trace.event(
                name="agent_completed",
                output={
                    "success": True,
                    "total_time_ms": total_time_ms,
                    "rows_returned": query_result.get("total_rows", 0),
                    "model_usage": result["usage"],
                    "model_cost_estimate": result["cost_estimate"],
                },
            )

            # Score de éxito
            trace.score("success", 1.0, "Query executed successfully")

            log_info(
                f"[{request_id}] ✅ Agent completed in {total_time_ms / 1000:.2f}s"
            )

            # Flush Langfuse para asegurar envío de datos
            flush_langfuse()

            return result

        except Exception as e:
            log_error(f"[{request_id}] ❌ Error running agent", e)

            # Registrar error en Langfuse
            trace.update(
                output={
                    "question": question,
                    "conversation_history": conversation_history or [],
                    "error": str(e),
                },
                metadata={
                    "success": False,
                    "error_type": type(e).__name__,
                },
            )

            trace.event(
                name="agent_error",
                output={"error": str(e)},
                metadata={"error_type": type(e).__name__},
            )
            trace.score("success", 0.0, f"Error: {str(e)}")

            # Flush antes de fallback
            flush_langfuse()

            # Fallback al flujo tradicional
            log_info(f"[{request_id}] 🔄 Using traditional flow as fallback...")
            return _fallback_traditional_flow(
                question, conversation_history, request_id
            )


def _fallback_traditional_flow(
    question: str, conversation_history: Optional[List[Dict]], request_id: str
) -> Dict[str, Any]:
    """
    Flujo tradicional como fallback si el agente falla
    """
    log_info(f"[{request_id}] 🔄 Using traditional flow as fallback...")

    # Obtener schema
    schema_text, table_full_id = get_table_schema()

    # Obtener dimensiones
    dimensions_info = None
    try:
        dimensions_info = get_dimensions_info(force_refresh=False)
        if not dimensions_info.get("dimensions"):
            dimensions_info = None
    except:
        pass

    # Construir prompt
    project_id = os.getenv("PROJECT_ID")
    dataset = os.getenv("BQ_DATASET")
    table = os.getenv("BQ_TABLE")

    prompt = get_prompt(
        question=question,
        schema=schema_text,
        project_id=project_id,
        dataset=dataset,
        table=table,
        dimensions_info=dimensions_info,
        conversation_history=conversation_history,
    )

    # Generar SQL
    llm_result = nl_to_sql(prompt)
    sql = llm_result["sql"]

    # Ejecutar query
    bq_result = execute_query(sql)

    # Recomendar chart
    chart_recommendation = None
    if bq_result["total_rows"] > 0 and bq_result["total_rows"] <= 100:
        try:
            chart_recommendation = recommend_chart_type(
                question=question, columns=bq_result["columns"], rows=bq_result["rows"]
            )
        except:
            pass

    return {
        "sql": sql,
        "columns": bq_result["columns"],
        "rows": bq_result["rows"],
        "total_rows": bq_result["total_rows"],
        "chart_type": chart_recommendation.get("chart_type")
        if chart_recommendation
        else None,
        "chart_config": chart_recommendation.get("chart_config")
        if chart_recommendation
        else None,
        "duration_ms": 0,  # Se calculará en main.py
        "steps": [],
    }
