#!/usr/bin/env python3
"""
Reconocimiento del COLOR de una volqueta a partir de su recorte de imagen.

Se usa dentro de monitor_frentes.py (para contar los viajes por color) y
también se puede ejecutar solo, para calibrar con tus propias fotos:

    # Color de una caja dentro de una captura de pantalla (x1,y1,x2,y2):
    python colores.py --imagen captura.png --caja 885,365,1090,640

    # Color de todos los recortes de una carpeta (un recorte por volqueta):
    python colores.py --carpeta recortes/

Cómo decide:
  * Convierte la zona central de la caja a HSV y clasifica cada pixel:
      - con saturación alta -> roja / naranja / amarilla / verde / azul
      - con saturación baja -> blanca / gris
      - muy oscuros (parabrisas, llantas, sombras) -> no cuentan, salvo que
        casi todo sea negro (volqueta negra)
      - saturación intermedia (barro, polvo, tierra) -> se ignora
  * Gana el color vivo con más pixeles si llega a `min_cromatico`; si no, gana
    el color neutro (gris o blanca).
  * `alias` une colores parecidos (por defecto naranja -> amarilla).
  * En el monitor se vota cuadro a cuadro mientras la volqueta se acerca a la
    línea, así un mal cuadro no cambia el resultado.

Limitaciones (importan):
  * Una volqueta cubierta de barro, o con mucha sombra, tiende a verse "gris".
  * Si dos volquetas distintas tienen el mismo color, se cuentan juntas.
  * De noche, con focos y faros, el color se distorsiona: conviene calibrar
    con capturas nocturnas y, si no basta, pintar un número o una franja.

Requisitos:  pip install opencv-python numpy
"""

import argparse
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

# Umbrales (HSV de OpenCV: H 0-179, S 0-255, V 0-255)
PARAMS_DEFECTO = {
    "s_cromatico": 110,    # saturación mínima para considerar un color "vivo"
    "v_min_cromatico": 70, # brillo mínimo para color vivo (evita sombras)
    "s_neutro": 70,        # por debajo de esto, el pixel es blanco/gris/negro
    "v_blanco": 185,       # brillo mínimo para "blanca"
    "v_negro": 55,         # por debajo de esto, "negra"
    "min_cromatico": 0.10, # fracción de pixeles (sin contar negros) para que
                           # gane un color vivo
    "min_neutro": 0.20,    # fracción mínima para devolver un color neutro
    "min_negra": 0.60,     # fracción de pixeles negros para decir "negra"
}

# Rangos de matiz (H) de los colores vivos
MATICES_DEFECTO = {
    "roja": [(0, 8), (170, 179)],
    "naranja": [(9, 19)],
    "amarilla": [(20, 34)],
    "verde": [(35, 85)],
    "azul": [(95, 130)],
}

ALIAS_DEFECTO = {"naranja": "amarilla"}
REGION_DEFECTO = (0.15, 0.10, 0.85, 0.70)   # parte de la caja que se analiza
LADO_MAX = 64                                # reducción para ir rápido


def fracciones(recorte_bgr, region=REGION_DEFECTO, params=None, matices=None):
    """Fracción de pixeles de cada color. Devuelve (dict, n_pixeles_utiles)."""
    p = dict(PARAMS_DEFECTO)
    p.update(params or {})
    matices = matices or MATICES_DEFECTO
    h, w = recorte_bgr.shape[:2]
    if h < 4 or w < 4:
        return {}, 0
    x1, y1, x2, y2 = region
    sub = recorte_bgr[int(y1 * h): max(int(y2 * h), int(y1 * h) + 2),
                      int(x1 * w): max(int(x2 * w), int(x1 * w) + 2)]
    if sub.size == 0:
        return {}, 0
    esc = LADO_MAX / max(sub.shape[:2])
    if esc < 1:
        sub = cv2.resize(sub, None, fx=esc, fy=esc, interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]

    vivo = (S >= p["s_cromatico"]) & (V >= p["v_min_cromatico"])
    negro = V < p["v_negro"]
    neutro = (S < p["s_neutro"]) & ~negro
    n_total = int((vivo | neutro | negro).sum())   # barro/polvo no cuenta
    n = int((vivo | neutro).sum())                 # base: sin pixeles negros
    if n_total == 0:
        return {}, 0

    cuentas = {}
    for nombre, rangos in matices.items():
        m = np.zeros_like(vivo)
        for a, b in rangos:
            m |= (H >= a) & (H <= b)
        cuentas[nombre] = int((vivo & m).sum())
    cuentas["blanca"] = int((neutro & (V >= p["v_blanco"])).sum())
    cuentas["gris"] = int((neutro & (V < p["v_blanco"])).sum())
    fr = {k: v / max(n, 1) for k, v in cuentas.items()}
    fr["negra"] = int(negro.sum()) / n_total
    return fr, n


def clasificar(recorte_bgr, region=REGION_DEFECTO, params=None, matices=None,
               alias=None):
    """Devuelve (color, fracciones). color = 'desconocido' si no hay base."""
    p = dict(PARAMS_DEFECTO)
    p.update(params or {})
    alias = ALIAS_DEFECTO if alias is None else alias
    fr, n = fracciones(recorte_bgr, region, p, matices)
    if fr and fr.get("negra", 0) >= p["min_negra"]:
        return alias.get("negra", "negra"), fr
    if n < 30:
        return "desconocido", fr
    vivos = {k: fr[k] for k in (matices or MATICES_DEFECTO)}
    mejor = max(vivos, key=vivos.get)
    if vivos[mejor] >= p["min_cromatico"]:
        return alias.get(mejor, mejor), fr
    neutros = {k: fr[k] for k in ("gris", "blanca")}
    mejor = max(neutros, key=neutros.get)
    if neutros[mejor] >= p["min_neutro"]:
        return alias.get(mejor, mejor), fr
    return "desconocido", fr


def voto_mayoritario(votos, minimo=1):
    """Color con más votos (ignora 'desconocido' salvo que sea lo único)."""
    c = Counter({k: v for k, v in votos.items() if k != "desconocido"})
    if c and c.most_common(1)[0][1] >= minimo:
        return c.most_common(1)[0][0]
    return None


def _formato(fr):
    ordenado = sorted(fr.items(), key=lambda kv: -kv[1])
    return ", ".join(f"{k} {v * 100:.0f}%" for k, v in ordenado if v >= 0.03)


def main():
    ap = argparse.ArgumentParser(description="Calibrar el color de volquetas")
    ap.add_argument("--imagen", help="Captura completa")
    ap.add_argument("--caja", help="x1,y1,x2,y2 de la volqueta en la captura")
    ap.add_argument("--carpeta", help="Carpeta con recortes (uno por volqueta)")
    ap.add_argument("--sin-alias", action="store_true",
                    help="No unir naranja con amarilla")
    args = ap.parse_args()
    alias = {} if args.sin_alias else None

    if args.carpeta:
        archivos = sorted(p for p in Path(args.carpeta).iterdir()
                          if p.suffix.lower() in (".png", ".jpg", ".jpeg"))
        if not archivos:
            raise SystemExit("No hay imágenes en la carpeta.")
        for f in archivos:
            img = cv2.imread(str(f))
            if img is None:
                continue
            c, fr = clasificar(img, alias=alias)
            print(f"{f.name:32s} -> {c:12s} ({_formato(fr)})")
        return
    if args.imagen and args.caja:
        img = cv2.imread(args.imagen)
        if img is None:
            raise SystemExit(f"No se pudo leer {args.imagen}")
        x1, y1, x2, y2 = [int(v) for v in args.caja.split(",")]
        c, fr = clasificar(img[y1:y2, x1:x2], alias=alias)
        print(f"Color: {c}  ({_formato(fr)})")
        return
    ap.error("usa --imagen con --caja, o --carpeta")


if __name__ == "__main__":
    main()
