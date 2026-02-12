#!/bin/bash
# Script mejorado para iniciar el chatbot

echo "🚀 Iniciando Chatbot NL → SQL"
echo "=============================="
echo ""

# Activar virtualenv
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$SCRIPT_DIR/.venv"
source "$VENV_DIR/bin/activate"

# Corregir VIRTUAL_ENV si tiene ruta incorrecta
export VIRTUAL_ENV="$VENV_DIR"

# Resolver ejecutable de Python
PYTHON_BIN=""
if [ -x "$VENV_DIR/bin/python" ]; then
    PYTHON_BIN="$VENV_DIR/bin/python"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="$(command -v python3)"
elif command -v python >/dev/null 2>&1; then
    PYTHON_BIN="$(command -v python)"
else
    echo "❌ Error: No se encontró Python en el sistema ni en el venv."
    echo "   Crea el venv en .venv o instala Python 3."
    exit 1
fi

# Verificar .env
if [ ! -f .env ]; then
    echo "❌ Error: No existe archivo .env"
    exit 1
fi

# Mostrar configuración
echo "📋 Configuración:"
source .env
echo "  PROJECT_ID: $PROJECT_ID"
echo "  BQ_DATASET: $BQ_DATASET"
echo "  BQ_TABLE: $BQ_TABLE"
echo "  GEMINI_MODEL: $GEMINI_MODEL"
echo "  FRONTEND_MODE: ${FRONTEND_MODE:-dev}"
echo ""

# Configurar credenciales si no están definidas
if [ -z "$GOOGLE_APPLICATION_CREDENTIALS" ]; then
    if [ -n "$CREDENTIALS_PATH" ] && [ -f "$CREDENTIALS_PATH" ]; then
        export GOOGLE_APPLICATION_CREDENTIALS="$CREDENTIALS_PATH"
    elif [ -f "key.json" ]; then
        export GOOGLE_APPLICATION_CREDENTIALS="$(pwd)/key.json"
    fi
fi

ADC_PATH="$HOME/.config/gcloud/application_default_credentials.json"
HAS_CREDS="false"
if [ -n "$GOOGLE_APPLICATION_CREDENTIALS" ] || [ -f "$ADC_PATH" ]; then
    HAS_CREDS="true"
fi

if [ -n "$CREDENTIALS_PATH" ] && [ ! -f "$CREDENTIALS_PATH" ]; then
    echo "⚠️  CREDENTIALS_PATH apunta a un archivo inexistente:"
    echo "   $CREDENTIALS_PATH"
    echo ""
fi

if [ -z "$GOOGLE_APPLICATION_CREDENTIALS" ] && [ ! -f "$ADC_PATH" ]; then
    echo "⚠️  No se encontraron credenciales de GCP."
    echo "   Ejecuta: gcloud auth application-default login"
    echo "   o define GOOGLE_APPLICATION_CREDENTIALS/CREDENTIALS_PATH"
    echo ""
fi

# Verificar tablas de dimensiones (silenciosamente)
echo "🔍 Verificando tablas de dimensiones..."
if [ "$HAS_CREDS" != "true" ]; then
    echo "  ⚠️  Credenciales no configuradas; se omite verificación."
else
    cd backend
    # Redirigir stderr a /dev/null para silenciar warnings y logs
    python3 << 'PYTHON_EOF' 2>/dev/null
import os
import sys
import logging
import warnings

# Silenciar warnings y logs
warnings.filterwarnings('ignore')
os.environ['PYTHONWARNINGS'] = 'ignore'
logging.basicConfig(level=logging.CRITICAL)

sys.path.insert(0, '.')
from dotenv import load_dotenv
load_dotenv('../.env')

try:
    from app.db import get_dimensions_info, clear_dimensions_cache
    
    # Temporalmente silenciar el logger
    import app.logger
    app.logger.logger.setLevel(logging.CRITICAL)
    
    # Limpiar cache para verificación fresca
    clear_dimensions_cache()
    dimensions_info = get_dimensions_info(force_refresh=True)
    
    if dimensions_info.get('dimensions') and len(dimensions_info['dimensions']) > 0:
        dim_names = list(dimensions_info['dimensions'].keys())
        print(f"  ✅ Tablas disponibles: {', '.join(dim_names)}")
        print("  ✅ El sistema puede generar JOINs con estas tablas")
    else:
        print("  ⚠️  No se encontraron tablas de dimensiones")
        print("     El sistema funcionará solo con la tabla principal (sin JOINs)")
except Exception as e:
    error_msg = str(e)[:60]
    print(f"  ⚠️  Error verificando: {error_msg}...")
PYTHON_EOF
    cd ..
fi
echo ""

# Iniciar frontend
FRONTEND_MODE="${FRONTEND_MODE:-dev}"
FRONTEND_PORT="${FRONTEND_PORT:-5173}"
if [ "$FRONTEND_MODE" = "off" ]; then
    echo "🧩 Frontend desactivado (FRONTEND_MODE=off)"
elif [ "$FRONTEND_MODE" = "dev" ]; then
    echo "🧩 Frontend en modo dev: http://localhost:$FRONTEND_PORT"
    (cd frontend && npm run dev -- --host 0.0.0.0 --port "$FRONTEND_PORT") &
elif [ "$FRONTEND_MODE" = "build" ]; then
    echo "🧩 Frontend en modo build+preview: http://localhost:$FRONTEND_PORT"
    (cd frontend && npm run build && npm run preview -- --host 0.0.0.0 --port "$FRONTEND_PORT") &
else
    echo "⚠️  FRONTEND_MODE inválido: $FRONTEND_MODE (usa dev|build|off)"
fi
echo ""

# Iniciar servidor
echo "🌐 Servidor iniciando en http://localhost:8080"
echo ""
echo "💡 Ejemplos de preguntas que puedes hacer:"
echo "   - List contracts grouped by province name"
echo "   - Show me contracts with product names"
echo "   - Contracts grouped by month and year"
echo "   - Total quantity by product name"
echo "   - Contracts by province and product category"
echo ""
echo "⏹  Para detener: Ctrl+C"
echo ""
echo "=============================="
echo ""

cd backend
# Usar el uvicorn del venv para evitar problemas de PATH
"$PYTHON_BIN" -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8080

