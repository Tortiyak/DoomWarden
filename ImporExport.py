"""
listas_io.py

Exportación e importación de listas (perfiles + reglas) para JudgeApp.

Se mantienen exportar_lista() e importar_lista() juntas en este mismo
archivo porque ambas dependen del mismo esquema de JSON (FORMATO_VERSION
y la forma del diccionario). Si el formato cambia, solo hay que tocarlo aquí.
"""

import os
import json
import sqlite3
from datetime import datetime
from tkinter import filedialog, messagebox


FORMATO_VERSION = 1


def _ruta_descargas():
    """Carpeta de Descargas del usuario (Windows/Mac/Linux)."""
    return os.path.join(os.path.expanduser("~"), "Downloads")


def exportar_lista(perfil_nombre, limites_db, parent=None):
    """
    Exporta una lista (perfil + reglas).
    Abre el explorador de archivos para elegir dónde guardar el JSON.
    """

    conn = sqlite3.connect(limites_db)
    cursor = conn.cursor()

    cursor.execute(
        "SELECT dias_semana, hora_inicio, hora_fin FROM perfiles WHERE nombre = ?",
        (perfil_nombre,)
    )
    fila_perfil = cursor.fetchone()

    cursor.execute(
        "SELECT target_nombre, limite_minutos, activo, hora_inicio, hora_fin, dias_semana "
        "FROM reglas_perfiles WHERE perfil_nombre = ?",
        (perfil_nombre,)
    )

    reglas = cursor.fetchall()
    conn.close()


    data = {
        "app": "JudgeApp",
        "version": FORMATO_VERSION,
        "tipo": "lista",
        "exportado_en": datetime.now().isoformat(timespec="seconds"),

        "perfil": {
            "nombre": perfil_nombre,
            "dias_semana": fila_perfil[0] if fila_perfil else "0,1,2,3,4,5,6",
            "hora_inicio": fila_perfil[1] if fila_perfil else "00:00",
            "hora_fin": fila_perfil[2] if fila_perfil else "23:59",
        },

        "reglas": [
            {
                "target_nombre": r[0],
                "limite_minutos": r[1],
                "activo": r[2],
                "hora_inicio": r[3],
                "hora_fin": r[4],
                "dias_semana": r[5],
            }
            for r in reglas
        ],
    }


    nombre_archivo = (
        f"JudgeApp_{perfil_nombre}_"
        f"{datetime.now().strftime('%Y%m%d_%H%M')}.json"
    )


    # Explorador para guardar archivo
    ruta_destino = filedialog.asksaveasfilename(
        initialdir=_ruta_descargas(),
        title="Guardar lista de JudgeApp",
        initialfile=nombre_archivo,
        defaultextension=".json",
        filetypes=[
            ("Archivo JSON", "*.json")
        ],
        parent=parent
    )


    # Si pulsa cancelar
    if not ruta_destino:
        return


    try:

        with open(ruta_destino, "w", encoding="utf-8") as f:
            json.dump(
                data,
                f,
                indent=2,
                ensure_ascii=False
            )


        messagebox.showinfo(
            "Exportado",
            f"Lista '{perfil_nombre}' guardada en:\n{ruta_destino}",
            parent=parent
        )


    except OSError as e:

        messagebox.showerror(
            "Error al exportar",
            str(e),
            parent=parent
        )



def importar_lista(limites_db, parent=None):
    """
    Abre un selector de archivo, valida el JSON e inserta/actualiza la lista.
    Devuelve el nombre de la lista importada, o None si se canceló/falló.
    """


    ruta = filedialog.askopenfilename(
        initialdir=_ruta_descargas(),
        title="Selecciona una lista de JudgeApp",
        filetypes=[
            ("Archivo JSON", "*.json")
        ],
        parent=parent
    )


    if not ruta:
        return None



    try:

        with open(
            ruta,
            "r",
            encoding="utf-8"
        ) as f:

            data = json.load(f)


    except (OSError, json.JSONDecodeError) as e:

        messagebox.showerror(
            "Error al importar",
            f"Archivo inválido:\n{e}",
            parent=parent
        )

        return None



    if (
        data.get("app") != "JudgeApp"
        or data.get("tipo") != "lista"
    ):

        messagebox.showerror(
            "Error al importar",
            "Este archivo no es una lista válida de JudgeApp.",
            parent=parent
        )

        return None



    perfil = data.get("perfil", {})

    nombre = perfil.get(
        "nombre",
        "Importada"
    )



    conn = sqlite3.connect(limites_db)
    cursor = conn.cursor()



    cursor.execute(
        "SELECT 1 FROM perfiles WHERE nombre = ?",
        (nombre,)
    )

    existe = cursor.fetchone()



    if existe:

        if not messagebox.askyesno(
            "Lista ya existe",
            f"Ya tienes una lista llamada '{nombre}'.\n"
            "¿Sobrescribir sus reglas con las del archivo?",
            parent=parent
        ):

            conn.close()
            return None



        cursor.execute(
            "DELETE FROM reglas_perfiles WHERE perfil_nombre = ?",
            (nombre,)
        )


        cursor.execute(
            """
            UPDATE perfiles
            SET dias_semana = ?,
                hora_inicio = ?,
                hora_fin = ?
            WHERE nombre = ?
            """,
            (
                perfil.get(
                    "dias_semana",
                    "0,1,2,3,4,5,6"
                ),

                perfil.get(
                    "hora_inicio",
                    "00:00"
                ),

                perfil.get(
                    "hora_fin",
                    "23:59"
                ),

                nombre
            )
        )


    else:


        cursor.execute(
            """
            INSERT INTO perfiles
            (
                nombre,
                activo,
                bloqueado_hasta,
                dias_semana,
                hora_inicio,
                hora_fin
            )

            VALUES (?,0,0,?,?,?)
            """,
            (
                nombre,

                perfil.get(
                    "dias_semana",
                    "0,1,2,3,4,5,6"
                ),

                perfil.get(
                    "hora_inicio",
                    "00:00"
                ),

                perfil.get(
                    "hora_fin",
                    "23:59"
                )
            )
        )



    for regla in data.get("reglas", []):

        cursor.execute(
            """
            INSERT OR REPLACE INTO reglas_perfiles
            (
                perfil_nombre,
                target_nombre,
                limite_minutos,
                activo,
                hora_inicio,
                hora_fin,
                dias_semana
            )

            VALUES (?,?,?,?,?,?,?)
            """,

            (
                nombre,

                regla["target_nombre"],

                regla["limite_minutos"],

                regla.get(
                    "activo",
                    1
                ),

                regla.get(
                    "hora_inicio",
                    "00:00"
                ),

                regla.get(
                    "hora_fin",
                    "23:59"
                ),

                regla.get(
                    "dias_semana",
                    "0,1,2,3,4,5,6"
                )
            )
        )



    conn.commit()
    conn.close()



    messagebox.showinfo(
        "Importado",
        f"Lista '{nombre}' importada correctamente.",
        parent=parent
    )


    return nombre