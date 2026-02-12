"""
Módulo de integración con Langfuse para observabilidad de LLM
Proporciona tracing de conversaciones, generación de SQL y métricas

Compatible con Langfuse SDK v2 y servidor Langfuse v2
"""

import os
from typing import Optional, Dict, Any, Callable
from functools import wraps
from contextlib import contextmanager

from app.logger import log_info, log_warning, log_error

# Inicialización lazy de Langfuse
_langfuse_client = None
_langfuse_enabled = None


def is_langfuse_enabled() -> bool:
    """Verifica si Langfuse está habilitado"""
    global _langfuse_enabled
    if _langfuse_enabled is None:
        _langfuse_enabled = os.getenv("LANGFUSE_ENABLED", "false").lower() == "true"
    return _langfuse_enabled


def get_langfuse_client():
    """
    Obtiene o inicializa el cliente de Langfuse (SDK v2).
    Usa inicialización lazy para evitar errores si las credenciales no están configuradas.
    """
    global _langfuse_client

    if not is_langfuse_enabled():
        return None

    if _langfuse_client is None:
        try:
            from langfuse import Langfuse

            public_key = os.getenv("LANGFUSE_PUBLIC_KEY")
            secret_key = os.getenv("LANGFUSE_SECRET_KEY")
            host = os.getenv("LANGFUSE_HOST", "http://localhost:3000")

            if not public_key or not secret_key:
                log_warning("Langfuse credentials not configured. Tracing disabled.")
                return None

            _langfuse_client = Langfuse(
                public_key=public_key,
                secret_key=secret_key,
                host=host,
            )

            # Verificar conexión
            if _langfuse_client.auth_check():
                log_info(f"Langfuse client initialized successfully (host: {host})")
            else:
                log_warning(f"Langfuse auth check failed (host: {host})")

        except ImportError:
            log_warning(
                "Langfuse package not installed. Run: pip install 'langfuse<3.0.0'"
            )
            return None
        except Exception as e:
            log_error("Failed to initialize Langfuse client", e)
            return None

    return _langfuse_client


def get_langfuse_callback_handler():
    """
    Obtiene el callback handler de Langfuse para LangChain.
    Permite integración automática con el flujo de LangChain/LangGraph.
    """
    if not is_langfuse_enabled():
        return None

    try:
        from langfuse.callback import CallbackHandler

        public_key = os.getenv("LANGFUSE_PUBLIC_KEY")
        secret_key = os.getenv("LANGFUSE_SECRET_KEY")
        host = os.getenv("LANGFUSE_HOST", "http://localhost:3000")

        if not public_key or not secret_key:
            return None

        handler = CallbackHandler(
            public_key=public_key,
            secret_key=secret_key,
            host=host,
        )
        return handler
    except ImportError:
        log_warning("Langfuse callback not available")
        return None
    except Exception as e:
        log_error("Failed to create Langfuse callback handler", e)
        return None


class LangfuseTrace:
    """
    Context manager para crear traces de Langfuse (SDK v2).
    Facilita el tracking de conversaciones completas.
    """

    def __init__(
        self,
        name: str,
        user_id: Optional[str] = None,
        session_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        tags: Optional[list] = None,
        input: Optional[Any] = None,
    ):
        self.name = name
        self.user_id = user_id
        self.session_id = session_id
        self.metadata = metadata or {}
        self.tags = tags or []
        self.input = input
        self.trace = None
        self.client = get_langfuse_client()

    def __enter__(self):
        if self.client:
            try:
                # Crear trace usando API v2
                self.trace = self.client.trace(
                    name=self.name,
                    user_id=self.user_id,
                    session_id=self.session_id,
                    metadata=self.metadata,
                    tags=self.tags,
                    input=self.input,
                )
                log_info(f"Langfuse trace started: {self.name} (id: {self.trace.id})")
            except Exception as e:
                log_error(f"Failed to create Langfuse trace", e)
                self.trace = None
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.trace and self.client:
            try:
                if exc_type:
                    self.trace.update(
                        metadata={**self.metadata, "error": str(exc_val)},
                    )
                self.client.flush()
                log_info(f"Langfuse trace flushed: {self.name}")
            except Exception as e:
                log_error("Failed to flush Langfuse trace", e)
        return False

    def span(
        self,
        name: str,
        input: Optional[Any] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ):
        """Crea un span dentro del trace actual"""
        if self.trace:
            try:
                span = self.trace.span(
                    name=name,
                    input=input,
                    metadata=metadata,
                )
                return LangfuseSpanWrapper(span)
            except Exception as e:
                log_error(f"Failed to create span: {name}", e)
        return DummySpan()

    def generation(
        self,
        name: str,
        model: str,
        input: Any,
        output: Optional[Any] = None,
        metadata: Optional[Dict[str, Any]] = None,
        usage: Optional[Dict[str, int]] = None,
        cost: Optional[Dict[str, float]] = None,
    ):
        """Registra una generación de LLM"""
        if self.trace:
            try:
                usage_details = _normalize_usage(usage)

                gen = self.trace.generation(
                    name=name,
                    model=model,
                    input=input,
                    output=output,
                    metadata=metadata,
                    usage_details=usage_details,
                )
                return LangfuseGenerationWrapper(gen)
            except Exception as e:
                log_error(f"Failed to create generation: {name}", e)
        return DummyGeneration()

    def event(
        self,
        name: str,
        input: Optional[Any] = None,
        output: Optional[Any] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ):
        """Registra un evento dentro del trace"""
        if self.trace:
            try:
                self.trace.event(
                    name=name,
                    input=input,
                    output=output,
                    metadata=metadata,
                )
            except Exception as e:
                log_error(f"Failed to create event: {name}", e)

    def score(
        self,
        name: str,
        value: float,
        comment: Optional[str] = None,
    ):
        """Agrega un score al trace"""
        if self.trace and self.client:
            try:
                self.client.score(
                    trace_id=self.trace.id,
                    name=name,
                    value=value,
                    comment=comment,
                )
            except Exception as e:
                log_error(f"Failed to add score: {name}", e)

    def update(
        self, output: Optional[Any] = None, metadata: Optional[Dict[str, Any]] = None
    ):
        """Actualiza el trace con output y metadata adicional"""
        if self.trace:
            try:
                update_data = {}
                if output is not None:
                    update_data["output"] = output
                if metadata:
                    update_data["metadata"] = {**self.metadata, **metadata}
                if update_data:
                    self.trace.update(**update_data)
            except Exception as e:
                log_error("Failed to update trace", e)


class LangfuseSpanWrapper:
    """Wrapper para span de Langfuse v2"""

    def __init__(self, span):
        self._span = span

    def end(self, output=None, metadata=None):
        if self._span:
            try:
                update_data = {}
                if output is not None:
                    update_data["output"] = output
                if metadata:
                    update_data["metadata"] = metadata
                self._span.end(**update_data)
            except Exception as e:
                log_error("Failed to end span", e)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.end()


class LangfuseGenerationWrapper:
    """Wrapper para generation de Langfuse v2"""

    def __init__(self, generation):
        self._generation = generation

    def end(self, output=None, usage=None, cost=None, metadata=None):
        if self._generation:
            try:
                update_data = {}
                if output is not None:
                    update_data["output"] = output
                usage_details = _normalize_usage(usage)
                if usage_details:
                    update_data["usage_details"] = usage_details
                if metadata:
                    update_data["metadata"] = metadata
                self._generation.end(**update_data)
            except Exception as e:
                log_error("Failed to end generation", e)


class DummySpan:
    """Span dummy cuando Langfuse no está disponible"""

    def end(self, output=None, metadata=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class DummyGeneration:
    """Generation dummy cuando Langfuse no está disponible"""

    def end(self, output=None, usage=None, cost=None, metadata=None):
        pass


def _normalize_usage(usage: Optional[Dict[str, Any]]) -> Optional[Dict[str, int]]:
    """Normaliza distintas variantes de campos de tokens al formato usage_details de Langfuse v2."""
    if not usage or not isinstance(usage, dict):
        return None

    input_tokens = usage.get("input")
    if input_tokens is None:
        input_tokens = usage.get("prompt_tokens")

    output_tokens = usage.get("output")
    if output_tokens is None:
        output_tokens = usage.get("completion_tokens")
    if output_tokens is None:
        output_tokens = usage.get("candidates_tokens")

    total_tokens = usage.get("total")
    if total_tokens is None:
        total_tokens = usage.get("total_tokens")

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


def _normalize_cost(cost: Optional[Dict[str, Any]]) -> Optional[Dict[str, float]]:
    """Normaliza costos al formato cost_details de Langfuse v2."""
    if not cost or not isinstance(cost, dict):
        return None

    input_cost = cost.get("input")
    if input_cost is None:
        input_cost = cost.get("input_usd")

    output_cost = cost.get("output")
    if output_cost is None:
        output_cost = cost.get("output_usd")

    total_cost = cost.get("total")
    if total_cost is None:
        total_cost = cost.get("total_usd")

    input_cost = float(input_cost or 0.0)
    output_cost = float(output_cost or 0.0)
    total_cost = float(total_cost or 0.0)

    if total_cost == 0.0:
        total_cost = input_cost + output_cost

    if input_cost == 0.0 and output_cost == 0.0 and total_cost == 0.0:
        return None

    return {
        "input": round(input_cost, 10),
        "output": round(output_cost, 10),
        "total": round(total_cost, 10),
    }


def trace_llm_call(
    name: str = "llm_call",
    model: Optional[str] = None,
):
    """
    Decorator para trazar llamadas a LLM.

    Usage:
        @trace_llm_call(name="generate_sql", model="gemini-2.5-flash")
        def generate_sql(prompt: str) -> str:
            ...
    """

    def decorator(func: Callable):
        @wraps(func)
        def wrapper(*args, **kwargs):
            client = get_langfuse_client()
            if not client:
                return func(*args, **kwargs)

            trace = None
            generation = None
            try:
                # Crear trace
                trace = client.trace(name=f"{name}_trace")

                # Crear generation
                input_data = {
                    "args": str(args)[:500],
                    "kwargs": {k: str(v)[:200] for k, v in kwargs.items()},
                }
                generation = trace.generation(
                    name=name,
                    model=model or os.getenv("GEMINI_MODEL", "unknown"),
                    input=input_data,
                )

                # Ejecutar función
                result = func(*args, **kwargs)

                # Registrar output
                output_data = str(result)[:1000] if result else None
                generation.end(output=output_data)

                return result
            except Exception as e:
                if generation:
                    generation.end(output={"error": str(e)})
                raise
            finally:
                if client:
                    try:
                        client.flush()
                    except:
                        pass

        return wrapper

    return decorator


@contextmanager
def trace_conversation(
    question: str,
    request_id: str,
    user_id: Optional[str] = None,
    session_id: Optional[str] = None,
):
    """
    Context manager para trazar una conversación completa.

    Usage:
        with trace_conversation(question, request_id) as trace:
            # ... procesar pregunta
            trace.generation("sql_generation", model, prompt, sql)
            trace.event("query_execution", sql, result)
    """
    trace = LangfuseTrace(
        name=f"conversation_{request_id}",
        user_id=user_id,
        session_id=session_id,
        metadata={
            "question": question,
            "request_id": request_id,
        },
        tags=["nl2sql", "chatbot"],
        input={"question": question},
    )

    with trace:
        yield trace


def flush_langfuse():
    """Fuerza el envío de eventos pendientes a Langfuse"""
    client = get_langfuse_client()
    if client:
        try:
            client.flush()
        except Exception as e:
            log_error("Failed to flush Langfuse", e)


def shutdown_langfuse():
    """Cierra la conexión con Langfuse de forma limpia"""
    global _langfuse_client
    if _langfuse_client:
        try:
            _langfuse_client.flush()
            _langfuse_client.shutdown()
            log_info("Langfuse client shutdown complete")
        except Exception as e:
            log_error("Error shutting down Langfuse", e)
        finally:
            _langfuse_client = None
