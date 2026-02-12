#!/bin/bash
set -e

# =============================================================================
# Script de despliegue de Langfuse en Google Cloud Run con Artifact Registry
# =============================================================================

# Colores para output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Configuracion por defecto (pueden ser sobreescritas por variables de entorno)
PROJECT_ID="${GCP_PROJECT_ID:-}"
REGION="${GCP_REGION:-us-central1}"
REPOSITORY_NAME="${ARTIFACT_REPO:-langfuse-repo}"
SERVICE_NAME="${CLOUD_RUN_SERVICE:-langfuse}"
IMAGE_NAME="langfuse"

# Funcion para logging
log_info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

log_success() {
    echo -e "${GREEN}[SUCCESS]${NC} $1"
}

log_warning() {
    echo -e "${YELLOW}[WARNING]${NC} $1"
}

log_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

# Verificar prerequisitos
check_prerequisites() {
    log_info "Verificando prerequisitos..."
    
    if ! command -v gcloud &> /dev/null; then
        log_error "gcloud CLI no esta instalado. Por favor instala Google Cloud SDK."
        exit 1
    fi
    
    if ! command -v docker &> /dev/null; then
        log_error "Docker no esta instalado."
        exit 1
    fi
    
    if [ -z "$PROJECT_ID" ]; then
        log_error "GCP_PROJECT_ID no esta configurado. Ejecuta: export GCP_PROJECT_ID=tu-proyecto"
        exit 1
    fi
    
    log_success "Prerequisitos verificados"
}

# Configurar proyecto de GCP
setup_gcp() {
    log_info "Configurando proyecto GCP: $PROJECT_ID"
    gcloud config set project "$PROJECT_ID"
    
    # Intentar habilitar APIs (puede fallar si no hay permisos)
    if [ "${SKIP_ENABLE_APIS:-false}" = "true" ]; then
        log_warning "Omitiendo habilitacion de APIs (SKIP_ENABLE_APIS=true)"
        log_warning "Asegurate de habilitar manualmente: Artifact Registry, Cloud Run, Cloud SQL Admin"
    else
        log_info "Intentando habilitar APIs necesarias..."
        log_info "Si falla por permisos, habilitalas desde la consola de GCP y ejecuta con SKIP_ENABLE_APIS=true"
        
        if gcloud services enable artifactregistry.googleapis.com run.googleapis.com sqladmin.googleapis.com 2>/dev/null; then
            log_success "APIs habilitadas"
        else
            log_warning "No se pudieron habilitar las APIs automaticamente (posiblemente falta permisos)"
            log_warning "Habilitalas manualmente desde la consola de GCP:"
            log_info "  - https://console.cloud.google.com/apis/library/artifactregistry.googleapis.com"
            log_info "  - https://console.cloud.google.com/apis/library/run.googleapis.com"
            log_info "  - https://console.cloud.google.com/apis/library/sqladmin.googleapis.com"
            echo ""
            read -p "Presiona ENTER cuando las APIs esten habilitadas, o Ctrl+C para cancelar..."
        fi
    fi
}

# Crear repositorio en Artifact Registry
create_artifact_repository() {
    log_info "Creando repositorio en Artifact Registry..."
    
    # Verificar si el repositorio ya existe
    if gcloud artifacts repositories describe "$REPOSITORY_NAME" --location="$REGION" &> /dev/null; then
        log_warning "El repositorio $REPOSITORY_NAME ya existe"
    else
        gcloud artifacts repositories create "$REPOSITORY_NAME" \
            --repository-format=docker \
            --location="$REGION" \
            --description="Repositorio para imagenes de Langfuse"
        log_success "Repositorio creado: $REPOSITORY_NAME"
    fi
    
    # Configurar autenticacion de Docker para Artifact Registry
    log_info "Configurando autenticacion de Docker..."
    gcloud auth configure-docker "$REGION-docker.pkg.dev" --quiet
}

# Construir y subir imagen
build_and_push_image() {
    local IMAGE_TAG="$REGION-docker.pkg.dev/$PROJECT_ID/$REPOSITORY_NAME/$IMAGE_NAME:latest"
    
    log_info "Construyendo imagen Docker..."
    docker build -t "$IMAGE_TAG" .
    
    log_info "Subiendo imagen a Artifact Registry..."
    docker push "$IMAGE_TAG"
    
    log_success "Imagen subida: $IMAGE_TAG"
    echo "$IMAGE_TAG"
}

# Crear instancia de Cloud SQL (PostgreSQL)
create_cloud_sql() {
    local INSTANCE_NAME="${SQL_INSTANCE_NAME:-langfuse-postgres}"
    local DB_NAME="${POSTGRES_DB:-langfuse}"
    local DB_USER="${POSTGRES_USER:-langfuse}"
    local DB_PASSWORD="${POSTGRES_PASSWORD:-$(openssl rand -base64 32)}"
    
    log_info "Creando instancia de Cloud SQL PostgreSQL..."
    
    # Verificar si la instancia ya existe
    if gcloud sql instances describe "$INSTANCE_NAME" &> /dev/null; then
        log_warning "La instancia $INSTANCE_NAME ya existe"
    else
        gcloud sql instances create "$INSTANCE_NAME" \
            --database-version=POSTGRES_16 \
            --tier=db-f1-micro \
            --region="$REGION" \
            --storage-type=SSD \
            --storage-size=10GB \
            --storage-auto-increase \
            --backup-start-time=03:00 \
            --availability-type=zonal
        
        log_success "Instancia Cloud SQL creada: $INSTANCE_NAME"
        
        # Crear base de datos
        gcloud sql databases create "$DB_NAME" --instance="$INSTANCE_NAME"
        
        # Crear usuario
        gcloud sql users create "$DB_USER" \
            --instance="$INSTANCE_NAME" \
            --password="$DB_PASSWORD"
        
        log_success "Base de datos y usuario creados"
        log_info "Password generado para $DB_USER: $DB_PASSWORD"
        log_warning "IMPORTANTE: Guarda esta password en un lugar seguro!"
    fi
    
    # Obtener connection name
    CONNECTION_NAME=$(gcloud sql instances describe "$INSTANCE_NAME" --format='value(connectionName)')
    echo "$CONNECTION_NAME"
}

# Desplegar en Cloud Run
deploy_to_cloud_run() {
    local IMAGE_TAG="$1"
    local SQL_CONNECTION="$2"
    
    log_info "Desplegando en Cloud Run..."
    
    # Variables de entorno necesarias para Langfuse
    # NOTA: Debes configurar estas variables en Secret Manager para produccion
    
    gcloud run deploy "$SERVICE_NAME" \
        --image="$IMAGE_TAG" \
        --region="$REGION" \
        --platform=managed \
        --port=3000 \
        --memory=1Gi \
        --cpu=1 \
        --min-instances=0 \
        --max-instances=3 \
        --timeout=300 \
        --allow-unauthenticated \
        --add-cloudsql-instances="$SQL_CONNECTION" \
        --set-env-vars="NODE_ENV=production" \
        --set-env-vars="DATABASE_URL=postgresql://${POSTGRES_USER:-langfuse}:${POSTGRES_PASSWORD}@localhost/${POSTGRES_DB:-langfuse}?host=/cloudsql/${SQL_CONNECTION}" \
        --set-env-vars="NEXTAUTH_URL=${NEXTAUTH_URL:-https://${SERVICE_NAME}-${PROJECT_ID}.${REGION}.run.app}" \
        --set-env-vars="NEXTAUTH_SECRET=${NEXTAUTH_SECRET:-$(openssl rand -base64 32)}" \
        --set-env-vars="SALT=${SALT:-$(openssl rand -base64 16)}" \
        --set-env-vars="ENCRYPTION_KEY=${ENCRYPTION_KEY:-$(openssl rand -hex 32)}" \
        --set-env-vars="TELEMETRY_ENABLED=true"
    
    # Obtener URL del servicio
    SERVICE_URL=$(gcloud run services describe "$SERVICE_NAME" --region="$REGION" --format='value(status.url)')
    
    log_success "Langfuse desplegado exitosamente!"
    log_info "URL del servicio: $SERVICE_URL"
}

# Funcion principal
main() {
    echo "=============================================="
    echo "  Despliegue de Langfuse en Google Cloud Run"
    echo "=============================================="
    echo ""
    
    check_prerequisites
    setup_gcp
    create_artifact_repository
    
    # Construir y subir imagen
    IMAGE_TAG=$(build_and_push_image)
    
    # Crear Cloud SQL
    SQL_CONNECTION=$(create_cloud_sql)
    
    # Desplegar en Cloud Run
    deploy_to_cloud_run "$IMAGE_TAG" "$SQL_CONNECTION"
    
    echo ""
    echo "=============================================="
    log_success "Despliegue completado!"
    echo "=============================================="
}

# Opciones del script
case "${1:-}" in
    --build-only)
        check_prerequisites
        build_and_push_image
        ;;
    --deploy-only)
        check_prerequisites
        IMAGE_TAG="$REGION-docker.pkg.dev/$PROJECT_ID/$REPOSITORY_NAME/$IMAGE_NAME:latest"
        SQL_CONNECTION="${SQL_CONNECTION:-}"
        if [ -z "$SQL_CONNECTION" ]; then
            log_error "SQL_CONNECTION no esta configurado para --deploy-only"
            exit 1
        fi
        deploy_to_cloud_run "$IMAGE_TAG" "$SQL_CONNECTION"
        ;;
    --help|-h)
        echo "Uso: $0 [OPCION]"
        echo ""
        echo "Opciones:"
        echo "  (sin args)    Ejecutar despliegue completo"
        echo "  --build-only  Solo construir y subir imagen"
        echo "  --deploy-only Solo desplegar (requiere SQL_CONNECTION)"
        echo "  --help        Mostrar esta ayuda"
        echo ""
        echo "Variables de entorno requeridas:"
        echo "  GCP_PROJECT_ID     ID del proyecto de GCP"
        echo ""
        echo "Variables de entorno opcionales:"
        echo "  GCP_REGION         Region de GCP (default: us-central1)"
        echo "  ARTIFACT_REPO      Nombre del repositorio (default: langfuse-repo)"
        echo "  CLOUD_RUN_SERVICE  Nombre del servicio (default: langfuse)"
        echo "  SQL_INSTANCE_NAME  Nombre instancia SQL (default: langfuse-postgres)"
        echo "  POSTGRES_DB        Nombre de la BD (default: langfuse)"
        echo "  POSTGRES_USER      Usuario de BD (default: langfuse)"
        echo "  POSTGRES_PASSWORD  Password de BD (se genera si no existe)"
        echo "  SKIP_ENABLE_APIS   Omitir habilitacion de APIs (default: false)"
        ;;
    *)
        main
        ;;
esac
