#!/usr/bin/env python3
"""
Reporte de viajes POR TOLVA (o excavadora) de un frente.

Lee operacion.db (columna `tolva` que llena monitor_frentes.py) y genera un
Excel con:
  * hoja "Por tolva": viajes por tolva y por color de volqueta, total y m³
    (los m³ por viaje salen de config_frentes.json -> frentes -> volquetas;
    se pueden cambiar en la fila "m³ por viaje" y todo se recalcula).
  * hoja "Por hora": viajes por hora y por tolva.
Los viajes que el programa no pudo asignar a ninguna tolva salen como
"sin asignar" (para no perderlos del total).

Uso (desde la carpeta del proyecto, con el venv activo):
    python reporte_tolvas.py --frente "Shiramentza 3"                # hoy
    python reporte_tolvas.py --frente "Shiramentza 3" --fecha 2026-12-03
    python reporte_tolvas.py --frente "Shiramentza 3" \
        --desde 2026-12-03T07:00:00 --hasta 2026-12-03T18:00:00     # un turno
"""
import argparse
import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

SIN = "sin asignar"
SIN_COLOR = "sin color"
AZUL = PatternFill("solid", fgColor="1F4E78")
GRIS = PatternFill("solid", fgColor="D9E1F2")
FINO = Side(style="thin", color="999999")
BORDE = Border(left=FINO, right=FINO, top=FINO, bottom=FINO)


def leer_viajes(db, frente, desde, hasta):
    con = sqlite3.connect(db)
    cols = [r[1] for r in con.execute("PRAGMA table_info(eventos)")]
    if "tolva" not in cols:
        raise SystemExit("La base de datos aún no tiene la columna 'tolva'. "
                         "Ejecuta primero el monitor nuevo (monitor_frentes.py).")
    filas = con.execute(
        "SELECT ts, COALESCE(tolva, ?), COALESCE(color, ?) FROM eventos "
        "WHERE tipo='viaje' AND frente=? AND ts>=? AND ts<? ORDER BY ts",
        (SIN, SIN_COLOR, frente, desde, hasta)).fetchall()
    con.close()
    return filas


def nombre_frente(cfg, frente):
    """Acepta el nombre exacto o un alias ('El Pincho' -> 'El Pincho #28')."""
    for nom, datos in cfg.get("frentes", {}).items():
        if frente == nom or frente in datos.get("alias", []):
            return nom
    return frente


def titulo_hoja(ws, texto, ancho):
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ancho)
    c = ws.cell(1, 1, texto)
    c.font = Font(bold=True, size=13, color="FFFFFF")
    c.fill = AZUL
    c.alignment = Alignment(horizontal="center")


def main():
    ap = argparse.ArgumentParser(description="Reporte de viajes por tolva")
    ap.add_argument("--frente", required=True)
    ap.add_argument("--db", default="operacion.db")
    ap.add_argument("--config", default="config_frentes.json")
    ap.add_argument("--fecha", help="AAAA-MM-DD (por defecto, hoy)")
    ap.add_argument("--desde", help="AAAA-MM-DDTHH:MM:SS")
    ap.add_argument("--hasta", help="AAAA-MM-DDTHH:MM:SS")
    ap.add_argument("--salida", help="archivo .xlsx de salida")
    args = ap.parse_args()

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8")) \
        if Path(args.config).exists() else {}
    frente = nombre_frente(cfg, args.frente)

    if args.desde and args.hasta:
        desde, hasta = args.desde, args.hasta
    else:
        dia = (datetime.strptime(args.fecha, "%Y-%m-%d") if args.fecha
               else datetime.now().replace(hour=0, minute=0, second=0,
                                           microsecond=0))
        desde = dia.strftime("%Y-%m-%dT00:00:00")
        hasta = (dia + timedelta(days=1)).strftime("%Y-%m-%dT00:00:00")

    viajes = leer_viajes(args.db, frente, desde, hasta)
    m3_cfg = {v["color"]: float(v.get("m3", 0))
              for v in cfg.get("frentes", {}).get(frente, {}).get("volquetas", [])}

    tolvas = sorted({t for _, t, _ in viajes if t != SIN})
    if any(t == SIN for _, t, _ in viajes):
        tolvas.append(SIN)
    colores = list(m3_cfg)
    for _, _, c in viajes:
        if c not in colores:
            colores.append(c)
    cuenta = defaultdict(int)
    por_hora = defaultdict(int)
    for ts, t, c in viajes:
        cuenta[(t, c)] += 1
        por_hora[(ts[11:13], t)] += 1

    wb = Workbook()
    ws = wb.active
    ws.title = "Por tolva"
    ancho = len(colores) + 3
    titulo_hoja(ws, f"{frente} · viajes por tolva · {desde[:16]} a {hasta[:16]}",
                max(ancho, 4))
    # fila 3: m³ por viaje (editable); fila 4: encabezados
    ws.cell(3, 1, "m³ por viaje").font = Font(bold=True)
    for j, c in enumerate(colores, start=2):
        x = ws.cell(3, j, m3_cfg.get(c, 0))
        x.fill = PatternFill("solid", fgColor="FFF2CC")
        x.border = BORDE
    enc = ["Tolva / excavadora"] + colores + ["Total viajes", "Total m³"]
    for j, t in enumerate(enc, start=1):
        x = ws.cell(4, j, t)
        x.font = Font(bold=True)
        x.fill = GRIS
        x.border = BORDE
        x.alignment = Alignment(horizontal="center")
    c1, cN = 2, 1 + len(colores)
    L1, LN = get_column_letter(c1), get_column_letter(cN)
    r = 5
    for t in tolvas:
        ws.cell(r, 1, t).border = BORDE
        for j, c in enumerate(colores, start=2):
            ws.cell(r, j, cuenta.get((t, c), 0)).border = BORDE
        ws.cell(r, cN + 1, f"=SUM({L1}{r}:{LN}{r})").border = BORDE
        ws.cell(r, cN + 2,
                f"=SUMPRODUCT({L1}{r}:{LN}{r},{L1}$3:{LN}$3)").border = BORDE
        r += 1
    ws.cell(r, 1, "TOTAL").font = Font(bold=True)
    for j in range(2, cN + 3):
        col = get_column_letter(j)
        x = ws.cell(r, j, f"=SUM({col}5:{col}{r - 1})" if tolvas else 0)
        x.font = Font(bold=True)
        x.fill = GRIS
        x.border = BORDE
    ws.column_dimensions["A"].width = 24
    for j in range(2, cN + 3):
        ws.column_dimensions[get_column_letter(j)].width = 14
    ws.freeze_panes = "B5"

    wh = wb.create_sheet("Por hora")
    cols_h = tolvas or [SIN]
    titulo_hoja(wh, f"{frente} · viajes por hora y tolva", len(cols_h) + 2)
    for j, t in enumerate(["Hora"] + cols_h + ["Total"], start=1):
        x = wh.cell(3, j, t)
        x.font = Font(bold=True)
        x.fill = GRIS
        x.border = BORDE
    horas = sorted({h for h, _ in por_hora})
    for i, hh in enumerate(horas, start=4):
        wh.cell(i, 1, f"{hh}:00").border = BORDE
        for j, t in enumerate(cols_h, start=2):
            wh.cell(i, j, por_hora.get((hh, t), 0)).border = BORDE
        wh.cell(i, len(cols_h) + 2,
                f"=SUM(B{i}:{get_column_letter(len(cols_h) + 1)}{i})"
                ).border = BORDE
    wh.column_dimensions["A"].width = 10
    for j in range(2, len(cols_h) + 3):
        wh.column_dimensions[get_column_letter(j)].width = 18

    salida = args.salida or f"reporte_tolvas_{frente.replace(' ', '_')}_" \
                            f"{desde[:10]}.xlsx"
    wb.save(salida)

    print(f"{frente}: {len(viajes)} viajes entre {desde[:16]} y {hasta[:16]}")
    for t in tolvas:
        n = sum(v for (tt, _), v in cuenta.items() if tt == t)
        print(f"  {t}: {n}")
    print(f"Guardado: {salida}")


if __name__ == "__main__":
    main()
