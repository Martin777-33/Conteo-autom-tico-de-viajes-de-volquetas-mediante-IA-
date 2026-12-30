# Inicio rápido (Windows, VS Code)

## 0. Carpetas
- `C:\volquetas\`   → todos los archivos de la carpeta "volquetas"
- `C:\volquetas\anti_pausa\` → anti_pausa_sectores.py, capturar_boton.py, sectores.json y la carpeta botones\ (ezviz_play.png, tuya_retry.png)

## 1. Instalar (una vez)
```
cd C:\volquetas
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```
(Sin GPU: se usa CPU, ya configurado.)

## 2. Telegram (una vez)
```
setx TELEGRAM_TOKEN "TU_TOKEN"
setx TELEGRAM_CHAT_ID "TU_CHAT_ID"
```
Cierra y abre la terminal.

## 3. Acomodar la pantalla (como en tus capturas)
- BlueStacks (EZVIZ) a la izquierda: El Pincho Alto-WL arriba, Alto-PT abajo.
- Edge con Tuya a la derecha: Shiramentza 2 arriba, Shiramentza 3 abajo, SIN encimarse.
- Zoom de Edge al 100 %. No mover ventanas después de calibrar.

## 4. Medir las regiones de pantalla
```
python fuentes.py --region
```
Marca cada cámara SIN barras negras ni barras de título y copia el texto `pantalla:x,y,ancho,alto` en el campo `fuente` de `config_frentes.json`.

## 5. Probar y calibrar la línea de cada cámara
```
python probar_camara.py --camara cam_el_pincho_wl
python monitor_frentes.py --solo cam_shiramentza_2
```
La flecha amarilla "IN" debe apuntar a la izquierda en El Pincho y Shiramentza 3, y a la derecha en Shiramentza 2 (si no, cambia `sentido_salida`). Ajusta `linea` hasta que quede donde pasan las cargadas.

## 6. Anti-pausa (clic automático)
```
cd anti_pausa
python anti_pausa_sectores.py --seco --guardar-debug
```
Revisa que marque solo el ▶ de EZVIZ y "Retry" de Tuya. Luego corre sin `--seco`. Si no los encuentra, recaptura con `python capturar_boton.py --nombre tuya_retry`.

## 7. Entrenar el modelo (necesario antes de contar de verdad)
1. `python extraer_frames.py` de cada frente (distintas horas, día y noche).
2. Etiqueta en Roboflow/CVAT con las clases de `data.yaml`: volqueta_amarilla (incluye naranja), volqueta_gris, volqueta_roja, volqueta_blanca, excavadora.
3. Entrena en Google Colab y copia `best.pt` a `C:\volquetas`.
(Detalles en GUIA_PUESTA_EN_MARCHA.md, pasos 3-5.)

## 8. Correr
```
python monitor_frentes.py
```

## 9. Reporte diario
```
python reporte_diario.py                    # hoy
python reporte_diario.py --fecha 2026-11-19 --telegram
```
Genera `reporte_diario_<fecha>.xlsx` (viajes y m³ por frente y tipo de volqueta). Para un día con horarios distintos: `--horarios horarios_hoy.json`.

## Pendiente por completar
- Santa Elena: resto de volquetas y m³ (sección "frentes" del JSON).
- Cada día en El Pincho: revisar `linea` y `sentido_salida`.
