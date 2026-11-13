# TrazaApp · Levantamiento (servicio local)

Servicio independiente para levantar edificaciones: dibujar recintos con medidas del
distanciómetro, leer croquis hechos a mano con Mistral OCR 3, cuadrar recintos y sacar las
plantas a escala. Su único producto es el levantamiento y no pertenece a ningún flujo en
particular: cualquier programa puede consumirlo, por carpeta o por su API.
Todo corre y se guarda en este equipo.

## Puesta en marcha

Requiere [uv](https://docs.astral.sh/uv/). No hace falta instalar Python ni crear el entorno a mano.

```bash
cd trazaapp
cp .env.example .env        # en Windows: copy .env.example .env
# edite .env y pegue su clave: MISTRAL_API_KEY=...
uv run app.py
```

Abra <http://127.0.0.1:5000>. La primera vez, `uv` descarga las dependencias (un minuto aprox.).

Sin clave de Mistral todo funciona salvo "Leer croquis".

## Inicio y herramientas de dibujo

Al abrir la app aparece el menú inicial: **Nuevo levantamiento**, **Abrir uno existente** y, si quedó
un borrador en el navegador, **Continuar donde quedé**. El botón Inicio vuelve a ese menú.

La barra de herramientas está arriba del plano:

| Herramienta | Cómo se usa |
|---|---|
| Seleccionar | Elegir y mover recintos, desplazar la vista |
| Línea | Arrastrar para dibujar cada lado; el siguiente parte donde terminó el anterior. Al volver al punto inicial el recinto se cierra |
| Rectángulo | Arrastrar de una esquina a la opuesta (un toque deja uno de 3 × 3 m) |
| Polígono | Un toque por vértice. Se cierra tocando el primer punto, con doble clic, Enter o "Cerrar polígono" |
| Trazo libre | Trazar el contorno a mano alzada |
| Chaflán | Tocar una esquina e indicar el radio: la redondea con un arco de circunferencia tangente a sus dos lados |
| Ortogonal | Activo: Línea y Polígono dibujan solo lados horizontales y verticales. Desactivado: admiten lados oblicuos |

Los puntos se ajustan a 5 cm y se pegan a los bordes de los recintos vecinos. Mientras se dibuja,
"Quitar último" (o Retroceso) borra el último punto y Esc cancela. El largo dibujado es solo
aproximado: queda marcado como estimado hasta ingresar la medida real, a mano o con el DISTO.

## Muros, lados oblicuos y arcos

- **Muro = 0** (el valor por defecto): solo se dibujan los contornos y se calculan las áreas.
  Se cambia por planta en el campo "Muro (m)"; con un espesor, los recintos se separan por el
  muro y la superficie construida lo incluye.
- **Lado oblicuo**: tiene un largo, que se mide, y un ángulo, que sale del dibujo y se puede
  corregir en la ficha del recinto (0° = derecha, 90° = abajo, 180° = izquierda, 270° = arriba).
  Los lados rectos sin medida se siguen deduciendo por cierre; los oblicuos no.
- **Arco (chaflán)**: los lados se siguen midiendo hasta la esquina, como si no estuviera
  redondeada. La superficie y el perímetro del recinto descuentan el arco de forma exacta.
- En plantas con oblicuos o arcos y muro = 0, la superficie del contorno y el perímetro exterior
  son exactos. Con espesor de muro, la superficie construida de esas plantas es aproximada
  (error menor al 0,5 %) y el perímetro se mide sin muros; la app lo avisa.
- "Cuadrar" y la lectura de croquis trabajan solo con lados rectos.

## Lo que entrega TrazaApp

"Guardar → Guardar levantamiento" crea una carpeta por levantamiento:

```
levantamientos/
  127819 El Romance 640/
    levantamiento.json        el levantamiento (lo que se vuelve a abrir)
    resumen.json              índice de la salida: código, dirección, superficies por recinto,
                              totales por planta, avisos y lista de archivos
    plantas/planta_*.pdf      plantas a escala en A4 (1:50, 1:75, 1:100…)
    plantas/planta_*.png
    croquis/croquis_*.jpg     fotos de croquis leídas con ese levantamiento abierto
```

`resumen.json` es JSON simple y trae `"formato": "trazaapp-levantamiento"` y `"version"` (hoy 2),
de modo que otro programa puede leer superficies y plantas sin importar código de TrazaApp.

**Código del trabajo.** Es un identificador opcional y libre que escribe quien usa TrazaApp
(en "Nuevo levantamiento" o en "Datos"): un número de orden, un ICT, lo que use cada flujo.
TrazaApp no lo interpreta; solo lo guarda en `"codigo"` para que el consumidor encuentre su
levantamiento. Puede quedar vacío. Los levantamientos antiguos que traían `"ict"` se siguen
abriendo y su valor pasa a `"codigo"`.

Para usar otra ubicación, defina `TRAZA_SALIDA=/ruta/a/levantamientos` en `.env`.
Lo único que sale del equipo es la foto del croquis, que viaja a `api.mistral.ai` al leerla.

## API de servicio (solo lectura)

Para consumidores que no comparten disco con TrazaApp:

| Petición | Respuesta |
|---|---|
| `GET /api/v1` | `{"servicio": "trazaapp", "formato": "trazaapp-levantamiento", "version": 2}` |
| `GET /api/v1/levantamientos` | lista, los más recientes primero: `nombre`, `codigo`, `direccion`, `generado`, `plantas`, `avisos` |
| `GET /api/v1/levantamientos?codigo=127819` | solo los de ese código |
| `GET /api/v1/levantamientos/<nombre>` | su `resumen.json` |
| `GET /api/v1/levantamientos/<nombre>/archivos/<ruta>` | un archivo de la salida, p. ej. `plantas/planta_Casa_1er_piso.pdf` |

Solo aparecen los levantamientos guardados completos (con `resumen.json`). La API no pide clave:
si abre el servicio a la red con `--host 0.0.0.0`, cualquiera en esa red puede leerlos.

Un consumidor de ejemplo es `flujo_tasacion/traza.py`, que está fuera de esta carpeta a propósito.

## Distanciómetro Leica DISTO (Bluetooth)

- En este mismo equipo, con Chrome o Edge: funciona en `http://127.0.0.1:5000`.
- Desde el teléfono (Android con Chrome), en la misma red wifi:

  ```bash
  uv run app.py --host 0.0.0.0 --https
  ```

  y abra `https://<IP-del-computador>:5000`. El navegador avisará que el certificado es
  autofirmado; hay que aceptarlo. El Bluetooth de las páginas web solo funciona con HTTPS
  (o en 127.0.0.1), por eso el `--https`.
- iPhone: Safari no ofrece Bluetooth a las páginas. Alternativas: navegador Bluefy.

## Pruebas

```bash
uv run pytest
```

Simulan a Mistral; no gastan clave ni necesitan red.

## Archivos

| Archivo | Para qué |
|---|---|
| `app.py` | Servidor Flask: página, levantamientos guardados, API de servicio, lectura de croquis |
| `planta.py` | Geometría, revisión, superficies, dibujo a escala, `exportar(lev, carpeta)` y llamada a Mistral OCR 3 |
| `static/index.html` | La página (dibujo, chaflán, cuadrar, DISTO) |
| `ejemplos/` | Dos levantamientos de muestra |
| `tests/` | Pruebas del servidor |

## Pendiente de comprobar con equipos reales

- La llamada a Mistral se armó según su documentación pública, pero no se ha probado contra
  el servicio real. Si la primera lectura falla, el mensaje de error que muestra la página
  indica qué ajustar en `planta.leer_croquis_imagen`.
- La conexión con el DISTO D110 se probó con un equipo simulado, no con uno físico.
