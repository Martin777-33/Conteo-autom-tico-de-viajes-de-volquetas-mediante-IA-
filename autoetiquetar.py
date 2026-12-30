#!/usr/bin/env python3
"""
Auto-etiquetado: corre tu modelo (best.pt) sobre las fotos nuevas y deja las
cajas ya puestas, en formato YOLO, listas para subir a Roboflow y CORREGIR
(en vez de dibujar todo desde cero).

Uso (desde la carpeta del proyecto, con el venv activo):
    python autoetiquetar.py --modelo best.pt --fotos dataset/fallos
    python autoetiquetar.py --modelo best.pt --fotos dataset/fallos --conf 0.2

Resultado: carpeta  autoetiquetado/  con
    train/images/*.png|jpg     las fotos
    train/labels/*.txt         una caja por línea (clase x y ancho alto, 0-1)
    data.yaml                  nombres de las clases del modelo
    autoetiquetado.zip         todo junto, para subir a Roboflow
Las fotos donde el modelo no ve nada quedan con su .txt VACÍO (= "sin objetos"),
que sirve para enseñarle falsos positivos; revísalas igual.

En Roboflow: Upload -> sube el .zip (o la carpeta) -> las cajas aparecen ya
dibujadas. Corrige las mal puestas, borra las falsas y agrega las que falten.
Sugerencia: usa --conf bajo (0.2) para que proponga más cajas; es más rápido
borrar una de más que dibujar una de menos.
"""
import argparse
import shutil
import zipfile
from pathlib import Path

EXT = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}


def main():
    ap = argparse.ArgumentParser(description="Auto-etiquetado con tu modelo")
    ap.add_argument("--modelo", default="best.pt")
    ap.add_argument("--fotos", default="dataset/fallos")
    ap.add_argument("--salida", default="autoetiquetado")
    ap.add_argument("--conf", type=float, default=0.25)
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--dispositivo", default="cpu")
    args = ap.parse_args()

    from ultralytics import YOLO
    fotos = sorted(p for p in Path(args.fotos).iterdir()
                   if p.suffix.lower() in EXT)
    if not fotos:
        raise SystemExit(f"No hay fotos en {args.fotos}")
    model = YOLO(args.modelo)
    nombres = [model.names[i] for i in sorted(model.names)]

    out = Path(args.salida)
    if out.exists():
        shutil.rmtree(out)
    d_img, d_lab = out / "train" / "images", out / "train" / "labels"
    d_img.mkdir(parents=True)
    d_lab.mkdir(parents=True)

    total, vacias = 0, 0
    for i, f in enumerate(fotos, 1):
        r = model.predict(str(f), conf=args.conf, imgsz=args.imgsz,
                          device=args.dispositivo, verbose=False)[0]
        shutil.copy2(f, d_img / f.name)
        lineas = []
        if r.boxes is not None and len(r.boxes):
            xywhn = r.boxes.xywhn.cpu().tolist()
            cls = r.boxes.cls.int().cpu().tolist()
            for (x, y, w, h), c in zip(xywhn, cls):
                lineas.append(f"{c} {x:.6f} {y:.6f} {w:.6f} {h:.6f}")
        (d_lab / f"{f.stem}.txt").write_text("\n".join(lineas) + (
            "\n" if lineas else ""), encoding="utf-8")
        total += len(lineas)
        vacias += not lineas
        print(f"[{i}/{len(fotos)}] {f.name}: {len(lineas)} caja(s)")

    yaml = ("path: .\ntrain: train/images\nval: train/images\n"
            f"nc: {len(nombres)}\nnames: {nombres}\n")
    (out / "data.yaml").write_text(yaml, encoding="utf-8")

    zip_path = out.with_suffix(".zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for p in out.rglob("*"):
            if p.is_file():
                z.write(p, p.relative_to(out))
    print(f"\nListo: {len(fotos)} fotos, {total} cajas propuestas, "
          f"{vacias} fotos sin cajas.\nSube {zip_path} a Roboflow y corrige.")


if __name__ == "__main__":
    main()
