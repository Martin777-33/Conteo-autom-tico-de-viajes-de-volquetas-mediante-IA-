# Monitoreo de volquetas en frentes de minería (YOLOv8 + ByteTrack)

Sistema en Python que vigila varios frentes de explotación con cámaras, **cuenta los viajes de volquetas cargadas** (por frente, color y tolva) y envía **alertas por Telegram** y **reportes en Excel**. Corre en CPU, sin GPU.

> Estado: en producción piloto. Las reglas anti-falsos conteos están probadas en simulación y se siguen validando en cámaras reales.

## Qué hace

- **Conteo de viajes** por cruce de una línea virtual (solo volquetas cargadas que salen), por frente, color (amarilla, blanca, gris, roja) y **tolva** (izquierda/derecha). Los viajes que vienen "de atrás" (cargados fuera de cámara) se cuentan como *sin asignar*.
- **Alertas por Telegram**: paro de producción, demora de retorno (> 11 min), excavadora inactiva (> 15 min), cámara congelada o desconectada.
- **Anti-pausa**: hace clic automático en los botones de pausa/reintento de las apps de cámara (EZVIZ en BlueStacks, Tuya en Edge) mediante *template matching*.
- **Reportes** por turno y diarios en Excel (hojas: reporte diario, por tolva, por hora, cobertura), con envío por Telegram.
- **Turnos rotativos** semanales (día 06:00–18:00, noche 18:00–06:00).
- **Ciclo de mejora**: revisión de viajes falsos, captura automática de fotos y autoetiquetado para reentrenar.

## Cómo funciona

1. La fuente de video puede ser RTSP, un archivo, o una **región de pantalla** (`pantalla:x,y,w,h`) cuando la cámara solo se ve en una app.
2. YOLOv8n detecta `carga_material`, `excavadora`, `volqueta_amarilla`, `volqueta_blanca`, `volqueta_gris`, `volqueta_roja`.
3. ByteTrack asigna IDs (BoT-SORT con ReID es opcional y está sin probar).
4. Un viaje cuenta cuando una volqueta cargada cruza la línea en `sentido_salida`.
5. La tolva se asigna por zona o por la posición de la excavadora que la carga.
6. Filtros anti-falsos: reingreso, confirmación de salida (retroceso/avance), ventana de duplicados, puente de saltos de ID y conteo tolerante a pérdidas de detección.
7. Todo se guarda en SQLite (`operacion.db`, tabla `eventos`).

## Estructura

| Archivo | Función |
|---|---|
| `monitor_frentes.py` | Monitor principal multi-frente: conteo, tolvas, alertas, capturas |
| `config_frentes.json` | Configuración de cámaras, líneas, zonas y parámetros |
| `fuentes.py` | Fuentes de video (RTSP, archivo, pantalla) |
| `turnos.py` | Lógica de turnos día/noche |
| `colores.py` | Clasificación de color de la volqueta |
| `reporte_diario.py` | Reporte Excel diario y envío a Telegram |
| `reporte_turno.py`, `reporte_tolvas.py` | Reportes por turno y por tolva |
| `revisar_viajes.py` | Revisión manual de viajes (V/F/N/B/Q) y marcado de falsos |
| `autoetiquetar.py` | Preetiquetado de imágenes con el modelo actual |
| `extraer_frames.py` | Extrae fotogramas de cámara o video para el dataset |
| `elegir_zonas.py` | Dibuja línea y zonas de tolva sobre una imagen |
| `anti_pausa.py`, `anti_pausa_sectores.py`, `sectores.json` | Clic automático en botones |
| `capturar_boton.py` | Captura la imagen de un botón para el anti-pausa |
| `probar_camara.py` | Prueba fuentes: resolución, FPS, luz, línea dibujada |
| `medir_velocidad.py` | Mide FPS del modelo en tu PC |
| `ver_coordenadas.py` | Muestra coordenadas del mouse (reemplazado por `capturar_boton.py`) |
| `conteo_volquetas.py`, `conteo_multicamara.py` | Versiones iniciales del conteo |
| `bytetrack_largo.yaml` | Configuración del tracker |
| `data.yaml` | Ejemplo de entrenamiento (**desactualizado**, ver abajo) |
| `GUIA_PUESTA_EN_MARCHA.md` | Guía paso a paso de instalación |

## Requisitos e instalación

- Python 3.10 o superior (Windows probado; Linux/macOS sin la parte de clics).
- Un modelo entrenado `best.pt` en la carpeta del proyecto (no se incluye en el repo).

```bash
python -m venv venv
venv\Scripts\activate          # Windows (en Linux/macOS: source venv/bin/activate)
pip install -r requirements.txt
```

### Telegram

Crea un bot con @BotFather, añádelo a un grupo y define las variables de entorno:

```powershell
setx TELEGRAM_TOKEN "123456:ABC..."
setx TELEGRAM_CHAT_ID "-100123456789"
```

**Nunca subas el token al repositorio.**

## Uso

```bash
# Probar cámaras y ver la línea de conteo
python probar_camara.py --config config_frentes.json

# Dibujar línea y zonas de tolva
python elegir_zonas.py

# Monitor de todos los frentes
python monitor_frentes.py --config config_frentes.json

# Una sola cámara, con ventana
python monitor_frentes.py --solo cam_shiramentza_3

# Reporte diario (Excel + Telegram)
python reporte_diario.py --fecha 2026-12-30 --telegram
python reporte_diario.py --fecha 2026-12-30 --excel mi_reporte.xlsx

# Revisar viajes y marcar falsos (reversible con --deshacer)
python revisar_viajes.py

# Autoetiquetar nuevas fotos con el modelo actual
python autoetiquetar.py
```

Para fuentes de pantalla, obtén la región con `python capturar_boton.py` y escribe `"fuente": "pantalla:x,y,w,h"` en el JSON.

## Configuración (`config_frentes.json`)

Parámetros principales por cámara:

| Parámetro | Descripción |
|---|---|
| `fuente` | URL RTSP, archivo o `pantalla:x,y,w,h` |
| `linea`, `sentido_salida` | Línea virtual (coordenadas relativas) y sentido que cuenta |
| `fps_proceso` | Cuadros por segundo procesados (5 en CPU) |
| `tolvas`, `tolva_modo` | Zonas de tolva; asignación por `zona` o `excavadora` |
| `tolva_min_s`, `tolva_quieta` | Permanencia mínima y límite de velocidad para asignar tolva |
| `tol_*`, `cargada_perdida_s` | Conteo tolerante a pérdidas de detección |
| `puente_s`, `puente_dist`, `puente_exige_color` | Unión de IDs perdidos tras saltos |
| `reingreso_s` | Una volqueta que acaba de entrar no cuenta como salida |
| `confirmar_salida_s`, `confirmar_retroceso`, `confirmar_avance` | Confirmación posterior al cruce |
| `duplicado_s`, `duplicado_color_s` | Ventanas anti-duplicado |
| `foto_cada_s`, `foto_horas`, `foto_max_dia` | Captura automática de fotos para el dataset |

## Entrenamiento del modelo

1. Captura imágenes con `extraer_frames.py` o con `foto_cada_s` (guardan en `dataset/auto/<cam>/`).
2. Etiqueta en Roboflow (ayuda con `autoetiquetar.py`).
3. Entrena YOLOv8n en Google Colab y exporta `best.pt`.
4. Clases (el orden debe coincidir con el dataset exportado): `carga_material`, `excavadora`, `volqueta_amarilla`, `volqueta_blanca`, `volqueta_gris`, `volqueta_roja`.

Última corrida (170 imágenes de validación): mAP50 0.906, recall 0.855, precisión 0.879.

> El `data.yaml` del repo es un ejemplo antiguo de 3 clases. Usa el `data.yaml` que exporta Roboflow.

Conserva el modelo anterior (`best_anterior.pt`) y valida el nuevo con un turno completo y `revisar_viajes.py` antes de reemplazarlo.

## Limitaciones conocidas

- Cambios de ID y parpadeo de color blanco/amarilla pueden causar duplicados o falsos conteos (mitigados por los filtros, no eliminados).
- Los cortes o saltos de cámara por mala conexión afectan el conteo.
- Los viajes de atrás quedan *sin asignar* por diseño.
- La lectura por pantalla depende de que la ventana esté visible y sin moverse.
- En CPU el rendimiento limita el número de cámaras simultáneas.

## Seguridad y `.gitignore`

No subas credenciales, datos operativos ni modelos pesados. Sugerido:

```gitignore
venv/
__pycache__/
*.pt
*.db
operacion.db
capturas/
dataset/
pruebas/
botones/
*.xlsx
.env
# Si config_frentes.json contiene URLs RTSP con clave, ignóralo y sube un ejemplo:
# config_frentes.json
```

Sube un `config_frentes.example.json` con valores ficticios.

## Licencia

Define aquí la licencia del proyecto (por ejemplo MIT) o indica que es de uso interno.
