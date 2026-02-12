# ==============================================================================
# Dockerfile - NL to SQL Chatbot (Monolito: Frontend + Backend)
# Multi-stage build para optimizar el tamaño de la imagen
# ==============================================================================

# ------------------------------------------------------------------------------
# Stage 1: Build del Frontend (Node.js)
# ------------------------------------------------------------------------------
FROM node:20-slim AS frontend-builder

WORKDIR /app/frontend

# Copiar archivos de dependencias primero (para cache de Docker)
COPY frontend/package*.json ./

# Instalar dependencias
RUN npm ci --quiet

# Copiar código fuente del frontend
COPY frontend/ ./

# Build de producción
RUN npm run build

# ------------------------------------------------------------------------------
# Stage 2: Runtime (Python + Frontend estático)
# ------------------------------------------------------------------------------
FROM python:3.11-slim AS runtime

# Variables de entorno para Python
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Instalar dependencias del sistema
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Directorio de trabajo
WORKDIR /app

# Copiar requirements primero (para aprovechar cache de Docker)
COPY requirements.txt .

# Instalar dependencias de Python
RUN pip install --no-cache-dir -r requirements.txt

# Copiar código de la aplicación backend
COPY backend/app ./app

# Copiar frontend buildeado desde stage anterior
COPY --from=frontend-builder /app/frontend/dist ./frontend/dist

# Puerto por defecto
ENV PORT=8080

# Exponer puerto
EXPOSE 8080

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:${PORT}/health || exit 1

# Usuario no-root para seguridad
RUN useradd -m -u 1000 appuser && chown -R appuser:appuser /app
USER appuser

# Comando para iniciar la aplicación
CMD exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT}
