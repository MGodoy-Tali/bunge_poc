# Dockerfile para Langfuse - Optimizado para Cloud Run
FROM langfuse/langfuse:latest

# Variables de entorno por defecto para Cloud Run
ENV NODE_ENV=production
ENV PORT=3000

# Cloud Run usa el puerto 8080 por defecto, pero Langfuse usa 3000
EXPOSE 3000

# El entrypoint ya está definido en la imagen base de Langfuse
