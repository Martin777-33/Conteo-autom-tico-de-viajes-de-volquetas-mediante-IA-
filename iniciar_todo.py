#!/usr/bin/env python3
"""
Arranca TODO el sistema con un solo comando:

    python iniciar_todo.py

  1. anti_pausa  (clic automático en ▶ / Retry / modo reposo)
  2. monitor_frentes.py  (conteo, alertas, base de datos)
  3. reporte_diario.py   (se ejecuta solo al terminar cada turno)

Si alguno se cae, lo vuelve a levantar. Ctrl+C detiene todo.

Opciones:
    --minutos-despues 5    minutos después del fin de cada turno para el reporte
    --sin-anti-pausa       no arranca el clic automático
    --sin-reporte          no genera el reporte automático
    --simulacro            solo muestra lo que ejecutaría
"""

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))
import turnos  # noqa: E402
PY = sys.executable


def parse_args():
    ap = argparse.ArgumentParser(description="Inicia todo el sistema")
    ap.add_argument("--minutos-despues", type=int, default=5)
    ap.add_argument("--sin-anti-pausa", action="store_true")
    ap.add_argument("--sin-reporte", action="store_true")
    ap.add_argument("--simulacro", action="store_true")
    return ap.parse_args()


def procesos(a):
    """Lista de (nombre, comando, carpeta de trabajo)."""
    lista = []
    carpeta_ap = AQUI / "anti_pausa"
    if not a.sin_anti_pausa and (carpeta_ap / "anti_pausa_sectores.py").exists():
        lista.append(("anti_pausa", [PY, "anti_pausa_sectores.py"], carpeta_ap))
    elif not a.sin_anti_pausa:
        print("[AVISO] No encuentro anti_pausa\\anti_pausa_sectores.py: "
              "se arranca sin clic automático.")
    lista.append(("monitor", [PY, "monitor_frentes.py"], AQUI))
    return lista


def cargar_turnos():
    try:
        with open(AQUI / "config_frentes.json", encoding="utf-8") as fh:
            return json.load(fh).get("turnos")
    except (OSError, ValueError):
        return None


MARCA = AQUI / ".ultimo_reporte"


def leer_marca():
    try:
        return MARCA.read_text().strip()
    except OSError:
        return None


def guardar_marca(clave):
    try:
        MARCA.write_text(clave)
    except OSError:
        pass


def turno_por_reportar(cfg_turnos, minutos_despues, ultima_clave):
    """Clave 'AAAA-MM-DD tipo' del turno terminado que falta reportar, o None.
    Se espera `minutos_despues` tras el fin del turno."""
    if not cfg_turnos:
        return None
    ahora = datetime.now()
    tipo, ini, fin = turnos.ultimo_turno_terminado(ahora, cfg_turnos)
    clave = f"{ini:%Y-%m-%d} {tipo}"
    if clave != ultima_clave and ahora >= fin + timedelta(minutes=minutos_despues):
        return clave


def main():
    a = parse_args()
    lista = procesos(a)
    cmd_reporte = [PY, "reporte_diario.py", "--telegram"]

    if a.simulacro:
        for nombre, cmd, cwd in lista:
            print(f"[{nombre}] {' '.join(cmd)}   (en {cwd})")
        if not a.sin_reporte:
            print(f"[reporte] {' '.join(cmd_reporte)}   "
                  f"({a.minutos_despues} min despues de cada turno)")
        return

    vivos = {}
    for nombre, cmd, cwd in lista:
        vivos[nombre] = subprocess.Popen(cmd, cwd=cwd)
        print(f"[{nombre}] iniciado.")
        time.sleep(2)

    cfg_t = cargar_turnos()
    ultimo_reporte = leer_marca()
    if ultimo_reporte is None and cfg_t:
        # primera vez: no se manda de golpe un turno viejo
        t0 = turnos.ultimo_turno_terminado(datetime.now(), cfg_t)
        ultimo_reporte = f"{t0[1]:%Y-%m-%d} {t0[0]}"
        guardar_marca(ultimo_reporte)

    try:
        while True:
            time.sleep(10)
            for nombre, cmd, cwd in lista:
                if vivos[nombre].poll() is not None:
                    print(f"[{nombre}] se detuvo (código "
                          f"{vivos[nombre].returncode}); reiniciando en 5 s.")
                    time.sleep(5)
                    vivos[nombre] = subprocess.Popen(cmd, cwd=cwd)
            if not a.sin_reporte:
                clave = turno_por_reportar(cfg_t, a.minutos_despues,
                                           ultimo_reporte)
                if clave:
                    ultimo_reporte = clave
                    guardar_marca(clave)
                    print(f"[reporte] generando el reporte del turno {clave}...")
                    subprocess.Popen(cmd_reporte + ["--fecha", clave.split()[0],
                                                    "--turno", clave.split()[1]],
                                     cwd=AQUI)
    except KeyboardInterrupt:
        print("\nDeteniendo todo...")
    finally:
        for p in vivos.values():
            if p.poll() is None:
                p.terminate()


if __name__ == "__main__":
    main()
