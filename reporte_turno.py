#!/usr/bin/env python3
"""
Reporte por turno a partir de operacion.db (generada por monitor_frentes.py).

Incluye:
  * Viajes por frente, por cámara y por hora
  * Viajes por frente y color de volqueta (con primer y último viaje)
  * Excavadoras: minutos visibles / con actividad por cámara
  * Mangueras de agua: minutos con agua / sin agua / tapadas, por tolva
  * Ciclos de retorno por unidad (si se usa OCR) y cuántos pasaron el límite
  * Lista de alertas del turno

Requisitos:  pip install pandas openpyxl requests

Uso:
    python reporte_turno.py                         # hoy, 01:00-12:00
    python reporte_turno.py --fecha 2026-11-03 --turno 06:00-18:00
    python reporte_turno.py --telegram              # envía resumen por Telegram
    python reporte_turno.py --fecha 2026-11-03 --turno 18:00-06:00
        # turno nocturno: empieza el 3 y termina el 4 a las 06:00

Para enviarlo automáticamente al final del turno, prográmalo con cron:
    5 12 * * *  cd /ruta && python reporte_turno.py --telegram
"""

import argparse
import os
import sqlite3
from datetime import datetime, timedelta

import pandas as pd
import requests

MUESTRA_MIN = 1.0   # cada muestra de la tabla 'muestras' representa 1 minuto


def enviar_telegram(texto):
    """Envía el resumen por Telegram (no depende de las librerías de visión,
    así el reporte puede correr en cualquier PC con acceso a operacion.db)."""
    token = os.getenv("TELEGRAM_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not (token and chat_id):
        print("[AVISO] Sin TELEGRAM_TOKEN/TELEGRAM_CHAT_ID: no se envió.")
        return
    try:
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      data={"chat_id": chat_id, "text": texto}, timeout=15)
    except requests.RequestException as exc:
        print(f"[ERROR] No se pudo enviar por Telegram: {exc}")


def parse_args():
    ap = argparse.ArgumentParser(description="Reporte de turno")
    ap.add_argument("--db", default="operacion.db")
    ap.add_argument("--fecha", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--turno", default="01:00-12:00", help="HH:MM-HH:MM")
    ap.add_argument("--excel", default=None,
                    help="Archivo de salida (por defecto reporte_<fecha>.xlsx)")
    ap.add_argument("--limite-ciclo", type=float, default=11.0,
                    help="Minutos máximos de retorno")
    ap.add_argument("--telegram", action="store_true",
                    help="Enviar resumen por Telegram")
    return ap.parse_args()


def cargar(db, desde, hasta):
    con = sqlite3.connect(db)
    ev = pd.read_sql_query(
        "SELECT * FROM eventos WHERE ts BETWEEN ? AND ? ORDER BY ts",
        con, params=(desde, hasta))
    mu = pd.read_sql_query(
        "SELECT * FROM muestras WHERE ts BETWEEN ? AND ? ORDER BY ts",
        con, params=(desde, hasta))
    try:
        ag = pd.read_sql_query(
            "SELECT * FROM agua WHERE ts BETWEEN ? AND ? ORDER BY ts",
            con, params=(desde, hasta))
    except (pd.errors.DatabaseError, sqlite3.Error):
        ag = pd.DataFrame()   # base creada antes de existir la tabla 'agua'
    con.close()
    return ev, mu, ag


def construir(ev, mu, ag, limite):
    if "color" not in ev.columns:          # base creada antes del color
        ev = ev.assign(color=None)
    viajes = ev[ev["tipo"] == "viaje"].copy()
    viajes["color"] = viajes["color"].fillna("sin color")

    por_camara = (viajes.groupby(["frente", "camara"]).size()
                  .rename("viajes").reset_index())
    por_frente = (viajes.groupby("frente").size()
                  .rename("viajes").reset_index())

    if viajes.empty:
        por_color = pd.DataFrame()
        por_hora = pd.DataFrame()
    else:
        viajes["_ts"] = pd.to_datetime(viajes["ts"])
        por_color = (viajes.groupby(["frente", "color"])
                     .agg(viajes=("id", "count"),
                          primer_viaje=("_ts", "min"),
                          ultimo_viaje=("_ts", "max"))
                     .reset_index())
        por_color["primer_viaje"] = por_color["primer_viaje"].dt.strftime(
            "%H:%M")
        por_color["ultimo_viaje"] = por_color["ultimo_viaje"].dt.strftime(
            "%H:%M")
        por_color = por_color.sort_values(["frente", "viajes"],
                                          ascending=[True, False])
        viajes["hora"] = pd.to_datetime(viajes["ts"]).dt.strftime(
            "%Y-%m-%d %H:00")   # orden cronológico, también de noche
        por_hora = viajes.pivot_table(index="hora", columns="frente",
                                      values="id", aggfunc="count",
                                      fill_value=0)
        por_hora["TOTAL"] = por_hora.sum(axis=1)

    if mu.empty:
        excav = pd.DataFrame()
    else:
        g = mu.groupby(["frente", "camara"])
        excav = g.apply(lambda d: pd.Series({
            "minutos_monitoreados": len(d) * MUESTRA_MIN,
            "minutos_excavadora_visible":
                (d["excav_visibles"] > 0).sum() * MUESTRA_MIN,
            "minutos_excavadora_activa":
                (d["excav_activas"] > 0).sum() * MUESTRA_MIN,
        }), include_groups=False).reset_index()
        excav["pct_activa"] = (100 * excav["minutos_excavadora_activa"]
                               / excav["minutos_monitoreados"]).round(1)

    if ag.empty:
        mangueras = pd.DataFrame()
    else:
        mangueras = (ag.groupby(["frente", "camara", "manguera"])["estado"]
                     .agg(minutos_monitoreados="count",
                          minutos_con_agua=lambda s: (s == 1).sum(),
                          minutos_sin_agua=lambda s: (s == 0).sum(),
                          minutos_tapada=lambda s: (s == -1).sum())
                     .reset_index())
        mangueras["pct_con_agua"] = (
            100 * mangueras["minutos_con_agua"]
            / (mangueras["minutos_monitoreados"]
               - mangueras["minutos_tapada"]).clip(lower=1)).round(1)
        for c in ("minutos_monitoreados", "minutos_con_agua",
                  "minutos_sin_agua", "minutos_tapada"):
            mangueras[c] = mangueras[c] * MUESTRA_MIN

    ciclos = ev[ev["tipo"] == "ciclo"]
    if ciclos.empty:
        resumen_ciclos = pd.DataFrame()
    else:
        # La "unidad" es el número leído por OCR; si no hay, se usa el color
        ident = (ciclos["unidad"].fillna(ciclos["color"])
                 .fillna("sin identificar"))
        ciclos = ciclos.assign(unidad=ident)
        resumen_ciclos = (ciclos.groupby(["frente", "unidad"])["valor"]
                          .agg(ciclos="count", promedio_min="mean",
                               maximo_min="max",
                               sobre_limite=lambda s: (s > limite).sum())
                          .round(1).reset_index())

    alertas = ev[ev["tipo"].str.startswith("alerta")][
        ["ts", "frente", "camara", "tipo", "unidad", "detalle"]]

    return {
        "viajes_frente": por_frente, "viajes_camara": por_camara,
        "viajes_hora": por_hora, "viajes_color": por_color,
        "excavadoras": excav,
        "mangueras": mangueras,
        "ciclos": resumen_ciclos, "alertas": alertas, "ciclos_raw": ciclos,
    }


def texto_resumen(fecha, turno, r, limite):
    lin = [f"📊 Reporte {fecha} ({turno})", ""]
    if r["viajes_frente"].empty:
        lin.append("Viajes: sin registros en el turno.")
    else:
        lin.append("🚚 Viajes por frente:")
        for _, f in r["viajes_frente"].iterrows():
            det = r["viajes_camara"][r["viajes_camara"]["frente"]
                                     == f["frente"]]
            partes = ", ".join(f"{c['camara']}: {c['viajes']}"
                               for _, c in det.iterrows())
            lin.append(f" • {f['frente']}: {f['viajes']} ({partes})")
        lin.append(f" TOTAL: {int(r['viajes_frente']['viajes'].sum())}")

        pc = r["viajes_color"]
        if not pc.empty and not (pc["color"] == "sin color").all():
            lin += ["", "🎨 Viajes por color en cada frente:"]
            for frente, g in pc.groupby("frente", sort=False):
                detalle = ", ".join(f"{c['color']} {c['viajes']}"
                                    for _, c in g.iterrows())
                lin.append(f" • {frente}: {detalle}")

    if not r["excavadoras"].empty:
        lin += ["", "🚧 Excavadoras (minutos activos / monitoreados):"]
        for _, e in r["excavadoras"].iterrows():
            lin.append(f" • {e['frente']} ({e['camara']}): "
                       f"{e['minutos_excavadora_activa']:.0f} / "
                       f"{e['minutos_monitoreados']:.0f} min "
                       f"({e['pct_activa']}%)")

    if not r["mangueras"].empty:
        lin += ["", "💧 Mangueras (minutos con agua / minutos visibles):"]
        for _, m in r["mangueras"].iterrows():
            visibles = m["minutos_monitoreados"] - m["minutos_tapada"]
            lin.append(f" • {m['frente']} · {m['manguera']}: "
                       f"{m['minutos_con_agua']:.0f} / {visibles:.0f} min "
                       f"({m['pct_con_agua']}%), sin agua "
                       f"{m['minutos_sin_agua']:.0f} min")

    if not r["ciclos_raw"].empty:
        c = r["ciclos_raw"]["valor"]
        lin += ["", f"⏱️ Ciclos de retorno: {len(c)} registrados, promedio "
                    f"{c.mean():.1f} min, máx {c.max():.1f} min, "
                    f"{(c > limite).sum()} sobre {limite:.0f} min."]

    lin += ["", f"🚨 Alertas en el turno: {len(r['alertas'])}"]
    if not r["alertas"].empty:
        for tipo, n in r["alertas"]["tipo"].value_counts().items():
            lin.append(f" • {tipo.replace('alerta_', '')}: {n}")
    return "\n".join(lin)


def main():
    args = parse_args()
    ini, fin = args.turno.split("-")
    d0 = datetime.strptime(args.fecha, "%Y-%m-%d")
    # Turno nocturno que cruza medianoche (ej. 18:00-06:00): termina al día
    # siguiente. --fecha es el día en que EMPIEZA el turno.
    d1 = d0 + timedelta(days=1) if fin <= ini else d0
    desde = f"{args.fecha}T{ini}:00"
    hasta = f"{d1:%Y-%m-%d}T{fin}:59"

    ev, mu, ag = cargar(args.db, desde, hasta)
    if ev.empty and mu.empty and ag.empty:
        print("No hay datos para ese turno.")
        return

    r = construir(ev, mu, ag, args.limite_ciclo)
    salida = args.excel or f"reporte_{args.fecha}.xlsx"
    with pd.ExcelWriter(salida, engine="openpyxl") as xw:
        r["viajes_frente"].to_excel(xw, sheet_name="Viajes por frente",
                                    index=False)
        r["viajes_camara"].to_excel(xw, sheet_name="Viajes por camara",
                                    index=False)
        r["viajes_color"].to_excel(xw, sheet_name="Viajes por color",
                                   index=False)
        r["viajes_hora"].to_excel(xw, sheet_name="Viajes por hora")
        r["excavadoras"].to_excel(xw, sheet_name="Excavadoras", index=False)
        r["mangueras"].to_excel(xw, sheet_name="Mangueras", index=False)
        r["ciclos"].to_excel(xw, sheet_name="Ciclos por unidad", index=False)
        r["alertas"].to_excel(xw, sheet_name="Alertas", index=False)
        for ws in xw.book.worksheets:
            for col in ws.columns:
                ancho = max(len(str(c.value or "")) for c in col) + 2
                ws.column_dimensions[col[0].column_letter].width = min(ancho, 60)

    texto = texto_resumen(args.fecha, args.turno, r, args.limite_ciclo)
    print(texto)
    print(f"\nExcel guardado en: {salida}")
    if args.telegram:
        enviar_telegram(texto)


if __name__ == "__main__":
    main()
