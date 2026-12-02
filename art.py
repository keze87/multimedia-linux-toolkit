#!/usr/bin/env python3
"""
art.py — Gestor y Descargador de Portadas de Álbumes y Pistas del Carpincho.

Busca y descarga carátulas oficiales en máxima calidad desde múltiples servicios
(Deezer, iTunes / Apple Music, Spotify, Qobuz) y permite incrustar metadatos e imágenes
directamente en archivos de audio locales (FLAC, MP3, M4A, etc.).

Características:
  - Búsqueda interactiva por Artista, Álbum, Pista o enlace web directo.
  - Integración con MPRIS (detecta automáticamente qué canción está sonando en el reproductor).
  - Interfaz gráfica en PyQt6 con vista previa ampliable de carátulas y selector de resolución.
  - Incrustación de carátulas y edición de etiquetas usando herramientas del sistema.

Uso:
  $ python3 art.py                         # Inicia la interfaz gráfica
  $ python3 art.py "Artista - Canción"     # Inicia con una búsqueda predefinida
"""

import base64
import concurrent.futures  # Para el pool de workers
import datetime  # Para timestamps en el log
import os
import pprint
import re  # Para analizar URLs de Deezer y iTunes
import shutil
import signal  # Para manejar Ctrl+C
import subprocess  # Necesario para llamar a ffprobe
import sys
import tempfile
import webbrowser  # Para abrir el navegador
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import quote  # Import necesario para URLs

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Cerca de tus otros imports...
try:
	from gi.repository import GLib
	from pydbus import SessionBus

	HAS_MPRIS = True
except ImportError:
	HAS_MPRIS = False

from PyQt6.QtCore import (
	QBuffer,
	QIODevice,
	QPoint,
	QRect,
	Qt,
	QThread,
	QTimer,
	QUrl,
	pyqtSignal,
)
from PyQt6.QtGui import (
	QAction,
	QColor,
	QCursor,
	QDragEnterEvent,
	QDropEvent,
	QIcon,
	QImage,
	QKeySequence,
	QMouseEvent,
	QPainter,
	QPalette,
	QPen,
	QPixmap,
	QShortcut,
	QWheelEvent,
)
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
from PyQt6.QtWidgets import (
	QAbstractItemView,  # Para configuracion de seleccion
	QApplication,
	QDialog,
	QDialogButtonBox,  # Nuevo para botones estandar
	QFileDialog,
	QFormLayout,  # Nuevo para el dialogo de metadata
	QFrame,
	QHBoxLayout,
	QHeaderView,
	QLabel,
	QLineEdit,
	QListWidget,
	QListWidgetItem,
	QMainWindow,
	QMenu,
	QMessageBox,
	QProgressDialog,
	QPushButton,
	QSizePolicy,
	QSplitter,  # Agregado para redimensionar sidebar
	QStackedWidget,
	QTableWidget,  # Nuevo para la tabla de selección
	QTableWidgetItem,
	QToolTip,
	QVBoxLayout,
	QWidget,
)

# --- API KEY ---
# API Key pública de demo de AcoustID.
# Para uso intensivo, conseguí la tuya en https://acoustid.org/
ACOUSTID_API_KEY = "cSpUJKpD"

# --- Chequeo de Dependencias ---
missing_deps = []

try:
	from mutagen.flac import FLAC, Picture
	from mutagen.id3 import PictureType
	from mutagen.mp4 import MP4, MP4Cover
except ImportError:
	missing_deps.append("mutagen")

try:
	import requests
except ImportError:
	missing_deps.append("requests")

# Chequeo de PyAcoustID (Opcional pero recomendado para la nueva feature)
try:
	import acoustid  # noqa: F401
except ImportError:
	# No es crítico para arrancar, pero la feature no andará
	pass

if missing_deps:
	print("¡Che, faltan librerías! No seas rata e instalá esto:")
	print(f"pip install {' '.join(missing_deps)}")
	sys.exit(1)

# Chequeo de FFprobe (FFmpeg)
if shutil.which("ffprobe") is None:
	print("⚠️ OJO AL PIOJO: No encontré 'ffprobe' en el sistema.")
	print("Para que la barra lateral detecte la resolución posta, necesitás instalar FFmpeg.")


# --- HELPERS ---
def create_session():
	"""Crea una sesión http con reintentos automáticos para aguantar micro-cortes."""
	session = requests.Session()
	# Reintentar 3 veces en errores de conexión o status 5xx
	# backoff_factor=0.5 espera 0.5s, 1s, 2s entre reintentos
	retry = Retry(
		total=3,
		backoff_factor=0.5,
		status_forcelist=[500, 502, 503, 504],
		raise_on_status=False,
	)
	adapter = HTTPAdapter(max_retries=retry)
	session.mount("http://", adapter)
	session.mount("https://", adapter)
	return session


def similar(a, b):
	"""Retorna ratio de similitud entre dos strings (0.0 a 1.0)."""
	return SequenceMatcher(None, a.lower(), b.lower()).ratio()


def get_flag_emoji(country_code):
	"""Convierte código de país (US, AR) a emoji de bandera."""
	if not country_code or len(country_code) != 2 or not country_code.isascii() or not country_code.isalpha():
		return "🏳️"
	try:
		return "".join(chr(ord(c) + 127397) for c in country_code.upper())
	except (TypeError, ValueError):
		return "🏳️"


# --- ITEM DE TABLA ORDENABLE ---
class SortableTableWidgetItem(QTableWidgetItem):
	"""
	Item de tabla custom para ordenar correctamente números y strings.
	Evita que '100%' venga antes que '90%' (orden alfabético).
	"""

	def __lt__(self, other):
		try:
			# Intentar convertir a float (limpiando %)
			# Manejo de casos vacíos o guiones como -1 para que vayan al fondo (o principio según orden)
			t1 = self.text().replace("%", "").strip()
			t2 = other.text().replace("%", "").strip()

			val1 = float(t1) if t1 and t1 != "-" else -1.0
			val2 = float(t2) if t2 and t2 != "-" else -1.0

			return val1 < val2
		except ValueError:
			# Fallback a orden alfabético normal si no son números
			return self.text().lower() < other.text().lower()


# --- DIALOGO SELECCIÓN ACOUSTID (CON TABLA) ---
class AcoustIDSelectionDialog(QDialog):
	def __init__(self, results, parent=None):
		super().__init__(parent)
		self.setWindowTitle("Elegí la posta, fiera")
		self.resize(1000, 600)
		self.selected_data = None
		self.results = results

		layout = QVBoxLayout(self)

		lbl_info = QLabel("🔎 Encontré varias coincidencias en la base de datos. Fijate cuál es la que va:")
		lbl_info.setStyleSheet("font-size: 16px; font-weight: bold; color: #ccc;")
		layout.addWidget(lbl_info)

		# --- TABLA ---
		self.table = QTableWidget()
		self.table.setColumnCount(7)
		self.table.setHorizontalHeaderLabels(
			[
				"🎯 Score",
				"👤 Artista",
				"🎵 Tema",
				"💿 Álbum",
				"📅 Año",
				"🔢 Tracks",
				"🌎 País",
			]
		)
		self.table.verticalHeader().setVisible(False)
		self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
		self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
		self.table.setAlternatingRowColors(True)
		self.table.setStyleSheet("""
			QTableWidget {
				background-color: #2b2b2b;
				color: white;
				gridline-color: #444;
				border: 1px solid #555;
				font-size: 16px;
			}
			QHeaderView::section {
				background-color: #333;
				color: #eee;
				padding: 8px;
				border: 1px solid #444;
				font-weight: bold;
				font-size: 14px;
			}
			QTableWidget::item:selected {
				background-color: #673AB7;
				color: white;
			}
			QTableWidget::item {
				padding: 8px;
			}
		""")
		self.table.doubleClicked.connect(self.accept_selection)
		layout.addWidget(self.table)

		# Poblar tabla
		self.populate_table()

		# Botones
		btn_layout = QHBoxLayout()
		btn_cancel = QPushButton("Ni idea, dejá nomás")
		btn_cancel.clicked.connect(self.reject)
		btn_cancel.setStyleSheet(
			"background-color: #555; color: white; padding: 12px; border-radius: 4px; font-size: 14px;"
		)

		btn_ok = QPushButton("✅ Esa es la que va")
		btn_ok.clicked.connect(self.accept_selection)
		btn_ok.setStyleSheet(
			"background-color: #4CAF50; color: white; font-weight: bold; padding: 12px; border-radius: 4px; font-size: 14px;"
		)

		btn_layout.addStretch()
		btn_layout.addWidget(btn_cancel)
		btn_layout.addWidget(btn_ok)
		layout.addLayout(btn_layout)

	def populate_table(self):
		# Desactivar sorting mientras poblamos para performance
		self.table.setSortingEnabled(False)
		self.table.setRowCount(len(self.results))

		for row, res in enumerate(self.results):
			score = f"{res.get('score', 0)}%"
			artist = res.get("artist", "")
			title = res.get("title", "")
			album = res.get("album", "")
			date = res.get("date", "")
			tracks = str(res.get("track_count", "")) if res.get("track_count") else "-"
			country = get_flag_emoji(res.get("country", ""))

			# Usamos SortableTableWidgetItem en lugar de QTableWidgetItem
			self.table.setItem(row, 0, SortableTableWidgetItem(score))
			self.table.setItem(row, 1, SortableTableWidgetItem(artist))
			self.table.setItem(row, 2, SortableTableWidgetItem(title))
			self.table.setItem(row, 3, SortableTableWidgetItem(album))
			self.table.setItem(row, 4, SortableTableWidgetItem(date))
			self.table.setItem(row, 5, SortableTableWidgetItem(tracks))
			self.table.setItem(row, 6, SortableTableWidgetItem(country))

			# Guardar data real en el primer item
			self.table.item(row, 0).setData(Qt.ItemDataRole.UserRole, res)

		# Ajustar columnas
		header = self.table.horizontalHeader()
		header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
		header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)  # Artista stretch
		header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)  # Titulo stretch

		# Habilitar el sorting por click en header AHORA
		self.table.setSortingEnabled(True)

		# Seleccionar primera fila
		if self.table.rowCount() > 0:
			self.table.selectRow(0)

	def accept_selection(self):
		current_row = self.table.currentRow()
		if current_row >= 0:
			self.selected_data = self.table.item(current_row, 0).data(Qt.ItemDataRole.UserRole)
			self.accept()
		else:
			self.reject()


# --- DIALOGO DE EDICIÓN DE METADATOS ---
class MetadataEditorDialog(QDialog):
	def __init__(self, metadata, file_path, api_key, parent=None):
		super().__init__(parent)
		self.setWindowTitle("Editar Etiquetas 🏷️")
		self.resize(600, 350)
		self.file_path = file_path
		self.api_key = api_key

		layout = QVBoxLayout(self)

		# Botón AcoustID Arriba
		self.btn_acoustid = QPushButton("🆔 Autocompletar con AcoustID")
		self.btn_acoustid.setStyleSheet("background-color: #673AB7; color: white; padding: 8px; font-weight: bold;")
		self.btn_acoustid.clicked.connect(self.run_acoustid)
		layout.addWidget(self.btn_acoustid)

		# Formulario
		form_layout = QFormLayout()
		self.inp_artist = QLineEdit(metadata.get("artist", ""))
		self.inp_album = QLineEdit(metadata.get("album", ""))
		self.inp_title = QLineEdit(metadata.get("title", ""))
		self.inp_date = QLineEdit(metadata.get("date", ""))
		self.inp_track = QLineEdit(metadata.get("track", ""))

		# Estilo de inputs
		style = "background: #333; color: white; padding: 5px; border: 1px solid #555;"
		for inp in [
			self.inp_artist,
			self.inp_album,
			self.inp_title,
			self.inp_date,
			self.inp_track,
		]:
			inp.setStyleSheet(style)

		form_layout.addRow("👤 Artista:", self.inp_artist)
		form_layout.addRow("💿 Álbum:", self.inp_album)
		form_layout.addRow("🎵 Título:", self.inp_title)
		form_layout.addRow("📅 Año/Fecha:", self.inp_date)
		form_layout.addRow("🔢 Track N°:", self.inp_track)

		layout.addLayout(form_layout)

		# Botones estándar
		buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
		buttons.accepted.connect(self.accept)
		buttons.rejected.connect(self.reject)
		layout.addWidget(buttons)

	def run_acoustid(self):
		if not self.file_path:
			return
		self.btn_acoustid.setText("⌛ Consultando...")
		self.btn_acoustid.setEnabled(False)
		QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)

		# Usamos el worker existente, pero instanciado aquí
		self.worker = AcoustIDWorker(self.file_path, self.api_key)
		self.worker.finished.connect(self.on_acoustid_finished)
		self.worker.start()

	def on_acoustid_finished(self, results, error):
		QApplication.restoreOverrideCursor()
		self.btn_acoustid.setText("🆔 Autocompletar con AcoustID")
		self.btn_acoustid.setEnabled(True)

		if error:
			QMessageBox.warning(self, "Error", error)
			return

		if not results:
			QMessageBox.information(self, "Nada", "No se encontraron coincidencias.")
			return

		# Abrir selección
		dlg = AcoustIDSelectionDialog(results, self)
		if dlg.exec():
			data = dlg.selected_data
			if data:
				if data.get("artist"):
					self.inp_artist.setText(data.get("artist"))
				if data.get("album"):
					self.inp_album.setText(data.get("album"))
				if data.get("title"):
					self.inp_title.setText(data.get("title"))
				if data.get("date"):
					self.inp_date.setText(data.get("date"))
				# Track count no es track number, AcoustID no siempre da el track number exacto del archivo,
				# pero a veces viene en la metadata. Por ahora dejaremos track igual o vacío si no hay data.
				# (La API básica devuelve info del release, no necesariamente qué track es el archivo de audio específico salvo fingerprint match exacto en álbum)

	def get_data(self):
		return {
			"artist": self.inp_artist.text().strip(),
			"album": self.inp_album.text().strip(),
			"title": self.inp_title.text().strip(),
			"date": self.inp_date.text().strip(),
			"track": self.inp_track.text().strip(),
		}


# --- WIDGET VIZUALIZADOR DE IMAGEN (ZOOM + PAN) ---
class ZoomPanImageViewer(QWidget):
	"""Widget para ver una sola imagen con zoom y pan (mouse)."""

	def __init__(self, pixmap, parent=None):
		super().__init__(parent)
		self.pixmap = pixmap
		self.zoom_factor = 1.0
		self.offset = QPoint(0, 0)
		self.last_mouse_pos = QPoint()
		self.dragging = False
		self.setMouseTracking(True)
		self.setCursor(Qt.CursorShape.OpenHandCursor)
		self.setBackgroundRole(QPalette.ColorRole.Base)
		self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

	def paintEvent(self, event):
		painter = QPainter(self)
		painter.setRenderHint(QPainter.RenderHint.Antialiasing)
		painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

		# Fondo negro
		painter.fillRect(self.rect(), Qt.GlobalColor.black)

		if not self.pixmap:
			return

		# Calcular tamaño de dibujo
		base_w = self.pixmap.width()
		base_h = self.pixmap.height()

		# Escalado inicial para ajustar a la ventana (fit)
		scale_fit = min(self.width() / base_w, self.height() / base_h)
		# Factor final
		current_scale = scale_fit * self.zoom_factor

		draw_w = int(base_w * current_scale)
		draw_h = int(base_h * current_scale)

		# Centro del widget + offset de pan
		center_x = self.width() // 2 + self.offset.x()
		center_y = self.height() // 2 + self.offset.y()

		# Rectángulo destino centrado
		target_rect = QRect(center_x - draw_w // 2, center_y - draw_h // 2, draw_w, draw_h)

		painter.drawPixmap(target_rect, self.pixmap)

	def mousePressEvent(self, event: QMouseEvent):
		if event.button() == Qt.MouseButton.LeftButton:
			self.dragging = True
			self.last_mouse_pos = event.pos()
			self.setCursor(Qt.CursorShape.ClosedHandCursor)

	def mouseMoveEvent(self, event: QMouseEvent):
		if event.buttons() & Qt.MouseButton.LeftButton and self.dragging:
			delta = event.pos() - self.last_mouse_pos
			self.offset += delta
			self.last_mouse_pos = event.pos()
			self.update()

	def mouseReleaseEvent(self, event):
		if event.button() == Qt.MouseButton.LeftButton:
			self.dragging = False
			self.setCursor(Qt.CursorShape.OpenHandCursor)

	def wheelEvent(self, event: QWheelEvent):
		delta = event.angleDelta().y()
		if delta > 0:
			self.zoom_factor *= 1.1
		else:
			self.zoom_factor *= 0.9
			self.zoom_factor = max(0.1, self.zoom_factor)  # Evitar zoom 0
		self.update()


# --- WIDGET DE COMPARACIÓN (Slider + Zoom Sync) ---
class ComparisonWidget(QWidget):
	def __init__(self, pixmap_old, pixmap_new, parent=None):
		super().__init__(parent)
		self.pixmap_old = pixmap_old
		self.pixmap_new = pixmap_new
		self.slider_pos = 0.5  # 0.0 (izq) a 1.0 (der)
		self.zoom_factor = 1.0
		self.offset = QPoint(0, 0)
		self.last_mouse_pos = QPoint()
		self.dragging = False
		self.setMouseTracking(True)
		self.setCursor(Qt.CursorShape.SplitHCursor)
		self.setBackgroundRole(QPalette.ColorRole.Base)
		self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

	def paintEvent(self, event):
		painter = QPainter(self)
		painter.setRenderHint(QPainter.RenderHint.Antialiasing)
		painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

		# Fondo negro
		painter.fillRect(self.rect(), Qt.GlobalColor.black)

		if not self.pixmap_old or not self.pixmap_new:
			return

		# Calcular geometría centrada y con zoom
		# Asumimos que queremos mostrar las imágenes centradas
		# Usamos el tamaño de la imagen nueva como base de referencia si son distintas
		base_w = self.pixmap_new.width()
		base_h = self.pixmap_new.height()

		# Escalado para ajustar a la ventana inicialmente
		scale_fit = min(self.width() / base_w, self.height() / base_h)
		current_scale = scale_fit * self.zoom_factor

		draw_w = int(base_w * current_scale)
		draw_h = int(base_h * current_scale)

		center_x = self.width() // 2 + self.offset.x()
		center_y = self.height() // 2 + self.offset.y()

		target_rect = QRect(center_x - draw_w // 2, center_y - draw_h // 2, draw_w, draw_h)

		# Línea de división (x en coordenadas del widget)
		split_x = int(target_rect.left() + target_rect.width() * self.slider_pos)

		# Asegurar límites del split dentro del rect de la imagen
		split_x = max(target_rect.left(), min(split_x, target_rect.right()))

		# DIBUJAR IMAGEN VIEJA (Izquierda / Fondo)
		# Recorte: desde el inicio hasta el split
		painter.save()
		painter.setClipRect(
			target_rect.left(),
			target_rect.top(),
			split_x - target_rect.left(),
			target_rect.height(),
		)
		# Escalar la vieja para que coincida visualmente si tienen distinto tamaño (ajuste best-fit)
		painter.drawPixmap(target_rect, self.pixmap_old)
		painter.restore()

		# DIBUJAR IMAGEN NUEVA (Derecha / Overlay)
		painter.save()
		painter.setClipRect(
			split_x,
			target_rect.top(),
			target_rect.right() - split_x,
			target_rect.height(),
		)
		painter.drawPixmap(target_rect, self.pixmap_new)
		painter.restore()

		# DIBUJAR LÍNEA DEL SLIDER
		pen = QPen(QColor("#4a90e2"))
		pen.setWidth(2)
		painter.setPen(pen)
		painter.drawLine(split_x, target_rect.top(), split_x, target_rect.bottom())

		# Indicadores de texto
		painter.setPen(Qt.GlobalColor.white)
		if split_x > target_rect.left() + 40:
			painter.drawText(target_rect.left() + 10, target_rect.bottom() - 10, "VIEJA")
		if split_x < target_rect.right() - 40:
			painter.drawText(target_rect.right() - 50, target_rect.bottom() - 10, "NUEVA")

	def mousePressEvent(self, event: QMouseEvent):
		if event.button() == Qt.MouseButton.LeftButton:
			self.dragging = True
			self.last_mouse_pos = event.pos()
			# Si el clic es cerca del centro, quizás quiere mover el slider,
			# pero simplifiquemos: Drag mueve la imagen (pan), movimiento simple mueve el slider.
			# Mejor: Click+Drag = Pan. Movimiento sin click = Slider update (si está sobre la imagen).

	def mouseMoveEvent(self, event: QMouseEvent):
		if event.buttons() & Qt.MouseButton.LeftButton:
			# Panning
			delta = event.pos() - self.last_mouse_pos
			self.offset += delta
			self.last_mouse_pos = event.pos()
			self.update()
		else:
			# Actualizar posición del slider basada en X relativo al ancho del widget
			# (Un poco hacky pero funcional para comparar rápido)
			# Para hacerlo más preciso, debería ser relativo al rect de la imagen, pero el rect cambia.
			# Usamos una aproximación global.
			self.slider_pos = max(0.0, min(1.0, event.position().x() / self.width()))
			self.update()

	def mouseReleaseEvent(self, event):
		if event.button() == Qt.MouseButton.LeftButton:
			self.dragging = False

	def wheelEvent(self, event: QWheelEvent):
		delta = event.angleDelta().y()
		if delta > 0:
			self.zoom_factor *= 1.1
		else:
			self.zoom_factor *= 0.9
			self.zoom_factor = max(0.1, self.zoom_factor)  # Límite mínimo
		self.update()


class ComparisonDialog(QDialog):
	def __init__(self, pixmap_old, pixmap_new, parent=None):
		super().__init__(parent)
		self.setWindowTitle("Comparación: Actual vs Nueva (Mové el mouse izq/der)")
		self.resize(1000, 800)
		layout = QVBoxLayout(self)
		layout.setContentsMargins(0, 0, 0, 0)

		self.comp_widget = ComparisonWidget(pixmap_old, pixmap_new)
		layout.addWidget(self.comp_widget)

		""" info_lbl = QLabel(
			"Controles: Mover mouse = Deslizar | Rueda = Zoom | Click+Arrastrar = Mover Imagen"
		)
		info_lbl.setStyleSheet("background: #222; color: #aaa; padding: 5px;")
		info_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
		layout.addWidget(info_lbl) """


# --- WIDGET DE IMAGEN DRAGGABLE ---
class DraggableImageLabel(QLabel):
	imageDropped = pyqtSignal(str)
	doubleClicked = pyqtSignal()

	def __init__(self, parent=None):
		super().__init__(parent)
		self.setAcceptDrops(True)
		self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
		self.customContextMenuRequested.connect(self.show_context_menu)
		self.setAlignment(Qt.AlignmentFlag.AlignCenter)
		self.full_pixmap = None  # Guarda la imagen original sin escalar
		self.default_style = "border: 1px solid #555; background-color: #222; border-radius: 4px;"
		self.hover_style = "border: 2px dashed #4a90e2; background-color: #333; border-radius: 4px;"
		self.setStyleSheet(self.default_style)
		self.setMinimumSize(300, 1000)
		self.setToolTip("Tirame una imagen acá, doble clic para ver full size, o clic derecho para opciones.")

	def dragEnterEvent(self, event: QDragEnterEvent):
		if event.mimeData().hasUrls():
			urls = event.mimeData().urls()
			if urls and urls[0].isLocalFile():
				f = urls[0].toLocalFile().lower()
				if f.endswith((".jpg", ".jpeg", ".png", ".bmp", ".webp")):
					event.acceptProposedAction()
					self.setStyleSheet(self.hover_style)

	def dragLeaveEvent(self, event):
		self.setStyleSheet(self.default_style)

	def dropEvent(self, event: QDropEvent):
		urls = event.mimeData().urls()
		if urls and urls[0].isLocalFile():
			path = urls[0].toLocalFile()
			self.imageDropped.emit(path)
			event.acceptProposedAction()
		self.setStyleSheet(self.default_style)

	def mouseDoubleClickEvent(self, event):
		if self.pixmap() and not self.pixmap().isNull():
			self.doubleClicked.emit()

	def show_context_menu(self, pos):
		menu = QMenu(self)

		action_copy = QAction("📋 Copiar Imagen", self)
		action_copy.triggered.connect(self.copy_to_clipboard)
		if self.pixmap() is None or self.pixmap().isNull():
			action_copy.setEnabled(False)
		menu.addAction(action_copy)

		action_preview = QAction("🔍 Ver en grande", self)
		action_preview.triggered.connect(self.doubleClicked.emit)
		if self.pixmap() is None or self.pixmap().isNull():
			action_preview.setEnabled(False)
		menu.addAction(action_preview)

		menu.exec(self.mapToGlobal(pos))

	def copy_to_clipboard(self):
		# Copiamos la full resolution si está disponible, sino la que se ve
		source_pixmap = self.full_pixmap if self.full_pixmap else self.pixmap()
		if source_pixmap and not source_pixmap.isNull():
			QApplication.clipboard().setPixmap(source_pixmap)
			# Feedback inmediato visual
			QToolTip.showText(QCursor.pos(), "¡Imagen Copiada! 📋", self)


# --- DIALOGO PREVIEW SIMPLE (CON ZOOM/PAN) ---
class ImagePreviewDialog(QDialog):
	def __init__(self, pixmap, title="Vista Previa"):
		super().__init__()
		self.setWindowTitle(title)
		self.resize(1000, 800)

		# Layout principal
		layout = QVBoxLayout(self)
		layout.setContentsMargins(0, 0, 0, 0)  # Maximizar espacio para la imagen

		self.viewer = ZoomPanImageViewer(pixmap)
		layout.addWidget(self.viewer)


# --- FUNCIÓN ESTÁTICA PARA WORKERS ---
def scan_file_info(path):
	"""
	Lee la resolución y el título usando Mutagen y FFprobe.
	Ejecutada por workers en paralelo.
	Retorna: (path, width, height, artist)
	"""
	w, h = 0, 0
	artist = os.path.basename(path)

	# 1. Extraer Título y Resolución (Fallback) con Mutagen
	try:
		if path.lower().endswith(".flac"):
			f = FLAC(path)
			# Extraer título
			if "artist" in f:
				artist = f["artist"][0]

			# Extraer res si está disponible aquí
			if f.pictures:
				w, h = f.pictures[0].width, f.pictures[0].height

		elif path.lower().endswith(".m4a"):
			m = MP4(path)
			# Extraer título (átomo ©nam)
			if m.tags and "\xa9ART" in m.tags:
				artist = m.tags["\xa9ART"][0]

			# Extraer res si está disponible aquí (QImage)
			if m.tags and "covr" in m.tags:
				img = QImage.fromData(bytes(m.tags["covr"][0]))
				if not img.isNull():
					w, h = img.width(), img.height()
	except Exception as e:  # noqa: BLE001
		print(f"Error leyendo metadata: {e}")

	# 2. Intentar mejorar/confirmar resolución con FFprobe (más rápido y robusto para streams)
	if shutil.which("ffprobe"):
		try:
			# Comando: ffprobe -v error -select_streams v:0 -show_entries stream=width,height -of csv=s=x:p=0 "archivo"
			cmd = [
				"ffprobe",
				"-v",
				"error",
				"-select_streams",
				"v:0",
				"-show_entries",
				"stream=width,height",
				"-of",
				"csv=s=x:p=0",
				path,
			]
			flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
			res = subprocess.run(
				cmd,
				capture_output=True,
				text=True,
				creationflags=flags,
				check=False,
			)
			if res.returncode == 0 and res.stdout.strip():
				parts = res.stdout.strip().split("x")
				if len(parts) == 2:
					w, h = int(parts[0]), int(parts[1])
		except (OSError, subprocess.SubprocessError, ValueError):
			pass

	return path, w, h, artist


# --- Hilo de trabajo: Escáner de Biblioteca (Paralelo) ---
class LibraryScanner(QThread):
	progress_update = pyqtSignal(int)
	scan_completed = pyqtSignal(list)

	def __init__(self, files):
		super().__init__()
		self.files = files

	def run(self):
		results = []
		count = 0

		# Usamos 16 workers como pediste para maximizar I/O
		with concurrent.futures.ThreadPoolExecutor(max_workers=16) as executor:
			# Mapeamos la función a los archivos
			future_to_file = {executor.submit(scan_file_info, f): f for f in self.files}

			for future in concurrent.futures.as_completed(future_to_file):
				try:
					# Obtenemos el resultado (path, w, h, title)
					results.append(future.result())
				except Exception:  # noqa: BLE001, S110
					pass

				count += 1
				self.progress_update.emit(count)

		self.scan_completed.emit(results)


def fetch_itunes_artwork(artist="", album="", title="", mode="album", session=None):
	"""Realiza búsqueda en iTunes y retorna URLs con carátulas en máxima resolución."""
	s = session or create_session()
	url = "https://itunes.apple.com/search"
	if mode == "title":
		params = {
			"term": title,
			"media": "music",
			"entity": "song",
			"limit": 5,
		}
	else:
		term = f"{artist} {album}".strip() or title
		params = {
			"term": term,
			"media": "music",
			"entity": "album",
			"limit": 5,
		}

	resp = s.get(url, params=params, timeout=10)
	resp.raise_for_status()
	data = resp.json()

	results = []
	for item in data.get("results", []):
		if "artworkUrl100" in item:
			meta = {
				"artist": item.get("artistName", ""),
				"album": item.get("collectionName", ""),
			}
			results.append(
				{
					"url": item["artworkUrl100"].replace("100x100bb", "10000x10000bb"),
					"source": "iTunes 🍏",
					"metadata": meta,
				}
			)
	return results


def fetch_deezer_artwork(artist="", album="", title="", mode="album", session=None):
	"""Realiza búsqueda en Deezer y retorna URLs con carátulas en máxima resolución."""
	s = session or create_session()
	if mode == "title":
		url = "https://api.deezer.com/search"
		params = {"q": f'track:"{title}"', "limit": 5}
	else:
		url = "https://api.deezer.com/search/album"
		q = f'artist:"{artist}" album:"{album}"' if (artist and album) else f'"{artist} {album}"'.strip()
		params = {"q": q, "limit": 5}

	resp = s.get(url, params=params, timeout=10)
	resp.raise_for_status()
	data = resp.json()

	results = []
	for item in data.get("data", []):
		if mode == "title":
			album_obj = item.get("album", {})
			url_img = album_obj.get("cover_xl", album_obj.get("cover_big"))
			meta = {
				"artist": item.get("artist", {}).get("name", ""),
				"album": album_obj.get("title", ""),
			}
		else:
			url_img = item.get("cover_xl", item.get("cover_big"))
			meta = {
				"artist": item.get("artist", {}).get("name", ""),
				"album": item.get("title", ""),
			}

		if url_img:
			results.append(
				{
					"url": url_img.replace("1000x1000", "1400x1400").replace("500x500", "1400x1400"),
					"source": "Deezer 🎹",
					"metadata": meta,
				}
			)
	return results


# --- Hilo de trabajo: Buscador Unificado (iTunes + Deezer Fallback) ---
class ArtSearchWorker(QThread):
	# Retorna lista de dicts: [{'path': str, 'source': str, 'res': tuple}, ...]
	finished = pyqtSignal(list, str)
	log = pyqtSignal(str, str)  # Mensaje, Color

	def __init__(self, artist, album, base_temp_path=None, title="", mode="standard"):
		super().__init__()
		self.artist = artist
		self.album = album
		self.title = title
		self.base_temp_path = base_temp_path  # base_temp_path sirve como prefijo opcional
		self.mode = mode
		self.session = create_session()
		self.temp_dir = tempfile.TemporaryDirectory(prefix="art_search_")

	def cleanup(self):
		"""Limpia el directorio temporal aislado del worker."""
		if hasattr(self, "temp_dir") and self.temp_dir is not None:
			try:
				self.temp_dir.cleanup()
			except Exception:  # noqa: BLE001, S110
				pass

	def run(self):
		# Logging explícito
		if self.mode == "title":
			self.log.emit(f"Buscando el tema: {self.title}", "#aaa")
		else:
			self.log.emit(f"Buscando disco: {self.artist} - {self.album}", "#aaa")

		# Listas de candidatos (URLs)
		candidates = self.search_itunes() + self.search_deezer()

		# Deduplicar URLs
		seen_urls = set()
		unique_candidates = []
		for c in candidates:
			if c["url"] not in seen_urls:
				unique_candidates.append(c)
				seen_urls.add(c["url"])

		candidates = unique_candidates[:6]  # Top 6

		if not candidates:
			self.finished.emit([], "No encontré nada en iTunes ni Deezer 🤷‍♂️.")
			return

		# 3. Descargar en directorio temporal aislado y medir resolución
		final_results = []
		self.log.emit("Descargando carátulas para comparar calidad...", "#aaa")

		for i, item in enumerate(candidates):
			path = os.path.join(self.temp_dir.name, f"candidate_{i}.jpg")
			if self.download_image(item["url"], path):
				img = QImage(path)
				if not img.isNull():
					w, h = img.width(), img.height()
					final_results.append(
						{
							"path": path,
							"source": item["source"],
							"metadata": item.get("metadata", {}),
							"res": (w, h),
							"area": w * h,
						}
					)

		# Ordenar por tamaño (descendente) para mostrar la mejor primero
		final_results.sort(key=lambda x: x["area"], reverse=True)
		msg = "" if final_results else "Falló la descarga de imágenes, qué bajón."
		self.finished.emit(final_results, msg)

	def search_itunes(self):
		try:
			self.log.emit(f"[ITUNES] Request: {self.artist} {self.album} {self.title}", "#aaa")
			return fetch_itunes_artwork(
				artist=self.artist,
				album=self.album,
				title=self.title,
				mode=self.mode,
				session=self.session,
			)
		except Exception as e:  # noqa: BLE001
			self.log.emit(f"Error iTunes: {e}", "#ff5555")
			return []

	def search_deezer(self):
		try:
			self.log.emit(f"[DEEZER] Request: {self.artist} {self.album} {self.title}", "#aaa")
			return fetch_deezer_artwork(
				artist=self.artist,
				album=self.album,
				title=self.title,
				mode=self.mode,
				session=self.session,
			)
		except Exception as e:  # noqa: BLE001
			self.log.emit(f"Error Deezer: {e}", "#ff5555")
			return []

	def download_image(self, url, path):
		try:
			r = self.session.get(url, stream=True, timeout=15)
			r.raise_for_status()
			with open(path, "wb") as f:
				f.writelines(r.iter_content(1024))
			return True
		except Exception as e:  # noqa: BLE001
			self.log.emit(f"Error descarga: {e}", "#ff5555")
			return False


# Worker genérico para Links directos (Deezer/iTunes/URL)
class SingleDownloadWorker(QThread):
	finished = pyqtSignal(list, str)
	log = pyqtSignal(str, str)

	def __init__(self, mode, data, output_path, country=None):
		super().__init__()
		self.mode = mode  # 'deezer_link', 'itunes_link', 'url'
		self.data = data
		self.country = country
		self.output_path = output_path
		self.session = create_session()

	def run(self):
		try:
			meta = {}
			source = "URL"
			final_url = ""

			self.log.emit(f"Procesando link: {self.mode}", "#aaa")

			if self.mode == "deezer_link":
				api_url = f"https://api.deezer.com/album/{self.data}"
				d = self.session.get(api_url, timeout=10).json()
				if "error" in d:
					raise RuntimeError(d["error"].get("message"))
				final_url = d.get("cover_xl", d.get("cover_big", "")).replace("1000x1000", "1400x1400")
				source = "Deezer Link 🔗"
				meta = {
					"artist": d.get("artist", {}).get("name", ""),
					"album": d.get("title", ""),
				}

			elif self.mode == "itunes_link":
				params = {"id": self.data}
				if self.country:
					params["country"] = self.country  # Añadir código de país si existe

				d = self.session.get("https://itunes.apple.com/lookup", params=params).json()
				if d["resultCount"] == 0:
					raise ValueError(f"ID no encontrado (Verificá la región) {params}")
				item = d["results"][0]
				final_url = item["artworkUrl100"].replace("100x100bb", "10000x10000bb")
				source = "iTunes Link 🍏"
				meta = {
					"artist": item.get("artistName", ""),
					"album": item.get("collectionName", ""),
				}

			elif self.mode == "url":
				final_url = self.data
				source = "URL Directa 🌐"

			if not final_url:
				raise ValueError("No se encontró URL de imagen")

			# Descargar
			self.log.emit("Bajando imagen...", "#aaa")
			r = self.session.get(final_url, stream=True, timeout=15)
			r.raise_for_status()
			with open(self.output_path, "wb") as f:
				f.writelines(r.iter_content(1024))

			img = QImage(self.output_path)
			if img.isNull():
				raise ValueError("La imagen está pinchada (corrupta)")

			res = [
				{
					"path": self.output_path,
					"source": source,
					"metadata": meta,
					"res": (img.width(), img.height()),
					"area": img.width() * img.height(),
				}
			]
			self.finished.emit(res, "")

		except Exception as e:  # noqa: BLE001
			self.log.emit(f"Error procesando link: {e}", "#ff5555")
			self.finished.emit([], str(e))


# --- Hilo de trabajo: AcoustID/MusicBrainz ---
class AcoustIDWorker(QThread):
	# Retorna lista de resultados, error
	finished = pyqtSignal(list, str)
	log = pyqtSignal(str, str)

	def __init__(self, path, api_key):
		super().__init__()
		self.path = path
		self.api_key = api_key

	def run(self):
		try:
			import acoustid  # Importación tardía para no romper si no se usa

			self.log.emit("Sacando la huella (fingerprint)...", "#aaa")

			# Calculamos fingerprint
			duration, fp = acoustid.fingerprint_file(self.path)

			self.log.emit("Consultando a los dioses (MusicBrainz/AcoustID)...", "#aaa")

			# Hacemos lookup solicitando metadatos de grabaciones y lanzamientos
			resp = acoustid.lookup(self.api_key, fp, duration, meta=["recordings", "releases"])

			results = resp.get("results", [])
			if not results:
				self.finished.emit([], "No encontré nada en AcoustID, che.")
				return

			self.log.emit(pprint.pprint(results), "#aaa")

			# Procesar resultados para devolver una lista limpia
			parsed_results = []

			for res in results:
				score_val = res.get("score", 0)
				score_percent = int(score_val * 100)

				# Ignorar coincidencias muy malas
				if score_val < 0.4:
					continue

				recordings = res.get("recordings", [])
				for rec in recordings:
					title = rec.get("title", "")

					# Artistas
					artists_list = [a["name"] for a in rec.get("artists", [])]
					artist = ", ".join(artists_list)

					# Álbumes (puede haber varios, tomamos el primero que venga para simplificar)
					album = ""
					date = ""
					country = ""
					track_count = ""

					releases = rec.get("releases", [])
					if releases:
						# Tomar el primer release como referencia
						rel = releases[0]
						album = rel.get("title", "")
						country = rel.get("country", "")
						track_count = rel.get("track_count", 0)

						# Fecha: puede ser dict o string
						r_date = rel.get("date", "")
						if isinstance(r_date, dict):
							date = str(r_date.get("year", ""))
						elif isinstance(r_date, str):
							date = r_date[:4]

					# Agregar a la lista
					parsed_results.append(
						{
							"score": score_percent,
							"title": title,
							"artist": artist,
							"album": album,
							"date": date,
							"country": country,
							"track_count": track_count,
						}
					)

			# Ordenar por fecha ASCENDENTE (viejos arriba), y si no hay fecha, al final ("9999").
			# Luego por score descendente.
			def date_sort_key(item):
				d = item.get("date", "")
				if not d:
					return "9999"  # Las sin fecha al fondo
				return d

			parsed_results.sort(key=lambda x: (date_sort_key(x), -x["score"]))

			if not parsed_results:
				self.finished.emit([], "Las coincidencias son muy malas, mejor ni te las muestro.")
			else:
				self.finished.emit(parsed_results, "")

		except ImportError:
			self.finished.emit([], "Error: Falta la librería 'pyacoustid'. Instalala, rata.")
		except Exception as e:  # noqa: BLE001
			# Es probable que falte fpcalc si falla fingerprint_file
			err_msg = str(e)
			if "fpcalc" in err_msg.lower() or "fingerprint" in err_msg.lower():
				err_msg = "Error: No se encontró 'fpcalc' o falló el fingerprint."
			self.finished.emit([], err_msg)


# --- MPRIS INTEGRATION ---
class MPRISInterface:
	"""
	<node>
			<interface name="org.mpris.MediaPlayer2.Player">
					<method name="PlayPause"/>
					<method name="Play"/>
					<method name="Pause"/>
					<method name="Next"/>
					<method name="Previous"/>
					<method name="Stop"/>
					<property name="PlaybackStatus" type="s" access="read"/>
					<property name="CanControl" type="b" access="read"/>
					<property name="CanPause" type="b" access="read"/>
					<property name="CanPlay" type="b" access="read"/>
					<property name="CanGoNext" type="b" access="read"/>
					<property name="CanGoPrevious" type="b" access="read"/>
					<property name="Metadata" type="a{sv}" access="read"/>
			</interface>
			<interface name="org.mpris.MediaPlayer2">
					<property name="Identity" type="s" access="read"/>
					<property name="CanQuit" type="b" access="read"/>
					<property name="CanRaise" type="b" access="read"/>
					<property name="SupportedUriSchemes" type="as" access="read"/>
					<property name="SupportedMimeTypes" type="as" access="read"/>
			</interface>
	</node>
	"""

	PropertiesChanged = None  # Injectado por pydbus

	def __init__(self, app):
		self.app = app

	def PlayPause(self):
		self.app.toggle_playback()

	def Play(self):
		self.app.player.play()

	def Pause(self):
		self.app.player.pause()

	def Next(self):
		self.app.next_file()

	def Previous(self):
		self.app.prev_file()

	def Stop(self):
		self.app.player.stop()

	@property
	def PlaybackStatus(self):
		if self.app.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
			return "Playing"
		elif self.app.player.playbackState() == QMediaPlayer.PlaybackState.PausedState:
			return "Paused"
		return "Stopped"

	@property
	def CanControl(self):
		return True

	@property
	def CanPause(self):
		return True

	@property
	def CanPlay(self):
		return True

	@property
	def CanGoNext(self):
		return True

	@property
	def CanGoPrevious(self):
		return True

	@property
	def Metadata(self):
		title = self.app.inp_title.text() or "Desconocido"
		artist = self.app.inp_artist.text() or "Desconocido"
		album = self.app.inp_album.text() or "Desconocido"

		# Metadata estandar MPRIS
		return {
			"mpris:trackid": GLib.Variant("s", f"/org/mpris/MediaPlayer2/Track/{max(0, self.app.current_index)}"),
			"xesam:title": GLib.Variant("s", title),
			"xesam:artist": GLib.Variant("as", [artist]),
			"xesam:album": GLib.Variant("s", album),
		}

	@property
	def Identity(self):
		return "Gestor de Carátulas ⭐⭐⭐"

	@property
	def CanQuit(self):
		return False

	@property
	def CanRaise(self):
		return False

	@property
	def SupportedUriSchemes(self):
		return ["file"]

	@property
	def SupportedMimeTypes(self):
		return ["audio/flac", "audio/mp4", "audio/mpeg", "audio/x-m4a"]


class AlbumArtManager(QMainWindow):
	def __init__(self):
		super().__init__()
		self.setWindowTitle("🦫 Gestor de Carátulas del Carpincho - Edición Subcampeón del Mundo 🇦🇷 ⭐⭐⭐")
		self.resize(1400, 950)

		# Ícono oficial del carpincho
		icon_path = Path(__file__).resolve().parent / "icon.png"
		if icon_path.exists():
			self.setWindowIcon(QIcon(str(icon_path)))

		# Variables de estado
		self.files_to_process = []
		self.current_index = -1
		self.current_audio_path = None
		self.candidates = []
		self.current_candidate_index = 0

		# Definir directorio temporal (para descarga momentánea)
		base_temp = "/tmp" if os.path.exists("/tmp") else __import__("tempfile").gettempdir()
		self.temp_download_path = os.path.join(base_temp, "temp_cover_main.jpg")
		self.temp_search_base = os.path.join(base_temp, "temp_search_base")
		self.downloaded_image_path = None

		# Sistema de Caché Persistente
		self.cache_dir = os.path.join(os.path.expanduser("~"), ".cache", "album_art_manager")
		# Fallback para Windows si .cache no es común
		if sys.platform == "win32":
			self.cache_dir = os.path.join(
				os.getenv("LOCALAPPDATA", os.path.expanduser("~")),
				"album_art_manager_cache",
			)
		os.makedirs(self.cache_dir, exist_ok=True)

		# Audio
		self.player = QMediaPlayer()
		self.audio_output = QAudioOutput()
		self.player.setAudioOutput(self.audio_output)
		self.player.playbackStateChanged.connect(self.update_play_button_ui)

		self.set_dark_theme()
		self.init_ui()
		self.setup_shortcuts()
		self.log_message("Arrancando la maquinaria. Esperando carpeta...", "#4CAF50")

		# --- REGISTRAR MPRIS (D-Bus) ---
		if HAS_MPRIS:
			try:
				self.bus = SessionBus()
				self.mpris_interface = MPRISInterface(self)
				# Registramos la app en el sistema con el Path oficial estricto
				self.bus.publish(
					"org.mpris.MediaPlayer2.AlbumArtManager",
					("/org/mpris/MediaPlayer2", self.mpris_interface),
				)
				self.log_message("Conectado al sistema MPRIS (D-Bus) 🐧", "#00BCD4")

				# TIMER MAGICO WAYLAND: Forza a Qt a procesar el GLib event loop
				# Previene que D-Bus quede colgado en algunos sistemas y entornos Linux.
				self.glib_timer = QTimer(self)
				self.glib_timer.timeout.connect(self.spin_glib)
				self.glib_timer.start(50)
			except Exception as e:  # noqa: BLE001
				self.log_message(f"No se pudo iniciar MPRIS: {e}", "#ff9800")
		else:
			self.log_message("Falta pydbus para integrarse a MPRIS. (pip install pydbus)", "#ff9800")

		# --- TECLAS MULTIMEDIA DEL TECLADO (Nativas de Qt) ---
		QShortcut(QKeySequence(Qt.Key.Key_MediaPlay), self).activated.connect(self.player.play)
		QShortcut(QKeySequence(Qt.Key.Key_MediaPause), self).activated.connect(self.player.pause)
		QShortcut(QKeySequence(Qt.Key.Key_MediaTogglePlayPause), self).activated.connect(self.toggle_playback)
		QShortcut(QKeySequence(Qt.Key.Key_MediaNext), self).activated.connect(self.next_file)
		QShortcut(QKeySequence(Qt.Key.Key_MediaPrevious), self).activated.connect(self.prev_file)

		# --- CLI Arguments Support ---
		# Si pasan un directorio como argumento, lo cargamos de una.
		if len(sys.argv) > 1 and os.path.isdir(sys.argv[1]):
			# Usamos un timer de un solo disparo para cargar después de que la UI esté lista
			QTimer.singleShot(100, lambda: self.load_directory(sys.argv[1]))

	def spin_glib(self):
		"""Procesa los eventos de GLib D-Bus si el dispatcher unix de Qt no lo hace."""
		if HAS_MPRIS:
			ctx = GLib.main_context_default()
			while ctx.pending():
				ctx.iteration(False)

	def update_mpris_metadata(self):
		"""Notifica a D-Bus que cambiaron los metadatos de la canción actual."""
		if (
			HAS_MPRIS
			and hasattr(self, "mpris_interface")
			and getattr(self.mpris_interface, "PropertiesChanged", None) is not None
		):
			try:
				self.mpris_interface.PropertiesChanged(
					"org.mpris.MediaPlayer2.Player",
					{"Metadata": self.mpris_interface.Metadata},
					[],
				)
			except Exception:  # noqa: BLE001, S110
				pass

	def update_play_button_ui(self, state):
		"""Syncs the play button text with the actual media player state and MPRIS."""
		if state == QMediaPlayer.PlaybackState.PlayingState:
			self.btn_play.setText("⏸️ Aguantá un toque")
		else:
			self.btn_play.setText("▶️ Escuchar")

		if (
			HAS_MPRIS
			and hasattr(self, "mpris_interface")
			and getattr(self.mpris_interface, "PropertiesChanged", None) is not None
		):
			try:
				self.mpris_interface.PropertiesChanged(
					"org.mpris.MediaPlayer2.Player",
					{"PlaybackStatus": self.mpris_interface.PlaybackStatus},
					[],
				)
			except Exception:  # noqa: BLE001, S110
				pass

	def set_dark_theme(self):
		"""Configura una paleta oscura bien facherita."""
		# Estilo explícito para asegurar legibilidad en Tooltips y Scrollbars facheros
		self.setStyleSheet("""
			QWidget { background-color: #353535; color: white; }
			QToolTip { color: white; background-color: #2b2b2b; border: 1px solid #767676; }
			QLineEdit { background: #444; border: 1px solid #555; padding: 5px; border-radius: 4px; }
			QPushButton { background-color: #555; border-radius: 5px; padding: 5px; }
			QPushButton:hover { background-color: #666; }
			QListWidget { background: #2b2b2b; border: 1px solid #444; }
			QListWidget::item:selected { background: #4a90e2; }
			QSplitter::handle { background-color: #444; width: 2px; }

			/* Log Center Styles */
			QListWidget#log_center {
				background-color: #1e1e1e;
				font-family: Consolas, Monaco, monospace;
				font-size: 11px;
				border-top: 2px solid #444;
			}

			/* Scrollbars Facheros */
			QScrollBar:vertical {
				border: none;
				background: #2b2b2b;
				width: 10px;
				margin: 0px 0px 0px 0px;
			}
			QScrollBar::handle:vertical {
				background: #555;
				min-height: 20px;
				border-radius: 5px;
			}
			QScrollBar::handle:vertical:hover {
				background: #777;
			}
			QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
				border: none;
				background: none;
			}
			QScrollBar:horizontal {
				border: none;
				background: #2b2b2b;
				height: 10px;
				margin: 0px 0px 0px 0px;
			}
			QScrollBar::handle:horizontal {
				background: #555;
				min-width: 20px;
				border-radius: 5px;
			}
			QScrollBar::handle:horizontal:hover {
				background: #777;
			}
			QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
				border: none;
				background: none;
			}
		""")

	def init_ui(self):
		# Widget Central principal es un Stack (páginas)
		self.stack = QStackedWidget()
		self.setCentralWidget(self.stack)

		# Page 1: Welcome
		page1 = QWidget()
		l1 = QVBoxLayout(page1)
		l1.setAlignment(Qt.AlignmentFlag.AlignCenter)
		btn_load = QPushButton("📂 Abrir el Boliche (Carpeta)")
		btn_load.setFixedSize(300, 80)
		btn_load.setStyleSheet("font-size: 18px; background-color: #4a90e2; color: white; font-weight: bold;")
		btn_load.clicked.connect(lambda: self.load_directory())
		l1.addWidget(QLabel("Gestor de Carátulas"))
		l1.addWidget(btn_load)
		self.stack.addWidget(page1)

		# Page 2: Editor
		page2 = QWidget()

		# --- MODIFICADO: Usar QSplitter para sidebar redimensionable ---
		main_splitter = QSplitter(Qt.Orientation.Horizontal)
		layout_page2 = QVBoxLayout(page2)
		layout_page2.setContentsMargins(0, 0, 0, 0)
		layout_page2.addWidget(main_splitter)

		# --- IZQUIERDA: SPLITTER VERTICAL (Sidebar + Log) ---
		left_splitter = QSplitter(Qt.Orientation.Vertical)
		main_splitter.addWidget(left_splitter)

		# 1. Sidebar (Lista de archivos) + Filtro
		sidebar_container = QWidget()
		sidebar_layout = QVBoxLayout(sidebar_container)
		sidebar_layout.setContentsMargins(0, 0, 0, 0)
		sidebar_layout.setSpacing(0)

		# Input de Filtro
		self.inp_filter = QLineEdit()
		self.inp_filter.setPlaceholderText("🔎 Filtrar lista (F3)...")
		self.inp_filter.setClearButtonEnabled(True)
		self.inp_filter.setFocusPolicy(Qt.FocusPolicy.ClickFocus)  # No agarrar foco por defecto
		self.inp_filter.setStyleSheet("""
			QLineEdit {
				background-color: #2b2b2b;
				color: #eee;
				border: none;
				border-bottom: 1px solid #444;
				padding: 8px;
				font-size: 13px;
			}
			QLineEdit:focus {
				border-bottom: 1px solid #4a90e2;
				background-color: #333;
			}
		""")
		# --- BUSCÁ ESTA PARTE EN init_ui() ---
		# self.inp_filter.textChanged.connect(self.filter_sidebar) # <-- BORRÁ O COMENTÁ ESTA LÍNEA

		# --- AGREGÁ ESTO EN SU LUGAR ---
		self.filter_timer = QTimer()
		self.filter_timer.setSingleShot(True)
		self.filter_timer.setInterval(300)  # Espera 300ms después de la última tecla
		self.filter_timer.timeout.connect(self.apply_filter)

		self.inp_filter.textChanged.connect(self.on_filter_text_changed)
		# -------------------------------
		sidebar_layout.addWidget(self.inp_filter)

		self.sidebar = QListWidget()
		self.sidebar.setStyleSheet("""
			QListWidget { background-color: #2b2b2b; border-right: 1px solid #444; font-size: 14px; color: #ccc; border-top: none; }
			QListWidget::item { padding: 8px; border-bottom: 1px solid #333; }
			QListWidget::item:selected { background-color: #4a90e2; color: white; }
		""")
		# Conectamos currentItemChanged para manejar tanto clics como flechas del teclado
		self.sidebar.currentItemChanged.connect(self.on_sidebar_selection_changed)

		sidebar_layout.addWidget(self.sidebar)
		left_splitter.addWidget(sidebar_container)

		# 2. Log Center (Notificaciones)
		self.log_list = QListWidget()
		self.log_list.setObjectName("log_center")
		self.log_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)  # No seleccionable para puro log
		self.log_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # No robar foco
		left_splitter.addWidget(self.log_list)

		# Configuración inicial del splitter vertical (Sidebar ocupa 70%, Log 30%)
		left_splitter.setStretchFactor(0, 7)
		left_splitter.setStretchFactor(1, 3)

		# --- CONTENIDO DERECHA ---
		right_container = QWidget()
		right_l = QVBoxLayout(right_container)
		right_l.setContentsMargins(30, 10, 30, 10)
		main_splitter.addWidget(right_container)

		# Configuración inicial del splitter (proporciones)
		main_splitter.setStretchFactor(0, 1)  # Izquierda
		main_splitter.setStretchFactor(1, 3)  # Derecha

		# Metadata Inputs
		meta_l = QHBoxLayout()
		self.inp_artist = QLineEdit()
		self.inp_artist.setPlaceholderText("Artista / Banda")
		self.inp_album = QLineEdit()
		self.inp_album.setPlaceholderText("Disco / Placa")

		# BOTÓN APPLE MUSIC
		btn_apple = QPushButton("")
		btn_apple.setFixedSize(40, 40)
		btn_apple.setToolTip("Abrir en Apple Music")
		btn_apple.setStyleSheet(
			"background-color: #fa2d48; color: white; font-weight: bold; font-size: 16px;"
		)  # Apple Red
		btn_apple.clicked.connect(self.open_apple_music)

		btn_search = QPushButton("🔍")
		btn_search.setFixedSize(40, 40)
		btn_search.setToolTip("Mandar fruta en iTunes/Deezer (Enter)")
		btn_search.setStyleSheet("background-color: #00BCD4; color: white; font-weight: bold;")  # Cyan
		btn_search.clicked.connect(lambda: self.search_manual(force_refresh=True))

		meta_l.addWidget(QLabel("🎤"))
		meta_l.addWidget(self.inp_artist)
		meta_l.addWidget(btn_apple)  # Botón Apple pegado al artista
		meta_l.addWidget(QLabel("💿"))
		meta_l.addWidget(self.inp_album)
		meta_l.addWidget(btn_search)
		right_l.addLayout(meta_l)

		# 2. Input Título de Canción (Modificado para copiar fácil)
		title_l = QHBoxLayout()
		self.inp_title = QLineEdit()
		self.inp_title.setPlaceholderText("Nombre del Tema")

		# Botón búsqueda por título
		btn_search_title = QPushButton("🔍")
		btn_search_title.setFixedSize(40, 40)
		btn_search_title.setToolTip("Buscar por Tema (Deezer/iTunes)")
		btn_search_title.setStyleSheet("background-color: #03A9F4; color: white; font-weight: bold;")  # Light Blue
		btn_search_title.clicked.connect(self.search_by_title)

		title_l.addWidget(QLabel("🎵"))
		title_l.addWidget(self.inp_title)
		title_l.addWidget(btn_search_title)
		right_l.addLayout(title_l)

		# Imagenes
		img_l = QHBoxLayout()
		self.panel_curr = self.create_img_panel("💿 Lo que hay")
		self.panel_new = self.create_img_panel("✨ La posta")

		# Conectar eventos
		self.panel_curr["img"].doubleClicked.connect(lambda: self.show_full_preview(self.panel_curr["img"]))
		self.panel_new["img"].doubleClicked.connect(lambda: self.show_full_preview(self.panel_new["img"]))
		self.panel_new["img"].imageDropped.connect(self.handle_dropped_image)

		img_l.addWidget(self.panel_curr["frame"])
		img_l.addWidget(self.panel_new["frame"])

		# --- MODIFICADO: Contenedor de imágenes con mayor prioridad de estiramiento
		img_container_widget = QWidget()
		img_container_layout = QVBoxLayout(img_container_widget)
		img_container_layout.setContentsMargins(0, 0, 0, 0)
		img_container_layout.addLayout(img_l)
		right_l.addWidget(img_container_widget, stretch=5)  # Stretch alto para imágenes

		# --- PANEL DE DIAGNÓSTICO ---
		self.diag_frame = QFrame()
		self.diag_frame.setStyleSheet("background: #2a2a2a; border: 1px solid #444; border-radius: 4px; padding: 2px;")
		# Policy para que ocupe lo mínimo posible
		self.diag_frame.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

		self.diag_layout = QHBoxLayout(self.diag_frame)
		self.diag_layout.setSpacing(1)
		self.diag_layout.setContentsMargins(5, 5, 5, 5)

		self.lbl_diag_match = QLabel("✅ Metadatos joya")
		self.lbl_diag_pad = QLabel("ℹ️ Aspecto OK")
		self.lbl_diag_cache = QLabel("ℹ️ Nueva búsqueda")

		# Estilos para diagnostics
		self.style_warn = "color: #ff9800; font-weight: bold;"
		self.style_ok = "color: #4CAF50;"
		self.style_info = "color: #aaa;"

		self.diag_layout.addWidget(self.lbl_diag_match)
		self.diag_layout.addWidget(self.lbl_diag_pad)
		self.diag_layout.addWidget(self.lbl_diag_cache)
		right_l.addWidget(self.diag_frame)

		# Acciones
		act_l = QHBoxLayout()
		self.btn_quit = QPushButton("🚪 Rajemos")
		self.btn_quit.clicked.connect(self.close)
		self.btn_quit.setStyleSheet("background-color: #D32F2F; color: white;")  # Red

		# Botón Custom
		self.btn_custom = QPushButton("🖼️ Subite una vos")
		self.btn_custom.clicked.connect(self.load_custom_image)
		self.btn_custom.setStyleSheet("background-color: #607D8B; color: white;")

		# Nav Candidatos
		self.btn_prev_cand = QPushButton("⬅️")
		self.btn_prev_cand.clicked.connect(self.prev_candidate)
		self.btn_prev_cand.hide()
		self.btn_prev_cand.setStyleSheet("background-color: #009688; color: white;")  # Teal

		self.lbl_cand_idx = QLabel("")
		self.lbl_cand_idx.hide()

		self.btn_next_cand = QPushButton("➡️")
		self.btn_next_cand.clicked.connect(self.next_candidate)
		self.btn_next_cand.hide()
		self.btn_next_cand.setStyleSheet("background-color: #009688; color: white;")  # Teal

		# --- BOTÓN PEGAR DEL PORTAPAPELES ---
		self.btn_paste = QPushButton("📋 Pegar")
		self.btn_paste.setToolTip("Pegar imagen o link desde el portapapeles")
		self.btn_paste.clicked.connect(self.paste_clipboard)
		self.btn_paste.setStyleSheet("background-color: #795548; color: white;")  # Brownish

		self.btn_compare = QPushButton("🆚 Ver qué onda (Ctrl+D)")
		self.btn_compare.clicked.connect(self.open_comparison)
		self.btn_compare.setEnabled(False)
		self.btn_compare.setStyleSheet("background-color: #3F51B5; color: white;")  # Indigo

		self.btn_play = QPushButton("▶️ Escuchar")
		self.btn_play.clicked.connect(self.toggle_playback)
		self.btn_play.setStyleSheet("background-color: #FF9800; color: white; font-weight: bold;")  # Orange

		# --- BOTÓN ACOUSTID ---
		self.btn_identify = QPushButton("🆔 ACOUSTID")
		self.btn_identify.setToolTip("Identificar canción con AcoustID/MusicBrainz")
		self.btn_identify.setStyleSheet("background-color: #673AB7; color: white; font-weight: bold;")  # Deep Purple
		self.btn_identify.clicked.connect(self.identify_song)

		# NUEVO: Botón Editar Metadata
		self.btn_edit_meta = QPushButton("📝 Editar Etiquetas")
		self.btn_edit_meta.setToolTip("Editar Etiquetas")
		self.btn_edit_meta.setStyleSheet("background-color: #607D8B; color: white; font-weight: bold;")
		self.btn_edit_meta.clicked.connect(self.open_metadata_editor)

		# Botón Aplicar
		self.btn_apply = QPushButton("🔥 MANDALE MECHA")
		self.btn_apply.setStyleSheet("background-color: #555; color: #aaa; font-weight: bold;")
		self.btn_apply.clicked.connect(self.apply_cover)
		self.btn_apply.setEnabled(False)

		act_l.addWidget(self.btn_quit)
		act_l.addStretch()
		act_l.addWidget(self.btn_prev_cand)
		act_l.addWidget(self.lbl_cand_idx)
		act_l.addWidget(self.btn_next_cand)
		act_l.addWidget(self.btn_compare)
		act_l.addWidget(self.btn_play)
		act_l.addWidget(self.btn_paste)
		act_l.addWidget(self.btn_custom)
		act_l.addWidget(self.btn_edit_meta)
		act_l.addWidget(self.btn_identify)
		act_l.addWidget(self.btn_apply)
		right_l.addLayout(act_l)

		self.stack.addWidget(page2)

	# --- Helper para mostrar mensajes de estado en el LOG CENTER ---
	def log_message(self, message, color="#ccc"):
		"""Agrega un mensaje al log center con timestamp y color."""
		timestamp = datetime.datetime.now(datetime.UTC).astimezone().strftime("%H:%M:%S")
		full_text = f"[{timestamp}] {message}"

		print(full_text)  # También imprimir en consola para debugging

		item = QListWidgetItem(message)
		item.setForeground(QColor(color))

		self.log_list.addItem(item)
		self.log_list.scrollToBottom()

	def create_img_panel(self, title):
		f = QFrame()
		f.setStyleSheet("background: #222; border-radius: 8px;")
		l = QVBoxLayout(f)
		lbl_t = QLabel(title)
		lbl_t.setAlignment(Qt.AlignmentFlag.AlignCenter)
		lbl_t.setStyleSheet("font-weight: bold;")
		img = DraggableImageLabel()
		lbl_i = QLabel("-")
		lbl_i.setAlignment(Qt.AlignmentFlag.AlignCenter)
		lbl_i.setStyleSheet("color: #aaa;")
		l.addWidget(lbl_t)
		l.addWidget(img)
		l.addWidget(lbl_i)
		return {"frame": f, "title": lbl_t, "img": img, "info": lbl_i}

	def on_filter_text_changed(self, text):
		"""Se llama cada vez que tipeás una letra. Reinicia el contador."""
		self.current_filter_text = text
		self.filter_timer.start()  # Si ya estaba contando, vuelve a empezar a los 300ms

	def apply_filter(self):
		"""Esta es la función que hace el laburo pesado, recién cuando terminás de tipear."""
		text = getattr(self, "current_filter_text", "").lower().strip()
		search_terms = text.split()

		for i in range(self.sidebar.count()):
			item = self.sidebar.item(i)
			item_text = item.text().lower()

			match = all(term in item_text for term in search_terms)
			item.setHidden(not match)

	def open_apple_music(self):
		"""Abre la página del artista en Apple Music (búsqueda)."""
		artist = self.inp_artist.text().strip()
		if not artist:
			self.log_message("Che, poné un artista antes de buscar en Apple Music.", "#ff9800")
			return

		# URL de búsqueda de Apple Music
		url = f"https://music.apple.com/us/search?term={quote(artist)}"
		webbrowser.open(url)
		self.log_message(f"Abriendo Apple Music para: {artist}", "#fa2d48")

		# URL de búsqueda de Deezer
		# url = f"https://www.deezer.com/search/{quote(artist)}/artist"
		# webbrowser.open(url)
		# self.log_message(f"Abriendo Deezer para: {artist}", "#a238ff")

	def get_extended_metadata(self, path):
		data = {"artist": "", "album": "", "title": "", "date": "", "track": ""}
		try:
			if path.endswith(".flac"):
				f = FLAC(path)
				data["artist"] = f.get("artist", [""])[0]
				data["album"] = f.get("album", [""])[0]
				data["title"] = f.get("title", [""])[0]
				data["date"] = f.get("date", [""])[0]
				data["track"] = f.get("tracknumber", [""])[0]
			elif path.endswith(".m4a"):
				m = MP4(path)
				data["artist"] = m.tags.get("\xa9ART", [""])[0]
				data["album"] = m.tags.get("\xa9alb", [""])[0]
				data["title"] = m.tags.get("\xa9nam", [""])[0]
				data["date"] = m.tags.get("\xa9day", [""])[0]
				trkn = m.tags.get("trkn", [(0, 0)])[0]
				if trkn[0] > 0:
					data["track"] = str(trkn[0])
		except Exception as e:  # noqa: BLE001
			print(f"Metadata read error: {e}")
		return data

	def save_metadata_to_file(self, path, data):
		# data has artist, album, title, date, track
		try:
			if path.endswith(".flac"):
				f = FLAC(path)
				if data["artist"]:
					f["artist"] = [data["artist"]]
				if data["album"]:
					f["album"] = [data["album"]]
				if data["title"]:
					f["title"] = [data["title"]]
				if data["date"]:
					f["date"] = [data["date"]]
				if data["track"]:
					f["tracknumber"] = [data["track"]]
				f.save()
			elif path.endswith(".m4a"):
				m = MP4(path)
				if m.tags is None:
					m.add_tags()
				if data["artist"]:
					m.tags["\xa9ART"] = [data["artist"]]
				if data["album"]:
					m.tags["\xa9alb"] = [data["album"]]
				if data["title"]:
					m.tags["\xa9nam"] = [data["title"]]
				if data["date"]:
					m.tags["\xa9day"] = [data["date"]]
				if data["track"]:
					try:
						t = int(data["track"])
						# Preserve total if exists
						current = m.tags.get("trkn", [(0, 0)])[0]
						total = current[1] if len(current) > 1 else 0
						m.tags["trkn"] = [(t, total)]
					except (ValueError, TypeError, IndexError):
						pass
				m.save()
			return True
		except Exception as e:  # noqa: BLE001
			self.log_message(f"Error guardando metadatos: {e}", "#ff5555")
			return False

	def open_metadata_editor(self):
		"""Abre el diálogo para editar metadatos."""
		if not self.current_audio_path:
			return

		# Leer metadata completa del archivo
		current_meta = self.get_extended_metadata(self.current_audio_path)

		dlg = MetadataEditorDialog(current_meta, self.current_audio_path, ACOUSTID_API_KEY, self)

		if dlg.exec():
			new_data = dlg.get_data()

			# Guardar en archivo inmediatamente
			if self.save_metadata_to_file(self.current_audio_path, new_data):
				self.log_message("Etiquetas guardadas en el archivo.", "#4CAF50")

				# Actualizar UI Inputs
				self.inp_artist.setText(new_data["artist"])
				self.inp_album.setText(new_data["album"])
				self.inp_title.setText(new_data["title"])

				# Actualizar Sidebar
				item = self.sidebar.currentItem()
				if item:
					artist_txt = new_data["artist"] if new_data["artist"] else "Desconocido"
					title_txt = new_data["title"] if new_data["title"] else os.path.basename(self.current_audio_path)
					item.setText(f"{artist_txt} - {title_txt}")

				# Forzar una nueva búsqueda de carátula si cambiaron artista/álbum
				if new_data["artist"] and new_data["album"]:
					self.search_manual(force_refresh=True)

	def setup_shortcuts(self):
		QShortcut(QKeySequence("Ctrl+Left"), self).activated.connect(self.prev_candidate)
		QShortcut(QKeySequence("Ctrl+Right"), self).activated.connect(self.next_candidate)

		# Navegación Archivos (Mantenido)
		QShortcut(QKeySequence("Ctrl+Up"), self).activated.connect(self.prev_file)
		QShortcut(QKeySequence("Ctrl+Down"), self).activated.connect(self.next_file)

		QShortcut(QKeySequence("Ctrl+Return"), self).activated.connect(self.apply_cover)
		QShortcut(QKeySequence("Ctrl+Enter"), self).activated.connect(self.apply_cover)

		# Shortcut para el filtro
		QShortcut(QKeySequence("F3"), self).activated.connect(self.inp_filter.setFocus)

		# Nuevo shortcut para comparar
		QShortcut(QKeySequence("Ctrl+D"), self).activated.connect(self.open_comparison)

		QShortcut(QKeySequence("Ctrl+Q"), self).activated.connect(self.close)
		QShortcut(QKeySequence("Ctrl+Space"), self).activated.connect(self.toggle_playback)
		QShortcut(QKeySequence("Ctrl+O"), self).activated.connect(self.load_custom_image)

	def keyPressEvent(self, event):
		# Prioridad absoluta a Ctrl+V
		if event.key() == Qt.Key.Key_V and (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
			self.paste_clipboard()
			event.accept()
			return

		# Para todo lo demás, comportamiento estándar (dejar escribir en inputs)
		if isinstance(self.focusWidget(), QLineEdit):
			super().keyPressEvent(event)
			return

		# Navegación general con flechas si no hay input enfocado
		if event.key() == Qt.Key.Key_Up:
			self.prev_file()
			event.accept()
		elif event.key() == Qt.Key.Key_Down:
			self.next_file()
			event.accept()
		else:
			super().keyPressEvent(event)

	def load_directory(self, path=None):
		if not path:
			path = QFileDialog.getExistingDirectory(self, "Elegir Antro (Carpeta)")
		if not path:
			return

		self.files_to_process = []
		for root, _, files in os.walk(path):
			for f in files:
				if f.lower().endswith((".flac", ".m4a")):
					self.files_to_process.append(os.path.join(root, f))

		if not self.files_to_process:
			QMessageBox.warning(self, "Vacío", "No hay archivos de audio compatibles, che.")
			self.log_message("Moco: Carpeta vacía o sin archivos compatibles.", "#ff5555")
			return

		self.log_message(f"Cargando {len(self.files_to_process)} temas...", "#aaa")

		# 2. Configurar Barra de Progreso
		pd = QProgressDialog(
			"Abriendo el boliche...",
			"Pará la mano",
			0,
			len(self.files_to_process),
			self,
		)
		pd.setWindowModality(Qt.WindowModality.WindowModal)

		# 3. Iniciar Scanner Paralelo
		self.scanner = LibraryScanner(self.files_to_process)
		self.scanner.progress_update.connect(pd.setValue)
		self.scanner.scan_completed.connect(self.on_scan_done)
		pd.show()
		self.scanner.start()

	def on_scan_done(self, results):
		self.sidebar.clear()

		# Ordenar según criterio solicitado:
		# 1. Imágenes menores a 1500px (Prioridad 0)
		# 2. Imágenes de 1500px exactos (Prioridad 1)
		# 3. Imágenes mayores a 1500px (Prioridad 2)

		def sort_key(item):
			path, w, h, _ = item
			# Grupo 0: Menores a 1500
			if w < 1500 or h < 1500:
				return 0, path
			# Grupo 1: Exactamente 1500 (Standard)
			elif w == 1500 and h == 1500:
				return 1, path
			# Grupo 2: Mayores a 1500
			else:
				return 2, path

		results.sort(key=sort_key)

		self.files_to_process = [r[0] for r in results]  # Reordenar lista interna

		# Inicializar contadores
		count_key_0 = 0  # Menores
		count_key_1 = 0  # Exactos
		count_key_2 = 0  # Mayores

		for path, w, h, artist in results:
			# --- CONTEO ---
			if w < 1500 or h < 1500:
				count_key_0 += 1
			elif w == 1500 and h == 1500:
				count_key_1 += 1
			else:
				count_key_2 += 1

			# --- UI SIDEBAR ---
			item = QListWidgetItem(f"{artist} - {os.path.basename(path)}")
			if (w == 1500 and h == 1500) or (w == 3000 and h == 3000):
				item.setForeground(QColor("#4CAF50"))
				item.setText(item.text() + " ✅")
				item.setToolTip(f"Alta Calidad: {w}x{h}")
			else:
				item.setToolTip(f"Resolución actual: {w}x{h}")
			self.sidebar.addItem(item)

		# --- IMPRIMIR ESTADÍSTICAS ---
		print("-" * 30)
		print("RESUMEN DE ESCANEO:")
		print(f"Key 0 (Chicas < 1500px):  {count_key_0}")
		print(f"Key 1 (Exactas 1500px):   {count_key_1}")
		print(f"Key 2 (Grandes > 1500px): {count_key_2}")
		print("-" * 30)

		# Cambiar a la vista del editor
		self.stack.setCurrentIndex(1)
		if self.sidebar.count() > 0:
			self.sidebar.setCurrentRow(0)
			self.sidebar.setFocus()  # Asegurar foco en sidebar

		self.log_message(
			f"Escaneo finalizado. {len(results)} temas cargados. (S:{count_key_0} / E:{count_key_1} / L:{count_key_2})",
			"#4CAF50",
		)

	def on_sidebar_selection_changed(self):
		"""Maneja el cambio de selección en el sidebar (Click o Teclado)."""
		idx = self.sidebar.currentRow()
		if idx >= 0:
			self.current_index = idx
			self.load_file(self.files_to_process[idx])

	def load_file(self, path):
		"""Lógica central para cargar el archivo seleccionado."""
		self.current_audio_path = path
		was_playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
		self.player.setSource(QUrl.fromLocalFile(path))
		if was_playing:
			self.player.play()

		# Reset UI
		self.panel_new["img"].clear()
		self.panel_new["img"].setText("...")
		self.panel_new["info"].setText("-")
		self.candidates = []
		self.update_nav_ui()
		self.btn_apply.setEnabled(False)
		self.btn_apply.setStyleSheet("background-color: #555; color: #aaa; font-weight: bold;")
		self.btn_compare.setEnabled(False)
		self.reset_diagnostics()

		# Leer metadatos
		artist, album, title = "", "", ""
		try:
			_, _w, _h, _t_scan = scan_file_info(path)  # Usamos helper existente
			# Extracción simple para UI
			if path.endswith(".flac"):
				f = FLAC(path)
				artist = f.get("artist", [""])[0]
				album = f.get("album", [""])[0]
				title = f.get("title", [""])[0]
				# Cover actual
				if f.pictures:
					self.set_panel_image(self.panel_curr, f.pictures[0].data)
				else:
					self.panel_curr["img"].setText("Sin imagen")
			elif path.endswith(".m4a"):
				m = MP4(path)
				artist = m.tags.get("\xa9ART", [""])[0]
				album = m.tags.get("\xa9alb", [""])[0]
				title = m.tags.get("\xa9nam", [""])[0]
				if "covr" in m.tags:
					self.set_panel_image(self.panel_curr, m.tags["covr"][0])
				else:
					self.panel_curr["img"].setText("Sin imagen")
		except Exception as e:  # noqa: BLE001
			print(f"Error leyendo archivo: {e}")
			self.log_message(f"Error leyendo metadatos: {e}", "#ff5555")

		self.inp_artist.setText(artist)
		self.inp_album.setText(album)
		self.inp_title.setText(title)
		self.panel_curr["title"].setText(os.path.basename(path))
		self.log_message(f"Cargado: {os.path.basename(path)}", "#aaa")

		# Auto-search si es baja calidad
		self.search_manual()

	def identify_song(self):
		"""Inicia el proceso de identificación por huella de audio."""
		if not self.current_audio_path:
			return

		if "acoustid" not in sys.modules:
			QMessageBox.warning(
				self,
				"Falta Librería",
				"Tenés que instalar 'pyacoustid' y tener 'fpcalc' en el PATH para usar esto.\n\npip install pyacoustid",
			)
			self.log_message("Error: falta pyacoustid o fpcalc.", "#ff5555")
			return

		# Deshabilitar botón para evitar doble click
		self.btn_identify.setEnabled(False)
		self.btn_identify.setStyleSheet("background-color: #444; color: #aaa;")  # Visualmente deshabilitado

		self.log_message("Consultando a los oráculos del AcoustID...", "#673AB7")
		QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)

		self.id_worker = AcoustIDWorker(self.current_audio_path, ACOUSTID_API_KEY)
		self.id_worker.log.connect(self.log_message)
		self.id_worker.finished.connect(self.on_identification_complete)
		self.id_worker.start()

	def on_identification_complete(self, results_list, error):
		QApplication.restoreOverrideCursor()

		# Rehabilitar botón con su color original
		self.btn_identify.setEnabled(True)
		self.btn_identify.setStyleSheet("background-color: #673AB7; color: white; font-weight: bold;")

		if error:
			self.log_message(error, "#ff5555")
			QMessageBox.warning(self, "Kilombo en la identificación", error)
			return

		if not results_list:
			self.log_message("No cazamos ni una.", "#ff9800")
			return

		# Abrir diálogo de selección
		dlg = AcoustIDSelectionDialog(results_list, self)
		if dlg.exec():
			data = dlg.selected_data
			if data:
				found_artist = data.get("artist", "")
				found_title = data.get("title", "")
				found_album = data.get("album", "")

				if found_artist:
					self.inp_artist.setText(found_artist)
				if found_title:
					self.inp_title.setText(found_title)
				if found_album:
					self.inp_album.setText(found_album)

				self.log_message(f"Metadatos actualizados: {found_artist} - {found_title}", "#4CAF50")
				# Auto-buscar carátula con los nuevos datos
				self.search_manual(force_refresh=True)
		else:
			self.log_message("Identificación cancelada por el usuario.", "#aaa")

	def search_manual(self, force_refresh=False):
		"""Inicia la búsqueda usando el texto de los inputs."""
		artist = self.inp_artist.text().strip()
		album = self.inp_album.text().strip()
		if not artist or not album:
			return

		# --- REVISAR CACHÉ PERSISTENTE ---
		# Usamos Base64 para generar un nombre de archivo único y estable entre reinicios
		# urlsafe_b64encode evita caracteres como '/' que rompen paths
		cache_key = base64.urlsafe_b64encode(f"{artist}_{album}".lower().encode()).decode() + ".jpg"
		cache_path = os.path.join(self.cache_dir, cache_key)

		if not force_refresh and os.path.exists(cache_path):
			# Simular resultado de caché como candidato
			QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
			img = QImage(cache_path)
			res = [
				{
					"path": cache_path,
					"source": "Caché ⚡",
					"metadata": {"artist": artist, "album": album},
					"res": (img.width(), img.height()),
					"area": img.width() * img.height(),
				}
			]
			# QTimer.singleShot(200, lambda: self.on_search_done(res, ""))
			self.on_search_done(res, "")
			self.log_message("Sacando del caché...", "#aaa")
			return

		# Si no está en caché (o es chico), buscamos online
		self.panel_new["img"].setText("⌛ Buscando en iTunes/Deezer...")
		QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
		self.search_worker = ArtSearchWorker(artist, album, self.temp_search_base, mode="standard")
		self.search_worker.finished.connect(self.on_search_done)
		self.search_worker.log.connect(self.log_message)  # Conectar logs del thread
		self.search_worker.start()

	def search_by_title(self):
		"""Busca usando solo el título de la canción."""
		title = self.inp_title.text().strip()
		if not title:
			return

		self.panel_new["img"].setText("⌛ Buscando por Tema...")
		QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
		# Pasamos title y mode="title"
		self.search_worker = ArtSearchWorker("", "", self.temp_search_base, title=title, mode="title")
		self.search_worker.finished.connect(self.on_search_done)
		self.search_worker.log.connect(self.log_message)  # Conectar logs del thread
		self.search_worker.start()

	def on_search_done(self, results, error):
		QApplication.restoreOverrideCursor()

		if not results:
			self.panel_new["img"].setText(f"Error: {error}" if error else "Nada che")
			self.log_message(f"No hubo suerte: {error}", "#ff5555")
			return

		# Guardamos los candidatos
		self.candidates = results
		self.current_candidate_index = 0

		# Mostrar el primero (el mejor según sort)
		self.show_candidate(0)
		self.update_nav_ui()

		self.btn_apply.setEnabled(True)
		self.btn_apply.setStyleSheet("background-color: #2e7d32; color: white; font-weight: bold;")
		self.btn_compare.setEnabled(True)
		self.log_message(f"Listo el pollo. {len(results)} imágenes encontradas.", "#4CAF50")

	def show_candidate(self, idx):
		if not self.candidates:
			return
		c = self.candidates[idx]
		self.downloaded_image_path = c["path"]  # Para que apply use este

		# Cargar imagen en panel
		img = QImage(c["path"])
		if not img.isNull():
			# Guardar referencia full
			self.panel_new["img"].full_pixmap = QPixmap.fromImage(img)
			self.panel_new["img"].setPixmap(
				self.panel_new["img"].full_pixmap.scaled(
					1000,
					1000,
					Qt.AspectRatioMode.KeepAspectRatio,
					Qt.TransformationMode.SmoothTransformation,
				)
			)
			self.panel_new["img"].setText("")

			# Texto info
			self.panel_new["title"].setText(f"Nueva: {c['source']}")
			self.panel_new["info"].setText(
				f"📐 {c['res'][0]}x{c['res'][1]} | 💾 {os.path.getsize(c['path']) // 1024} KB"
			)

			if c["res"][0] > 2700 or c["res"][1] > 2700:
				self.panel_new["info"].setStyleSheet("color: #4CAF50;")  # Verde para alta res
			elif c["res"][0] < 900 or c["res"][1] < 900:
				self.panel_new["info"].setStyleSheet("color: #ff9800;")  # Naranja para baja res
			else:
				self.panel_new["info"].setStyleSheet("color: #aaa;")  # Normal

			# Actualizar diagnósticos
			self.run_diagnostics(c, img)

	def run_diagnostics(self, candidate, qimage):
		# 1. Metadatos
		meta = candidate.get("metadata", {})
		in_art = self.inp_artist.text()
		in_alb = self.inp_album.text()

		match_art = similar(in_art, meta.get("artist", "")) > 0.8
		match_alb = similar(in_alb, meta.get("album", "")) > 0.8

		source = candidate["source"]
		# Lista de fuentes que no tienen metadatos confiables o son locales
		ignored_sources = ["Caché", "URL", "Tu Archivo", "Arrastrada"]

		# Si la fuente empieza con alguna de las ignoradas, saltamos la validación
		if any(source.startswith(s) for s in ignored_sources):
			self.lbl_diag_match.setText("👽 Origen turbio/local")
			self.lbl_diag_match.setStyleSheet(self.style_info)
		elif match_art and match_alb:
			self.lbl_diag_match.setText("✅ Metadatos joya")
			self.lbl_diag_match.setStyleSheet(self.style_ok)
		else:
			txt = f"⚠️ Ojo: {meta.get('artist', '?')} - {meta.get('album', '?')}"
			self.lbl_diag_match.setText(txt[:130])
			self.lbl_diag_match.setStyleSheet(self.style_warn)

		# 2. Padding (Aspect Ratio)
		ratio = qimage.width() / qimage.height()
		if 0.95 < ratio < 1.05:
			self.lbl_diag_pad.setText("⬜ Cuadrada perfecta")
			self.lbl_diag_pad.setStyleSheet(self.style_ok)
		else:
			self.lbl_diag_pad.setText("⬛ No es cuadrada: Se va a rellenar")
			self.lbl_diag_pad.setStyleSheet(self.style_info)

		# 3. Resolución
		w, h = qimage.width(), qimage.height()
		if w < 900 or h < 900:
			self.lbl_diag_pad.setText(f"⚠️ Muy chica: {w}x{h}")
			self.lbl_diag_pad.setStyleSheet(self.style_warn)

		# 4. Origen
		if "Caché" in candidate["source"]:
			self.lbl_diag_cache.setText("⚡ Del Caché")
		else:
			self.lbl_diag_cache.setText("☁️ De Internet")

	def reset_diagnostics(self):
		for l in [
			self.lbl_diag_match,
			self.lbl_diag_pad,
			self.lbl_diag_cache,
		]:
			l.setText(" ")
			l.setStyleSheet(self.style_info)

	def prev_candidate(self):
		if len(self.candidates) > 1:
			self.current_candidate_index = (self.current_candidate_index - 1) % len(self.candidates)
			self.show_candidate(self.current_candidate_index)
			self.lbl_cand_idx.setText(f"{self.current_candidate_index + 1}/{len(self.candidates)}")

	def next_candidate(self):
		if len(self.candidates) > 1:
			self.current_candidate_index = (self.current_candidate_index + 1) % len(self.candidates)
			self.show_candidate(self.current_candidate_index)
			self.lbl_cand_idx.setText(f"{self.current_candidate_index + 1}/{len(self.candidates)}")

	def prev_file(self):
		if self.current_index > 0:
			self.sidebar.setCurrentRow(self.current_index - 1)

	def next_file(self):
		if self.current_index < self.sidebar.count() - 1:
			self.sidebar.setCurrentRow(self.current_index + 1)

	def update_nav_ui(self):
		has_multi = len(self.candidates) > 1
		self.btn_prev_cand.setVisible(has_multi)
		self.btn_next_cand.setVisible(has_multi)
		self.lbl_cand_idx.setVisible(has_multi)
		if has_multi:
			self.lbl_cand_idx.setText(f"1/{len(self.candidates)}")

	# --- UTILIDADES IMAGEN ---
	def set_panel_image(self, panel, data):
		img = QImage.fromData(data)
		if img.isNull():
			return
		panel["img"].full_pixmap = QPixmap.fromImage(img)
		panel["img"].setPixmap(
			panel["img"].full_pixmap.scaled(
				1000,
				1000,
				Qt.AspectRatioMode.KeepAspectRatio,
				Qt.TransformationMode.SmoothTransformation,
			)
		)
		panel["img"].setText("")
		panel["info"].setText(f"📐 {img.width()}x{img.height()} | 💾 {len(data) // 1024} KB")

	def load_custom_image(self):
		file_path, _ = QFileDialog.getOpenFileName(self, "Elegí la imagen, fiera", "", "Imágenes (*.jpg *.jpeg *.png)")
		if file_path:
			# FIX: Adaptar a la estructura de lista de candidatos
			img = QImage(file_path)
			w, h = 0, 0
			if not img.isNull():
				w, h = img.width(), img.height()

			result_list = [
				{
					"path": file_path,
					"source": "Tu Archivo 📂",
					"metadata": {},
					"res": (w, h),
					"area": w * h,
				}
			]
			# Delegamos a on_search_done
			self.on_search_done(result_list, "")
			self.log_message(f"Imagen personalizada cargada: {os.path.basename(file_path)}", "#aaa")

	def show_full_preview(self, label):
		if label.full_pixmap:
			ImagePreviewDialog(label.full_pixmap).exec()

	def open_comparison(self):
		p1 = self.panel_curr["img"].full_pixmap
		p2 = self.panel_new["img"].full_pixmap
		if p1 and p2:
			ComparisonDialog(p1, p2, self).exec()

	def handle_dropped_image(self, path):
		# Crear estructura de candidato artificial
		img = QImage(path)
		if not img.isNull():
			cand = {
				"path": path,
				"source": "Arrastrada 🖱️",
				"metadata": {},
				"res": (img.width(), img.height()),
				"area": img.width() * img.height(),
			}
			self.on_search_done([cand], "")
			self.log_message(f"Imagen arrastrada recibida: {os.path.basename(path)}", "#aaa")

	def paste_clipboard(self):
		cb = QApplication.clipboard()
		md = cb.mimeData()

		if md.hasImage():
			img = cb.image()
			if not img.isNull():
				img.save(self.temp_download_path, "JPG")
				self.handle_dropped_image(self.temp_download_path)
				self.log_message("Imagen pegada, un espectáculo.", "#4CAF50")
		elif md.hasText():
			txt = cb.text()
			mode, data = None, txt
			country = None

			if "deezer.com" in txt and "/album/" in txt:
				m = re.search(r"album/(\d+)", txt)
				if m:
					mode = "deezer_link"
					data = m.group(1)
			elif "apple.com" in txt and "/album/" in txt:
				# Extracción de país (ej: /ar/, /us/)
				m_country = re.search(r"apple\.com/([a-z]{2})/", txt)
				if m_country:
					country = m_country.group(1)

				m_song = re.search(r"[?&]i=(\d+)", txt)
				if m_song:
					mode = "itunes_link"
					data = m_song.group(1)
				else:
					# Regex segura para ID de álbum
					m_album = re.search(r"/album/(?:[^/]+/)?(\d+)", txt)
					if m_album:
						mode = "itunes_link"
						data = m_album.group(1)
			elif txt.startswith("http"):
				mode = "url"

			if mode:
				self.panel_new["img"].setText(f"Descargando... ({mode} {data})")
				self.search_worker = SingleDownloadWorker(mode, data, self.temp_download_path, country)
				self.search_worker.finished.connect(self.on_search_done)
				self.search_worker.log.connect(self.log_message)
				self.search_worker.start()
				self.log_message(f"Procesando link del portapapeles: {mode}", "#aaa")
			else:
				# Si no es link ni imagen, pero el usuario presionó Ctrl+V,
				# dejamos que Qt lo maneje si es un input (ya lo hace el default)
				# Pero aquí estamos "secuestrando" Ctrl+V.
				# Como la instrucción fue "Ctrl + v should always be processed",
				# si no es nada útil, mostramos mensaje.
				self.log_message("El portapapeles está vacío o tiene cualquier cosa.", "#ff9800")

	def toggle_playback(self):
		if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
			self.player.pause()
		else:
			self.player.play()

	def apply_cover(self):
		if not self.downloaded_image_path:
			QMessageBox.warning(self, "Atención", "No hay imagen nueva, ¿Qué querés guardar?")
			return

		try:
			original_img = QImage(self.downloaded_image_path)

			if original_img.isNull():
				raise ValueError("No pude leer la imagen, está rota.")

			w = original_img.width()
			h = original_img.height()

			# Chequeo de Baja Resolución (< 700px)
			if w < 700 or h < 700:
				reply = QMessageBox.question(
					self,
					"Calidad Dudosa 🤔",
					f"¡Ojo! La imagen es medio chica ({w}x{h}).\n\n¿Le mandamos mecha igual?",
					QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
					QMessageBox.StandardButton.No,
				)
				if reply == QMessageBox.StandardButton.No:
					return

			# --- LÓGICA DE REDIMENSIONADO ---
			# 1. Definir el tamaño objetivo
			target_size = 1500  # Default

			is_perfect_match = (w == 1500 and h == 1500) or (w == 3000 and h == 3000)

			if is_perfect_match:
				# Si es exactamente 1500 o 3000, no tocamos nada
				final_img = original_img
				print(f"Imagen perfecta ({w}x{h}), aplicando directa.")
			else:
				# Si no es perfecta, calculamos el target
				if w > 2700 or h > 2700:
					target_size = 3000
				else:
					# Menor a 2700 (y no es perfecta), va a 1500
					target_size = 1500

				print(f"Redimensionando imagen {w}x{h} a canvas {target_size}x{target_size}...")

				# --- DETECCIÓN DE COLOR DOMINANTE (MODO) ---
				# 1. Creamos una miniatura para analizar rápido (50x50 px)
				# Usamos FastTransformation para no mezclar colores (queremos los crudos)
				thumb = original_img.scaled(
					50,
					50,
					Qt.AspectRatioMode.IgnoreAspectRatio,
					Qt.TransformationMode.FastTransformation,
				)

				color_counts = {}

				# 2. Contamos frecuencia de colores (cuantizando un poco para agrupar tonos similares)
				for y in range(thumb.height()):
					for x in range(thumb.width()):
						c = thumb.pixelColor(x, y)
						# Redondeamos valores RGB a múltiplos de 10 para agrupar ruido de compresión
						r = (c.red() // 10) * 10
						g = (c.green() // 10) * 10
						b = (c.blue() // 10) * 10
						key = (r, g, b)
						color_counts[key] = color_counts.get(key, 0) + 1

				# 3. Elegimos el ganador
				if color_counts:
					best_rgb = max(color_counts, key=color_counts.get)
					bg_color = QColor(best_rgb[0], best_rgb[1], best_rgb[2])
				else:
					bg_color = QColor("black")

				# 4. Crear canvas con ese color
				final_img = QImage(target_size, target_size, QImage.Format.Format_RGB32)
				final_img.fill(bg_color)

				# Escalar imagen manteniendo aspect ratio
				scaled_img = original_img.scaled(
					target_size,
					target_size,
					Qt.AspectRatioMode.KeepAspectRatio,
					Qt.TransformationMode.SmoothTransformation,
				)

				# Calcular posición para centrar
				x_pos = (target_size - scaled_img.width()) // 2
				y_pos = (target_size - scaled_img.height()) // 2

				# 7. Pintar la imagen centrada sobre el fondo de color
				painter = QPainter(final_img)
				painter.drawImage(x_pos, y_pos, scaled_img)
				painter.end()

			# Guardamos la imagen final en un buffer de memoria
			ba = QBuffer()
			ba.open(QIODevice.OpenModeFlag.WriteOnly)
			# Guardamos como JPEG con calidad 90
			final_img.save(ba, "JPG", 90)
			data = ba.data()

			# Guardar en archivo
			if self.current_audio_path.lower().endswith(".flac"):
				f = FLAC(self.current_audio_path)
				f.clear_pictures()
				p = Picture()
				p.data = data
				p.type = PictureType.COVER_FRONT
				p.mime = "image/jpeg"
				f.add_picture(p)
				f.save()
			elif self.current_audio_path.lower().endswith(".m4a"):
				m = MP4(self.current_audio_path)
				# Asegurarse de que existan tags
				if m.tags is None:
					m.add_tags()
				m.tags["covr"] = [MP4Cover(data, imageformat=MP4Cover.FORMAT_JPEG)]
				m.save()

			# --- GUARDAR EN CACHÉ (La elegida) ---
			# Movemos el guardado de caché aquí para guardar SOLAMENTE la que el usuario eligió aplicar
			# Usamos los metadatos nuevos para generar el key
			cache_key = (
				base64.urlsafe_b64encode(
					f"{self.inp_artist.text().strip()}_{self.inp_album.text().strip()}".lower().encode()
				).decode()
				+ ".jpg"
			)

			dst = os.path.join(self.cache_dir, cache_key)
			if os.path.abspath(self.downloaded_image_path) != os.path.abspath(dst):
				shutil.copy(self.downloaded_image_path, dst)

			# Update UI List
			item = self.sidebar.currentItem()
			item.setText("✅ " + item.text().replace("✅ ", "").replace("🎵 ", ""))
			item.setForeground(QColor("#4CAF50"))

			self.log_message(
				f"Guardado joya nunca taxi ({final_img.width()}x{final_img.height()}): {os.path.basename(self.current_audio_path)}",
				"#4CAF50",
			)
			self.next_file()

		except Exception as e:  # noqa: BLE001
			QMessageBox.critical(self, "Error", f"No pude guardar, se rompió todo: {e!s}")
			self.log_message(f"Error guardando: {e!s}", "#ff5555")

	def closeEvent(self, event):
		# Limpieza básica
		if os.path.exists(self.temp_download_path):
			try:
				os.remove(self.temp_download_path)
			except OSError:
				pass
		event.accept()


if __name__ == "__main__":
	# Manejo de Ctrl+C en terminal
	signal.signal(signal.SIGINT, signal.SIG_DFL)

	app = QApplication(sys.argv)
	window = AlbumArtManager()
	window.show()
	sys.exit(app.exec())
