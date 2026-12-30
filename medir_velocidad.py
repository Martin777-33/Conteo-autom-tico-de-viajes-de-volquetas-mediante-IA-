#!/usr/bin/env python3
"""
Mide cuántos cuadros por segundo procesa tu PC con un modelo YOLO, para saber
si alcanza para tus cámaras (por defecto en CPU).

Uso:
    python medir_velocidad.py --imagen foto_de_la_camara.jpg
    python medir_velocidad.py --model best.pt --imagen foto.jpg --imgsz 640 480 416
    python medir_velocidad.py --device 0          # si algún día tienes GPU NVIDIA moderna

Consejos:
  * Usa una foto REAL de la cámara (con volquetas). Con una imagen de ruido el
    resultado es optimista, porque casi no hay detecciones que procesar.
  * Es la velocidad de UNA cámara sola. Con dos cámaras procesando a la vez,
    cada una obtiene aproximadamente la mitad.
  * Para volquetas lentas bastan 3 a 5 FPS por cámara (ver `fps_proceso` en
    config_frentes.json).

Requisitos:  pip install ultralytics opencv-python numpy
"""

import argparse
import time

import cv2
import numpy as np
from ultralytics import YOLO


def main():
    ap = argparse.ArgumentParser(description="Medir velocidad de inferencia")
    ap.add_argument("--model", default="yolov8n.pt")
    ap.add_argument("--imagen", default=None, help="Foto real de la cámara")
    ap.add_argument("--device", default="cpu", help="cpu, 0 (GPU), ...")
    ap.add_argument("--imgsz", type=int, nargs="+", default=[640, 480, 416])
    ap.add_argument("--n", type=int, default=30, help="Cuadros por medición")
    ap.add_argument("--camaras", type=int, default=2,
                    help="Cámaras que correrán a la vez en esta PC")
    args = ap.parse_args()

    if args.imagen:
        img = cv2.imread(args.imagen)
        if img is None:
            raise SystemExit(f"No se pudo leer la imagen: {args.imagen}")
    else:
        print("[AVISO] Sin --imagen: se usa ruido; el resultado es optimista.")
        img = np.random.randint(0, 255, (720, 1280, 3), dtype=np.uint8)

    model = YOLO(args.model)
    dev = args.device if args.device != "None" else None
    print(f"Modelo: {args.model} | dispositivo: {args.device} | "
          f"{args.n} cuadros por tamaño\n")

    for sz in args.imgsz:
        model.predict(img, imgsz=sz, device=dev, verbose=False)   # calentamiento
        t0 = time.perf_counter()
        for _ in range(args.n):
            model.predict(img, imgsz=sz, device=dev, verbose=False)
        dt = (time.perf_counter() - t0) / args.n
        fps1 = 1.0 / dt
        fpsn = fps1 / max(args.camaras, 1)
        veredicto = ("holgado" if fpsn >= 5 else
                     "justo (baja fps_proceso a 3)" if fpsn >= 3 else
                     "INSUFICIENTE: baja imgsz, usa yolov8n o más CPU/GPU")
        print(f"imgsz {sz}: {dt * 1000:.0f} ms/cuadro | 1 cámara: "
              f"{fps1:.1f} FPS | {args.camaras} cámaras: ~{fpsn:.1f} FPS c/u "
              f"-> {veredicto}")


if __name__ == "__main__":
    main()
