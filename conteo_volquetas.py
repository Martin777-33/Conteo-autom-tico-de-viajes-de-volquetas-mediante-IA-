#!/usr/bin/env python3
"""
Conteo automático de volquetas con cámara (RTSP / archivo de video) y alerta
cuando la producción se detiene.

Cómo funciona
-------------
1. YOLO (Ultralytics) detecta vehículos en cada fotograma.
2. ByteTrack asigna un ID único a cada volqueta (así no se cuenta dos veces).
3. Una línea virtual dibujada sobre el camino cuenta cada volqueta que la cruza.
4. Si pasa más de N minutos sin que cruce ninguna, se envía una alerta por
   Telegram ("producción detenida") y otra cuando se reanuda.
5. Cada cruce se guarda en un CSV (fecha, hora, ID, sentido, total).

Instalación
-----------
    pip install ultralytics opencv-python requests

Uso básico
----------
    # Probar con un video grabado y ver la ventana para calibrar la línea
    python conteo_volquetas.py --source video.mp4 --show

    # Cámara IP en producción (sin ventana), alerta tras 15 min sin volquetas
    export TELEGRAM_TOKEN="123456:ABC..."
    export TELEGRAM_CHAT_ID="-1001234567890"
    python conteo_volquetas.py \
        --source "rtsp://usuario:clave@192.168.1.50:554/stream1" \
        --line 0.1,0.6,0.9,0.6 --timeout-min 15

La línea se define en fracciones del ancho/alto (0 a 1): x1,y1,x2,y2.
Colócala perpendicular al sentido de circulación de las volquetas.

Modelo
------
Por defecto usa 'yolov8n.pt' (COCO), que detecta 'truck' (clase 7). Si tus
volquetas se confunden con otras clases o hay falsos positivos, entrena un
modelo propio (ver notas al final) y pásalo con --model mi_modelo.pt
"""

import argparse
import csv
import os
import threading
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

# RTSP por TCP (más estable que UDP); debe definirse antes de importar cv2.
os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")

import cv2  # noqa: E402
import requests  # noqa: E402
from ultralytics import YOLO  # noqa: E402

# Clases COCO: 2=car, 5=bus, 7=truck. Para volquetas normalmente basta 7.
DEFAULT_CLASSES = [7]


# --------------------------------------------------------------------------- #
# Alertas
# --------------------------------------------------------------------------- #
class Notifier:
    """Envía mensajes por Telegram en un hilo aparte para no frenar el video."""

    def __init__(self):
        self.token = os.getenv("TELEGRAM_TOKEN")
        self.chat_id = os.getenv("TELEGRAM_CHAT_ID")
        if not (self.token and self.chat_id):
            print("[AVISO] Sin TELEGRAM_TOKEN/TELEGRAM_CHAT_ID: las alertas "
                  "solo se mostrarán en consola.")

    def send(self, text: str):
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"[ALERTA {stamp}] {text}")
        if not (self.token and self.chat_id):
            return
        threading.Thread(target=self._post, args=(text,), daemon=True).start()

    def _post(self, text: str):
        try:
            requests.post(
                f"https://api.telegram.org/bot{self.token}/sendMessage",
                data={"chat_id": self.chat_id, "text": text},
                timeout=10,
            )
        except requests.RequestException as exc:
            print(f"[ERROR] No se pudo enviar la alerta: {exc}")


# --------------------------------------------------------------------------- #
# Geometría de la línea de conteo
# --------------------------------------------------------------------------- #
def side_of_line(p, a, b):
    """Signo según el lado de la línea a-b en el que está el punto p."""
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def within_segment(p, a, b):
    """True si la proyección de p cae dentro del segmento a-b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    denom = dx * dx + dy * dy
    if denom == 0:
        return False
    t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / denom
    return 0.0 <= t <= 1.0


# --------------------------------------------------------------------------- #
# Programa principal
# --------------------------------------------------------------------------- #
def parse_args():
    ap = argparse.ArgumentParser(description="Conteo de volquetas con IA")
    ap.add_argument("--source", required=True,
                    help="URL RTSP, índice de webcam (0) o ruta de video")
    ap.add_argument("--model", default="yolov8n.pt",
                    help="Modelo YOLO (.pt). Por defecto yolov8n.pt")
    ap.add_argument("--classes", type=int, nargs="+", default=DEFAULT_CLASSES,
                    help="IDs de clase a contar (COCO truck=7)")
    ap.add_argument("--conf", type=float, default=0.4,
                    help="Confianza mínima de detección")
    ap.add_argument("--line", default="0.1,0.6,0.9,0.6",
                    help="Línea de conteo x1,y1,x2,y2 en fracciones (0-1)")
    ap.add_argument("--direction", choices=["both", "in", "out"],
                    default="both",
                    help="Sentido a contar: 'in' = de un lado a otro de la "
                         "línea, 'out' = el contrario, 'both' = ambos")
    ap.add_argument("--timeout-min", type=float, default=15.0,
                    help="Minutos sin volquetas para declarar paro")
    ap.add_argument("--cam-timeout-s", type=float, default=30.0,
                    help="Segundos sin imagen para avisar que la cámara cayó")
    ap.add_argument("--work-hours", default=None,
                    help="Horario laboral HH:MM-HH:MM (ej. 07:00-17:00). "
                         "Fuera de ese horario no se envían alertas de paro")
    ap.add_argument("--csv", default="conteo_volquetas.csv",
                    help="Archivo CSV de registro")
    ap.add_argument("--imgsz", type=int, default=640,
                    help="Tamaño de inferencia (menor = más rápido)")
    ap.add_argument("--show", action="store_true",
                    help="Mostrar ventana con detecciones (para calibrar)")
    return ap.parse_args()


def in_work_hours(spec):
    if not spec:
        return True
    start, end = spec.split("-")
    now = datetime.now().time()
    t0 = datetime.strptime(start, "%H:%M").time()
    t1 = datetime.strptime(end, "%H:%M").time()
    return t0 <= now <= t1 if t0 <= t1 else (now >= t0 or now <= t1)


def open_capture(source):
    """RTSP, archivo, webcam o región de pantalla ('pantalla:x,y,w,h')."""
    from fuentes import abrir_fuente
    return abrir_fuente(source)


def init_csv(path):
    new = not Path(path).exists()
    f = open(path, "a", newline="", encoding="utf-8")
    writer = csv.writer(f)
    if new:
        writer.writerow(["fecha", "hora", "id_track", "sentido", "total"])
        f.flush()
    return f, writer


def main():
    args = parse_args()
    notifier = Notifier()
    model = YOLO(args.model)

    lx1, ly1, lx2, ly2 = [float(v) for v in args.line.split(",")]

    csv_file, csv_writer = init_csv(args.csv)

    cap = open_capture(args.source)
    last_prev_side = {}          # id -> lado de la línea en el fotograma previo
    counted = defaultdict(set)   # id -> sentidos ya contados
    total = 0
    count_in = count_out = 0

    start_time = time.time()
    last_count_time = start_time
    last_frame_time = start_time
    stopped_alerted = False
    cam_alerted = False

    print("Sistema iniciado. Ctrl+C para detener.")
    try:
        while True:
            ok, frame = cap.read()

            # ---- Cámara caída / sin señal --------------------------------
            if not ok:
                if (time.time() - last_frame_time > args.cam_timeout_s
                        and not cam_alerted):
                    notifier.send("⚠️ Cámara sin señal. Revisar red/cámara.")
                    cam_alerted = True
                cap.release()
                time.sleep(2)
                cap = open_capture(args.source)
                continue

            last_frame_time = time.time()
            if cam_alerted:
                notifier.send("✅ Cámara recuperada.")
                cam_alerted = False
                last_count_time = time.time()  # evita falso paro al volver

            h, w = frame.shape[:2]
            a = (lx1 * w, ly1 * h)
            b = (lx2 * w, ly2 * h)

            # ---- Detección + seguimiento ---------------------------------
            result = model.track(
                frame, persist=True, tracker="bytetrack.yaml",
                classes=args.classes, conf=args.conf,
                imgsz=args.imgsz, verbose=False,
            )[0]

            boxes = result.boxes
            if boxes is not None and boxes.id is not None:
                ids = boxes.id.int().cpu().tolist()
                xyxy = boxes.xyxy.cpu().tolist()

                for tid, (x1, y1, x2, y2) in zip(ids, xyxy):
                    center = ((x1 + x2) / 2, (y1 + y2) / 2)
                    s_now = side_of_line(center, a, b)
                    s_prev = last_prev_side.get(tid)
                    last_prev_side[tid] = s_now

                    if s_prev is not None and s_prev * s_now < 0 \
                            and within_segment(center, a, b):
                        sense = "in" if s_prev < 0 < s_now else "out"
                        if args.direction in ("both", sense) \
                                and sense not in counted[tid]:
                            counted[tid].add(sense)
                            total += 1
                            count_in += sense == "in"
                            count_out += sense == "out"
                            last_count_time = time.time()

                            now = datetime.now()
                            csv_writer.writerow([
                                now.strftime("%Y-%m-%d"),
                                now.strftime("%H:%M:%S"),
                                tid, sense, total,
                            ])
                            csv_file.flush()
                            print(f"[{now:%H:%M:%S}] Volqueta #{total} "
                                  f"(id {tid}, {sense})")

                            if stopped_alerted:
                                paro = (time.time() - stopped_alerted) / 60
                                notifier.send(
                                    "✅ Producción reanudada tras "
                                    f"{paro:.0f} min detenida. "
                                    f"Total del turno: {total}")
                                stopped_alerted = False

            # ---- Alerta de paro de producción ----------------------------
            idle_min = (time.time() - last_count_time) / 60
            if (idle_min >= args.timeout_min and not stopped_alerted
                    and in_work_hours(args.work_hours)):
                notifier.send(
                    f"🚨 Posible PARO de producción: {idle_min:.0f} min sin "
                    f"volquetas. Total del turno: {total}")
                stopped_alerted = last_count_time  # guarda desde cuándo

            # ---- Visualización (opcional) --------------------------------
            if args.show:
                vis = result.plot()
                cv2.line(vis, (int(a[0]), int(a[1])),
                         (int(b[0]), int(b[1])), (0, 0, 255), 3)
                cv2.putText(vis, f"Total: {total}  (in {count_in} / "
                            f"out {count_out})", (20, 40),
                            cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 255, 0), 3)
                cv2.putText(vis, f"Sin volquetas: {idle_min:.1f} min",
                            (20, 80), cv2.FONT_HERSHEY_SIMPLEX, 0.9,
                            (0, 200, 255), 2)
                cv2.imshow("Conteo de volquetas", vis)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break

    except KeyboardInterrupt:
        pass
    finally:
        cap.release()
        csv_file.close()
        cv2.destroyAllWindows()
        print(f"Finalizado. Total contado: {total}")


if __name__ == "__main__":
    main()

# --------------------------------------------------------------------------- #
# Notas para mejorar la precisión
# --------------------------------------------------------------------------- #
# 1. Cámara: ubícala en altura, en ángulo de ~30-45°, sin contraluz, y con
#    iluminación (o modo IR) si trabajan de noche.
# 2. Modelo propio: graba ~1-2 días de video, extrae 300-1000 fotogramas,
#    etiquétalos (Roboflow / CVAT / Label Studio) con la clase "volqueta" y
#    entrena:   yolo detect train data=data.yaml model=yolov8s.pt epochs=50
#    Luego usa:  --model runs/detect/train/weights/best.pt --classes 0
# 3. Si el camino es de doble sentido, usa --direction in u out para contar
#    solo las que salen cargadas (o solo las que entran).
# 4. Para varias cámaras, ejecuta una instancia por cámara (un servicio
#    systemd o un contenedor Docker por cada una).
# 5. Hardware: en CPU funciona con yolov8n a ~5-10 FPS, suficiente para
#    vehículos lentos. Con GPU NVIDIA (o un Jetson) sube mucho el rendimiento.
