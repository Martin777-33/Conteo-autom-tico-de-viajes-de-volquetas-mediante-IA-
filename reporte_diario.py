#!/usr/bin/env python3
"""
Reporte DIARIO por frente, con viajes y volumen (m3) por tipo de volqueta.

Formato (como tu planilla): un bloque por frente, con dos horarios de trabajo
al dia. En cada bloque, una fila por tipo de volqueta (color + marca), los
viajes y los m3 (= viajes x capacidad) de cada horario, y el total del dia.
Si en un horario la camara no tuvo senal, se escribe "Sin conexion".

Datos: operacion.db (la genera monitor_frentes.py) y la seccion "frentes" de
config_frentes.json (horarios, tipos de volqueta y m3 por viaje).

Requisitos:  pip install openpyxl requests

Uso:
    python reporte_diario.py                       # ultimo turno terminado
    python reporte_diario.py --fecha 2026-11-18   # turno que EMPIEZA ese dia
    python reporte_diario.py --telegram            # envia el resumen y el Excel
    python reporte_diario.py --horarios horarios_hoy.json
        # cambia los horarios SOLO de ese dia, ej.:
        # {"Shiramentza 2": [["00:00","04:30"],["06:30","12:00"]]}

Programalo al terminar el dia, por ejemplo a las 12:05:
    5 12 * * *  cd /ruta && python reporte_diario.py --telegram
"""

import argparse
import json
import os
import sqlite3
from datetime import datetime, timedelta

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

FUENTE = "Arial"
COBERTURA_MIN = 0.10   # menos de esto de minutos con senal = "Sin conexion"
COBERTURA_AVISO = 0.80

FILL_VERDE = PatternFill("solid", fgColor="70AD47")
FILL_VERDE_CLARO = PatternFill("solid", fgColor="C6E0B4")
FILL_GRIS_SC = PatternFill("solid", fgColor="EDEDED")
FILL_ALERTA = PatternFill("solid", fgColor="F8CBAD")
FILL_COLOR = {
    "amarilla": PatternFill("solid", fgColor="FFD966"),
    "gris": PatternFill("solid", fgColor="BFBFBF"),
    "roja": PatternFill("solid", fgColor="FF7C80"),
    "blanca": PatternFill("solid", fgColor="FFFFFF"),
}
FILL_COLOR_DEFECTO = PatternFill("solid", fgColor="DDEBF7")
LADO = Side(style="thin", color="808080")
BORDE = Border(left=LADO, right=LADO, top=LADO, bottom=LADO)
FMT_CERO = '#,##0;-#,##0;"-"'
CENTRO = Alignment(horizontal="center", vertical="center", wrap_text=True)


def f(bold=False, color="000000", size=10, italic=False):
    return Font(name=FUENTE, bold=bold, color=color, size=size, italic=italic)


def hora_txt(hhmm):
    """'05:00' -> '5:00AM', '12:00' -> '12:00PM', '00:00' -> '12:00AM'."""
    h, m = (int(x) for x in hhmm.split(":"))
    suf = "AM" if h < 12 else "PM"
    h12 = h % 12 or 12
    return f"{h12}:{m:02d}{suf}"


def hora_dt(dt):
    return hora_txt(dt.strftime("%H:%M"))


def dur_min(ini, fin):
    return (fin - ini).total_seconds() / 60


def a_min(hhmm):
    h, m = (int(x) for x in hhmm.split(":"))
    return h * 60 + m


def parse_args():
    ap = argparse.ArgumentParser(description="Reporte diario por frente")
    ap.add_argument("--db", default="operacion.db")
    ap.add_argument("--config", default="config_frentes.json")
    ap.add_argument("--fecha", default=None,
                    help="Fecha en que EMPIEZA el turno (por defecto: el "
                         "ultimo turno terminado)")
    ap.add_argument("--turno", choices=["noche", "dia"], default=None,
                    help="Forzar el tipo de turno (por defecto se deduce "
                         "de la semana)")
    ap.add_argument("--horarios", default=None,
                    help="JSON con horarios del dia por frente (opcional)")
    ap.add_argument("--excel", default=None,
                    help="Salida (por defecto reporte_diario_<fecha>.xlsx)")
    ap.add_argument("--telegram", action="store_true")
    return ap.parse_args()


def enviar_telegram(texto):
    token = os.getenv("TELEGRAM_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not (token and chat_id):
        print("[AVISO] Sin TELEGRAM_TOKEN/TELEGRAM_CHAT_ID: no se envio.")
        return
    try:
        import requests
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      data={"chat_id": chat_id, "text": texto}, timeout=15)
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] No se pudo enviar por Telegram: {exc}")


def enviar_telegram_archivo(ruta, titulo=""):
    """Envía el Excel como documento adjunto al mismo chat."""
    token = os.getenv("TELEGRAM_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not (token and chat_id):
        return
    try:
        import requests
        with open(ruta, "rb") as fh:
            r = requests.post(
                f"https://api.telegram.org/bot{token}/sendDocument",
                data={"chat_id": chat_id, "caption": titulo[:200]},
                files={"document": fh}, timeout=120)
        if r.status_code != 200:
            print(f"[ERROR] Telegram no aceptó el Excel: {r.text[:200]}")
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] No se pudo enviar el Excel por Telegram: {exc}")


def viajes_por_tolva(db, inicio, fin, mapa, frentes=None):
    """{frente: {tolva: viajes}} del turno (vacío si la BD no tiene 'tolva')."""
    out = {}
    try:
        con = sqlite3.connect(db)
        cols = [r[1] for r in con.execute("PRAGMA table_info(eventos)")]
        if "tolva" not in cols:
            con.close()
            return out
        i0 = inicio.strftime("%Y-%m-%dT%H:%M:%S")
        i1 = fin.strftime("%Y-%m-%dT%H:%M:%S")
        for fr_raw, tv, n in con.execute(
                "SELECT frente, COALESCE(tolva,'sin asignar'), ts "
                "FROM eventos WHERE tipo='viaje' AND ts>=? AND ts<?",
                (i0, i1)):
            fr = mapa.get((fr_raw or "").lower())
            if fr is None:
                continue
            if frentes:   # solo dentro de los horarios de trabajo del frente
                t = datetime.fromisoformat(n)
                if not any(a <= t < b for a, b in frentes[fr]["periodos"]):
                    continue
            out.setdefault(fr, {})
            out[fr][tv] = out[fr].get(tv, 0) + 1
        con.close()
    except sqlite3.Error:
        pass
    return out


def viajes_tolva_color(db, inicio, fin, mapa, frentes):
    """{frente: {tolva: {color: viajes}}} dentro de los horarios del turno."""
    out = {}
    try:
        con = sqlite3.connect(db)
        cols = [r[1] for r in con.execute("PRAGMA table_info(eventos)")]
        if "tolva" not in cols:
            con.close()
            return out
        col_color = "color" if "color" in cols else "NULL"
        i0 = inicio.strftime("%Y-%m-%dT%H:%M:%S")
        i1 = fin.strftime("%Y-%m-%dT%H:%M:%S")
        for fr_raw, tv, color, ts in con.execute(
                f"SELECT frente, COALESCE(tolva,'sin asignar'), {col_color}, ts "
                "FROM eventos WHERE tipo='viaje' AND ts>=? AND ts<?",
                (i0, i1)):
            fr = mapa.get((fr_raw or "").lower())
            if fr is None:
                continue
            t = datetime.fromisoformat(ts)
            if not any(a <= t < b for a, b in frentes[fr]["periodos"]):
                continue
            d = out.setdefault(fr, {}).setdefault(tv, {})
            d[color or "sin color"] = d.get(color or "sin color", 0) + 1
        con.close()
    except sqlite3.Error:
        pass
    return out


def viajes_por_hora(db, inicio, fin, mapa, frentes):
    """Viajes por hora del turno: horas, por frente, por tolva y si se trabajó."""
    horas = []
    h = inicio.replace(minute=0, second=0, microsecond=0)
    while h < fin:
        horas.append(h)
        h += timedelta(hours=1)
    idx = lambda t: int((t - horas[0]).total_seconds() // 3600)
    tot = {fr: [0] * len(horas) for fr in frentes}
    tol = {}
    activo = {fr: [False] * len(horas) for fr in frentes}
    for fr, d in frentes.items():
        for i, h0 in enumerate(horas):
            h1 = h0 + timedelta(hours=1)
            activo[fr][i] = any(a < h1 and b > h0 for a, b in d["periodos"])
    try:
        con = sqlite3.connect(db)
        cols = [r[1] for r in con.execute("PRAGMA table_info(eventos)")]
        col_tv = "COALESCE(tolva,'sin asignar')" if "tolva" in cols else "NULL"
        i0 = inicio.strftime("%Y-%m-%dT%H:%M:%S")
        i1 = fin.strftime("%Y-%m-%dT%H:%M:%S")
        for fr_raw, tv, ts in con.execute(
                f"SELECT frente, {col_tv}, ts FROM eventos "
                "WHERE tipo='viaje' AND ts>=? AND ts<?", (i0, i1)):
            fr = mapa.get((fr_raw or "").lower())
            if fr is None:
                continue
            t = datetime.fromisoformat(ts)
            if not any(a <= t < b for a, b in frentes[fr]["periodos"]):
                continue
            k = idx(t)
            if 0 <= k < len(horas):
                tot[fr][k] += 1
                if tv:
                    tol.setdefault(fr, {}).setdefault(tv, [0] * len(horas))[k] += 1
        con.close()
    except sqlite3.Error:
        pass
    return {"horas": horas, "total": tot, "tolva": tol, "activo": activo}


def nombre_frente(cfg_frentes):
    """Mapa nombre-o-alias (minusculas) -> nombre oficial del frente."""
    m = {}
    for nombre, datos in cfg_frentes.items():
        if nombre.startswith("_"):
            continue
        m[nombre.lower()] = nombre
        for a in datos.get("alias", []):
            m[a.lower()] = nombre
    return m


def consultar(db, inicio, fin, frentes, mapa):
    """Devuelve viajes[frente][periodo_idx][color] y cobertura[frente][idx].
    Los periodos son (datetime_inicio, datetime_fin) dentro del turno."""
    con = sqlite3.connect(db)
    cols = [r[1] for r in con.execute("PRAGMA table_info(eventos)")]
    col_color = "color" if "color" in cols else "NULL"
    res = {n: [dict() for _ in d["periodos"]] for n, d in frentes.items()}
    cob = {n: [0 for _ in d["periodos"]] for n, d in frentes.items()}
    sin_frente = set()
    i0, i1 = inicio.strftime("%Y-%m-%dT%H:%M:%S"), fin.strftime("%Y-%m-%dT%H:%M:%S")

    for fr_raw, ts, color in con.execute(
            f"SELECT frente, ts, {col_color} FROM eventos "
            "WHERE tipo='viaje' AND ts>=? AND ts<?", (i0, i1)):
        fr = mapa.get((fr_raw or "").lower())
        if fr is None:
            sin_frente.add(fr_raw)
            continue
        t = datetime.fromisoformat(ts)
        for i, (ini, fn) in enumerate(frentes[fr]["periodos"]):
            if ini <= t < fn:
                clave = color or "sin color"
                res[fr][i][clave] = res[fr][i].get(clave, 0) + 1
                break

    minutos = {n: [set() for _ in d["periodos"]] for n, d in frentes.items()}
    try:
        for fr_raw, ts in con.execute(
                "SELECT frente, ts FROM muestras WHERE ts>=? AND ts<?",
                (i0, i1)):
            fr = mapa.get((fr_raw or "").lower())
            if fr is None:
                continue
            t = datetime.fromisoformat(ts)
            for i, (ini, fn) in enumerate(frentes[fr]["periodos"]):
                if ini <= t < fn:
                    minutos[fr][i].add(int((t - inicio).total_seconds() // 60))
    except sqlite3.Error:
        pass
    con.close()
    for n, d in frentes.items():
        for i, (ini, fn) in enumerate(d["periodos"]):
            dur = dur_min(ini, fn)
            cob[n][i] = len(minutos[n][i]) / dur if dur > 0 else 0.0
    return res, cob, sin_frente


def resolver_periodos(frentes, tipo, inicio, fin, override=None):
    """Periodos reales (datetimes) de cada frente dentro del turno."""
    import turnos
    for nombre, d in frentes.items():
        d["periodos"] = turnos.periodos_frente(
            d, tipo, inicio, fin, (override or {}).get(nombre))


def construir(frentes, res, cob, titulo, salida, tolvas_color=None,
              por_hora=None):
    wb = Workbook()
    ws = wb.active
    ws.title = "Reporte diario"
    ws.sheet_view.showGridLines = False
    anchos = [34, 14, 16, 14, 16, 14, 16, 13]
    for i, w in enumerate(anchos, 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    ws["A1"] = titulo
    ws["A1"].font = f(True, size=14)
    ws.merge_cells("A1:H1")
    ws["A2"] = ("Volumen (m3) = viajes x m3 por viaje (columna H, definido en "
                "config_frentes.json). Los viajes los cuenta el sistema "
                "(volquetas cargadas que salen por el camino de salida).")
    ws["A2"].font = f(italic=True, color="595959", size=9)
    ws.merge_cells("A2:H2")
    ws["A2"].alignment = Alignment(wrap_text=True, vertical="top")
    ws.row_dimensions[2].height = 26

    fila = 4
    totales_dia = []   # (frente, fila_total)
    for nombre, d in frentes.items():
        if nombre.startswith("_"):
            continue
        tipos = list(d["volquetas"])
        colores_cfg = {t["color"] for t in tipos}
        extras = sorted({c for per in res[nombre] for c in per
                         if c not in colores_cfg})
        sin_con = [(cob[nombre][i] < COBERTURA_MIN) if i < len(cob[nombre]) else False
                   for i in range(2)]

        # fila 1 del bloque: frente y horarios
        ws.cell(fila, 1, nombre)
        for i, (ini, fin) in enumerate(d["periodos"][:2]):
            c0 = 2 + 2 * i
            ws.cell(fila, c0, f"{hora_dt(ini)} - {hora_dt(fin)}")
            ws.merge_cells(start_row=fila, start_column=c0,
                           end_row=fila, end_column=c0 + 1)
        ws.cell(fila, 6, "Total del turno")
        ws.merge_cells(start_row=fila, start_column=6,
                       end_row=fila, end_column=7)
        for c in range(1, 9):
            x = ws.cell(fila, c)
            x.fill, x.font, x.border, x.alignment = (
                FILL_VERDE, f(True, "FFFFFF", 11), BORDE, CENTRO)
        ws.cell(fila, 1).alignment = Alignment(horizontal="left",
                                               vertical="center")
        fila += 1

        # fila 2: subtitulos
        for c, t in enumerate(["Volqueta", "Viajes", "m3", "Viajes", "m3",
                               "Viajes", "m3", "m3 por viaje"], 1):
            x = ws.cell(fila, c, t)
            x.fill, x.font, x.border, x.alignment = (
                FILL_VERDE_CLARO, f(True), BORDE, CENTRO)
        fila += 1

        filas_tipo = [(t["nombre"], t["color"], t["m3"]) for t in tipos]
        filas_tipo += [(f"Color no configurado: {c}", c, None)
                       for c in extras]
        f_ini = fila
        for nom, color, m3 in filas_tipo:
            x = ws.cell(fila, 1, nom)
            x.fill = FILL_COLOR.get(color, FILL_COLOR_DEFECTO)
            if m3 is None:
                x.fill = FILL_ALERTA
            x.font, x.border = f(True), BORDE
            for i in range(2):
                c0 = 2 + 2 * i
                if i < len(d["periodos"]) and not sin_con[i]:
                    n = res[nombre][i].get(color, 0)
                    ws.cell(fila, c0, n)
                    ws.cell(fila, c0 + 1,
                            f"={get_column_letter(c0)}{fila}*$H{fila}")
                for k in (c0, c0 + 1):
                    y = ws.cell(fila, k)
                    y.number_format, y.font, y.border, y.alignment = (
                        FMT_CERO, f(), BORDE, CENTRO)
            ws.cell(fila, 6, f"=SUM(B{fila},D{fila})")
            ws.cell(fila, 7, f"=SUM(C{fila},E{fila})")
            h = ws.cell(fila, 8, m3 if m3 is not None else 0)
            h.font = f(color="0000FF")
            h.number_format = "0"
            for k in (6, 7, 8):
                y = ws.cell(fila, k)
                y.number_format = FMT_CERO if k < 8 else "0"
                y.border, y.alignment = BORDE, CENTRO
                if k < 8:
                    y.font = f()
            if m3 is None:
                ws.cell(fila, 8).fill = FILL_ALERTA
            fila += 1
        f_fin = fila - 1

        # "Sin conexion": se combina el bloque de ese horario
        for i in range(2):
            if i < len(d["periodos"]) and sin_con[i]:
                c0 = 2 + 2 * i
                ws.merge_cells(start_row=f_ini, start_column=c0,
                               end_row=f_fin, end_column=c0 + 1)
                x = ws.cell(f_ini, c0, "Sin conexión")
                x.font, x.fill, x.alignment = (
                    f(True, "7F7F7F", 11), FILL_GRIS_SC, CENTRO)

        # fila de totales
        ws.cell(fila, 1, "Total")
        for c in range(2, 8):
            L = get_column_letter(c)
            ws.cell(fila, c, f"=SUM({L}{f_ini}:{L}{f_fin})")
        for c in range(1, 9):
            x = ws.cell(fila, c)
            x.fill, x.font, x.border = FILL_VERDE_CLARO, f(True), BORDE
            x.alignment = CENTRO if c > 1 else Alignment(horizontal="left")
        for c in (2, 4, 6):
            ws.cell(fila, c).number_format = '"Total = "0'
        for c in (3, 5, 7):
            ws.cell(fila, c).number_format = '"Total = "0" m³"'
        for i in range(2):
            if i < len(d["periodos"]) and sin_con[i]:
                c0 = 2 + 2 * i
                ws.cell(fila, c0).number_format = ';;"-"'
                ws.cell(fila, c0 + 1).number_format = ';;"-"'
                ws.cell(fila, c0).value = "Sin conexión"
                ws.merge_cells(start_row=fila, start_column=c0,
                               end_row=fila, end_column=c0 + 1)
                ws.cell(fila, c0).font = f(True, "7F7F7F")
        ws.cell(fila, 6).value = f"=SUM(B{fila},D{fila})"
        ws.cell(fila, 7).value = f"=SUM(C{fila},E{fila})"
        totales_dia.append((nombre, fila))
        fila += 2

    # resumen general
    ws.cell(fila, 1, "TOTAL GENERAL DEL TURNO")
    ws.cell(fila, 6, "=" + "+".join(f"F{r}" for _, r in totales_dia)
            if totales_dia else 0)
    ws.cell(fila, 7, "=" + "+".join(f"G{r}" for _, r in totales_dia)
            if totales_dia else 0)
    for c in range(1, 9):
        x = ws.cell(fila, c)
        x.fill, x.font, x.border = FILL_VERDE, f(True, "FFFFFF", 11), BORDE
    ws.cell(fila, 6).number_format = '"Total = "0'
    ws.cell(fila, 7).number_format = '"Total = "0" m³"'
    ws.cell(fila, 6).alignment = ws.cell(fila, 7).alignment = CENTRO
    ws.cell(fila + 1, 1,
            "Azul = dato de entrada (m3 por viaje). Filas rosadas = color "
            "detectado que no esta en la tabla del frente: agregalo en "
            "config_frentes.json.").font = f(italic=True, color="595959",
                                             size=9)
    ws.merge_cells(start_row=fila + 1, start_column=1,
                   end_row=fila + 1, end_column=8)
    ws.freeze_panes = "A4"
    ws.page_setup.orientation = "portrait"
    ws.page_setup.fitToWidth = 1
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToHeight = 0

    # hoja de cobertura
    wc = wb.create_sheet("Cobertura")
    enc = ["Frente", "Horario", "Minutos del horario",
           "Minutos con señal", "Cobertura", "Estado"]
    for c, t in enumerate(enc, 1):
        x = wc.cell(1, c, t)
        x.fill, x.font, x.border, x.alignment = (
            FILL_VERDE, f(True, "FFFFFF"), BORDE, CENTRO)
    r = 2
    for nombre, d in frentes.items():
        if nombre.startswith("_"):
            continue
        for i, (ini, fin) in enumerate(d["periodos"]):
            dur = dur_min(ini, fin)
            wc.cell(r, 1, nombre)
            wc.cell(r, 2, f"{hora_dt(ini)} - {hora_dt(fin)}")
            wc.cell(r, 3, dur)
            wc.cell(r, 4, round(cob[nombre][i] * dur))
            wc.cell(r, 5, f"=IF(C{r}=0,0,D{r}/C{r})").number_format = "0%"
            wc.cell(r, 6, f'=IF(E{r}<{COBERTURA_MIN},"Sin conexión",'
                          f'IF(E{r}<{COBERTURA_AVISO},"Cobertura parcial: '
                          f'el conteo puede estar incompleto","OK"))')
            for c in range(1, 7):
                wc.cell(r, c).font = f()
                wc.cell(r, c).border = BORDE
            r += 1
    for i, w in enumerate([22, 20, 18, 18, 12, 50], 1):
        wc.column_dimensions[get_column_letter(i)].width = w
    wc.cell(r + 1, 1, "Cada minuto con al menos una muestra de la camara del "
                      "frente cuenta como minuto con señal.").font = f(
        italic=True, color="595959", size=9)
    # hoja por tolva (solo frentes con viajes atribuidos a alguna tolva)
    tc = {fr: tv for fr, tv in (tolvas_color or {}).items()
          if any(k != "sin asignar" for k in tv)}
    if tc:
        wt = wb.create_sheet("Por tolva", 1)
        wt.sheet_view.showGridLines = False
        wt["A1"] = "Viajes y volumen por tolva – " + titulo
        wt["A1"].font = f(True, size=13)
        r = 3
        for fr, tv in tc.items():
            cap = {t["color"]: t["m3"] for t in frentes[fr]["volquetas"]}
            colores = list(cap) + sorted({c for d in tv.values() for c in d
                                          if c not in cap})
            nc = len(colores)
            wt.cell(r, 1, fr)
            for c in range(1, nc + 5):
                x = wt.cell(r, c)
                x.fill, x.font, x.border = FILL_VERDE, f(True, "FFFFFF", 11), BORDE
            r += 1
            enc = ["Tolva"] + [c.capitalize() for c in colores] + [
                "Viajes", "m³", "% del frente"]
            for c, t_ in enumerate(enc, 1):
                x = wt.cell(r, c, t_)
                x.fill, x.font, x.border, x.alignment = (
                    FILL_VERDE_CLARO, f(True), BORDE, CENTRO)
            r += 1
            # fila de m³ por viaje (dato de entrada, en azul)
            r_cap = r
            wt.cell(r, 1, "m³ por viaje").font = f(italic=True)
            for j, c in enumerate(colores, 2):
                x = wt.cell(r, j, cap.get(c, 0))
                x.font = f(color="0000FF")
            for c in range(1, nc + 5):
                wt.cell(r, c).border = BORDE
                wt.cell(r, c).alignment = CENTRO
            r += 1
            nombres = sorted(tv, key=lambda k: (k == "sin asignar", k))
            f0 = r
            c_ini, c_fin = get_column_letter(2), get_column_letter(nc + 1)
            for nom in nombres:
                wt.cell(r, 1, nom).font = f(True)
                for j, c in enumerate(colores, 2):
                    wt.cell(r, j, tv[nom].get(c, 0)).font = f()
                cv = get_column_letter(nc + 2)
                wt.cell(r, nc + 2, f"=SUM({c_ini}{r}:{c_fin}{r})")
                wt.cell(r, nc + 3,
                        f"=SUMPRODUCT({c_ini}{r}:{c_fin}{r},"
                        f"{c_ini}${r_cap}:{c_fin}${r_cap})")
                for c in range(1, nc + 5):
                    wt.cell(r, c).border = BORDE
                    if c > 1:
                        wt.cell(r, c).alignment = CENTRO
                    if c >= nc + 2:
                        wt.cell(r, c).font = f()
                wt.cell(r, nc + 3).number_format = "#,##0"
                r += 1
            f1 = r - 1
            wt.cell(r, 1, "Total")
            for c in range(2, nc + 4):
                L = get_column_letter(c)
                wt.cell(r, c, f"=SUM({L}{f0}:{L}{f1})")
            tot_v = get_column_letter(nc + 2)
            for rr in range(f0, r + 1):
                wt.cell(rr, nc + 4,
                        f"=IF(${tot_v}${r}=0,0,{tot_v}{rr}/${tot_v}${r})"
                        ).number_format = "0.0%"
                wt.cell(rr, nc + 4).font = f(rr == r)
                wt.cell(rr, nc + 4).border = BORDE
                wt.cell(rr, nc + 4).alignment = CENTRO
            for c in range(1, nc + 5):
                x = wt.cell(r, c)
                x.fill, x.font, x.border = FILL_VERDE_CLARO, f(True), BORDE
                if c > 1:
                    x.alignment = CENTRO
            wt.cell(r, nc + 3).number_format = "#,##0"
            r += 2
        wt.cell(r, 1, "Azul = m³ por viaje (config_frentes.json). 'sin asignar' = "
                      "viajes que salieron sin poder atribuirse a una tolva "
                      "(p. ej. cargaron fuera de cámara).").font = f(
            italic=True, color="595959", size=9)
        wt.column_dimensions["A"].width = 26
        for c in range(2, 12):
            wt.column_dimensions[get_column_letter(c)].width = 13
    # hoja de viajes por hora
    if por_hora and por_hora["horas"]:
        wh = wb.create_sheet("Por hora", 2 if tc else 1)
        wh.sheet_view.showGridLines = False
        wh["A1"] = "Viajes por hora – " + titulo
        wh["A1"].font = f(True, size=13)
        horas = por_hora["horas"]
        nombres_fr = [n for n in frentes if not n.startswith("_")]
        # columnas: un frente por columna + (tolvas de cada frente que las tenga)
        cols_ = [(n, None) for n in nombres_fr]
        for n in nombres_fr:
            tv_ = por_hora["tolva"].get(n, {})
            if any(k != "sin asignar" for k in tv_):
                for k in sorted(tv_, key=lambda k: (k == "sin asignar", k)):
                    cols_.append((n, k))
        enc = ["Hora"] + [(n if k is None else f"{n} · {k}") for n, k in cols_]
        for c, t_ in enumerate(enc, 1):
            x = wh.cell(3, c, t_)
            x.fill, x.font, x.border, x.alignment = (
                FILL_VERDE, f(True, "FFFFFF"), BORDE, CENTRO)
        wh.row_dimensions[3].height = 42
        for i, h0 in enumerate(horas):
            r_ = 4 + i
            wh.cell(r_, 1, f"{h0:%H:%M}–{(h0 + timedelta(hours=1)):%H:%M}")
            wh.cell(r_, 1).font, wh.cell(r_, 1).border = f(), BORDE
            for j, (n, k) in enumerate(cols_, 2):
                if not por_hora["activo"][n][i]:
                    v = "fuera de horario"
                elif k is None:
                    v = por_hora["total"][n][i]
                else:
                    v = por_hora["tolva"][n][k][i]
                x = wh.cell(r_, j, v)
                x.border, x.alignment = BORDE, CENTRO
                x.font = f(color="7F7F7F", italic=True) if isinstance(
                    v, str) else f()
        r_t = 4 + len(horas)
        wh.cell(r_t, 1, "Total")
        for j in range(2, len(cols_) + 2):
            L = get_column_letter(j)
            wh.cell(r_t, j, f"=SUM({L}4:{L}{r_t - 1})")
        for c in range(1, len(cols_) + 2):
            x = wh.cell(r_t, c)
            x.fill, x.font, x.border = FILL_VERDE_CLARO, f(True), BORDE
            if c > 1:
                x.alignment = CENTRO
        wh.cell(r_t + 2, 1, "'fuera de horario' = la hora cae en un descanso o "
                            "fuera del horario de trabajo del frente.").font = f(
            italic=True, color="595959", size=9)
        wh.column_dimensions["A"].width = 14
        for c in range(2, len(cols_) + 2):
            wh.column_dimensions[get_column_letter(c)].width = 17
        wh.freeze_panes = "B4"
    wb.save(salida)


def resumen(frentes, res, cob, fecha, tolvas=None):
    lineas = [f"📋 {fecha}"]
    tot_v = tot_m = 0
    for nombre, d in frentes.items():
        if nombre.startswith("_"):
            continue
        cap = {t["color"]: t["m3"] for t in d["volquetas"]}
        lineas.append(f"\n{nombre}")
        for i, (ini, fin) in enumerate(d["periodos"]):
            et = f"  {hora_dt(ini)}-{hora_dt(fin)}: "
            if cob[nombre][i] < COBERTURA_MIN:
                lineas.append(et + "Sin conexión")
                continue
            v = sum(res[nombre][i].values())
            m = sum(n * cap.get(c, 0) for c, n in res[nombre][i].items())
            tot_v += v
            tot_m += m
            det = ", ".join(f"{c} {n}" for c, n in
                            sorted(res[nombre][i].items()))
            aviso = " ⚠️cobertura parcial" if cob[nombre][i] < COBERTURA_AVISO \
                else ""
            lineas.append(f"{et}{v} viajes / {m} m³"
                          f"{' (' + det + ')' if det else ''}{aviso}")
        tv = (tolvas or {}).get(nombre)
        if tv and not all(k == "sin asignar" for k in tv):
            lineas.append("  Por tolva: " + ", ".join(
                f"{k} {n}" for k, n in sorted(tv.items())))
    lineas.append(f"\nTotal: {tot_v} viajes / {tot_m} m³")
    return "\n".join(lineas)


def main():
    a = parse_args()
    with open(a.config, encoding="utf-8") as fh:
        cfg = json.load(fh)
    frentes = {k: v for k, v in cfg.get("frentes", {}).items()
               if not k.startswith("_")}
    if not frentes:
        raise SystemExit("Falta la seccion 'frentes' en config_frentes.json")
    mapa = nombre_frente(frentes)

    # --- turno a reportar -------------------------------------------------
    import turnos
    ct = cfg.get("turnos")
    if ct:
        if a.fecha:
            fecha = datetime.strptime(a.fecha, "%Y-%m-%d").date()
            tipo, inicio, fin = turnos.turno_que_empieza(fecha, ct)
            if a.turno and a.turno != tipo:
                tipo = a.turno
                inicio, fin = turnos._rango(tipo, fecha, ct)
        else:
            tipo, inicio, fin = turnos.ultimo_turno_terminado(
                datetime.now(), ct)
    else:   # sin turnos: dia calendario con horario_laboral
        fecha = (datetime.strptime(a.fecha, "%Y-%m-%d").date() if a.fecha
                 else datetime.now().date())
        ini_t, fin_t = cfg.get("horario_laboral", "00:00-12:00").split("-")
        h, m = (int(x) for x in ini_t.split(":"))
        inicio = datetime(fecha.year, fecha.month, fecha.day, h, m)
        h, m = (int(x) for x in fin_t.split(":"))
        fin = inicio.replace(hour=h, minute=m)
        if fin <= inicio:
            fin += timedelta(days=1)
        tipo = a.turno or "dia"

    override = None
    if a.horarios:
        with open(a.horarios, encoding="utf-8") as fh:
            override = {}
            for k, per in json.load(fh).items():
                if mapa.get(k.lower()) not in frentes:
                    raise SystemExit(f"Frente desconocido en --horarios: {k}")
                override[mapa[k.lower()]] = per
    resolver_periodos(frentes, tipo, inicio, fin, override)

    res, cob, sin_frente = consultar(a.db, inicio, fin, frentes, mapa)
    if sin_frente:
        print(f"[AVISO] Viajes de frentes que no estan en 'frentes': "
              f"{sorted(map(str, sin_frente))}")
    etiqueta = f"{inicio:%Y-%m-%d} {tipo}"
    titulo = (f"REPORTE DE VIAJES - TURNO {tipo.upper()} "
              f"{hora_dt(inicio)}-{hora_dt(fin)} "
              f"({inicio:%d/%m/%Y} al {fin:%d/%m/%Y})"
              if fin.date() != inicio.date() else
              f"REPORTE DE VIAJES - TURNO {tipo.upper()} "
              f"{hora_dt(inicio)}-{hora_dt(fin)} ({inicio:%d/%m/%Y})")
    salida = a.excel or f"reporte_turno_{inicio:%Y-%m-%d}_{tipo}.xlsx"
    tolvas_color = viajes_tolva_color(a.db, inicio, fin, mapa, frentes)
    por_hora = viajes_por_hora(a.db, inicio, fin, mapa, frentes)
    construir(frentes, res, cob, titulo, salida, tolvas_color, por_hora)
    tolvas = viajes_por_tolva(a.db, inicio, fin, mapa, frentes)
    texto = resumen(frentes, res, cob, titulo.replace("REPORTE DE VIAJES - ",
                                                      "Reporte "), tolvas)
    print(texto)
    print(f"\nExcel: {salida}")
    if a.telegram:
        enviar_telegram(texto)
        enviar_telegram_archivo(salida, titulo)


if __name__ == "__main__":
    main()
