#!/usr/bin/env python3
"""
Prueba de cámaras: abre cada fuente, mide la resolución y los FPS reales,
revisa si la imagen está muy oscura o con focos quemados, y guarda en
pruebas/<cámara>.jpg una imagen con la línea de conteo, el sentido que cuenta
y las zonas de mangueras (si las hay) dibujados.

Uso:
    python probar_camara.py --config config_frentes.json
    python probar_camara.py --config config_frentes.json --camara cam_frente_A
    python probar_camara.py --fuente "rtsp://usuario:clave@192.168.1.50:554/stream1"
    python probar_camara.py --fuente "pantalla:0,0,640,360"   # cámara vista en pantalla

Requisitos:  pip install opencv-python
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

# RTSP por TCP: más estable que UDP. Debe definirse antes de importar cv2.
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")
import cv2  # noqa: E402

from fuentes import abrir_fuente  # noqa: E402


def dibujar(frame, cam, defaults):
    """Dibuja la línea de conteo, el sentido que cuenta y las mangueras."""
    h, w = frame.shape[:2]
    vis = frame.copy()
    if not cam:
        return vis
    if "linea" in cam:
        x1, y1, x2, y2 = cam["linea"]
        a, b = (int(x1 * w), int(y1 * h)), (int(x2 * w), int(y2 * h))
        cv2.line(vis, a, b, (0, 0, 255), 4)
        # "in" = hacia el lado positivo de la línea (misma regla del monitor)
        nx, ny = -(b[1] - a[1]), (b[0] - a[0])
        norma = max((nx * nx + ny * ny) ** 0.5, 1e-6)
        salida = cam.get("sentido_salida", defaults.get("sentido_salida", "out"))
        sg = 1 if salida == "in" else -1
        mid = ((a[0] + b[0]) // 2, (a[1] + b[1]) // 2)
        tip = (int(mid[0] + sg * nx / norma * 90),
               int(mid[1] + sg * ny / norma * 90))
        cv2.arrowedLine(vis, mid, tip, (0, 220, 0), 5, tipLength=0.3)
        for grosor, col in ((5, (0, 0, 0)), (2, (0, 230, 0))):
            cv2.putText(vis, f"CUENTA (sentido_salida={salida})",
                        (max(10, tip[0] - 120), max(30, tip[1] - 15)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, col, grosor)
    for m in cam.get("mangueras", []):
        x1, y1, x2, y2 = m["roi"]
        cv2.rectangle(vis, (int(x1 * w), int(y1 * h)),
                      (int(x2 * w), int(y2 * h)), (255, 160, 0), 2)
    return vis


def probar(nombre, fuente, cam, defaults, out_dir, segundos):
    print(f"\n[{nombre}]")
    t0 = time.time()
    cap = abrir_fuente(fuente)   # RTSP, video o 'pantalla:x,y,w,h'
    if not cap.isOpened():
        print("  FALLO: no se pudo abrir la fuente. Revisa URL, usuario/clave, "
              "red y que la cámara permita RTSP.")
        return False
    print(f"  Conexión abierta en {time.time() - t0:.1f} s")

    frame, n = None, 0
    t1 = time.time()
    while time.time() - t1 < segundos:
        ok, f = cap.read()
        if not ok:
            break
        frame, n = f, n + 1
    dur = max(time.time() - t1, 1e-6)
    cap.release()
    if frame is None:
        print("  FALLO: abre pero no entrega imágenes.")
        return False

    h, w = frame.shape[:2]
    fps = n / dur
    print(f"  OK: {w}x{h}, {fps:.1f} FPS reales ({n} cuadros en {dur:.0f} s)")
    if fps < 5:
        print("  AVISO: pocos FPS (<5). Con vehículos rápidos el seguimiento "
              "puede perder IDs. Revisa red, bitrate o usa el substream.")
    if max(w, h) > 1920:
        print("  AVISO: resolución muy alta; si el equipo va justo, usa el "
              "substream (menor resolución) para el monitor.")

    gris = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    brillo = float(gris.mean())
    quemado = float((gris > 250).mean()) * 100
    if brillo < 30:
        print(f"  AVISO: imagen muy oscura (brillo medio {brillo:.0f}/255). "
              "Falta luz o hay que ajustar exposición/ganancia.")
    if quemado > 5:
        print(f"  AVISO: {quemado:.0f}% de la imagen está saturada (focos). "
              "Activa WDR/HLC y baja la exposición.")

    out_dir.mkdir(parents=True, exist_ok=True)
    ruta = out_dir / f"{nombre}.jpg"
    cv2.imwrite(str(ruta), dibujar(frame, cam, defaults),
                [cv2.IMWRITE_JPEG_QUALITY, 92])
    print(f"  Imagen guardada: {ruta}")
    return True


def main():
    ap = argparse.ArgumentParser(description="Probar cámaras")
    ap.add_argument("--config", default="config_frentes.json")
    ap.add_argument("--camara", help="Probar solo esta cámara del config")
    ap.add_argument("--fuente", help="Probar una URL/archivo suelto sin config")
    ap.add_argument("--segundos", type=float, default=8.0,
                    help="Duración de la medición de FPS")
    ap.add_argument("--out", default="pruebas", help="Carpeta de imágenes")
    args = ap.parse_args()
    out_dir = Path(args.out)

    if args.fuente:
        ok = probar("fuente", args.fuente, None, {}, out_dir, args.segundos)
        sys.exit(0 if ok else 1)

    with open(args.config, encoding="utf-8") as f:
        cfg = json.load(f)
    defaults = cfg.get("defaults", {})
    camaras = [c for c in cfg["camaras"]
               if not args.camara or c["nombre"] == args.camara]
    if not camaras:
        raise SystemExit(f"No hay cámara '{args.camara}' en {args.config}")

    resultados = [probar(c["nombre"], c["fuente"], c, defaults, out_dir,
                         args.segundos) for c in camaras]
    print(f"\nResultado: {sum(resultados)}/{len(resultados)} cámaras OK")
    sys.exit(0 if all(resultados) else 1)


if __name__ == "__main__":
    main()
