import os
import requests

# 1. Configurar la NUEVA ruta exacta en tu máquina
# Ahora apunta a la subcarpeta Warden dentro de Warden
ruta_carpeta = r"C:\DoomWarde_prueva_Loops\Warden\Warden"

# Creamos la carpeta (y subcarpetas) automáticamente por si no existen
os.makedirs(ruta_carpeta, exist_ok=True) 

# El archivo .py que vamos a modificar en la nueva ubicación
ruta_archivo_py = os.path.join(ruta_carpeta, "datos_github.py")

# Si el archivo no existe, le ponemos una estructura básica de Python
if not os.path.exists(ruta_archivo_py):
    with open(ruta_archivo_py, "w", encoding="utf-8") as f:
        f.write("# Archivo generado y modificado por la API de GitHub\n")
        f.write("repositorios_guardados = []\n\n")
    print(f"[!] Se creó el archivo base en: {ruta_archivo_py}")

# 2. Configurar la API
GITHUB_TOKEN = "" 
headers = {"Accept": "application/vnd.github+json"}
if GITHUB_TOKEN:
    headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"

def inyectar_codigo_en_py(nombre_repo, descripcion, lenguaje):
    """Abre el archivo .py local y le inyecta una nueva línea de código."""
    # Limpiamos textos para evitar errores de sintaxis en el .py generado
    desc_limpia = str(descripcion).replace('"', "'").replace('\n', ' ')
    
    # Código Python real que se inyectará
    nuevo_codigo = (
        f'repositorios_guardados.append({{'
        f'"repo": "{nombre_repo}", '
        f'"lenguaje": "{lenguaje}", '
        f'"desc": "{desc_limpia}"'
        f'}})\n'
    )
    
    # Escribimos al final del archivo sin borrar lo anterior ("a" = append)
    with open(ruta_archivo_py, "a", encoding="utf-8") as f:
        f.write(nuevo_codigo)
        
    print(f"[+] ¡Éxito! Archivo modificado. Revisa: {ruta_archivo_py}")

# 3. Bucle interactivo
while True:
    print("\n" + "="*50)
    usuario_repo = input("Busca 'usuario/repositorio' (ej. microsoft/vscode) o escribe 'salir': ")
    
    if usuario_repo.lower() == 'salir':
        print("Cerrando Warden...")
        break

    # Petición a GitHub
    url = f"https://api.github.com/repos/{usuario_repo}"
    respuesta = requests.get(url, headers=headers)

    # Procesar respuesta
    if respuesta.status_code == 200:
        datos = respuesta.json()
        repo_name = datos.get("name")
        desc = datos.get("description", "Sin descripción")
        lang = datos.get("language", "None")
        
        print(f"\n-> GitHub encontró: {repo_name} ({lang})")
        
        confirmar = input(f"¿Quieres inyectar estos datos en tu archivo .py local? (s/n): ")
        if confirmar.lower() == 's':
            inyectar_codigo_en_py(repo_name, desc, lang)
            
    else:
        print(f"Error ({respuesta.status_code}): No se pudo obtener la información de GitHub.")