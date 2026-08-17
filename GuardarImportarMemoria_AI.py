import sqlite3
import os
from datetime import datetime

# Definimos la ruta de la base de datos en la misma carpeta del script
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "memoria_ia.db")


def obtener_conexion():
    """Abre conexión directa con la base de datos SQLite."""
    return sqlite3.connect(DB_PATH)


def inicializar_db():
    """
    Crea la tabla limpia (sin 'id' ni 'razonamiento_ia') 
    y borra automáticamente registros que superen los 7 días.
    """
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        
        # 1. Crear la tabla usando fecha_hora como campo temporal clave
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS historial_peticiones (
                fecha_hora DATETIME DEFAULT CURRENT_TIMESTAMP,
                programa TEXT NOT NULL,
                mensaje_usuario TEXT,
                permitido INTEGER,
                minutos_concedidos INTEGER DEFAULT 0,
                mensaje_ia TEXT
            )
        """)
        
        # 2. Mantenimiento automático: Eliminar datos de más de 7 días
        cursor.execute("""
            DELETE FROM historial_peticiones 
            WHERE fecha_hora < datetime('now', '-7 days')
        """)
        
        conn.commit()


def registrar_peticion(programa: str, mensaje_usuario: str, permitido: bool, 
                       minutos_concedidos: int, mensaje_ia: str):
    """Guarda cada interacción de la IA en la base de datos."""
    inicializar_db()
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO historial_peticiones 
            (fecha_hora, programa, mensaje_usuario, permitido, minutos_concedidos, mensaje_ia)
            VALUES (datetime('now', 'localtime'), ?, ?, ?, ?, ?)
        """, (
            programa, 
            mensaje_usuario, 
            1 if permitido else 0, 
            minutos_concedidos, 
            mensaje_ia
        ))
        conn.commit()
        print(f"[GUARDAR] Registro guardado para '{programa}': {minutos_concedidos} min concedidos.")


def obtener_resumen_memoria(programa: str) -> dict:
    """Calcula y extrae los datos clave para inyectar en el prompt de la IA."""
    inicializar_db()
    with obtener_conexion() as conn:
        cursor = conn.cursor()
        
        # A. Tiempo transcurrido desde la última prórroga concedida (>0 min)
        # Ordenamos directamente por fecha_hora de la más reciente a la más antigua
        cursor.execute("""
            SELECT fecha_hora 
            FROM historial_peticiones 
            WHERE programa = ? AND minutos_concedidos > 0 
            ORDER BY fecha_hora DESC LIMIT 1
        """, (programa,))
        
        ultima_concesion = cursor.fetchone()
        minutos_transcurridos = None
        
        if ultima_concesion:
            fecha_str = ultima_concesion[0]
            try:
                fecha_ult = datetime.strptime(fecha_str, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                fecha_ult = datetime.fromisoformat(fecha_str)
                
            diferencia = datetime.now() - fecha_ult
            minutos_transcurridos = int(diferencia.total_seconds() / 60)
            
        # B. Totales acumulados hoy para este programa
        cursor.execute("""
            SELECT COUNT(*), COALESCE(SUM(minutos_concedidos), 0)
            FROM historial_peticiones 
            WHERE programa = ? AND DATE(fecha_hora) = DATE('now', 'localtime')
        """, (programa,))
        
        datos_hoy = cursor.fetchone()
        
        return {
            "minutos_desde_ultima_concesion": minutos_transcurridos,
            "peticiones_hoy": datos_hoy[0],
            "minutos_totales_hoy": datos_hoy[1]
        }


def obtener_todos_los_datos() -> list:
    """Extrae TODOS los registros guardados en la base de datos como una lista de diccionarios."""
    inicializar_db()
    with obtener_conexion() as conn:
        conn.row_factory = sqlite3.Row  # Devuelve cada fila accesible por nombre de columna
        cursor = conn.cursor()
        
        cursor.execute("SELECT * FROM historial_peticiones ORDER BY fecha_hora DESC")
        filas = cursor.fetchall()
        
        return [dict(fila) for fila in filas]


def importar_lista(programa=None) -> list:
    """Carga los registros de memoria para dejarlos listos para la IA.

    Por ahora solo devuelve una lista de diccionarios: Interfaz decidirá más
    adelante cómo convertir estos datos en contexto para el prompt. Si se
    indica ``programa``, devuelve únicamente los registros de ese programa.
    """
    registros = obtener_todos_los_datos()
    if programa is None:
        return registros

    programa_normalizado = str(programa).lower()
    return [
        registro
        for registro in registros
        if str(registro.get("programa", "")).lower() == programa_normalizado
    ]


# --- DEMOSTRACIÓN DE FUNCIONAMIENTO ---
if __name__ == "__main__":
    print("Inicializando base de datos...")
    inicializar_db()

    # 1. Registrar una petición de prueba
    registrar_peticion(
        programa="chrome.exe",
        mensaje_usuario="Necesito buscar algo rápido",
        permitido=True,
        minutos_concedidos=10,
        mensaje_ia="Vale, 10 minutos y volvemos al trabajo."
    )

    # 2. Consultar métricas
    resumen = obtener_resumen_memoria("chrome.exe")
    print("\n--- RESUMEN PARA PROMPT ---")
    print(resumen)

    # 3. Extraer todos los datos guardados
    print("\n--- EXPORTAR TODOS LOS DATOS ---")
    todos = obtener_todos_los_datos()
    for registro in todos:
        print(registro)
