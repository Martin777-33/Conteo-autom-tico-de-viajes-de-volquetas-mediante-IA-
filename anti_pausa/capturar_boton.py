#!/usr/bin/env python3
"""
Captura la imagen de un botón (o la región de una ventana) para usarla con
anti_pausa_sectores.py. Reemplaza a ver_coordenadas.py.

Uso:
    # 1) Haz que aparezca el aviso en pantalla (por ejemplo, "Continue").
    # 2) Ejecuta:
    python capturar_boton.py --nombre ezviz_continue
    #    Tienes 5 s para poner el mouse en la esquina SUPERIOR IZQUIERDA del
    #    botón (sin hacer clic) y otros 5 s para la INFERIOR DERECHA.
    #    Guarda botones/ezviz_continue.png

    # Para obtener la "region" de pantalla de un sector (para sectores.json):
    python capturar_boton.py --region

Consejos:
  * Recorta justo el botón. Que incluya su texto o su borde.
  * Evita zonas con video detrás (cambian en cada cuadro y la imagen no
    coincidiría). Si el botón es semitransparente sobre el video, recorta solo
    el texto.
  * Un botón por archivo. Hazlo con la misma escala de pantalla (zoom de
    Windows) con la que va a correr el programa.
"""

import argparse
import time
from pathlib import Path

import cv2

from anti_pausa_sectores import BackendWindows


def esquina(be, texto, espera, dormir=time.sleep):
    for n in range(int(espera), 0, -1):
        print(f"\r{texto}: {n} s ", end="", flush=True)
        dormir(1)
    p = be.pos()
    print(f"\r{texto}: capturada en {p}        ")
    return p


def ordenar(p1, p2):
    x1, x2 = sorted((p1[0], p2[0]))
    y1, y2 = sorted((p1[1], p2[1]))
    return x1, y1, x2, y2


def capturar_boton(be, nombre, carpeta="botones", espera=5, dormir=time.sleep):
    p1 = esquina(be, "Mouse en la esquina SUPERIOR IZQUIERDA del botón",
                 espera, dormir)
    p2 = esquina(be, "Mouse en la esquina INFERIOR DERECHA del botón",
                 espera, dormir)
    pantalla = be.captura()
    x1, y1, x2, y2 = ordenar(p1, p2)
    img = pantalla[y1:y2, x1:x2]
    h, w = img.shape[:2]
    if w < 8 or h < 8:
        raise SystemExit("El recorte es demasiado pequeño. Repite y separa "
                         "más las dos esquinas.")
    if float(img.std()) < 8:
        print("[AVISO] El recorte es casi de un solo color; incluye el texto "
              "o el borde del botón, o no se podrá reconocer.")
    ruta = Path(carpeta) / f"{nombre}.png"
    ruta.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(ruta), img)
    print(f"Guardado: {ruta} ({w}x{h} px)")
    return ruta, (w, h)


def capturar_region(be, espera=5, dormir=time.sleep):
    p1 = esquina(be, "Mouse en la esquina SUPERIOR IZQUIERDA de la zona",
                 espera, dormir)
    p2 = esquina(be, "Mouse en la esquina INFERIOR DERECHA de la zona",
                 espera, dormir)
    x1, y1, x2, y2 = ordenar(p1, p2)
    region = [x1, y1, x2 - x1, y2 - y1]
    print(f'Pega esto en el sector:  "region": {region}')
    print('Para el monitor de volquetas (config_frentes.json):  '
          f'"fuente": "pantalla:{region[0]},{region[1]},{region[2]},{region[3]}"')
    return region


def main():
    ap = argparse.ArgumentParser(description="Capturar botón o región")
    ap.add_argument("--nombre", help="Nombre del botón (sin extensión)")
    ap.add_argument("--carpeta", default="botones")
    ap.add_argument("--espera", type=int, default=5,
                    help="Segundos para colocar el mouse en cada esquina")
    ap.add_argument("--region", action="store_true",
                    help="Obtener una región de pantalla en vez de un botón")
    args = ap.parse_args()
    if not args.region and not args.nombre:
        ap.error("indica --nombre (botón) o --region")
    be = BackendWindows()
    if args.region:
        capturar_region(be, args.espera)
    else:
        capturar_boton(be, args.nombre, args.carpeta, args.espera)


if __name__ == "__main__":
    main()
