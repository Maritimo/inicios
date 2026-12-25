#!/bin/bash

# Asegura que el script se ejecute dentro de la carpeta donde está guardado
cd "$(dirname "$0")" || exit

# Comprueba si es un repositorio de Git válido
if [ ! -d ".git" ]; then
  echo "Error: Esta carpeta no es un repositorio de Git."
  exit 1
fi

# Pide un mensaje para el commit (si pulsas Enter vacío, usa la fecha y hora)
read -p "Mensaje del cambio (Enter para usar fecha actual): " mensaje
if [ -z "$mensaje" ]; then
  mensaje="Actualización $(date '+%Y-%m-%d %H:%M')"
fi

# Añade, guarda, sincroniza y sube
git add .
git commit -m "$mensaje"
git pull origin main --allow-unrelated-histories --no-rebase
git push origin main

echo "Proceso terminado."
