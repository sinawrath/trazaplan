"""
Planta de arquitectura a partir del levantamiento de terreno.

El levantamiento es un archivo JSON (levantamiento.json). Lo genera la página
"Levantamiento TrazaApp" por
cualquiera de los dos caminos:
    - leyendo la foto de un croquis hecho a mano, o
    - dibujando los recintos en el teléfono con las medidas del distanciómetro.

Este módulo toma ese archivo y entrega:
    revisar(lev)      -> tabla de avisos: lados que no cierran, cifras dudosas,
                         recintos superpuestos, desajustes entre recintos
    superficies(lev)  -> tabla con la superficie de cada recinto
    resumen(lev)      -> tabla con los totales por planta
    dibujar(lev, carpeta) -> planta a escala (PNG y PDF) de cada edificación/nivel
    exportar(lev, carpeta) -> la salida completa: levantamiento.json, plantas/ y resumen.json
    leer_croquis(foto, destino) -> lee la foto de un croquis con Mistral OCR 3 y entrega el levantamiento

Uso directo (la app Flask hace esto mismo al guardar):
    import planta
    lev = planta.cargar("levantamiento.json")
    planta.revisar(lev); planta.superficies(lev); planta.resumen(lev)
    planta.exportar(lev, "salida/mi_levantamiento")   # levantamiento.json + plantas/ + resumen.json

TrazaApp solo entrega el levantamiento. El flujo de tasación (carpetas del trabajo, informe)
vive aparte y lee la carpeta que escribe exportar(); ver la documentación de exportar().

Modelo de datos (metros; x hacia la derecha, y hacia abajo, como en el papel):
    {
      "direccion": "...", "codigo": "...", "notas": [...],   # codigo: identificador del trabajo, opcional
      "plantas": [
        {"edificacion": "Casa 2", "nivel": "1er piso", "estado": "Regularizado",
         "espesor_muro": 0.15, "notas": [...],
         "recintos": [
           {"nombre": "Cocina", "origen": [1.36, 0],
            "lados": [{"dir": "der", "largo": 2.88},     # se recorren en orden
                      {"dir": "aba", "largo": 1.87},
                      {"dir": "izq", "largo": null},     # null = se deduce por cierre
                      {"dir": "arr", "largo": null}],
            "vanos": [{"lado": 0, "tipo": "puerta", "ancho": 0.8, "pos": 0.8}]}
         ]}
      ]
    }
Un rectángulo también se puede escribir como {"nombre", "origen", "ancho", "fondo"}.

Lados oblicuos y arcos:
    {"dir": "obl", "ang": 35, "largo": 2.40}   lado oblicuo: "ang" en grados, medido en el sentido
                                                del reloj desde "der" (0 = der, 90 = aba, 180 = izq,
                                                270 = arr). El ángulo sale del dibujo; el largo se mide.
    {"dir": "der", "largo": 4.0, "radio": 0.5} "radio" redondea la esquina donde TERMINA ese lado con
                                                un arco de circunferencia tangente a los dos lados
                                                (chaflán curvo). Los largos se siguen midiendo hasta la
                                                esquina, como si no estuviera redondeada.
Las superficies y perímetros de estos recintos son exactos. En plantas que los tienen, con
espesor_muro = 0 la superficie del contorno y el perímetro exterior también lo son; con
espesor_muro > 0 la superficie construida es aproximada (ver analizar_planta).

espesor_muro (por planta; si falta, vale el del levantamiento o 0):
    0    -> las cotas se usan tal como vienen (a ejes o exteriores); los muros se
            dibujan como línea y la superficie es la del contorno.
    > 0  -> las medidas son interiores (distanciómetro); los recintos van separados
            por el muro y la superficie construida incluye los muros.

Requiere: pip install matplotlib pandas
"""
import copy
import json
import math
import re
from pathlib import Path

import pandas as pd

DIRECCIONES = {"der": (1, 0), "aba": (0, 1), "izq": (-1, 0), "arr": (0, -1)}
NOMBRE_DIR = {"der": "derecha", "aba": "abajo", "izq": "izquierda", "arr": "arriba"}
TOLERANCIA_CIERRE = 0.05     # m: hasta aquí el error de cierre se reparte sin avisar como error
DESAJUSTE_MAX = 0.30         # m: diferencias menores entre recintos se avisan como desajuste
ANCHO_VANO = {"puerta": 0.80, "ventana": 1.20, "paso": 0.90}
COTA_MINIMA = DESAJUSTE_MAX  # m: tramos más cortos no se acotan (son desajustes o muros, no medidas)


# ---------------------------------------------------------------------------
# Formatos chilenos
# ---------------------------------------------------------------------------
def _m(n, dec=2):
    """4.32 -> '4,32'"""
    return f"{n:.{dec}f}".replace(".", ",")


def _r(n):
    return round(float(n), 4)


# ---------------------------------------------------------------------------
# Lectura y escritura
# ---------------------------------------------------------------------------
def cargar(ruta):
    """Lee levantamiento.json y lo devuelve normalizado."""
    with open(ruta, encoding="utf-8") as f:
        return normalizar(json.load(f))


def guardar(lev, ruta):
    ruta = Path(ruta)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(lev, f, ensure_ascii=False, indent=2)
    print(f"Guardado: {ruta}")
    return ruta


def normalizar(lev):
    """
    Devuelve una copia con los campos opcionales completados y los rectángulos
    {"ancho", "fondo"} convertidos a lados. No modifica el original.
    """
    lev = copy.deepcopy(lev)
    lev.setdefault("version", 1)
    lev.setdefault("direccion", "")
    # código del trabajo: opcional y de quien use TrazaApp; "ict" es su nombre antiguo y se sigue leyendo
    lev["codigo"] = str(lev.get("codigo") or lev.pop("ict", "") or "").strip()
    lev.pop("ict", None)
    lev.setdefault("notas", [])
    lev["espesor_muro"] = float(lev.get("espesor_muro") or 0)
    for planta in lev.setdefault("plantas", []):
        planta.setdefault("edificacion", "")
        planta.setdefault("nivel", "")
        planta.setdefault("estado", "")
        planta.setdefault("notas", [])
        for rec in planta.setdefault("recintos", []):
            rec.setdefault("nombre", "Recinto")
            rec["origen"] = [float(v) for v in (rec.get("origen") or [0, 0])]
            if "lados" not in rec:
                if rec.get("ancho") is None or rec.get("fondo") is None:
                    raise ValueError(f"El recinto '{rec['nombre']}' no tiene lados ni ancho/fondo")
                rec["lados"] = [{"dir": "der", "largo": rec.pop("ancho")},
                                {"dir": "aba", "largo": rec.pop("fondo")},
                                {"dir": "izq", "largo": None},
                                {"dir": "arr", "largo": None}]
            for lado in rec["lados"]:
                if lado.get("dir") == "obl":
                    if lado.get("ang") in (None, ""):
                        raise ValueError(f"Recinto '{rec['nombre']}': el lado oblicuo no indica su ángulo ('ang')")
                    lado["ang"] = float(lado["ang"]) % 360
                    recto = {0: "der", 90: "aba", 180: "izq", 270: "arr"}.get(round(lado["ang"], 6))
                    if recto:                              # un oblicuo a 0, 90, 180 o 270° es un lado recto
                        lado["dir"] = recto
                        del lado["ang"]
                elif lado.get("dir") not in DIRECCIONES:
                    raise ValueError(f"Recinto '{rec['nombre']}': dirección desconocida {lado.get('dir')!r} "
                                     f"(use {', '.join(DIRECCIONES)} u 'obl' con 'ang')")
                largo = lado.get("largo")
                lado["largo"] = None if largo in (None, "") else float(largo)
                radio = lado.get("radio")
                if radio in (None, "") or float(radio) <= 0:
                    lado.pop("radio", None)
                else:
                    lado["radio"] = float(radio)
            rec.setdefault("vanos", [])
    return lev


def espesor_de(lev, planta):
    """Espesor de muro de la planta; si no lo indica, el general del levantamiento."""
    valor = planta.get("espesor_muro")
    return float(lev.get("espesor_muro") or 0) if valor is None else float(valor)


def nombre_planta(planta):
    return " · ".join(t for t in (planta.get("edificacion"), planta.get("nivel")) if t) or "Planta"


# ---------------------------------------------------------------------------
# Geometría de un recinto
# ---------------------------------------------------------------------------
def resolver_recinto(rec):
    """
    Recorre los lados del recinto y devuelve:
        vertices -> [(x, y), ...] ya cerrado y ajustado
        lados    -> [{'dir', 'largo', 'estado', 'nota'}]; estado es
                    'medida' (tomada en terreno), 'deducida' (única incógnita
                    de su eje, sale del cierre) o 'estimada' (sin medir: se usa
                    el largo del trazo, campo 'croquis')
        cierre   -> (error horizontal, error vertical) en metros, cuando todos
                    los lados del eje están medidos; 0 si hubo que deducir
        area     -> superficie en m2 (descuenta o suma las esquinas redondeadas)
        avisos   -> lista de textos
        contorno -> el borde real: igual a vertices, con los arcos de las esquinas
                    redondeadas convertidos en tramos cortos
        arcos    -> [{'vertice', 'ini', 'fin', 'centro', 'radio', 'phi', 'sentido'}]
        perimetro-> perímetro del contorno
        libre    -> True si tiene lados oblicuos o arcos
    Los lados oblicuos entran con su ángulo y su largo (medido, o el del trazo si
    falta); los lados rectos de cada eje absorben el cierre como siempre.
    Regla de cierre: la suma de lados hacia la derecha debe igualar la suma
    hacia la izquierda, y lo mismo entre abajo y arriba.
    """
    lados = [{"dir": l["dir"], "largo": l["largo"], "estado": "medida",
              "nota": l.get("nota", ""), "croquis": l.get("croquis"),
              "u": _unitario(l), "radio": float(l.get("radio") or 0)} for l in rec["lados"]]
    for l, original in zip(lados, rec["lados"]):
        if l["dir"] == "obl":
            l["ang"] = float(original["ang"])
    avisos, cierre = [], [0.0, 0.0]

    oblicuos = [l for l in lados if l["dir"] == "obl"]
    sin_medir = [l for l in oblicuos if l["largo"] is None]
    for l in sin_medir:                                  # el oblicuo sin medida usa el largo del trazo
        l["largo"], l["estado"] = float(l.get("croquis") or 1), "estimada"

    for eje, (pos, neg) in enumerate((("der", "izq"), ("aba", "arr"))):
        nombre_eje = "horizontal" if eje == 0 else "vertical"
        del_eje = [l for l in lados if l["dir"] in (pos, neg)]
        signo = lambda l: 1 if l["dir"] == pos else -1
        medidos = [l for l in del_eje if l["largo"] is not None]
        faltan = [l for l in del_eje if l["largo"] is None]
        suma = sum(signo(l) * l["largo"] for l in medidos) + sum(l["largo"] * l["u"][eje] for l in oblicuos)

        if not del_eje:
            if not oblicuos:
                avisos.append(f"No tiene lados en sentido {nombre_eje}")
            else:                                        # solo oblicuos en este eje: nada absorbe el cierre
                cierre[eje] = suma
                if abs(suma) > TOLERANCIA_CIERRE:
                    avisos.append(f"No cierra en {nombre_eje}: sobran {_m(abs(suma))} m hacia "
                                  f"{NOMBRE_DIR[pos if suma > 0 else neg]}. Revise las medidas o los ángulos")
        elif not faltan:
            cierre[eje] = suma
            total = sum(l["largo"] for l in medidos)
            if abs(suma) > 1e-9 and total > 0:
                for l in medidos:                       # reparte el error en proporción al largo
                    l["largo"] -= signo(l) * suma * l["largo"] / total
            if abs(suma) > TOLERANCIA_CIERRE:
                avisos.append(f"No cierra en {nombre_eje}: sobran {_m(abs(suma))} m hacia "
                              f"{NOMBRE_DIR[pos if suma > 0 else neg]}. Revise las medidas")
        elif len(faltan) == 1:
            l = faltan[0]
            l["largo"], l["estado"] = -suma * signo(l), "deducida"
            if l["largo"] <= 1e-6:
                avisos.append(f"No cierra en {nombre_eje}: el lado sin medir hacia {NOMBRE_DIR[l['dir']]} "
                              f"quedaría de {_m(l['largo'])} m. Revise las medidas")
                l["largo"] = abs(l["largo"]) or 0.01
        else:
            estimados = [l.get("croquis") for l in faltan]
            if any(not c or c <= 0 for c in estimados):
                raise ValueError(f"Recinto '{rec['nombre']}': faltan {len(faltan)} medidas en sentido "
                                 f"{nombre_eje} y no hay trazo del que estimarlas")
            resto = suma + sum(signo(l) * l["croquis"] for l in faltan)
            total = sum(estimados)
            for l in faltan:
                l["largo"] = max(0.01, l["croquis"] - signo(l) * resto * l["croquis"] / total)
                l["estado"] = "estimada"
            avisos.append(f"Faltan {len(faltan)} medidas en sentido {nombre_eje}: "
                          f"se dibujan con el largo aproximado del trazo")

    if sin_medir:
        avisos.append(f"Faltan medidas en {len(sin_medir)} "
                      f"{'lado oblicuo: se dibuja' if len(sin_medir) == 1 else 'lados oblicuos: se dibujan'} "
                      f"con el largo aproximado del trazo")

    x, y = rec["origen"]
    vertices = []
    for l in lados:
        vertices.append((_r(x), _r(y)))
        x, y = x + l["u"][0] * l["largo"], y + l["u"][1] * l["largo"]

    for i, l in enumerate(lados):
        if l["nota"]:
            avisos.append(f"Lado {i + 1} ({_nombre_lado(l)}, {_m(l['largo'])} m): {l['nota']}")
        l.pop("croquis", None)

    borde = _contorno(vertices, [l["radio"] for l in lados])
    avisos += borde["avisos"]
    return {"nombre": rec["nombre"], "tipo": rec.get("tipo", ""), "vertices": vertices, "lados": lados,
            "cierre": tuple(cierre), "area": max(0.0, abs(_area_con_signo(vertices)) - borde["area"]),
            "avisos": avisos, "vanos": rec.get("vanos", []),
            "contorno": borde["contorno"], "arcos": borde["arcos"], "perimetro": borde["perimetro"],
            "libre": bool(oblicuos or borde["arcos"])}


def _unitario(lado):
    """Vector unitario del lado: el de su dirección o, si es oblicuo, el de su ángulo."""
    if lado["dir"] == "obl":
        a = math.radians(float(lado["ang"]))
        return (math.cos(a), math.sin(a))
    return tuple(float(c) for c in DIRECCIONES[lado["dir"]])


def _nombre_lado(lado):
    return f"oblicuo a {lado['ang']:g}°" if lado["dir"] == "obl" else NOMBRE_DIR[lado["dir"]]


PASO_ARCO = math.pi / 24          # los arcos se dibujan y se comparan en tramos de 7,5°


def _contorno(vertices, radios):
    """
    Borde real del recinto. radios[i] redondea la esquina donde termina el lado i
    (el vértice i + 1) con un arco tangente a los dos lados que se encuentran ahí.
    Devuelve contorno, arcos, 'area' (lo que hay que restar a la superficie del
    polígono de vértices), perimetro y avisos.
    """
    n = len(vertices)
    giro = 1 if _area_con_signo(vertices) > 0 else -1
    largos = [math.hypot(vertices[(i + 1) % n][0] - vertices[i][0], vertices[(i + 1) % n][1] - vertices[i][1])
              for i in range(n)]
    contorno, arcos, avisos, resta, perimetro = [], [], [], 0.0, sum(largos)
    for k in range(n):
        px, py = vertices[k]
        radio = radios[k - 1]
        la, lb = largos[k - 1], largos[k]
        if not radio or la < 1e-9 or lb < 1e-9:
            contorno.append((px, py))
            continue
        ax, ay = vertices[k - 1]
        bx, by = vertices[(k + 1) % n]
        d1 = ((px - ax) / la, (py - ay) / la)
        d2 = ((bx - px) / lb, (by - py) / lb)
        cruz = d1[0] * d2[1] - d1[1] * d2[0]
        phi = math.atan2(abs(cruz), d1[0] * d2[0] + d1[1] * d2[1])      # cuánto gira el contorno en la esquina
        if phi < 1e-3 or phi > math.pi - 1e-3:
            contorno.append((px, py))
            avisos.append(f"Lado {(k - 1) % n + 1}: no hay esquina que redondear al final de este lado")
            continue
        t = radio * math.tan(phi / 2)                                   # distancia de la esquina a cada tangencia
        if t > min(la, lb) / 2 + 1e-9:
            t = min(la, lb) / 2
            radio = t / math.tan(phi / 2)
            avisos.append(f"Lado {(k - 1) % n + 1}: el radio del arco se redujo a {_m(radio)} m para que quepa")
        s_ = 1 if cruz > 0 else -1
        ini = (px - d1[0] * t, py - d1[1] * t)
        fin = (px + d2[0] * t, py + d2[1] * t)
        centro = (ini[0] - s_ * radio * d1[1], ini[1] + s_ * radio * d1[0])
        a0 = math.atan2(ini[1] - centro[1], ini[0] - centro[0])
        pasos = max(2, math.ceil(phi / PASO_ARCO))
        for j in range(pasos + 1):
            a = a0 + s_ * phi * j / pasos
            contorno.append((_r(centro[0] + radio * math.cos(a)), _r(centro[1] + radio * math.sin(a))))
        resta += giro * s_ * radio * radio * (math.tan(phi / 2) - phi / 2)
        perimetro -= 2 * t - radio * phi
        arcos.append({"vertice": k, "ini": ini, "fin": fin, "centro": centro, "radio": radio,
                      "phi": phi, "sentido": s_})
    return {"contorno": contorno, "arcos": arcos, "area": resta, "perimetro": perimetro, "avisos": avisos}


def _area_con_signo(v):
    return sum(v[i][0] * v[(i + 1) % len(v)][1] - v[(i + 1) % len(v)][0] * v[i][1]
               for i in range(len(v))) / 2


def _dentro(px, py, v):
    """Punto dentro del polígono (regla par-impar)."""
    dentro = False
    for i in range(len(v)):
        (x1, y1), (x2, y2) = v[i], v[(i + 1) % len(v)]
        if (y1 > py) != (y2 > py) and px < x1 + (py - y1) * (x2 - x1) / (y2 - y1):
            dentro = not dentro
    return dentro


def _expandir(v, e):
    """Desplaza hacia afuera, en `e` metros, los lados de un polígono (las esquinas quedan a inglete)."""
    if not e:
        return list(v)
    giro = 1 if _area_con_signo(v) > 0 else -1          # sentido del recorrido
    n = len(v)

    def normal(i):                                      # normal exterior del lado i -> i+1
        dx, dy = v[(i + 1) % n][0] - v[i][0], v[(i + 1) % n][1] - v[i][1]
        largo = math.hypot(dx, dy) or 1
        return giro * dy / largo, -giro * dx / largo

    salida = []
    for i in range(n):
        (ax, ay), (bx, by) = normal(i - 1), normal(i)
        k = max(0.2, 1 + ax * bx + ay * by)             # 1 en las esquinas rectas; limita las puntas muy agudas
        salida.append((_r(v[i][0] + e * (ax + bx) / k), _r(v[i][1] + e * (ay + by) / k)))
    return salida


SUBDIVISIONES = 48               # líneas extra de la malla cuando hay lados oblicuos


def _malla(poligonos, fino=0):
    """
    Divide el plano con las coordenadas de todos los vértices y anota, para
    cada celda, qué polígonos la cubren. Con recintos ortogonales el resultado
    es exacto, y sirve para uniones, superposiciones y contornos. Con lados
    oblicuos se agregan `fino` líneas parejas por eje para seguir las diagonales.
    """
    xs = {x for v in poligonos for x, _ in v}
    ys = {y for v in poligonos for _, y in v}
    if fino:
        for coords in (xs, ys):
            a, b = min(coords), max(coords)
            coords.update(_r(a + (b - a) * k / fino) for k in range(1, fino))
    xs, ys = sorted(xs), sorted(ys)
    celdas = [[[k for k, v in enumerate(poligonos)
                if _dentro((xs[i] + xs[i + 1]) / 2, (ys[j] + ys[j + 1]) / 2, v)]
               for i in range(len(xs) - 1)] for j in range(len(ys) - 1)]
    return xs, ys, celdas


def _union(poligonos):
    """Superficie y perímetro exterior de la unión de los polígonos."""
    if not poligonos:
        return 0.0, 0.0
    xs, ys, celdas = _malla(poligonos)
    nx, ny = len(xs) - 1, len(ys) - 1
    llena = lambda i, j: 0 <= i < nx and 0 <= j < ny and bool(celdas[j][i])
    area = perimetro = 0.0
    for j in range(ny):
        for i in range(nx):
            if not celdas[j][i]:
                continue
            ancho, alto = xs[i + 1] - xs[i], ys[j + 1] - ys[j]
            area += ancho * alto
            perimetro += ancho * ((not llena(i, j - 1)) + (not llena(i, j + 1)))
            perimetro += alto * ((not llena(i - 1, j)) + (not llena(i + 1, j)))
    return area, perimetro


def _siluetas(poligonos, fino=0):
    """
    Cadenas de cotas vistas desde cada costado. Para 'arriba' recorre las
    columnas y toma el primer recinto que aparece mirando desde arriba; los
    tramos contiguos del mismo recinto y a la misma altura se unen.
    Devuelve {'arriba'|'abajo'|'izquierda'|'derecha': [(desde, hasta), ...]}.
    """
    xs, ys, celdas = _malla(poligonos, fino)
    nx, ny = len(xs) - 1, len(ys) - 1

    def cadena(n_franjas, n_fondo, celda, borde, limites):
        tramos, previo = [], None
        for a in range(n_franjas):
            visto = None
            for b in n_fondo:
                if celda(a, b):
                    visto = (celda(a, b)[0], None if fino else borde(b))   # con oblicuos, un tramo por recinto
                    break
            if visto is None:
                previo = None
                continue
            if previo == visto and tramos and abs(tramos[-1][1] - limites[a]) < 1e-9:
                tramos[-1][1] = limites[a + 1]
            else:
                tramos.append([limites[a], limites[a + 1]])
            previo = visto
        if fino:                                         # los extremos vuelven a la esquina real más cercana
            reales = sorted({p[0 if limites is xs else 1] for v in poligonos for p in v})
            paso = (reales[-1] - reales[0]) / fino + 1e-9
            for t in tramos:
                for k in (0, 1):
                    cerca = min(reales, key=lambda c: abs(c - t[k]))
                    if abs(cerca - t[k]) <= paso:
                        t[k] = cerca
            tramos = [t for t in tramos if t[1] - t[0] > 1e-9]
        return [tuple(t) for t in tramos]

    return {
        "arriba": cadena(nx, range(ny), lambda i, j: celdas[j][i], lambda j: ys[j], xs),
        "abajo": cadena(nx, range(ny - 1, -1, -1), lambda i, j: celdas[j][i], lambda j: ys[j + 1], xs),
        "izquierda": cadena(ny, range(nx), lambda j, i: celdas[j][i], lambda i: xs[i], ys),
        "derecha": cadena(ny, range(nx - 1, -1, -1), lambda j, i: celdas[j][i], lambda i: xs[i + 1], ys),
    }


def _mayor_rectangulo(v):
    """Mayor rectángulo libre dentro del polígono ortogonal: (x1, y1, x2, y2). Ahí va el rótulo."""
    xs, ys, celdas = _malla([v])
    mejor, mejor_area = None, -1
    for j1 in range(len(ys) - 1):
        for i1 in range(len(xs) - 1):
            for j2 in range(j1, len(ys) - 1):
                for i2 in range(i1, len(xs) - 1):
                    if all(celdas[j][i] for j in range(j1, j2 + 1) for i in range(i1, i2 + 1)):
                        area = (xs[i2 + 1] - xs[i1]) * (ys[j2 + 1] - ys[j1])
                        if area > mejor_area:
                            mejor, mejor_area = (xs[i1], ys[j1], xs[i2 + 1], ys[j2 + 1]), area
    return mejor


# ---------------------------------------------------------------------------
# Análisis de una planta
# ---------------------------------------------------------------------------
def analizar_planta(planta, espesor=0.0):
    """
    Resuelve todos los recintos de la planta y revisa cómo calzan entre sí.
    Devuelve un diccionario con:
        recintos        -> resultado de resolver_recinto para cada uno
        sup_recintos    -> suma de las superficies de los recintos
        sup_construida  -> superficie del contorno; con espesor > 0 incluye los muros
        perimetro       -> perímetro exterior del contorno
        avisos          -> [(recinto o '', texto)]
    Si algún recinto tiene lados oblicuos o arcos, la planta se analiza con _analizar_libre.
    """
    recintos = [resolver_recinto(r) for r in planta["recintos"]]
    avisos = [(r["nombre"], a) for r in recintos for a in r["avisos"]]
    if any(r["libre"] for r in recintos):
        return _analizar_libre(recintos, avisos, espesor)
    poligonos = [r["vertices"] for r in recintos]

    # Recintos superpuestos
    if poligonos:
        xs, ys, celdas = _malla(poligonos)
        traslapes = {}
        for j, fila in enumerate(celdas):
            for i, duenos in enumerate(fila):
                for a in range(len(duenos)):
                    for b in range(a + 1, len(duenos)):
                        par = (duenos[a], duenos[b])
                        traslapes[par] = traslapes.get(par, 0) + (xs[i + 1] - xs[i]) * (ys[j + 1] - ys[j])
        for (a, b), area in traslapes.items():
            if area > 0.005:
                avisos.append(("", f"{recintos[a]['nombre']} y {recintos[b]['nombre']} se superponen "
                                   f"en {_m(area)} m²"))

        avisos += _desajustes(recintos, espesor)

    sup_construida, perimetro = _union([_expandir(p, espesor) for p in poligonos])
    return {"recintos": recintos,
            "sup_recintos": sum(r["area"] for r in recintos),
            "sup_construida": sup_construida,
            "perimetro": perimetro,
            "avisos": avisos}


def _desajustes(recintos, espesor):
    """Coordenadas casi iguales entre recintos distintos: ¿muro o medida por revisar?"""
    avisos = []
    for eje, nombre_eje in ((0, "horizontal"), (1, "vertical")):
        coords = sorted({v[eje] for r in recintos for v in r["vertices"]})
        for c1, c2 in zip(coords, coords[1:]):
            dif = c2 - c1
            if 0.005 < dif <= DESAJUSTE_MAX and not (espesor and abs(dif - espesor) < 0.005):
                en1 = sorted({r["nombre"] for r in recintos if any(abs(v[eje] - c1) < 1e-6 for v in r["vertices"])})
                en2 = sorted({r["nombre"] for r in recintos if any(abs(v[eje] - c2) < 1e-6 for v in r["vertices"])})
                avisos.append(("", f"Desajuste de {_m(dif)} m en sentido {nombre_eje} entre "
                                   f"{', '.join(en1)} ({_m(c1)}) y {', '.join(en2)} ({_m(c2)}): "
                                   f"¿espesor de muro o medida por revisar?"))
    return avisos


# --- Plantas con lados oblicuos o arcos -------------------------------------
FRANJAS = 400                     # franjas horizontales con que se miden uniones y superposiciones


def _tramos(v, y):
    """Tramos [x1, x2] en que la horizontal de altura y queda dentro del polígono."""
    xs = []
    n = len(v)
    for i in range(n):
        (x1, y1), (x2, y2) = v[i], v[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xs.append(x1 + (y - y1) * (x2 - x1) / (y2 - y1))
    xs.sort()
    return [(xs[i], xs[i + 1]) for i in range(0, len(xs) - 1, 2)]


def _area_comun(a, b):
    """Superficie en que se superponen dos polígonos (aproximada, por franjas)."""
    y1 = max(min(p[1] for p in a), min(p[1] for p in b))
    y2 = min(max(p[1] for p in a), max(p[1] for p in b))
    x1 = max(min(p[0] for p in a), min(p[0] for p in b))
    x2 = min(max(p[0] for p in a), max(p[0] for p in b))
    if y2 - y1 < 0.01 or x2 - x1 < 0.01:
        return 0.0
    h, area = (y2 - y1) / FRANJAS, 0.0
    for k in range(FRANJAS):
        y = y1 + (k + 0.5) * h
        tb = _tramos(b, y)
        for a1, a2 in _tramos(a, y):
            for b1, b2 in tb:
                area += max(0.0, min(a2, b2) - max(a1, b1)) * h
    return area


def _area_union(poligonos):
    """Superficie cubierta por los polígonos en conjunto (aproximada, por franjas)."""
    y1 = min(p[1] for v in poligonos for p in v)
    y2 = max(p[1] for v in poligonos for p in v)
    if y2 - y1 < 1e-9:
        return 0.0
    h, area = (y2 - y1) / FRANJAS, 0.0
    for k in range(FRANJAS):
        y = y1 + (k + 0.5) * h
        fin = None
        for t1, t2 in sorted(t for v in poligonos for t in _tramos(v, y)):
            if fin is None or t1 > fin:
                area += (t2 - t1) * h
                fin = t2
            elif t2 > fin:
                area += (t2 - fin) * h
                fin = t2
    return area


def _borde_compartido(a, b, holgura):
    """Largo de borde que comparten dos contornos: tramos paralelos a no más de `holgura` uno del otro."""
    total = 0.0
    for i in range(len(a)):
        (ax, ay), (bx, by) = a[i], a[(i + 1) % len(a)]
        la = math.hypot(bx - ax, by - ay)
        if la < 1e-9:
            continue
        ux, uy = (bx - ax) / la, (by - ay) / la
        for j in range(len(b)):
            (cx, cy), (dx, dy) = b[j], b[(j + 1) % len(b)]
            lb = math.hypot(dx - cx, dy - cy)
            if lb < 1e-9 or abs(ux * (dy - cy) - uy * (dx - cx)) > 1e-6 * lb:
                continue                                  # no son paralelos
            if abs(ux * (cy - ay) - uy * (cx - ax)) > holgura:
                continue                                  # paralelos, pero separados
            t1 = (cx - ax) * ux + (cy - ay) * uy
            t2 = (dx - ax) * ux + (dy - ay) * uy
            total += max(0.0, min(la, max(t1, t2)) - max(0.0, min(t1, t2)))
    return total


def _analizar_libre(recintos, avisos, espesor):
    """
    Análisis de una planta con lados oblicuos o arcos.
        superficie de cada recinto y suma de recintos: exactas
        espesor = 0: superficie del contorno = suma de recintos menos superposiciones;
                     perímetro exterior = suma de perímetros menos dos veces el borde compartido
        espesor > 0: la superficie construida se mide por franjas (aproximada, error menor
                     al 0,5 %) y el perímetro es el de los contornos interiores, sin muros
    """
    contornos = [r["contorno"] for r in recintos]
    comun = 0.0
    for a in range(len(recintos)):
        for b in range(a + 1, len(recintos)):
            area = _area_comun(contornos[a], contornos[b])
            if area > 0.02:
                comun += area
                avisos.append(("", f"{recintos[a]['nombre']} y {recintos[b]['nombre']} se superponen "
                                   f"en aprox. {_m(area)} m²"))
    avisos += _desajustes([r for r in recintos if not r["libre"]], espesor)

    sup_recintos = sum(r["area"] for r in recintos)
    compartido = sum(_borde_compartido(contornos[a], contornos[b], espesor + 0.002)
                     for a in range(len(recintos)) for b in range(a + 1, len(recintos)))
    perimetro = sum(r["perimetro"] for r in recintos) - 2 * compartido
    if espesor:
        sup_construida = _area_union([_expandir(c, espesor) for c in contornos])
        avisos.append(("", "Planta con lados oblicuos o arcos y espesor de muro: la superficie construida es "
                           "aproximada y el perímetro se mide sin muros. Con muro = 0 ambos son exactos"))
    else:
        sup_construida = sup_recintos - comun
    return {"recintos": recintos, "sup_recintos": sup_recintos, "sup_construida": sup_construida,
            "perimetro": perimetro, "avisos": avisos}


# ---------------------------------------------------------------------------
# Lectura de un croquis con Mistral OCR 3
# ---------------------------------------------------------------------------
MODELO_OCR = "mistral-ocr-latest"
INSTRUCCIONES_LECTURA = """Eres el lector de croquis de TrazaApp. La imagen es la foto de un levantamiento hecho a mano por un tasador en Chile: plantas de edificaciones con cotas en metros (coma decimal: "4,32" es 4.32) y notas de la visita. La hoja puede venir girada; lee en la orientación en que el texto se entiende.

Devuelve SOLO un objeto JSON con esta forma:
{"direccion": "", "notas": ["..."], "plantas": [{"edificacion": "", "nivel": "", "estado": "", "notas": ["..."], "recintos": [{"nombre": "", "origen": [0, 0], "lados": [{"dir": "der", "largo": 4.32, "nota": ""}], "vanos": [{"lado": 0, "tipo": "puerta", "ancho": 0.8, "pos": 1.2, "nota": ""}]}]}]}

Reglas:
1. Una planta por cada dibujo separado (edificación o nivel). "edificacion" y "nivel" salen de los rótulos ("Casino", "Casa 2", "2do nivel"); "estado" de anotaciones como "Regularizado" o "En regularización".
2. Cada recinto es un polígono de lados horizontales y verticales. Recorre sus lados en el sentido del reloj partiendo del vértice superior izquierdo. "dir" es "der", "aba", "izq" o "arr". "origen" es ese vértice, en metros, con x hacia la derecha e y hacia abajo, medido desde la esquina superior izquierda de la planta. Los recintos que comparten muro deben quedar con coordenadas coincidentes.
3. "largo" es la cota escrita para ese lado, en metros. En las cadenas de cotas, asigna cada tramo al lado que mide.
4. Lado sin cota: si es el único lado sin medida de su sentido (horizontal o vertical) dentro del recinto, deja "largo": null y la aplicación lo deduce por cierre. Si se puede calcular con cotas vecinas, escribe el resultado y explica la operación en "nota" (por ejemplo "deducida: 6,85 − 3,49"). Si no hay forma de obtenerlo, deja "largo": null y agrega "croquis" con el largo aproximado según la proporción del dibujo.
5. Cifra dudosa: elige la lectura con la que las cadenas cierran y anótalo en "nota" ("cifra dudosa: 1,36 o 1,86").
6. No inventes medidas. Los elementos dibujados sin cotas (escaleras, closets, fosos) van descritos en "notas" de la planta, no como recintos.
7. Puertas y ventanas van en "vanos": "tipo" es "puerta", "ventana" o "paso" (abertura sin hoja); "lado" es el índice del lado (desde 0); "pos" es la distancia en metros desde el inicio de ese lado al centro del vano. Si no tienen cota, estima y pon "nota": "estimado del croquis".
8. Transcribe en "notas" del nivel superior el resto del texto útil de la hoja: servicios, superficies, valores, deslindes, pendientes. Si un dibujo no se puede ubicar o interpretar con seguridad, dilo en las notas de esa planta."""
ESQUEMA_LECTURA = {"type": "object", "required": ["plantas"], "properties": {"direccion": {"type": "string"}, "notas": {"type": "array", "items": {"type": "string"}}, "plantas": {"type": "array", "items": {"type": "object", "required": ["recintos"], "properties": {"edificacion": {"type": "string"}, "nivel": {"type": "string"}, "estado": {"type": "string"}, "notas": {"type": "array", "items": {"type": "string"}}, "recintos": {"type": "array", "items": {"type": "object", "required": ["nombre", "origen", "lados"], "properties": {"nombre": {"type": "string"}, "origen": {"type": "array", "items": {"type": "number"}}, "lados": {"type": "array", "items": {"type": "object", "required": ["dir"], "properties": {"dir": {"type": "string", "enum": ["der", "aba", "izq", "arr"]}, "largo": {"type": ["number", "null"]}, "croquis": {"type": ["number", "null"]}, "nota": {"type": "string"}}}}}}}}}}}}


class ErrorLectura(RuntimeError):
    """La lectura del croquis no terminó en un levantamiento. `http` trae el código con que
    respondió Mistral (o None) y `texto` lo que el OCR alcanzó a reconocer."""
    def __init__(self, mensaje, http=None, texto=""):
        super().__init__(mensaje)
        self.http = http
        self.texto = texto


def _clave_mistral(clave=None):
    import os
    if clave is None:
        try:
            from dotenv import load_dotenv
            load_dotenv()
        except ImportError:
            pass
        clave = os.getenv("MISTRAL_API_KEY")
    if not clave:
        raise ValueError("Falta la clave de Mistral: agregue MISTRAL_API_KEY al .env o pásela en clave=")
    return clave


def leer_croquis_imagen(datos, tipo="image/jpeg", nombre="croquis", clave=None):
    """
    Igual que leer_croquis, pero recibe la imagen en bytes (la usa el servidor Flask
    con la foto que sube el navegador). Lanza ErrorLectura si Mistral responde con
    error o si no devuelve recintos.
    """
    import base64
    import requests

    clave = _clave_mistral(clave)
    imagen = f"data:{tipo};base64," + base64.b64encode(datos).decode("ascii")
    try:
        r = requests.post(
            "https://api.mistral.ai/v1/ocr",
            headers={"Authorization": f"Bearer {clave}"},
            json={"model": MODELO_OCR,
                  "document": {"type": "image_url", "image_url": imagen},
                  "document_annotation_format": {"type": "json_schema",
                                                 "json_schema": {"name": "levantamiento", "schema": ESQUEMA_LECTURA,
                                                                 "strict": False}},
                  "document_annotation_prompt": INSTRUCCIONES_LECTURA},
            timeout=180)
    except requests.RequestException as e:
        raise ErrorLectura(f"No se pudo conectar con api.mistral.ai: {e}") from e
    if r.status_code != 200:
        raise ErrorLectura(f"Mistral respondió {r.status_code}: {r.text[:300]}", http=r.status_code)
    cuerpo = r.json()
    dato = cuerpo.get("document_annotation")
    if isinstance(dato, str):
        try:
            dato = json.loads(dato)
        except ValueError:
            dato = None
    texto = "\n".join(p.get("markdown", "") for p in cuerpo.get("pages", []))
    if not isinstance(dato, dict) or not any(p.get("recintos") for p in dato.get("plantas", [])):
        raise ErrorLectura("Mistral leyó la hoja pero no devolvió recintos con medidas. Texto reconocido:\n" + texto,
                           texto=texto)
    for planta in dato["plantas"]:
        planta.setdefault("espesor_muro", 0)
        for rec in planta.get("recintos", []):
            for lado in rec.get("lados", []):
                for campo in ("croquis", "nota"):          # normalizar() no espera estos campos vacíos
                    if lado.get(campo) in (None, ""):
                        lado.pop(campo, None)
    dato["fuente"] = f"croquis leído con {MODELO_OCR}: {nombre}"
    try:
        return normalizar(dato)
    except Exception as e:
        raise ErrorLectura(f"La respuesta de Mistral no tiene la forma de un levantamiento ({e}).", texto=texto) from e


def leer_croquis(foto, destino=None, clave=None):
    """
    Envía la foto de un levantamiento hecho a mano a Mistral OCR 3 y devuelve el
    levantamiento (mismo formato que levantamiento.json). El OCR transcribe la
    hoja y su paso de anotación ordena recintos, cotas y notas según ESQUEMA_LECTURA.

    foto    -> ruta de la imagen (jpg o png)
    destino -> si se indica, guarda ahí el levantamiento.json
    clave   -> API key de Mistral; por defecto la variable MISTRAL_API_KEY del .env

    Siempre hay que pasar el resultado por revisar(): la lectura de letra manuscrita
    puede confundir cifras, y las dudosas vienen anotadas en cada lado.
    Requiere: requests y python-dotenv
    """
    foto = Path(foto)
    tipo = "image/png" if foto.suffix.lower() == ".png" else "image/jpeg"
    lev = leer_croquis_imagen(foto.read_bytes(), tipo, foto.name, clave)
    if destino:
        guardar(lev, destino)
    return lev


# ---------------------------------------------------------------------------
# Tablas
# ---------------------------------------------------------------------------
def revisar(lev):
    """Tabla de avisos para corregir antes de dibujar: Edificación, Nivel, Recinto, Aviso."""
    lev = normalizar(lev)
    filas = []
    for planta in lev["plantas"]:
        analisis = analizar_planta(planta, espesor_de(lev, planta))
        for recinto, texto in analisis["avisos"]:
            filas.append((planta["edificacion"], planta["nivel"], recinto, texto))
        for nota in planta["notas"]:
            filas.append((planta["edificacion"], planta["nivel"], "", f"Nota: {nota}"))
    return pd.DataFrame(filas, columns=["Edificación", "Nivel", "Recinto", "Aviso"])


def superficies(lev):
    """Superficie de cada recinto: Edificación, Nivel, Recinto, Superficie (m2), Texto."""
    lev = normalizar(lev)
    filas = []
    for planta in lev["plantas"]:
        for r in analizar_planta(planta, espesor_de(lev, planta))["recintos"]:
            filas.append((planta["edificacion"], planta["nivel"], r["nombre"],
                          round(r["area"], 2), f"{_m(r['area'])} m²"))
    return pd.DataFrame(filas, columns=["Edificación", "Nivel", "Recinto", "Superficie", "Texto"])


def resumen(lev):
    """
    Totales por planta: Edificación, Nivel, Estado, Recintos, Sup. recintos,
    Sup. construida (contorno; con muros si espesor_muro > 0), Perímetro, Avisos.
    """
    lev = normalizar(lev)
    filas = []
    for planta in lev["plantas"]:
        a = analizar_planta(planta, espesor_de(lev, planta))
        filas.append((planta["edificacion"], planta["nivel"], planta["estado"], len(a["recintos"]),
                      round(a["sup_recintos"], 2), round(a["sup_construida"], 2),
                      round(a["perimetro"], 2), len(a["avisos"])))
    return pd.DataFrame(filas, columns=["Edificación", "Nivel", "Estado", "Recintos", "Sup. recintos",
                                        "Sup. construida", "Perímetro", "Avisos"])


# ---------------------------------------------------------------------------
# Dibujo
# ---------------------------------------------------------------------------
ESCALAS = (50, 75, 100, 125, 150, 200, 250, 300, 400, 500)
A4 = (0.210, 0.297)        # metros
TINTA, COTA, MURO = "#151515", "#4a4f57", "#1d1d1f"


def _nombre_archivo(planta):
    texto = re.sub(r"[^\w]+", "_", nombre_planta(planta), flags=re.UNICODE).strip("_")
    return f"planta_{texto or 'sin_nombre'}"


def _segmento_vano(r, vano):
    """Puntos inicial y final del vano sobre el lado, más dirección del lado y normal exterior."""
    n = len(r["vertices"])
    i = int(vano.get("lado", 0)) % n
    (x1, y1), (x2, y2) = r["vertices"][i], r["vertices"][(i + 1) % n]
    largo = math.hypot(x2 - x1, y2 - y1)
    ux, uy = (x2 - x1) / largo, (y2 - y1) / largo
    ancho = min(float(vano.get("ancho") or ANCHO_VANO.get(vano.get("tipo"), 0.8)), largo)
    centro = vano.get("pos")
    centro = largo / 2 if centro is None else float(centro)
    centro = min(max(centro, ancho / 2), largo - ancho / 2)
    giro = 1 if _area_con_signo(r["vertices"]) > 0 else -1
    normal = (giro * uy, -giro * ux)
    a = (x1 + ux * (centro - ancho / 2), y1 + uy * (centro - ancho / 2))
    b = (x1 + ux * (centro + ancho / 2), y1 + uy * (centro + ancho / 2))
    return a, b, (ux, uy), normal, ancho


def dibujar(lev, carpeta, formatos=("png", "pdf"), dpi=200, mostrar=False):
    """
    Dibuja una planta por cada edificación/nivel y la guarda en `carpeta`
    como planta_<edificación>_<nivel>.<formato>.

    La hoja es A4 y la escala se elige sola (1:50, 1:75, 1:100...) para que la
    planta quepa; el PDF sale a esa escala real. Devuelve la lista de archivos.
    """
    import matplotlib
    if not mostrar:
        matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Polygon, Arc

    lev = normalizar(lev)
    carpeta = Path(carpeta)
    carpeta.mkdir(parents=True, exist_ok=True)
    archivos = []
    usados = {}

    for planta in lev["plantas"]:
        if not planta["recintos"]:
            continue
        espesor = espesor_de(lev, planta)
        analisis = analizar_planta(planta, espesor)
        recintos = analisis["recintos"]
        exteriores = [_expandir(r["contorno"], espesor) for r in recintos]
        # las cotas llegan hasta las esquinas, aunque estén redondeadas
        limites = exteriores + [_expandir(r["vertices"], espesor) for r in recintos if r["libre"]]
        x1 = min(x for p in limites for x, _ in p)
        x2 = max(x for p in limites for x, _ in p)
        y1 = min(y for p in limites for _, y in p)
        y2 = max(y for p in limites for _, y in p)
        ancho, alto = x2 - x1, y2 - y1

        # Hoja y escala: margen para cotas (en mm de papel) y viñeta inferior
        horizontal = ancho > alto
        hoja = (A4[1], A4[0]) if horizontal else A4
        margen, vineta = 0.030, 0.040
        escala = next((e for e in ESCALAS if ancho / e <= hoja[0] - 2 * margen
                       and alto / e <= hoja[1] - 2 * margen - vineta), ESCALAS[-1])
        mm = escala / 1000.0                       # 1 mm de papel, en metros de planta

        fig = plt.figure(figsize=(hoja[0] / 0.0254, hoja[1] / 0.0254))
        ax = fig.add_axes([0, 0, 1, 1])
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2 + vineta * escala / 2
        ax.set_xlim(cx - hoja[0] * escala / 2, cx + hoja[0] * escala / 2)
        ax.set_ylim(cy + hoja[1] * escala / 2, cy - hoja[1] * escala / 2)     # y hacia abajo
        ax.set_aspect("equal")
        ax.axis("off")
        pt = 0.3528 * mm                           # 1 punto tipográfico, en metros de planta

        # Muros
        if espesor:
            for p in exteriores:
                ax.add_patch(Polygon(p, closed=True, fc=MURO, ec=MURO, lw=0.4, zorder=2))
            for r in recintos:
                ax.add_patch(Polygon(r["contorno"], closed=True, fc="white", ec="none", zorder=3))
        else:
            for r in recintos:
                ax.add_patch(Polygon(r["contorno"], closed=True, fc="white", ec=MURO, lw=2.2,
                                     joinstyle="miter", zorder=3))

        # Escaleras: huellas cada 28 cm a lo largo del lado mayor
        for r in recintos:
            if r["tipo"] == "escalera" and len(r["vertices"]) == 4:
                xa, xb = sorted({v[0] for v in r["vertices"]})
                ya, yb = sorted({v[1] for v in r["vertices"]})
                pasos = int(max(xb - xa, yb - ya) / 0.28)
                for k in range(1, pasos):
                    if xb - xa >= yb - ya:
                        ax.plot([xa + k * 0.28] * 2, [ya, yb], color=COTA, lw=0.5, zorder=4)
                    else:
                        ax.plot([xa, xb], [ya + k * 0.28] * 2, color=COTA, lw=0.5, zorder=4)

        # Vanos: primero se abre el muro, después se dibuja el símbolo
        grosor = espesor if espesor else 3.2 * pt
        for r in recintos:
            for vano in r["vanos"]:
                a, b, (ux, uy), (nx_, ny_), ancho_v = _segmento_vano(r, vano)
                d1, d2 = (0.0, grosor) if espesor else (-grosor / 2, grosor / 2)
                hueco = [(a[0] + nx_ * d1, a[1] + ny_ * d1), (b[0] + nx_ * d1, b[1] + ny_ * d1),
                         (b[0] + nx_ * d2, b[1] + ny_ * d2), (a[0] + nx_ * d2, a[1] + ny_ * d2)]
                ax.add_patch(Polygon(hueco, closed=True, fc="white", ec="none", zorder=5))
                for p in (a, b):                    # jambas
                    ax.plot([p[0] + nx_ * d1, p[0] + nx_ * d2], [p[1] + ny_ * d1, p[1] + ny_ * d2],
                            color=MURO, lw=0.7, zorder=6)
                tipo = vano.get("tipo", "puerta")
                if tipo == "puerta":                # hoja abierta 90° hacia el interior y su arco
                    punta = (a[0] - nx_ * ancho_v, a[1] - ny_ * ancho_v)
                    ax.plot([a[0], punta[0]], [a[1], punta[1]], color=TINTA, lw=0.8, zorder=6)
                    ang_lado = math.degrees(math.atan2(uy, ux))
                    ang_hoja = math.degrees(math.atan2(-ny_, -nx_))
                    t1, t2 = sorted((ang_lado, ang_hoja))
                    if t2 - t1 > 180:
                        t1, t2 = t2, t1 + 360
                    ax.add_patch(Arc(a, 2 * ancho_v, 2 * ancho_v, theta1=t1, theta2=t2,
                                     color=COTA, lw=0.5, zorder=6))
                elif tipo == "ventana":
                    for d in ((d1 + d2) / 2 - grosor / 6, (d1 + d2) / 2 + grosor / 6):
                        ax.plot([a[0] + nx_ * d, b[0] + nx_ * d], [a[1] + ny_ * d, b[1] + ny_ * d],
                                color=TINTA, lw=0.6, zorder=6)

        # Largo de cada lado oblicuo, escrito a lo largo del lado por fuera, y radio de cada arco
        for r in recintos:
            n = len(r["vertices"])
            giro = 1 if _area_con_signo(r["vertices"]) > 0 else -1
            for i, l in enumerate(r["lados"]):
                if l["dir"] != "obl":
                    continue
                (ax_, ay_), (bx_, by_) = r["vertices"][i], r["vertices"][(i + 1) % n]
                largo = math.hypot(bx_ - ax_, by_ - ay_)
                if largo < COTA_MINIMA:
                    continue
                ux, uy = (bx_ - ax_) / largo, (by_ - ay_) / largo
                fuera = espesor + 12 * pt
                giro_texto = -math.degrees(math.atan2(uy, ux))
                if not -90 < giro_texto <= 90:
                    giro_texto += 180 if giro_texto <= -90 else -180
                ax.text((ax_ + bx_) / 2 + giro * uy * fuera, (ay_ + by_) / 2 - giro * ux * fuera,
                        _m(largo) if l["estado"] != "estimada" else f"¿{_m(largo)}?", ha="center", va="center",
                        fontsize=6.5, color=TINTA, rotation=giro_texto, rotation_mode="anchor", zorder=7)
            for arco in r["arcos"]:
                mx = (arco["ini"][0] + arco["fin"][0]) / 2 - arco["centro"][0]
                my = (arco["ini"][1] + arco["fin"][1]) / 2 - arco["centro"][1]
                d = math.hypot(mx, my) or 1
                dentro = max(arco["radio"] * 0.45, arco["radio"] - 14 * pt)
                ax.text(arco["centro"][0] + mx / d * dentro, arco["centro"][1] + my / d * dentro,
                        f"R {_m(arco['radio'])}", ha="center", va="center", fontsize=5.5, color=COTA, zorder=7)

        # Rótulos de recinto: nombre, medidas si es rectángulo, superficie
        for r in recintos:
            rx1, ry1, rx2, ry2 = _mayor_rectangulo(r["vertices"])
            w, h = rx2 - rx1, ry2 - ry1
            lineas = [r["nombre"]]
            if len(r["vertices"]) == 4 and not r["libre"]:
                lineas.append(f"{_m(w)} × {_m(h)}")
            lineas.append(f"{_m(r['area'])} m²")
            girado = h > w * 1.6 and max(len(t) for t in lineas) * 0.55 * 8 * pt > w * 0.9
            largo_util, alto_util = (h, w) if girado else (w, h)
            cuerpo = 8.0
            while cuerpo > 4.5 and (max(len(t) for t in lineas) * 0.55 * cuerpo * pt > largo_util * 0.92
                                    or len(lineas) * 1.35 * cuerpo * pt > alto_util * 0.92):
                cuerpo -= 0.5
            paso = 1.35 * cuerpo * pt
            for k, texto in enumerate(lineas):
                desplaz = (k - (len(lineas) - 1) / 2) * paso
                px, py = ((rx1 + rx2) / 2 - desplaz, (ry1 + ry2) / 2) if girado \
                    else ((rx1 + rx2) / 2, (ry1 + ry2) / 2 + desplaz)
                fondo = dict(fc="white", ec="none", pad=1.0) if r["tipo"] == "escalera" else None
                ax.text(px, py, texto, ha="center", va="center", fontsize=cuerpo if k == 0 else cuerpo - 1,
                        fontweight="bold" if k == 0 else "normal", color=TINTA if k == 0 else COTA,
                        rotation=-90 if girado else 0, bbox=fondo, zorder=7)

        # Cotas exteriores: cadena por costado; arriba e izquierda siempre,
        # abajo y derecha solo si difieren de la opuesta
        siluetas = _siluetas([r["vertices"] for r in recintos],
                             SUBDIVISIONES if any(r["libre"] for r in recintos) else 0)

        def cota(desde, hasta, fijo, vertical, lado):
            """Línea de cota con trazos a 45° y el valor centrado, por fuera del dibujo."""
            tick = 1.2 * mm
            if vertical:
                ax.plot([fijo, fijo], [desde, hasta], color=COTA, lw=0.5, zorder=4)
                for v in (desde, hasta):
                    ax.plot([fijo - tick, fijo + tick], [v + tick, v - tick], color=COTA, lw=0.8, zorder=4)
                ax.text(fijo + lado * 1.6 * mm, (desde + hasta) / 2, _m(hasta - desde), rotation=90,
                        ha="right" if lado < 0 else "left", va="center", fontsize=7, color=TINTA, zorder=7)
            else:
                ax.plot([desde, hasta], [fijo, fijo], color=COTA, lw=0.5, zorder=4)
                for v in (desde, hasta):
                    ax.plot([v - tick, v + tick], [fijo + tick, fijo - tick], color=COTA, lw=0.8, zorder=4)
                ax.text((desde + hasta) / 2, fijo + lado * 1.6 * mm, _m(hasta - desde),
                        ha="center", va="bottom" if lado < 0 else "top", fontsize=7, color=TINTA, zorder=7)

        sep1, sep2 = 7 * mm, 14 * mm
        for costado, opuesto, vertical, base, lado in (
                ("arriba", None, False, y1, -1), ("abajo", "arriba", False, y2, 1),
                ("izquierda", None, True, x1, -1), ("derecha", "izquierda", True, x2, 1)):
            tramos = siluetas[costado]
            if opuesto and tramos == siluetas[opuesto]:
                continue
            for desde, hasta in tramos:
                if hasta - desde > max(COTA_MINIMA, espesor) + 0.005:
                    cota(desde, hasta, base + lado * sep1, vertical, lado)
            total = (y1, y2) if vertical else (x1, x2)
            if len(tramos) > 1 or abs((tramos[0][1] - tramos[0][0]) - (total[1] - total[0])) > 1e-6:
                cota(total[0], total[1], base + lado * sep2, vertical, lado)

        # Viñeta
        fig.text(0.06, 0.075, nombre_planta(planta), fontsize=13, fontweight="bold", color=TINTA)
        datos = [t for t in (lev["direccion"], f"Cód. {lev['codigo']}" if lev["codigo"] else "",
                             planta["estado"]) if t]
        fig.text(0.06, 0.052, "  |  ".join(datos), fontsize=8, color=COTA)
        etiqueta = "Superficie construida (con muros)" if espesor else "Superficie del contorno"
        fig.text(0.06, 0.032, f"{etiqueta}: {_m(analisis['sup_construida'])} m²   |   "
                              f"Recintos: {_m(analisis['sup_recintos'])} m²", fontsize=8, color=TINTA)
        fig.text(0.94, 0.075, f"Esc. 1:{escala}", fontsize=10, ha="right", color=TINTA)
        fig.text(0.94, 0.052, "Planta de levantamiento · cotas en metros", fontsize=7, ha="right", color=COTA)
        if analisis["avisos"]:
            n = len(analisis["avisos"])
            fig.text(0.94, 0.032, f"{n} aviso{'s' if n > 1 else ''} por revisar (ver planta.revisar)",
                     fontsize=7, ha="right", color="#a03a1e")
        fig.add_artist(plt.Line2D([0.06, 0.94], [0.105, 0.105], color=COTA, lw=0.6))

        base = _nombre_archivo(planta)                    # dos plantas con el mismo nombre no se pisan
        usados[base] = usados.get(base, 0) + 1
        if usados[base] > 1:
            base = f"{base}_{usados[base]}"
        for formato in formatos:
            destino = carpeta / f"{base}.{formato}"
            fig.savefig(destino, dpi=dpi, facecolor="white")
            archivos.append(destino)
            print(f"Planta guardada: {destino}")
        if not mostrar:
            plt.close(fig)
    return archivos


# ---------------------------------------------------------------------------
# Salida de TrazaApp: lo único que entrega la herramienta
# ---------------------------------------------------------------------------
ARCHIVO_LEVANTAMIENTO = "levantamiento.json"
ARCHIVO_RESUMEN = "resumen.json"
FORMATO_SALIDA = "trazaapp-levantamiento"
VERSION_SALIDA = 2          # 2: "codigo" reemplaza a "ict"


def exportar(lev, carpeta, formatos=("png", "pdf")):
    """
    Escribe en `carpeta` la salida completa de un levantamiento. Es el contrato entre
    TrazaApp y cualquier flujo que venga después (notebook de tasación u otro), que solo
    necesita leer estos archivos, sin importar código de TrazaApp:

        levantamiento.json   el levantamiento tal como se dibujó (se vuelve a abrir en TrazaApp)
        plantas/planta_*.png y .pdf   una planta a escala por edificación y nivel
        resumen.json         índice de la salida, en JSON simple:
            formato, version, generado, codigo, direccion, fecha
                         (codigo: identificador del trabajo que puso el usuario; puede venir vacío)
            archivos   -> {"levantamiento", "plantas": [{"planta", "png", "pdf"}], "croquis": [...]}
            plantas    -> [{"edificacion", "nivel", "estado", "espesor_muro", "recintos",
                            "sup_recintos", "sup_construida", "perimetro", "avisos"}]
            superficies-> [{"edificacion", "nivel", "recinto", "superficie"}]   (m2)
            avisos     -> [{"edificacion", "nivel", "recinto", "aviso"}]

    Las plantas que ya no existen en el levantamiento se retiran de la carpeta.
    Devuelve {"levantamiento", "revisar", "superficies", "resumen", "archivos", "salida"}:
    las tres tablas como DataFrame, las plantas dibujadas y el contenido de resumen.json.
    """
    from datetime import datetime

    carpeta = Path(carpeta)
    guardar(lev, carpeta / ARCHIVO_LEVANTAMIENTO)
    norm = normalizar(lev)

    try:
        previo = json.loads((carpeta / ARCHIVO_RESUMEN).read_text(encoding="utf-8"))
        anteriores = [p.get(f) for p in previo["archivos"]["plantas"] for f in formatos]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        anteriores = []

    archivos = dibujar(norm, carpeta / "plantas", formatos)
    nombres = [p for p in norm["plantas"] if p["recintos"]]
    por_planta = {}
    for a in archivos:                                   # dibujar entrega planta por planta, formato por formato
        por_planta.setdefault(a.stem, {})[a.suffix.lstrip(".")] = f"plantas/{a.name}"
    plantas_archivos = [dict(planta=nombre_planta(p), **rutas) for p, rutas in zip(nombres, por_planta.values())]
    vigentes = {r for rutas in por_planta.values() for r in rutas.values()}
    for viejo in anteriores:
        if isinstance(viejo, str) and viejo not in vigentes and viejo.startswith("plantas/") and "/" not in viejo[8:]:
            (carpeta / viejo).unlink(missing_ok=True)

    t_revisar, t_sup, t_res = revisar(norm), superficies(norm), resumen(norm)
    croquis = sorted(f"croquis/{a.name}" for a in (carpeta / "croquis").glob("croquis_*")) \
        if (carpeta / "croquis").is_dir() else []
    salida = {
        "formato": FORMATO_SALIDA, "version": VERSION_SALIDA,
        "generado": datetime.now().isoformat(timespec="seconds"),
        "codigo": norm["codigo"], "direccion": norm.get("direccion") or "", "fecha": norm.get("fecha") or "",
        "archivos": {"levantamiento": ARCHIVO_LEVANTAMIENTO, "plantas": plantas_archivos, "croquis": croquis},
        "plantas": [{"edificacion": f[0], "nivel": f[1], "estado": f[2], "espesor_muro": espesor_de(norm, p),
                     "recintos": int(f[3]), "sup_recintos": float(f[4]), "sup_construida": float(f[5]),
                     "perimetro": float(f[6]), "avisos": int(f[7])}
                    for f, p in zip(t_res.itertuples(index=False), norm["plantas"])],
        "superficies": [{"edificacion": f[0], "nivel": f[1], "recinto": f[2], "superficie": float(f[3])}
                        for f in t_sup.itertuples(index=False)],
        "avisos": [{"edificacion": f[0], "nivel": f[1], "recinto": f[2], "aviso": f[3]}
                   for f in t_revisar.itertuples(index=False)],
    }
    (carpeta / ARCHIVO_RESUMEN).write_text(json.dumps(salida, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"levantamiento": norm, "revisar": t_revisar, "superficies": t_sup, "resumen": t_res,
            "archivos": archivos, "salida": salida}
