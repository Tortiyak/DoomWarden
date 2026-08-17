import re
import json
import os
import sys
import time
import ctypes
import sqlite3
import threading
import subprocess
from datetime import datetime, timedelta
from ctypes import wintypes

import win32gui
import win32process
import psutil

from plyer import notification

try:
    import uiautomation as auto
    auto.SetGlobalSearchTimeout(0.3)  # no bloquear más de 300ms si no encuentra el control
    UIA_DISPONIBLE = True
except ImportError:
    UIA_DISPONIBLE = False
    print("⚠️ 'uiautomation' no está instalado (pip install uiautomation). "
          "Guardian usará el título de la ventana para adivinar la web, que es menos fiable.")

# ============================================================
#  CONFIGURACIÓN GLOBAL
# ============================================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_FILE_DIA = os.path.join(BASE_DIR, "judgeapp.db")
DB_FILE_HORAS = os.path.join(BASE_DIR, "judgeapp_horas.db")
DB_LIMITES = os.path.join(BASE_DIR, "limites_activos.db")
ESTADO_FILE = os.path.join(BASE_DIR, "estado_usuario.json")
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
INTERFAZ_SCRIPT = os.path.join(BASE_DIR, "Interfaz.py")
PYTHON_EXE = sys.executable

# 🔔 Ventana de detección (en segundos) para los avisos de tiempo.
# Como _evaluar_interceptacion se puede llamar varias veces por segundo
# (evento de cambio de foco + cronómetro de fondo), un aviso de "10 minutos"
# no se compara contra el segundo exacto 600, sino contra un rango:
# entre (600 - VENTANA_AVISO_SEGUNDOS) y 600 segundos restantes. Así no nos
# lo saltamos por redondeo, y el set de avisos_emitidos evita que se repita
# dentro de esa misma ventana (o después).
VENTANA_AVISO_SEGUNDOS = 10

NAVEGADORES = ["chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe"]

user32 = ctypes.windll.user32
ole32 = ctypes.windll.ole32

EVENT_SYSTEM_FOREGROUND = 0x0003
WINEVENT_OUTOFCONTEXT = 0x0000
WM_CLOSE = 0x0010  # 🔥 Señal de Windows para cerrar ventana

WinEventProcType = ctypes.WINFUNCTYPE(
    None,
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.HWND,
    wintypes.LONG,
    wintypes.LONG,
    wintypes.DWORD,
    wintypes.DWORD
)





# ============================================================
#  AVISOS DE TIEMPO (avisos_minutos DESDE config.json)
# ============================================================
def obtener_avisos_minutos():
    """Lee 'avisos_minutos' de config.json: lista de minutos ANTES del
    límite en los que se quiere avisar al usuario (ej. [10, 5, 123] =
    avisar cuando falten 123 min, cuando falten 10 min y cuando falten 5).

    Devuelve una lista de enteros positivos, sin duplicados y ordenada de
    mayor a menor. Nunca lanza excepción hacia fuera: si el archivo no
    existe o está mal formado, simplemente no hay avisos ese ciclo (esto
    NUNCA debe poder afectar al cierre de ventanas al superar el límite,
    que es una función totalmente aparte)."""
    if not os.path.exists(CONFIG_FILE):
        return []
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        crudos = cfg.get("avisos_minutos", [])
        if not isinstance(crudos, list):
            return []
        avisos = set()
        for v in crudos:
            try:
                m = int(v)
                if m > 0:
                    avisos.add(m)
            except (ValueError, TypeError):
                pass
        return sorted(avisos, reverse=True)
    except Exception as e:
        print(f"⚠️ No se pudo leer 'avisos_minutos' de config.json: {e}")
        return []


# ============================================================
#  LECTURA DE LÍMITES DESDE BASE DE DATOS
# ============================================================
def obtener_limites_activos():
    """Lee la base de datos y calcula el límite total (Límite Base + Prórroga)."""
    limites = {}
    if os.path.exists(DB_LIMITES):
        try:
            conn = sqlite3.connect(DB_LIMITES, timeout=2)
            cursor = conn.cursor()

            # La base puede contener tablas auxiliares (por ejemplo, el
            # control del reseteo diario). Nunca debemos leer "la primera".
            cursor.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                ("limites_activos",),
            )

            if cursor.fetchone():
                tabla_objetivo = "limites_activos"
                
                # Aseguramos que exista la columna 'prorroga' (minutos extra concedidos por la IA)
                try:
                    cursor.execute(f"ALTER TABLE '{tabla_objetivo}' ADD COLUMN prorroga INTEGER DEFAULT 0")
                    conn.commit()
                except sqlite3.OperationalError:
                    pass

                # Leemos por NOMBRE de columna, no por posición: 'prorroga' se añadió
                # al final con ALTER TABLE, así que fila[2] es en realidad 'hora_inicio',
                # no la prórroga (bug anterior: la prórroga nunca se leía de verdad).
                cursor.execute(f"SELECT programa, minutos_max, prorroga FROM '{tabla_objetivo}'")
                for programa, minutos_max, prorroga in cursor.fetchall():
                    nombre_app = str(programa).lower().strip()

                    # --- Manejo a prueba de errores para el límite base ---
                    limite_base = 0
                    val_base = minutos_max
                    if isinstance(val_base, int):
                        limite_base = val_base
                    elif isinstance(val_base, str):
                        if ":" in val_base:  # Si viene como "01:30" o "00:00"
                            partes = val_base.split(":")
                            try:
                                # Convierte "01:30" a 90 minutos
                                limite_base = int(partes[0]) * 60 + int(partes[1])
                            except ValueError:
                                pass
                        else:
                            try:
                                limite_base = int(val_base)
                            except ValueError:
                                pass

                    # --- Manejo a prueba de errores para la prórroga ---
                    prorroga_val = 0
                    if prorroga is not None:
                        if isinstance(prorroga, int):
                            prorroga_val = prorroga
                        elif isinstance(prorroga, str):
                            try:
                                prorroga_val = int(prorroga)
                            except ValueError:
                                pass

                    # EL LÍMITE TOTAL ES BASE + PRÓRROGA
                    limites[nombre_app] = limite_base + prorroga_val
            conn.close()
        except Exception as e:
            print(f"Error leyendo DB de límites: {e}")
            
    return limites


def resetear_prorrogas_diarias(fecha_logica=None):
    """Pone a 0 la columna 'prorroga' de todas las reglas al cambiar de día
    lógico.

    Guarda en ``limites_activos.db`` la fecha lógica del último reseteo. Así
    funciona tanto si Guardian estaba abierto a las 06:00 como si se inicia
    después de ese momento, y solo se ejecuta una vez por día lógico.
    """
    if fecha_logica is None:
        fecha_logica, _ = obtener_fecha_y_hora_logica()

    if not os.path.exists(DB_LIMITES):
        return

    try:
        with sqlite3.connect(DB_LIMITES, timeout=2) as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                ("limites_activos",),
            )
            if cursor.fetchone() is None:
                print("[ADVERTENCIA] No existe la tabla 'limites_activos'; no se resetearon prorrogas.")
                return

            columnas = {
                fila[1] for fila in cursor.execute("PRAGMA table_info(limites_activos)")
            }
            if "prorroga" not in columnas:
                cursor.execute(
                    "ALTER TABLE limites_activos ADD COLUMN prorroga INTEGER DEFAULT 0"
                )

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS control_prorrogas_diarias (
                    clave TEXT PRIMARY KEY,
                    fecha_logica TEXT NOT NULL
                )
            """)
            cursor.execute(
                "SELECT fecha_logica FROM control_prorrogas_diarias WHERE clave = ?",
                ("ultimo_reseteo",),
            )
            ultimo_reseteo = cursor.fetchone()
            if ultimo_reseteo and ultimo_reseteo[0] == fecha_logica:
                return

            cursor.execute(
                "UPDATE limites_activos SET prorroga = 0 WHERE COALESCE(prorroga, 0) <> 0"
            )
            prorrogas_reseteadas = cursor.rowcount

            if ultimo_reseteo:
                cursor.execute(
                    "UPDATE control_prorrogas_diarias SET fecha_logica = ? WHERE clave = ?",
                    (fecha_logica, "ultimo_reseteo"),
                )
            else:
                cursor.execute(
                    "INSERT INTO control_prorrogas_diarias (clave, fecha_logica) VALUES (?, ?)",
                    ("ultimo_reseteo", fecha_logica),
                )

        print(
            f"[RESET PRORROGAS] Dia logico {fecha_logica}: "
            f"({prorrogas_reseteadas} reglas)."
        )
    except Exception as e:
        # Solo ASCII: incluso una consola Windows CP1252 debe poder registrar
        # el fallo sin lanzar otra excepción desde este manejador.
        print(f"[ADVERTENCIA] No se pudieron resetear las prorrogas diarias: {e}")

def rellenar_dias_vacios(fecha_hoy_logica_str):
    """
    Lee directamente judgeapp.db. Busca la última tabla creada, 
    y si faltan días hasta 'fecha_hoy_logica', los rellena.
    """
    if not os.path.exists(DB_FILE_DIA):
        return

    try:
        conn = sqlite3.connect(DB_FILE_DIA, timeout=5)
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tablas = [row[0] for row in cursor.fetchall()]
        conn.close()

        fechas_db = []
        for t in tablas:
            t_clean = t.replace('"', '')
            try:
                # Validar que el formato de la tabla sea DD-MM-YYYY
                if len(t_clean.split('-')) == 3:
                    dt = datetime.strptime(t_clean, "%d-%m-%Y")
                    fechas_db.append(dt)
            except ValueError:
                pass

        if not fechas_db:
            return  # Si la DB está vacía, no hay nada que rellenar

        ultima_fecha_dt = max(fechas_db)
        fecha_hoy_dt = datetime.strptime(fecha_hoy_logica_str, "%d-%m-%Y")

        # Empezamos a rellenar desde el día siguiente a la última fecha guardada
        dia_evaluar = ultima_fecha_dt + timedelta(days=1)
        
        while dia_evaluar < fecha_hoy_dt:
            fecha_vacia = dia_evaluar.strftime("%d-%m-%Y")
            print(f"📅 [Hueco Detectado en DB] Creando tabla fantasma para el día: {fecha_vacia}")
            asegurar_tabla_dia(fecha_vacia)
            dia_evaluar += timedelta(days=1)

    except Exception as e:
        print(f"⚠️ Error revisando la BD para rellenar huecos: {e}")

# ============================================================
#  BASE DE DATOS Y LIMPIEZA DE 30 DÍAS
# ============================================================
def limpiar_tablas_antiguas(conn):
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tablas = [row[0] for row in cursor.fetchall()]

        fecha_limite = datetime.now() - timedelta(days=30)

        for tabla in tablas:
            fecha_str = tabla.replace('"', '').split("_")[0]
            try:
                fecha_dt = datetime.strptime(fecha_str, "%d-%m-%Y")
                if fecha_dt < fecha_limite:
                    cursor.execute(f'DROP TABLE IF EXISTS "{tabla}"')
                    print(f"🗑️ Tabla purgada (+30 días): {tabla}")
            except ValueError:
                pass
        conn.commit()
    except Exception as e:
        pass

def inicializar_db():
    os.makedirs(BASE_DIR, exist_ok=True)
    
    conn_dia = sqlite3.connect(DB_FILE_DIA)
    limpiar_tablas_antiguas(conn_dia)
    conn_dia.close()

    conn_horas = sqlite3.connect(DB_FILE_HORAS)
    limpiar_tablas_antiguas(conn_horas)
    conn_horas.close()

def asegurar_tabla_dia(fecha_logica):
    """Crea (si no existe) la tabla del día en judgeapp.db, aunque todavía no haya
    ni un segundo de uso registrado.

    Esto es la señal que usa Interfaz.py para saber si un día estuvo
    MONITORIZADO: tabla presente = Guardian corrió ese día (aunque acabe en
    0 minutos reales), tabla ausente = Guardian ni estaba instalado/corriendo
    ese día. Sin esto, un día en blanco solo generaba tabla en cuanto había
    la primera app en primer plano, así que un día "vacío de verdad" podía
    confundirse con un día anterior a la instalación.
    """
    try:
        conn = sqlite3.connect(DB_FILE_DIA, timeout=5)
        cursor = conn.cursor()
        tabla_dia = f'"{fecha_logica}"'
        cursor.execute(f'''
            CREATE TABLE IF NOT EXISTS {tabla_dia} (
                app_nombre TEXT PRIMARY KEY,
                minutos INTEGER DEFAULT 0,
                segundos INTEGER DEFAULT 0,
                es_web INTEGER DEFAULT 0
            )
        ''')
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"⚠️ No se pudo asegurar la tabla del día {fecha_logica}: {e}")


def obtener_fecha_y_hora_logica(dt=None):
    if dt is None:
        dt = datetime.now()
    if dt.hour < 6:
        dt_logico = dt - timedelta(days=1)
    else:
        dt_logico = dt
    
    fecha_str = dt_logico.strftime("%d-%m-%Y")
    hora_str = f"{dt.hour:02d}"
    return fecha_str, hora_str

def guardar_progreso_db(fecha_logica, hora_actual, apps_dia, apps_hora):
    try:
        conn_dia = sqlite3.connect(DB_FILE_DIA, timeout=5)
        cursor_dia = conn_dia.cursor()
        tabla_dia = f'"{fecha_logica}"'

        cursor_dia.execute(f'''
            CREATE TABLE IF NOT EXISTS {tabla_dia} (
                app_nombre TEXT PRIMARY KEY,
                minutos INTEGER DEFAULT 0,
                segundos INTEGER DEFAULT 0,
                es_web INTEGER DEFAULT 0
            )
        ''')
        
        try: cursor_dia.execute(f'ALTER TABLE {tabla_dia} ADD COLUMN es_web INTEGER DEFAULT 0')
        except sqlite3.OperationalError: pass 

        for app, info in apps_dia.items():
            segs = info.get("segundos", 0) if isinstance(info, dict) else info
            es_web = info.get("es_web", 0) if isinstance(info, dict) else 0
            mins = segs // 60
            
            cursor_dia.execute(f'''
                INSERT INTO {tabla_dia} (app_nombre, minutos, segundos, es_web)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(app_nombre) DO UPDATE SET
                    minutos = excluded.minutos,
                    segundos = excluded.segundos,
                    es_web = excluded.es_web
            ''', (app, mins, segs, es_web))

        limpiar_tablas_antiguas(conn_dia)
        conn_dia.commit()
        conn_dia.close()

        conn_horas = sqlite3.connect(DB_FILE_HORAS, timeout=5)
        cursor_horas = conn_horas.cursor()
        tabla_hora = f'"{fecha_logica}_{hora_actual}"'

        cursor_horas.execute(f'''
            CREATE TABLE IF NOT EXISTS {tabla_hora} (
                app_nombre TEXT PRIMARY KEY,
                minutos INTEGER DEFAULT 0,
                segundos INTEGER DEFAULT 0,
                es_web INTEGER DEFAULT 0
            )
        ''')
        
        try: cursor_horas.execute(f'ALTER TABLE {tabla_hora} ADD COLUMN es_web INTEGER DEFAULT 0')
        except sqlite3.OperationalError: pass 

        for app, info in apps_hora.items():
            segs = info.get("segundos", 0) if isinstance(info, dict) else info
            es_web = info.get("es_web", 0) if isinstance(info, dict) else 0
            mins = segs // 60
            
            cursor_horas.execute(f'''
                INSERT INTO {tabla_hora} (app_nombre, minutos, segundos, es_web)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(app_nombre) DO UPDATE SET
                    minutos = excluded.minutos,
                    segundos = excluded.segundos,
                    es_web = excluded.es_web
            ''', (app, mins, segs, es_web))

        limpiar_tablas_antiguas(conn_horas)
        conn_horas.commit()
        conn_horas.close()

    except Exception as e:
        pass

def cargar_estado():
    # El JSON ahora SOLO sirve para que el contador de segundos sobreviva si reinicias el PC
    fecha_hoy, hora_actual = obtener_fecha_y_hora_logica()
    if not os.path.exists(ESTADO_FILE):
        return {
            "desglose_apps": {},
            "uso_por_hora": {},
            "fecha_actual": fecha_hoy,
            "hora_actual_memoria": hora_actual,
            "avisos_emitidos": []  # 🔔 avisos de tiempo ya disparados hoy: [[fecha, target, aviso_min], ...]
        }
    try:
        with open(ESTADO_FILE, "r", encoding="utf-8") as f:
            estado = json.load(f)
            if estado.get("fecha_actual") != fecha_hoy:
                estado["desglose_apps"] = {}
                estado["uso_por_hora"] = {}
                estado["fecha_actual"] = fecha_hoy
                estado["avisos_emitidos"] = []  # 🔔 nuevo día lógico -> avisos limpios
            if estado.get("hora_actual_memoria") != hora_actual:
                estado["hora_actual_memoria"] = hora_actual
            estado.setdefault("avisos_emitidos", [])
            return estado
    except Exception:
        return {
            "fecha_actual": fecha_hoy,
            "hora_actual_memoria": hora_actual,
            "desglose_apps": {},
            "uso_por_hora": {},
            "avisos_emitidos": []
        }

def guardar_estado(estado_memoria):
    os.makedirs(BASE_DIR, exist_ok=True)
    estado_disco = cargar_estado()
    fecha_hoy, hora_actual = obtener_fecha_y_hora_logica()
    estado_disco["fecha_actual"] = estado_memoria.get("fecha_actual", fecha_hoy)
    estado_disco["hora_actual_memoria"] = estado_memoria.get("hora_actual_memoria", hora_actual)
    estado_disco["desglose_apps"] = estado_memoria.get("desglose_apps", {})
    estado_disco["uso_por_hora"] = estado_memoria.get("uso_por_hora", {})
    estado_disco["avisos_emitidos"] = estado_memoria.get("avisos_emitidos", [])  # 🔔 persistimos avisos ya dados

    with open(ESTADO_FILE, "w", encoding="utf-8") as f:
        json.dump(estado_disco, f, indent=4, ensure_ascii=False)


# ============================================================
#  INSPECCIÓN DE VENTANAS Y ANÁLISIS DINÁMICO DE WEBS
# ============================================================
def obtener_ventana_activa():
    try:
        hwnd = win32gui.GetForegroundWindow()  # 🔥 Obtenemos el ID de la ventana
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        titulo = win32gui.GetWindowText(hwnd).lower()
        nombre_proceso = psutil.Process(pid).name().lower()
        return hwnd, pid, nombre_proceso, titulo # 🔥 Añadimos hwnd al return
    except Exception:
        return None, None, None, None # 🔥 Añadimos un None extra

def extraer_sitio_web_dinamico(titulo_ventana):
    texto = titulo_ventana.lower().strip()
    sufijos = [r" - google chrome$", r" - microsoft edge$", r" - brave$", r" — mozilla firefox$", r" - opera$"]
    for sufijo in sufijos:
        texto = re.sub(sufijo, "", texto, flags=re.IGNORECASE)

    patron_dominio = r'(?:https?://)?(?:www\.)?([a-zA-Z0-9-]+)\.(?:com|es|org|net|io|co|dev|ai|tv|app|me|edu)'
    match = re.search(patron_dominio, texto)
    if match:
        return match.group(1)

    partes = re.split(r'[-|•/—]', texto)
    for parte in partes:
        limpia = parte.strip()
        if limpia:
            palabra = re.sub(r'[^a-zA-Z0-9]', '', limpia.split()[0])
            if len(palabra) > 2 and palabra not in ["nueva", "pestaña", "new", "tab", "inicio"]:
                return palabra

    return "navegador_web"

_cache_url = {}  # hwnd -> (timestamp, url) — evita golpear UIA en cada segundo del cronómetro
_CACHE_URL_TTL = 2  # segundos que reutilizamos la última URL leída para esa ventana

def obtener_url_navegador(hwnd):
    """Lee la URL real de la barra de direcciones vía UI Automation de Windows.
    Se cachea un par de segundos por ventana para no golpear UIA en cada tick.
    Devuelve None si UIA no está disponible o no se encuentra el control — en
    ese caso el llamador debe caer al método antiguo basado en el título."""
    if not UIA_DISPONIBLE or not hwnd:
        return None

    ahora = time.time()
    cacheado = _cache_url.get(hwnd)
    if cacheado and (ahora - cacheado[0]) < _CACHE_URL_TTL:
        return cacheado[1]

    url = None
    try:
        ventana = auto.ControlFromHandle(hwnd)
        barra = ventana.EditControl(searchDepth=20, NameRegex=r"(?i)(address|dirección|search)")
        if barra.Exists(0, 0):
            url = barra.GetValuePattern().Value
    except Exception:
        url = None

    _cache_url[hwnd] = (ahora, url)
    if len(_cache_url) > 50:  # limpieza ocasional para no acumular hwnds de ventanas ya cerradas
        limite = ahora - (_CACHE_URL_TTL * 10)
        for k in [k for k, v in _cache_url.items() if v[0] < limite]:
            del _cache_url[k]

    return url


def extraer_dominio_base(url_o_texto):
    """De una URL completa se queda con el dominio 'base' (registrable):
    quita protocolo, ruta, query, puerto y 'www.', y recorta a las 2 últimas
    partes -> "youtube.com" sigue siendo "youtube.com", "chat.gemini.com"
    pasa a "gemini.com", "lichess.org" se queda igual."""
    if not url_o_texto:
        return None
    texto = url_o_texto.lower().strip()
    texto = re.sub(r'^[a-z][a-z0-9+.-]*://', '', texto)  # quita "https://", "chrome://", etc.
    texto = texto.split('/')[0].split('?')[0].split(':')[0]
    if texto.startswith('www.'):
        texto = texto[4:]

    partes = [p for p in texto.split('.') if p]
    if len(partes) < 2:
        return None  # no parece un dominio válido (ej. "localhost", "newtab")
    return '.'.join(partes[-2:])


def analizar_ventana_activa(hwnd, nombre_proceso, titulo_ventana):
    proceso_lower = nombre_proceso.lower()
    if proceso_lower in NAVEGADORES:
        # 1) Intentamos la URL real de la barra de direcciones (fiable: youtube.com,
        #    chat.gemini.com -> gemini.com, lichess.org...). 2) Si falla, caemos al
        #    título de la ventana como hacíamos antes (menos fiable, pero mejor que nada).
        url = obtener_url_navegador(hwnd)
        sitio = extraer_dominio_base(url) if url else None
        if not sitio:
            sitio = extraer_sitio_web_dinamico(titulo_ventana)
        return proceso_lower, sitio
    return proceso_lower, None


# ============================================================
#  MOTOR GUARDIÁN
# ============================================================
class GuardianEngine:
    def __init__(self):
        inicializar_db()
        self.proceso_interfaz = None
        self.estado = cargar_estado()
        self.ticks_para_guardado = 0
        self.win_event_proc = WinEventProcType(self._on_foreground_change)

        # 🔔 Avisos de tiempo ya disparados hoy: set de tuplas (fecha, target, aviso_min).
        # Se reconstruye desde el estado guardado en disco para que, si Guardian se
        # reinicia a media tarde, NO se repitan avisos que ya se habían dado hoy.
        self.avisos_emitidos = set(
            tuple(item) for item in self.estado.get("avisos_emitidos", [])
            if isinstance(item, (list, tuple)) and len(item) == 3
        )

        # Marcamos el día de hoy como "monitorizado" desde ya
        fecha_hoy, _ = obtener_fecha_y_hora_logica()

        # También se comprueba al arrancar: si el PC/Guardian estaba apagado
        # durante las 06:00, la base conserva la última fecha y se resetea aquí.
        resetear_prorrogas_diarias(fecha_hoy)

        # 🔥 NUEVO: Rellenamos los huecos de días anteriores en los que el PC estuvo apagado
        rellenar_dias_vacios(fecha_hoy)
        
        # Aseguramos la tabla de hoy
        asegurar_tabla_dia(fecha_hoy)

    def _sincronizar_avisos_en_estado(self):
        """Vuelca self.avisos_emitidos (set en memoria) a self.estado para que
        el próximo guardar_estado() lo escriba a disco. Se llama solo cuando
        cambia algo, no en cada tick."""
        self.estado["avisos_emitidos"] = [list(clave) for clave in self.avisos_emitidos]

    def _emitir_aviso(self, target_evaluar, aviso_min, segundos_restantes):
        """Envía una alerta emergente y la registra en consola."""
        mensaje_consola = (f"⏰ [Aviso de tiempo] '{target_evaluar}': quedan ~{aviso_min} min "
                           f"({segundos_restantes}s) para el límite.")
        print(mensaje_consola)

        titulo = "Limite de tiempo cerca"
        mensaje = f"A {target_evaluar} le quedan solo {aviso_min} minutos."

        # Notificación de escritorio directa mediante plyer (sin PowerShell).
        try:
            notification.notify(
                title=titulo,
                message=mensaje,
                app_name="JudgeApp",
                timeout=8
            )
        except Exception as e:
            print(f"⚠️ Error enviando notificación de escritorio: {e}")

    def _comprobar_avisos_tiempo(self, target_evaluar, minutos_max, segundos_actuales, fecha_hoy):
        """Compara el tiempo restante de 'target_evaluar' contra cada aviso
        configurado en avisos_minutos (minutos ANTES del límite) y dispara
        el aviso la PRIMERA vez que el tiempo restante cae dentro de su
        ventana de detección.

        Ejemplo con avisos_minutos = [10, 5] y VENTANA_AVISO_SEGUNDOS = 10:
        el aviso de "10 minutos" salta la primera vez que el tiempo restante
        está entre 9:50 y 10:00 (entre 590 y 600 segundos restantes) — igual
        que tu ejemplo de "revisa cada 10s, entre que faltan 10 min y 9:50".

        La deduplicación real la hace self.avisos_emitidos: la clave
        (fecha_hoy, target_evaluar, aviso_min) solo se dispara una vez por
        día lógico, aunque esta función se llame varias veces dentro de la
        misma ventana (evento de foco + cronómetro pueden llamarla en el
        mismo segundo)."""
        if not minutos_max or minutos_max <= 0:
            return

        segundos_max = minutos_max * 60
        segundos_restantes = segundos_max - segundos_actuales
        if segundos_restantes <= 0:
            return  # ya está en o por encima del límite; eso lo gestiona el cierre de ventana

        huso_cambiado = False
        for aviso_min in obtener_avisos_minutos():
            objetivo_segundos = aviso_min * 60

            # Un aviso mayor que el propio límite nunca podría cumplirse para
            # esta app (nunca habrá "quedan 123 min" si el límite son 60).
            if objetivo_segundos > segundos_max:
                continue

            limite_inferior = objetivo_segundos - VENTANA_AVISO_SEGUNDOS

            if limite_inferior <= segundos_restantes <= objetivo_segundos:
                clave = (fecha_hoy, target_evaluar, aviso_min)
                if clave in self.avisos_emitidos:
                    continue  # ya se avisó hoy de este umbral para esta app
                self.avisos_emitidos.add(clave)
                huso_cambiado = True
                self._emitir_aviso(target_evaluar, aviso_min, segundos_restantes)

        if huso_cambiado:
            # Persistimos ya mismo (no esperamos al guardado periódico de 10s):
            # un aviso es un evento raro, y así sobrevive a un cierre/reinicio
            # de Guardian justo después de dispararse.
            self._sincronizar_avisos_en_estado()
            guardar_estado(self.estado)

    def _evaluar_interceptacion(self):
        hwnd, pid, proceso, titulo = obtener_ventana_activa() # 🔥 Extraemos el hwnd
        if not proceso or not titulo:
            return

        fecha_hoy, hora_actual = obtener_fecha_y_hora_logica()
        
        # 1. Obtenemos las apps bloqueadas en tiempo real DE LA BASE DE DATOS
        limites_activos = obtener_limites_activos()
        
        # 2. Vemos dónde está el usuario
        app_principal, sitio_web = analizar_ventana_activa(hwnd, proceso, titulo)
        target_evaluar = sitio_web if sitio_web else app_principal
        
        apps_dia = self.estado.get("desglose_apps", {})
        limite_app_excedido = False
        
        def obtener_segundos_actuales(nombre):
            info = apps_dia.get(nombre, {"segundos": 0})
            return info.get("segundos", 0) if isinstance(info, dict) else info

        def obtener_minutos_actuales(nombre):
            return obtener_segundos_actuales(nombre) // 60

        minutos_target = obtener_minutos_actuales(target_evaluar)

        # 2.5. Avisos de tiempo (config.json -> avisos_minutos), ANTES de
        # decidir si hay que cerrar la ventana: así, aunque este ciclo cierre
        # la app, el aviso de "quedan X min" ya salió en el ciclo anterior.
        if target_evaluar in limites_activos:
            self._comprobar_avisos_tiempo(
                target_evaluar,
                limites_activos[target_evaluar],
                obtener_segundos_actuales(target_evaluar),
                fecha_hoy
            )
        if app_principal != target_evaluar and app_principal in limites_activos:
            self._comprobar_avisos_tiempo(
                app_principal,
                limites_activos[app_principal],
                obtener_segundos_actuales(app_principal),
                fecha_hoy
            )

        # 3. Comprobación directa
        if target_evaluar in limites_activos and minutos_target >= limites_activos[target_evaluar]:
            limite_app_excedido = True
        elif app_principal in limites_activos and obtener_minutos_actuales(app_principal) >= limites_activos[app_principal]:
            limite_app_excedido = True
            target_evaluar = app_principal 

        if limite_app_excedido:
            print(f"⚡ ¡CERRANDO VENTANA! {target_evaluar} (PID: {pid}) excedió su límite.")
            
            # 🔥 LA ORDEN DE MATAR LA VENTANA
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            
            if self.proceso_interfaz is None or self.proceso_interfaz.poll() is not None:
                # Volcamos progreso antes de sacarlo
                guardar_estado(self.estado)
                uso_hora_dict = self.estado.get("uso_por_hora", {}).get(hora_actual, {})
                guardar_progreso_db(
                    fecha_hoy,
                    hora_actual,
                    self.estado.get("desglose_apps", {}),
                    uso_hora_dict
                )
                
                self.proceso_interfaz = subprocess.Popen([PYTHON_EXE, INTERFAZ_SCRIPT])

    def _on_foreground_change(self, hWinEventHook, event, hwnd, idObject, idChild, dwEventThread, dwmsEventTime):
        self._evaluar_interceptacion()

    def _iniciar_eventos_windows(self):
        def loop_mensajes():
            ole32.CoInitialize(None)
            user32.SetWinEventHook(
                EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND,
                0, self.win_event_proc, 0, 0, WINEVENT_OUTOFCONTEXT
            )
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) != 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

        hilo = threading.Thread(target=loop_mensajes, daemon=True)
        hilo.start()

    

    def _cronometro_segundo_plano(self):
        while True:
            time.sleep(1)
            try:
                fecha_hoy, hora_actual = obtener_fecha_y_hora_logica()

                # Reseteo diario a las 06:00 AM
                if self.estado.get("fecha_actual") != fecha_hoy:
                    print(f"🔄 Cambio de día a: {fecha_hoy}")
                    self.estado["desglose_apps"] = {}
                    self.estado["uso_por_hora"] = {}
                    self.estado["fecha_actual"] = fecha_hoy
                    self.avisos_emitidos = set()  # 🔔 nuevo día lógico -> avisos limpios en memoria
                    self._sincronizar_avisos_en_estado()
                    guardar_estado(self.estado)
                    # Aseguramos la tabla del nuevo día YA, aunque todavía no haya
                    # ninguna app registrada: así, si hoy no tocas el PC, mañana
                    # las estadísticas verán "0 h reales" en vez de tratar el día
                    # como si Guardian no hubiera existido ese día.
                    asegurar_tabla_dia(fecha_hoy)
                    resetear_prorrogas_diarias(fecha_hoy)

                hwnd, pid, proceso, titulo = obtener_ventana_activa() # 🔥 Extraemos el hwnd aquí también
                if proceso:
                    app_principal, sitio_web = analizar_ventana_activa(hwnd, proceso, titulo)

                    apps_dia = self.estado.get("desglose_apps", {})
                    uso_por_hora = self.estado.get("uso_por_hora", {})
                    if hora_actual not in uso_por_hora:
                        uso_por_hora[hora_actual] = {}
                    bloque_hora = uso_por_hora[hora_actual]

                    # 1. Sumar tiempo al ejecutable principal
                    info_app = apps_dia.get(app_principal, {"segundos": 0, "es_web": 0})
                    if isinstance(info_app, int): 
                        info_app = {"segundos": info_app, "es_web": 0}
                    info_app["segundos"] += 1
                    info_app["es_web"] = 0
                    apps_dia[app_principal] = info_app

                    info_app_hora = bloque_hora.get(app_principal, {"segundos": 0, "es_web": 0})
                    if isinstance(info_app_hora, int):
                        info_app_hora = {"segundos": info_app_hora, "es_web": 0}
                    info_app_hora["segundos"] += 1
                    info_app_hora["es_web"] = 0
                    bloque_hora[app_principal] = info_app_hora

                    # 2. Sumar tiempo al sitio web si aplica
                    if sitio_web:
                        info_web = apps_dia.get(sitio_web, {"segundos": 0, "es_web": 1})
                        if isinstance(info_web, int):
                            info_web = {"segundos": info_web, "es_web": 1}
                        info_web["segundos"] += 1
                        info_web["es_web"] = 1
                        apps_dia[sitio_web] = info_web

                        info_web_hora = bloque_hora.get(sitio_web, {"segundos": 0, "es_web": 1})
                        if isinstance(info_web_hora, int):
                            info_web_hora = {"segundos": info_web_hora, "es_web": 1}
                        info_web_hora["segundos"] += 1
                        info_web_hora["es_web"] = 1
                        bloque_hora[sitio_web] = info_web_hora

                    self.estado["desglose_apps"] = apps_dia
                    uso_por_hora[hora_actual] = bloque_hora
                    self.estado["uso_por_hora"] = uso_por_hora

                # Guardado a BD cada 10 s (esto ya funcionaba y lo dejamos igual)
                self.ticks_para_guardado += 1
                if self.ticks_para_guardado >= 10:
                    guardar_estado(self.estado)
                    uso_hora_dict = self.estado.get("uso_por_hora", {}).get(hora_actual, {})
                    guardar_progreso_db(
                        fecha_hoy,
                        hora_actual,
                        self.estado.get("desglose_apps", {}),
                        uso_hora_dict
                    )
                    self.ticks_para_guardado = 0

                # Evaluar de inmediato al final de cada segundo (ninja puro)
                self._evaluar_interceptacion()

            except Exception as e:
                # 🛡️ Red de seguridad: un error inesperado aquí NUNCA debe volver a
                # matar el proceso entero de Guardian (fue justo lo que pasó antes
                # con resetear_prorrogas_diarias, que ni existía). Lo avisamos por
                # consola y seguimos vivos al siguiente segundo.
                print(f"⚠️ [Guardian] Error inesperado en el bucle principal (sigo vivo): {e}")

    def iniciar(self):
        print("🛡️ Guardián activo: Contando tiempo normal, leyendo LÍMITES y CERRANDO ventanas prohibidas.")
        self._iniciar_eventos_windows()
        self._evaluar_interceptacion()
        self._cronometro_segundo_plano()

if __name__ == "__main__":
    guardian = GuardianEngine()
    guardian.iniciar()
