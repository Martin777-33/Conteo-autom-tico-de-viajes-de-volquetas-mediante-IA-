#!/usr/bin/env python3
"""
Monitor de frentes de trabajo: volquetas + excavadoras, con varias cámaras.

Qué hace (por cámara, un proceso independiente cada una):
  * Cuenta VIAJES de volquetas: una volqueta que cruza la línea virtual en el
    sentido de salida (cargada) = 1 viaje. El sentido contrario = retorno.
    Solo cuentan las CARGADAS: se filtra por sentido de cruce y, si el modelo
    tiene las clases `volqueta_cargada` / `volqueta_vacia`, también por carga
    (una volqueta vacía que cruce en el sentido de salida no se cuenta).
  * Vigila el RETORNO: avisa si una volqueta tarda más de `retorno_max_min`
    (11 min) en volver. Dos modos:
        - Con OCR del número de unidad (identificar_unidad_ocr = true):
          mide el ciclo de cada volqueta individual.
        - Sin OCR: cada salida se empareja con el retorno más antiguo
          pendiente (aproximación FIFO) y avisa cuando una salida lleva más
          de ese tiempo sin que regrese una volqueta.
  * Vigila PARO de volquetas: sin ningún cruce durante `paro_volquetas_min`.
  * Vigila EXCAVADORAS: avisa si no se detecta la excavadora o si está
    detenida (sin movimiento) más de `excavadora_inactiva_min`.
    `excavadoras_esperadas` permite 1 o 2 por cámara.
  * COLOR de cada volqueta que cruza (amarilla, gris, roja...), guardado con
    cada viaje para el reporte de viajes por frente y color. Dos modos:
      - POR MODELO (recomendado): el modelo se entrena con una clase por color
        (volqueta_amarilla, volqueta_gris...) y se declara en
        "clases_volqueta_color". Es el más fiable: ve la volqueta completa.
      - POR PIXELES ("colores.activo": true): analiza los pixeles de la caja.
        Sirve sin modelo propio, pero la carga amarilla de la tolva o la
        cuchara de la excavadora dentro de la caja lo pueden confundir. El retorno de 11 min se vigila por color.
  * La fuente puede ser RTSP, un video, o una región de la pantalla
    ("pantalla:x,y,ancho,alto") si solo ves la cámara dentro de una app.
  * Guarda todo en SQLite (operacion.db) para el reporte por turno.

Requisitos:
    pip install ultralytics opencv-python requests numpy
    (opcional OCR)  pip install easyocr

IMPORTANTE sobre el modelo: el modelo COCO por defecto NO tiene clase
"excavadora". Hay que entrenar un modelo propio con clases "volqueta" y
"excavadora" (ver notas al final) y ponerlo en "modelo" del JSON.

Uso:
    export TELEGRAM_TOKEN="..." TELEGRAM_CHAT_ID="..."
    python monitor_frentes.py --config config_frentes.json
    # Calibrar una sola cámara con ventana:
    python monitor_frentes.py --config config_frentes.json --solo cam_frente_A
"""

import argparse
import json
import multiprocessing as mp
import sqlite3
import time
from pathlib import Path
from collections import Counter, defaultdict, deque
from datetime import datetime

import cv2
import numpy as np
from ultralytics import YOLO

import colores
import turnos
from conteo_volquetas import (
    Notifier,
    in_work_hours,  # noqa: F401
    open_capture,
    side_of_line,
    within_segment,
)

MUESTRA_S = 60          # cada cuántos segundos se guarda una muestra de estado
SUAVIZADO_S = 30        # ventana para considerar "activa" a una excavadora
MOV_INTERVALO_S = 1.0   # separación temporal para medir movimiento
ANCHO_MOV = 320         # ancho al que se reduce la imagen para medir movimiento
PRUNE_S = 600           # limpieza de tracks viejos


# --------------------------------------------------------------------------- #
# Base de datos
# --------------------------------------------------------------------------- #
def db_connect(path):
    con = sqlite3.connect(path, timeout=30)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("""CREATE TABLE IF NOT EXISTS eventos (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL, camara TEXT NOT NULL, frente TEXT NOT NULL,
        tipo TEXT NOT NULL, unidad TEXT, sentido TEXT,
        valor REAL, detalle TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS muestras (
        ts TEXT NOT NULL, camara TEXT NOT NULL, frente TEXT NOT NULL,
        excav_visibles INTEGER, excav_activas INTEGER,
        volquetas_visibles INTEGER)""")
    # estado: 1 = sale agua, 0 = no sale agua, -1 = zona tapada / no visible
    con.execute("""CREATE TABLE IF NOT EXISTS agua (
        ts TEXT NOT NULL, camara TEXT NOT NULL, frente TEXT NOT NULL,
        manguera TEXT NOT NULL, estado INTEGER NOT NULL)""")
    cols = [r[1] for r in con.execute("PRAGMA table_info(eventos)")]
    if "color" not in cols:                     # bases creadas antes del color
        con.execute("ALTER TABLE eventos ADD COLUMN color TEXT")
    if "tolva" not in cols:                     # conteo por tolva / excavadora
        con.execute("ALTER TABLE eventos ADD COLUMN tolva TEXT")
    con.commit()
    return con


def ahora():
    return datetime.now().isoformat(timespec="seconds")


def log_evento(con, cam, tipo, unidad=None, sentido=None, valor=None,
               detalle=None, color=None, tolva=None):
    cur = con.execute(
        "INSERT INTO eventos (ts,camara,frente,tipo,unidad,sentido,valor,"
        "detalle,color,tolva) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (ahora(), cam["nombre"], cam["frente"], tipo, unidad, sentido,
         valor, detalle, color, tolva))
    con.commit()
    return cur.lastrowid


def viajes_hoy(con, cam):
    desde = datetime.now().strftime("%Y-%m-%dT00:00:00")
    return con.execute(
        "SELECT COUNT(*) FROM eventos WHERE camara=? AND tipo='viaje' "
        "AND ts>=?", (cam["nombre"], desde)).fetchone()[0]


def viajes_hoy_tolvas(con, cam):
    """{tolva: viajes de hoy} de la cámara (las sin asignar, como 'sin asignar')."""
    desde = datetime.now().strftime("%Y-%m-%dT00:00:00")
    filas = con.execute(
        "SELECT COALESCE(tolva,'sin asignar'), COUNT(*) FROM eventos "
        "WHERE camara=? AND tipo='viaje' AND ts>=? GROUP BY 1",
        (cam["nombre"], desde)).fetchall()
    return dict(filas)


def alertar(notifier, con, cam, tipo, msg, unidad=None):
    """Registra la alerta en la BD y la envía por Telegram."""
    log_evento(con, cam, tipo, unidad=unidad, detalle=msg)
    notifier.send(f"{cam['frente']} · {cam['nombre']}: {msg}")


def sacar_pendiente(fifo, clave, quitar=False):
    """Salida pendiente más antigua de `clave` (o, si el color del regreso no
    se pudo leer, la más antigua de todas). Devuelve [hora, alertada] o None."""
    q = fifo.get(clave)
    if q:
        return q.popleft() if quitar else q[0]
    if clave == "sin color":
        cand = [qq for qq in fifo.values() if qq]
        if cand:
            q = min(cand, key=lambda qq: qq[0][0])
            return q.popleft() if quitar else q[0]
    return None


# --------------------------------------------------------------------------- #
# Utilidades de visión
# --------------------------------------------------------------------------- #
def hueco_cajas(b1, b2):
    """Distancia (px) entre dos cajas; 0 si se tocan o se solapan."""
    dx = max(0.0, max(b1[0], b2[0]) - min(b1[2], b2[2]))
    dy = max(0.0, max(b1[1], b2[1]) - min(b1[3], b2[3]))
    return (dx * dx + dy * dy) ** 0.5


def cruza_linea(p0, p1, a, b, ext=0.0):
    """¿El tramo p0->p1 (de donde se vio la volqueta a donde se ve ahora)
    corta la línea a-b? La línea se alarga `ext` (fracción de su largo) por
    cada extremo. Sirve cuando hay un salto de imagen y la volqueta aparece
    lejos de donde se vio por última vez."""
    ax, ay, bx, by = a[0], a[1], b[0], b[1]
    dx, dy = bx - ax, by - ay
    a2 = (ax - dx * ext, ay - dy * ext)
    b2 = (bx + dx * ext, by + dy * ext)

    def orient(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    o1, o2 = orient(a2, b2, p0), orient(a2, b2, p1)
    o3, o4 = orient(p0, p1, a2), orient(p0, p1, b2)
    return o1 * o2 < 0 and o3 * o4 < 0


def ids_por_nombre(model, nombres):
    objetivo = {n.lower() for n in nombres}
    return {int(i) for i, n in model.names.items()
            if str(n).lower() in objetivo}


def movimiento_en_caja(gray, ref, box, escala):
    """Fracción de píxeles que cambiaron dentro de la caja (0 a 1)."""
    x1, y1, x2, y2 = [int(v * escala) for v in box]
    h, w = gray.shape
    x1, y1, x2, y2 = max(0, x1), max(0, y1), min(w, x2), min(h, y2)
    if x2 - x1 < 4 or y2 - y1 < 4:
        return 0.0
    diff = cv2.absdiff(gray[y1:y2, x1:x2], ref[y1:y2, x1:x2])
    return float(np.count_nonzero(diff > 25)) / diff.size


class LectorUnidad:
    """OCR opcional del número pintado en la volqueta (1 a 3 dígitos)."""

    def __init__(self, activo):
        self.reader = None
        if not activo:
            return
        try:
            import easyocr
            self.reader = easyocr.Reader(["en"], gpu=False, verbose=False)
        except Exception as exc:  # noqa: BLE001
            print(f"[AVISO] OCR no disponible ({exc}). Se usará el modo sin "
                  "identificación de unidad.")

    @property
    def activo(self):
        return self.reader is not None

    def leer(self, frame, box):
        x1, y1, x2, y2 = [max(0, int(v)) for v in box]
        crop = frame[y1:y2, x1:x2]
        if crop.size == 0:
            return None
        res = self.reader.readtext(crop, allowlist="0123456789", detail=1)
        cand = [(t, c) for _, t, c in res if 1 <= len(t) <= 3 and c >= 0.5]
        return max(cand, key=lambda x: x[1])[0] if cand else None


# --------------------------------------------------------------------------- #
# Proceso de una cámara
# --------------------------------------------------------------------------- #
def guardar_captura(res, cam_nombre, color, evento_id=None,
                    carpeta="capturas", frame=None):
    """Guarda dos imágenes de cada viaje contado:
      * capturas/<cámara>/<fecha>/HHMMSS_<color>_e<id>.jpg  (con cajas, para
        revisar con revisar_viajes.py);
      * dataset/viajes/<cámara>/<fecha>_HHMMSS_<color>_e<id>.jpg  (LIMPIA, sin
        cajas: sirve para entrenar con autoetiquetar.py).
    El _e<id> es el id del evento en operacion.db."""
    try:
        ahora = datetime.now()
        sufijo = f"_e{evento_id}" if evento_id else ""
        base = f"{ahora:%H%M%S}_{color or 'sin_color'}{sufijo}"
        d = Path(carpeta) / cam_nombre / f"{ahora:%Y-%m-%d}"
        d.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(d / f"{base}.jpg"), res.plot(),
                    [cv2.IMWRITE_JPEG_QUALITY, 80])
        limpia = getattr(res, "orig_img", None)
        if limpia is None:
            limpia = frame
        if limpia is not None:
            d2 = Path("dataset") / "viajes" / cam_nombre
            d2.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(d2 / f"{ahora:%Y-%m-%d}_{base}.jpg"), limpia,
                        [cv2.IMWRITE_JPEG_QUALITY, 92])
    except Exception:  # noqa: BLE001
        pass


def run_camera(cam, cfg, show=False):
    name = cam["nombre"]
    tag = f"[{name}]"

    def p(key, default):
        return cam.get(key, cfg.get("defaults", {}).get(key, default))

    notifier = Notifier()
    con = db_connect(cfg.get("db", "operacion.db"))
    model = YOLO(cfg.get("modelo", "yolov8n.pt"))
    vol_ids = ids_por_nombre(model, cfg.get("clases_volqueta", ["truck"]))
    # Clases opcionales para distinguir volquetas CARGADAS de VACÍAS
    carga_ids = ids_por_nombre(model, cfg.get("clases_volqueta_cargada", []))
    vacia_ids = ids_por_nombre(model, cfg.get("clases_volqueta_vacia", []))
    # Clases opcionales POR COLOR (volqueta_amarilla, volqueta_gris...): el
    # modelo aprende la volqueta completa y no se confunde con la carga ni con
    # la cuchara de la excavadora. Si existen, mandan sobre el análisis de
    # pixeles.
    color_por_clase = {}
    for nombre_color, lista in cfg.get("clases_volqueta_color", {}).items():
        for cid in ids_por_nombre(model, lista):
            color_por_clase[cid] = nombre_color
    vol_ids = vol_ids | carga_ids | vacia_ids | set(color_por_clase)
    # Filtrar por carga: se puede apagar por cámara con "filtrar_por_carga":
    # false (queda solo el filtro por sentido de cruce).
    solo_cargadas = bool(carga_ids and vacia_ids
                         and p("filtrar_por_carga", True))
    exc_ids = ids_por_nombre(model, cfg.get("clases_excavadora",
                                            ["excavator"]))
    esperadas = int(p("excavadoras_esperadas", 0))
    # Modo de conteo: "linea" (cruce de una línea virtual) o "carga" (para
    # cámaras que se mueven, p. ej. montadas en la excavadora: se cuenta una
    # volqueta cuando se le ve material en la tolva durante `carga_min_s`).
    modo_carga = p("modo_conteo", "linea") == "carga"
    mat_ids = ids_por_nombre(model, cfg.get("clases_material", []))
    if modo_carga and not mat_ids:
        print(f"{tag} [ERROR] modo_conteo 'carga' necesita la clase de "
              "material en tolva (clases_material) en el modelo.")
        time.sleep(30)
        raise SystemExit(1)
    carga_min_s = float(p("carga_min_s", 10))        # material visible para contar
    fin_sesion_s = float(p("fin_sesion_s", 25))      # sin carga visible = termina
    cambio_color_s = float(p("cambio_color_s", 15))  # otro color = otra volqueta
    # Cámara montada en la excavadora: la excavadora "trabaja" si la escena
    # se mueve; si la imagen queda quieta, está parada.
    cam_en_exc = bool(p("camara_en_excavadora", False))
    capturar_viajes = bool(p("guardar_capturas", True))
    # Fotos limpias periódicas para entrenar (sin cajas): dataset/auto/<cámara>/
    foto_cada_s = float(p("foto_cada_s", 0))          # 0 = desactivado
    foto_max_dia = int(p("foto_max_dia", 500))
    foto_horas = p("foto_horas", None)                # [inicio, fin] p. ej. [18, 6]
    foto_ult, foto_dia = -1e9, {"d": None, "n": 0}
    umbral_cam = float(p("umbral_movimiento_camara", 0.05))
    if esperadas and not exc_ids and not cam_en_exc:
        print(f"{tag} [AVISO] el modelo no tiene clase de excavadora; "
              "monitoreo de excavadoras desactivado.")
        esperadas = 0
    if not vol_ids:
        print(f"{tag} [ERROR] el modelo no tiene clase de volqueta.")
        time.sleep(30)
        raise SystemExit(1)

    clases = sorted(vol_ids | exc_ids | mat_ids)
    conf = cfg.get("confianza", 0.4)
    imgsz = cfg.get("imgsz", 640)
    work_hours = cfg.get("horario_laboral")
    cam_timeout_s = cfg.get("cam_timeout_s", 30)

    lx1, ly1, lx2, ly2 = cam.get("linea", [0, 0, 0, 1])
    sentido_salida = p("sentido_salida", "out")
    sentido_retorno = "in" if sentido_salida == "out" else "out"
    cuenta_viajes = bool(p("cuenta_viajes", True))
    paro_vol_min = p("paro_volquetas_min", 15)
    retorno_max = p("retorno_max_min", 11)
    exc_inact_min = p("excavadora_inactiva_min", 10)
    umbral_mov = p("umbral_movimiento", 0.02)
    ocr_cada = p("ocr_cada_frames", 8)
    # Cuántos cuadros por segundo se procesan (el resto se descarta). Con
    # vehículos lentos bastan 3-5 FPS y se ahorra mucho CPU.
    intervalo_proceso = 1.0 / max(float(p("fps_proceso", 5)), 0.5)
    ultimo_proceso = 0.0
    dispositivo = cfg.get("dispositivo")   # None = automático; "cpu" = forzar CPU

    lector = LectorUnidad(cfg.get("identificar_unidad_ocr", False))

    cap = open_capture(cam["fuente"])
    ultimo_lado, contado = {}, defaultdict(set)
    # Zona de carga (opcional): solo cuenta la volqueta que estuvo un rato
    # dentro de esta zona (donde la carga la excavadora) antes de cruzar la
    # línea. Las que pasan por otro camino no cuentan. [x1, y1, x2, y2] 0-1.
    zona = p("zona_carga", None)
    zona_min_s = float(p("zona_min_s", 4))
    zona_s = defaultdict(float)
    # "zona_quieta": el tiempo en la zona de carga solo suma mientras la
    # volqueta está casi detenida (la que va pasando por el camino no carga).
    # Velocidad máxima en fracción del ANCHO por segundo (0 = no se usa).
    zona_quieta = float(p("zona_quieta", 0))
    # "tolvas": [{"nombre": "Tolva izquierda", "zona": [x1,y1,x2,y2]}, ...]
    # Cada viaje se asigna a la tolva (zona) donde la volqueta estuvo más
    # tiempo; con "zona_quieta" solo suma mientras está casi detenida. Si no
    # hay "zona_carga", estar `tolva_min_s` en alguna tolva ya cuenta como
    # haber cargado.
    tolvas = [t_ for t_ in p("tolvas", []) if t_.get("zona")]
    tolva_min_s = float(p("tolva_min_s", zona_min_s))
    # velocidad máxima para que el tiempo cuente como "cargando en esa tolva"
    # (más estricta que zona_quieta: una volqueta que solo PASA despacio por
    # delante de otra tolva no debe sumarle tiempo)
    tolva_quieta = float(p("tolva_quieta", zona_quieta))
    tolva_s = defaultdict(lambda: defaultdict(float))   # id -> {tolva: s}
    # "tolva_obligatoria": false = las tolvas solo sirven para ASIGNAR el viaje
    # a una tolva; la volqueta cuenta igual aunque no haya estado el tiempo
    # mínimo en ninguna (queda como "sin asignar").
    # "tolva_modo": "zona" (la volqueta estuvo parada dentro de la zona de la
    # tolva) o "excavadora" (estuvo parada JUNTO A LA EXCAVADORA de esa tolva:
    # la excavadora se asigna a la tolva cuya zona contiene su centro). Es más
    # robusto si por delante de la zona pasa un camino. `exc_dist` = distancia
    # máxima volqueta-excavadora (fracción del ancho).
    tolva_modo = str(p("tolva_modo", "zona"))
    exc_dist = float(p("exc_dist", 0.15))
    exc_pos = {}              # tolva -> (caja de su excavadora, hora)
    # Cruce de la línea por TRAYECTORIA: cuenta aunque tras un salto de imagen
    # la volqueta reaparezca fuera de los extremos de la línea, si el tramo
    # entre donde se la vio y donde aparece corta la línea (alargada
    # `linea_extension`, fracción de su largo).
    cruce_tray = bool(p("cruce_por_trayectoria", False))
    linea_ext = float(p("linea_extension", 0.0))
    ultimo_centro = {}
    # Una volqueta que acaba de ENTRAR (cruzó en sentido contrario) no puede
    # contar como salida en los siguientes N segundos (vaivén de la caja).
    reingreso_s = float(p("reingreso_s", 0))
    t_entrada = {}
    tolva_obligatoria = bool(p("tolva_obligatoria", True))
    usa_zona = bool(zona or (tolvas and tolva_obligatoria))
    hist_pos = defaultdict(deque)     # id -> [(t, x, y)] de los últimos 2 s
    vel_tid = {}
    # Conteo TOLERANTE (cámaras con línea, opcional): además del cruce de la
    # línea, cuenta una volqueta que estuvo `zona_min_s` en la zona de carga y
    # luego se pierde de vista (polvo, noche, borde de la cámara) estando cerca
    # de la línea o pasada la línea, habiendo avanzado hacia la salida.
    tolerante = bool(p("conteo_tolerante", False)) and not modo_carga
    tol_perdida_s = float(p("tol_perdida_s", 3))   # s sin verla = se perdió
    tol_margen = float(p("tol_margen", 0.12))      # cerca de la línea (frac. ancho)
    tol_avance = float(p("tol_avance", 0.08))      # avance mínimo hacia la salida
    # La volqueta perdida debe haber desaparecido frente al TRAMO de la línea
    # (±ext del largo), no en cualquier punto de la imagen.
    tol_tramo = bool(p("tol_exige_tramo", False))
    tol_tramo_ext = float(p("tol_tramo_ext", 0.5))

    def en_tramo(k):
        c_ = ultimo_centro.get(k)
        if c_ is None:
            return False
        ax_, ay_ = a
        bx_, by_ = b
        dx_, dy_ = bx_ - ax_, by_ - ay_
        l2_ = max(dx_ * dx_ + dy_ * dy_, 1e-9)
        u_ = ((c_[0] - ax_) * dx_ + (c_[1] - ay_) * dy_) / l2_
        return -tol_tramo_ext <= u_ <= 1 + tol_tramo_ext
    proy_min, proy_ult, tol_eval = {}, {}, set()
    # PUENTE de saltos de imagen (opcional): si la imagen se corta unos
    # segundos (red, aviso de reposo) y la volqueta reaparece con un id nuevo,
    # se le devuelve el id anterior (mismo color, cerca de donde se perdió) para
    # no perder el cruce de la línea. 0 = apagado; típico 8.
    puente_s = float(p("puente_s", 0))
    puente_dist = float(p("puente_dist", 0.25))    # fracción del ancho
    # El puente puede exigir el mismo color (por defecto) o no (cuando de
    # espaldas el color no es fiable) y puede limitarse a volquetas que YA
    # cargaron (estuvieron `tolva_min_s`/`zona_min_s` en tolva o zona).
    puente_exige_color = bool(p("puente_exige_color", True))
    puente_solo_cargadas = bool(p("puente_solo_cargadas", False))
    # Volqueta que YA cargó y se pierde de vista `cargada_perdida_s` segundos
    # habiendo avanzado hacia la salida: se cuenta aunque no se haya visto
    # cruzar la línea ni quedar cerca de ella (0 = apagado; típico 10).
    cargada_perdida_s = float(p("cargada_perdida_s", 0))
    carg_eval = set()
    alias, raw_vistos, ultimo_info = {}, set(), {}
    tracker_cfg = p("tracker", "bytetrack.yaml")
    lado_sal = -1 if sentido_salida == "out" else 1
    # COLOR cuando la volqueta se ve de espaldas hasta que sale: los votos de
    # color solo valen cuando ya está cerca de la línea o pasada ("color_solo_
    # salida"), y el viaje se registra `color_espera_s` después del cruce para
    # juntar más votos con la volqueta ya de lado. Si nunca hubo votos "buenos",
    # se usan los de antes.
    color_solo_salida = bool(p("color_solo_salida", False))
    color_margen = float(p("color_margen", 0.10))        # fracción del ancho
    color_espera_s = float(p("color_espera_s", 0))
    color_votos_atras = defaultdict(Counter)
    pendientes = []          # [id, hora del cruce, vía] esperando el color
    ult_linea = {}           # (tolva, color) -> hora del último viaje

    def proy_punto(pt, a_, b_):
        """Distancia con signo a la línea: + hacia el lado de salida."""
        lx_, ly_ = b_[0] - a_[0], b_[1] - a_[1]
        ln_ = max((lx_ * lx_ + ly_ * ly_) ** 0.5, 1e-6)
        d_ = abs(lx_ * (pt[1] - a_[1]) - ly_ * (pt[0] - a_[0])) / ln_
        return d_ if side_of_line(pt, a_, b_) * lado_sal > 0 else -d_
    # Modo carga: no contar otro viaje del mismo color antes de N segundos
    enfriamiento_s = float(p("enfriamiento_s", 0))
    ult_viaje = [0.0, None]
    votos, intentos, visto = defaultdict(Counter), defaultdict(int), {}
    carga_votos = defaultdict(lambda: [0, 0])   # id -> [cargada, vacía]
    salidas, salida_alertada = {}, set()
    # Salidas pendientes de regreso, por color: {color: deque([hora, alertada])}
    fifo = defaultdict(deque)
    cc = {**cfg.get("colores", {}), **cam.get("colores", {})}
    usar_pixeles = bool(cc.get("activo", False)) and not color_por_clase
    usar_color = usar_pixeles or bool(color_por_clase)
    color_alias = cc.get("alias", colores.ALIAS_DEFECTO)
    color_region = tuple(cc.get("region_caja", colores.REGION_DEFECTO))
    color_params = cc.get("parametros")
    color_matices = None
    if cc.get("matices"):
        color_matices = {k: [tuple(r) for r in v]
                         for k, v in cc["matices"].items()}
    color_min_px = int(cc.get("min_pixeles", 40))
    color_votos = defaultdict(Counter)   # id -> votos por color
    activa = {"paro": None, "exc": None, "cam": None, "cong": None}
    # Imagen congelada (cámara pausada o desconectada en la app): si la imagen
    # no cambia nada durante `congelada_s`, se avisa y se suspenden las alertas
    # de paro. Una cámara viva siempre cambia (reloj de la imagen, ruido).
    congelada_s = float(p("congelada_s", 60))
    prev_gris, ultimo_cambio = None, time.time()

    ses = None   # sesión de carga: {"ini","ult","votos","contado","color_n"}

    t0 = time.time()
    last_cruce = last_retorno = last_frame = t0
    ultimo_ok = ultima_visible = t0
    act_hist = deque()
    mov_buf = deque()
    ultima_muestra = ultimo_prune = t0
    frame_n = 0
    n_vis = n_act_s = n_vol = 0

    min_carga_s = tolva_min_s if tolvas else zona_min_s

    def dwell_real(tid):
        """Segundos que la volqueta estuvo (casi quieta) en zona/tolva."""
        d = max(tolva_s[tid].values()) if tolva_s.get(tid) else 0.0
        return max(d, zona_s.get(tid, 0.0))

    tolva_defecto = p("tolva_por_defecto", None)

    tolva_herencia_s = float(p("tolva_herencia_s", 0))
    tolva_reciente = {}   # tolva -> (última vez con una volqueta cargando, su color)

    def elegir_tolva(tid, t=None):
        d = tolva_s.get(tid)
        if d:
            nombre_t, seg = max(d.items(), key=lambda kv: kv[1])
            if seg >= tolva_min_s:
                return nombre_t
        if tolva_herencia_s and t is not None:
            # el id cambió (p. ej. al reaparecer tras cargar): hereda la tolva
            # donde cargó hace poco una volqueta del mismo color
            col = color_final(tid)
            mejor = None
            propio = tolva_s.get(tid) or {}
            for nt_, (tt_, cc_) in tolva_reciente.items():
                # solo a una tolva donde esta misma volqueta estuvo (aunque
                # fuera poco): si nunca tocó esa zona no se le atribuye
                if propio.get(nt_, 0) <= 0:
                    continue
                if t - tt_ <= tolva_herencia_s and (
                        not col or not cc_ or col == cc_):
                    if mejor is None or tt_ > mejor[1]:
                        mejor = (nt_, tt_)
            if mejor:
                tolva_reciente.pop(mejor[0], None)   # se usa una sola vez
                return mejor[0]
        return None

    def color_final(tid):
        if not usar_color:
            return None
        return (colores.voto_mayoritario(color_votos[tid])
                or colores.voto_mayoritario(color_votos_atras[tid]))

    def finalizar_salida(tid, t, res, via):
        """Registra el viaje (ya con el color definitivo y la tolva)."""
        nonlocal last_cruce
        unidad = votos[tid].most_common(1)[0][0] if votos[tid] else None
        color = color_final(tid)
        clave = color or "sin color"
        tolva = elegir_tolva(tid, t)
        last_cruce = t
        # Un mismo camión detectado como dos objetos (p. ej. cabina y caja) o
        # contado por dos vías casi a la vez: no cuenta dos veces.
        if dup_s and ult_dup[0] is not None and abs(t - ult_dup[0]) < dup_s \
                and (not color or not ult_dup[1] or color == ult_dup[1]):
            print(f"{tag} {datetime.now():%H:%M:%S} viaje duplicado "
                  f"ignorado (color {color or '?'}, id {tid}): hace "
                  f"{abs(t - ult_dup[0]):.0f} s ya se contó uno (misma "
                  "volqueta detectada dos veces)")
            return
        ult_dup[:] = [t, color]
        if enfriamiento_s and tolva is not None:
            # (solo si se pudo asignar tolva: sin tolva no se puede saber si
            # es la misma volqueta o dos distintas del mismo color)
            k_ = (tolva, color)
            if t - ult_linea.get(k_, -1e9) < enfriamiento_s:
                print(f"{tag} {datetime.now():%H:%M:%S} viaje ignorado "
                      f"(color {color or '?'}, tolva {tolva or '?'}, id {tid}): "
                      f"ya se contó uno igual hace "
                      f"{t - ult_linea[k_]:.0f} s (enfriamiento "
                      f"{enfriamiento_s:g} s)")
                return
            ult_linea[k_] = t
        if tolva is None and tolva_defecto:
            tolva = tolva_defecto   # cargó fuera de cámara (p. ej. excavadora detrás)
        ev_id = log_evento(con, cam, "viaje", unidad=unidad,
                           sentido=sentido_salida, color=color, tolva=tolva)
        if capturar_viajes:
            guardar_captura(res, name, color, ev_id, frame=frame)
        extra = ("" if via == "cruce" else
                 ": cargó, avanzó hacia la salida y se perdió de vista"
                 if via == "cargada perdida" else
                 ": estuvo en la zona de carga y salió de vista hacia la "
                 "salida")
        print(f"{tag} {datetime.now():%H:%M:%S} viaje"
              f"{' tolerante' if via != 'cruce' else ''} "
              f"(color {color or '?'}, tolva {tolva or '?'}, "
              f"unidad {unidad or '?'}, id {tid}){extra}")
        if unidad:
            salidas[unidad] = t
            salida_alertada.discard(unidad)
        else:
            fifo[clave].append([t, False])   # [salida, alertada]
        if activa["paro"] is not None:
            mins = (t - activa["paro"]) / 60
            log_evento(con, cam, "reanudado_paro")
            notifier.send(f"✅ {cam['frente']} · {name}: volquetas "
                          f"reanudadas tras {mins:.0f} min.")
            activa["paro"] = None

    # Confirmación de la salida: tras cruzar, la volqueta no debe volver hacia
    # la entrada en los siguientes N s (si lo hace era una que ENTRABA y el
    # tracker la confundió con otra: salto de id sobre la línea).
    confirmar_s = float(p("confirmar_salida_s", 0))
    confirm_retro = float(p("confirmar_retroceso", 0.05))
    # y debe haberse ALEJADO de la línea al menos esto (frac. del ancho) si
    # sigue a la vista: una volqueta parada junto a la línea no es una salida
    confirm_avance = float(p("confirmar_avance", 0.0))
    confirmando = []         # [id, hora, vía, proy al cruzar]
    dup_s = float(p("duplicado_s", 0))   # ventana anti doble conteo (s)
    ult_dup = [None, None]               # [hora, color] del último viaje contado
    t_ant = [None]           # hora del fotograma anterior
    saltos_t = []            # horas en que hubo un corte de imagen (> 1,5 s)

    def programar_salida(tid, t, res, via):
        if confirmar_s > 0 and via == "cruce":
            contado[tid].add(sentido_salida)
            confirmando.append([tid, t, via, proy_ult.get(tid, 0.0)])
            return
        programar_salida_directo(tid, t, res, via)

    def programar_salida_directo(tid, t, res, via):
        """Salida detectada: se registra ya, o tras `color_espera_s`."""
        nonlocal last_cruce
        contado[tid].add(sentido_salida)
        last_cruce = t
        if color_espera_s > 0 and usar_color:
            pendientes.append([tid, t, via])
        else:
            finalizar_salida(tid, t, res, via)

    print(f"{tag} iniciada (frente {cam['frente']})")
    try:
        while True:
            ok = cap.grab()
            t = time.time()
            if t_ant[0] is not None and t - t_ant[0] > 1.5:
                saltos_t.append(t)
                del saltos_t[:-20]
            t_ant[0] = t
            if ok and t - ultimo_proceso < intervalo_proceso * 0.9:
                # (tolerancia del 10 %: evita saltarse un cuadro de más por
                # redondeo del reloj o variaciones de llegada del video)
                continue   # se descarta el cuadro: solo se procesan ~fps_proceso/s
            if ok:
                ok, frame = cap.retrieve()
                ultimo_proceso = t

            # ---- cámara caída ------------------------------------------
            if not ok:
                if t - last_frame > cam_timeout_s and activa["cam"] is None:
                    activa["cam"] = t
                    alertar(notifier, con, cam, "alerta_camara",
                            "⚠️ cámara sin señal. Revisar red/cámara.")
                cap.release()
                time.sleep(2)
                cap = open_capture(cam["fuente"])
                continue
            last_frame = t
            if activa["cam"] is not None:
                activa["cam"] = None
                log_evento(con, cam, "reanudado_camara")
                notifier.send(f"✅ {cam['frente']} · {name}: cámara "
                              "recuperada.")
                last_cruce = last_retorno = ultimo_ok = ultima_visible = t

            # ---- imagen congelada (pausada / desconectada) ----------------
            if congelada_s > 0:
                gris_c = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                if (prev_gris is None or prev_gris.shape != gris_c.shape
                        or np.count_nonzero(cv2.absdiff(gris_c, prev_gris)
                                            > 10) >= 3):
                    ultimo_cambio = t
                prev_gris = gris_c
                if 1.5 <= t - ultimo_cambio < congelada_s:
                    saltos_t.append(t)       # imagen detenida unos segundos
                    del saltos_t[:-20]
                if t - ultimo_cambio >= congelada_s:
                    if activa["cong"] is None:
                        activa["cong"] = t
                        alertar(notifier, con, cam, "alerta_camara",
                                f"⏸️ imagen congelada hace "
                                f"{(t - ultimo_cambio) / 60:.0f} min (cámara "
                                "pausada o desconectada). No se cuentan "
                                "viajes mientras tanto.")
                    # mientras está congelada no se puede juzgar el paro
                    last_cruce = last_retorno = ultimo_ok = ultima_visible = t
                    continue
                if activa["cong"] is not None:
                    mins = (t - activa["cong"]) / 60
                    activa["cong"] = None
                    log_evento(con, cam, "reanudado_camara")
                    notifier.send(f"✅ {cam['frente']} · {name}: la imagen "
                                  f"volvió a moverse tras {mins:.0f} min.")
                    last_cruce = last_retorno = ultimo_ok = ultima_visible = t

            if foto_cada_s and t - foto_ult >= foto_cada_s:
                ah = datetime.now()
                h_ = ah.hour + ah.minute / 60
                ok_h = True
                if foto_horas:
                    i_, f_ = float(foto_horas[0]), float(foto_horas[1])
                    ok_h = (i_ <= h_ < f_) if i_ <= f_ else (h_ >= i_ or h_ < f_)
                if foto_dia["d"] != ah.date():
                    foto_dia["d"], foto_dia["n"] = ah.date(), 0
                if ok_h and foto_dia["n"] < foto_max_dia:
                    try:
                        d_ = Path("dataset") / "auto" / name
                        d_.mkdir(parents=True, exist_ok=True)
                        cv2.imwrite(str(d_ / f"{name}_{ah:%Y%m%d_%H%M%S_%f}.jpg"),
                                    frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
                        foto_dia["n"] += 1
                        foto_ult = t
                    except Exception:  # noqa: BLE001
                        pass

            en_horario = turnos.en_horario(cfg, frente=cam["frente"])
            if not en_horario:
                # Fuera de horario: se reinician los cronómetros
                last_cruce = last_retorno = ultimo_ok = ultima_visible = t
                salidas.clear()
                salida_alertada.clear()
                fifo.clear()
                for k in ("paro", "exc"):
                    activa[k] = None

            h, w = frame.shape[:2]
            a, b = (lx1 * w, ly1 * h), (lx2 * w, ly2 * h)
            frame_n += 1

            # ---- detección + seguimiento --------------------------------
            res = model.track(frame, persist=True, tracker=tracker_cfg,
                              classes=clases, conf=conf, imgsz=imgsz,
                              device=dispositivo, verbose=False)[0]
            bx = res.boxes
            if bx is not None and len(bx):
                xyxy = bx.xyxy.cpu().tolist()
                cls = bx.cls.int().cpu().tolist()
                tids = (bx.id.int().cpu().tolist() if bx.id is not None
                        else [None] * len(xyxy))
            else:
                xyxy, cls, tids = [], [], []

            # ---- imagen reducida para medir movimiento ------------------
            gray = ref = None
            escala = ANCHO_MOV / w
            if exc_ids or cam_en_exc:
                small = cv2.resize(frame, (ANCHO_MOV, max(1, int(h * escala))))
                gray = cv2.GaussianBlur(
                    cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 0)
                mov_buf.append((t, gray))
                while len(mov_buf) > 1 and t - mov_buf[1][0] >= MOV_INTERVALO_S:
                    mov_buf.popleft()
                ref = mov_buf[0][1]

            vivos = {alias.get(i, i) for i in tids if i is not None}
            if tolvas and tolva_modo == "excavadora":
                for eb, ec in zip(xyxy, cls):
                    if ec not in exc_ids:
                        continue
                    ecx, ecy = (eb[0] + eb[2]) / 2, (eb[1] + eb[3]) / 2
                    for tv in tolvas:
                        z_ = tv["zona"]
                        if (z_[0] * w <= ecx <= z_[2] * w
                                and z_[1] * h <= ecy <= z_[3] * h):
                            exc_pos[tv["nombre"]] = (eb, t)
                            break
            n_vol = n_vis = n_act = 0
            exc_info = []
            materiales, camiones = [], []
            for box, c, tid in zip(xyxy, cls, tids):
                if c in mat_ids:
                    materiales.append(box)
                    continue
                # ----- excavadoras: presencia y movimiento ---------------
                if c in exc_ids:
                    n_vis += 1
                    ratio = (movimiento_en_caja(gray, ref, box, escala)
                             if ref is not None else 0.0)
                    activa_ahora = ratio >= umbral_mov
                    n_act += activa_ahora
                    exc_info.append((box, ratio, activa_ahora))
                    continue

                # ----- volquetas -----------------------------------------
                if c not in vol_ids:
                    continue
                n_vol += 1
                if modo_carga:
                    if cuenta_viajes:
                        col_c = color_por_clase.get(c)
                        x1, y1, x2, y2 = box
                        if (col_c is None and usar_pixeles
                                and min(x2 - x1, y2 - y1) >= color_min_px):
                            rec = frame[max(0, int(y1)):int(y2),
                                        max(0, int(x1)):int(x2)]
                            col_c, _ = colores.clasificar(
                                rec, region=color_region, params=color_params,
                                matices=color_matices, alias=color_alias)
                        camiones.append((box, col_c))
                    continue
                if tid is None or not cuenta_viajes:
                    continue
                if puente_s > 0:
                    raw = tid
                    cxn, cyn = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
                    if raw not in raw_vistos:
                        raw_vistos.add(raw)
                        mejor, md = None, puente_dist * w
                        col_nuevo = color_por_clase.get(c, c)
                        for old, (t_old, (ox, oy), c_old) in ultimo_info.items():
                            if old in vivos or not (0.15 <= t - t_old <= puente_s):
                                continue
                            # una volqueta que YA se contó no está "pendiente":
                            # la que aparece después es otra (convoy).
                            if sentido_salida in contado.get(old, ()):
                                continue
                            if (puente_solo_cargadas
                                    and dwell_real(old) < min_carga_s):
                                continue
                            # mismo color (el último visto o el que más votó)
                            cols_old = {color_por_clase.get(c_old, c_old)}
                            if color_votos.get(old):
                                cols_old.add(colores.voto_mayoritario(
                                    color_votos[old]))
                            if puente_exige_color and col_nuevo not in cols_old:
                                continue
                            # la nueva debe estar más adelante hacia la salida
                            # (no una volqueta que recién entra a la imagen)
                            if (proy_punto((cxn, cyn), a, b)
                                    < proy_punto((ox, oy), a, b) - 0.02 * w):
                                continue
                            d = ((cxn - ox) ** 2 + (cyn - oy) ** 2) ** 0.5
                            if d <= md:
                                md, mejor = d, old
                        if mejor is not None:
                            alias[raw] = mejor
                            print(f"{tag} {datetime.now():%H:%M:%S} id {raw} "
                                  f"= continuación del id {mejor} (salto de "
                                  "imagen)")
                    tid = alias.get(raw, raw)
                    ultimo_info[tid] = (t, (cxn, cyn), c)
                visto[tid] = t
                if solo_cargadas:
                    if c in carga_ids:
                        carga_votos[tid][0] += 1
                    elif c in vacia_ids:
                        carga_votos[tid][1] += 1
                x1, y1, x2, y2 = box
                dest_votos = color_votos[tid]
                if (color_solo_salida and proy_punto(
                        ((x1 + x2) / 2, (y1 + y2) / 2), a, b)
                        < -color_margen * w):
                    dest_votos = color_votos_atras[tid]   # aún de espaldas
                if c in color_por_clase:           # color según el modelo
                    dest_votos[color_por_clase[c]] += 1
                elif usar_pixeles and min(x2 - x1, y2 - y1) >= color_min_px:
                    rec = frame[max(0, int(y1)):int(y2), max(0, int(x1)):int(x2)]
                    col, _ = colores.clasificar(
                        rec, region=color_region, params=color_params,
                        matices=color_matices, alias=color_alias)
                    dest_votos[col] += 1

                if (lector.activo and intentos[tid] < 8
                        and frame_n % ocr_cada == 0 and (x2 - x1) >= 80):
                    intentos[tid] += 1
                    num = lector.leer(frame, box)
                    if num:
                        votos[tid][num] += 1

                centro = ((x1 + x2) / 2, (y1 + y2) / 2)
                hp = hist_pos[tid]
                hp.append((t, centro[0], centro[1]))
                while len(hp) > 1 and t - hp[0][0] > 2.0:
                    hp.popleft()
                if t - hp[0][0] >= 1.0:       # velocidad medida sobre >= 1 s
                    vel_tid[tid] = (((centro[0] - hp[0][1]) ** 2
                                     + (centro[1] - hp[0][2]) ** 2) ** 0.5
                                    / (t - hp[0][0]) / w)
                else:
                    vel_tid[tid] = 0.0
                if zona and (zona[0] * w <= centro[0] <= zona[2] * w
                             and zona[1] * h <= centro[1] <= zona[3] * h):
                    if not zona_quieta or vel_tid[tid] <= zona_quieta:
                        zona_s[tid] += intervalo_proceso
                if tolvas and tolva_modo == "excavadora":
                    mejor_n, mejor_d = None, exc_dist * w
                    for nom_t, (eb, te) in exc_pos.items():
                        if t - te > 60:        # excavadora no vista hace rato
                            continue
                        d_ = hueco_cajas(box, eb)
                        if d_ <= mejor_d:
                            mejor_d, mejor_n = d_, nom_t
                    if mejor_n and (not tolva_quieta
                                    or vel_tid[tid] <= tolva_quieta):
                        tolva_s[tid][mejor_n] += intervalo_proceso
                else:
                    for tv in tolvas:
                        z_ = tv["zona"]
                        if (z_[0] * w <= centro[0] <= z_[2] * w
                                and z_[1] * h <= centro[1] <= z_[3] * h
                                and (not tolva_quieta
                                     or vel_tid[tid] <= tolva_quieta)):
                            tolva_s[tid][tv["nombre"]] += intervalo_proceso
                if tolvas and tolva_s.get(tid):
                    for nt_, sg_ in tolva_s[tid].items():
                        if sg_ >= tolva_min_s:
                            tolva_reciente[nt_] = (t, color_final(tid))
                if tolvas and not zona and tolva_s.get(tid):
                    zona_s[tid] = max(tolva_s[tid].values())
                s_now = side_of_line(centro, a, b)
                if tolerante or cargada_perdida_s > 0 or confirmar_s > 0:
                    tol_eval.discard(tid)
                    carg_eval.discard(tid)
                    lx_, ly_ = b[0] - a[0], b[1] - a[1]
                    ln_ = max((lx_ * lx_ + ly_ * ly_) ** 0.5, 1e-6)
                    dist_ = abs(lx_ * (centro[1] - a[1])
                                - ly_ * (centro[0] - a[0])) / ln_
                    lado_sal = -1 if sentido_salida == "out" else 1
                    proy = dist_ if s_now * lado_sal > 0 else -dist_
                    proy_ult[tid] = proy
                    proy_min[tid] = min(proy, proy_min.get(tid, proy))
                s_prev = ultimo_lado.get(tid)
                ultimo_lado[tid] = s_now
                prev_c = ultimo_centro.get(tid)
                ultimo_centro[tid] = centro
                if not (s_prev is not None and s_prev * s_now < 0):
                    continue
                if not within_segment(centro, a, b):
                    if not (cruce_tray and prev_c is not None
                            and cruza_linea(prev_c, centro, a, b, linea_ext)):
                        continue

                sentido = "in" if s_prev < 0 < s_now else "out"
                if sentido in contado[tid]:
                    continue
                if (sentido == sentido_salida and reingreso_s
                        and t - t_entrada.get(tid, -1e9) < reingreso_s):
                    print(f"{tag} {datetime.now():%H:%M:%S} cruce ignorado "
                          f"(id {tid}): acaba de entrar, no es una salida")
                    continue
                if (usa_zona and sentido == sentido_salida
                        and zona_s[tid] < zona_min_s):
                    contado[tid].add(sentido)
                    print(f"{tag} {datetime.now():%H:%M:%S} ignorada (id {tid}): "
                          f"no pasó por la zona de carga")
                    continue
                if (solo_cargadas and sentido == sentido_salida
                        and carga_votos[tid][1] > carga_votos[tid][0]):
                    # El modelo la ve claramente vacía: no cuenta. Si duda
                    # (empate, poca luz de noche) se cuenta, porque el sentido
                    # de cruce ya deja fuera a las vacías.
                    continue
                if sentido == sentido_salida:
                    programar_salida(tid, t, res, "cruce")
                    continue
                contado[tid].add(sentido)
                t_entrada[tid] = t
                unidad = (votos[tid].most_common(1)[0][0]
                          if votos[tid] else None)
                color = color_final(tid)
                clave = color or "sin color"
                last_cruce = t
                if True:
                    log_evento(con, cam, "retorno", unidad=unidad,
                               sentido=sentido, color=color)
                    last_retorno = t
                    if unidad and unidad in salidas:
                        ciclo = (t - salidas.pop(unidad)) / 60
                        log_evento(con, cam, "ciclo", unidad=unidad,
                                   valor=round(ciclo, 2), color=color)
                        if ciclo > retorno_max and unidad not in salida_alertada:
                            alertar(notifier, con, cam,
                                    "alerta_unidad_demora",
                                    f"⏱️ unidad {unidad} regresó tras "
                                    f"{ciclo:.1f} min (límite {retorno_max}).",
                                    unidad=unidad)
                        salida_alertada.discard(unidad)
                    elif sacar_pendiente(fifo, clave) is not None:
                        # Sin identificar la unidad: se empareja con la salida
                        # más antigua pendiente del MISMO color (FIFO).
                        ts_sal, ya_alertada = sacar_pendiente(
                            fifo, clave, quitar=True)
                        ciclo = (t - ts_sal) / 60
                        log_evento(con, cam, "ciclo", valor=round(ciclo, 2),
                                   color=color)
                        cual = f"{color} " if color else ""
                        if ya_alertada:
                            log_evento(con, cam, "reanudado_retorno",
                                       color=color)
                            notifier.send(
                                f"✅ {cam['frente']} · {name}: la volqueta "
                                f"{cual}demorada regresó tras {ciclo:.0f} min.")
                        elif ciclo > retorno_max:
                            alertar(notifier, con, cam,
                                    "alerta_retorno_demora",
                                    f"⏱️ una volqueta {cual}regresó tras "
                                    f"{ciclo:.1f} min (límite {retorno_max}).")

                if activa["paro"] is not None:
                    mins = (t - activa["paro"]) / 60
                    log_evento(con, cam, "reanudado_paro")
                    notifier.send(f"✅ {cam['frente']} · {name}: volquetas "
                                  f"reanudadas tras {mins:.0f} min.")
                    activa["paro"] = None

            # ---- conteo tolerante: volquetas que se pierden de vista --------
            if ((tolerante or cargada_perdida_s > 0) and en_horario
                    and cuenta_viajes):
                if tolerante:
                    for k in [k for k, v in visto.items()
                              if t - v >= tol_perdida_s and k in proy_ult
                              and k not in tol_eval
                              and sentido_salida not in contado[k]]:
                        tol_eval.add(k)
                        en_zona = (not usa_zona) or zona_s[k] >= zona_min_s
                        cerca = proy_ult[k] >= -tol_margen * w
                        avanzo = proy_ult[k] - proy_min[k] >= tol_avance * w
                        vacia = (solo_cargadas
                                 and carga_votos[k][1] > carga_votos[k][0])
                        if (en_zona and cerca and avanzo and not vacia
                                and (not tol_tramo or en_tramo(k))
                                and t - t_entrada.get(k, -1e9) >= reingreso_s):
                            programar_salida(k, t, res, "tolerante")
                if cargada_perdida_s > 0:
                    for k in [k for k, v in visto.items()
                              if t - v >= cargada_perdida_s and k in proy_ult
                              and k not in carg_eval
                              and sentido_salida not in contado[k]]:
                        carg_eval.add(k)
                        cargo = dwell_real(k) >= min_carga_s
                        avanzo = proy_ult[k] - proy_min[k] >= tol_avance * w
                        vacia = (solo_cargadas
                                 and carga_votos[k][1] > carga_votos[k][0])
                        if (cargo and avanzo and not vacia
                                and (not tol_tramo or en_tramo(k))
                                and t - t_entrada.get(k, -1e9) >= reingreso_s):
                            programar_salida(k, t, res, "cargada perdida")

            # ---- salidas por confirmar (¿no volvió hacia la entrada?) --------
            for it_ in list(confirmando):
                if t - it_[1] >= confirmar_s:
                    confirmando.remove(it_)
                    k_ = it_[0]
                    visible_ = t - visto.get(k_, -1e9) <= 1.0
                    # si hubo un corte/salto de imagen después del cruce, no se
                    # puede juzgar por el movimiento (la imagen no avanzó)
                    hubo_corte = any(x >= it_[1] for x in saltos_t)
                    if (visible_ and confirm_avance > 0 and not hubo_corte
                            and proy_ult.get(k_, it_[3]) - it_[3]
                            < confirm_avance * w
                            and proy_ult.get(k_, it_[3]) >= it_[3] - confirm_retro * w):
                        contado[k_].discard(sentido_salida)
                        print(f"{tag} {datetime.now():%H:%M:%S} cruce "
                              f"descartado (id {k_}): quedó parada junto a la "
                              "línea (no se alejó)")
                    elif proy_ult.get(k_, it_[3]) < it_[3] - confirm_retro * w:
                        contado[k_].discard(sentido_salida)
                        contado[k_].add("in")
                        t_entrada[k_] = t
                        print(f"{tag} {datetime.now():%H:%M:%S} cruce "
                              f"descartado (id {k_}): volvió hacia la entrada "
                              "(era una volqueta que entraba)")
                    else:
                        programar_salida_directo(k_, it_[1], res, it_[2])

            # ---- viajes esperando su color definitivo ---------------------
            for it_ in list(pendientes):
                if t - it_[1] >= color_espera_s:
                    pendientes.remove(it_)
                    finalizar_salida(it_[0], t, res, it_[2])

            # ---- conteo por carga (cámara móvil) --------------------------
            if modo_carga and cuenta_viajes and en_horario:
                cargando = []
                for (x1, y1, x2, y2), col_c in camiones:
                    for mx1, my1, mx2, my2 in materiales:
                        mcx, mcy = (mx1 + mx2) / 2, (my1 + my2) / 2
                        if x1 <= mcx <= x2 and y1 <= mcy <= y2:
                            cargando.append(col_c or "sin color")
                            break
                if cargando:
                    col_ahora = Counter(cargando).most_common(1)[0][0]
                    # otro color sostenido: es otra volqueta -> sesión nueva
                    if (ses is not None and ses["contado"]
                            and col_ahora != ses["color"]):
                        if ses["otro_desde"] is None:
                            ses["otro_desde"] = t
                        elif t - ses["otro_desde"] >= cambio_color_s:
                            ses = None
                    elif ses is not None:
                        ses["otro_desde"] = None
                    if ses is None:
                        ses = {"ini": t, "ult": t, "votos": Counter(),
                               "contado": False, "color": None,
                               "otro_desde": None}
                    ses["ult"] = t
                    ses["votos"].update(cargando)
                    if not ses["contado"] and t - ses["ini"] >= carga_min_s:
                        color = ses["votos"].most_common(1)[0][0]
                        ses["contado"], ses["color"] = True, color
                        if (enfriamiento_s and ult_viaje[1] == color
                                and t - ult_viaje[0] < enfriamiento_s):
                            # misma volqueta que se partió en dos sesiones
                            print(f"{tag} {datetime.now():%H:%M:%S} viaje "
                                  f"ignorado (color {color}): hace "
                                  f"{t - ult_viaje[0]:.0f} s ya se contó uno "
                                  f"igual (enfriamiento {enfriamiento_s:g} s)")
                        else:
                            ult_viaje[:] = [t, color]
                            color_db = None if color == "sin color" else color
                            ev_id = log_evento(con, cam, "viaje",
                                               sentido="carga", color=color_db)
                            if capturar_viajes:
                                guardar_captura(res, name, color_db, ev_id,
                                                frame=frame)
                            print(f"{tag} {datetime.now():%H:%M:%S} viaje "
                                  f"(carga, color {color})")
                            last_cruce = t
                            if activa["paro"] is not None:
                                mins = (t - activa["paro"]) / 60
                                log_evento(con, cam, "reanudado_paro")
                                notifier.send(f"✅ {cam['frente']} · {name}: "
                                              f"volquetas reanudadas tras "
                                              f"{mins:.0f} min.")
                                activa["paro"] = None
                elif ses is not None and t - ses["ult"] >= fin_sesion_s:
                    ses = None
            elif modo_carga:
                ses = None

            # ---- cámara en la excavadora: la escena se mueve = trabaja ----
            if cam_en_exc and ref is not None:
                ratio_g = movimiento_en_caja(gray, ref, (0, 0, w, h), escala)
                n_vis = 1
                n_act = 1 if ratio_g >= umbral_cam else 0
                exc_info.append(((20, 60, w, h), ratio_g, bool(n_act)))

            # ---- estado de excavadoras (suavizado) ----------------------
            act_hist.append((t, n_act))
            while act_hist and t - act_hist[0][0] > SUAVIZADO_S:
                act_hist.popleft()
            n_act_s = max(n for _, n in act_hist)
            if n_vis > 0:
                ultima_visible = t
            if esperadas == 0 or n_act_s >= esperadas:
                ultimo_ok = t
                if activa["exc"] is not None:
                    mins = (t - activa["exc"]) / 60
                    log_evento(con, cam, "reanudado_excavadora")
                    notifier.send(f"✅ {cam['frente']} · {name}: excavadora "
                                  f"activa de nuevo tras {mins:.0f} min.")
                    activa["exc"] = None

            # ---- alertas por tiempo --------------------------------------
            if en_horario:
                if esperadas and activa["exc"] is None \
                        and t - ultimo_ok >= exc_inact_min * 60:
                    mins = (t - ultimo_ok) / 60
                    if t - ultima_visible >= exc_inact_min * 60:
                        msg = (f"🚧 no se detecta excavadora hace "
                               f"{mins:.0f} min.")
                    else:
                        msg = (f"🚧 excavadora sin movimiento hace "
                               f"{mins:.0f} min ({n_act_s}/{esperadas} "
                               "activas).")
                    activa["exc"] = ultimo_ok
                    alertar(notifier, con, cam, "alerta_excavadora", msg)

                if cuenta_viajes:
                    # Retorno demorado (salidas sin unidad identificada, FIFO)
                    for k, q in fifo.items():
                        while q and t - q[0][0] > 3600:
                            q.popleft()   # salida nunca vista de regreso
                        cual = "" if k == "sin color" else f"{k} "
                        for item in q:
                            if (not item[1]
                                    and t - item[0] >= retorno_max * 60):
                                item[1] = True
                                alertar(notifier, con, cam,
                                        "alerta_retorno_demora",
                                        f"⏱️ una volqueta {cual}lleva "
                                        f"{(t - item[0]) / 60:.0f} min sin "
                                        f"volver (límite {retorno_max}).")
                    # Retorno demorado por unidad (modo OCR)
                    for u, ts_sal in list(salidas.items()):
                        if (u not in salida_alertada
                                and t - ts_sal >= retorno_max * 60):
                            salida_alertada.add(u)
                            alertar(notifier, con, cam,
                                    "alerta_unidad_demora",
                                    f"⏱️ unidad {u} lleva "
                                    f"{(t - ts_sal) / 60:.0f} min sin volver "
                                    f"(límite {retorno_max}).", unidad=u)
                    # Paro total de volquetas
                    if (activa["paro"] is None
                            and t - last_cruce >= paro_vol_min * 60):
                        mins = (t - last_cruce) / 60
                        activa["paro"] = last_cruce
                        alertar(notifier, con, cam, "alerta_paro_volquetas",
                                f"🚨 sin movimiento de volquetas hace "
                                f"{mins:.0f} min. Viajes hoy: "
                                f"{viajes_hoy(con, cam)}.")

            # ---- muestra periódica para el reporte -----------------------
            if t - ultima_muestra >= MUESTRA_S:
                ultima_muestra = t
                if en_horario:
                    con.execute(
                        "INSERT INTO muestras VALUES (?,?,?,?,?,?)",
                        (ahora(), name, cam["frente"], n_vis, n_act_s,
                         n_vol))
                    con.commit()

            # ---- limpieza de memoria -------------------------------------
            if t - ultimo_prune >= PRUNE_S:
                ultimo_prune = t
                viejos = [k for k, v in visto.items() if t - v > PRUNE_S]
                for k in [k for k, v in ultimo_info.items()
                          if t - v[0] > max(puente_s, 1)]:
                    ultimo_info.pop(k, None)
                for k in [k for k, v in alias.items() if v in viejos]:
                    alias.pop(k, None)
                if len(raw_vistos) > 5000:
                    raw_vistos.clear()
                for k in viejos:
                    for d in (ultimo_lado, ultimo_centro, t_entrada, contado, votos,
                              intentos, visto,
                              carga_votos, color_votos, zona_s, proy_min,
                              proy_ult, hist_pos, vel_tid, tolva_s):
                        d.pop(k, None)
                    tol_eval.discard(k)

            # ---- ventana de calibración ----------------------------------
            if show:
                vis = res.plot()
                pa, pb = (int(a[0]), int(a[1])), (int(b[0]), int(b[1]))
                if not modo_carga:
                    cv2.line(vis, pa, pb, (0, 0, 255), 3)
                    # Flecha = sentido "in" (hacia el lado positivo de la línea)
                    nx, ny = -(b[1] - a[1]), (b[0] - a[0])
                    norma = max((nx * nx + ny * ny) ** 0.5, 1e-6)
                    mid = ((pa[0] + pb[0]) // 2, (pa[1] + pb[1]) // 2)
                    tip = (int(mid[0] + nx / norma * 70),
                           int(mid[1] + ny / norma * 70))
                    cv2.arrowedLine(vis, mid, tip, (255, 255, 0), 3)
                    cv2.putText(vis, "IN", tip, cv2.FONT_HERSHEY_SIMPLEX, 0.9,
                                (255, 255, 0), 2)
                if zona:
                    zp = (int(zona[0] * w), int(zona[1] * h),
                          int(zona[2] * w), int(zona[3] * h))
                    cv2.rectangle(vis, zp[:2], zp[2:], (0, 215, 255), 2)
                    cv2.putText(vis, "zona de carga", (zp[0], zp[1] - 6),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 215, 255), 2)
                for i_, tv in enumerate(tolvas):
                    z_ = tv["zona"]
                    col_t = [(255, 128, 0), (255, 0, 255), (0, 255, 128),
                             (128, 128, 255)][i_ % 4]
                    cv2.rectangle(vis, (int(z_[0] * w), int(z_[1] * h)),
                                  (int(z_[2] * w), int(z_[3] * h)), col_t, 2)
                    cv2.putText(vis, tv["nombre"],
                                (int(z_[0] * w) + 4, int(z_[1] * h) + 18),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.55, col_t, 2)
                if usa_zona and not modo_carga:
                    for box_, c_, tid_ in zip(xyxy, cls, tids):
                        if tid_ is not None and c_ in vol_ids:
                            cv2.putText(
                                vis, f"zona {zona_s[tid_]:.0f}s v{vel_tid.get(tid_, 0):.3f}",
                                (int(box_[0]), min(h - 8, int(box_[3]) + 20)),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 215, 255), 2)
                for (x1, y1, x2, y2), ratio, act in exc_info:
                    col = (0, 255, 0) if act else (0, 0, 255)
                    cv2.putText(vis, f"mov {ratio:.3f}",
                                (int(x1), max(20, int(y1) - 8)),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.7, col, 2)
                if modo_carga:
                    cargado = (f"{int(t - ses['ini'])} s con carga"
                               if ses is not None else "sin carga")
                    info = (f"{name} | modo CARGA | viajes hoy: "
                            f"{viajes_hoy(con, cam)} | material: "
                            f"{len(materiales)} | {cargado}")
                else:
                    info = (f"{name} | viajes hoy: {viajes_hoy(con, cam)} "
                            f"| salida='{sentido_salida}'")
                    if tolvas:
                        por_t = viajes_hoy_tolvas(con, cam)
                        info += " | " + " ".join(
                            f"{tv['nombre']}: {por_t.get(tv['nombre'], 0)}"
                            for tv in tolvas)
                cv2.putText(vis, info, (20, 35),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)
                cv2.imshow(name, vis)
                tecla = cv2.waitKey(1) & 0xFF
                if tecla == ord("s"):      # guardar este cuadro para entrenar
                    d = Path("dataset") / "fallos"
                    d.mkdir(parents=True, exist_ok=True)
                    ruta = d / f"{name}_{datetime.now():%Y%m%d_%H%M%S}.png"
                    cv2.imwrite(str(ruta), frame)
                    print(f"{tag} guardada {ruta}")
                if tecla == ord("q"):
                    break
    except KeyboardInterrupt:
        pass
    finally:
        cap.release()
        con.close()
        cv2.destroyAllWindows()


# --------------------------------------------------------------------------- #
# Supervisor
# --------------------------------------------------------------------------- #
def validar_config(cfg):
    model = YOLO(cfg.get("modelo", "yolov8n.pt"))
    nombres_vol = (cfg.get("clases_volqueta", ["truck"])
                   + cfg.get("clases_volqueta_cargada", [])
                   + cfg.get("clases_volqueta_vacia", [])
                   + [n for lst in cfg.get("clases_volqueta_color", {}).values()
                      for n in lst])
    if not ids_por_nombre(model, nombres_vol):
        raise SystemExit(
            "El modelo no tiene ninguna clase de volqueta. Clases del "
            f"modelo: {list(model.names.values())}")
    if not ids_por_nombre(model, cfg.get("clases_excavadora", ["excavator"])):
        print("[AVISO] El modelo no tiene clase de excavadora: las cámaras "
              "con línea no avisarán de excavadora quieta hasta reentrenar. "
              "(Las cámaras montadas en la excavadora, como El Pincho, "
              "usan el movimiento de la imagen y no dependen de esto.)")
    if not (ids_por_nombre(model, cfg.get("clases_volqueta_cargada", []))
            and ids_por_nombre(model, cfg.get("clases_volqueta_vacia", []))):
        print("[INFO] Sin clases cargada/vacía (es lo normal): las cámaras "
              "con línea cuentan por sentido de cruce y El Pincho por "
              "carga en la tolva.")
    if any(c.get("modo_conteo") == "carga" for c in cfg["camaras"]) \
            and not ids_por_nombre(model, cfg.get("clases_material", [])):
        print("[AVISO] Hay cámaras con modo_conteo 'carga' pero el modelo "
              "no tiene la clase de material en tolva (clases_material).")
    del model


def main():
    ap = argparse.ArgumentParser(description="Monitor de frentes")
    ap.add_argument("--config", default="config_frentes.json")
    ap.add_argument("--solo", help="Ejecutar solo esta cámara, con ventana")
    args = ap.parse_args()

    with open(args.config, encoding="utf-8") as f:
        cfg = json.load(f)
    db_connect(cfg.get("db", "operacion.db")).close()
    validar_config(cfg)

    if args.solo:
        cam = next(c for c in cfg["camaras"] if c["nombre"] == args.solo)
        run_camera(cam, cfg, show=True)
        return

    notifier = Notifier()

    def spawn(cam):
        proc = mp.Process(target=run_camera, args=(cam, cfg, False),
                          name=cam["nombre"], daemon=True)
        proc.start()
        return proc

    procs = {c["nombre"]: (c, spawn(c)) for c in cfg["camaras"]
             if c.get("activa", True)}   # "activa": false = cámara guardada, sin correr
    notifier.send(f"▶️ Monitoreo iniciado: {len(procs)} cámara(s).")
    try:
        while True:
            time.sleep(10)
            for nombre, (cam, proc) in list(procs.items()):
                if not proc.is_alive():
                    notifier.send(f"♻️ {cam['frente']} · {nombre}: proceso "
                                  "caído, reiniciando.")
                    procs[nombre] = (cam, spawn(cam))
    except KeyboardInterrupt:
        print("Deteniendo...")
        for _, proc in procs.values():
            proc.terminate()


if __name__ == "__main__":
    mp.set_start_method("spawn", force=True)
    main()

# --------------------------------------------------------------------------- #
# Notas
# --------------------------------------------------------------------------- #
# MODELO PROPIO (necesario para excavadoras):
#   1. Graba 1-2 días de video de cada frente (distintas horas y clima).
#   2. Extrae 500-1500 fotogramas y etiquétalos (Roboflow, CVAT, Label Studio)
#      con las clases: volqueta, excavadora.
#   3. Entrena:  yolo detect train data=data.yaml model=yolov8s.pt epochs=60
#   4. Pon la ruta de best.pt en "modelo" del JSON.
#
# UMBRAL DE MOVIMIENTO (excavadoras):
#   Con --solo se muestra "mov 0.0xx" sobre cada excavadora (verde = activa).
#   Observa el valor con la excavadora trabajando y parada, y fija
#   "umbral_movimiento" entre ambos (típico 0.01-0.05).
#
# SENTIDO DE LA LÍNEA:
#   La flecha amarilla "IN" muestra hacia dónde se considera "in". Si las
#   volquetas cargadas salen en el sentido de la flecha, pon
#   "sentido_salida": "in"; si salen en contra, "out".
#
# DOS CÁMARAS EN EL MISMO FRENTE:
#   Para no contar dos veces el mismo viaje, solo una debe tener
#   "cuenta_viajes": true; la otra puede usarse solo para excavadoras.
#
# IDENTIFICAR CADA VOLQUETA:
#   El seguimiento solo recuerda un vehículo mientras está en cámara. Para
#   medir el ciclo de CADA volqueta (salida -> retorno) hay que reconocerla
#   entre pasadas: lo práctico es pintar un número grande (puerta/costado/
#   techo) y activar "identificar_unidad_ocr". Sin eso, cada salida se
#   empareja con el siguiente retorno (FIFO): sirve para saber que "alguna
#   volqueta lleva más de 11 min fuera", pero no cuál; si una volqueta se
#   sale por otra ruta o una detección falla, los emparejamientos pueden
#   desfasarse (las salidas sin retorno se descartan a la hora).
