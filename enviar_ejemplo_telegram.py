#!/usr/bin/env python3
"""
Envía a tu Telegram un mensaje de ejemplo y, si quieres, un Excel como archivo.

Usa las mismas variables de entorno que el monitor:
    TELEGRAM_TOKEN y TELEGRAM_CHAT_ID

Uso (en la carpeta del proyecto, con el venv activo):
    python enviar_ejemplo_telegram.py
    python enviar_ejemplo_telegram.py --excel ejemplo_reporte_turno.xlsx
"""
import argparse
import os
import sys

import requests

TEXTO = """📊 Reporte de turno – 11/12/2026 (día)  [EJEMPLO]

Shiramentza 3: 41 viajes (820 m³)
  • Tolva derecha: 26 · Tolva izquierda: 12 · Sin asignar: 3
  • Por color: gris 18 · blanca 15 · amarilla 8
Shiramentza 2: 34 viajes (680 m³)
  • Por color: roja 12 · amarilla 11 · gris 11
El Pincho #28: 22 viajes (330 m³)
  • Por color: roja 9 · amarilla 8 · gris 5

Total del turno: 97 viajes
Paros de producción: 1 (18 min, Shiramentza 3)
Cámaras con incidentes: 2 (congelada: 1, sin señal: 1)"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--excel", help="archivo .xlsx a enviar como documento")
    args = ap.parse_args()
    token = os.environ.get("TELEGRAM_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        sys.exit("Faltan las variables TELEGRAM_TOKEN y/o TELEGRAM_CHAT_ID.")
    base = f"https://api.telegram.org/bot{token}"
    r = requests.post(f"{base}/sendMessage",
                      data={"chat_id": chat, "text": TEXTO}, timeout=30)
    print("mensaje:", r.status_code, r.json().get("description", "ok"))
    if args.excel:
        with open(args.excel, "rb") as f:
            r = requests.post(f"{base}/sendDocument", data={
                "chat_id": chat,
                "caption": "Reporte de turno (ejemplo)"},
                files={"document": f}, timeout=120)
        print("excel:", r.status_code, r.json().get("description", "ok"))


if __name__ == "__main__":
    main()
