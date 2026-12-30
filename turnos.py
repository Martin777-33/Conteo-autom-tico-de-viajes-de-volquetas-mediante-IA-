"""
Turnos que se alternan por semana (p. ej. una semana 18:00-06:00 "noche" y la
siguiente 06:00-18:00 "dia").

Configuracion en config_frentes.json:

  "turnos": {
    "noche": "18:00-06:00",
    "dia":   "06:00-18:00",
    "semana_referencia": "2026-11-23",     # cualquier fecha de una semana conocida
    "turno_referencia": "noche",           # turno que se trabaja en esa semana
    "inicio_semana": 0                     # 0 = lunes ... 6 = domingo
  }

Un turno pertenece a la semana en que EMPIEZA: el turno de noche que empieza
el domingo a las 18:00 y termina el lunes a las 06:00 cuenta en la semana del
domingo.
"""

from datetime import datetime, timedelta


def _hhmm(txt):
    h, m = (int(x) for x in txt.split(":"))
    return h, m


def _inicio_semana(fecha, dia_inicio):
    """Fecha (date) del primer dia de la semana que contiene `fecha`."""
    return fecha - timedelta(days=(fecha.weekday() - dia_inicio) % 7)


def tipo_de_semana(fecha, cfg_turnos):
    """'noche' o 'dia' segun la semana de `fecha` (date)."""
    di = int(cfg_turnos.get("inicio_semana", 0))
    ref = datetime.strptime(cfg_turnos["semana_referencia"], "%Y-%m-%d").date()
    sem = (_inicio_semana(fecha, di) - _inicio_semana(ref, di)).days // 7
    tipo_ref = cfg_turnos["turno_referencia"]
    otro = [k for k in ("noche", "dia") if k != tipo_ref][0]
    return tipo_ref if sem % 2 == 0 else otro


def _rango(tipo, fecha, cfg_turnos):
    ini_txt, fin_txt = cfg_turnos[tipo].split("-")
    h, m = _hhmm(ini_txt)
    inicio = datetime(fecha.year, fecha.month, fecha.day, h, m)
    h2, m2 = _hhmm(fin_txt)
    fin = inicio.replace(hour=h2, minute=m2)
    if fin <= inicio:
        fin += timedelta(days=1)
    return inicio, fin


def turno_que_empieza(fecha, cfg_turnos):
    """(tipo, inicio, fin) del turno que EMPIEZA en la fecha dada."""
    tipo = tipo_de_semana(fecha, cfg_turnos)
    ini, fin = _rango(tipo, fecha, cfg_turnos)
    return tipo, ini, fin


def turno_en(momento, cfg_turnos):
    """(tipo, inicio, fin) del turno al que pertenece `momento`, o None."""
    for d in (momento.date(), momento.date() - timedelta(days=1)):
        tipo, ini, fin = turno_que_empieza(d, cfg_turnos)
        if ini <= momento < fin:
            return tipo, ini, fin
    return None


def _ancla(hhmm, tipo, inicio):
    """Hora 'HH:MM' -> datetime dentro del turno que empieza en `inicio`.
    En el turno de noche, las horas antes de las 12:00 son del dia siguiente."""
    h, m = _hhmm(hhmm)
    d = inicio.date() + timedelta(days=1 if (tipo == "noche" and h < 12) else 0)
    return datetime(d.year, d.month, d.day, h, m)


def periodos_frente(cfg_frente, tipo, inicio, fin, override=None):
    """Periodos de trabajo REALES del frente dentro del turno [inicio, fin).
    Se recortan al turno del usuario."""
    per = override if override is not None else cfg_frente["periodos"]
    if isinstance(per, dict):
        per = per.get(tipo, [])
    salida = []
    for a_, b_ in per:
        ia, ib = _ancla(a_, tipo, inicio), _ancla(b_, tipo, inicio)
        if ib <= ia:
            ib += timedelta(days=1)
        ia, ib = max(ia, inicio), min(ib, fin)
        if ib > ia:
            salida.append((ia, ib))
    return salida


def buscar_frente(cfg, nombre):
    """Config del frente por nombre o alias (sin distinguir mayusculas)."""
    n = (nombre or "").lower()
    for k, v in cfg.get("frentes", {}).items():
        if k.startswith("_"):
            continue
        if k.lower() == n or n in [x.lower() for x in v.get("alias", [])]:
            return v
    return None


def en_horario(cfg, momento=None, frente=None):
    """True si ahora es horario de trabajo. Con `frente`, ademas debe caer
    dentro de los periodos de ese frente (fuera de descansos y de su turno)."""
    momento = momento or datetime.now()
    t = cfg.get("turnos")
    if t:
        turno = turno_en(momento, t)
        if turno is None:
            return False
        if frente:
            fc = buscar_frente(cfg, frente)
            if fc and fc.get("periodos"):
                tipo, ini, fin = turno
                return any(a <= momento < b
                           for a, b in periodos_frente(fc, tipo, ini, fin))
        return True
    from conteo_volquetas import in_work_hours
    return in_work_hours(cfg.get("horario_laboral"))


def ultimo_turno_terminado(momento, cfg_turnos):
    """(tipo, inicio, fin) del turno terminado mas reciente."""
    mejor = None
    for k in range(0, 4):
        d = momento.date() - timedelta(days=k)
        tipo, ini, fin = turno_que_empieza(d, cfg_turnos)
        if fin <= momento and (mejor is None or fin > mejor[2]):
            mejor = (tipo, ini, fin)
    return mejor
