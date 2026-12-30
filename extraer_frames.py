#!/usr/bin/env python3
"""
Extrae fotogramas de una cámara RTSP o de un video para armar el conjunto de
imágenes que se etiquetará y con el que se entrena el modelo.

Uso:
    # Cámara en vivo: una imagen cada 8 s, hasta 1000 imágenes
    python extraer_frames.py --source "rtsp://usuario:clave@192.168.1.50:554/stream1" \
        --cada 8 --max 1000 --out dataset/frente_A

    # Solo dentro del horario de trabajo (01:00 a 12:00), una imagen cada 45 s
    python extraer_frames.py --source "rtsp://usuario:clave@192.168.1.50:554/stream1" \
        --horario 01:00-12:00 --cada 45 --max 880 --out dataset/frente_A

    # Video grabado
    python extraer_frames.py --source grabacion.mp4 --cada 5 --out dataset/frente_A

Consejos:
  * Déjalo correr en distintos horarios (mañana, mediodía, tarde) y con
    distinto clima, para que el modelo no dependa de una sola luz.
  * Procura que salgan volquetas cargadas, vacías y excavadoras en
    posiciones variadas. Si hay pocas de alguna clase, graba más ratos con ellas.

Requisitos:  pip install opencv-python
"""

import argparse
import os
import time
from datetime import datetime
from pathlib import Path

# RTSP por TCP: más estable que UDP (menos cuadros dañados). Debe definirse
# antes de importar cv2.
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")
import cv2  # noqa: E402

from fuentes import abrir_fuente  # noqa: E402


def en_horario(spec):
    """True si la hora actual está dentro de 'HH:MM-HH:MM' (admite cruzar
    medianoche). Sin spec, siempre True."""
    if not spec:
        return True
    ini, fin = spec.split("-")
    ahora = datetime.now().time()
    t0 = datetime.strptime(ini, "%H:%M").time()
    t1 = datetime.strptime(fin, "%H:%M").time()
    return t0 <= ahora <= t1 if t0 <= t1 else (ahora >= t0 or ahora <= t1)


def main():
    ap = argparse.ArgumentParser(description="Extraer fotogramas para etiquetar")
    ap.add_argument("--source", default=None, help="URL RTSP, video o pantalla:x,y,w,h")
    ap.add_argument("--cada", type=float, default=8.0,
                    help="Segundos entre imágenes guardadas")
    ap.add_argument("--max", type=int, default=1000,
                    help="Máximo de imágenes a guardar")
    ap.add_argument("--out", default="dataset/imagenes", help="Carpeta de salida")
    ap.add_argument("--prefijo", default=None,
                    help="Prefijo del nombre (por defecto, nombre de la carpeta)")
    ap.add_argument("--horario", default=None,
                    help="Solo guardar dentro de este horario HH:MM-HH:MM "
                         "(ej. 01:00-12:00). Solo para cámaras en vivo")
    ap.add_argument("--camara", default=None,
                    help="Nombre de una cámara de config_frentes.json: toma "
                         "su 'fuente' y la usa como prefijo y carpeta")
    ap.add_argument("--config", default="config_frentes.json")
    args = ap.parse_args()
    if args.camara:
        import json
        with open(args.config, encoding="utf-8") as fh:
            cams = {c["nombre"]: c for c in json.load(fh)["camaras"]}
        if args.camara not in cams:
            raise SystemExit(f"Cámara desconocida. Opciones: {list(cams)}")
        args.source = cams[args.camara]["fuente"]
        if args.out == "dataset/imagenes":
            args.out = f"dataset/{args.camara}"

    if not args.source:
        raise SystemExit("Indica --source o --camara")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    prefijo = args.prefijo or out.name
    en_vivo = args.source.lower().startswith(
        ("rtsp://", "http://", "https://", "pantalla:"))

    cap = abrir_fuente(args.source)
    if not cap.isOpened():
        raise SystemExit(f"No se pudo abrir la fuente: {args.source}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    cada_frames = max(1, int(round(fps * args.cada)))

    guardadas = idx = 0
    ultimo = 0.0
    print(f"Guardando en {out} (Ctrl+C para detener)...")
    try:
        while guardadas < args.max:
            if en_vivo and not en_horario(args.horario):
                if cap.isOpened():
                    cap.release()          # fuera de horario: en espera
                    print("Fuera de horario, en espera...")
                time.sleep(30)
                continue
            if not cap.isOpened():
                cap = abrir_fuente(args.source)
                if not cap.isOpened():
                    time.sleep(5)
                    continue
            ok, frame = cap.read()
            if not ok:
                if en_vivo:                 # reconectar a la cámara
                    cap.release()
                    time.sleep(2)
                    cap = abrir_fuente(args.source)
                    continue
                break                        # fin del video
            idx += 1
            ahora = time.time()
            guardar = (ahora - ultimo >= args.cada) if en_vivo \
                else (idx % cada_frames == 0)
            if not guardar:
                continue
            ultimo = ahora
            nombre = f"{prefijo}_{datetime.now():%Y%m%d_%H%M%S}_{guardadas:05d}.jpg"
            cv2.imwrite(str(out / nombre), frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
            guardadas += 1
            if guardadas % 25 == 0:
                print(f"  {guardadas} imágenes")
    except KeyboardInterrupt:
        pass
    finally:
        cap.release()
    print(f"Listo: {guardadas} imágenes en {out}")


if __name__ == "__main__":
    main()
