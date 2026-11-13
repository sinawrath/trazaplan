"""
TrazaApp · Levantamiento — servidor local (Flask).

    uv run app.py                          # http://127.0.0.1:5000 en este equipo
    uv run app.py --host 0.0.0.0 --https   # para abrirla desde el teléfono en la misma red

TrazaApp es una herramienta independiente: su único producto es el levantamiento.
    - sirve la página de dibujo (static/index.html)
    - lee croquis con Mistral OCR 3: la clave vive en .env y no pasa por el navegador
    - "Guardar levantamiento" escribe una carpeta por levantamiento (planta.exportar):

          <TRAZA_SALIDA>/<nombre>/
              levantamiento.json     el levantamiento (se vuelve a abrir aquí)
              resumen.json           índice de la salida: superficies, totales, avisos, archivos
              plantas/planta_*.png y .pdf
              croquis/croquis_*.jpg  fotos de croquis leídas con ese levantamiento abierto

TrazaApp no pertenece a ningún flujo en particular: cualquier programa puede consumir sus
levantamientos, leyendo la carpeta de salida o por la API de servicio (solo lectura):

    GET /api/v1                                        qué servicio es y qué versión de salida entrega
    GET /api/v1/levantamientos[?codigo=...]            levantamientos guardados (los más recientes primero)
    GET /api/v1/levantamientos/<nombre>                su resumen.json
    GET /api/v1/levantamientos/<nombre>/archivos/<ruta>   un archivo de la salida

"codigo" es un identificador opcional del trabajo que escribe quien usa TrazaApp (un número de
orden, un ICT, lo que sea); TrazaApp no lo interpreta. Nada se sube a ninguna parte, salvo la
foto del croquis que viaja a api.mistral.ai al leerla.
"""
import argparse
import hashlib
import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, abort, jsonify, request, send_from_directory

import planta

RAIZ = Path(__file__).resolve().parent
load_dotenv(RAIZ / ".env")
SALIDA = Path(os.getenv("TRAZA_SALIDA") or os.getenv("TRAZA_TRABAJOS") or RAIZ / "levantamientos").expanduser().resolve()
MAX_LISTA = 300

app = Flask(__name__, static_folder=str(RAIZ / "static"), static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 30 * 1024 * 1024      # fotos de hasta 30 MB
app.json.ensure_ascii = False
_dibujo = threading.Lock()                               # matplotlib no admite dos dibujos a la vez


def carpeta_de(nombre):
    """Carpeta de salida del levantamiento. El nombre solo admite letras, números, espacios, guiones y puntos."""
    nombre = (nombre or "").strip()
    limpio = re.sub(r"[^\w\-. ]", "", nombre, flags=re.UNICODE).strip(" .")[:80]
    if not limpio or limpio != nombre:
        abort(400, description="Nombre no válido: use letras, números, espacios y guiones.")
    return SALIDA / limpio


def archivo_levantamiento(carpeta):
    for candidato in (carpeta / planta.ARCHIVO_LEVANTAMIENTO, carpeta / "Docs" / planta.ARCHIVO_LEVANTAMIENTO):
        if candidato.is_file():                           # el segundo es la forma de una versión anterior
            return candidato
    return None


def tabla(df):
    return {"columnas": list(df.columns), "filas": json.loads(df.to_json(orient="values", force_ascii=False))}


def error(codigo, mensaje, **extra):
    return jsonify({"error": mensaje, **extra}), codigo


@app.errorhandler(400)
@app.errorhandler(404)
@app.errorhandler(413)
def _error_json(e):
    if request.path.startswith("/api/"):
        mensaje = "La foto supera los 30 MB." if e.code == 413 else e.description
        return error(e.code, mensaje)
    return e


@app.get("/")
def pagina():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/estado")
def estado():
    return jsonify({"clave_mistral": bool(os.getenv("MISTRAL_API_KEY")), "modelo": planta.MODELO_OCR,
                    "carpeta": str(SALIDA)})


# ------------------------------------------------------------------ levantamientos guardados
@app.get("/api/trabajos")
def listar():
    lista = []
    for carpeta in (SALIDA.iterdir() if SALIDA.is_dir() else []):
        archivo = archivo_levantamiento(carpeta) if carpeta.is_dir() else None
        if archivo is None:
            continue
        try:
            lev = json.loads(archivo.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        fecha = archivo.stat().st_mtime
        lista.append((fecha, {"id": carpeta.name, "nombre": carpeta.name, "codigo": str(lev.get("codigo") or lev.get("ict") or ""),
                              "direccion": lev.get("direccion", ""), "plantas": len(lev.get("plantas", [])),
                              "modificado": datetime.fromtimestamp(fecha).strftime("%d-%m-%Y %H:%M")}))
    lista.sort(key=lambda par: -par[0])
    return jsonify([item for _, item in lista[:MAX_LISTA]])


@app.get("/api/trabajo")
def abrir():
    archivo = archivo_levantamiento(carpeta_de(request.args.get("t")))
    if archivo is None:
        abort(404, description="No existe ese levantamiento.")
    return jsonify({"levantamiento": json.loads(archivo.read_text(encoding="utf-8"))})


@app.post("/api/trabajo")
def guardar():
    """Escribe la salida del levantamiento: levantamiento.json, plantas a escala y resumen.json."""
    carpeta = carpeta_de(request.args.get("t"))
    dato = request.get_json(silent=True)
    if not isinstance(dato, dict) or not isinstance(dato.get("plantas"), list):
        abort(400, description="El cuerpo no es un levantamiento.")
    try:
        planta.normalizar(dato)
    except Exception as e:
        abort(400, description=f"El levantamiento no se puede interpretar: {e}")

    salida = {"carpeta": str(carpeta), "archivos": [planta.ARCHIVO_LEVANTAMIENTO], "revisar": None,
              "superficies": None, "resumen": None, "error_plantas": None}
    try:
        with _dibujo:
            r = planta.exportar(dato, carpeta)
        salida["archivos"] += [planta.ARCHIVO_RESUMEN] + [f"plantas/{a.name}" for a in r["archivos"]]
        salida["revisar"] = tabla(r["revisar"])
        salida["superficies"] = tabla(r["superficies"].drop(columns="Superficie").rename(columns={"Texto": "Superficie"}))
        res = r["resumen"].copy()
        for col, unidad in (("Sup. recintos", " m²"), ("Sup. construida", " m²"), ("Perímetro", " m")):
            res[col] = [planta._m(v) + unidad for v in res[col]]
        salida["resumen"] = tabla(res)
    except Exception as e:                                # si falla el dibujo, el JSON ya quedó guardado
        if not (carpeta / planta.ARCHIVO_LEVANTAMIENTO).is_file():
            return error(500, f"No se pudo guardar el levantamiento: {e}")
        salida["error_plantas"] = str(e)
    return jsonify(salida)


@app.get("/archivo")
def archivo_de_salida():
    """Un archivo de la salida (por ejemplo plantas/planta_Casa_1er_piso.pdf) para verlo en el navegador."""
    return send_from_directory(carpeta_de(request.args.get("t")), request.args.get("ruta", ""))


# ------------------------------------------------------------------ API de servicio (solo lectura)
def _resumen_de(carpeta):
    """resumen.json de una salida completa; None si la carpeta no lo es."""
    try:
        dato = json.loads((carpeta / planta.ARCHIVO_RESUMEN).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return dato if isinstance(dato, dict) and dato.get("formato") == planta.FORMATO_SALIDA else None


@app.get("/api/v1")
def servicio():
    return jsonify({"servicio": "trazaapp", "formato": planta.FORMATO_SALIDA, "version": planta.VERSION_SALIDA})


@app.get("/api/v1/levantamientos")
def v1_listar():
    codigo = request.args.get("codigo")
    lista = []
    for carpeta in (SALIDA.iterdir() if SALIDA.is_dir() else []):
        r = _resumen_de(carpeta) if carpeta.is_dir() else None
        if r is None:
            continue
        propio = str(r.get("codigo") or r.get("ict") or "")
        if codigo is not None and propio != codigo.strip():
            continue
        lista.append({"nombre": carpeta.name, "codigo": propio, "direccion": r.get("direccion", ""),
                      "generado": r.get("generado", ""), "version": r.get("version"),
                      "plantas": len(r.get("plantas", [])), "avisos": len(r.get("avisos", []))})
    lista.sort(key=lambda item: item["generado"], reverse=True)
    return jsonify(lista[:MAX_LISTA])


@app.get("/api/v1/levantamientos/<nombre>")
def v1_resumen(nombre):
    r = _resumen_de(carpeta_de(nombre))
    if r is None:
        abort(404, description="No existe ese levantamiento o todavía no se ha guardado completo.")
    return jsonify(dict(r, nombre=nombre))


@app.get("/api/v1/levantamientos/<nombre>/archivos/<path:ruta>")
def v1_archivo(nombre, ruta):
    carpeta = carpeta_de(nombre)
    if _resumen_de(carpeta) is None:
        abort(404, description="No existe ese levantamiento.")
    return send_from_directory(carpeta, ruta)


# ------------------------------------------------------------------ lectura de croquis con Mistral OCR 3
@app.post("/api/croquis")
def leer_croquis():
    foto = request.files.get("foto")
    if foto is None:
        abort(400, description="Falta la foto del croquis.")
    datos = foto.read()
    tipo = foto.mimetype if foto.mimetype in ("image/jpeg", "image/png") else "image/jpeg"
    nombre = Path(foto.filename or "croquis.jpg").name

    trabajo = (request.form.get("trabajo") or "").strip()
    if trabajo:                                           # la foto queda junto al levantamiento
        destino = carpeta_de(trabajo) / "croquis"
        destino.mkdir(parents=True, exist_ok=True)
        huella = hashlib.sha1(datos).hexdigest()[:10]      # la misma foto leída dos veces no se duplica
        nombre = f"croquis_{huella}{'.png' if tipo == 'image/png' else '.jpg'}"
        (destino / nombre).write_bytes(datos)

    try:
        lev = planta.leer_croquis_imagen(datos, tipo, nombre)
    except ValueError as e:                               # falta MISTRAL_API_KEY
        return error(400, str(e), falta_clave=True)
    except planta.ErrorLectura as e:
        return error(502, str(e).split("\n")[0], http=e.http, texto=e.texto)
    return jsonify({"levantamiento": lev})


def main():
    p = argparse.ArgumentParser(description="TrazaApp · Levantamiento (servidor local)")
    p.add_argument("--host", default="127.0.0.1", help="0.0.0.0 para abrirla desde otros equipos de la red")
    p.add_argument("--port", type=int, default=5000)
    p.add_argument("--https", action="store_true",
                   help="certificado autofirmado: necesario para usar Bluetooth desde otro equipo")
    p.add_argument("--debug", action="store_true")
    a = p.parse_args()
    SALIDA.mkdir(parents=True, exist_ok=True)
    print(f"Levantamientos en: {SALIDA}")
    print("Clave de Mistral:", "configurada" if os.getenv("MISTRAL_API_KEY") else "FALTA (agregue MISTRAL_API_KEY al .env)")
    app.run(host=a.host, port=a.port, debug=a.debug, ssl_context="adhoc" if a.https else None)


if __name__ == "__main__":
    main()
