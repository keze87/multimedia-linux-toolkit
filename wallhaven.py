#!/usr/bin/env python3
"""
wallhaven.py — Rotador y Descargador de Fondos de Pantalla del Carpincho.

Descarga automáticamente los mejores fondos de pantalla desde Wallhaven según filtros
de resolución y ratio, rota los fondos en el entorno de escritorio (KDE, GNOME, Sway, etc.),
descarga el clima local en formato ASCII, gestiona una lista negra y poda archivos antiguos.

Características:
  - Rotación periódica configurable con tiempo de espera e intervalo personalizable.
  - Filtrado por resolución mínima, aspect ratio y categorías (General, Anime, People).
  - Manejo de lista negra (tecla para descartar y no volver a ver un fondo).
  - Consulta automática del clima mediante wttr.in.

Uso:
  $ python3 wallhaven.py                     # Ejecuta el demonio de rotación continua
  $ python3 wallhaven.py --once              # Cambia el fondo una sola vez y sale
  $ python3 wallhaven.py --category anime    # Filtra por categoría
  $ python3 wallhaven.py --help              # Muestra todas las opciones de configuración
"""

import argparse
import atexit
import fcntl
import glob
import hashlib
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime

import requests

# --- ⚙️ CONFIGURACIÓN DEL QUILOMBO ⚙️ ---

# 📂 El aguantadero donde guardamos los jpgs
# Si tenés XDG_PICTURES_DIR joya, sino va a la home.
DIRECTORIO_BASE = os.environ.get("XDG_PICTURES_DIR", os.path.expanduser("~/Imágenes"))
AGUANTADERO_DE_WALLPAPERS = os.path.join(DIRECTORIO_BASE, "wallhaven")

# 😴 Tiempo para planchar la oreja entre cambios (en segundos)
TIEMPO_DE_SIESTA = 606

# 📚 Tope de archivos antes de empezar a revolear cosas viejas
TOPE_DE_COSO = 1234

# 🚫 Lista negra para los fondos que son un espanto
LISTA_NEGRA = os.path.join(AGUANTADERO_DE_WALLPAPERS, "out.txt")

from carpincho_paths import load_service_config

_WH_CFG = load_service_config("wallhaven")

# 🌦️ LINK DEL CLIMA (Versión texto ASCII limpio)
# Ojo con los espacios, mejor usar + o comas. Se lee de ~/.config/carpincho/wallhaven.json.
UBICACION = os.environ.get("WALLHAVEN_LOCATION", str(_WH_CFG.get("location") or ""))
# 0 = Solo actual, T = Sin colores de terminal ANSI, Q = Súper silencioso
LINK_DEL_CLIMA = f"https://wttr.in/{UBICACION}?2Fqm&lang=es"

# 🌐 La data para chamuyar a la API de Wallhaven
API_RESOLUCION = "atleast=2560x1600"
API_RATIO = "ratios=16x10,16x9"
API_RANGE = "topRange=3M"
API_SORT = "sorting=toplist"
API_KEY = os.environ.get("WALLHAVEN_API_KEY", str(_WH_CFG.get("api_key") or ""))

# Variable que va a pisar el argparse después
MODO_SEGURO = False

# --- 🏁 FIN DE LA CONFIGURACIÓN 🏁 ---

# 🧠 Variables globales para limpieza
RUTA_CLIMA_TEMPORAL = None
RUTA_FONDO_ENCHULADO = None
ARCHIVO_LOCK = None
RUTA_LOCK = os.path.join(tempfile.gettempdir(), ".wallhaven_argento.lock")

# 💾 Caché para el texto del clima (evitamos spam a wttr.in)
CACHE_CONDICION_CLIMA = {"texto": "", "timestamp": 0}

# ⏰ Evento para manejar la siesta interrumpible
ROMPER_LA_SIESTA = threading.Event()


def ansi_a_pango(texto_ansi):
	"""
	🎨 Traduce las secuencias de escape ANSI de 256 colores a etiquetas Pango.
	"""
	# Escapamos caracteres HTML que rompen Pango
	texto_ansi = texto_ansi.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

	resultado = []
	span_abierto = False

	# Envolvemos todo en texto blanco por defecto
	resultado.append('<span foreground="white">')

	# Dividimos el texto usando la estructura de escape ANSI
	partes = re.split(r"\x1b\[([0-9;]+)m", texto_ansi)

	for i in range(len(partes)):
		if i % 2 == 0:
			# Texto literal
			resultado.append(partes[i])
		else:
			# Código ANSI
			codigo = partes[i]

			# Reset de color
			if codigo == "0" or codigo == "0;0":
				if span_abierto:
					resultado.append("</span>")
					span_abierto = False

			# Color de 256 paletas (wttr.in usa mucho esto)
			elif codigo.startswith("38;5;"):
				if span_abierto:
					resultado.append("</span>")
				try:
					color_id = int(codigo.split(";")[2])

					# Matemática para pasar de ANSI 256 a Hex
					if color_id < 16:
						basicos = [
							"#000000",
							"#CD0000",
							"#00CD00",
							"#CDCD00",
							"#0000EE",
							"#CD00CD",
							"#00CDCD",
							"#E5E5E5",
							"#7F7F7F",
							"#FF0000",
							"#00FF00",
							"#FFFF00",
							"#5C5CFF",
							"#FF00FF",
							"#00FFFF",
							"#FFFFFF",
						]
						hex_c = basicos[color_id]
					elif color_id <= 231:
						c = color_id - 16
						r = (c // 36) * 51
						g = ((c % 36) // 6) * 51
						b = (c % 6) * 51
						hex_c = f"#{r:02x}{g:02x}{b:02x}"
					else:
						# Escala de grises
						val = (color_id - 232) * 10 + 8
						hex_c = f"#{val:02x}{val:02x}{val:02x}"

					resultado.append(f'<span foreground="{hex_c}">')
					span_abierto = True
				except (ValueError, IndexError):
					pass

			# Colores básicos (por si acaso)
			elif codigo in ["30", "31", "32", "33", "34", "35", "36", "37"]:
				if span_abierto:
					resultado.append("</span>")
				mapa_basicos = {
					"30": "#000000",
					"31": "#CD0000",
					"32": "#00CD00",
					"33": "#CDCD00",
					"34": "#0000EE",
					"35": "#CD00CD",
					"36": "#00CDCD",
					"37": "#E5E5E5",
				}
				resultado.append(f'<span foreground="{mapa_basicos[codigo]}">')
				span_abierto = True

	if span_abierto:
		resultado.append("</span>")

	resultado.append("</span>")  # Cierra el global blanco
	return "".join(resultado)


def chusmear_al_log(mensaje, prioridad="info"):
	"""
	🗣️ Le cuenta al systemd qué corno está pasando.
	"""
	if mensaje:
		if shutil.which("systemd-cat"):
			try:
				proceso = subprocess.Popen(
					["systemd-cat", "-t", "wallhaven", "-p", prioridad],
					stdin=subprocess.PIPE,
					text=True,
				)
				proceso.communicate(input=f"{mensaje} 🧉", timeout=5)
			except (OSError, subprocess.SubprocessError):
				pass
		# También lo tiramos por consola para ver qué onda si lo corrés a mano
		print(f"[{prioridad.upper()}] {mensaje} 🧉")


def despertar_al_toque(signum, frame):
	"""
	🧨 Manejador de señales. Si le pegan un grito (SIGUSR1), despierta al script.
	"""
	chusmear_al_log(
		f"¡Me chiflaron (Señal {signum})! Cortando la siesta para cambiar el fondo YA. ⚡",
		"notice",
	)
	ROMPER_LA_SIESTA.set()


def limpiar_mugre():
	"""
	🧹 Trap: Función que se ejecuta al salir para borrar archivos temporales.
	"""
	chusmear_al_log("Cerrando el boliche y limpiando la mugre... 🧹", "info")

	# 1. Borrar archivo del clima
	if RUTA_CLIMA_TEMPORAL and os.path.exists(RUTA_CLIMA_TEMPORAL):
		try:
			os.remove(RUTA_CLIMA_TEMPORAL)
			chusmear_al_log(f"Borrado temporal: {RUTA_CLIMA_TEMPORAL}")
		except OSError:
			pass

	# 2. Borrar fondo enchulado (el compuesto con clima)
	if RUTA_FONDO_ENCHULADO and os.path.exists(RUTA_FONDO_ENCHULADO):
		try:
			os.remove(RUTA_FONDO_ENCHULADO)
			chusmear_al_log(f"Borrado fondo enchulado: {RUTA_FONDO_ENCHULADO}")
		except OSError:
			pass

	# 3. Borrar lock file
	if ARCHIVO_LOCK is not None:
		try:
			ARCHIVO_LOCK.close()
		except OSError:
			pass

		if os.path.exists(RUTA_LOCK):
			try:
				os.remove(RUTA_LOCK)
				chusmear_al_log(f"Candado sacado: {RUTA_LOCK}")
			except OSError:
				pass


def manejar_salida_sistema(signum, frame):
	"""
	🛑 Maneja SIGTERM (cuando el sistema te quiere matar).
	"""
	chusmear_al_log("Recibí SIGTERM. Saliendo prolijamente...", "notice")
	sys.exit(0)  # Esto dispara atexit (limpiar_mugre)


def chequear_si_funca_todo():
	"""
	🛠️ Se fija si tenemos instaladas las herramientas necesarias o estamos al horno.
	"""
	falta_algo = False

	# Solo chequeamos las que llamamos por subprocess.
	# Curl, jq, shuf, realpath y wget ya no hacen falta porque usamos Python puro.
	dependencias_externas = ["pgrep", "systemd-cat"]

	# Chequeamos ImageMagick (puede ser magick o convert)
	if not (shutil.which("magick") or shutil.which("convert")):
		chusmear_al_log("¡Che, te falta ImageMagick! No podemos editar las fotos 🖼️", "emerg")
		falta_algo = True

	for herramienta in dependencias_externas:
		if not shutil.which(herramienta):
			chusmear_al_log(f"¡Falta la herramienta clave: {herramienta}! 💀", "emerg")
			falta_algo = True

	# Buscamos algún programa para poner el fondo
	pegadores_de_fondo = ["feh", "swaybg", "plasma-apply-wallpaperimage", "gsettings"]
	if not any(shutil.which(x) for x in pegadores_de_fondo):
		chusmear_al_log(
			"No encontré con qué poner el fondo (feh, swaybg...). ¿Estás en bolas? 🛁",
			"emerg",
		)
		falta_algo = True

	if falta_algo:
		chusmear_al_log("Faltan cosas, cerrame la 4. Nos vimos. 👋", "emerg")
		sys.exit(3)


def calcular_hash_archivo(ruta):
	"""
	🕵️‍♂️ Calcula el hash MD5 de un archivo para ver si es igual a otro.
	"""
	hash_md5 = hashlib.md5()
	try:
		with open(ruta, "rb") as f:
			# Leemos de a pedacitos por si el archivo es muy pesado
			for chunk in iter(lambda: f.read(4096), b""):
				hash_md5.update(chunk)
		return hash_md5.hexdigest()
	except OSError:
		return None


def limpiar_el_chiquero():
	"""
	🧹 Si juntamos mucha mugre, primero borramos duplicados por hash y después los más viejos.
	"""
	patron = os.path.join(AGUANTADERO_DE_WALLPAPERS, "*")
	archivos = [f for f in glob.glob(patron) if f.lower().endswith((".png", ".jpg", ".jpeg"))]
	cantidad = len(archivos)

	if cantidad > TOPE_DE_COSO:
		chusmear_al_log(f"¡Epa! Se llenó el rancho ({cantidad} > {TOPE_DE_COSO}). Buscando duplicados... 🕵️‍♂️")

		# Ordenamos por fecha de modificación (el más nuevo primero)
		# Así, si hay duplicados, mantenemos el más nuevo y borramos las copias viejas.
		archivos.sort(key=os.path.getmtime, reverse=True)

		hashes_vistos = set()
		archivos_unicos = []
		duplicados_borrados = 0

		# 1. Búsqueda y eliminación de duplicados
		for archivo in archivos:
			h = calcular_hash_archivo(archivo)
			if h:
				if h in hashes_vistos:
					try:
						os.remove(archivo)
						duplicados_borrados += 1
					except OSError as e:
						chusmear_al_log(f"No pude borrar duplicado {archivo}: {e}", "warning")
				else:
					hashes_vistos.add(h)
					archivos_unicos.append(archivo)
			else:
				# Si no pudimos calcular el hash, lo dejamos por las dudas
				archivos_unicos.append(archivo)

		if duplicados_borrados > 0:
			chusmear_al_log(f"Limpié {duplicados_borrados} archivos duplicados. 👯‍♂️")

		# Recalculamos cuántos quedan
		cantidad = len(archivos_unicos)

		# 2. Si todavía sobran, borramos los más viejos (usando la lista ya filtrada y ordenada)
		# La lista 'archivos_unicos' está ordenada del más nuevo al más viejo.
		# Por ende, los últimos de la lista son los más viejos.
		if cantidad > TOPE_DE_COSO:
			sobran = cantidad - TOPE_DE_COSO
			chusmear_al_log(f"Todavía estamos pasados. Borrando los {sobran} más viejos. 👴")

			# Como están ordenados NEW -> OLD, borramos desde el final (los viejos)
			for i in range(sobran):
				# Indice desde el final hacia atrás
				archivo_a_borrar = archivos_unicos[-(i + 1)]
				try:
					os.remove(archivo_a_borrar)
				except OSError as e:
					chusmear_al_log(f"No pude borrar {archivo_a_borrar}: {e}", "warning")


def chusmear_el_ambiente():
	"""
	🌥️ Se fija si es de noche o si está lloviendo para tunear la búsqueda.
	Devuelve una LISTA de keywords para Wallhaven (ej: ["rain", "storm"]) y un booleano 'evitar_brillo'.
	Usa caché para no spamear wttr.in.
	"""
	keywords = []
	evitar_brillo = False

	# 1. ¿Es de noche? (Entre las 20hs y las 7hs)
	hora = datetime.now(UTC).astimezone().hour
	es_noche = hora < 7 or hora > 20

	if es_noche:
		keywords.extend(["night", "dark", "cityscape"])
		evitar_brillo = True
		chusmear_al_log("Se hizo de noche, vamos con algo oscuro. 🌙")

	# 2. ¿Cómo está el clima?
	condicion = ""
	ahora = time.time()
	tiempo_cache = 1800  # 30 minutos en segundos

	# Verificamos caché
	if CACHE_CONDICION_CLIMA["texto"] and (ahora - CACHE_CONDICION_CLIMA["timestamp"]) < tiempo_cache:
		condicion = CACHE_CONDICION_CLIMA["texto"]
		# chusmear_al_log(f"Usando clima cacheado: {condicion}")
	else:
		try:
			# Pedimos el clima en formato texto (%C = condición)
			# Usamos timeout corto para no colgar
			url_txt = f"https://wttr.in/{UBICACION}?format=%C"
			r = requests.get(url_txt, timeout=5)
			if r.status_code == 200:
				condicion = r.text.strip().lower()
				# Actualizamos caché
				CACHE_CONDICION_CLIMA["texto"] = condicion
				CACHE_CONDICION_CLIMA["timestamp"] = ahora
				chusmear_al_log(f"Clima actualizado desde API de wttr.in: {condicion}")
		except requests.RequestException as e:
			chusmear_al_log(f"No pude ver el cielo (error clima wttr.in): {e}", "warning")
			# Si falla la red, usamos el último conocido si existe
			if CACHE_CONDICION_CLIMA["texto"]:
				condicion = CACHE_CONDICION_CLIMA["texto"]

	# Lógica climática
	if "rain" in condicion or "drizzle" in condicion or "storm" in condicion or "shower" in condicion:
		keywords = ["rain", "storm", "moody"]
		chusmear_al_log(f"Está lloviendo ({condicion}), sale wallpaper melancólico. ☔")
	elif ("clear" in condicion or "sunny" in condicion) and not es_noche:
		keywords.extend(["nature", "sun", "bright", "landscape"])
		chusmear_al_log(f"Está lindo el día ({condicion}), sale algo brillante. ☀️")

	return keywords, evitar_brillo


def es_muy_brillante(ruta_imagen):
	"""
	💡 Usa ImageMagick para ver si una imagen te quema la retina (brillo promedio > 0.6).
	"""
	cmd_magick = shutil.which("magick") or shutil.which("convert")
	cmd_identify = f"{cmd_magick} identify" if shutil.which("magick") else "identify"

	try:
		# %[fx:mean] devuelve el brillo promedio de 0 a 1
		res = subprocess.check_output(
			f'{cmd_identify} -format "%[fx:mean]" "{ruta_imagen}"',
			shell=True,
			text=True,
		)
		brillo = float(res.strip())
		return brillo > 0.6
	except (subprocess.SubprocessError, OSError, ValueError):
		return False  # Ante la duda, no es brillante


def manguear_wallhaven():
	"""
	📡 Se conecta a la API y pide data fresca CON CONTEXTO.
	Elige UN tag al azar del contexto para simular un "OR" y no restringir tanto.
	"""
	# Analizamos el contexto antes de pedir
	lista_tags, _ = chusmear_el_ambiente()

	pagina_random = random.randint(1, 4)
	url_base = "https://wallhaven.cc/api/v1/search"

	# Construimos las partes base de la query (SIN página, la decidimos abajo)
	base_params = [API_RESOLUCION, API_RATIO, API_RANGE, API_SORT]

	# Lista de intentos: [Tag Random del Contexto, Sin Query]
	intentos = []

	if lista_tags:
		# ELEGIMOS SOLO UNO al azar. Esto evita el problema de "AND" estricto.
		tag_elegido = random.choice(lista_tags)
		intentos.append(tag_elegido)

	# Intento final: Sin contexto (fallback total)
	intentos.append(None)

	for q in intentos:
		query_parts = base_params.copy()

		if q:
			# Si hay tag, FORZAMOS PÁGINA 1 para asegurar relevancia y cantidad
			query_parts.append("page=1")

			# Reemplazamos espacios por + (por si el tag tiene espacios, ej: "cyber punk")
			query_parts.append(f"q={q.replace(' ', '+')}")
			mensaje_log = f"Consultando API de Wallhaven con filtro simple (pág 1): '{q}'"
		else:
			# Si es fallback (sin filtros), usamos página random para variar y no aburrir
			query_parts.append(f"page={pagina_random}")
			mensaje_log = f"Consultando API de Wallhaven sin filtros de clima (fallback, pág {pagina_random})"

		query = "&".join(query_parts)
		url_final = f"{url_base}?{query}"

		try:
			chusmear_al_log(f"{mensaje_log} -> {url_final}")
			respuesta = requests.get(url_final, timeout=10)
			respuesta.raise_for_status()
			items = respuesta.json().get("data", [])

			if items:
				chusmear_al_log(f"¡Encontré {len(items)} fondos en Wallhaven! Joya. 🤙")
				return [(item.get("id"), item.get("path")) for item in items]

			chusmear_al_log(
				"La API de Wallhaven devolvió 0 resultados con este filtro. Probando el siguiente... 📉",
				"warning",
			)

		except requests.RequestException as e:
			chusmear_al_log(f"Error conectando con API de Wallhaven: {e}", "warning")
			# Si hay error de conexión, probablemente falle el siguiente también, pero intentamos.

	chusmear_al_log(
		"Me rendí con Wallhaven: la API de wallhaven.cc no largó nada ni siquiera sin filtros (posible caída o mantenimiento). 💀",
		"warning",
	)
	return None


def elegir_wallpaper_de_internet():
	"""
	🌐 Elige uno de la API, si no lo tenemos lo baja.
	"""
	datos = manguear_wallhaven()
	if not datos:
		return False

	# Elegimos uno al voleo
	id_imagen, url_imagen = random.choice(datos)

	if not id_imagen or not url_imagen:
		chusmear_al_log(f"Vino fallada la data de Wallhaven: {id_imagen} / {url_imagen}", "warning")
		return False

	# Nos fijamos si ya lo tenemos en el aguantadero
	archivos_existentes = glob.glob(os.path.join(AGUANTADERO_DE_WALLPAPERS, f"*{id_imagen}*"))

	archivo_final = ""

	if archivos_existentes:
		archivo_final = archivos_existentes[0]
		# Ya está en casa
	else:
		# A descargar se ha dicho
		try:
			fd, ruta_temporal = tempfile.mkstemp(prefix=f"{id_imagen}.", dir="/tmp")
			os.close(fd)  # Cerramos el descriptor, solo queremos la ruta

			# Usamos wget como en el original, o requests. Vamos con requests pa' ser modernos
			# Pero el script original usaba wget -q.
			respuesta_img = requests.get(url_imagen, stream=True, timeout=20)
			if respuesta_img.status_code == 200:
				with open(ruta_temporal, "wb") as f:
					shutil.copyfileobj(respuesta_img.raw, f)

				nombre_archivo = os.path.basename(url_imagen)
				archivo_destino = os.path.join(AGUANTADERO_DE_WALLPAPERS, nombre_archivo)

				shutil.move(ruta_temporal, archivo_destino)
				archivo_final = archivo_destino
				chusmear_al_log(f"Bajamos mercadería fresca de Wallhaven: {url_imagen} 📥")
			else:
				chusmear_al_log(
					f"Falló la descarga desde Wallhaven, código HTTP {respuesta_img.status_code}. 🚫",
					"warning",
				)
				os.remove(ruta_temporal)
				return False
		except (requests.RequestException, OSError) as e:
			chusmear_al_log(f"Se rompió todo bajando la imagen de Wallhaven: {e}", "warning")
			return False

	if archivo_final:
		chusmear_al_log(f"Salió sorteado (API Wallhaven): {id_imagen} -> {archivo_final} 🎉")
		estampar_el_fondo(archivo_final)
		return True

	return False


def manotear_uno_del_cajon():
	"""
	📂 Agarra un fondo random que ya tengamos guardado.
	Si el ambiente pide oscuridad, tratamos de evitar los brillantes.
	"""
	candidatos_brutos = []

	# Los de 'safe' sirven SIEMPRE (son SFW), así que los metemos a la bolsa
	patron_seguro = os.path.join(AGUANTADERO_DE_WALLPAPERS, "safe", "*")
	candidatos_brutos.extend(glob.glob(patron_seguro))

	# Si NO estamos en modo seguro, le sumamos los fondos de la carpeta principal
	if not MODO_SEGURO:
		patron_general = os.path.join(AGUANTADERO_DE_WALLPAPERS, "*")
		candidatos_brutos.extend(glob.glob(patron_general))

	# Filtramos la resaca: nos quedamos solo con archivos de imagen posta
	# (el isfile evita que intente cargar la carpeta 'safe' como si fuera una foto)
	candidatos = [f for f in candidatos_brutos if os.path.isfile(f) and f.lower().endswith((".png", ".jpg", ".jpeg"))]

	if not candidatos:
		if MODO_SEGURO:
			chusmear_al_log(
				"El cajón seguro está vacío. Meté fotos SFW en la carpeta 'safe'. 🤷‍♂️",
				"warning",
			)
		else:
			chusmear_al_log("El cajón está vacío, no hay fondos locales. 🤷‍♂️", "warning")
		return False

	# Chequeamos contexto para ver si tenemos que filtrar
	_, evitar_brillo = chusmear_el_ambiente()

	# Intentamos hasta 3 veces encontrar uno adecuado
	intentos = 3
	while intentos > 0:
		elegido = random.choice(candidatos)

		# Si hay que evitar brillo, lo medimos
		if evitar_brillo and es_muy_brillante(elegido):
			chusmear_al_log(f"El fondo {os.path.basename(elegido)} es muy brillante para ahora. Buscando otro... 🕶️")
			intentos -= 1
			continue  # Probamos otro

		# Si llegamos acá, sirve
		chusmear_al_log(f"Salió sorteado (Local): {elegido} 🎲")
		return elegido

	# Si fallamos 3 veces, devolvemos el último que agarramos
	return elegido


def intentar_con_local():
	"""
	🔄 Wrapper para intentar usar local, si falla devuelve False.
	"""
	archivo = manotear_uno_del_cajon()
	if archivo:
		estampar_el_fondo(archivo)
		return True

	chusmear_al_log("No pudimos usar local, vamos a tener que salir a buscar afuera.")
	return False


def enchular_con_el_clima(imagen_entrada):
	"""
	🌤️ Le pega el pronóstico arriba del fondo usando ImageMagick.
	Descarga el texto ASCII, lo limpia, lo renderiza en HD y lo estampa.
	"""
	global RUTA_CLIMA_TEMPORAL, RUTA_FONDO_ENCHULADO

	if RUTA_CLIMA_TEMPORAL is None or not os.path.exists(RUTA_CLIMA_TEMPORAL):
		fd_clima, RUTA_CLIMA_TEMPORAL = tempfile.mkstemp(suffix=".png", prefix="clima_")
		os.close(fd_clima)

	archivo_clima = RUTA_CLIMA_TEMPORAL

	if RUTA_FONDO_ENCHULADO and os.path.exists(RUTA_FONDO_ENCHULADO):
		try:
			os.remove(RUTA_FONDO_ENCHULADO)
		except OSError:
			pass

	fd_salida, imagen_salida = tempfile.mkstemp(suffix=".png", prefix="fondo_enchulado_")
	os.close(fd_salida)
	RUTA_FONDO_ENCHULADO = imagen_salida

	hay_que_bajar = False

	if os.path.getsize(archivo_clima) == 0:
		hay_que_bajar = True
	else:
		edad = time.time() - os.path.getmtime(archivo_clima)
		if edad > 3600:
			hay_que_bajar = True

	cmd_magick = shutil.which("magick") or shutil.which("convert")

	# 5. Bajar y renderizar el texto si hace falta
	if hay_que_bajar:
		chusmear_al_log("Actualizando el pronóstico en texto ASCII plano desde wttr.in... ⛈️", "info")
		max_intentos = 3
		for intento in range(max_intentos):
			try:
				respuesta_clima = requests.get(
					LINK_DEL_CLIMA,
					headers={"User-Agent": "curl/7.81.0"},
					timeout=15,
				)

				if respuesta_clima.status_code == 200:
					texto_crudo = respuesta_clima.text
					lineas = texto_crudo.splitlines()

					# Filtramos la basura (el título y líneas vacías en los extremos)
					# if lineas and ("Weather" in lineas[0] or "Reporte" in lineas[0]):
					# 	lineas = lineas[1:]
					# while lineas and not lineas[0].strip():
					# 	lineas.pop(0)
					# while lineas and not lineas[-1].strip():
					# 	lineas.pop()

					lineas = lineas[1:]  # Sacamos la primera línea que suele ser el título (ej: "Ciudad")
					texto_limpio = "\n".join(lineas)

					# 🪄 PASAMOS EL TEXTO CON ANSI POR LA LICUADORA DE PANGO
					texto_pango = ansi_a_pango(texto_limpio)

					# 2. Limpiamos el ANSI para poder medir bien los caracteres
					texto_sin_ansi = re.sub(r"\x1b\[[0-9;]*m", "", texto_limpio)

					# 3. Armamos la máscara SOLO para la tabla de pronóstico
					# Buscamos los caracteres Unicode que wttr.in usa para dibujar las tablas
					caracteres_tabla = "┌┬┐├┼┤└┴┘─│"
					lineas_mascara = []

					for linea in texto_sin_ansi.splitlines():
						if not linea.strip():
							# Si la línea está vacía o son puros espacios, la dejamos así
							lineas_mascara.append(linea)
						elif any(c in linea for c in caracteres_tabla):
							# Si tiene borde de tabla, rellenamos bloque entero (desde donde empieza hasta donde termina)
							inicio = len(linea) - len(linea.lstrip())
							fin = len(linea.rstrip())

							# Mantenemos la sangría izquierda, y desde el primer hasta el último
							# caracter lo reemplazamos TODO (incluyendo espacios internos) por █
							linea_rellena = linea[:inicio] + ("█" * (fin - inicio))
							lineas_mascara.append(linea_rellena)
						else:
							# Si es el solcito o el texto de "Ubicación...", lo reemplazamos por espacios vacíos
							# para mantener la alineación pero sin generar ninguna sombra o máscara.
							lineas_mascara.append(" " * len(linea))

					texto_mascara = "\n".join(lineas_mascara)

					# 4. La envolvemos en negro para la capa de fondo
					texto_mascara_pango = f'<span foreground="#000000">{texto_mascara}</span>'

					# Guardamos ambos
					fd_txt, ruta_txt = tempfile.mkstemp(suffix=".txt", prefix="clima_txt_")
					with os.fdopen(fd_txt, "w", encoding="utf-8") as f:
						f.write(texto_pango)

					fd_mask, ruta_mask = tempfile.mkstemp(suffix=".txt", prefix="clima_txt_")
					with os.fdopen(fd_mask, "w", encoding="utf-8") as f:
						f.write(texto_mascara_pango)

					# 3. Renderizamos ambos y los superponemos
					subprocess.run(
						[
							cmd_magick,
							"-background",
							"rgba(0,0,0,0)",  # Fondo transparente
							"-font",
							"/usr/share/fonts/TTF/CaskaydiaCoveNerdFontMono-ExtraLight.ttf",
							"-pointsize",
							"24",  # Tamaño del texto
							"-interline-spacing",
							"-8",  # Ajuste fino del espacio entre líneas
							# Capa de fondo (tu máscara)
							"(",
							f"pango:@{ruta_mask}",
							"-colorspace",
							"sRGB",
							"-alpha",
							"set",
							"-channel",
							"A",
							"-evaluate",
							"multiply",
							"0.2",
							"+channel",
							"-blur",
							"0x2",
							")",
							# Capa de frente (el texto posta)
							"(",
							f"pango:@{ruta_txt}",
							")",
							"-composite",  # Superponemos
							# --- MAGIA DE LA SOMBRA PARA QUE RESALTE SOBRE CUALQUIER FONDO ---
							"(",
							"+clone",
							"-background",
							"black",
							"-shadow",
							"100x3+4+4",
							")",
							"+swap",
							"-background",
							"rgba(0,0,0,0)",
							"-layers",
							"merge",
							"+repage",
							"-bordercolor",
							"rgba(0,0,0,0)",
							"-border",
							"20x20",  # Padding
							archivo_clima,
						],
						check=True,
					)

					# Limpiamos
					os.remove(ruta_txt)
					os.remove(ruta_mask)
					break
				else:
					chusmear_al_log(
						f"El servicio de clima wttr.in tiró error HTTP {respuesta_clima.status_code}.", "warning"
					)
			except requests.RequestException as e:
				chusmear_al_log(f"Se cortó la conexión bajando el clima desde wttr.in: {e}", "warning")

			if intento < max_intentos - 1:
				time.sleep(2)

	# 6. Procesamiento Mágico (Recorte y Estampado)
	if os.path.exists(archivo_clima) and os.path.getsize(archivo_clima) > 0:
		cmd_identify = f"{cmd_magick} identify" if shutil.which("magick") else "identify"

		try:
			# Obtener dimensiones
			res = subprocess.check_output(
				f'{cmd_identify} -format "%w %h" "{imagen_entrada}"',
				shell=True,
				text=True,
			)
			w, h = map(float, res.strip().split())

			# Calculamos recorte 16:10 (ratio 1.6)
			ratio = 1.6
			if (w / h) > ratio:
				nuevo_w, nuevo_h = h * ratio, h
			else:
				nuevo_w, nuevo_h = w, w / ratio

			crop_geo = f"{int(nuevo_w)}x{int(nuevo_h)}"

			# Calculamos el ancho final del wallpaper tras escalarlo a 1600 de alto
			ancho_final_wallpaper = nuevo_w * (1600 / nuevo_h)

			# El widget del clima ocupará como MÁXIMO la mitad del ancho de la pantalla
			limite_ancho_clima = int(ancho_final_wallpaper * 0.5)

			chusmear_al_log(
				f"Recortando a {crop_geo} (16:10) para que quede joya y ajustando widget a max {limite_ancho_clima}px ✂️",
				"info",
			)

			# Como el archivo_clima ya tiene fondo y alpha (lo hicimos en el paso anterior),
			# el comando de composición queda mucho más limpio.
			comando_final = [
				cmd_magick,
				# Capa 1: Fondo recortado y rescalado
				"(",
				imagen_entrada,
				"-gravity",
				"center",
				"-crop",
				f"{crop_geo}+0+0",
				"+repage",
				"-resize",
				"x1600",
				")",
				# Capa 2: Clima restringido al 50% del ancho
				"(",
				archivo_clima,
				"-resize",
				f"{limite_ancho_clima}x>",  # El '>' evita que se agrande si ya es chiquito
				")",
				# Fusionamos
				"-gravity",
				"NorthEast",
				"-geometry",
				"+50+50",
				"-composite",
				imagen_salida,
			]

			subprocess.run(comando_final, check=True)

			if os.path.exists(imagen_salida) and os.path.getsize(imagen_salida) > 0:
				return imagen_salida

		except (subprocess.SubprocessError, OSError, ValueError) as e:
			chusmear_al_log(f"Falló el enchulado con ImageMagick: {e} 🖍️", "error")

	return imagen_entrada


def estampar_el_fondo(ruta_original):
	"""
	🖼️ Se fija qué escritorio usás y te clava el fondo.
	VERSION CORREGIDA: Soporte LXQt nativo y espera activa para Plasma.
	"""
	nombre_archivo = os.path.basename(ruta_original)

	# Chequeamos lista negra
	if os.path.exists(LISTA_NEGRA):
		with open(LISTA_NEGRA, "r") as f:
			bloqueados = f.read().splitlines()
		if nombre_archivo in bloqueados:
			chusmear_al_log(f"Este está prohibido ({nombre_archivo}). Buscando otro... 🚫")
			intentar_con_local()
			return

	# Intentamos ponerle el clima
	fondo_final = enchular_con_el_clima(ruta_original)
	ruta_absoluta = os.path.abspath(fondo_final)

	chusmear_al_log(f"Planchando fondo: {fondo_final} 🔨")

	# Función auxiliar para chequear procesos
	def corre_proceso(nombre):
		try:
			subprocess.check_call(
				["pgrep", "-f" if " " in nombre else "-x", nombre],
				stdout=subprocess.DEVNULL,
			)
			return True
		except subprocess.CalledProcessError:
			return False

	# --- LÓGICA DE DETECCIÓN ---

	# 1. KDE PLASMA (Wayland o X11)
	if corre_proceso("startplasma") or corre_proceso("plasmashell"):
		chusmear_al_log("Entorno: KDE Plasma 🐉")

		# Espera activa: Si plasmashell no arrancó, esperamos hasta 10 seg
		intentos_espera = 0
		while not corre_proceso("plasmashell") and intentos_espera < 10:
			time.sleep(1)
			intentos_espera += 1

		# Intento 1: Herramienta nativa (Ideal para Plasma 5.20+ y 6)
		if shutil.which("plasma-apply-wallpaperimage"):
			try:
				res = subprocess.run(
					["plasma-apply-wallpaperimage", ruta_absoluta],
					capture_output=True,
					text=True,
					check=False,
				)
				if res.returncode == 0:
					return  # Éxito
				else:
					chusmear_al_log(f"Falló herramienta nativa: {res.stderr}", "warning")
			except (subprocess.SubprocessError, OSError) as e:
				chusmear_al_log(f"Error ejecutando herramienta nativa: {e}", "error")

		# Intento 2: DBus (Fallback)
		script_js = f"""
		var allDesktops = desktops();
		for (i=0;i<allDesktops.length;i++) {{
			d = allDesktops[i];
			d.wallpaperPlugin = "org.kde.image";
			d.currentConfigGroup = Array("Wallpaper", "org.kde.image", "General");
			d.writeConfig("Image", "file://{ruta_absoluta}");
		}}
		"""
		subprocess.run(
			[
				"dbus-send",
				"--session",
				"--dest=org.kde.plasmashell",
				"--type=method_call",
				"/PlasmaShell",
				"org.kde.PlasmaShell.evaluateScript",
				f"string:{script_js}",
			],
			check=False,
		)

	# 2. LXQt (Nativo)
	elif corre_proceso("lxqt-session"):
		chusmear_al_log("Entorno: LXQt 🐦")
		# LXQt usa pcmanfm-qt para el fondo. No matamos nada, lo usamos bien.
		if shutil.which("pcmanfm-qt"):
			subprocess.run(
				[
					"pcmanfm-qt",
					"--set-wallpaper",
					ruta_absoluta,
					"--wallpaper-mode=stretch",
				],
				check=False,
			)
		else:
			# Fallback si usan LXQt sin iconos de escritorio
			subprocess.run(["feh", "--no-fehbg", "--bg-fill", fondo_final], check=False)

	# 3. Wayland Tiling (Sway / Hyprland)
	elif corre_proceso("Hyprland") or corre_proceso("sway"):
		chusmear_al_log("Entorno: Wayland Tiling 🌊")
		subprocess.run("killall swaybg 2>/dev/null || true", shell=True, check=False)
		subprocess.Popen(["swaybg", "-m", "fit", "-i", fondo_final])

	# 4. GNOME
	elif corre_proceso("gnome-shell"):
		chusmear_al_log("Entorno: GNOME 👣")
		uri = f"file://{ruta_absoluta}"
		subprocess.run(
			[
				"gsettings",
				"set",
				"org.gnome.desktop.background",
				"picture-uri-dark",
				uri,
			],
			check=False,
		)
		subprocess.run(
			["gsettings", "set", "org.gnome.desktop.background", "picture-uri", uri],
			check=False,
		)

	# 5. i3 / Openbox / X11 Genérico (Solo si NO es LXQt ni Plasma)
	elif corre_proceso("i3") or corre_proceso("openbox") or corre_proceso("icewm") or corre_proceso("Xorg"):
		chusmear_al_log("Entorno: X11 WM (i3/Openbox) 🐧")
		subprocess.run(["feh", "--no-fehbg", "--bg-fill", fondo_final], check=False)

	else:
		chusmear_al_log("No detecté ningún entorno conocido. No hago nada. 🤷‍♂️", "warning")


def asegurar_el_rancho():
	"""
	🔐 Pone un candado (lock file) para que no se nos metan dos scripts al mismo tiempo.
	Es más seguro que andar mirando el PID como un policía.
	"""
	global ARCHIVO_LOCK
	# Abrimos el archivo (lo crea si no existe)
	archivo_lock = open(RUTA_LOCK, "w")  # noqa: SIM115
	try:
		# LOCK_EX: Candado exclusivo (solo uno puede tenerlo)
		# LOCK_NB: Non-Blocking (si está ocupado, tira error en vez de colgarse esperando)
		fcntl.lockf(archivo_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
		# Escribimos el PID por si queremos chusmear quién lo tiene
		archivo_lock.write(str(os.getpid()))
		archivo_lock.flush()

		# Guardamos en la variable global para poder cerrarlo en la limpieza
		ARCHIVO_LOCK = archivo_lock

		# ¡OJO AL PIOJO! Retornamos el archivo para que no se cierre.
		return archivo_lock
	except OSError:
		try:
			archivo_lock.close()
		except OSError:
			pass
		chusmear_al_log(
			"⚠️ ¡Che, pará! Ya hay otra instancia corriendo. No me voy a pisar las sábanas. Me fui.",
			"warning",
		)
		sys.exit(2)


def arrancar_la_fiesta():
	"""
	🚀 Función principal. El loop infinito de la alegría.
	"""
	time.sleep(1)
	chequear_si_funca_todo()

	# REGISTROS DE LIMPIEZA
	atexit.register(limpiar_mugre)
	signal.signal(signal.SIGTERM, manejar_salida_sistema)
	signal.signal(signal.SIGUSR1, despertar_al_toque)

	# BLOQUEO: Nos aseguramos de ser los únicos en la fiesta
	el_candado = asegurar_el_rancho()

	# Usamos la variable para que el linter no llore y para confirmar el lock
	chusmear_al_log(f"Candado puesto (fd: {el_candado.fileno()}) 🔒")
	chusmear_al_log(f"Escuchando señal SIGUSR1 (kill -10 {os.getpid()}) para cambio manual 👂")

	if not os.path.exists(AGUANTADERO_DE_WALLPAPERS):
		os.makedirs(AGUANTADERO_DE_WALLPAPERS)

	os.chdir(AGUANTADERO_DE_WALLPAPERS)
	chusmear_al_log(f"Arrancamos en {AGUANTADERO_DE_WALLPAPERS} 🏠")

	# Determinar arranque: ¿Tenemos fotos o estamos secos?
	# 0 = local, 1 = api
	usar_api = False
	archivos_locales = glob.glob("*.jpg") + glob.glob("*.png")

	# Si estamos en modo seguro, JAMÁS arrancamos usando la API
	if not archivos_locales and not MODO_SEGURO:
		chusmear_al_log("No hay ni un archivo local. A chupar wifi. 📡")
		usar_api = True

	# Bucle infinito mientras haya entorno gráfico
	# Chequeamos si corre alguno de los grandes
	while True:
		# Check rápido de GUI
		hay_gui = (
			subprocess.run(
				"pgrep Xorg || pgrep Hyprland || pgrep sway || pgrep gnome-shell || pgrep startplasma",
				shell=True,
				stdout=subprocess.DEVNULL,
				check=False,
			).returncode
			== 0
		)

		if not hay_gui:
			chusmear_al_log("Se cortó la gráfica. Nos vimos. 👋")
			break

		# limpiar_el_chiquero()

		# --- LÓGICA DE MODO SEGURO ---
		if MODO_SEGURO:
			intentar_con_local()
		else:
			# --- LÓGICA ORIGINAL ALTERNADA ---
			if not usar_api:
				# Toca local
				if not intentar_con_local():
					# Falló local, cambiamos a API al toque
					usar_api = True
					continue
				# Si salió bien, la próxima toca API
				usar_api = True
			else:
				# Toca API
				if not elegir_wallpaper_de_internet():
					# Falló internet, volvemos a lo seguro
					usar_api = False
					continue
				# Si salió bien, la próxima toca local
				usar_api = False

		# Esperamos el tiempo o a que nos despierten (si la señal llega, se destraba el wait)
		ROMPER_LA_SIESTA.wait(TIEMPO_DE_SIESTA)
		ROMPER_LA_SIESTA.clear()  # Reseteamos para la próxima


if __name__ == "__main__":
	# Parseamos la terminal como campeones
	parser = argparse.ArgumentParser(
		description="🦫 Rotador de Fondos del Carpincho — El script más picante para rotar fondos de pantalla 🧉 🇦🇷"
	)
	parser.add_argument(
		"--safe",
		action="store_true",
		help="Desactiva la API y usa solo fondos locales de la carpeta /safe/",
	)
	args = parser.parse_args()

	# Seteamos la variable global
	MODO_SEGURO = args.safe

	if MODO_SEGURO:
		chusmear_al_log("¡Modo Seguro ACTIVADO! Solo fondos locales tranquilos. 🛡️")

	try:
		arrancar_la_fiesta()
	except KeyboardInterrupt:
		chusmear_al_log("Me cortaron el rostro (Ctrl+C). Chau. 🔌")
