#!/usr/bin/env python3
"""
Revisión de los viajes contados: ves cada captura y marcas si fue un viaje
REAL o FALSO. Con eso:
  * calcula el % de acierto del turno;
  * los viajes falsos se marcan en operacion.db (tipo 'viaje_falso'), así dejan
    de contar en los reportes (no se borran: se puede deshacer con --deshacer);
  * la copia LIMPIA (sin cajas) de cada viaje falso se copia a dataset/fallos/,
    lista para pasarla por autoetiquetar.py y reentrenar.

Uso (en la carpeta del proyecto, con el venv activo):
    python revisar_viajes.py --camara cam_shiramentza_3
    python revisar_viajes.py --camara cam_shiramentza_3 --fecha 2026-12-17
    python revisar_viajes.py --camara cam_shiramentza_3 --solo-resumen
    python revisar_viajes.py --camara cam_shiramentza_3 --deshacer

Teclas en la ventana:
    V = viaje REAL      F = viaje FALSO      N = saltar (sin decidir)
    B = volver a la anterior              Q = terminar y guardar
Las capturas nuevas se nombran HHMMSS_color_e<id>.jpg (el id es el del evento
en la base). Las antiguas, sin id, se emparejan por la hora.
"""
import argparse
import csv
import re
import shutil
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path


def listar(carpeta, cam, fecha):
    d = Path(carpeta) / cam / fecha
    return sorted(d.glob("*.jpg")) if d.exists() else []


def evento_de(archivo, con, cam, fecha):
    """id del evento de ese archivo (por el _e<id> o, si no, por la hora)."""
    m = re.search(r"_e(\d+)\.jpg$", archivo.name)
    if m:
        return int(m.group(1))
    h = archivo.name[:6]
    try:
        t = datetime.strptime(f"{fecha} {h}", "%Y-%m-%d %H%M%S")
    except ValueError:
        return None
    ini = (t - timedelta(seconds=6)).strftime("%Y-%m-%dT%H:%M:%S")
    fin = (t + timedelta(seconds=6)).strftime("%Y-%m-%dT%H:%M:%S")
    fila = con.execute(
        "SELECT id FROM eventos WHERE camara=? AND tipo IN ('viaje') "
        "AND ts>=? AND ts<=? ORDER BY ABS(strftime('%s',ts)-strftime('%s',?)) "
        "LIMIT 1", (cam, ini, fin, t.strftime("%Y-%m-%dT%H:%M:%S"))).fetchone()
    return fila[0] if fila else None


def aplicar(con, veredictos, cam, fecha, carpeta_limpias, destino):
    """veredictos: lista de (archivo, evento_id, 'real'|'falso'). Marca los
    falsos en la base y copia sus fotos limpias a dataset/fallos."""
    falsos = [(a, e) for a, e, v in veredictos if v == "falso" and e]
    for _, e in falsos:
        con.execute("UPDATE eventos SET tipo='viaje_falso' WHERE id=? "
                    "AND tipo='viaje'", (e,))
    con.commit()
    copiadas = 0
    destino = Path(destino)
    for a, e in falsos:
        for limpia in Path(carpeta_limpias, cam).glob(f"*_e{e}.jpg"):
            destino.mkdir(parents=True, exist_ok=True)
            shutil.copy2(limpia, destino / limpia.name)
            copiadas += 1
    return len(falsos), copiadas


def main():
    ap = argparse.ArgumentParser(description="Revisar viajes contados")
    ap.add_argument("--camara", required=True)
    ap.add_argument("--fecha", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--db", default="operacion.db")
    ap.add_argument("--capturas", default="capturas")
    ap.add_argument("--limpias", default="dataset/viajes")
    ap.add_argument("--destino", default="dataset/fallos")
    ap.add_argument("--solo-resumen", action="store_true")
    ap.add_argument("--deshacer", action="store_true",
                    help="devuelve a 'viaje' los marcados como falsos ese día")
    a = ap.parse_args()

    con = sqlite3.connect(a.db)
    if a.deshacer:
        ini, fin = f"{a.fecha}T00:00:00", f"{a.fecha}T23:59:59"
        n = con.execute("UPDATE eventos SET tipo='viaje' WHERE camara=? AND "
                        "tipo='viaje_falso' AND ts>=? AND ts<=?",
                        (a.camara, ini, fin)).rowcount
        con.commit()
        print(f"{n} viajes devueltos a 'viaje'.")
        return

    csv_ruta = Path(f"revision_{a.camara}_{a.fecha}.csv")
    previos = {}
    if csv_ruta.exists():
        with open(csv_ruta, encoding="utf-8") as fh:
            for fila in csv.DictReader(fh):
                previos[fila["archivo"]] = fila["veredicto"]

    archivos = listar(a.capturas, a.camara, a.fecha)
    if not archivos:
        raise SystemExit(f"No hay capturas en {a.capturas}/{a.camara}/{a.fecha}")
    ev = {f: evento_de(f, con, a.camara, a.fecha) for f in archivos}
    ver = {f: previos.get(f.name) for f in archivos}

    if not a.solo_resumen:
        import cv2
        i = 0
        win = "Revisar viajes  (V real | F falso | N saltar | B atras | Q salir)"
        while 0 <= i < len(archivos):
            f = archivos[i]
            img = cv2.imread(str(f))
            if img is None:
                i += 1
                continue
            img = cv2.resize(img, None, fx=1.6, fy=1.6)
            est = ver[f] or "sin revisar"
            txt = f"{i + 1}/{len(archivos)}  {f.name}  [{est}]"
            cv2.rectangle(img, (0, 0), (img.shape[1], 30), (0, 0, 0), -1)
            cv2.putText(img, txt, (8, 21), cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                        (0, 255, 0), 2)
            cv2.imshow(win, img)
            k = cv2.waitKey(0) & 0xFF
            if k in (ord("v"), ord("V")):
                ver[f] = "real"; i += 1
            elif k in (ord("f"), ord("F")):
                ver[f] = "falso"; i += 1
            elif k in (ord("n"), ord("N"), 32):
                i += 1
            elif k in (ord("b"), ord("B")):
                i = max(0, i - 1)
            elif k in (ord("q"), ord("Q"), 27):
                break
        cv2.destroyAllWindows()
        with open(csv_ruta, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["archivo", "evento_id", "veredicto"])
            for f in archivos:
                w.writerow([f.name, ev[f] or "", ver[f] or ""])

    reales = sum(1 for f in archivos if ver[f] == "real")
    falsos = sum(1 for f in archivos if ver[f] == "falso")
    pend = len(archivos) - reales - falsos
    rev = reales + falsos
    print(f"\nViajes contados con captura: {len(archivos)}")
    print(f"  reales: {reales}   falsos: {falsos}   sin revisar: {pend}")
    if rev:
        print(f"  acierto (de los revisados): {100 * reales / rev:.0f} %")
    if not a.solo_resumen and falsos:
        veredictos = [(f, ev[f], ver[f]) for f in archivos if ver[f]]
        n, c = aplicar(con, veredictos, a.camara, a.fecha, a.limpias,
                       a.destino)
        print(f"  {n} viajes falsos marcados en la base (ya no cuentan en el "
              f"reporte).")
        print(f"  {c} fotos limpias copiadas a {a.destino} para reentrenar.")
        print("  Para deshacer: python revisar_viajes.py --camara "
              f"{a.camara} --fecha {a.fecha} --deshacer")
    con.close()


if __name__ == "__main__":
    main()
