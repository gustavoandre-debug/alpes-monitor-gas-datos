"""Actualiza el monitor de exportaciones de gas de Alpes desde el tablero publico.
No envia correos. Solo publica datos si las ultimas dos jornadas estan completas.
"""
import json
import math
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout

DASHBOARD = "https://estadisticas.energia.gob.ar/superset/dashboard/153/"
DESTINO = Path("datos/monitor.json")
CAMPO = "SUM(volumen_acumulado_9300)"
MEDIDORES = {
    "Norandino", "Gas Andes", "Guañacos", "Methanex EGS", "Methanex SIP",
    "Methanex YPF", "Madrejones", "Pasos de los Libres",
    "Cruz del Sur", "Colón Paisandú"
}

def encontrar_filas(contenido):
    if not isinstance(contenido, dict):
        return None
    for bloque in contenido.get("result", []):
        filas = bloque.get("data") if isinstance(bloque, dict) else None
        if not isinstance(filas, list) or not filas:
            continue
        if any(isinstance(fila, dict) and {
            "descripcion_medidor", "anio", "mes", "dia", CAMPO
        }.issubset(fila) for fila in filas):
            return filas
    return None

def limpiar_y_validar(filas):
    registros, vistos = [], set()
    for fila in filas:
        if not isinstance(fila, dict):
            continue
        nombre = str(fila.get("descripcion_medidor", "")).strip()
        if nombre not in MEDIDORES:
            continue
        try:
            anio, mes, dia = (int(float(fila[c])) for c in ("anio", "mes", "dia"))
            fecha = datetime(anio, mes, dia).date()
            volumen = float(fila[CAMPO])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(volumen) or volumen < 0:
            raise ValueError(f"Volumen invalido: {fecha}, {nombre}")
        clave = (fecha.isoformat(), nombre)
        if clave in vistos:
            raise ValueError(f"Medidor duplicado: {clave}")
        vistos.add(clave)
        registros.append({
            "descripcion_medidor": nombre, "anio": anio,
            "mes": mes, "dia": dia, CAMPO: volumen
        })

    hoy = datetime.now(ZoneInfo("America/Argentina/Buenos_Aires")).date()
    ayer, anterior = hoy - timedelta(days=1), hoy - timedelta(days=2)
    for fecha in (ayer, anterior):
        presentes = {
            r["descripcion_medidor"] for r in registros
            if (r["anio"], r["mes"], r["dia"]) ==
               (fecha.year, fecha.month, fecha.day)
        }
        faltan = MEDIDORES - presentes
        if faltan:
            raise ValueError(
                f"Datos incompletos para {fecha.isoformat()}: "
                + ", ".join(sorted(faltan))
            )
    return registros, ayer

def descargar():
    capturas = []
    with sync_playwright() as p:
        navegador = p.chromium.launch(headless=True, args=["--no-sandbox"])
        contexto = navegador.new_context(
            locale="es-AR", timezone_id="America/Argentina/Buenos_Aires",
            viewport={"width": 1440, "height": 1000}
        )
        pagina = contexto.new_page()

        def al_recibir(respuesta):
            if "/api/v1/chart/data" not in respuesta.url or respuesta.status != 200:
                return
            try:
                filas = encontrar_filas(respuesta.json())
                if filas:
                    capturas.append(filas)
                    print(f"Captura de datos por medidor: {len(filas)} filas", flush=True)
            except Exception as exc:
                print(f"Respuesta ignorada: {exc}", flush=True)

        contexto.on("response", al_recibir)
        print(f"Abriendo {DASHBOARD}", flush=True)
        try:
            pagina.goto(DASHBOARD, wait_until="domcontentloaded", timeout=80000)
        except PlaywrightTimeout:
            print("La navegacion inicial agoto el tiempo; comprobando capturas.", flush=True)

        # El tablero puede cargar graficos solo al desplazarse por la pagina.
        limite = time.monotonic() + 110
        posicion = 0
        while time.monotonic() < limite and not capturas:
            pagina.wait_for_timeout(1300)
            posicion += 850
            try:
                pagina.evaluate("(y) => window.scrollTo(0, y)", posicion)
            except Exception:
                pass
            if posicion > 15000:
                posicion = 0
        navegador.close()

    if not capturas:
        raise RuntimeError("No se capturo el grafico 1415; sin cambios en datos.")

    errores = []
    for filas in sorted(capturas, key=len, reverse=True):
        try:
            registros, ayer = limpiar_y_validar(filas)
            return registros, ayer
        except ValueError as exc:
            errores.append(str(exc))
    raise ValueError("Ninguna captura completa: " + " | ".join(errores[:3]))

def main():
    registros, ayer = descargar()
    doc = {
        "result": [{"data": registros}],
        "metadata": {
            "fuente": DASHBOARD,
            "grafico": 1415,
            "fecha_ultima_verificada": ayer.isoformat(),
            "actualizado_en_utc": datetime.now(timezone.utc).isoformat(),
            "registros": len(registros)
        }
    }
    DESTINO.parent.mkdir(parents=True, exist_ok=True)
    temporal = DESTINO.with_suffix(".json.tmp")
    temporal.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    temporal.replace(DESTINO)
    print(f"VALIDADO: {len(registros)} filas; ultimo dia {ayer}; archivo {DESTINO}", flush=True)

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        sys.exit(1)
