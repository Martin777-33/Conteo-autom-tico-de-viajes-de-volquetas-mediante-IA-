# Guía de puesta en marcha

Sistema: cuenta solo las volquetas **cargadas**, vigila el retorno (11 min), el paro de volquetas y la excavadora (15 min sin moverse), y genera el reporte por turno.

## Cómo decide qué cuenta

Se combinan dos filtros:

1. **Sentido de cruce.** La línea virtual cuenta como viaje solo lo que cruza en `sentido_salida` (el de las cargadas). Lo que cruza al otro lado (vacías que regresan) se registra como *retorno* y sirve para medir el ciclo de 11 min, pero no suma viajes.
2. **Estado de carga (opcional).** Con el modelo por colores no se usa: las cargadas salen siempre por el mismo camino y el sentido de cruce las separa. Solo funcionaría si agregas clases de cargada/vacía.

Si el modelo no tiene esas dos clases, funciona solo con el filtro 1 (y avisa al iniciar).

## Paso 1. Preparar el equipo

- PC o mini-PC con Python 3.10 o superior y acceso de red a las cámaras. Con una GPU NVIDIA moderna (GTX 1650 / RTX 3050 o superior, con 4 GB de memoria o más) rinde mucho mejor.
- **Tu PC actual tiene una GeForce GT 730**, que no sirve para esto (arquitectura Kepler de 2013, 1 GB de memoria; las versiones actuales de PyTorch no la soportan). Por eso el monitor está configurado para correr en **CPU** (`"dispositivo": "cpu"`) y procesa solo ~5 cuadros por segundo por cámara (`fps_proceso`), suficiente para vehículos lentos. Mide cómo rinde tu procesador con `python medir_velocidad.py --imagen una_foto_de_la_camara.jpg` antes de seguir. El entrenamiento se hace en Google Colab (paso 5).
- Instalar: `pip install ultralytics opencv-python requests numpy pandas openpyxl`
- Copiar a una carpeta: `conteo_volquetas.py`, `monitor_frentes.py`, `reporte_turno.py`, `reporte_diario.py`, `config_frentes.json`, `extraer_frames.py`, `probar_camara.py`, `medir_velocidad.py`, `fuentes.py`, `colores.py`, `data.yaml`.
- Telegram: crear un bot con @BotFather (te da el token), agregarlo a un grupo y obtener el `chat_id`. Guardar como variables de entorno `TELEGRAM_TOKEN` y `TELEGRAM_CHAT_ID`.
- Probar cada cámara con `python probar_camara.py --config config_frentes.json`: abre la URL, mide resolución y FPS reales, avisa si la imagen está muy oscura o con focos quemados, y guarda en `pruebas/` una imagen con la línea de conteo dibujada. (Antes de seguir, VLC también sirve para comprobar la URL RTSP.)

## Paso 1b. Conseguir el video directo (RTSP) de tus cámaras

El sistema lee el video por **RTSP desde la red local**. Los emuladores de celular sirven para mirar, pero no para esto: la app tiene que estar abierta, el video se degrada y se corta. Cada marca funciona distinto:

| Marca | ¿RTSP? | Cómo |
|---|---|---|
| **Tapo** | Sí en la mayoría de modelos con corriente. Las de batería o solar, en general no | En la app: cámara > Configuración > Ajustes avanzados > **Cuenta de cámara**; crea un usuario y una clave (distintos de tu cuenta Tapo). URL: `rtsp://usuario:clave@IP:554/stream1` (calidad alta) o `/stream2` (estándar) |
| **EZVIZ** | Depende del modelo y del firmware. Los videoporteros no | Usuario `admin` y la clave local del dispositivo (el código de verificación de la etiqueta puede haber cambiado si modificaste la clave de cifrado; no es la clave de tu cuenta EZVIZ). Puerto 554. En modelos como la C6N la ruta documentada es `/ch1/main`; en otros depende del modelo |
| **Smart Life (Tuya)** | No de fábrica | No ofrecen RTSP ni ONVIF locales. Existe un proyecto comunitario no oficial, `tuya-rtsp-bridge`, que los expone como RTSP con Docker, pero exige iniciar sesión con tu cuenta Smart Life y sigue dependiendo de la nube de Tuya. La alternativa sencilla es usar para esto una cámara Tapo o una con RTSP/ONVIF |

Pasos:

1. La PC y las cámaras deben estar en la **misma red** (o conectadas por VPN).
2. Averigua la IP de cada cámara (en la app, información del dispositivo, o en la lista de equipos del router) y déjala **fija** con una reserva DHCP en el router.
3. Prueba la URL en VLC (*Medio > Abrir ubicación de red*). Si VLC la reproduce, `probar_camara.py` también.
4. Si la clave tiene símbolos como `@ : / # %`, escríbelos codificados en la URL (`@` → `%40`, `:` → `%3A`, `/` → `%2F`, `#` → `%23`, `%` → `%25`), o usa una clave solo con letras y números.
5. Calidad: `stream1` da más detalle (útil para ver la carga en la tolva) y `stream2` pesa menos para el procesador. Prueba ambas con `probar_camara.py` y mide con `medir_velocidad.py`.

## Paso 1c. Si solo puedes ver la cámara en una app: leer la pantalla

Cuando una cámara no ofrece RTSP (por ejemplo las Smart Life, o las EZVIZ que solo se ven en su app), el sistema puede **"mirar" el rectángulo de la pantalla** donde se ve esa cámara y tratarlo como su video. Se indica en `config_frentes.json`:

```
"fuente": "pantalla:100,200,640,360"      (x, y, ancho, alto en pixeles)
```

1. Instala la librería: `pip install mss`.
2. Acomoda cada cámara en pantalla, **sin que se tapen entre sí**, y deja las ventanas quietas. Si usas el emulador, que cada cámara se vea lo más grande posible (ideal 640x360 px o más). Con mosaicos pequeños (por ejemplo 245x130 px) no se distingue bien cargada/vacía ni el color.
3. Obtén las coordenadas de cada cámara: `python fuentes.py --region` (5 segundos para poner el mouse en la esquina superior izquierda y 5 para la inferior derecha). Te imprime el texto `pantalla:x,y,ancho,alto` para pegar en `fuente`.
4. Comprueba con `python probar_camara.py --camara cam_el_pincho`: guarda en `pruebas/` lo que ve el programa, con la línea dibujada.

Límites: la sesión de Windows debe estar desbloqueada y con la pantalla encendida; la escala de pantalla de Windows debe ser la misma con la que mediste; y si la app se reorganiza, hay que volver a medir. La herramienta `anti_pausa_sectores.py` puede seguir corriendo al mismo tiempo para que las apps no se pausen.

## Paso 1d. Contar los viajes por color de volqueta

Con `"colores": {"activo": true}` el monitor reconoce el color de cada volqueta que cruza la línea (amarilla, gris, roja, blanca, verde, azul, negra) y lo guarda con el viaje. El reporte muestra, por frente: `gris 22, amarilla 8, roja 1`, y una hoja de Excel "Viajes por color" con el primer y el último viaje de cada color. El control de los 11 minutos de regreso también se hace por color ("una volqueta gris lleva 12 min sin volver").

Cómo calibrarlo con tus propias fotos:

1. Toma una captura donde se vea cada volqueta (de día y, aparte, de noche).
2. Mide la caja de una volqueta (x1,y1,x2,y2) y ejecuta: `python colores.py --imagen captura.png --caja 885,365,1090,640`. Dice el color y los porcentajes. También puedes recortar varias volquetas en una carpeta y ejecutar `python colores.py --carpeta recortes/`.
3. Si una volqueta sale con otro color, ajusta en `config_frentes.json` (sección `colores`): `alias` (por defecto la **naranja se cuenta como amarilla**; ponlo en `{}` si quieres separarlas), `region_caja` (parte de la caja que se analiza) o `parametros`.

Límites reales:
- Una volqueta muy embarrada o en sombra tiende a verse **gris**.
- Si dos volquetas distintas tienen el mismo color (por ejemplo dos Sany grises), se cuentan juntas como "gris". Para separarlas hay que pintar un número visible y activar `identificar_unidad_ocr`.
- De noche los focos y faros distorsionan el color: calibra con capturas nocturnas. Si falla, el viaje se cuenta igual pero queda como "sin color".

## Paso 2. Ubicar bien la cámara

- Vista **lateral y en altura**, de modo que se vea la **tolva** y se note si lleva material. Si solo se ve la cabina, el modelo no podrá distinguir cargada de vacía.
- La excavadora debe verse completa o casi completa, para poder medir su movimiento.
- Evitar contraluz; si trabajan al anochecer, necesita iluminación o modo infrarrojo.

## Paso 3. Juntar imágenes (1 a 2 días)

```
python extraer_frames.py --source "rtsp://usuario:clave@192.168.1.50:554/stream1" --cada 8 --max 1000 --out dataset/frente_A
```

Hazlo en cada cámara y en distintos horarios, **de día y de noche**. Meta: al menos 300 a 500 ejemplos de cada clase (cargada, vacía, excavadora), con cerca de un tercio de las imágenes nocturnas.

Ojo: con `--cada 8 --max 1000` solo cubres unas 2 horas seguidas. Como el trabajo es de 01:00 a 12:00, reparte las imágenes dentro de ese turno: `--horario 01:00-12:00 --cada 45 --max 880` guarda una imagen cada 45 s solo dentro del horario (unas 880 en un turno completo; fuera del horario se queda en espera). Déjalo corriendo y repítelo otro día. Las de 01:00 a 06:00 serán de noche y las de 06:00 a 12:00 de día.

## Paso 4. Etiquetar

Usa Roboflow, CVAT o Label Studio y dibuja **una caja por objeto**, con la volqueta COMPLETA (cabina y tolva, con o sin carga), en estas 6 clases y en este orden (igual que `data.yaml`):

| # | Clase | Qué marcar |
|---|---|---|
| 0 | `volqueta_amarilla` | volqueta amarilla (también las naranja) |
| 1 | `volqueta_gris` | volqueta gris o blanco-grisácea (Sany gris) |
| 2 | `volqueta_roja` | volqueta roja |
| 3 | `volqueta_blanca` | volqueta blanca |
| 4 | `excavadora` | la excavadora completa |
| 5 | `carga_material` | SOLO el material que ya está dentro de la tolva (el montón visible), una caja sobre ese montón. No marques el material cayendo de la cuchara ni el del suelo |

Reglas: marca TODAS las volquetas visibles, también las lejanas, vacías, de frente o parcialmente cortadas; no marques la excavadora como volqueta aunque sea amarilla. El color se decide por el cuerpo del camión, no por la carga ni por la cuchara. Sin clase "cargada/vacía": el sentido de cruce de la línea ya separa las cargadas. Exporta en formato **YOLO**, 80 % entrenamiento / 20 % validación, en `dataset/images/{train,val}` y `dataset/labels/{train,val}`.

## Paso 5. Entrenar

```
yolo detect train data=data.yaml model=yolov8s.pt epochs=60 imgsz=640
```

**Con tu GeForce GT 730 no se puede entrenar** (ver paso 1). Entrena gratis en Google Colab y deja tu PC solo para ejecutar el monitor:

1. Comprime la carpeta `dataset` (con `images/`, `labels/` y un `data.yaml` que diga `path: /content/dataset`) en un `dataset.zip` que tenga la carpeta `dataset` en la raíz, y súbelo a Google Drive.
2. En colab.research.google.com crea un cuaderno nuevo y elige *Entorno de ejecución > Cambiar tipo de entorno > GPU (T4)*.
3. Ejecuta, en celdas separadas:

```
!pip -q install ultralytics
from google.colab import drive; drive.mount('/content/drive')
!unzip -q /content/drive/MyDrive/dataset.zip -d /content
!yolo detect train data=/content/dataset/data.yaml model=yolov8n.pt epochs=60 imgsz=640 batch=16 project=/content/drive/MyDrive/entrenamiento name=n
```

4. Al terminar, baja `best.pt` desde `entrenamiento/n/weights/` en tu Drive y cópialo a la carpeta del sistema. En `config_frentes.json` ya está `"modelo": "best.pt"`.

Entrena primero con `yolov8n.pt` (el más liviano, el que mejor corre en CPU). Si `medir_velocidad.py` muestra que te sobra velocidad, repite con `yolov8s.pt` y compara la precisión. Los resultados se guardan en tu Drive, así que si la sesión gratuita se corta puedes continuar con `!yolo detect train resume model=/content/drive/MyDrive/entrenamiento/n/weights/last.pt`.

Revisa las métricas al terminar: si dos colores se confunden entre sí (por ejemplo gris y blanca), faltan imágenes o el criterio de etiquetado no es consistente.

## Paso 6. Calibrar cada cámara

```
python monitor_frentes.py --config config_frentes.json --solo cam_frente_A
```

Se abre una ventana con detecciones. Ajusta en `config_frentes.json`:

- `linea`: `[x1, y1, x2, y2]` en fracciones 0 a 1. Ponla **atravesando el carril**, donde las volquetas pasan de forma clara y alejada de la excavadora.
- `sentido_salida`: la flecha amarilla **IN** indica hacia dónde se considera "in". Si las cargadas avanzan en el sentido de la flecha, pon `"in"`; si van en contra, `"out"`.
- `umbral_movimiento` de la excavadora: con la ventana verás "mov 0.0xx" sobre ella. Anota el valor con la excavadora trabajando y con ella parada, y fija el umbral entre ambos.
- `confianza`: sube si hay falsos positivos, baja si se pierden volquetas.

## Paso 7. Validar contra el conteo manual

Durante 1 o 2 horas compara el conteo del sistema con el que lleva tu gente. Revisa dos cosas: que no cuente vacías y que no se pierdan cargadas. Ajusta línea, sentido y confianza hasta que coincidan. Recomiendo correr 1 o 2 días en paralelo con el conteo manual antes de dejar de depender de él.

## Paso 8. Dejarlo en producción

```
python monitor_frentes.py --config config_frentes.json
```

Como servicio en Linux (`/etc/systemd/system/monitor-frentes.service`):

```
[Unit]
Description=Monitor de frentes
After=network-online.target

[Service]
WorkingDirectory=/opt/volquetas
Environment=TELEGRAM_TOKEN=tu_token
Environment=TELEGRAM_CHAT_ID=tu_chat_id
ExecStart=/usr/bin/python3 monitor_frentes.py --config config_frentes.json
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

Luego: `sudo systemctl enable --now monitor-frentes`. En Windows, el Programador de tareas (o NSSM) hace lo mismo.

Reporte automático al final del turno (cron): `5 12 * * *  cd /opt/volquetas && python reporte_turno.py --telegram` (a las 12:05, cuando termina el turno)

## Operación de noche

De noche los focos de la excavadora y los faros de las volquetas deslumbran la cámara y la tolva se ve oscura. Qué hacer:

1. **Ajustes de la cámara** (en su página web): activa WDR o HLC (compensación de luces fuertes) y baja un poco la exposición o la ganancia, para que los focos no "quemen" la imagen.
2. **Luz en la línea de conteo:** un reflector apuntando al camino (no hacia la cámara) ayuda más que cualquier ajuste de software.
3. **Entrenar con imágenes nocturnas** etiquetadas (paso 3). Sin ellas, el modelo rendirá mucho peor de noche.
4. **Conteo cuando el modelo duda:** solo se descarta una volqueta si el modelo la ve claramente *vacía*; si duda, se cuenta, porque el sentido de cruce ya deja fuera a las vacías. Si aun así de noche confunde cargada con vacía, pon `"filtrar_por_carga": false` en esa cámara y contará solo por sentido (fiable si las cargadas siempre salen por el mismo camino). Esa opción aplica a todas las horas de esa cámara.
5. **Horario:** ya está en `"horario_laboral": "01:00-12:00"`. Fuera de ese horario el sistema no envía alertas ni guarda muestras.
6. **Reporte del turno:** `python reporte_turno.py` toma por defecto hoy de 01:00 a 12:00. Si algún día cambia el turno, se pasa con `--turno`; también admite turnos que cruzan medianoche (`--turno 18:00-06:00`, con `--fecha` el día en que empieza).
7. **Excavadora de noche:** los focos y los faros cambian el brillo y pueden aparentar movimiento. Calibra `umbral_movimiento` también de noche, con la excavadora parada.

## Qué esperar

- Primera semana: ajustes de línea, umbrales y reentrenar con las imágenes donde falló. Es normal.
- Las alertas de retorno sin OCR indican que *alguna* volqueta lleva más de 11 min fuera, no cuál. Para saber cuál, pinta un número grande en cada volqueta y activa `identificar_unidad_ocr`.
- Las mangueras de agua están desactivadas por ahora (`mangueras_pendiente` en el JSON).


## El Pincho: cámara montada en la excavadora (conteo por carga)

La cámara se mueve con la excavadora, así que no hay línea fija. En `cam_el_pincho_wl` el conteo usa `"modo_conteo": "carga"`: se cuenta **un viaje** cuando una volqueta (con su color) tiene material visible en la tolva durante `carga_min_s` segundos (10 por defecto). Se cuenta una sola vez por carga: termina cuando no se ve volqueta con material durante `fin_sesion_s` (25 s), o si cambia el color de la volqueta cargada por más de `cambio_color_s` (15 s).

Límites a vigilar: dos volquetas del MISMO color seguidas sin que se deje de ver carga entre una y otra se cuentan como una; sin línea de salida no hay control de retorno (11 min) en este frente. Compara con tu conteo manual los primeros días y ajusta esos tres tiempos.

La excavadora de El Pincho se vigila por el movimiento de la escena (`camara_en_excavadora`): si la imagen casi no cambia durante 15 min, avisa. `umbral_movimiento_camara` (0.05) se ajusta mirando el valor "mov" en `python monitor_frentes.py --solo cam_el_pincho_wl`.
