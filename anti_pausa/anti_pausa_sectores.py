#!/usr/bin/env python3
"""
Anti-pausa por sectores (Windows).

Mantiene el video en vivo de varias apps (EZVIZ Studio, emuladores con Tapo /
Smart Life, etc.) sin que se queden detenidas por los avisos de "Continuar".

Diferencias con el script de coordenadas fijas:
  * No hace clic a ciegas: busca en pantalla la IMAGEN del botón y solo hace
    clic si la ve (con la confianza mínima configurada). Si la ventana se
    mueve, el botón se encuentra igual.
  * Cada sector tiene su propia ventana (o región de pantalla) y su propia
    lista de botones. Si hay varias cámaras en una ventana y todas muestran el
    aviso, atiende todos los botones que vea.
  * No pelea con el usuario: si el mouse se movió hace pocos segundos, espera.
  * Devuelve el mouse a donde estaba y guarda un registro (CSV) de cada clic,
    para saber con qué frecuencia se pausa cada sector.
  * Si un botón sigue ahí tras varios clics, deja de insistir un rato y avisa.
  * Modo prueba (--seco): detecta y avisa, pero no hace clic.
  * Seguridad: mover el mouse a la esquina SUPERIOR IZQUIERDA de la pantalla
    detiene el programa (fail-safe de pyautogui), o Ctrl+C en la consola.

Sobre "confianza" (0 a 1): con 0.90 un botón casi idéntico (por ejemplo
"Continue" y "Continue 2") puede reconocerse con la plantilla del otro, y como
ambos son "continuar" normalmente da igual. Si necesitas distinguirlos, sube
la confianza a 0.97 o más. Si no encuentra botones que sí están, baja a 0.85.

Botones blancos sobre video (el ▶ de una cámara pausada): usa el modo "blanco",
que compara solo las zonas muy claras y por eso no depende del video de fondo:
    {"imagen": "botones/ezviz_play.png", "modo": "blanco",
     "umbral_blanco": 215, "confianza": 0.7}

Límites (importan):
  * Las ventanas de los sectores deben estar visibles y SIN taparse entre sí
    (un mosaico en pantalla), porque el clic se hace sobre la pantalla real.
  * La sesión de Windows debe estar desbloqueada y con la pantalla encendida.
  * Usa el monitor principal.

Requisitos:
    pip install pyautogui pillow opencv-python numpy pygetwindow

Uso:
    python capturar_boton.py --nombre ezviz_continue     # una vez por botón
    python anti_pausa_sectores.py --config sectores.json --seco --guardar-debug
    python anti_pausa_sectores.py --config sectores.json
"""

import argparse
import csv
import json
import os
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

REINTENTOS_MAX = 5     # clics seguidos sobre el mismo botón antes de pausar
BLOQUEO_S = 60         # pausa tras superar REINTENTOS_MAX
RELANZAR_APP_S = 60    # espera mínima entre reaperturas de una app


# --------------------------------------------------------------------------- #
# Acceso a la pantalla (solo Windows; se puede sustituir en las pruebas)
# --------------------------------------------------------------------------- #
class BackendWindows:
    def __init__(self):
        import pyautogui
        pyautogui.FAILSAFE = True
        pyautogui.PAUSE = 0.05
        self.pg = pyautogui
        try:
            import ctypes
            ctypes.windll.user32.SetProcessDPIAware()   # coordenadas reales
        except Exception:  # noqa: BLE001
            pass
        try:
            import pygetwindow
            self.gw = pygetwindow
        except ImportError:
            self.gw = None

    def tamano(self):
        s = self.pg.size()
        return int(s[0]), int(s[1])

    def captura(self, region=None):
        img = self.pg.screenshot(region=region)          # imagen PIL (RGB)
        return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)

    def pos(self):
        p = self.pg.position()
        return int(p[0]), int(p[1])

    def click(self, x, y):
        self.pg.click(x=int(x), y=int(y))

    def mover(self, x, y):
        self.pg.moveTo(int(x), int(y))

    def ventana(self, titulo):
        """(izq, arriba, ancho, alto) de la primera ventana visible cuyo
        título contenga `titulo`, o None."""
        if self.gw is None:
            raise SystemExit("Falta pygetwindow: pip install pygetwindow")
        for w in self.gw.getWindowsWithTitle(titulo):
            if getattr(w, "isMinimized", False) or w.width <= 0 or w.height <= 0:
                continue
            return int(w.left), int(w.top), int(w.width), int(w.height)
        return None

    def abrir(self, ruta):
        os.startfile(ruta)   # noqa: S606 (solo Windows)


# --------------------------------------------------------------------------- #
# Detección de botones por imagen
# --------------------------------------------------------------------------- #
def buscar_coincidencias(pantalla, plantilla, umbral, max_n=8):
    """Posiciones (x, y, ancho, alto, confianza) donde aparece la plantilla.
    Devuelve hasta max_n coincidencias sin solaparse entre sí."""
    ph, pw = plantilla.shape[:2]
    if pantalla.shape[0] < ph or pantalla.shape[1] < pw:
        return []
    res = cv2.matchTemplate(pantalla, plantilla, cv2.TM_CCOEFF_NORMED)
    res = np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)
    salida = []
    for _ in range(max_n):
        _, mx, _, loc = cv2.minMaxLoc(res)
        if mx < umbral:
            break
        x, y = loc
        salida.append((x, y, pw, ph, float(mx)))
        res[max(0, y - ph // 2): y + ph // 2 + 1,
            max(0, x - pw // 2): x + pw // 2 + 1] = -1.0   # evita repetir
    return salida


def binarizar(img, umbral_blanco):
    """Imagen en blanco y negro: 255 donde el pixel es muy claro. Sirve para
    reconocer iconos blancos (por ejemplo el botón ▶ de una cámara pausada)
    aunque el video de fondo sea distinto en cada cámara."""
    gris = img if img.ndim == 2 else cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return ((gris >= umbral_blanco).astype(np.uint8)) * 255


def recortar_region(r, tam):
    """Ajusta una región (izq, arriba, ancho, alto) a los límites de pantalla."""
    if r is None:
        return None
    l, t, w, h = [int(v) for v in r]
    W, H = tam
    l2, t2 = max(0, l), max(0, t)
    r2, b2 = min(W, l + w), min(H, t + h)
    if r2 - l2 < 10 or b2 - t2 < 10:
        return None
    return l2, t2, r2 - l2, b2 - t2


# --------------------------------------------------------------------------- #
# Configuración y ciclo principal
# --------------------------------------------------------------------------- #
def cargar_config(ruta):
    ruta = Path(ruta)
    cfg = json.loads(ruta.read_text(encoding="utf-8"))
    base = ruta.parent
    sectores = cfg.get("sectores", [])
    if not sectores:
        raise SystemExit("El archivo de configuración no tiene 'sectores'.")
    plantillas, faltan = {}, []
    for s in sectores:
        if "nombre" not in s or not s.get("botones"):
            raise SystemExit(f"Cada sector necesita 'nombre' y 'botones': {s}")
        s["_botones"] = []
        s["_opciones"] = {}
        for b in s["botones"]:
            # Un botón es una ruta, o un objeto con opciones:
            # {"imagen": "...", "modo": "blanco", "umbral_blanco": 215,
            #  "confianza": 0.7}
            opciones = b if isinstance(b, dict) else {}
            p = str(base / (opciones["imagen"] if opciones else b))
            s["_botones"].append(p)
            s["_opciones"][p] = opciones
            if p in plantillas:
                continue
            img = cv2.imread(p)
            if img is None:
                faltan.append(p)
                continue
            if float(img.std()) < 3:
                raise SystemExit(
                    f"La imagen {p} es casi de un solo color; captura el "
                    "botón incluyendo su texto o su borde.")
            plantillas[p] = img
    if faltan:
        raise SystemExit(
            "Faltan imágenes de botones (captúralas con capturar_boton.py):\n"
            + "\n".join(f"  - {p}" for p in faltan))
    return cfg, plantillas


def nuevo_estado():
    return {"pos": None, "t_mov": None, "visible": {}, "racha": {},
            "bloqueo": {}, "lanzado": {}}


def ejecutar_ciclo(cfg, be, plantillas, estado, seco=False, debug_dir=None,
                   registrar=lambda *a: None, log=print):
    ahora = time.time()
    pos0 = be.pos()
    if estado["pos"] is None:
        estado["pos"] = pos0
    if pos0 != estado["pos"]:                    # el usuario movió el mouse
        estado["pos"], estado["t_mov"] = pos0, ahora
    espera = float(cfg.get("pausa_si_usuario_activo_s", 3))
    usuario_activo = (estado["t_mov"] is not None
                      and ahora - estado["t_mov"] < espera)
    umbral = float(cfg.get("confianza", 0.9))
    tam = be.tamano()
    hizo_clic = False

    for s in cfg["sectores"]:
        nombre = s["nombre"]
        if "ventana" in s:
            r = be.ventana(s["ventana"])
            estaba = estado["visible"].get(nombre)
            estado["visible"][nombre] = r is not None
            if r is None:
                if estaba is not False:
                    log(f"[{nombre}] no se encuentra la ventana "
                        f"'{s['ventana']}' (¿cerrada o minimizada?)")
                if (s.get("app") and not seco
                        and ahora - estado["lanzado"].get(nombre, 0)
                        > RELANZAR_APP_S):
                    be.abrir(s["app"])
                    estado["lanzado"][nombre] = ahora
                    registrar(nombre, "", None, "abrir app")
                continue
            region = recortar_region(r, tam)
        else:
            region = recortar_region(s.get("region"), tam)
        ox, oy = (region[0], region[1]) if region else (0, 0)

        captura = be.captura(region)
        vista = captura.copy() if debug_dir else None

        for ruta_b in s["_botones"]:
            boton = Path(ruta_b).stem
            op = s["_opciones"].get(ruta_b, {})
            conf_min = float(op.get("confianza", umbral))
            if op.get("modo") == "blanco":
                ub = int(op.get("umbral_blanco", 215))
                coincidencias = buscar_coincidencias(
                    binarizar(captura, ub), binarizar(plantillas[ruta_b], ub),
                    conf_min)
            else:
                coincidencias = buscar_coincidencias(
                    captura, plantillas[ruta_b], conf_min)
            vistos = set()
            for (x, y, w, h, conf) in coincidencias:
                cx, cy = ox + x + w // 2, oy + y + h // 2
                # los reintentos se cuentan por POSICIÓN: si hay varias
                # cámaras con el mismo aviso, una atascada no frena a las otras
                key = (nombre, ruta_b, cx // 25, cy // 25)
                vistos.add(key)
                if vista is not None:
                    cv2.rectangle(vista, (x, y), (x + w, y + h),
                                  (0, 255, 0), 2)
                    cv2.putText(vista, f"{boton} {conf:.2f}", (x, max(15, y - 6)),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1)
                if seco:
                    registrar(nombre, boton, conf, "visto (modo seco)")
                    continue
                if estado["bloqueo"].get(key, 0) > ahora:
                    continue
                # espera mínima entre clics sobre el mismo botón (p. ej. "Retry":
                # la reconexión tarda unos segundos y un clic seguido la corta)
                if ahora - estado.setdefault("ultimo_clic", {}).get(key, 0) \
                        < float(op.get("espera_s", 0)):
                    continue
                if usuario_activo:
                    registrar(nombre, boton, conf, "pospuesto (usuario activo)")
                    continue
                # "una_vez": un solo clic mientras el botón siga visible
                # (p. ej. la barra Pausar/Volumen/Foto: un 2.º clic la volvería
                # a mostrar). Se rearma cuando el botón desaparece.
                hechos = estado.setdefault("hechos", set())
                if op.get("una_vez") and key in hechos:
                    continue
                # "clic_dx"/"clic_dy": el clic cae desplazado del centro de lo
                # detectado (para detectar una barra pero hacer clic en el video)
                be.click(cx + int(op.get("clic_dx", 0)),
                         cy + int(op.get("clic_dy", 0)))
                if op.get("una_vez"):
                    hechos.add(key)
                hizo_clic = True
                estado.setdefault("ultimo_clic", {})[key] = ahora
                registrar(nombre, boton, conf, "clic")
                estado["racha"][key] = estado["racha"].get(key, 0) + 1
                max_r = int(op.get("reintentos_max", REINTENTOS_MAX))
                bloq = float(op.get("bloqueo_s", BLOQUEO_S))
                if estado["racha"][key] >= max_r:
                    estado["bloqueo"][key] = ahora + bloq
                    estado["racha"][key] = 0
                    log(f"[{nombre}] el botón '{boton}' sigue ahí tras "
                        f"{max_r} clics; se pausa {bloq:g} s. "
                        "Revisa que la imagen del botón sea la correcta.")
                time.sleep(0.3)
            # rearma los "una_vez" de los botones que ya no aparecen
            hechos = estado.setdefault("hechos", set())
            for k in [k for k in hechos
                      if k[:2] == (nombre, ruta_b) and k not in vistos]:
                hechos.discard(k)
            # reinicia la racha de los botones que ya no aparecen
            for k in [k for k in estado["racha"]
                      if k[:2] == (nombre, ruta_b) and k not in vistos]:
                del estado["racha"][k]

        if vista is not None:
            Path(debug_dir).mkdir(parents=True, exist_ok=True)
            seguro = "".join(c if c.isalnum() else "_" for c in nombre)
            cv2.imwrite(str(Path(debug_dir) / f"{seguro}.png"), vista)

    if hizo_clic:                                  # devolver el mouse
        be.mover(*pos0)
        estado["pos"] = pos0


def abrir_log(ruta):
    nuevo = not Path(ruta).exists()
    fh = open(ruta, "a", newline="", encoding="utf-8")
    w = csv.writer(fh)
    if nuevo:
        w.writerow(["fecha_hora", "sector", "boton", "confianza", "accion"])
        fh.flush()

    def registrar(sector, boton, conf, accion):
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        w.writerow([ts, sector, boton, "" if conf is None else f"{conf:.3f}",
                    accion])
        fh.flush()
        extra = "" if conf is None else f" ({conf:.2f})"
        print(f"[{ts[11:]}] {sector} | {boton or '-'} | {accion}{extra}")
    return fh, registrar


def main():
    ap = argparse.ArgumentParser(description="Anti-pausa por sectores")
    ap.add_argument("--config", default="sectores.json")
    ap.add_argument("--seco", action="store_true",
                    help="Solo detectar y avisar, sin hacer clic")
    ap.add_argument("--guardar-debug", action="store_true",
                    help="Guarda en debug/ lo que ve el programa en cada sector")
    ap.add_argument("--una-vez", action="store_true",
                    help="Un solo ciclo y termina (para pruebas)")
    ap.add_argument("--log", default="anti_pausa_log.csv")
    args = ap.parse_args()

    cfg, plantillas = cargar_config(args.config)
    be = BackendWindows()
    estado = nuevo_estado()
    fh, registrar = abrir_log(args.log)
    intervalo = float(cfg.get("intervalo_s", 5))
    debug_dir = "debug" if args.guardar_debug else None

    print("=== ANTI-PAUSA POR SECTORES ===")
    print(f"{len(cfg['sectores'])} sector(es) | revisión cada {intervalo:g} s | "
          f"confianza {cfg.get('confianza', 0.9)}"
          + (" | MODO PRUEBA (sin clics)" if args.seco else ""))
    print("Detener: Ctrl+C, o mouse en la esquina superior izquierda.")
    try:
        while True:
            try:
                ejecutar_ciclo(cfg, be, plantillas, estado, args.seco,
                               debug_dir, registrar)
            except KeyboardInterrupt:
                raise
            except Exception as exc:  # noqa: BLE001
                if type(exc).__name__ == "FailSafeException":
                    print("Detenido: mouse en la esquina (fail-safe).")
                    break
                print(f"[Aviso] {type(exc).__name__}: {exc}")
            if args.una_vez:
                break
            time.sleep(intervalo)
    except KeyboardInterrupt:
        print("\nDetenido por el usuario.")
    finally:
        fh.close()


if __name__ == "__main__":
    main()
