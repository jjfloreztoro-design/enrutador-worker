#!/usr/bin/env python3
# Trabajador del enrutador.
# Pide una tarea a la cola, la ejecuta y devuelve el resultado.
# Solo abre conexiones de salida: no abre puertos ni se expone a internet.
#
# Uso:
#   ROUTER_KEY=<la clave de la bóveda> python3 enrutador-worker.py
#
# Variables de entorno:
#   ROUTER_KEY    obligatoria (o el archivo ~/.config/enrutador/clave)
#   ROUTER_URL    por defecto https://enrutador.enrutador-john.workers.dev
#   WORKER_NAME   por defecto el nombre de la máquina
#   EXEC_URL      dónde ejecuta la tarea. Por defecto un modelo local (Ollama).
#   EXEC_MODEL    modelo local a usar. Por defecto llama3.1.
#   EXEC_KEY      clave del destino local, si pide una (Ollama no pide).
#   IDLE_SECONDS  espera entre consultas cuando no hay trabajo (5).

import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("ROUTER_URL", "https://enrutador.enrutador-john.workers.dev").rstrip("/")
NAME = os.environ.get("WORKER_NAME") or socket.gethostname()
EXEC_URL = os.environ.get("EXEC_URL", "http://localhost:11434/v1/chat/completions")
EXEC_MODEL = os.environ.get("EXEC_MODEL", "llama3.1")
IDLE = float(os.environ.get("IDLE_SECONDS", "5"))  # primera espera, cuando llega trabajo
IDLE_MAX = float(os.environ.get("IDLE_MAX_SECONDS", "60"))  # techo de la espera creciente
TIMEOUT = float(os.environ.get("TIMEOUT_SECONDS", "180"))


def clave():
    k = os.environ.get("ROUTER_KEY", "").strip()
    if k:
        return k
    ruta = os.path.expanduser("~/.config/enrutador/clave")
    if os.path.exists(ruta):
        with open(ruta) as f:
            return f.read().strip()
    print("Falta la clave. Ponela en ROUTER_KEY o en ~/.config/enrutador/clave", flush=True)
    sys.exit(2)


KEY = clave()
EXEC_KEY = os.environ.get("EXEC_KEY", "")


def post(url, payload, key, timeout=TIMEOUT):
    datos = json.dumps(payload).encode("utf-8")
    cab = {"content-type": "application/json", "user-agent": "enrutador-worker/1.0"}
    if key:
        cab["authorization"] = "Bearer " + key
    req = urllib.request.Request(url, data=datos, headers=cab, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def cuerpo_de_tarea(job):
    b = job.get("body") or {}
    if isinstance(b, dict) and b.get("messages"):
        out = {"model": b.get("model") or EXEC_MODEL, "messages": b["messages"]}
        if b.get("max_tokens"):
            out["max_tokens"] = b["max_tokens"]
        if isinstance(b.get("temperature"), (int, float)):
            out["temperature"] = b["temperature"]
        return out
    if isinstance(b, dict) and b.get("prompt"):
        return {"model": EXEC_MODEL, "messages": [{"role": "user", "content": str(b["prompt"])}]}
    return {"model": EXEC_MODEL, "messages": [{"role": "user", "content": json.dumps(b)}]}


def main():
    print("trabajador " + NAME + " conectado a " + BASE, flush=True)
    print("ejecuta con " + EXEC_URL + " (modelo " + EXEC_MODEL + ")", flush=True)
    espera = IDLE
    while True:
        try:
            job = post(BASE + "/v1/worker/claim", {"worker": NAME}, KEY, 60)
        except (urllib.error.URLError, urllib.error.HTTPError, OSError) as e:
            print("no pude pedir trabajo: " + str(e) + " (reintento en 15 s)", flush=True)
            time.sleep(15)
            continue

        if not job or not job.get("id"):
            # Espera creciente cuando no hay trabajo: 5 s, 10, 20, 40 y 60 de tope.
            # Cada petición a la cola cuesta filas leídas en Durable Objects, y con
            # 5 s fijos el trabajador gastaba ~13.000 al día. Así gasta ~1.100.
            time.sleep(espera)
            espera = min(espera * 2, IDLE_MAX)
            continue
        espera = IDLE  # llegó trabajo: vuelve a preguntar rápido

        jid = job["id"]
        print("tarea " + jid + " tomada", flush=True)
        empezo = time.time()
        try:
            r = post(EXEC_URL, cuerpo_de_tarea(job), EXEC_KEY, TIMEOUT)
            eleccion = (r.get("choices") or [{}])[0]
            texto = (eleccion.get("message") or {}).get("content") or ""
            post(BASE + "/v1/worker/result", {
                "id": jid,
                "worker": NAME,
                "content": texto,
                "model": r.get("model") or EXEC_MODEL,
                "provider": "trabajador-local",
                "usage": r.get("usage"),
                "ms": int((time.time() - empezo) * 1000),
            }, KEY, 60)
            print("tarea " + jid + " entregada (" + str(len(texto)) + " caracteres)", flush=True)
        except Exception as e:
            print("tarea " + jid + " falló: " + str(e), flush=True)
            try:
                post(BASE + "/v1/worker/result", {"id": jid, "worker": NAME, "error": str(e)[:300]}, KEY, 60)
            except Exception:
                pass
            time.sleep(2)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("cortado a mano", flush=True)
