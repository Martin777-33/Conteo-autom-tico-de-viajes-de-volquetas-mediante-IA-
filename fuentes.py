#!/usr/bin/env python3
"""
Fuentes de video para el monitor: cámara RTSP, archivo de video, webcam o una
REGIÓN DE LA PANTALLA.

La región de pantalla sirve cuando solo puedes ver la cámara en una app (EZVIZ
Studio, un emulador con Tapo/Smart Life, la web de Tuya): el programa "mira" el
rectángulo donde se ve esa cámara y lo trata como si fuera su video.

    "fuente": "rtsp://usuario:clave@192.168.1.50:554/stream1"   # cámara
    "fuente": "video.mp4"                                       # archivo
    "fuente": "pantalla:100,200,640,360"                        # x,y,ancho,alto

Para obtener x,y,ancho,alto de cada cámara en pantalla:
    python capturar_boton.py --region      (en la carpeta anti_pausa)
o con este mismo archivo:
    python fuentes.py --region

Limitaciones de la región de pantalla (importan):
  * La ventana de la cámara debe estar visible, sin tapar y sin moverse; la
    sesión de Windows, desbloqueada y con la pantalla encendida.
  * La calidad es la que se ve en pantalla: un mosaico pequeño (por ejemplo
    245x130 px) sirve poco para distinguir cargada/vacía o el color. Agranda
    la cámara en la app (ideal: 640x360 px o más por cámara).
  * Usa el monitor principal. Los emuladores deben tener la escala de pantalla
    de Windows en 100 % (o la misma con la que mediste la región).

Requisitos:  pip install mss opencv-python numpy
"""

import argparse
import time

import cv2
import numpy as np


def _dpi_aware():
    try:
        import ctypes
        ctypes.windll.user32.SetProcessDPIAware()   # coordenadas reales (Windows)
    except Exception:  # noqa: BLE001
        pass


def _grabador_mss():
    import mss
    sct = mss.mss()

    def capturar(x, y, w, h):
        img = np.asarray(sct.grab({"left": x, "top": y, "width": w,
                                   "height": h}))
        return cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
    return capturar


def _grabador_pil():
    from PIL import ImageGrab

    def capturar(x, y, w, h):
        img = ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=False)
        return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
    return capturar


class CapturaPantalla:
    """Imita a cv2.VideoCapture (grab / retrieve / read / release) leyendo una
    región de la pantalla a `fps` cuadros por segundo."""

    def __init__(self, region, fps=10, grabador=None):
        partes = [int(float(v)) for v in str(region).split(",")]
        if len(partes) != 4 or partes[2] < 16 or partes[3] < 16:
            raise ValueError("Use 'pantalla:x,y,ancho,alto' (ancho y alto de "
                             "al menos 16 px)")
        self.x, self.y, self.w, self.h = partes
        self.fps = float(fps)
        self._siguiente = 0.0
        self._frame = None
        self._abierta = True
        if grabador is None:
            _dpi_aware()
            try:
                grabador = _grabador_mss()
            except ImportError:
                grabador = _grabador_pil()
        self._capturar = grabador

    def isOpened(self):
        return self._abierta

    def grab(self):
        if not self._abierta:
            return False
        espera = self._siguiente - time.time()
        if espera > 0:
            time.sleep(espera)               # limita la captura a `fps`
        self._siguiente = time.time() + 1.0 / self.fps
        try:
            self._frame = self._capturar(self.x, self.y, self.w, self.h)
        except Exception:  # noqa: BLE001
            self._frame = None
        return self._frame is not None

    def retrieve(self):
        if self._frame is None:
            return False, None
        return True, self._frame

    def read(self):
        return (self.retrieve() if self.grab() else (False, None))

    def release(self):
        self._abierta = False

    def set(self, *args):
        return False

    def get(self, prop):
        if prop == cv2.CAP_PROP_FPS:
            return self.fps
        if prop == cv2.CAP_PROP_FRAME_WIDTH:
            return float(self.w)
        if prop == cv2.CAP_PROP_FRAME_HEIGHT:
            return float(self.h)
        return 0.0


def abrir_fuente(fuente, fps_pantalla=10):
    """Abre RTSP / archivo / webcam / 'pantalla:x,y,w,h'."""
    texto = str(fuente)
    if texto.lower().startswith("pantalla:"):
        return CapturaPantalla(texto.split(":", 1)[1], fps=fps_pantalla)
    src = int(texto) if texto.isdigit() else texto
    cap = cv2.VideoCapture(src)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)   # menos retraso en RTSP
    return cap


def _region_interactiva(espera=5):
    _dpi_aware()
    import pyautogui

    def esquina(txt):
        for n in range(espera, 0, -1):
            print(f"\r{txt}: {n} s ", end="", flush=True)
            time.sleep(1)
        p = pyautogui.position()
        print(f"\r{txt}: ({p[0]}, {p[1]})        ")
        return int(p[0]), int(p[1])
    p1 = esquina("Mouse en la esquina SUPERIOR IZQUIERDA de la cámara")
    p2 = esquina("Mouse en la esquina INFERIOR DERECHA de la cámara")
    x1, x2 = sorted((p1[0], p2[0]))
    y1, y2 = sorted((p1[1], p2[1]))
    print(f'\nPega esto en "fuente":  "pantalla:{x1},{y1},{x2 - x1},{y2 - y1}"')


def _roi_a_region(roi, escala, monitor):
    """ROI (en la imagen mostrada, ya escalada) -> region real de pantalla."""
    x, y, w, h = (int(round(v / escala)) for v in roi)
    return x + monitor["left"], y + monitor["top"], w, h


def _guardar_en_config(config, camara, texto):
    import json
    with open(config, encoding="utf-8") as fh:
        cfg = json.load(fh)
    for c in cfg["camaras"]:
        if c["nombre"] == camara:
            c["fuente"] = texto
            with open(config, "w", encoding="utf-8") as fh:
                json.dump(cfg, fh, indent=2, ensure_ascii=False)
            return True
    nombres = [c["nombre"] for c in cfg["camaras"]]
    print(f"[ERROR] No existe la cámara '{camara}'. Opciones: {nombres}")
    return False


def _seleccionar_region(camara=None, config="config_frentes.json", espera=5):
    """Toma una foto de TODA la pantalla y deja dibujar la región con el mouse
    (más fácil y exacto que apuntar esquinas con cuenta regresiva)."""
    _dpi_aware()
    import mss
    for n in range(espera, 0, -1):
        print(f"\rDeja visibles las cámaras y minimiza esta ventana: {n} s ",
              end="", flush=True)
        time.sleep(1)
    print()
    with mss.mss() as sct:
        mon = sct.monitors[1]
        img = cv2.cvtColor(np.asarray(sct.grab(mon)), cv2.COLOR_BGRA2BGR)
    alto, ancho = img.shape[:2]
    escala = min(1.0, 1500 / ancho, 850 / alto)
    vista = cv2.resize(img, (int(ancho * escala), int(alto * escala))) \
        if escala < 1 else img
    print("Se abrió la foto de tu pantalla. ARRASTRA un rectángulo SOLO sobre "
          "el video\n(sin barras, botones ni bordes negros) y pulsa ENTER. "
          "Con 'c' o Esc cancelas.")
    roi = cv2.selectROI("Arrastra sobre el VIDEO y pulsa ENTER", vista,
                        showCrosshair=False, fromCenter=False)
    cv2.destroyAllWindows()
    if roi[2] < 16 or roi[3] < 16:
        print("No se seleccionó una región válida.")
        return
    x, y, w, h = _roi_a_region(roi, escala, mon)
    texto = f"pantalla:{x},{y},{w},{h}"
    nombre = f"region_{camara or 'prueba'}.png"
    cv2.imwrite(nombre, img[y - mon["top"]:y - mon["top"] + h,
                            x - mon["left"]:x - mon["left"] + w])
    print(f'\nPega esto en "fuente":  "{texto}"')
    print(f"Revisa cómo quedó en {nombre} (debe verse solo el video).")
    if camara and _guardar_en_config(config, camara, texto):
        print(f"Guardado en {config} para {camara}.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Utilidades de fuentes de video")
    ap.add_argument("--region", action="store_true",
                    help="Obtener 'pantalla:x,y,ancho,alto' de una cámara")
    ap.add_argument("--seleccionar", action="store_true",
                    help="Dibujar la región con el mouse sobre una foto de la "
                         "pantalla (recomendado)")
    ap.add_argument("--camara", default=None,
                    help="Con --seleccionar: guarda el resultado en "
                         "config_frentes.json para esa cámara")
    ap.add_argument("--config", default="config_frentes.json")
    ap.add_argument("--espera", type=int, default=5)
    a = ap.parse_args()
    if a.seleccionar:
        _seleccionar_region(a.camara, a.config, a.espera)
    elif a.region:
        _region_interactiva(a.espera)
    else:
        ap.print_help()
