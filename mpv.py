#!/usr/bin/env python3
"""
mpv.py — Navegador Terminal del Carpincho para Servidores Remotos.

Permite explorar servidores remotos de archivos (Dufs con o sin autenticación), navegar
carpetas multimedia, reproducir audio y video mediante MPV con soporte para socket IPC,
resolución dinámica de URLs locales, y control de reproducción interactivo.

Características:
  - Detección y exploración interactiva de carpetas remotas (árbol y listado).
  - Modo aleatorio (shuffle) para reproducir pistas de audio o episodios al azar.
  - Generación de playlists M3U dinámicas para streaming fluido en MPV.
  - Soporte de credenciales por servidor (Basic Auth) y caché de navegación.

Uso:
  $ python3 mpv.py                          # Navegador interactivo en la terminal
  $ python3 mpv.py --shuffle                # Reproduce pistas aleatorias
  $ python3 mpv.py "http://servidor:5000"   # Explora directamente un servidor específico
"""

import argparse
import base64
import json
import logging
import os
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime

from carpincho_paths import get_data_dir, load_service_config

# --- 🧉 Logging Chill ---
_DATA_DIR = get_data_dir()
LOG_FILE = str(_DATA_DIR / "mpv_browser.log")
logging.basicConfig(
	filename=LOG_FILE,
	level=logging.ERROR,
	format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("mpv_browser")

# --- 🦦 Emojis Carpinchescos ---
E_CONECTAR = "🐾"  # Olfateando la red
E_EXITO = "🧉"  # Todo joya, sale mate
E_FALLO = "🐊"  # Peligro de yacaré
E_CARPETA = "🌿"  # Pastito tierno
E_ARCHIVO = "🦦"  # Un buen archivo
E_ALERTA = "🚨"  # Guarda ahí
E_PLAY = "▶️"  # Al agua pato
E_BUSCAR = "🐽"  # Buscando
E_INFO = "💬"  # Chusmeando
E_ATRAS = "🦆"  # Volviendo con los patos
E_SUBIR = "🫧"  # Subiendo a la superficie
E_MUSICA = "🎵"  # Cumbia de fondo
E_IMG = "🌅"  # Atardecer en la laguna
E_AZAR = "🎲"  # Lo que pinte
E_BASURA = "💩"  # Descarte
E_LOCK = "🔒"  # Tranquera cerrada

DIM = "\033[90m"
RESET = "\033[0m"

# =============================================================================
# ⚙️  CONFIGURACIÓN — editá esta sección
# =============================================================================

_MPV_CFG = load_service_config("mpv")

# Credenciales para servidores que usan dufs con -a (autenticación básica).
# Formato: { "alias": ("usuario", "contraseña") }
# Se cargan desde ~/.config/carpincho/mpv.json (ver mpv.example.json).
CREDENCIALES: dict[str, tuple[str, str]] = {}
SERVIDORES: list[dict] = []

for _alias, _prof in (_MPV_CFG.get("profiles") or {}).items():
	if isinstance(_prof, dict):
		_u = str(_prof.get("user") or "")
		_pw = str(_prof.get("password") or "")
		_cred_key = _alias if (_u or _pw) else None
		if _cred_key:
			CREDENCIALES[_cred_key] = (_u, _pw)
		SERVIDORES.append(
			{
				"alias": _alias,
				"host": str(_prof.get("host") or "127.0.0.1"),
				"respaldo": str(_prof.get("fallback_host") or _prof.get("host") or "127.0.0.1"),
				"cred_key": _cred_key,
			}
		)

if not SERVIDORES:
	SERVIDORES = [
		{
			"alias": "Local",
			"host": str(_MPV_CFG.get("default_host") or "127.0.0.1"),
			"respaldo": str(_MPV_CFG.get("default_host") or "127.0.0.1"),
			"cred_key": None,
		}
	]

PUERTOS_POR_DEFECTO = [str(p) for p in _MPV_CFG.get("default_ports", ["17298", "7777", "80"])]
HOST_RESPALDO_DEFAULT = str(_MPV_CFG.get("default_host") or "127.0.0.1")
MAX_FALLOS_CONSECUTIVOS = 3

# Modo de ordenamiento: 'name' (nombre), 'mtime' (fecha), 'size' (tamaño)
MODO_ORDEN = "size"

# =============================================================================

ARCHIVO_ESTADO = str(_DATA_DIR / "mpv_browser_state.json")

EXT_MULTIMEDIA = {
	"video": {
		"mp4",
		"mkv",
		"avi",
		"mov",
		"flv",
		"wmv",
		"webm",
		"ts",
		"m4v",
		"mpg",
		"mpeg",
		"vob",
		"ogv",
	},
	"audio": {
		"mp3",
		"aac",
		"m4a",
		"ogg",
		"opus",
		"flac",
		"wav",
		"alac",
		"wma",
		"ape",
		"wv",
		"tta",
	},
	"image": {"jpg", "jpeg", "png", "bmp", "gif"},
}

# 🗃️ Caché
CACHE_JSON = {}
TTL_CACHE = 5  # segundos


# =============================================================================
# 🔐  Autenticación
# =============================================================================


def _construir_auth_header(usuario, password):
	"""Devuelve el header Authorization para Basic Auth."""
	token = base64.b64encode(f"{usuario}:{password}".encode()).decode()
	return {"Authorization": f"Basic {token}"}


def _construir_url_con_auth(url, usuario, password):
	"""Embebe user:pass en la URL para reproductores externos (mpv, vlc, am)."""
	parsed = urllib.parse.urlparse(url)
	host = parsed.hostname or ""
	if ":" in host and not host.startswith("["):
		host = f"[{host}]"
	netloc_auth = f"{urllib.parse.quote(usuario, safe='')}:{urllib.parse.quote(password, safe='')}@{host}"
	if parsed.port:
		netloc_auth += f":{parsed.port}"
	return parsed._replace(netloc=netloc_auth).geturl()


def despojar_auth_url(url: str) -> tuple[str, tuple[str, str] | None]:
	"""Separa credenciales embebidas (user:pass@) de una URL o host.
	Devuelve (url_limpia, (usuario, contrasenia) o None).
	"""
	if not url:
		return "", None
	tiene_esquema = "://" in url
	url_trabajo = url if tiene_esquema else f"http://{url}"
	parsed = urllib.parse.urlsplit(url_trabajo)
	creds = None
	if parsed.username is not None or parsed.password is not None:
		creds = (
			urllib.parse.unquote(parsed.username or ""),
			urllib.parse.unquote(parsed.password or ""),
		)
	netloc = parsed.netloc
	if "@" in netloc:
		netloc = netloc.split("@", 1)[1]
	url_limpia = urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))
	if not tiene_esquema:
		url_limpia = netloc + parsed.path
	return url_limpia, creds


def normalizar_url_directorio(url: str) -> str:
	"""Asegura que una URL de directorio termine en / y tenga esquema http si falta."""
	if not url:
		return ""
	if "://" not in url:
		url = f"http://{url}"
	if not url.endswith("/"):
		url += "/"
	return url


def unir_url(base: str, segmento: str) -> str:
	"""Une una URL base con un segmento o subdirectorio de forma segura usando urljoin."""
	base_norm = normalizar_url_directorio(base)
	segmento_limpio = segmento.lstrip("/")
	return urllib.parse.urljoin(base_norm, segmento_limpio)


def extraer_nombre_archivo(url: str) -> str:
	"""Extrae y decodifica el nombre del archivo o recurso de una URL."""
	ruta = urllib.parse.urlparse(url).path.rstrip("/")
	if not ruta:
		return ""
	nombre = ruta.split("/")[-1]
	return urllib.parse.unquote(nombre)


def obtener_ruta_relativa(url_base: str, url_actual: str) -> str:
	"""Devuelve la ruta relativa canónica entre la url base y la actual (ej: '/musica/rock/')."""
	base_norm = normalizar_url_directorio(url_base)
	actual_norm = normalizar_url_directorio(url_actual)
	if actual_norm.startswith(base_norm):
		rel = actual_norm[len(base_norm) :].strip("/")
		return f"/{rel}" if rel else "/"
	return "/"


def construir_dufs_api_url(url_actual: str, modo_orden: str = "size", orden: str = "desc") -> str:
	"""Construye la URL para consultar el JSON de Dufs con ordenamiento."""
	url_norm = normalizar_url_directorio(url_actual)
	return f"{url_norm}?json&sort={modo_orden}&order={orden}"


ORDENES_VALIDOS = ("name", "mtime", "size")


def obtener_direccion_orden(modo_orden: str, orden_forzado: str | None = None) -> str:
	"""Determina asc o desc según el modo de ordenamiento o valor forzado."""
	if orden_forzado in ("asc", "desc"):
		return orden_forzado
	return "desc" if modo_orden in ("mtime", "size") else "asc"


def alternar_modo_orden(modo_actual: str) -> str:
	"""Cicla el orden: name -> mtime -> size -> name."""
	ciclo = {"name": "mtime", "mtime": "size", "size": "name"}
	return ciclo.get(modo_actual, "name")


# Credenciales activas para esta sesión (se setean en main())
_cred_activa: tuple | None = None  # (usuario, password) o None


# =============================================================================
# 🛠️  Funciones Auxiliares
# =============================================================================


def log_error(contexto, excepcion):
	logger.error(f"[{contexto}] {excepcion}")


def ejecutar_fzf(lista_items, prompt, multi=False, print_query=False):
	cmd = ["fzf", "--cycle", "--height=20%", "--layout=reverse", f"--prompt={prompt}"]
	if multi:
		cmd.append("--multi")
	if print_query:
		cmd.append("--print-query")

	input_str = "\n".join(lista_items)
	try:
		proceso = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
		salida, _ = proceso.communicate(input=input_str)
		lines = salida.strip().split("\n")
		if print_query:
			return (lines[1] if len(lines) > 1 else None), (lines[0] if lines else "")
		return lines[0] if lines else None
	except FileNotFoundError:
		print(f"{E_FALLO} FZF no está instalado, chamigo.")
		sys.exit(1)


def formatear_tamano(tamano_bytes):
	"""Formatea bytes a texto legible (ej: 10.5 MB)."""
	if tamano_bytes is None:
		return "-"
	for unidad in ["B", "KB", "MB", "GB", "TB"]:
		if tamano_bytes < 1024:
			return f"{tamano_bytes:.2f} {unidad}"
		tamano_bytes /= 1024
	return f"{tamano_bytes:.2f} PB"


def formatear_fecha(timestamp_ms):
	"""Formatea timestamp ms a AAAA-MM-DD HH:MM."""
	if timestamp_ms is None:
		return "-"
	dt = datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC).astimezone()
	return dt.strftime("%Y-%m-%d %H:%M")


def obtener_cmd_reproductor():
	"""Detecta qué reproductor hay disponible."""
	# Chequeos para Android (Termux/am)
	if shutil.which("am"):
		return ["am"]  # Android Activity Manager

	# Chequeos para Escritorio
	if shutil.which("mpv"):
		return ["mpv"]
	if shutil.which("vlc"):
		return ["vlc"]

	return None


def probar_conexion(url):
	"""Prueba la conexión a una URL y verifica que devuelva el JSON de Dufs."""
	url_limpia, creds_url = despojar_auth_url(url)
	creds = _cred_activa or creds_url
	print(f"{E_CONECTAR} Olfateando la laguna en: {url_limpia} ... ", flush=True)

	# Le agregamos ?json para forzar la respuesta API y validar que sea Dufs
	test_url = url_limpia + ("&json" if "?" in url_limpia else "?json")

	req = urllib.request.Request(test_url)
	if creds:
		for k, v in _construir_auth_header(*creds).items():
			req.add_header(k, v)

	for intento in range(3):
		try:
			with urllib.request.urlopen(req, timeout=2) as respuesta:
				if respuesta.status == 200:
					try:
						# Intentar decodificar como JSON para confirmar que es Dufs
						data = json.loads(respuesta.read())
						if isinstance(data, dict) and "paths" in data:
							print(f"{E_EXITO} Hay pastito en {url_limpia}")
							return True
					except json.JSONDecodeError:
						pass  # Respondió 200 pero no es JSON válido
		except urllib.error.HTTPError as e:
			if e.code == 401:
				print(f"{E_LOCK} La tranquera está cerrada (401). Revisá las credenciales.")
				log_error(f"Auth 401 {url_limpia}", e)
				return False
		except (urllib.error.URLError, ValueError) as e:
			if intento == 2:
				log_error(f"Conexión fallida {url_limpia}", e)
			else:
				time.sleep(0.5)
	return False


def reproducir_media(cmd_reproductor, url):
	"""Reproduce la URL. Embebe credenciales para reproductores externos."""
	# Construir URL con auth embebida para mpv/vlc/am
	url_play = url
	if _cred_activa:
		url_play = _construir_url_con_auth(url, *_cred_activa)

	print(f"{E_PLAY} Tirándose de cabeza a: {url}")

	if cmd_reproductor[0] == "am":
		# Comandos específicos para Android/Termux
		subprocess.run(
			[
				"am",
				"start",
				"-a",
				"android.intent.action.VIEW",
				"-d",
				url_play,
				"-n",
				"is.xyz.mpv/.MPVActivity",
			],
			stdout=subprocess.DEVNULL,
			stderr=subprocess.DEVNULL,
			check=False,
		)
		# Intento secundario por si es la versión YTDL "is.xyz.mpv.ytdl/is.xyz.mpv.MPVActivity",
		subprocess.run(
			[
				"am",
				"start",
				"-a",
				"android.intent.action.VIEW",
				"-d",
				url_play,
				"-n",
				"app.marlboroadvance.mpvex/app.marlboroadvance.mpvex.ui.player.PlayerActivity",
			],
			stdout=subprocess.DEVNULL,
			stderr=subprocess.DEVNULL,
			check=False,
		)
		time.sleep(2)
	else:
		# Escritorio
		try:
			subprocess.run(cmd_reproductor + [url_play], check=False)
		except KeyboardInterrupt:
			pass  # Manejar Ctrl+C elegantemente durante la reproducción


def borrar_archivo(url):
	"""Envía HTTP DELETE con autenticación."""
	url_limpia, creds_url = despojar_auth_url(url)
	creds = _cred_activa or creds_url
	print(f"{E_BASURA} Tirando a los yuyos: {url_limpia} ...", end=" ", flush=True)
	req = urllib.request.Request(url_limpia, method="DELETE")
	if creds:
		for k, v in _construir_auth_header(*creds).items():
			req.add_header(k, v)
	try:
		with urllib.request.urlopen(req) as resp:
			if resp.status in [200, 202, 204]:
				print(f"{E_EXITO} Listo, desapareció.")
				CACHE_JSON.clear()
				time.sleep(1)
				return True
			else:
				print(f"{E_FALLO} Uy, falló: HTTP {resp.status}")
				time.sleep(2)
				return False
	except (urllib.error.URLError, OSError) as e:
		log_error("Borrado archivo", e)
		print(f"\n{E_FALLO} Error de la San Puta: {e}")
		print(f"{E_INFO} Nota: Asegurate de que Dufs tenga el flag '-A' o permisos che.")
		time.sleep(3)
		return False


def menu_post_reproduccion(url, permite_borrar=False):
	"""Le pregunta al usuario si quiere borrar el archivo después de ver."""
	print("\n-------------------------------------------------")
	print(f"{E_INFO} Se terminó lo que se daba, a seguir mateando.")
	opciones = [f"{E_ATRAS} Seguir boyando por ahí"]
	if permite_borrar:
		opciones.append(f"{E_BASURA} BORRAR archivo de la laguna")
	opciones.append(f"{E_FALLO} Volver a la madriguera (Salir)")

	seleccion = ejecutar_fzf(opciones, "¿Y ahora qué pinta, chamigo? > ")
	if not seleccion:
		return

	if "Salir" in seleccion:
		print(f"\n{E_ATRAS} Nos re vimos...")
		sys.exit(0)
	elif "BORRAR" in seleccion and permite_borrar:
		nombre = extraer_nombre_archivo(url)
		conf = ejecutar_fzf(
			[f"{E_ATRAS} NO, dejalo ahí", f"{E_BASURA} SÍ, hacelo bosta '{nombre}'"],
			f"¿Volamos {nombre}?",
		)
		if conf and "SÍ" in conf:
			borrar_archivo(url)


def obtener_json(url):
	"""Descarga y parsea el JSON del servidor con soporte de auth y caché."""
	url_limpia, creds_url = despojar_auth_url(url)
	creds = _cred_activa or creds_url
	ahora = time.time()
	if url_limpia in CACHE_JSON:
		ts, data = CACHE_JSON[url_limpia]
		if ahora - ts < TTL_CACHE:
			return data

	req = urllib.request.Request(url_limpia)
	if creds:
		for k, v in _construir_auth_header(*creds).items():
			req.add_header(k, v)

	for _ in range(3):
		try:
			with urllib.request.urlopen(req, timeout=5) as r:
				data = json.loads(r.read())
				CACHE_JSON[url_limpia] = (ahora, data)
				# print(json.dumps(data, indent=2))  # Debug: Mostrar JSON crudo
				return data
		except urllib.error.HTTPError as e:
			if e.code == 401:
				print(f"\n{E_LOCK} Error 401: te rebotaron la entrada, revisá las credenciales.")
				sys.exit(1)
			log_error(f"Obtener JSON {url_limpia}", e)
			time.sleep(0.5)
		except (urllib.error.URLError, json.JSONDecodeError, OSError) as e:
			log_error(f"Obtener JSON {url_limpia}", e)
			time.sleep(0.5)
	return None


def buscar_url_activa(host, puertos=PUERTOS_POR_DEFECTO):
	"""Chequea un host contra una lista de puertos secuencialmente y devuelve la primera que ande."""
	candidatos = []

	# Si el host ya parece una URL o tiene http/https
	if "://" in host:
		candidatos.append(normalizar_url_directorio(host))
	# Si tiene puerto explícito (ej 192.168.0.5:1234)
	elif ":" in host:
		candidatos.append(normalizar_url_directorio(f"http://{host}"))
	# Si no, probar los puertos por defecto
	else:
		for p in puertos:
			candidatos.append(f"http://{host}:{p}/")

	# Chequear secuencialmente para no imprimir checks innecesarios
	for url in candidatos:
		if probar_conexion(url):
			return normalizar_url_directorio(url)

	return None


def cargar_estado():
	"""Carga la última URL visitada desde el archivo."""
	if not os.path.exists(ARCHIVO_ESTADO):
		return None
	try:
		with open(ARCHIVO_ESTADO, "r", encoding="utf-8") as f:
			return json.load(f)
	except (OSError, json.JSONDecodeError):
		return None


def guardar_estado(url_base, url_actual):
	"""Guarda la URL actual en el archivo de estado."""
	try:
		with open(ARCHIVO_ESTADO, "w", encoding="utf-8") as f:
			json.dump(
				{
					"url_base": normalizar_url_directorio(url_base),
					"url_actual": normalizar_url_directorio(url_actual),
				},
				f,
			)
	except OSError:
		pass


def _extraer_prefijo_de_ip(ip: str) -> str | None:
	"""Convierte una IPv4 (ej: '192.168.0.24') a su prefijo de red ('192.168.0.')."""
	if not ip or ip == "0.0.0.0":
		return None
	partes = ip.strip().split(".")
	if len(partes) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in partes):
		# Excluir loopback
		if partes[0] == "127":
			return None
		return ".".join(partes[:3]) + "."
	return None


def obtener_prefijo_red() -> str:
	"""Detecta la subred local (ej: '192.168.0.') usando múltiples métodos:
	1. Tabla de rutas del kernel (ip route) buscando la IP local (src <ip>)
	2. Socket UDP hacia destinos LAN típicos o DNS
	3. Termux API (termux-wifi-connectioninfo)
	4. Fallback por defecto.
	"""
	import re

	# 1. Intentar ip route (Linux / Termux) sin requerir conexión a internet pública
	try:
		res = subprocess.run(
			["ip", "-o", "route", "show"],
			capture_output=True,
			text=True,
			timeout=1,
			check=False,
		)
		if res.returncode == 0:
			matches = re.findall(r"\bsrc\s+(\d+\.\d+\.\d+\.\d+)\b", res.stdout)
			for ip in matches:
				prefijo = _extraer_prefijo_de_ip(ip)
				if prefijo:
					return prefijo
	except Exception as e:  # noqa: BLE001
		log_error("Detección subred ip route", e)

	# 2. Intentar Termux API si está instalado
	if shutil.which("termux-wifi-connectioninfo"):
		try:
			res = subprocess.run(
				["termux-wifi-connectioninfo"],
				capture_output=True,
				text=True,
				timeout=1,
				check=False,
			)
			if res.returncode == 0:
				data = json.loads(res.stdout)
				ip = data.get("ip", "")
				prefijo = _extraer_prefijo_de_ip(ip)
				if prefijo:
					return prefijo
		except Exception as e:  # noqa: BLE001
			log_error("Termux API wifi", e)

	# 3. Intentar Socket UDP contra destinos típicos (busca interfaz de salida en el OS)
	destinos_prueba = [
		("192.168.0.1", 80),
		("192.168.1.1", 80),
		("10.0.0.1", 80),
		("8.8.8.8", 80),
	]
	for host_test, puerto_test in destinos_prueba:
		try:
			s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
			s.settimeout(0.2)
			s.connect((host_test, puerto_test))
			ip = s.getsockname()[0]
			s.close()
			prefijo = _extraer_prefijo_de_ip(ip)
			if prefijo:
				return prefijo
		except Exception:  # noqa: BLE001, S110
			pass

	# 4. Fallback si todo falla
	return "192.168.0."


# =============================================================================
# 🚀  Lógica Principal
# =============================================================================


def main():
	global _cred_activa

	# 1. Parseo de Argumentos
	parser = argparse.ArgumentParser(description=f"{E_PLAY} Navegador Carpincho Dufs")
	parser.add_argument(
		"host",
		nargs="?",
		default=None,
		help="Dirección del host objetivo (ej: media.local o user:pass@192.168.1.99:7777)",
	)
	parser.add_argument("-a", "--all", action="store_true", help=f"{E_BUSCAR} Mostrar archivos ocultos")
	parser.add_argument(
		"-u",
		"--user",
		default=None,
		help="Usuario para autenticación básica (ej: admin)",
	)
	parser.add_argument("-p", "--password", default=None, help="Contraseña para autenticación básica")
	parser.add_argument(
		"-s",
		"--sort",
		choices=ORDENES_VALIDOS,
		default=MODO_ORDEN,
		help=f"Modo de ordenamiento: {', '.join(ORDENES_VALIDOS)} (por defecto: {MODO_ORDEN})",
	)
	parser.add_argument(
		"-o",
		"--order",
		choices=["asc", "desc"],
		default=None,
		help="Dirección de ordenamiento: asc o desc (por defecto: auto según el modo)",
	)
	args = parser.parse_args()

	modo_orden = args.sort
	orden = obtener_direccion_orden(modo_orden, args.order)

	# 2. Chequeo de Reproductor
	cmd_reproductor = obtener_cmd_reproductor()
	if not cmd_reproductor:
		print(f"{E_FALLO} Qué macana, no encontré ni mpv ni vlc ni am para reproducir.")
		sys.exit(1)

	# 3. Selección de Servidor
	host_objetivo = args.host
	host_respaldo = HOST_RESPALDO_DEFAULT
	cred_key = None

	# Si el host viene por CLI con user:pass@ embebido, extraerlo
	if host_objetivo and "@" in host_objetivo:
		host_limpio, creds_cli = despojar_auth_url(host_objetivo)
		if creds_cli:
			args.user = args.user or creds_cli[0]
			args.password = args.password or creds_cli[1]
		host_objetivo = host_limpio

	if host_objetivo is None:
		opciones_srv = [f"{E_CONECTAR} {s['alias']}" for s in SERVIDORES]
		opciones_srv += [f"{E_BUSCAR} Tirar IP a mano", f"{E_FALLO} Irme a dormir"]

		sel = ejecutar_fzf(opciones_srv, "¿A qué laguna vamos? > ")
		if not sel or "dormir" in sel:
			sys.exit(0)

		if "mano" in sel:
			host_objetivo = None
		else:
			# Buscar el servidor seleccionado
			for srv in SERVIDORES:
				if srv["alias"] in sel:
					host_objetivo = srv["host"]
					host_respaldo = srv["respaldo"]
					cred_key = srv.get("cred_key")
					break

	# 4. Resolver credenciales (prioridad: CLI > CREDENCIALES dict > ninguna)
	if args.user and args.password:
		_cred_activa = (args.user, args.password)
	elif cred_key and cred_key in CREDENCIALES:
		_cred_activa = CREDENCIALES[cred_key]
	else:
		_cred_activa = None

	if _cred_activa:
		print(f"{E_LOCK} Entrando a lo guapo como '{_cred_activa[0]}'")

	# 5. Configuración de Conexión
	print(f"\n--- {E_CONECTAR} Buscando Agua Dulce ---")

	url_base = None

	if host_objetivo:
		# Probar objetivo seleccionado
		url_base = buscar_url_activa(host_objetivo)

		# Si falló, probar respaldo
		if not url_base and host_respaldo:
			url_base = buscar_url_activa(host_respaldo)

	# Entrada manual si todo falló o se eligió manual
	if not url_base:
		try:
			entrada_usuario = input(
				f"{E_BUSCAR} Tirame la dirección del charco (IP, IP:PUERTO, o user:pass@IP:PUERTO): "
			).strip()
		except KeyboardInterrupt:
			sys.exit(0)

		if not entrada_usuario:
			print(f"{E_FALLO} No me tiraste nada, chamigo. Me voy.")
			sys.exit(1)

		# Extraer auth inline si fue ingresada
		if "@" in entrada_usuario:
			entrada_limpia, creds_in = despojar_auth_url(entrada_usuario)
			if creds_in and _cred_activa is None:
				_cred_activa = creds_in
				print(f"{E_LOCK} Entrando a lo guapo como '{_cred_activa[0]}'")
			entrada_usuario = entrada_limpia
		elif _cred_activa is None and "MANUAL" in CREDENCIALES:
			_cred_activa = CREDENCIALES["MANUAL"]
			print(f"{E_LOCK} Usando llave MANUAL: '{_cred_activa[0]}'")

		# Atajo numérico: 99 → 192.168.1.99
		if entrada_usuario.isdigit() and 0 < int(entrada_usuario) < 255:
			prefijo = obtener_prefijo_red()
			print(f"{E_INFO} Subred detectada, tamos en: {prefijo}xxx")
			print(f"{E_INFO} Agrandando a {prefijo}{entrada_usuario}")
			# We do NOT append port here, so the next check will try both 7777 and 80
			entrada_usuario = f"{prefijo}{entrada_usuario}"

		entrada_custom = entrada_usuario

		# Check if input has http/https or a specific port
		if "://" in entrada_custom or (":" in entrada_custom and not entrada_custom.endswith("]")):
			url_candidata = normalizar_url_directorio(entrada_custom)
			if probar_conexion(url_candidata):
				url_base = url_candidata
		else:
			# Probar puertos por defecto
			url_base = buscar_url_activa(entrada_custom)

		if not url_base:
			print(f"{E_FALLO} No pude conectar a {entrada_usuario} en los puertos {PUERTOS_POR_DEFECTO}. Me rindo.")
			sys.exit(1)

	url_base, _ = despojar_auth_url(normalizar_url_directorio(url_base))
	url_actual = url_base

	# 6. Chequear Estado para Retomar
	estado = cargar_estado()
	if estado and estado.get("url_base") == url_base:
		last = estado.get("url_actual")
		if last and last != url_base:
			ruta = obtener_ruta_relativa(url_base, last)
			sel = ejecutar_fzf(
				[
					f"{E_PLAY} Seguir donde estaba: {ruta}",
					f"{E_CARPETA} Empezar de cero",
				],
				"¿Retomamos el mate?",
			)
			if sel and "Seguir" in sel:
				url_actual = normalizar_url_directorio(last)

	# Archivo temporal para la vista previa
	fd, archivo_preview = tempfile.mkstemp(prefix="mpv_preview_")
	os.close(fd)

	# Contador para detectar si el servidor murió
	fallos_consecutivos = 0

	try:
		while True:
			# Guardar estado en cada navegación
			guardar_estado(url_base, url_actual)

			# Construir URL de API
			api_url = construir_dufs_api_url(url_actual, modo_orden, orden)

			# Imprimir estado
			print(f"{E_BUSCAR} Olfateando pastito en: {url_actual}")

			data = obtener_json(api_url)

			# --- MANEJO DE ERRORES Y CAÍDA DEL SERVIDOR ---
			if not data or not isinstance(data, dict) or "paths" not in data:
				fallos_consecutivos += 1
				print(f"{E_FALLO} Pucha, no conecta (Intento {fallos_consecutivos}/{MAX_FALLOS_CONSECUTIVOS})")

				if fallos_consecutivos >= MAX_FALLOS_CONSECUTIVOS:
					print(f"\n{E_ALERTA} El servidor capotó de lo lindo.")
					print(f"{E_ATRAS} Saliendo para no quedar boyando. ¡Nos vimos!")
					sys.exit(1)

				time.sleep(2)
				continue

			# Si llegamos acá, la conexión fue exitosa, reseteamos contador
			fallos_consecutivos = 0
			# -----------------------------------------------

			# Dufs envía directamente 'allow_delete': true/false en el JSON.
			# Usamos eso que ya lo descargamos, sin peticiones extra.
			permite_borrar = data.get("allow_delete", False)

			# Preparar listas
			lineas_fzf = []
			mapa_vista_previa = []  # guarda (texto_preview, url_completa)

			# Helper para agregar item
			def agregar_item(
				texto_mostrar,
				texto_preview,
				url,
				_lineas=lineas_fzf,
				_mapa=mapa_vista_previa,
			):
				idx = len(_mapa)
				_lineas.append(f"{idx:04d} {texto_mostrar}")
				# Reemplazar saltos de línea literales para guardarlo en una linea
				_mapa.append(f"{texto_preview.replace(chr(10), chr(92) + 'n')}\t{url}")

			# Filtrar rutas
			rutas = data.get("paths", [])
			directorios = [
				r
				for r in rutas
				if r.get("path_type") in ["Dir", "SymlinkDir"] and (args.all or not r["name"].startswith("."))
			]
			archivos = [
				r
				for r in rutas
				if r.get("path_type") not in ["Dir", "SymlinkDir"] and (args.all or not r["name"].startswith("."))
			]

			# Ordenar carpetas por nombre explícitamente
			directorios.sort(key=lambda x: x.get("name", "").lower())

			# Procesar Directorios
			for item in directorios:
				nombre = item["name"]
				tamano = item.get("size")
				fecha = formatear_fecha(item.get("mtime"))
				nombre_codificado = urllib.parse.quote(nombre)

				mostrar = f"{E_CARPETA} {nombre}"
				preview = f"{E_CARPETA} Carpeta: {nombre}/\n{E_INFO} Bártulos: {tamano}\n📅 De cuando: {fecha}"

				# For directories, the URL is the navigation target
				agregar_item(mostrar, preview, f"DIR:{nombre_codificado}")

			# Guardar URLs reproducibles para "Sorprendeme"
			urls_reproducibles = []

			# Procesar Archivos
			for item in archivos:
				nombre = item["name"]
				ext = nombre.split(".")[-1].lower() if "." in nombre else ""

				# Determinar emoji
				emoji = E_ARCHIVO
				if ext in EXT_MULTIMEDIA["audio"]:
					emoji = E_MUSICA
				elif ext in EXT_MULTIMEDIA["image"]:
					emoji = E_IMG
				elif ext in EXT_MULTIMEDIA["video"]:
					emoji = E_ARCHIVO
				else:
					continue  # Saltar si no es multimedia

				tamano = formatear_tamano(item.get("size"))
				fecha = formatear_fecha(item.get("mtime"))
				nombre_codificado = urllib.parse.quote(nombre)

				mostrar = f"{emoji} {nombre}"
				preview = f"{emoji} Archivo: {nombre}\n{E_INFO} Peso: {tamano}\n📅 De cuando: {fecha}"

				# Full URL for playback usando unir_url
				url_completa = unir_url(url_actual, nombre_codificado)

				if _cred_activa:
					url_completa = _construir_url_con_auth(url_completa, *_cred_activa)

				agregar_item(mostrar, preview, url_completa)

				urls_reproducibles.append(url_completa)

			# Agregar opción Sorprendeme si hay varios archivos
			if len(urls_reproducibles) > 1:
				agregar_item(
					f"{DIM}{E_AZAR} Sorprendeme (a la marchanta){RESET}",
					f"{E_AZAR} Selección Random\n\nTocar algo al voleo entre los {len(urls_reproducibles)} de acá.",
					"RANDOM",
				)

			# Opción de alternar ordenamiento
			agregar_item(
				f"{DIM}🔄 Orden: {modo_orden.upper()} ({orden}) [Alt+S]{RESET}",
				f"Modo de ordenamiento actual: {modo_orden} ({orden})\n\nPresioná Enter o Alt+S para alternar entre Nombre, Fecha y Tamaño.",
				"TOGGLE_SORT",
			)

			# Opciones de Navegación
			agregar_item(
				f"{DIM}{E_ATRAS} Irse a dormir (Salir){RESET}",
				"Volver a la madriguera",
				"EXIT",
			)

			if url_actual != url_base:
				# Migas de pan (Breadcrumbs)
				rel = url_actual[len(url_base) :].strip("/")
				partes = [p for p in rel.split("/") if p]

				# 1. Costa Principal (Raíz)
				agregar_item(
					f"{DIM}{E_SUBIR} .. / Costa Principal/{RESET}",
					f"Ir a {url_base}",
					f"NAV:{url_base}",
				)

				# 2. Ancestros
				for i in range(len(partes) - 1):
					sub_ruta = "/".join(partes[: i + 1]) + "/"
					url_ancestro = unir_url(url_base, sub_ruta)
					nombre_ancestro = urllib.parse.unquote(partes[i])
					agregar_item(
						f"{DIM}{E_SUBIR} .. /{nombre_ancestro}/{RESET}",
						f"Ir a {url_ancestro}",
						f"NAV:{url_ancestro}",
					)

			# Escribir mapa de preview
			with open(archivo_preview, "w", encoding="utf-8") as f:
				f.write("\n".join(mapa_vista_previa))

			# Calcular ruta relativa canónica para el prompt
			ruta_prompt = obtener_ruta_relativa(url_base, url_actual)

			# --- Ejecución FZF ---
			# It splits by tab. If URL is present and not a DIR command, it runs mediainfo.
			cmd_preview = (
				f"line=$(sed -n $(({{n}}+1))p '{archivo_preview}'); "
				"IFS=$'\\t' read -r text url <<< \"$line\"; "
				'printf "%b\\n" "$text"; '
				'if [[ "$url" == http* ]]; then echo; sleep 1; mediainfo "$url" 2>/dev/null | sed "s/  \\+: /: /"; fi'
			)

			# Default: Right side (50%).
			# Alternative: If width < 100 columns, move to Top (40%).
			preview_layout = "right:50%:nowrap:nofollow,<100(up:40%:nowrap:nofollow)"

			# Indicador de auth en el prompt
			auth_indicator = f" {E_LOCK}" if _cred_activa else ""

			try:
				# Mandar input a fzf con bind para Alt+S
				resultado = subprocess.run(
					[
						"fzf",
						"--ansi",
						"--with-nth",
						"2..",
						"--cycle",
						"--bind=alt-s:print(TOGGLE_SORT)+accept",
						f"--prompt={E_BUSCAR}{auth_indicator} [{ruta_prompt}]> ",
						"--preview",
						cmd_preview,
						"--preview-window",
						preview_layout,
					],
					input="\n".join(lineas_fzf),
					capture_output=True,
					text=True,
					check=False,
				)

				eleccion = resultado.stdout.strip()

				if resultado.returncode != 0 or not eleccion:
					# Cancelado o vacío
					sys.exit(0)

				# Si se presionó Alt+S directo
				if eleccion == "TOGGLE_SORT":
					modo_orden = alternar_modo_orden(modo_orden)
					orden = obtener_direccion_orden(modo_orden, args.order)
					continue

				# Find the index of the choice to get the URL
				try:
					idx = int(eleccion.split(" ", 1)[0])
					_, accion_url = mapa_vista_previa[idx].split("\t")

					if accion_url == "TOGGLE_SORT":
						modo_orden = alternar_modo_orden(modo_orden)
						orden = obtener_direccion_orden(modo_orden, args.order)
						continue
					elif accion_url == "RANDOM":
						# Elegir archivo random
						if urls_reproducibles:
							objetivo = random.choice(urls_reproducibles)
							reproducir_media(cmd_reproductor, objetivo)
							menu_post_reproduccion(objetivo, permite_borrar)
					elif accion_url == "EXIT":
						print(f"\n{E_ATRAS} Me voy a la sombra, nos vemos...")
						sys.exit(0)
					elif accion_url.startswith("NAV:"):
						# Navegación Absoluta (Breadcrumbs)
						url_actual = normalizar_url_directorio(accion_url.split(":", 1)[1])
					elif accion_url.startswith("DIR:"):
						# Navegar Relativo de forma segura
						dir_codificado = accion_url.split(":", 1)[1]
						url_actual = unir_url(url_actual, f"{dir_codificado}/")
					else:
						# Reproducir
						reproducir_media(cmd_reproductor, accion_url)
						menu_post_reproduccion(accion_url, permite_borrar)
				except ValueError:
					pass

			except Exception as e:  # noqa: BLE001
				print(f"{E_FALLO} Se tildó el fzf: {e}")
				sys.exit(1)

			# Limpiar pantalla
			print("\033[H\033[2J", end="")

	finally:
		# Limpieza
		if os.path.exists(archivo_preview):
			os.remove(archivo_preview)


if __name__ == "__main__":
	try:
		main()
	except KeyboardInterrupt:
		print(f"\n{E_ATRAS} Nos re vimos...")
		sys.exit(0)
