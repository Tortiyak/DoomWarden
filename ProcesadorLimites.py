import sqlite3
import os

# Obtiene la ruta absoluta de la carpeta donde vive este script
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Rutas completas y seguras para las bases de datos
DB_ORIGEN = os.path.join(BASE_DIR, "limites.db")
DB_DESTINO = os.path.join(BASE_DIR, "limites_activos.db")

def crear_db_destino(conn):
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS limites_activos (
            programa TEXT PRIMARY KEY,
            minutos_max INTEGER NOT NULL,
            hora_inicio TEXT NOT NULL,
            hora_fin TEXT NOT NULL,
            dias_semana TEXT NOT NULL,
            prorroga INTEGER DEFAULT 0
        )
    """)
    columnas = {fila[1] for fila in cur.execute("PRAGMA table_info(limites_activos)")}
    # Migración de una tabla creada por versiones antiguas de la negociación.
    # Guardian siempre lee minutos_max, no minutos_concedidos.
    if "minutos_max" not in columnas:
        cur.execute("ALTER TABLE limites_activos ADD COLUMN minutos_max INTEGER")
        if "minutos_concedidos" in columnas:
            cur.execute("""
                UPDATE limites_activos
                SET minutos_max = COALESCE(minutos_max, minutos_concedidos, 0)
            """)
        columnas.add("minutos_max")
    if "prorroga" not in columnas:
        cur.execute("ALTER TABLE limites_activos ADD COLUMN prorroga INTEGER DEFAULT 0")

    # Guardamos las prórrogas antes de regenerar las reglas. La interfaz llama
    # a actualizar_limites justo después de conceder una, así que borrarlas aquí
    # hacía que la prórroga desapareciera inmediatamente.
    prorrogas = {
        str(programa).lower(): int(prorroga or 0)
        for programa, prorroga in cur.execute(
            "SELECT programa, prorroga FROM limites_activos"
        )
    }
    cur.execute("DELETE FROM limites_activos")
    conn.commit()
    return prorrogas

def actualizar_limites():
    if not os.path.exists(DB_ORIGEN):
        raise FileNotFoundError(f"No se encontró la base de datos de origen en: {DB_ORIGEN}")

    # Conexión a la base de datos de la interfaz
    origen = sqlite3.connect(DB_ORIGEN)
    origen.row_factory = sqlite3.Row

    # Conexión a la base de datos ligera para el bloqueador/servicio
    destino = sqlite3.connect(DB_DESTINO)
    prorrogas_existentes = crear_db_destino(destino)

    c1 = origen.cursor()
    c2 = destino.cursor()

    # Consulta adaptada a los nombres reales de las tablas en Interfaz.py
    consulta = """
    SELECT
        rl.target_nombre AS programa,
        rl.limite_minutos AS minutos_max,
        COALESCE(rl.hora_inicio, p.hora_inicio, '00:00') AS hora_inicio,
        COALESCE(rl.hora_fin, p.hora_fin, '23:59') AS hora_fin,
        COALESCE(rl.dias_semana, p.dias_semana, '0,1,2,3,4,5,6') AS dias_semana
    FROM reglas_perfiles rl
    JOIN perfiles p
        ON rl.perfil_nombre = p.nombre
    WHERE
        rl.activo = 1
        AND p.activo = 1
    """

    reglas = {}

    try:
        for fila in c1.execute(consulta):
            programa = fila["programa"]

            # Si el programa no está guardado o encontramos un límite más restrictivo (menor tiempo), lo actualizamos
            if programa not in reglas:
                reglas[programa] = dict(fila)
            else:
                if fila["minutos_max"] < reglas[programa]["minutos_max"]:
                    reglas[programa] = dict(fila)
    except sqlite3.OperationalError as e:
        print(f"⚠️ Error al consultar la base de datos: {e}")
        origen.close()
        destino.close()
        return

    # Insertar reglas procesadas en la base de datos de destino
    for r in reglas.values():
        c2.execute("""
            INSERT INTO limites_activos (programa, minutos_max, hora_inicio, hora_fin, dias_semana, prorroga)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            r["programa"],
            r["minutos_max"],
            r["hora_inicio"],
            r["hora_fin"],
            r["dias_semana"],
            prorrogas_existentes.get(str(r["programa"]).lower(), 0)
        ))

    destino.commit()
    origen.close()
    destino.close()
    print("✅ Base de datos de límites activos actualizada correctamente.")

if __name__ == "__main__":
    actualizar_limites()
