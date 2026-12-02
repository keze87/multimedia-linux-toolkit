#!/usr/bin/env python3
"""
musictom4a.py — Convertidor de Música a M4A del Carpincho.

Aplicación de escritorio en PyQt6 para convertir y normalizar bibliotecas de audio (FLAC, WAV,
MP3, OPUS, etc.) a archivos M4A (AAC optimizado), MP3 u Opus, incrustando carátulas en JPEG
(attached_pic), metadatos ID3/MP4, letras sincronizadas y nombres basados en huellas acústicas.

Características:
  - Conversión a M4A/AAC con bitrate configurable (o modo passthrough si el origen ya es M4A).
  - Modo Auto Passthrough: los FLAC salen como FLAC y los M4A como M4A sin reencodear, y el resto se pasa a M4A.
  - Nombres deterministas basados en huella acústica (fpcalc) y CRC32 para evitar colisiones.
  - Extracción y redimensionado de carátulas de álbum (original o escala personalizada).
  - Detección e incrustación de letras sincronizadas (archivos .lrc o .ass en la misma carpeta).
  - Cola de procesamiento por lotes con barra de progreso y registros visuales.

Uso:
  $ python3 musictom4a.py                    # Inicia la interfaz gráfica
  $ python3 musictom4a.py /ruta/a/musica     # Inicia con directorio precargado
"""

try:
	import mutagen

	MUTAGEN_DISPONIBLE = True
except ImportError:
	MUTAGEN_DISPONIBLE = False

import hashlib
import json
import os
import random
import re
import shutil
import string
import subprocess
import sys
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PyQt6.QtCore import (
	Qt,
	QThread,
	pyqtSignal,
)
from PyQt6.QtGui import QFont, QIcon, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
	QApplication,
	QCheckBox,
	QComboBox,
	QFileDialog,
	QHBoxLayout,
	QLabel,
	QLineEdit,
	QMainWindow,
	QMessageBox,
	QProgressBar,
	QPushButton,
	QSizePolicy,
	QSpinBox,
	QTextEdit,
	QToolButton,
	QVBoxLayout,
	QWidget,
)

# 🎨 CONSTANTES DE EMOJIS Y FORMATO
EXTS_AUDIO_SOPORTADAS = (".m4a", ".flac", ".mp3", ".wav", ".opus", ".ogg", ".wma", ".aac")
SEPARADOR_ARCHIVO = " ~~ "
TAMANO_FASE = 1000

E_MUSICA = "🎵"
E_ARCHIVO = "📄"
E_CONVERTIR = "🔄"
E_GUARDAR = "💾"
E_ERROR = "❌"
E_ALERTA = "⚠️"
E_LETRAS = "📝"
E_PASAR = "⏭️"
E_OK = "✅"
E_INFO = "ℹ️"


# --- LÓGICA DE NEGOCIO ---
def parsear_extensiones(filtro_ext=None):
	"""
	Normaliza un filtro de extensiones devolviendo un conjunto de extensiones en minúsculas con punto.
	Acepta cadenas ('flac', '.flac, .mp3'), listas/tuplas o None/'todos'/'*' para todas las soportadas.
	"""
	if not filtro_ext:
		return set(EXTS_AUDIO_SOPORTADAS)

	if isinstance(filtro_ext, (set, list, tuple)):
		resultado = set()
		for item in filtro_ext:
			if not item:
				continue
			item_str = str(item).strip().lower()
			if not item_str.startswith("."):
				item_str = f".{item_str}"
			resultado.add(item_str)
		return resultado if resultado else set(EXTS_AUDIO_SOPORTADAS)

	texto = str(filtro_ext).strip()
	if not texto or texto.lower().startswith("todo") or texto == "*":
		return set(EXTS_AUDIO_SOPORTADAS)

	partes = re.split(r"[,;\s]+", texto)
	resultado = set()
	for p in partes:
		limpio = p.strip().lower()
		if not limpio:
			continue
		if not limpio.startswith("."):
			limpio = f".{limpio}"
		resultado.add(limpio)

	return resultado if resultado else set(EXTS_AUDIO_SOPORTADAS)


def filtrar_archivo(ruta_archivo, extensiones_validas=None, cutoff_timestamp=None):
	"""
	Evalúa si un archivo cumple con los filtros de extensión y fecha de modificación.
	"""
	if extensiones_validas is None:
		exts = EXTS_AUDIO_SOPORTADAS
	elif isinstance(extensiones_validas, (set, list)):
		exts = tuple(extensiones_validas)
	else:
		exts = extensiones_validas

	if not ruta_archivo.lower().endswith(exts):
		return False

	if cutoff_timestamp is not None:
		try:
			mtime = os.path.getmtime(ruta_archivo)
			if mtime < cutoff_timestamp:
				return False
		except OSError:
			return False

	return True


def recolectar_archivos(
	dir_entrada,
	extensiones_validas=None,
	cutoff_timestamp=None,
	activo_callback=None,
):
	"""
	Recorre recursivamente dir_entrada y devuelve la lista de archivos que superan los filtros.
	"""
	if extensiones_validas is None:
		exts = EXTS_AUDIO_SOPORTADAS
	elif isinstance(extensiones_validas, (set, list)):
		exts = tuple(extensiones_validas)
	else:
		exts = extensiones_validas

	archivos_encontrados = []
	for raiz, _dirs, archivos in os.walk(dir_entrada):
		if activo_callback and not activo_callback():
			break
		for archivo in archivos:
			if activo_callback and not activo_callback():
				break
			ruta_completa = os.path.join(raiz, archivo)
			if filtrar_archivo(ruta_completa, exts, cutoff_timestamp):
				archivos_encontrados.append(ruta_completa)

	return archivos_encontrados


def verificar_dependencias():
	"""Chequea si las herramientas externas necesarias están instaladas."""
	faltantes = []
	for cmd in ["ffmpeg", "ffprobe", "fpcalc"]:
		if not shutil.which(cmd):
			faltantes.append(cmd)
	return faltantes


def sanitizar_nombre(texto):
	"""Limpia las cadenas para usarlas como nombres de archivo."""
	if not texto or not str(texto).strip():
		return "Desconocido"
	reemplazos = {"/": "\u29f8", "\\": "\u29f9"}
	prohibidos = '"*:<>?|/\\'
	resultado = []
	for caracter in texto:
		if caracter in prohibidos:
			resultado.append(reemplazos.get(caracter, chr(ord(caracter) + 0xFEE0)))
		else:
			resultado.append(caracter)
	sanitizado = "".join(resultado)
	for caracter in '/\\:*?"<>|':
		sanitizado = sanitizado.replace(caracter, "_")
	return sanitizado.strip()


def calcular_crc32(ruta_archivo):
	"""Calcula el CRC32 de un archivo para evitar colisiones."""
	try:
		with open(ruta_archivo, "rb") as f:
			return "%08X" % (zlib.crc32(f.read()) & 0xFFFFFFFF)
	except OSError:
		return "00000000"


def calcular_fingerprint(ruta_archivo):
	"""
	Calcula un hash corto basado en la huella acústica del archivo usando fpcalc.
	Ignora por completo los metadatos.
	"""
	# -raw: devuelve solo la huella.
	# -length 180: lee solo los primeros 180 segundos (¡Clave para el rendimiento!)
	cmd = ["fpcalc", "-raw", "-length", "180", ruta_archivo]

	try:
		resultado = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", check=True)

		huella = ""
		for linea in resultado.stdout.splitlines():
			if linea.startswith("FINGERPRINT="):
				huella = linea.split("=", 1)[1]
				break

		if not huella:
			return "00000000"

		# Hacemos un hash corto del fingerprint acústico para usarlo en el nombre del archivo
		# Esto te da un string tipo "a1b2c3d4"
		hash_acustico = hashlib.md5(huella.encode("utf-8")).hexdigest()[:10]
		return hash_acustico.upper()

	except (subprocess.SubprocessError, OSError):
		return "0123456789"


def obtener_metadatos_mutagen(ruta_archivo):
	"""Fallback usando mutagen para extraer metadatos y arte si ffprobe falló o vino incompleto."""
	if not MUTAGEN_DISPONIBLE:
		return None, None, None, False

	try:
		audio = mutagen.File(ruta_archivo)
		if audio is None:
			return None, None, None, False

		artista = None
		titulo = None
		album = None
		tiene_arte = False

		# Extraer tags
		if hasattr(audio, "tags") and audio.tags:
			tags = audio.tags
			# Formato clave/valor o ID3/MP4/FLAC
			for k_art in ["artist", "\xa9ART", "TPE1", "ARTIST"]:
				if k_art in tags:
					val = tags[k_art]
					artista = str(val[0] if isinstance(val, list) else val)
					break

			for k_tit in ["title", "\xa9nam", "TIT2", "TITLE"]:
				if k_tit in tags:
					val = tags[k_tit]
					titulo = str(val[0] if isinstance(val, list) else val)
					break

			for k_alb in ["album", "\xa9alb", "TALB", "ALBUM"]:
				if k_alb in tags:
					val = tags[k_alb]
					album = str(val[0] if isinstance(val, list) else val)
					break

		# Chequear arte de tapa según formato (FLAC/OGG, MP3/ID3, MP4/M4A)
		if (
			(hasattr(audio, "pictures") and audio.pictures)
			or (hasattr(audio, "tags") and hasattr(audio.tags, "getall") and audio.tags.getall("APIC"))
			or (hasattr(audio, "tags") and "covr" in audio.tags)
		):
			tiene_arte = True

		return artista, titulo, album, tiene_arte
	except Exception:  # noqa: BLE001
		return None, None, None, False


def obtener_metadatos(ruta_archivo):
	"""Extrae artista, título, álbum, duración y si tiene tapa usando ffprobe (y mutagen de fallback)."""
	cmd = [
		"ffprobe",
		"-v",
		"quiet",
		"-print_format",
		"json",
		"-show_format",
		"-show_streams",
		"-show_entries",
		"format_tags=artist,title,album:format=duration:stream=codec_type",
		ruta_archivo,
	]

	artista, titulo, album, duracion_str = None, None, None, None
	tiene_arte = False

	try:
		resultado = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", check=False)
		datos = json.loads(resultado.stdout)
		etiquetas_raw = datos.get("format", {}).get("tags", {})

		for stream in datos.get("streams", []):
			if stream.get("codec_type") == "video":
				tiene_arte = True
				break

		# Convertimos claves a minúsculas
		etiquetas = {k.lower(): v for k, v in etiquetas_raw.items()}
		duracion_seg = float(datos.get("format", {}).get("duration", 0))

		artista = etiquetas.get("artist")
		titulo = etiquetas.get("title")
		album = etiquetas.get("album")

		minutos = int(duracion_seg // 60)
		segundos = int(duracion_seg % 60)
		duracion_str = f"{minutos}:{segundos:02d}"

	except (subprocess.SubprocessError, OSError, json.JSONDecodeError, ValueError, KeyError):
		pass

	# --- FALLBACK CON MUTAGEN ---
	if (not artista or not titulo or not album or not tiene_arte) and MUTAGEN_DISPONIBLE:
		m_art, m_tit, m_alb, m_arte = obtener_metadatos_mutagen(ruta_archivo)
		artista = artista or m_art
		titulo = titulo or m_tit
		album = album or m_alb
		tiene_arte = tiene_arte or m_arte

	# Detección de faltantes para la alerta y asignación de fallbacks
	faltantes = []

	# Fallback Artista
	if not artista or not str(artista).strip() or str(artista).strip().lower() in ["artista desconocido", "unknown"]:
		faltantes.append("artista")
		artista = "Artista Desconocido"

	# Fallback Título (usa el nombre del archivo si falta)
	if not titulo or not str(titulo).strip():
		faltantes.append("título")
		titulo = Path(ruta_archivo).stem

	# Fallback Álbum
	if not album or not str(album).strip():
		faltantes.append("álbum")
		album = ""

	# Check Carátula
	if not tiene_arte:
		faltantes.append("carátula")

	return artista, titulo, album, duracion_str, tiene_arte, faltantes


def extraer_letras_de_ass(contenido_ass: str) -> str:
	"""Extrae el texto limpio de las líneas de diálogo de un subtítulo ASS para usar como letras."""
	lineas = []
	for linea in contenido_ass.splitlines():
		linea_str = linea.strip()
		if not linea_str.startswith("Dialogue:"):
			continue
		# Formato ASS: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
		partes = linea_str.split(",", 9)
		texto = partes[9] if len(partes) >= 10 else partes[-1]
		# Limpiar etiquetas de estilo SSA/ASS como {\k10}, {\fad}, {\c&HFFFFFF&}, etc.
		texto = re.sub(r"\{.*?\}", "", texto)
		# Reemplazar saltos de línea y espacios no separables de ASS
		texto = texto.replace(r"\N", "\n").replace(r"\n", "\n").replace(r"\h", " ")
		texto = texto.strip()
		if texto:
			lineas.append(texto)
	return "\n".join(lineas)


def _buscar_existente_por_duracion_crc(dir_salida, tiempo_seguro, crc):
	"""Busca en dir_salida audios con la misma duración y CRC (sin importar extensión ni prefijo random)."""
	sufijo = f"{SEPARADOR_ARCHIVO}{tiempo_seguro}{SEPARADOR_ARCHIVO}{crc}".lower()
	encontrados = []
	try:
		with os.scandir(dir_salida) as entradas:
			for entrada in entradas:
				if not entrada.is_file():
					continue
				stem, ext = os.path.splitext(entrada.name)
				if ext.lower() in EXTS_AUDIO_SOPORTADAS and stem.lower().endswith(sufijo):
					encontrados.append(entrada.name)
	except OSError:
		pass
	return encontrados


def procesar_archivo_sinc(
	ruta_archivo,
	dir_salida,
	tasa_bits,
	m4a_passthrough,
	formato_salida,
	resolucion_arte,
	prefijo_random,
	sobrescribir=False,
):
	"""
	Función obrera para procesar un solo archivo.
	"""
	nombre_archivo = os.path.basename(ruta_archivo)
	ext_archivo = os.path.splitext(nombre_archivo)[1].lower()

	# 1. Cálculo de CRC
	crc = calcular_crc32(ruta_archivo)

	# Cálculo de Fingerprint Acústico
	# hash_audio = calcular_fingerprint(ruta_archivo)

	# 2. Extracción de Metadatos
	artista, titulo, album, tiempo, tiene_arte, faltantes = obtener_metadatos(ruta_archivo)

	if not tiempo:
		return (
			"error",
			f"<span style='color:#ff5555'><b>{E_ERROR} Se rompió al leer metadatos:</b> {nombre_archivo}</span>",
		)

	# Sanitizar cadenas para el NOMBRE DEL ARCHIVO
	artista_seguro = sanitizar_nombre(artista)
	titulo_seguro = sanitizar_nombre(titulo)
	tiempo_seguro = sanitizar_nombre(tiempo)

	# 3. Construir Nombre de Salida
	prefix_str = ""
	if prefijo_random:
		# Generar 2 letras mayúsculas aleatorias + espacio
		prefix_str = "".join(random.choices(string.ascii_uppercase, k=2)) + " "

	base_salida = (
		f"{prefix_str}{artista_seguro}{SEPARADOR_ARCHIVO}{titulo_seguro}"
		f"{SEPARADOR_ARCHIVO}{tiempo_seguro}{SEPARADOR_ARCHIVO}{crc}"
	)

	# Determinar formato efectivo y si sale por passthrough
	if formato_salida == "auto":
		if ext_archivo in (".flac", ".m4a"):
			formato_efectivo = ext_archivo.lstrip(".")
			es_passthrough = True
		else:
			formato_efectivo = "m4a"
			es_passthrough = False
	else:
		formato_efectivo = formato_salida
		es_passthrough = bool(m4a_passthrough and ext_archivo == f".{formato_efectivo}")

	# La extensión depende del formato efectivo
	ext_salida = f".{formato_efectivo}"
	audio_salida = os.path.join(dir_salida, f"{base_salida}{ext_salida}")

	if not sobrescribir:
		if os.path.exists(audio_salida):
			existente = os.path.basename(audio_salida)
		else:
			coincidencias = _buscar_existente_por_duracion_crc(dir_salida, tiempo_seguro, crc)
			existente = coincidencias[0] if coincidencias else None
		if existente:
			return (
				"skipped",
				f"<span style='color:#6272a4'>{E_PASAR} Ya existe, paso de largo: {existente}</span>",
			)

	# 4. Preparar Letras (.lrc y .ass)
	entrada_lrc = os.path.splitext(ruta_archivo)[0] + ".lrc"
	entrada_ass = os.path.splitext(ruta_archivo)[0] + ".ass"
	contenido_letras = None
	msg_letras = ""

	if os.path.exists(entrada_lrc):
		try:
			with open(entrada_lrc, "r", encoding="utf-8", errors="ignore") as f:
				contenido_letras = f.read()
				msg_letras = f"+ {E_LETRAS} (lrc)"

			# Copiar archivo LRC al directorio de salida
			salida_lrc = os.path.join(dir_salida, f"{base_salida}.lrc")
			shutil.copy2(entrada_lrc, salida_lrc)
		except (OSError, shutil.Error):
			pass

	if os.path.exists(entrada_ass):
		try:
			# Si no teníamos letras de un .lrc, usamos el .ass como contenido de letras limpio
			if not contenido_letras:
				with open(entrada_ass, "r", encoding="utf-8", errors="ignore") as f:
					letras_limpias = extraer_letras_de_ass(f.read())
					if letras_limpias:
						contenido_letras = letras_limpias
						msg_letras = f"+ {E_LETRAS} (ass)"
			elif msg_letras:
				msg_letras = f"+ {E_LETRAS} (lrc+ass)"

			# Copiar archivo ASS al directorio de salida
			salida_ass = os.path.join(dir_salida, f"{base_salida}.ass")
			shutil.copy2(entrada_ass, salida_ass)
		except (OSError, shutil.Error):
			pass

	# 5. Armar comando FFmpeg
	cmd_ffmpeg = [
		"ffmpeg",
		"-y",  # Sobreescribir
		"-nostdin",
		"-v",
		"error",
		"-i",
		ruta_archivo,
		"-map",
		"0:a",
		"-map_metadata",
		"0",
	]

	# --- ESCRITURA EXPLÍCITA DE METADATOS ---
	if titulo:
		cmd_ffmpeg.extend(["-metadata", f"title={titulo}"])
	if artista:
		cmd_ffmpeg.extend(["-metadata", f"artist={artista}"])
	if album:
		cmd_ffmpeg.extend(["-metadata", f"album={album}"])

	# --- Configuración de Codec/Formato ---
	if es_passthrough:
		cmd_ffmpeg.extend(["-c:a", "copy"])
	else:
		# Selección de encoder según formato efectivo
		if formato_efectivo == "m4a":
			cmd_ffmpeg.extend(["-c:a", "aac", "-b:a", f"{tasa_bits}k"])
		elif formato_efectivo == "mp3":
			cmd_ffmpeg.extend(["-c:a", "libmp3lame", "-b:a", f"{tasa_bits}k"])
		elif formato_efectivo == "opus":
			cmd_ffmpeg.extend(["-c:a", "libopus", "-b:a", f"{tasa_bits}k"])
		elif formato_efectivo == "flac":
			cmd_ffmpeg.extend(["-c:a", "flac"])

	# Agregar Letras embebidas (ffmpeg a veces lo banca en m4a/mp3)
	if contenido_letras:
		cmd_ffmpeg.extend(["-metadata", f"lyrics={contenido_letras}"])

	# Manejo de Tapa (Arte)
	if tiene_arte:
		cmd_ffmpeg.extend(
			[
				"-map",
				"0:v",
				"-c:v",
				"mjpeg",  # Convertimos a JPEG para máxima compatibilidad
				"-disposition:v:0",
				"attached_pic",
			]
		)
		# Si se seleccionó una resolución específica y no es "Passthrough/Original"
		if resolucion_arte and resolucion_arte.lower() not in [
			"original",
			"passthrough",
		]:
			# El string viene como "500x500"
			cmd_ffmpeg.extend(["-vf", f"scale={resolucion_arte}"])

	cmd_ffmpeg.append(audio_salida)

	try:
		subprocess.run(cmd_ffmpeg, check=True, capture_output=True)

		# Si estamos sobrescribiendo, borramos versiones viejas con distinta extensión o prefijo
		if sobrescribir:
			salida_abs = os.path.abspath(audio_salida)
			for nombre_viejo in _buscar_existente_por_duracion_crc(dir_salida, tiempo_seguro, crc):
				ruta_vieja = os.path.join(dir_salida, nombre_viejo)
				if os.path.abspath(ruta_vieja) != salida_abs:
					try:
						os.remove(ruta_vieja)
					except OSError:
						pass

		# Chequeo de tamaños (solo si no es passthrough y es el mismo formato aprox)
		msg_final = ""
		estado = "success"

		# Construir mensaje de alertas si faltan campos
		msg_alerta = ""
		if faltantes:
			faltantes_str = ", ".join(faltantes)
			msg_alerta = f" <span style='color:#ffb86c'>[{E_ALERTA} Falta: {faltantes_str}]</span>"

		# Lógica visual de resultado
		if es_passthrough:
			msg_final = f"{E_PASAR} Pasó derecho: <span style='color:#8be9fd'>{os.path.basename(audio_salida)}</span> {msg_letras}{msg_alerta}"
		else:
			msg_final = f"{E_CONVERTIR} Convertido ({formato_efectivo}): <span style='color:#50fa7b'>{os.path.basename(audio_salida)}</span> {msg_letras}{msg_alerta}"

		return estado, msg_final

	except subprocess.CalledProcessError as e:
		err_msg = ""
		es_error_disco = False

		if e.stderr:
			stderr_txt = e.stderr.decode("utf-8", errors="ignore")
			err_lines = [line.strip() for line in stderr_txt.splitlines() if line.strip()]
			if err_lines:
				err_msg = f": {err_lines[-1]}"

			# Detección de errores críticos de almacenamiento/sistema
			stderr_lower = stderr_txt.lower()
			errores_criticos = [
				"disk quota exceeded",
				"no space left on device",
				"read-only file system",
				"input/output error",
			]
			if any(err in stderr_lower for err in errores_criticos):
				es_error_disco = True

		estado = "fatal_error" if es_error_disco else "error"
		return (
			estado,
			f"<span style='color:#ff5555'><b>{E_ERROR} FFmpeg derrapó{err_msg}</b> en {nombre_archivo}</span>",
		)
	except Exception as e:  # noqa: BLE001
		return (
			"error",
			f"<span style='color:#ff5555'><b>{E_ERROR} Error feo:</b> {e!s}</span>",
		)


# --- WORKER THREAD ---


def dividir_en_fases(archivos, tamano_fase=TAMANO_FASE):
	"""Parte la lista de archivos en fases de tamaño fijo para procesar por tandas."""
	if tamano_fase <= 0:
		return [list(archivos)] if archivos else []
	return [list(archivos[i : i + tamano_fase]) for i in range(0, len(archivos), tamano_fase)]


class TrabajadorConversion(QThread):
	senal_log = pyqtSignal(str)
	senal_progreso = pyqtSignal(int)  # Incremento
	senal_total = pyqtSignal(int)  # Total encontrado
	senal_confirmar_fase = pyqtSignal(int, int, int)  # (fase_actual, total_fases, archivos_restantes)
	senal_finalizado = pyqtSignal()

	def __init__(
		self,
		dir_entrada,
		dir_salida,
		tasa_bits,
		trabajadores,
		passthrough,
		formato,
		res_arte,
		prefix_rnd,
		filtro_ext=None,
		dias_modificado=None,
		tamano_fase=TAMANO_FASE,
		sobrescribir=False,
	):
		super().__init__()
		self.dir_entrada = dir_entrada
		self.dir_salida = dir_salida
		self.tasa_bits = tasa_bits
		self.trabajadores = trabajadores
		self.passthrough = passthrough
		self.formato = formato
		self.res_arte = res_arte
		self.prefix_rnd = prefix_rnd
		self.filtro_ext = filtro_ext
		self.dias_modificado = dias_modificado
		self.tamano_fase = tamano_fase
		self.sobrescribir = sobrescribir
		self._activo = True
		self._evento_fase = threading.Event()
		self._continuar_fase = True

	def responder_fase(self, continuar: bool):
		"""Recibe la decisión del usuario para seguir o frenar tras una fase."""
		self._continuar_fase = bool(continuar)
		self._evento_fase.set()

	def run(self):
		self.senal_log.emit(f"{E_INFO} Chusmeando {self.dir_entrada}...")

		detalles_filtros = []
		exts_validas = parsear_extensiones(self.filtro_ext)
		if self.filtro_ext and set(exts_validas) != set(EXTS_AUDIO_SOPORTADAS):
			detalles_filtros.append(f"ext: {', '.join(sorted(exts_validas))}")

		cutoff_timestamp = None
		if self.dias_modificado and self.dias_modificado > 0:
			cutoff_timestamp = time.time() - (self.dias_modificado * 86400)
			detalles_filtros.append(f"últimos {self.dias_modificado} días")

		if detalles_filtros:
			self.senal_log.emit(f"{E_INFO} <b>Filtros aplicados:</b> {', '.join(detalles_filtros)}")

		archivos_a_procesar = recolectar_archivos(
			self.dir_entrada,
			extensiones_validas=exts_validas,
			cutoff_timestamp=cutoff_timestamp,
			activo_callback=lambda: self._activo,
		)

		total = len(archivos_a_procesar)
		if total == 0:
			self.senal_log.emit(
				f"<span style='color:orange'>{E_ALERTA} Che, me parece que me estás macaneando. No encontré nada acá (o los filtros dejaron afuera todo).</span>"
			)
			self.senal_finalizado.emit()
			return

		fases = dividir_en_fases(archivos_a_procesar, self.tamano_fase)
		total_fases = len(fases)
		self.senal_log.emit(
			f"<span style='color:#8be9fd'><b>Encontré {total} archivos ({total_fases} fase/s de hasta {self.tamano_fase}). ¡Agarrate Catalina!</b></span>"
		)
		self.senal_total.emit(total)

		os.makedirs(self.dir_salida, exist_ok=True)

		import concurrent.futures

		for idx_fase, lote in enumerate(fases, start=1):
			if not self._activo:
				break

			if total_fases > 1:
				self.senal_log.emit(
					f"<br><span style='color:#bd93f9'><b>{E_INFO} Arrancando fase {idx_fase}/{total_fases} ({len(lote)} archivos)...</b></span>"
				)

			with ThreadPoolExecutor(max_workers=self.trabajadores) as ejecutor:
				futuros = {
					ejecutor.submit(
						procesar_archivo_sinc,
						f,
						self.dir_salida,
						self.tasa_bits,
						self.passthrough,
						self.formato,
						self.res_arte,
						self.prefix_rnd,
						self.sobrescribir,
					): f
					for f in lote
				}

				for futuro in concurrent.futures.as_completed(futuros):
					if not self._activo:
						for fut in futuros:
							fut.cancel()
						break

					estado, msg = futuro.result()
					self.senal_log.emit(msg)
					self.senal_progreso.emit(1)

					# Si se quedó sin espacio/cuota, frenamos todo el proceso
					if estado == "fatal_error":
						self._activo = False
						self.senal_log.emit(
							f"<br><span style='color:#ff5555'><b>{E_ERROR} ¡Error crítico de disco! Se aborta el lote completo para no seguir haciendo lío.</b></span>"
						)
						for fut in futuros:
							fut.cancel()
						break

			if not self._activo:
				break

			# Si todavía quedan fases, pausamos y le preguntamos al usuario si quiere seguir
			if idx_fase < total_fases:
				restantes = sum(len(f) for f in fases[idx_fase:])
				self._evento_fase.clear()
				self._continuar_fase = False
				self.senal_confirmar_fase.emit(idx_fase, total_fases, restantes)
				self._evento_fase.wait()
				if not self._activo or not self._continuar_fase:
					self._activo = False
					break

		if not self._activo:
			self.senal_log.emit(
				f"<br><span style='color:#ffb86c'><b>{E_ALERTA} Proceso frenado por el usuario.</b></span>"
			)
		else:
			self.senal_log.emit(
				f"<br><span style='color:#50fa7b'><b>{E_OK} ¡Listo el pollo! Tarea finalizada.</b></span>"
			)

		self.senal_finalizado.emit()

	def detener(self):
		self._activo = False
		self._continuar_fase = False
		self._evento_fase.set()


# --- WIDGETS PERSONALIZADOS ---


class SeccionColapsable(QWidget):
	def __init__(self, titulo="", parent=None):
		super().__init__(parent)
		self.layout_principal = QVBoxLayout(self)
		self.layout_principal.setContentsMargins(0, 0, 0, 0)
		self.layout_principal.setSpacing(0)

		# Botón de Toggle
		self.boton_toggle = QToolButton(text=titulo, checkable=True, checked=True)
		self.boton_toggle.setStyleSheet(
			"QToolButton { border: none; font-weight: bold; background: #44475a; color: white; padding: 5px; text-align: left; } QToolButton:hover { background: #6272a4; }"
		)
		self.boton_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
		self.boton_toggle.setArrowType(Qt.ArrowType.DownArrow)
		self.boton_toggle.clicked.connect(self.alternar)
		self.boton_toggle.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

		# Área de Contenido
		self.area_contenido = QWidget()
		self.layout_contenido = QVBoxLayout(self.area_contenido)
		self.layout_contenido.setContentsMargins(10, 10, 10, 10)

		self.layout_principal.addWidget(self.boton_toggle)
		self.layout_principal.addWidget(self.area_contenido)

	def agregar_widget(self, widget):
		self.layout_contenido.addWidget(widget)

	def agregar_layout(self, layout):
		self.layout_contenido.addLayout(layout)

	def alternar(self):
		checked = self.boton_toggle.isChecked()
		self.boton_toggle.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)
		self.area_contenido.setVisible(checked)

	def colapsar(self):
		self.boton_toggle.setChecked(False)
		self.alternar()

	def expandir(self):
		self.boton_toggle.setChecked(True)
		self.alternar()


class VentanaPrincipal(QMainWindow):
	def __init__(self, dir_inicial=""):
		super().__init__()
		self.setWindowTitle("🦫 Convertidor de Música del Carpincho 🧉 🇦🇷")
		self.resize(720, 680)

		# Intentamos cargar el ícono 'icon.png' si existe junto al script
		icon_path = Path(__file__).resolve().parent / "icon.png"
		if icon_path.exists():
			self.setWindowIcon(QIcon(str(icon_path)))

		# Estilo Oscuro (Dracula-ish)
		self.setStyleSheet("""
			QMainWindow, QWidget { background-color: #282a36; color: #f8f8f2; font-family: 'Hack', sans-serif; }
			QLineEdit, QSpinBox { background-color: #44475a; border: 1px solid #6272a4; padding: 5px; color: white; border-radius: 4px; }
			QLineEdit:disabled, QSpinBox:disabled { background-color: #383a48; color: #6272a4; border-color: #44475a; }
			QComboBox { background-color: #44475a; border: 1px solid #6272a4; padding: 5px; color: white; border-radius: 4px; }
			QComboBox QAbstractItemView { background-color: #44475a; selection-background-color: #6272a4; }
			QPushButton { background-color: #6272a4; color: white; border: none; padding: 8px 15px; border-radius: 4px; font-weight: bold; }
			QPushButton:hover { background-color: #bd93f9; color: black; }
			QPushButton:disabled { background-color: #44475a; color: #888; }
			QPushButton#btn-arrancar { background-color: #50fa7b; color: #282a36; }
			QPushButton#btn-arrancar:hover { background-color: #8be9fd; }
			QPushButton#btn-detener { background-color: #ffb86c; color: #282a36; }
			QPushButton#btn-detener:hover { background-color: #ffc98a; }
			QPushButton#btn-salir { background-color: #ff5555; color: white; }
			QPushButton#btn-salir:hover { background-color: #ff6e6e; }
			QProgressBar { border: 2px solid #6272a4; border-radius: 5px; text-align: center; color: white; }
			QProgressBar::chunk { background-color: #bd93f9; width: 10px; }
			QTextEdit { background-color: #21222c; border: 1px solid #6272a4; font-family: 'Hack', monospace; font-size: 16pt; }
			QLabel { color: #f8f8f2; font-weight: bold; }
			QLabel.help-text { color: #888; font-weight: normal; font-style: italic; }
		""")

		# Widget Central
		central_widget = QWidget()
		self.setCentralWidget(central_widget)
		self.main_layout = QVBoxLayout(central_widget)

		# --- CONFIGURACIÓN ---
		self.config_box = SeccionColapsable("⚙️  Configuración")

		# Entrada
		layout_entrada = QHBoxLayout()
		self.input_entrada = QLineEdit(dir_inicial)
		self.input_entrada.setPlaceholderText("Carpeta con los temas")
		btn_entrada = QPushButton("Buscar")
		btn_entrada.clicked.connect(lambda: self.buscar_carpeta(self.input_entrada))
		layout_entrada.addWidget(QLabel("Donde ta' la música:"))
		layout_entrada.addWidget(self.input_entrada)
		layout_entrada.addWidget(btn_entrada)
		self.config_box.agregar_layout(layout_entrada)

		# Salida
		layout_salida = QHBoxLayout()
		self.input_salida = QLineEdit("/tmp/musica")
		self.input_salida.setPlaceholderText("Donde guardar todo")
		btn_salida = QPushButton("Buscar")
		btn_salida.clicked.connect(lambda: self.buscar_carpeta(self.input_salida))
		layout_salida.addWidget(QLabel("Donde va a parar:   "))  # Espacios para alinear
		layout_salida.addWidget(self.input_salida)
		layout_salida.addWidget(btn_salida)
		self.config_box.agregar_layout(layout_salida)

		# --- NUEVAS OPCIONES ---
		layout_nuevos = QHBoxLayout()

		# Formato
		self.combo_format = QComboBox()
		self.combo_format.addItem("flac", "flac")
		self.combo_format.addItem("m4a", "m4a")
		self.combo_format.addItem("mp3", "mp3")
		self.combo_format.addItem("opus", "opus")
		self.combo_format.addItem("Auto Passthrough (FLAC/M4A)", "auto")
		self.combo_format.setCurrentIndex(1)  # Default: m4a
		self.combo_format.currentIndexChanged.connect(self._actualizar_estado_formato)

		# Arte
		self.combo_art = QComboBox()
		self.combo_art.addItems(["Original", "1500x1500", "800x800"])
		self.combo_art.setCurrentText("Original")

		layout_nuevos.addWidget(QLabel("Formato:"))
		layout_nuevos.addWidget(self.combo_format)
		layout_nuevos.addSpacing(15)
		layout_nuevos.addWidget(QLabel("Arte:"))
		layout_nuevos.addWidget(self.combo_art)
		layout_nuevos.addStretch()

		self.config_box.agregar_layout(layout_nuevos)

		# --- FILTROS ---
		layout_filtros = QHBoxLayout()

		# Filtro por extensión
		self.combo_filtro_ext = QComboBox()
		self.combo_filtro_ext.addItem("Todas las extensiones (*)", "todos")
		self.combo_filtro_ext.addItem("Solo FLAC (.flac)", "flac")
		self.combo_filtro_ext.addItem("Solo MP3 (.mp3)", "mp3")
		self.combo_filtro_ext.addItem("Solo M4A (.m4a)", "m4a")
		self.combo_filtro_ext.addItem("Solo WAV (.wav)", "wav")
		self.combo_filtro_ext.addItem("Solo OPUS (.opus)", "opus")
		self.combo_filtro_ext.addItem("Solo OGG (.ogg)", "ogg")
		self.combo_filtro_ext.addItem("Solo AAC (.aac)", "aac")
		self.combo_filtro_ext.addItem("Solo WMA (.wma)", "wma")
		self.combo_filtro_ext.addItem("Personalizada...", "custom")

		self.input_filtro_ext_custom = QLineEdit()
		self.input_filtro_ext_custom.setPlaceholderText("ej: flac, mp3")
		self.input_filtro_ext_custom.setFixedWidth(120)
		self.input_filtro_ext_custom.setEnabled(False)
		self.combo_filtro_ext.currentIndexChanged.connect(self._actualizar_estado_filtro_ext)

		# Filtro por fecha de modificación
		self.combo_filtro_fecha = QComboBox()
		self.combo_filtro_fecha.addItem("Cualquier fecha", 0)
		self.combo_filtro_fecha.addItem("Últimas 24 horas (1 día)", 1)
		self.combo_filtro_fecha.addItem("Últimos 7 días (1 sem)", 7)
		self.combo_filtro_fecha.addItem("Últimos 15 días", 15)
		self.combo_filtro_fecha.addItem("Último mes (30 días)", 30)
		self.combo_filtro_fecha.addItem("Últimos 2 meses (60 días)", 60)
		self.combo_filtro_fecha.addItem("Últimos 3 meses (90 días)", 90)
		self.combo_filtro_fecha.addItem("Últimos 6 meses (180 días)", 180)
		self.combo_filtro_fecha.addItem("Último año (365 días)", 365)
		self.combo_filtro_fecha.addItem("Personalizado (días)...", -1)

		self.spin_filtro_dias = QSpinBox()
		self.spin_filtro_dias.setRange(1, 9999)
		self.spin_filtro_dias.setValue(60)
		self.spin_filtro_dias.setSuffix(" d")
		self.spin_filtro_dias.setFixedWidth(75)
		self.spin_filtro_dias.setEnabled(False)
		self.combo_filtro_fecha.currentIndexChanged.connect(self._actualizar_estado_filtro_fecha)

		layout_filtros.addWidget(QLabel("Extensión:"))
		layout_filtros.addWidget(self.combo_filtro_ext)
		layout_filtros.addWidget(self.input_filtro_ext_custom)
		layout_filtros.addSpacing(15)
		layout_filtros.addWidget(QLabel("Modificado:"))
		layout_filtros.addWidget(self.combo_filtro_fecha)
		layout_filtros.addWidget(self.spin_filtro_dias)
		layout_filtros.addStretch()

		self.config_box.agregar_layout(layout_filtros)

		# Opciones Técnicas
		layout_opts = QHBoxLayout()
		self.input_bitrate = QLineEdit("192")
		self.input_bitrate.setFixedWidth(60)
		self.input_workers = QLineEdit("16")
		self.input_workers.setFixedWidth(60)

		layout_opts.addWidget(QLabel("Bitrate (k):"))
		layout_opts.addWidget(self.input_bitrate)
		layout_opts.addSpacing(20)
		layout_opts.addWidget(QLabel("Los muchachos (CPUs):"))
		layout_opts.addWidget(self.input_workers)
		layout_opts.addStretch()
		self.config_box.agregar_layout(layout_opts)

		# Checkboxes
		layout_checks = QHBoxLayout()

		# Passthrough
		self.chk_passthrough = QCheckBox("Smart Copy (Passthrough)")
		self.chk_passthrough.setChecked(True)
		self.chk_passthrough.setToolTip(
			"Si el archivo de origen coincide con el formato de destino, copia directamente sin reencodear."
		)

		# Random Prefix
		self.chk_random = QCheckBox("Prefijo Random (Shuffle)")
		self.chk_random.setChecked(False)
		self.chk_random.setToolTip(
			"Agrega 2 letras al azar al inicio del nombre para mejorar el shuffle en autos viejos."
		)

		# Sobrescribir existentes (por defecto saltea los que ya están)
		self.chk_sobrescribir = QCheckBox("Sobrescribir existentes")
		self.chk_sobrescribir.setChecked(False)
		self.chk_sobrescribir.setToolTip(
			"Si está apagado (por defecto), saltea los temas que ya existen en la carpeta de destino."
		)

		layout_checks.addWidget(self.chk_passthrough)
		layout_checks.addSpacing(20)
		layout_checks.addWidget(self.chk_random)
		layout_checks.addSpacing(20)
		layout_checks.addWidget(self.chk_sobrescribir)
		layout_checks.addStretch()
		self.config_box.agregar_layout(layout_checks)

		self.main_layout.addWidget(self.config_box)

		# --- BARRA DE PROGRESO ---
		layout_progreso = QHBoxLayout()
		layout_progreso.addStretch()
		self.progreso = QProgressBar()
		self.progreso.setValue(0)
		self.progreso.setFormat("%v / %m")
		# Ancho fijo o porcentaje relativo via stretch, fixed es más facil para "centrado visual"
		self.progreso.setFixedWidth(500)
		layout_progreso.addWidget(self.progreso)
		layout_progreso.addStretch()
		self.main_layout.addLayout(layout_progreso)

		# --- LOG ---
		self.log_area = QTextEdit()
		self.log_area.setReadOnly(True)
		self.main_layout.addWidget(self.log_area)

		# --- BOTONES ---
		layout_botones = QHBoxLayout()
		layout_botones.setContentsMargins(0, 10, 0, 10)

		self.btn_arrancar = QPushButton("¡Mandale mecha!")
		self.btn_arrancar.setObjectName("btn-arrancar")
		self.btn_arrancar.clicked.connect(self.arrancar_proceso)
		self.btn_arrancar.setMinimumHeight(45)

		self.btn_detener = QPushButton("Frenar")
		self.btn_detener.setObjectName("btn-detener")
		self.btn_detener.clicked.connect(self.detener_proceso)
		self.btn_detener.setMinimumHeight(45)
		self.btn_detener.setEnabled(False)

		self.btn_salir = QPushButton("Salir")
		self.btn_salir.setObjectName("btn-salir")
		self.btn_salir.clicked.connect(self.salir_fuerte)
		self.btn_salir.setMinimumHeight(45)

		layout_botones.addWidget(self.btn_arrancar)
		layout_botones.addWidget(self.btn_detener)
		layout_botones.addWidget(self.btn_salir)
		self.main_layout.addLayout(layout_botones)

		# --- CHEQUEO DEPENDENCIAS ---
		self.chequear_inicio()

		# Atajo Q
		self.shortcut_quit = QShortcut(QKeySequence("Q"), self)
		self.shortcut_quit.activated.connect(self.salir_fuerte)

	def _actualizar_estado_formato(self):
		# En modo auto passthrough, FLAC y M4A pasan derecho sin usar el checkbox
		es_auto = self.combo_format.currentData() == "auto"
		self.chk_passthrough.setEnabled(not es_auto)

	def _actualizar_estado_filtro_ext(self):
		es_custom = self.combo_filtro_ext.currentData() == "custom"
		self.input_filtro_ext_custom.setEnabled(es_custom)
		if es_custom:
			self.input_filtro_ext_custom.setFocus()

	def _actualizar_estado_filtro_fecha(self):
		es_custom = self.combo_filtro_fecha.currentData() == -1
		self.spin_filtro_dias.setEnabled(es_custom)
		if es_custom:
			self.spin_filtro_dias.setFocus()

	def chequear_inicio(self):
		deps = verificar_dependencias()
		if deps:
			self.log_area.append(f"<span style='color:red; font-weight:bold'>FALTAN COSAS: {', '.join(deps)}</span>")
			self.log_area.append("Instalá ffmpeg, mostro, sino no arrancamos.")
			self.btn_arrancar.setEnabled(False)
		else:
			self.log_area.append(f"<span style='color:#50fa7b'>{E_OK} Todo joya. Estamos listos.</span>")

	def buscar_carpeta(self, input_widget):
		dir_actual = input_widget.text() or os.getcwd()
		carpeta = QFileDialog.getExistingDirectory(self, "Seleccionar Carpeta", dir_actual)
		if carpeta:
			input_widget.setText(carpeta)

	def arrancar_proceso(self):
		entrada = self.input_entrada.text().strip()
		salida = self.input_salida.text().strip()
		bitrate = self.input_bitrate.text().strip()
		workers = self.input_workers.text().strip()
		passthrough = self.chk_passthrough.isChecked()

		# Nuevos valores
		fmt_salida = self.combo_format.currentData() or self.combo_format.currentText()
		res_arte = self.combo_art.currentText()
		rnd_prefix = self.chk_random.isChecked()
		sobrescribir = self.chk_sobrescribir.isChecked()

		if not entrada or not os.path.isdir(entrada):
			self.log_area.append(
				f"<span style='color:red'><b>{E_ERROR} ¡Che, elegí una carpeta que exista! No me hagas laburar al cuete.</b></span>"
			)
			return

		try:
			bitrate_num = int(bitrate)
			if bitrate_num <= 0:
				raise ValueError
		except ValueError:
			bitrate_num = 192
			self.input_bitrate.setText("192")

		try:
			workers_num = int(workers)
			if workers_num <= 0:
				raise ValueError
		except ValueError:
			workers_num = min(os.cpu_count() or 4, 16)
			self.input_workers.setText(str(workers_num))

		# UI Updates
		self.config_box.colapsar()
		self.btn_arrancar.setEnabled(False)
		self.btn_detener.setEnabled(True)
		self.progreso.setValue(0)
		self.log_area.clear()

		# Determinar filtro de extensión
		data_ext = self.combo_filtro_ext.currentData()
		if data_ext == "custom":
			filtro_ext = self.input_filtro_ext_custom.text().strip() or None
		elif data_ext == "todos":
			filtro_ext = None
		else:
			filtro_ext = data_ext

		# Determinar filtro de fecha
		data_dias = self.combo_filtro_fecha.currentData()
		if data_dias == -1:
			dias_modificado = self.spin_filtro_dias.value()
		elif data_dias == 0:
			dias_modificado = None
		else:
			dias_modificado = data_dias

		# Worker Init
		self.worker = TrabajadorConversion(
			entrada,
			salida,
			bitrate_num,
			workers_num,
			passthrough,
			fmt_salida,
			res_arte,
			rnd_prefix,
			filtro_ext=filtro_ext,
			dias_modificado=dias_modificado,
			sobrescribir=sobrescribir,
		)
		self.worker.senal_log.connect(self.log_message)
		self.worker.senal_total.connect(self.progreso.setMaximum)
		self.worker.senal_progreso.connect(lambda x: self.progreso.setValue(self.progreso.value() + x))
		self.worker.senal_confirmar_fase.connect(self.confirmar_siguiente_fase)
		self.worker.senal_finalizado.connect(self.proceso_terminado)
		self.worker.start()

	def confirmar_siguiente_fase(self, fase_actual, total_fases, restantes):
		"""Pregunta al usuario si quiere seguir con la próxima tanda de archivos."""
		respuesta = QMessageBox.question(
			self,
			"Fase completada",
			f"¡Joyita! Terminamos la fase {fase_actual} de {total_fases}.\n"
			f"Todavía quedan {restantes} archivos por convertir.\n\n"
			"¿Querés seguir con la siguiente fase?",
			QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
			QMessageBox.StandardButton.Yes,
		)
		self.worker.responder_fase(respuesta == QMessageBox.StandardButton.Yes)

	def detener_proceso(self):
		if hasattr(self, "worker") and self.worker.isRunning():
			self.btn_detener.setEnabled(False)
			self.log_area.append(
				f"<span style='color:#ffb86c'><b>{E_ALERTA} Frenando el laburo... bancá un toque.</b></span>"
			)
			self.worker.detener()

	def log_message(self, html):
		self.log_area.append(html)
		# Auto scroll
		sb = self.log_area.verticalScrollBar()
		sb.setValue(sb.maximum())

	def proceso_terminado(self):
		self.btn_arrancar.setEnabled(True)
		self.btn_detener.setEnabled(False)
		self.config_box.expandir()

	def salir_fuerte(self):
		print("Nos vimos en Disney...")
		os._exit(0)


if __name__ == "__main__":
	app = QApplication(sys.argv)

	# Fuente global más grande y legible
	font = QFont("Hack", 14)
	app.setFont(font)

	# --- ARGUMENTO DE LA TERMINAL ---
	dir_arranque = ""
	if len(sys.argv) > 1:
		# Agarramos el primer argumento después del nombre del script
		# y usamos os.path.abspath por si te pasan un path relativo tipo "." o "Musica/"
		dir_arranque = os.path.abspath(sys.argv[1])

	ventana = VentanaPrincipal(dir_inicial=dir_arranque)
	ventana.show()
	sys.exit(app.exec())
