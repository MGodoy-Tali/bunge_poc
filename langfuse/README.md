# Langfuse Docker Setup para GCP Cloud Run

Configuracion de Docker para desplegar Langfuse con PostgreSQL en Google Cloud Run usando Artifact Registry.

## Estructura

```
langfuse/
├── Dockerfile              # Imagen de Langfuse
├── docker-compose.yml      # Para desarrollo local
├── deploy-gcp.sh          # Script de despliegue a GCP
├── .env.example           # Variables de entorno de ejemplo
└── init-db/
    └── 01-init.sql        # Script de inicializacion de PostgreSQL
```

## Desarrollo Local

1. Copia el archivo de variables de entorno:
```bash
cp .env.example .env
```

2. Edita `.env` con tus valores (especialmente passwords y secrets)

3. Levanta los servicios:
```bash
docker-compose up -d
```

4. Accede a Langfuse en: http://localhost:3000

## Despliegue en GCP Cloud Run

### Prerequisitos

- Google Cloud SDK (`gcloud`) instalado y configurado
- Docker instalado
- Cuenta de GCP con billing habilitado

### Pasos

1. Configura tu proyecto de GCP:
```bash
export GCP_PROJECT_ID=tu-proyecto-id
export GCP_REGION=us-central1  # opcional, default: us-central1
```

2. Ejecuta el script de despliegue:
```bash
./deploy-gcp.sh
```

El script automaticamente:
- Habilita las APIs necesarias (Artifact Registry, Cloud Run, Cloud SQL)
- Crea un repositorio en Artifact Registry
- Construye y sube la imagen Docker
- Crea una instancia de Cloud SQL PostgreSQL
- Despliega Langfuse en Cloud Run

### Opciones del script

```bash
# Despliegue completo
./deploy-gcp.sh

# Solo construir y subir imagen
./deploy-gcp.sh --build-only

# Solo desplegar (requiere SQL_CONNECTION)
export SQL_CONNECTION=proyecto:region:instancia
./deploy-gcp.sh --deploy-only

# Ver ayuda
./deploy-gcp.sh --help
```

## Variables de Entorno Importantes

| Variable | Descripcion | Requerido |
|----------|-------------|-----------|
| `GCP_PROJECT_ID` | ID del proyecto de GCP | Si |
| `POSTGRES_PASSWORD` | Password de PostgreSQL | Si (produccion) |
| `NEXTAUTH_SECRET` | Secreto para autenticacion | Si (produccion) |
| `ENCRYPTION_KEY` | Clave de encriptacion (64 hex chars) | Si (produccion) |

## Seguridad en Produccion

Para produccion, usa **Secret Manager** de GCP para almacenar:
- `POSTGRES_PASSWORD`
- `NEXTAUTH_SECRET`
- `ENCRYPTION_KEY`
- `SALT`

Genera valores seguros:
```bash
# Para NEXTAUTH_SECRET y SALT
openssl rand -base64 32

# Para ENCRYPTION_KEY
openssl rand -hex 32
```

## Costos Estimados

- **Cloud Run**: Pay-per-use, minimo ~$0/mes si no hay trafico
- **Cloud SQL (db-f1-micro)**: ~$10-15/mes
- **Artifact Registry**: ~$0.10/GB almacenamiento

## Troubleshooting

### La imagen no se construye
```bash
# Verifica que Docker este corriendo
docker info

# Verifica autenticacion con Artifact Registry
gcloud auth configure-docker ${GCP_REGION}-docker.pkg.dev
```

### Cloud Run no puede conectar a Cloud SQL
- Verifica que el service account tenga permisos de Cloud SQL Client
- Verifica que la instancia SQL permita conexiones desde Cloud Run
