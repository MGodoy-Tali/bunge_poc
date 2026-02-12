"""
Módulo para interactuar con Vertex AI Gemini
Responsable de convertir lenguaje natural a SQL
"""

import os
import re
import time
import vertexai
from vertexai.generative_models import GenerativeModel
from typing import Optional, Dict, Any
from google.api_core import exceptions as google_exceptions
from app.logger import log_info, log_error, log_warning


DEFAULT_MODEL_PRICING_USD_PER_1M_TOKENS = {
    # Valores por defecto aproximados para estimaciones. Sobrescribibles por ENV.
    "gemini-2.5-flash": {"input": 0.15, "output": 0.60},
    "gemini-2.0-flash-exp": {"input": 0.10, "output": 0.40},
}


def init_vertex_ai():
    """Inicializa Vertex AI con las credenciales del proyecto"""
    project_id = os.getenv("PROJECT_ID")
    location = os.getenv("VERTEX_LOCATION", "us-central1")

    if not project_id:
        raise ValueError("PROJECT_ID no está configurado en las variables de entorno")

    log_info(f"Initializing Vertex AI - Project: {project_id}, Location: {location}")
    vertexai.init(project=project_id, location=location)


def _detect_429_quota_type(error: Exception) -> str:
    message = str(error).lower()
    if "token" in message:
        return "tokens"
    if (
        "rate" in message
        or "request" in message
        or "requests" in message
        or "rpm" in message
    ):
        return "requests"
    return "unknown"


def _normalize_usage(tokens_used: Optional[Dict[str, Any]]) -> Optional[Dict[str, int]]:
    """Normaliza metadatos de uso de tokens a input/output/total."""
    if not tokens_used or not isinstance(tokens_used, dict):
        return None

    input_tokens = tokens_used.get("input")
    if input_tokens is None:
        input_tokens = tokens_used.get("prompt_tokens")

    output_tokens = tokens_used.get("output")
    if output_tokens is None:
        output_tokens = tokens_used.get("completion_tokens")
    if output_tokens is None:
        output_tokens = tokens_used.get("candidates_tokens")

    total_tokens = tokens_used.get("total")
    if total_tokens is None:
        total_tokens = tokens_used.get("total_tokens")

    input_tokens = int(input_tokens or 0)
    output_tokens = int(output_tokens or 0)
    total_tokens = int(total_tokens or 0)

    if total_tokens == 0:
        total_tokens = input_tokens + output_tokens

    if input_tokens == 0 and output_tokens == 0 and total_tokens == 0:
        return None

    return {
        "input": input_tokens,
        "output": output_tokens,
        "total": total_tokens,
    }


def _get_model_pricing(model_name: str) -> Dict[str, float]:
    """Retorna precios USD por 1M tokens para input/output."""
    env_input = os.getenv("GEMINI_INPUT_USD_PER_1M_TOKENS")
    env_output = os.getenv("GEMINI_OUTPUT_USD_PER_1M_TOKENS")

    if env_input is not None and env_output is not None:
        return {"input": float(env_input), "output": float(env_output)}

    if model_name in DEFAULT_MODEL_PRICING_USD_PER_1M_TOKENS:
        return DEFAULT_MODEL_PRICING_USD_PER_1M_TOKENS[model_name]

    # Fallback explícito configurable si el modelo no está en la tabla
    return {
        "input": float(os.getenv("DEFAULT_INPUT_USD_PER_1M_TOKENS", "0")),
        "output": float(os.getenv("DEFAULT_OUTPUT_USD_PER_1M_TOKENS", "0")),
    }


def estimate_model_cost(
    model_name: str, tokens_used: Optional[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """Estima costo de modelo en USD según tokens y tabla de precios."""
    usage = _normalize_usage(tokens_used)
    if not usage:
        return None

    pricing = _get_model_pricing(model_name)
    input_cost = (usage["input"] / 1_000_000) * pricing["input"]
    output_cost = (usage["output"] / 1_000_000) * pricing["output"]
    total_cost = input_cost + output_cost

    return {
        "currency": "USD",
        "input_usd": round(input_cost, 10),
        "output_usd": round(output_cost, 10),
        "total_usd": round(total_cost, 10),
        "input_usd_per_1m_tokens": pricing["input"],
        "output_usd_per_1m_tokens": pricing["output"],
    }


def nl_to_sql(
    prompt: str, model_name: Optional[str] = None, max_retries: Optional[int] = None
) -> Dict[str, Any]:
    """
    Convierte una pregunta en lenguaje natural a SQL usando Gemini

    Args:
        prompt: Prompt completo con contexto y pregunta
        model_name: Nombre del modelo (por defecto usa GEMINI_MODEL del .env)
        max_retries: Número máximo de reintentos en caso de error 429

    Returns:
        Dict con SQL generado y metadata (tiempo, tokens, etc.)

    Raises:
        Exception: Si hay error en la llamada al modelo
    """
    if model_name is None:
        model_name = os.getenv("GEMINI_MODEL", "gemini-2.0-flash-exp")
    if max_retries is None:
        max_retries = int(os.getenv("GEMINI_MAX_RETRIES", "6"))

    start_time = time.time()
    log_info(f"Generating SQL with model: {model_name}")

    # Retry logic con backoff exponencial
    retry_count = 0
    last_error = None

    max_output_tokens = int(os.getenv("GEMINI_MAX_OUTPUT_TOKENS", "512"))

    while retry_count <= max_retries:
        try:
            # ⚡ Configuración ultra-optimizada para velocidad máxima
            model = GenerativeModel(
                model_name,
                generation_config={
                    "temperature": 0,  # Determinista
                    "top_p": 0.8,  # Muy enfocado
                    "top_k": 10,  # Pocas opciones = más rápido
                    "max_output_tokens": max_output_tokens,  # SQL puede ser largo (JOINs/columnas)
                    "candidate_count": 1,  # Solo una respuesta
                },
            )

            # Generar el SQL
            if retry_count > 0:
                log_warning(f"Retry {retry_count}/{max_retries} - Calling Gemini...")
            else:
                log_info("⏳ Calling Gemini to generate SQL...")

            # Medir tiempo de llamada a la API
            api_start = time.time()
            response = model.generate_content(prompt)
            api_duration = (time.time() - api_start) * 1000
            log_info(f"⚡ Response received from Gemini in {api_duration / 1000:.2f}s")

            # Extraer solo el SQL de la respuesta
            sql = extract_sql_from_response(response.text)

            # Validar y corregir el nombre de la tabla si es necesario
            sql = validate_and_fix_table_name(sql, prompt)

            duration_ms = (time.time() - start_time) * 1000

            # Intentar extraer metadata de uso (si está disponible)
            tokens_used = None
            try:
                if hasattr(response, "usage_metadata"):
                    tokens_used = {
                        "prompt_tokens": getattr(
                            response.usage_metadata, "prompt_token_count", None
                        ),
                        "candidates_tokens": getattr(
                            response.usage_metadata, "candidates_token_count", None
                        ),
                        "total_tokens": getattr(
                            response.usage_metadata, "total_token_count", None
                        ),
                    }
                    log_info(f"Tokens used: {tokens_used}")
            except:
                pass

            cost_estimate = estimate_model_cost(model_name, tokens_used)
            if cost_estimate:
                log_info(
                    f"Estimated model cost (USD): {cost_estimate['total_usd']:.8f} "
                    f"(input={cost_estimate['input_usd']:.8f}, output={cost_estimate['output_usd']:.8f})"
                )

            if retry_count > 0:
                log_info(
                    f"✅ Success after {retry_count} retry(s) in {duration_ms / 1000:.2f}s"
                )
            else:
                log_info(f"SQL generated successfully in {duration_ms / 1000:.2f}s")

            log_info(f"SQL: {sql[:100]}..." if len(sql) > 100 else f"SQL: {sql}")

            return {
                "sql": sql,
                "model_used": model_name,
                "duration_ms": duration_ms,
                "tokens_used": tokens_used,
                "usage": _normalize_usage(tokens_used),
                "cost_estimate": cost_estimate,
                "prompt_length": len(prompt),
                "sql_length": len(sql),
                "raw_response": response.text,
                "retry_count": retry_count,
            }

        except google_exceptions.ResourceExhausted as e:
            # Error 429 - Rate limit excedido
            retry_count += 1
            last_error = e

            if retry_count <= max_retries:
                quota_type = _detect_429_quota_type(e)
                # Backoff exponencial: 2^retry_count segundos (con tope)
                wait_time = min(2**retry_count, 30)
                log_warning(
                    f"⚠️  Error 429 (Rate Limit, quota={quota_type}) - Waiting {wait_time}s before retrying..."
                )
                time.sleep(wait_time)
            else:
                duration_ms = (time.time() - start_time) * 1000
                log_error(
                    f"❌ Error 429 after {max_retries} retries ({duration_ms / 1000:.2f}s)",
                    e,
                )
                quota_type = _detect_429_quota_type(e)
                raise Exception(
                    f"Límite de cuota de Gemini excedido (quota={quota_type}). "
                    f"Has alcanzado el límite de requests o tokens por minuto. "
                    f"Por favor espera unos segundos y vuelve a intentar."
                )

        except Exception as e:
            # Otros errores no reintentar
            duration_ms = (time.time() - start_time) * 1000
            log_error(f"Error generating SQL after {duration_ms / 1000:.2f}s", e)
            raise Exception(f"Error al generar SQL con Gemini: {str(e)}")


def recommend_chart_type(
    question: str, columns: list, rows: list, max_rows_sample: int = 20
) -> Dict[str, Any]:
    """
    Usa Gemini para analizar los datos y recomendar el tipo de gráfico más apropiado

    Args:
        question: Pregunta original del usuario
        columns: Lista de nombres de columnas
        rows: Lista de filas de datos (muestra limitada)
        max_rows_sample: Número máximo de filas a enviar al LLM

    Returns:
        Dict con chart_type y chart_config, o None si no se recomienda gráfico
    """
    if not columns or not rows or len(rows) == 0:
        return {
            "chart_type": None,
            "chart_config": None,
            "model_used": os.getenv("GEMINI_MODEL", "gemini-2.0-flash-exp"),
            "duration_ms": 0,
            "tokens_used": None,
            "usage": None,
            "cost_estimate": None,
            "raw_response": None,
            "analysis_prompt": None,
        }

    # Limitar filas para no exceder tokens
    sample_rows = rows[:max_rows_sample]

    # Preparar datos en formato legible
    data_sample = []
    for row in sample_rows:
        row_dict = {}
        for i, col in enumerate(columns):
            row_dict[col] = row[i] if i < len(row) else None
        data_sample.append(row_dict)

    prompt = f"""Analyze the following query results and determine if a chart would be helpful for visualization.

User Question: "{question}"

Columns: {", ".join(columns)}
Total Rows: {len(rows)}
Sample Data (first {len(sample_rows)} rows):
{str(data_sample)}

Based on the question, data structure, and sample values, determine:
1. Should this data be visualized? (yes/no)
2. If yes, what chart type is most appropriate? Options: "bar", "line", "pie", "area", or null
3. Which column should be on the X-axis? (column name)
4. Which column should be on the Y-axis? (column name, or "value" for pie charts)

Consider:
- Bar charts for categorical X with numeric Y
- Line charts for time series or sequential data
- Pie charts for distribution of a single categorical variable (max 10 categories)
- Area charts for cumulative data over time
- null if data is not suitable for visualization (too many rows, no clear pattern, etc.)

Respond ONLY with valid JSON in this exact format:
{{
    "should_visualize": true/false,
    "chart_type": "bar"|"line"|"pie"|"area"|null,
    "xKey": "column_name"|null,
    "yKey": "column_name"|"value"|null
}}
"""

    def _is_iso_date(value: str) -> bool:
        if not value or not isinstance(value, str):
            return False
        try:
            # Soporta fechas y timestamps ISO
            from datetime import datetime

            datetime.fromisoformat(value.replace("Z", "+00:00"))
            return True
        except Exception:
            return False

    def _infer_chart_from_data() -> Dict[str, Any]:
        if not columns or not rows:
            return {"chart_type": None, "chart_config": None}

        sample = rows[:max_rows_sample]
        stats = {
            col: {"numeric": 0, "datetime": 0, "non_numeric": 0} for col in columns
        }

        for row in sample:
            for i, col in enumerate(columns):
                value = row[i] if i < len(row) else None
                if value is None:
                    continue
                if isinstance(value, (int, float)):
                    stats[col]["numeric"] += 1
                    continue
                if isinstance(value, str):
                    v = value.strip()
                    if _is_iso_date(v):
                        stats[col]["datetime"] += 1
                        continue
                    try:
                        float(v)
                        stats[col]["numeric"] += 1
                        continue
                    except Exception:
                        pass
                stats[col]["non_numeric"] += 1

        datetime_cols = [c for c in columns if stats[c]["datetime"] > 0]
        numeric_cols = [
            c for c in columns if stats[c]["numeric"] > stats[c]["non_numeric"]
        ]
        categorical_cols = [
            c
            for c in columns
            if stats[c]["non_numeric"] >= stats[c]["numeric"] and c not in datetime_cols
        ]

        # Prefer time series when possible
        if datetime_cols and numeric_cols:
            return {
                "chart_type": "line",
                "chart_config": {"xKey": datetime_cols[0], "yKey": numeric_cols[0]},
            }

        # Bar chart for categorical vs numeric
        if categorical_cols and numeric_cols:
            return {
                "chart_type": "bar",
                "chart_config": {"xKey": categorical_cols[0], "yKey": numeric_cols[0]},
            }

        # Pie chart for categorical distributions (<=10 categories) only if no numeric column
        if categorical_cols and not numeric_cols:
            cat_col = categorical_cols[0]
            cat_index = columns.index(cat_col)
            unique_values = set()
            for row in sample:
                if cat_index < len(row):
                    unique_values.add(str(row[cat_index] or "Unknown"))
            if len(unique_values) <= 10:
                return {
                    "chart_type": "pie",
                    "chart_config": {"xKey": cat_col, "yKey": "value"},
                }

        return {"chart_type": None, "chart_config": None}

    try:
        model_name = os.getenv("GEMINI_MODEL", "gemini-2.0-flash-exp")
        start_time = time.time()
        model = GenerativeModel(
            model_name,
            generation_config={
                "temperature": 0.3,
                "top_p": 0.8,
                "top_k": 10,
                "max_output_tokens": 256,
                "candidate_count": 1,
            },
        )

        log_info("📊 Analyzing data with Gemini to recommend chart type...")
        response = model.generate_content(prompt)
        duration_ms = (time.time() - start_time) * 1000

        tokens_used = None
        try:
            if hasattr(response, "usage_metadata"):
                tokens_used = {
                    "prompt_tokens": getattr(
                        response.usage_metadata, "prompt_token_count", None
                    ),
                    "candidates_tokens": getattr(
                        response.usage_metadata, "candidates_token_count", None
                    ),
                    "total_tokens": getattr(
                        response.usage_metadata, "total_token_count", None
                    ),
                }
        except Exception:
            pass

        usage = _normalize_usage(tokens_used)
        cost_estimate = estimate_model_cost(model_name, tokens_used)

        # Extraer JSON de la respuesta
        import json

        response_text = response.text.strip()

        # Limpiar markdown si existe
        if "```json" in response_text:
            response_text = response_text.split("```json")[1].split("```")[0].strip()
        elif "```" in response_text:
            response_text = response_text.split("```")[1].split("```")[0].strip()

        try:
            result = json.loads(response_text)
        except Exception:
            # Intentar extraer JSON embebido
            import re

            match = re.search(r"\{[\s\S]*\}", response_text)
            if match:
                try:
                    result = json.loads(match.group(0))
                except Exception:
                    result = None
            else:
                result = None

        if not result:
            log_warning(
                "⚠️ Invalid JSON from model for chart recommendation. Using heuristic fallback."
            )
            fallback = _infer_chart_from_data()
            return {
                **fallback,
                "model_used": model_name,
                "duration_ms": duration_ms,
                "tokens_used": tokens_used,
                "usage": usage,
                "cost_estimate": cost_estimate,
                "raw_response": response.text,
                "analysis_prompt": prompt,
            }

        if result.get("should_visualize") and result.get("chart_type"):
            chart_type = result["chart_type"]
            chart_config = {
                "xKey": result.get("xKey"),
                "yKey": result.get("yKey"),
            }

            # Si el modelo sugiere pie pero hay columna numérica + categórica, preferir bar
            if chart_type == "pie":
                heuristic = _infer_chart_from_data()
                if heuristic.get("chart_type") == "bar":
                    chart_type = "bar"
                    chart_config = heuristic.get("chart_config")

            log_info(f"✅ Chart recommended: {chart_type}")
            return {
                "chart_type": chart_type,
                "chart_config": chart_config,
                "model_used": model_name,
                "duration_ms": duration_ms,
                "tokens_used": tokens_used,
                "usage": usage,
                "cost_estimate": cost_estimate,
                "raw_response": response.text,
                "analysis_prompt": prompt,
            }
        else:
            log_info("ℹ️ Visualization not recommended for this data")
            return {
                "chart_type": None,
                "chart_config": None,
                "model_used": model_name,
                "duration_ms": duration_ms,
                "tokens_used": tokens_used,
                "usage": usage,
                "cost_estimate": cost_estimate,
                "raw_response": response.text,
                "analysis_prompt": prompt,
            }

    except Exception as e:
        log_warning(f"Error analyzing data for chart: {e}")
        fallback = _infer_chart_from_data()
        return {
            **fallback,
            "model_used": os.getenv("GEMINI_MODEL", "gemini-2.0-flash-exp"),
            "duration_ms": 0,
            "tokens_used": None,
            "usage": None,
            "cost_estimate": None,
            "raw_response": None,
            "analysis_prompt": prompt,
        }


def extract_sql_from_response(response_text: str) -> str:
    """
    Extrae el SQL limpio de la respuesta del modelo
    Elimina markdown, explicaciones, etc.

    Args:
        response_text: Texto completo de la respuesta del modelo

    Returns:
        SQL limpio y ejecutable
    """
    # Eliminar bloques de código markdown ```sql ... ```
    sql = re.sub(r"```sql\s*", "", response_text)
    sql = re.sub(r"```\s*", "", sql)

    # Eliminar comentarios de una línea
    sql = re.sub(r"--[^\n]*", "", sql)

    # Limpiar espacios en blanco excesivos
    sql = " ".join(sql.split())

    # Verificar que sea un SELECT
    sql_upper = sql.strip().upper()
    if not sql_upper.startswith("SELECT"):
        raise ValueError("El modelo no generó una consulta SELECT válida")

    return sql.strip()


def validate_and_fix_table_name(sql: str, prompt: str) -> str:
    """
    Valida y corrige el nombre de la tabla en el SQL generado.
    Extrae el nombre correcto del prompt y lo reemplaza si es necesario.

    Args:
        sql: SQL generado por el LLM
        prompt: Prompt original que contiene el nombre correcto de la tabla

    Returns:
        SQL con el nombre de tabla corregido si era necesario
    """
    import os
    import re

    # Extraer el nombre correcto de la tabla del prompt
    # Buscar el patrón: TABLA PRINCIPAL (FACT TABLE): `project.dataset.table`
    table_match = re.search(r"TABLA PRINCIPAL.*?: `([^`]+)`", prompt)
    if not table_match:
        # Fallback: construir desde variables de entorno
        project_id = os.getenv("PROJECT_ID")
        dataset = os.getenv("BQ_DATASET")
        table = os.getenv("BQ_TABLE")
        if all([project_id, dataset, table]):
            correct_table = f"{project_id}.{dataset}.{table}"
        else:
            log_warning("⚠️ Could not extract correct table name from prompt")
            return sql
    else:
        correct_table = table_match.group(1)

    # Buscar cualquier referencia a la tabla en el SQL
    # Patrón: `project.dataset.table` o project.dataset.table (con o sin backticks)
    # Buscar variaciones comunes del nombre de tabla
    table_patterns = [
        # Con backticks completos
        r"`([^`]+\.(?:Gold|Dim)\.[^`]+)`",
        # Sin backticks
        r"([a-zA-Z0-9\-]+\.[a-zA-Z0-9\-]+\.[a-zA-Z0-9_\-]+)",
    ]

    corrected_sql = sql
    for pattern in table_patterns:
        matches = re.finditer(pattern, sql, re.IGNORECASE)
        for match in matches:
            found_table = match.group(1)
            # Si el nombre encontrado no coincide exactamente con el correcto
            if found_table.lower() != correct_table.lower():
                # Verificar si es una variación del nombre correcto (ej: contracts_gold vs contracts_gold_2)
                correct_parts = correct_table.split(".")
                found_parts = found_table.split(".")

                # Si el proyecto y dataset coinciden pero la tabla no
                if len(correct_parts) == 3 and len(found_parts) == 3:
                    if (
                        correct_parts[0].lower() == found_parts[0].lower()
                        and correct_parts[1].lower() == found_parts[1].lower()
                        and correct_parts[2].lower() != found_parts[2].lower()
                    ):
                        # Reemplazar el nombre incorrecto con el correcto
                        if match.group(0).startswith("`"):
                            replacement = f"`{correct_table}`"
                        else:
                            replacement = correct_table
                        corrected_sql = corrected_sql.replace(
                            match.group(0), replacement
                        )
                        log_warning(
                            f"⚠️ Fixed table name in SQL: '{found_table}' → '{correct_table}'"
                        )

    return corrected_sql
