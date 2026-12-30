#!/usr/bin/env python3
"""
Dibuja con el mouse las zonas de las TOLVAS de una cámara y las guarda en
config_frentes.json (clave "tolvas" de esa cámara). Se hace una sola vez.

Uso (desde la carpeta del proyecto, con el venv activo y la cámara a la vista):
    python elegir_zonas.py --camara cam_shiramentza_3 \
        --nombres "Tolva izquierda" "Tolva derecha"

Para cada tolva se abre la imagen de la cámara:
  1. Con el mouse, dibuja un rectángulo sobre el lugar donde se PARA la
     volqueta mientras la cargan en esa tolva (no sobre la tolva entera si la
     volqueta se para al lado).
  2. ENTER o ESPACIO confirma; C cancela esa tolva.
Se guarda una copia de seguridad (config_frentes.json.bak) antes de escribir.
"""
import argparse
import json
import shutil
import time
from pathlib import Path

import cv2

from conteo_volquetas import open_capture


def capturar(fuente):
    cap = open_capture(fuente)
    frame = None
    for _ in range(30):
        if cap.grab():
            ok, f = cap.retrieve()
            if ok and f is not None:
                frame = f
                break
        time.sleep(0.2)
    cap.release()
    return frame


def main():
    ap = argparse.ArgumentParser(description="Dibujar zonas de tolvas")
    ap.add_argument("--camara", required=True)
    ap.add_argument("--nombres", nargs="+", required=True,
                    help='Nombres, p. ej. "Tolva izquierda" "Tolva derecha"')
    ap.add_argument("--config", default="config_frentes.json")
    args = ap.parse_args()

    ruta = Path(args.config)
    cfg = json.loads(ruta.read_text(encoding="utf-8"))
    cam = next((c for c in cfg["camaras"] if c["nombre"] == args.camara), None)
    if cam is None:
        raise SystemExit(f"No existe la cámara {args.camara} en {ruta}")

    frame = capturar(cam["fuente"])
    if frame is None:
        raise SystemExit("No se pudo leer la imagen de la cámara. Revisa que "
                         "se vea en pantalla y la región ('fuente').")
    h, w = frame.shape[:2]

    tolvas, vista = [], frame.copy()
    colores = [(255, 128, 0), (255, 0, 255), (0, 255, 128), (128, 128, 255)]
    for i, nombre in enumerate(args.nombres):
        titulo = f"{nombre}: dibuja el rectangulo y pulsa ENTER (C = omitir)"
        x, y, rw, rh = cv2.selectROI(titulo, vista, showCrosshair=True)
        cv2.destroyAllWindows()
        if rw < 5 or rh < 5:
            print(f"  {nombre}: omitida")
            continue
        zona = [round(x / w, 3), round(y / h, 3),
                round((x + rw) / w, 3), round((y + rh) / h, 3)]
        tolvas.append({"nombre": nombre, "zona": zona})
        col = colores[i % len(colores)]
        cv2.rectangle(vista, (x, y), (x + rw, y + rh), col, 2)
        cv2.putText(vista, nombre, (x + 4, y + 18), cv2.FONT_HERSHEY_SIMPLEX,
                    0.55, col, 2)
        print(f"  {nombre}: {zona}")

    if not tolvas:
        raise SystemExit("No se guardó ninguna zona.")
    shutil.copy2(ruta, str(ruta) + ".bak")
    cam["tolvas"] = tolvas
    ruta.write_text(json.dumps(cfg, indent=2, ensure_ascii=False),
                    encoding="utf-8")
    print(f"Guardado en {ruta} (copia anterior: {ruta}.bak). Verifica con:\n"
          f"  python monitor_frentes.py --solo {args.camara}")


if __name__ == "__main__":
    main()
