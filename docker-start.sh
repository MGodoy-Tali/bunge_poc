#!/bin/bash
# ==============================================================================
# Script de inicio rápido para Docker - NL to SQL Chatbot
# ==============================================================================

set -e

# Colores para output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

echo -e "${BLUE}=====================================${NC}"
echo -e "${BLUE} NL to SQL Chatbot - Docker Setup${NC}"
echo -e "${BLUE}=====================================${NC}"

# Verificar que Docker está instalado
if ! command -v docker &> /dev/null; then
    echo -e "${RED}Error: Docker no está instalado${NC}"
    echo "Por favor instala Docker: https://docs.docker.com/get-docker/"
    exit 1
fi

# Verificar que Docker Compose está disponible
if ! docker compose version &> /dev/null; then
    echo -e "${RED}Error: Docker Compose no está disponible${NC}"
    echo "Por favor actualiza Docker o instala Docker Compose"
    exit 1
fi

# Verificar archivo .env
if [ ! -f ".env" ]; then
    echo -e "${YELLOW}Archivo .env no encontrado${NC}"
    
    if [ -f ".env.docker.example" ]; then
        echo -e "${YELLOW}Copiando .env.docker.example a .env...${NC}"
        cp .env.docker.example .env
        echo -e "${YELLOW}⚠️  Por favor edita .env con tus credenciales antes de continuar${NC}"
        echo ""
        echo "Variables requeridas:"
        echo "  - PROJECT_ID: Tu proyecto de GCP"
        echo "  - BQ_DATASET: Dataset de BigQuery"
        echo "  - BQ_TABLE: Tabla principal"
        echo "  - CREDENTIALS_PATH: Ruta al archivo de credenciales JSON"
        echo ""
        read -p "¿Has configurado el archivo .env? (s/n): " -n 1 -r
        echo
        if [[ ! $REPLY =~ ^[Ss]$ ]]; then
            echo -e "${RED}Configura .env y vuelve a ejecutar este script${NC}"
            exit 1
        fi
    else
        echo -e "${RED}No se encontró .env.docker.example${NC}"
        exit 1
    fi
fi

# Verificar credenciales de GCP
source .env 2>/dev/null || true

CREDS_PATH="${CREDENTIALS_PATH:-./key.json}"
if [ ! -f "$CREDS_PATH" ]; then
    echo -e "${RED}Error: Archivo de credenciales no encontrado: $CREDS_PATH${NC}"
    echo "Por favor copia tu archivo de credenciales de servicio de GCP"
    exit 1
fi

echo -e "${GREEN}✓ Archivo de credenciales encontrado${NC}"

# Generar secretos si no están configurados
if [ -z "$LANGFUSE_NEXTAUTH_SECRET" ] || [ "$LANGFUSE_NEXTAUTH_SECRET" == "your-nextauth-secret-change-me-please" ]; then
    echo -e "${YELLOW}Generando secreto para NextAuth...${NC}"
    NEW_SECRET=$(openssl rand -base64 32 2>/dev/null || cat /dev/urandom | head -c 32 | base64)
    if [[ "$OSTYPE" == "darwin"* ]]; then
        sed -i '' "s|LANGFUSE_NEXTAUTH_SECRET=.*|LANGFUSE_NEXTAUTH_SECRET=$NEW_SECRET|" .env
    else
        sed -i "s|LANGFUSE_NEXTAUTH_SECRET=.*|LANGFUSE_NEXTAUTH_SECRET=$NEW_SECRET|" .env
    fi
    echo -e "${GREEN}✓ Secreto generado${NC}"
fi

if [ -z "$LANGFUSE_SALT" ] || [ "$LANGFUSE_SALT" == "your-salt-change-me-please" ]; then
    echo -e "${YELLOW}Generando salt para encriptación...${NC}"
    NEW_SALT=$(openssl rand -base64 32 2>/dev/null || cat /dev/urandom | head -c 32 | base64)
    if [[ "$OSTYPE" == "darwin"* ]]; then
        sed -i '' "s|LANGFUSE_SALT=.*|LANGFUSE_SALT=$NEW_SALT|" .env
    else
        sed -i "s|LANGFUSE_SALT=.*|LANGFUSE_SALT=$NEW_SALT|" .env
    fi
    echo -e "${GREEN}✓ Salt generado${NC}"
fi

# Preguntar acción
echo ""
echo "¿Qué deseas hacer?"
echo "  1) Iniciar servicios (build + up)"
echo "  2) Solo construir imagen"
echo "  3) Ver logs"
echo "  4) Detener servicios"
echo "  5) Limpiar todo (containers, volumes, images)"
read -p "Selecciona una opción (1-5): " -n 1 -r
echo

case $REPLY in
    1)
        echo -e "${BLUE}Construyendo e iniciando servicios...${NC}"
        docker compose up -d --build
        
        echo ""
        echo -e "${GREEN}=====================================${NC}"
        echo -e "${GREEN} Servicios iniciados correctamente!${NC}"
        echo -e "${GREEN}=====================================${NC}"
        echo ""
        echo "URLs disponibles:"
        echo -e "  ${BLUE}Aplicación:${NC}  http://localhost:${PORT:-8080}"
        echo -e "  ${BLUE}Langfuse UI:${NC} http://localhost:${LANGFUSE_PORT:-3000}"
        echo ""
        echo -e "${YELLOW}Próximos pasos para Langfuse:${NC}"
        echo "  1. Abre http://localhost:${LANGFUSE_PORT:-3000}"
        echo "  2. Crea una cuenta (primer usuario es admin)"
        echo "  3. Crea un proyecto y obtén las API keys"
        echo "  4. Actualiza LANGFUSE_PUBLIC_KEY y LANGFUSE_SECRET_KEY en .env"
        echo "  5. Reinicia: docker compose restart app"
        echo ""
        echo "Ver logs: docker compose logs -f"
        ;;
    2)
        echo -e "${BLUE}Construyendo imagen...${NC}"
        docker compose build
        echo -e "${GREEN}✓ Imagen construida${NC}"
        ;;
    3)
        echo -e "${BLUE}Mostrando logs (Ctrl+C para salir)...${NC}"
        docker compose logs -f
        ;;
    4)
        echo -e "${YELLOW}Deteniendo servicios...${NC}"
        docker compose down
        echo -e "${GREEN}✓ Servicios detenidos${NC}"
        ;;
    5)
        echo -e "${RED}¡ADVERTENCIA! Esto eliminará todos los datos${NC}"
        read -p "¿Estás seguro? (s/n): " -n 1 -r
        echo
        if [[ $REPLY =~ ^[Ss]$ ]]; then
            docker compose down -v --rmi local
            echo -e "${GREEN}✓ Todo limpio${NC}"
        fi
        ;;
    *)
        echo -e "${RED}Opción no válida${NC}"
        exit 1
        ;;
esac
