#!/usr/bin/env python3
"""
spectogram.py — Analizador Espectral del Carpincho y Test a Ciegas ABX.

Herramienta gráfica y de línea de comandos en PyQt6 / Matplotlib para inspeccionar la calidad
acústica de archivos de audio, detectar compresión con pérdidas (transcoding / cutoff),
visualizar rango dinámico (True Peak, LUFS, RMS) y realizar tests de escucha a ciegas (ABX).

Características:
  - Espectrograma de alta resolución con escalas de frecuencia lineal y logarítmica.
  - Reproductor con visualizador en tiempo real y posicionamiento interactivo.
  - Modo Blind ABX Test: prueba de doble ciego para comparar formatos (ej. FLAC vs MP3 320kbps).
  - Exportación de gráficos espectrales en imágenes PNG de alta definición.

Uso:
  $ python3 spectogram.py                   # Inicia la interfaz gráfica principal
  $ python3 spectogram.py audio.flac        # Abre y analiza un archivo de audio directamente
  $ python3 spectogram.py pistaA pistaB     # Inicia el modo de prueba a ciegas (ABX)
"""

import argparse
import json
import math
import os
import random
import subprocess
import sys
import time
from pathlib import Path

import matplotlib.patches as mpatches
import numpy as np
from matplotlib import mlab
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from PyQt6.QtCore import QObject, QPointF, Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import (
	QBrush,
	QColor,
	QCursor,
	QIcon,
	QPainter,
	QPen,
	QPolygonF,
)
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
from PyQt6.QtWidgets import (
	QApplication,
	QButtonGroup,
	QCheckBox,
	QFileDialog,
	QFrame,
	QHBoxLayout,
	QHeaderView,
	QLabel,
	QMainWindow,
	QPushButton,
	QRadioButton,
	QSizePolicy,
	QSlider,
	QSpinBox,
	QStackedWidget,
	QTableWidget,
	QTableWidgetItem,
	QVBoxLayout,
	QWidget,
)


# ─────────────────────────────────────────────
# 0. Format and Statistical Helpers
# ─────────────────────────────────────────────
def format_time_ms(ms):
	"""Format milliseconds into MM:SS.d string."""
	if ms is None or ms < 0:
		ms = 0
	total_seconds = ms / 1000.0
	minutes = int(total_seconds // 60)
	seconds = total_seconds % 60
	return f"{minutes:02d}:{seconds:04.1f}"


def format_bitrate(bps):
	"""Format bits per second into human-readable string."""
	if not bps:
		return "Unknown"
	try:
		bps = float(bps)
		if bps >= 1_000_000:
			return f"{bps / 1_000_000:.1f} Mbps"
		return f"{round(bps / 1000)} kbps"
	except (ValueError, TypeError):
		return "Unknown"


def format_filesize(size_bytes):
	"""Format byte count into human-readable string."""
	if not size_bytes:
		return "Unknown"
	try:
		size = float(size_bytes)
		for unit in ["B", "KB", "MB", "GB"]:
			if size < 1024.0:
				return f"{size:.1f} {unit}"
			size /= 1024.0
		return f"{size:.1f} TB"
	except (ValueError, TypeError):
		return "Unknown"


def compute_binomial_p_value(k, n, p=0.5, two_tailed=False):
	"""
	Calculates cumulative binomial probability of getting >= k successes out of n trials.
	If two_tailed is True, calculates two-tailed probability for preference tests.
	"""
	if n <= 0 or k < 0:
		return 1.0
	if k > n:
		return 0.0
	if two_tailed:
		if k == n - k:
			return 1.0
		major = max(k, n - k)
		prob = sum(math.comb(n, i) * (p**i) * ((1 - p) ** (n - i)) for i in range(major, n + 1))
		return min(1.0, 2.0 * prob)
	else:
		return sum(math.comb(n, i) * (p**i) * ((1 - p) ** (n - i)) for i in range(k, n + 1))


# ─────────────────────────────────────────────
# 0b. Blind Test Session Model
# ─────────────────────────────────────────────
class BlindTestSession:
	"""Manages trials, randomization, and statistical scoring for blind testing."""

	def __init__(self, file1, file2, mode="preference", total_rounds=5):
		self.file1 = file1
		self.file2 = file2
		self.mode = mode  # "preference" or "abx"
		self.total_rounds = max(1, total_rounds)
		self.current_round = 1
		self.trials = []
		self.is_finished = False
		self._current_mapping = {}
		self._target_x = None
		self._setup_round()

	def _setup_round(self):
		if random.choice([True, False]):
			self._current_mapping = {"A": self.file1, "B": self.file2}
		else:
			self._current_mapping = {"A": self.file2, "B": self.file1}

		if self.mode == "abx":
			self._target_x = random.choice(["A", "B"])
		else:
			self._target_x = None

	def get_current_mapping(self):
		return dict(self._current_mapping)

	def get_target_x(self):
		return self._target_x

	def submit_vote(self, choice):
		"""
		choice:
		  For preference: "A", "B", or "EQUAL"
		  For ABX: "A" or "B" (stating that Sample X is A or B)
		"""
		if self.is_finished:
			return

		trial = {
			"round": self.current_round,
			"mapping": dict(self._current_mapping),
			"choice": choice,
			"target_x": self._target_x,
		}

		if self.mode == "preference":
			if choice == "A":
				trial["preferred_file"] = self._current_mapping["A"]
			elif choice == "B":
				trial["preferred_file"] = self._current_mapping["B"]
			else:
				trial["preferred_file"] = None
		elif self.mode == "abx":
			trial["correct"] = choice == self._target_x

		self.trials.append(trial)

		if self.current_round >= self.total_rounds:
			self.is_finished = True
		else:
			self.current_round += 1
			self._setup_round()

	def compute_statistics(self):
		total = len(self.trials)
		if self.mode == "preference":
			pref1 = sum(1 for t in self.trials if t.get("preferred_file") == self.file1)
			pref2 = sum(1 for t in self.trials if t.get("preferred_file") == self.file2)
			ties = sum(1 for t in self.trials if t.get("preferred_file") is None)
			decisions = pref1 + pref2

			if decisions > 0:
				p_val = compute_binomial_p_value(max(pref1, pref2), decisions, p=0.5, two_tailed=True)
			else:
				p_val = 1.0

			if pref1 > pref2:
				winner = self.file1
			elif pref2 > pref1:
				winner = self.file2
			else:
				winner = None

			return {
				"mode": "preference",
				"total_trials": total,
				"preference_counts": {
					self.file1: pref1,
					self.file2: pref2,
					"equal": ties,
				},
				"winner_file": winner,
				"p_value": p_val,
				"confidence_pct": max(0.0, (1.0 - p_val) * 100),
			}
		else:
			correct = sum(1 for t in self.trials if t.get("correct", False))
			accuracy = (correct / total * 100.0) if total > 0 else 0.0
			p_val = compute_binomial_p_value(correct, total, p=0.5, two_tailed=False) if total > 0 else 1.0
			return {
				"mode": "abx",
				"total_trials": total,
				"correct_count": correct,
				"accuracy_pct": accuracy,
				"p_value": p_val,
				"confidence_pct": max(0.0, (1.0 - p_val) * 100),
			}


# ─────────────────────────────────────────────
# 1. Background Thread for Fast Processing
# ─────────────────────────────────────────────
class FastAudioProcessor(QThread):
	finished = pyqtSignal(object, object, object, object, object, object, object, str)
	metadata = pyqtSignal(dict)
	error = pyqtSignal(str, str)

	def __init__(self, filepath):
		super().__init__()
		self.filepath = os.path.abspath(os.path.expanduser(filepath)) if filepath else None

	def run(self):
		try:
			probe_cmd = [
				"ffprobe",
				"-v",
				"quiet",
				"-print_format",
				"json",
				"-show_streams",
				"-show_format",
				"-select_streams",
				"a:0",
				self.filepath,
			]
			probe_result = subprocess.run(probe_cmd, capture_output=True, text=True, check=True)
			probe_data = json.loads(probe_result.stdout)
			streams = probe_data.get("streams", [])
			stream = streams[0] if streams else {}
			fmt = probe_data.get("format", {})

			sr = int(stream.get("sample_rate") or 44100)
			codec_name = stream.get("codec_name") or ""
			bit_rate = stream.get("bit_rate") or fmt.get("bit_rate")
			channels = int(stream.get("channels") or 2)
			duration = float(fmt.get("duration") or stream.get("duration") or 0.0)
			try:
				size = int(fmt.get("size") or (os.path.getsize(self.filepath) if os.path.exists(self.filepath) else 0))
			except (OSError, ValueError, TypeError):
				size = 0

			ffmpeg_cmd = [
				"ffmpeg",
				"-v",
				"quiet",
				"-i",
				self.filepath,
				"-f",
				"f32le",
				"-ac",
				"1",
				"-ar",
				str(sr),
				"-",
			]
			ffmpeg_result = subprocess.run(ffmpeg_cmd, capture_output=True, check=True)

			y = np.frombuffer(ffmpeg_result.stdout, dtype=np.float32)

			if len(y) == 0:
				raise ValueError("No audio data could be extracted.")

			# Loudness calculation (RMS)
			rms = float(np.sqrt(np.mean(y**2)))
			rms_db = float(20 * np.log10(rms + 1e-10))

			meta = {
				"filepath": self.filepath,
				"filename": os.path.basename(self.filepath),
				"sample_rate": sr,
				"codec_name": codec_name.upper(),
				"bit_rate": bit_rate,
				"channels": channels,
				"duration": duration,
				"size": size,
				"rms": rms,
				"rms_db": rms_db,
			}
			self.metadata.emit(meta)

			num_points = 5000
			if len(y) > num_points:
				chunk_size = len(y) // num_points
				y_trunc = y[: chunk_size * num_points]
				y_reshaped = y_trunc.reshape(-1, chunk_size)

				y_max = np.max(y_reshaped, axis=1)
				y_min = np.min(y_reshaped, axis=1)

				env = np.empty(num_points * 2, dtype=np.float32)
				env[0::2] = y_max
				env[1::2] = y_min
				t_env = np.linspace(0, len(y) / sr, num_points * 2)
			else:
				env = y
				t_env = np.arange(len(y)) / sr

			Pxx, freqs, bins = mlab.specgram(y, Fs=sr, NFFT=4096, noverlap=2048)
			Pxx_db = 10 * np.log10(Pxx + 1e-10)

			psd_mag, psd_freqs = mlab.psd(y, Fs=sr, NFFT=16384)
			psd_mag_db = 10 * np.log10(psd_mag + 1e-10)

			self.finished.emit(t_env, env, Pxx_db, bins, freqs, psd_mag_db, psd_freqs, self.filepath)

		except FileNotFoundError:
			self.error.emit(self.filepath, "Error: FFmpeg is not installed or not in system PATH.")
		except Exception as e:  # noqa: BLE001
			self.error.emit(self.filepath, f"Processing Error: {e!s}")


# ─────────────────────────────────────────────
# 2. Base Zoomable Canvas (Scroll & Pan)
# ─────────────────────────────────────────────
class ZoomableCanvas(FigureCanvas):
	def __init__(self, fig, main_window=None):
		super().__init__(fig)
		self.main_window = main_window

		# Hook into Matplotlib's native event system
		self.mpl_connect("scroll_event", self.on_scroll)
		self.mpl_connect("button_press_event", self.on_press)
		self.mpl_connect("button_release_event", self.on_release)
		self.mpl_connect("motion_notify_event", self.on_motion)
		self._pan_start = None

	def on_scroll(self, event):
		if event.inaxes is None:
			return
		ax = event.inaxes
		# 15% zoom in/out
		scale_factor = 0.85 if event.button == "up" else 1.15

		xdata, ydata = event.xdata, event.ydata
		new_xlim, new_ylim = None, None

		if xdata is not None:
			xlim = ax.get_xlim()
			new_xlim = [
				xdata - (xdata - xlim[0]) * scale_factor,
				xdata + (xlim[1] - xdata) * scale_factor,
			]

		if ydata is not None:
			ylim = ax.get_ylim()
			new_ylim = [
				ydata - (ydata - ylim[0]) * scale_factor,
				ydata + (ylim[1] - ydata) * scale_factor,
			]

		# Dispatch to main window to keep ALL plots synced
		if self.main_window:
			self.main_window.apply_zoom_pan(ax, new_xlim, new_ylim)

	def on_press(self, event):
		# Right click (button 3) to pan
		if event.button == 3 and event.inaxes:
			self._pan_start = (
				event.x,
				event.y,
				event.inaxes,
				event.inaxes.get_xlim(),
				event.inaxes.get_ylim(),
			)

	def on_release(self, event):
		if event.button == 3:
			self._pan_start = None

	def on_motion(self, event):
		if self._pan_start is None:
			return
		start_x, start_y, ax, xlim, ylim = self._pan_start
		if event.inaxes != ax:
			return

		dx_pixel = event.x - start_x
		dy_pixel = event.y - start_y

		bbox = ax.get_window_extent()
		dx_data = -dx_pixel / bbox.width * (xlim[1] - xlim[0])
		dy_data = -dy_pixel / bbox.height * (ylim[1] - ylim[0])

		new_xlim = [xlim[0] + dx_data, xlim[1] + dx_data]
		new_ylim = [ylim[0] + dy_data, ylim[1] + dy_data]

		if self.main_window:
			self.main_window.apply_zoom_pan(ax, new_xlim, new_ylim)


# ─────────────────────────────────────────────
# 3. AudioPlotCanvas (2-Up)
# ─────────────────────────────────────────────
class AudioPlotCanvas(ZoomableCanvas):
	def __init__(self, main_window, width=5, height=9, dpi=100):
		self.fig = Figure(figsize=(width, height), dpi=dpi)
		super().__init__(self.fig, main_window)

		self.ax_wave = self.fig.add_subplot(311)
		self.ax_spec = self.fig.add_subplot(312)
		self.ax_fft = self.fig.add_subplot(313)

		# Tag axes for synced zooming
		self.ax_wave.tag_cat = "wave"
		self.ax_spec.tag_cat = "spec"
		self.ax_fft.tag_cat = "fft"

		self.fig.tight_layout(pad=3.0)


# ─────────────────────────────────────────────
# 4. Swipe Canvas
# ─────────────────────────────────────────────
class SwipeCanvas(ZoomableCanvas):
	def __init__(self, main_window, width=12, height=9, dpi=100):
		self.fig = Figure(figsize=(width, height), dpi=dpi)
		super().__init__(self.fig, main_window)
		self.setMouseTracking(True)
		self._swipe_frac = 0.5
		self._dragging = False
		self._axes_left = []
		self._axes_right = []
		self._clip_rects = []

	def mousePressEvent(self, event):
		if event.button() == Qt.MouseButton.LeftButton:
			self._dragging = True
			self._update_swipe_from_event(event)
		super().mousePressEvent(event)  # Important to let matplotlib handle right-click pan

	def mouseMoveEvent(self, event):
		if self._dragging:
			self._update_swipe_from_event(event)
		super().mouseMoveEvent(event)

	def mouseReleaseEvent(self, event):
		if event.button() == Qt.MouseButton.LeftButton:
			self._dragging = False
		super().mouseReleaseEvent(event)

	def _update_swipe_from_event(self, event):
		w = self.width()
		frac = max(0.02, min(0.98, event.position().x() / w))
		if abs(frac - self._swipe_frac) > 0.002:
			self._swipe_frac = frac
			self._update_clip_geometry()
			self.draw_idle()

	def _update_clip_geometry(self):
		if not hasattr(self, "divider_line"):
			return

		self.divider_line.set_xdata([self._swipe_frac, self._swipe_frac])
		self.label_f1.set_x(self._swipe_frac - 0.01)
		self.label_f2.set_x(self._swipe_frac + 0.01)

		for ax, rect in zip(self._axes_right, self._clip_rects):
			xlim = ax.get_xlim()
			clip_x = xlim[0] + self._swipe_frac * (xlim[1] - xlim[0])
			rect.set_bounds(
				clip_x,
				ax.get_ylim()[0],
				xlim[1] - clip_x,
				ax.get_ylim()[1] - ax.get_ylim()[0],
			)

	def draw_swipe(self, data1, data2, limits):
		self.fig.clear()

		self._axes_left = [
			self.fig.add_subplot(311),
			self.fig.add_subplot(312),
			self.fig.add_subplot(313),
		]
		self._axes_left[0].tag_cat = "wave"
		self._axes_left[1].tag_cat = "spec"
		self._axes_left[2].tag_cat = "fft"

		# F1
		self._draw_wave(self._axes_left[0], data1, limits, color="#1f77b4")
		self._draw_spec(self._axes_left[1], data1, limits, cmap="magma")
		self._draw_fft(self._axes_left[2], data1, limits, color="#1f77b4")

		fname1, fname2 = os.path.basename(data1[7]), os.path.basename(data2[7])
		self.fig.suptitle(f"Swipe Comparison: {fname1} vs {fname2}", fontsize=12, fontweight="bold")
		self.fig.tight_layout(pad=3.0, rect=[0, 0, 1, 0.96])

		self._axes_right = [self.fig.add_axes(ax.get_position()) for ax in self._axes_left]
		self._axes_right[0].tag_cat = "wave"
		self._axes_right[1].tag_cat = "spec"
		self._axes_right[2].tag_cat = "fft"

		for ax in self._axes_right:
			ax.patch.set_alpha(0)

		# F2
		self._draw_wave(self._axes_right[0], data2, limits, color="#d62728")
		self._draw_spec(self._axes_right[1], data2, limits, cmap="viridis")
		self._draw_fft(self._axes_right[2], data2, limits, color="#d62728")

		self.divider_line = Line2D(
			[self._swipe_frac, self._swipe_frac],
			[0, 1],
			transform=self.fig.transFigure,
			color="white",
			linewidth=2,
			linestyle="--",
			zorder=100,
		)
		self.fig.add_artist(self.divider_line)
		self.label_f1 = self.fig.text(
			self._swipe_frac - 0.01,
			0.99,
			"◀ File 1",
			ha="right",
			va="top",
			transform=self.fig.transFigure,
			color="#1f77b4",
			fontweight="bold",
		)
		self.label_f2 = self.fig.text(
			self._swipe_frac + 0.01,
			0.99,
			"File 2 ▶",
			ha="left",
			va="top",
			transform=self.fig.transFigure,
			color="#d62728",
			fontweight="bold",
		)

		self._clip_rects = []
		for ax in self._axes_right:
			rect = mpatches.Rectangle((0, 0), 1, 1, transform=ax.transData, facecolor="none", edgecolor="none")
			self._clip_rects.append(rect)
			for artist in ax.get_children():
				try:
					artist.set_clip_path(rect)
				except (AttributeError, TypeError, NotImplementedError, ValueError):
					pass
			ax.axis("off")

		self._update_clip_geometry()
		self.draw()

	def _draw_wave(self, ax, data, limits, color):
		ax.plot(data[0], data[1], color=color, linewidth=0.5)
		ax.set_title("Waveform", fontsize=9)
		ax.set_ylabel("Amplitude", fontsize=8)
		ax.set_xlim([0, limits["max_time"]])
		ax.set_ylim([limits["min_env"], limits["max_env"]])
		ax.grid(True, alpha=0.3)

	def _draw_spec(self, ax, data, limits, cmap):
		ax.imshow(
			data[2],
			aspect="auto",
			origin="lower",
			extent=[data[3][0], data[3][-1], data[4][0], data[4][-1]],
			cmap=cmap,
			interpolation="nearest",
			vmin=limits["min_pxx"],
			vmax=limits["max_pxx"],
		)
		ax.set_facecolor("#222222")
		ax.set_title("Spectrogram", fontsize=9)
		ax.set_ylabel("Frequency (Hz)", fontsize=8)
		ax.set_xlabel("Time (s)", fontsize=8)
		ax.set_xlim([0, limits["max_time"]])
		ax.set_ylim([0, limits["max_freq"]])
		ax.axhline(y=16000, color="r", linestyle="--", alpha=0.5, linewidth=1)
		ax.axhline(y=20000, color="orange", linestyle="--", alpha=0.5, linewidth=1)

	def _draw_fft(self, ax, data, limits, color):
		ax.plot(data[6], data[5], color=color, linewidth=0.8)
		ax.set_title("Avg Frequency Spectrum", fontsize=9)
		ax.set_ylabel("Power (dB)", fontsize=8)
		ax.set_xlabel("Frequency (Hz)", fontsize=8)
		ax.set_xlim([0, limits["max_freq"]])
		ax.set_ylim([limits["min_psd"], limits["max_psd"]])
		ax.grid(True, alpha=0.3)
		ax.axvline(x=16000, color="r", linestyle="--", alpha=0.5)
		ax.axvline(x=20000, color="orange", linestyle="--", alpha=0.5)


# ─────────────────────────────────────────────
# 5. Onion Skin Canvas
# ─────────────────────────────────────────────
class OnionSkinCanvas(ZoomableCanvas):
	def __init__(self, main_window, width=8, height=9, dpi=100):
		self.fig = Figure(figsize=(width, height), dpi=dpi)
		super().__init__(self.fig, main_window)
		self.ax_wave = self.fig.add_subplot(311)
		self.ax_spec = self.fig.add_subplot(312)
		self.ax_fft = self.fig.add_subplot(313)
		self.ax_wave.tag_cat = "wave"
		self.ax_spec.tag_cat = "spec"
		self.ax_fft.tag_cat = "fft"
		self.fig.tight_layout(pad=3.0)

	def draw_onion(self, data1, data2, limits, alpha1=0.7, alpha2=0.5):
		t1, env1, Pxx1, bins1, freqs1, psd1, pfreqs1, path1 = data1
		t2, env2, Pxx2, bins2, freqs2, psd2, pfreqs2, path2 = data2

		if getattr(self, "cbar", None):
			try:
				self.cbar.remove()
			except (ValueError, AttributeError, KeyError):
				pass
			self.cbar = None

		self.ax_wave.cla()
		(self.line_w1,) = self.ax_wave.plot(t1, env1, color="#1f77b4", linewidth=0.6, alpha=alpha1, label="File 1")
		(self.line_w2,) = self.ax_wave.plot(t2, env2, color="#d62728", linewidth=0.6, alpha=alpha2, label="File 2")
		self.ax_wave.set_title("Waveform (Onion Skin)")
		self.ax_wave.set_ylabel("Amplitude")
		self.ax_wave.set_xlim([0, limits["max_time"]])
		self.ax_wave.set_ylim([limits["min_env"], limits["max_env"]])
		self.ax_wave.legend(loc="upper right", fontsize="small")
		self.ax_wave.grid(True, alpha=0.3)

		self.ax_spec.cla()
		self.im1 = self.ax_spec.imshow(
			Pxx1,
			aspect="auto",
			origin="lower",
			extent=[bins1[0], bins1[-1], freqs1[0], freqs1[-1]],
			cmap="magma",
			interpolation="nearest",
			vmin=limits["min_pxx"],
			vmax=limits["max_pxx"],
			alpha=alpha1,
		)
		self.im2 = self.ax_spec.imshow(
			Pxx2,
			aspect="auto",
			origin="lower",
			extent=[bins2[0], bins2[-1], freqs2[0], freqs2[-1]],
			cmap="Greens",
			interpolation="nearest",
			vmin=limits["min_pxx"],
			vmax=limits["max_pxx"],
			alpha=alpha2 * 0.6,
		)
		self.ax_spec.set_facecolor("#111111")
		self.ax_spec.set_title("Spectrogram (Onion Skin — magma=F1, green=F2)")
		self.ax_spec.set_ylabel("Frequency (Hz)")
		self.ax_spec.set_xlabel("Time (s)")
		self.ax_spec.set_xlim([0, limits["max_time"]])
		self.ax_spec.set_ylim([0, limits["max_freq"]])
		self.ax_spec.axhline(y=16000, color="r", linestyle="--", alpha=0.5, linewidth=1)
		self.ax_spec.axhline(y=20000, color="orange", linestyle="--", alpha=0.5, linewidth=1)
		self.cbar = self.fig.colorbar(self.im1, ax=self.ax_spec, format="%+2.0f dB")

		self.ax_fft.cla()
		(self.line_f1,) = self.ax_fft.plot(pfreqs1, psd1, color="#1f77b4", linewidth=0.9, alpha=alpha1, label="File 1")
		(self.line_f2,) = self.ax_fft.plot(pfreqs2, psd2, color="#d62728", linewidth=0.9, alpha=alpha2, label="File 2")

		self.fill1, self.fill2 = None, None
		try:
			common_freqs = np.linspace(0, min(pfreqs1[-1], pfreqs2[-1]), 4096)
			diff = np.interp(common_freqs, pfreqs1, psd1) - np.interp(common_freqs, pfreqs2, psd2)
			self.fill1 = self.ax_fft.fill_between(
				common_freqs,
				np.interp(common_freqs, pfreqs1, psd1),
				np.interp(common_freqs, pfreqs2, psd2),
				where=(diff > 0),
				alpha=alpha1 * 0.2,
				color="#1f77b4",
				label="F1 stronger",
			)
			self.fill2 = self.ax_fft.fill_between(
				common_freqs,
				np.interp(common_freqs, pfreqs1, psd1),
				np.interp(common_freqs, pfreqs2, psd2),
				where=(diff < 0),
				alpha=alpha2 * 0.2,
				color="#d62728",
				label="F2 stronger",
			)
		except (ValueError, TypeError, IndexError):
			pass

		self.ax_fft.set_title("Avg Frequency Spectrum (Onion Skin + Difference)")
		self.ax_fft.set_ylabel("Power (dB)")
		self.ax_fft.set_xlabel("Frequency (Hz)")
		self.ax_fft.set_xlim([0, limits["max_freq"]])
		self.ax_fft.set_ylim([limits["min_psd"], limits["max_psd"]])
		self.ax_fft.grid(True, alpha=0.3)
		self.ax_fft.axvline(x=16000, color="r", linestyle="--", alpha=0.5)
		self.ax_fft.axvline(x=20000, color="orange", linestyle="--", alpha=0.5)
		self.ax_fft.legend(loc="lower left", fontsize="small")

		fname1, fname2 = os.path.basename(path1), os.path.basename(path2)
		self.fig.suptitle(f"Onion Skin: {fname1} & {fname2}", fontsize=12, fontweight="bold")
		self.fig.tight_layout(pad=3.0, rect=[0, 0, 1, 0.96])
		self.draw()

	def update_alphas(self, a1, a2):
		if not hasattr(self, "im1"):
			return
		self.line_w1.set_alpha(a1)
		self.line_w2.set_alpha(a2)
		self.im1.set_alpha(a1)
		self.im2.set_alpha(a2 * 0.6)
		self.line_f1.set_alpha(a1)
		self.line_f2.set_alpha(a2)
		if self.fill1:
			self.fill1.set_alpha(a1 * 0.2)
		if self.fill2:
			self.fill2.set_alpha(a2 * 0.2)
		self.draw_idle()


# ─────────────────────────────────────────────
# 6. Toggle Canvas
# ─────────────────────────────────────────────
class ToggleCanvas(ZoomableCanvas):
	def __init__(self, main_window, width=10, height=9, dpi=100):
		self.fig = Figure(figsize=(width, height), dpi=dpi)
		super().__init__(self.fig, main_window)
		self.ax_wave = self.fig.add_subplot(311)
		self.ax_spec = self.fig.add_subplot(312)
		self.ax_fft = self.fig.add_subplot(313)
		self.ax_wave.tag_cat = "wave"
		self.ax_spec.tag_cat = "spec"
		self.ax_fft.tag_cat = "fft"
		self.fig.tight_layout(pad=3.0)

		self.artists_f1 = []
		self.artists_f2 = []
		self.showing_f2 = False
		self.data_loaded = False

	def draw_data(self, data1, data2, limits):
		self.data_loaded = True
		self.artists_f1.clear()
		self.artists_f2.clear()

		self.ax_wave.cla()
		self.ax_spec.cla()
		self.ax_fft.cla()

		if getattr(self, "cbar", None):
			try:
				self.cbar.remove()
			except (ValueError, AttributeError, KeyError):
				pass
			self.cbar = None

		t1, env1, Pxx1, bins1, freqs1, psd1, pfreqs1, path1 = data1
		t2, env2, Pxx2, bins2, freqs2, psd2, pfreqs2, path2 = data2

		(l1,) = self.ax_wave.plot(t1, env1, color="#1f77b4", linewidth=0.5)
		(l2,) = self.ax_wave.plot(t2, env2, color="#d62728", linewidth=0.5)
		l2.set_visible(False)
		self.artists_f1.append(l1)
		self.artists_f2.append(l2)
		self.ax_wave.set_ylabel("Amplitude")
		self.ax_wave.set_xlim([0, limits["max_time"]])
		self.ax_wave.set_ylim([limits["min_env"], limits["max_env"]])
		self.ax_wave.grid(True, alpha=0.3)

		im1 = self.ax_spec.imshow(
			Pxx1,
			aspect="auto",
			origin="lower",
			extent=[bins1[0], bins1[-1], freqs1[0], freqs1[-1]],
			cmap="magma",
			vmin=limits["min_pxx"],
			vmax=limits["max_pxx"],
		)
		im2 = self.ax_spec.imshow(
			Pxx2,
			aspect="auto",
			origin="lower",
			extent=[bins2[0], bins2[-1], freqs2[0], freqs2[-1]],
			cmap="magma",
			vmin=limits["min_pxx"],
			vmax=limits["max_pxx"],
		)
		im2.set_visible(False)
		self.artists_f1.append(im1)
		self.artists_f2.append(im2)
		self.ax_spec.set_facecolor("#222222")
		self.ax_spec.set_ylabel("Frequency (Hz)")
		self.ax_spec.set_xlabel("Time (s)")
		self.ax_spec.set_xlim([0, limits["max_time"]])
		self.ax_spec.set_ylim([0, limits["max_freq"]])
		self.cbar = self.fig.colorbar(im1, ax=self.ax_spec, format="%+2.0f dB")

		(f1,) = self.ax_fft.plot(pfreqs1, psd1, color="#1f77b4", linewidth=0.8)
		(f2,) = self.ax_fft.plot(pfreqs2, psd2, color="#d62728", linewidth=0.8)
		f2.set_visible(False)
		self.artists_f1.append(f1)
		self.artists_f2.append(f2)
		self.ax_fft.set_ylabel("Power (dB)")
		self.ax_fft.set_xlabel("Frequency (Hz)")
		self.ax_fft.set_xlim([0, limits["max_freq"]])
		self.ax_fft.set_ylim([limits["min_psd"], limits["max_psd"]])
		self.ax_fft.grid(True, alpha=0.3)

		fname1, fname2 = os.path.basename(path1), os.path.basename(path2)
		self.fname1 = fname1
		self.fname2 = fname2
		self._update_visibility()
		self.fig.tight_layout(pad=3.0, rect=[0, 0, 1, 0.96])
		self.draw()

	def mousePressEvent(self, event):
		if event.button() == Qt.MouseButton.LeftButton and self.data_loaded:
			self.showing_f2 = not self.showing_f2
			self._update_visibility()
			if hasattr(self.main_window, "audio_controller"):
				track = "2" if self.showing_f2 else "1"
				self.main_window.audio_controller.set_active_track(track)
				if hasattr(self.main_window, "bp_btn_f1") and hasattr(self.main_window, "bp_btn_f2"):
					if self.showing_f2:
						self.main_window.bp_btn_f2.setChecked(True)
					else:
						self.main_window.bp_btn_f1.setChecked(True)
		super().mousePressEvent(event)

	def _update_visibility(self):
		for a in self.artists_f1:
			a.set_visible(not self.showing_f2)
		for a in self.artists_f2:
			a.set_visible(self.showing_f2)

		c = "#d62728" if self.showing_f2 else "#1f77b4"
		curr_name = getattr(self, "fname2", "File 2") if self.showing_f2 else getattr(self, "fname1", "File 1")

		self.ax_wave.set_title(
			f"{curr_name} — Waveform (Click canvas to toggle)",
			color=c,
			fontweight="bold",
		)
		self.ax_spec.set_title(f"{curr_name} — Spectrogram", color=c, fontweight="bold")
		self.ax_fft.set_title(
			f"{curr_name} — Avg Frequency Spectrum",
			color=c,
			fontweight="bold",
		)
		self.fig.suptitle(
			f"Toggle View: {curr_name} (Click canvas to toggle)",
			fontsize=12,
			fontweight="bold",
			color=c,
		)
		self.draw_idle()


# ─────────────────────────────────────────────
# 7. Exact Overlay Canvas (Pure Blend)
# ─────────────────────────────────────────────
class OverlayCanvas(ZoomableCanvas):
	"""Plots both audio files strictly overlaid on the same diagram without sliders."""

	def __init__(self, main_window, width=10, height=9, dpi=100):
		self.fig = Figure(figsize=(width, height), dpi=dpi)
		super().__init__(self.fig, main_window)
		self.ax_wave = self.fig.add_subplot(311)
		self.ax_spec = self.fig.add_subplot(312)
		self.ax_fft = self.fig.add_subplot(313)
		self.ax_wave.tag_cat = "wave"
		self.ax_spec.tag_cat = "spec"
		self.ax_fft.tag_cat = "fft"
		self.fig.tight_layout(pad=3.0)

	def draw_overlay(self, data1, data2, limits):
		t1, env1, Pxx1, bins1, freqs1, psd1, pfreqs1, path1 = data1
		t2, env2, Pxx2, bins2, freqs2, psd2, pfreqs2, path2 = data2

		self.ax_wave.cla()
		self.ax_spec.cla()
		self.ax_fft.cla()

		# Waveform overlay
		self.ax_wave.plot(t1, env1, color="#1f77b4", linewidth=0.5, label="F1", alpha=0.7)
		self.ax_wave.plot(t2, env2, color="#d62728", linewidth=0.5, label="F2", alpha=0.7)
		self.ax_wave.set_title("Waveform (Solid Overlay)")
		self.ax_wave.set_ylabel("Amplitude")
		self.ax_wave.set_xlim([0, limits["max_time"]])
		self.ax_wave.set_ylim([limits["min_env"], limits["max_env"]])
		self.ax_wave.legend(loc="upper right", fontsize="small")
		self.ax_wave.grid(True, alpha=0.3)

		# Spectrogram Overlay (Blue vs Red Maps)
		self.ax_spec.imshow(
			Pxx1,
			aspect="auto",
			origin="lower",
			extent=[bins1[0], bins1[-1], freqs1[0], freqs1[-1]],
			cmap="Blues",
			interpolation="nearest",
			vmin=limits["min_pxx"],
			vmax=limits["max_pxx"],
			alpha=0.6,
		)
		self.ax_spec.imshow(
			Pxx2,
			aspect="auto",
			origin="lower",
			extent=[bins2[0], bins2[-1], freqs2[0], freqs2[-1]],
			cmap="Reds",
			interpolation="nearest",
			vmin=limits["min_pxx"],
			vmax=limits["max_pxx"],
			alpha=0.6,
		)
		self.ax_spec.set_facecolor("#111111")
		self.ax_spec.set_title("Spectrogram (F1: Blues | F2: Reds)")
		self.ax_spec.set_ylabel("Frequency (Hz)")
		self.ax_spec.set_xlabel("Time (s)")
		self.ax_spec.set_xlim([0, limits["max_time"]])
		self.ax_spec.set_ylim([0, limits["max_freq"]])

		# FFT overlay
		self.ax_fft.plot(pfreqs1, psd1, color="#1f77b4", linewidth=0.8, label="F1")
		self.ax_fft.plot(pfreqs2, psd2, color="#d62728", linewidth=0.8, label="F2")
		self.ax_fft.set_title("Avg Frequency Spectrum (Overlay)")
		self.ax_fft.set_ylabel("Power (dB)")
		self.ax_fft.set_xlabel("Frequency (Hz)")
		self.ax_fft.set_xlim([0, limits["max_freq"]])
		self.ax_fft.set_ylim([limits["min_psd"], limits["max_psd"]])
		self.ax_fft.grid(True, alpha=0.3)
		self.ax_fft.legend(loc="lower left", fontsize="small")

		fname1, fname2 = os.path.basename(path1), os.path.basename(path2)
		self.fig.suptitle(f"Direct Overlay: {fname1} & {fname2}", fontsize=12, fontweight="bold")
		self.fig.tight_layout(pad=3.0, rect=[0, 0, 1, 0.96])
		self.draw()


# ─────────────────────────────────────────────
# 8. Synchronized Dual-Track Audio Controller
# ─────────────────────────────────────────────
class AudioSyncController(QObject):
	positionChanged = pyqtSignal(int)
	durationChanged = pyqtSignal(int)
	stateChanged = pyqtSignal(object)
	trackChanged = pyqtSignal(str)

	def __init__(self, parent=None):
		super().__init__(parent)
		self.audio_output1 = QAudioOutput(self)
		self.player1 = QMediaPlayer(self)
		self.player1.setAudioOutput(self.audio_output1)

		self.audio_output2 = QAudioOutput(self)
		self.player2 = QMediaPlayer(self)
		self.player2.setAudioOutput(self.audio_output2)

		self._p1_pos = 0
		self._p2_pos = 0

		# Compatibility proxies
		self.player1.isMuted = self.audio_output1.isMuted
		self.player1.volume = lambda: round(self.audio_output1.volume() * 100)
		self.player2.isMuted = self.audio_output2.isMuted
		self.player2.volume = lambda: round(self.audio_output2.volume() * 100)

		orig_pos1 = self.player1.position
		self.player1.position = lambda: orig_pos1() if (self.player1.isSeekable() and orig_pos1() > 0) else self._p1_pos
		orig_pos2 = self.player2.position
		self.player2.position = lambda: orig_pos2() if (self.player2.isSeekable() and orig_pos2() > 0) else self._p2_pos

		self.file1 = None
		self.file2 = None
		self.mapping = {"A": None, "B": None}
		self.target_x = None
		self.active_track = "A"  # "A", "B", "X" or "1", "2"
		self.master_volume = 80
		self.is_muted = False
		self.gain_offset_db = 0.0
		self.time_offset_ms = 0
		self.loop_enabled = False
		self.loop_start_ms = 0
		self.loop_end_ms = 0

		# Connect both players to handle tracking and guard against pipeline resets
		self.player1.positionChanged.connect(lambda pos: self._on_player_pos(self.player1, pos))
		self.player2.positionChanged.connect(lambda pos: self._on_player_pos(self.player2, pos))

		self.player1.durationChanged.connect(self._on_player_duration)
		self.player2.durationChanged.connect(self._on_player_duration)

		self.player1.playbackStateChanged.connect(lambda s: self._on_player_state(self.player1, s))
		self.player2.playbackStateChanged.connect(lambda s: self._on_player_state(self.player2, s))

		self.player1.mediaStatusChanged.connect(lambda _: self._update_volumes())
		self.player2.mediaStatusChanged.connect(lambda _: self._update_volumes())

	def set_files(self, file1, file2):
		self.file1 = os.path.abspath(os.path.expanduser(file1)) if file1 else None
		self.file2 = os.path.abspath(os.path.expanduser(file2)) if file2 else None
		if self.file1 and os.path.exists(self.file1):
			self.player1.setSource(QUrl.fromLocalFile(self.file1))
		else:
			self.player1.setSource(QUrl())

		if self.file2 and os.path.exists(self.file2):
			self.player2.setSource(QUrl.fromLocalFile(self.file2))
		else:
			self.player2.setSource(QUrl())
		self._update_volumes()

	def set_mapping(self, mapping, target_x=None):
		old_player = self._get_player_for_track(self.active_track)
		self.mapping = {
			k: (os.path.abspath(os.path.expanduser(v)) if isinstance(v, str) else v) for k, v in dict(mapping).items()
		}
		self.target_x = target_x
		new_player = self._get_player_for_track(self.active_track)
		if old_player != new_player:
			if new_player == self.player2:
				p2_target = max(0, self.player1.position() + self.time_offset_ms)
				if abs(self.player2.position() - p2_target) > 40:
					self.player2.setPosition(p2_target)
			else:
				p1_target = max(0, self.player2.position() - self.time_offset_ms)
				if abs(self.player1.position() - p1_target) > 40:
					self.player1.setPosition(p1_target)
		self._update_volumes()

	def set_time_offset(self, offset_ms):
		self.time_offset_ms = int(offset_ms)
		p1_pos = self.player1.position()
		p2_target = max(0, p1_pos + self.time_offset_ms)
		self._p2_pos = p2_target
		self.player2.setPosition(p2_target)
		self._update_volumes()

	def _get_player_for_track(self, track):
		if str(track) == "1":
			return self.player1
		if str(track) == "2":
			return self.player2

		target_file = None
		if track == "X":
			resolved_letter = self.target_x or "A"
			target_file = self.mapping.get(resolved_letter)
		elif track in ("A", "B"):
			target_file = self.mapping.get(track)

		if target_file and self.file2 and target_file == self.file2:
			return self.player2
		return self.player1

	def set_active_track(self, track, force=False):
		if not force and self.active_track == track:
			return
		old_player = self._get_player_for_track(self.active_track)
		self.active_track = track
		new_player = self._get_player_for_track(track)

		if force or old_player != new_player:
			if new_player == self.player2:
				p2_target = max(0, self.player1.position() + self.time_offset_ms)
				if abs(self.player2.position() - p2_target) > 40:
					self.player2.setPosition(p2_target)
			else:
				p1_target = max(0, self.player2.position() - self.time_offset_ms)
				if abs(self.player1.position() - p1_target) > 40:
					self.player1.setPosition(p1_target)

		self._update_volumes()
		self.trackChanged.emit(str(self.active_track))

	def _update_volumes(self):
		active_player = self._get_player_for_track(self.active_track)
		active_output = self.audio_output1 if active_player == self.player1 else self.audio_output2
		other_output = self.audio_output2 if active_player == self.player1 else self.audio_output1

		# Inactive player is strictly muted with 0 volume
		other_output.setMuted(True)
		other_output.setVolume(0.0)

		if self.is_muted:
			active_output.setMuted(True)
			active_output.setVolume(0.0)
			return

		vol = self.master_volume
		if self.gain_offset_db != 0.0:
			if self.gain_offset_db > 0 and active_player == self.player1:
				factor = 10.0 ** (-self.gain_offset_db / 20.0)
				vol = max(0, min(100, round(vol * factor)))
			elif self.gain_offset_db < 0 and active_player == self.player2:
				factor = 10.0 ** (self.gain_offset_db / 20.0)
				vol = max(0, min(100, round(vol * factor)))
		active_output.setMuted(False)
		active_output.setVolume(vol / 100.0)

	def play(self):
		p1_pos = self.player1.position()
		p2_pos = self.player2.position()
		p2_target = max(0, p1_pos + self.time_offset_ms)
		if abs(p2_pos - p2_target) > 40:
			self.player2.setPosition(p2_target)

		self._update_volumes()
		if not self.player1.source().isEmpty():
			self.player1.play()
		if not self.player2.source().isEmpty():
			self.player2.play()

	def pause(self):
		self.player1.pause()
		self.player2.pause()

	def toggle_play_pause(self):
		if self.is_playing():
			self.pause()
		else:
			self.play()

	def stop(self):
		self.player1.stop()
		self.player2.stop()

	def seek(self, pos_ms):
		self._p1_pos = pos_ms
		self._p2_pos = max(0, pos_ms + self.time_offset_ms)
		self.player1.setPosition(pos_ms)
		self.player2.setPosition(self._p2_pos)
		self._update_volumes()

	def seek_relative(self, delta_ms):
		curr = self.position()
		new_pos = max(0, curr + delta_ms)
		self.seek(new_pos)

	def set_volume(self, volume):
		self.master_volume = max(0, min(100, volume))
		self._update_volumes()

	def set_muted(self, muted):
		self.is_muted = muted
		self._update_volumes()

	def set_loop(self, enabled, start_ms=None, end_ms=None):
		self.loop_enabled = enabled
		if start_ms is not None:
			self.loop_start_ms = start_ms
		if end_ms is not None:
			self.loop_end_ms = end_ms

	def set_gain_offset(self, db_offset):
		self.gain_offset_db = db_offset
		self._update_volumes()

	def _on_player_pos(self, player, pos):
		if player == self.player1:
			self._p1_pos = pos
		else:
			self._p2_pos = pos
		active = self._get_player_for_track(self.active_track)
		if player == active:
			virt_pos = max(0, pos - self.time_offset_ms) if player == self.player2 else pos
			if self.loop_enabled and self.loop_end_ms > self.loop_start_ms and virt_pos >= self.loop_end_ms:
				self.seek(self.loop_start_ms)
				return
			self.positionChanged.emit(virt_pos)

	def _on_player_duration(self, dur):
		total_dur = max(self.player1.duration(), self.player2.duration())
		self.durationChanged.emit(total_dur)

	def _on_player_state(self, player, state):
		if player == self._get_player_for_track(self.active_track):
			self.stateChanged.emit(state)

	def position(self):
		active = self._get_player_for_track(self.active_track)
		pos = active.position()
		if active == self.player2:
			return max(0, pos - self.time_offset_ms)
		return pos

	def duration(self):
		return max(self.player1.duration(), self.player2.duration())

	def is_playing(self):
		return (
			self.player1.playbackState() == QMediaPlayer.PlaybackState.PlayingState
			or self.player2.playbackState() == QMediaPlayer.PlaybackState.PlayingState
		)


# ─────────────────────────────────────────────
# 9. Anonymized Interactive Waveform Scrubber
# ─────────────────────────────────────────────
class BlindScrubberWidget(QWidget):
	seekRequested = pyqtSignal(int)

	def __init__(self, parent=None):
		super().__init__(parent)
		self.setFixedHeight(84)
		self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
		self.envelope = None
		self.duration_ms = 0
		self.position_ms = 0
		self.loop_start_ms = 0
		self.loop_end_ms = 0
		self.loop_enabled = False
		self.hover_ms = None
		self.setMouseTracking(True)

	def set_data(self, envelope, duration_ms):
		self.envelope = envelope
		self.duration_ms = max(1, duration_ms)
		self.max_amp = (
			max(0.01, float(np.max(np.abs(self.envelope))))
			if self.envelope is not None and len(self.envelope) > 0
			else 1.0
		)
		self.update()

	def set_position(self, pos_ms):
		if self.position_ms != pos_ms:
			self.position_ms = pos_ms
			self.update()

	def set_loop(self, enabled, start_ms, end_ms):
		self.loop_enabled = enabled
		self.loop_start_ms = start_ms
		self.loop_end_ms = end_ms
		self.update()

	def mousePressEvent(self, event):
		if event.button() == Qt.MouseButton.LeftButton and self.duration_ms > 0:
			frac = max(0.0, min(1.0, event.position().x() / self.width()))
			target_ms = int(frac * self.duration_ms)
			self.seekRequested.emit(target_ms)
		super().mousePressEvent(event)

	def mouseMoveEvent(self, event):
		if self.duration_ms > 0:
			frac = max(0.0, min(1.0, event.position().x() / self.width()))
			self.hover_ms = int(frac * self.duration_ms)
			if event.buttons() & Qt.MouseButton.LeftButton:
				self.seekRequested.emit(self.hover_ms)
			self.update()
		super().mouseMoveEvent(event)

	def leaveEvent(self, event):
		self.hover_ms = None
		self.update()
		super().leaveEvent(event)

	def paintEvent(self, event):
		painter = QPainter(self)
		painter.setRenderHint(QPainter.RenderHint.Antialiasing)
		w = self.width()
		h = self.height()

		# Dark metallic card background
		painter.setPen(QPen(QColor("#2d3748"), 1))
		painter.setBrush(QBrush(QColor("#0f141c")))
		painter.drawRoundedRect(0, 0, w - 1, h - 1, 6, 6)

		mid_y = h / 2.0
		painter.setPen(QPen(QColor("#1e293b"), 1, Qt.PenStyle.DashLine))
		painter.drawLine(0, int(mid_y), w, int(mid_y))

		# Anonymized waveform visualization
		if self.envelope is not None and len(self.envelope) > 0 and self.duration_ms > 0:
			play_x = int((self.position_ms / self.duration_ms) * w)
			num_bars = min(w // 3, len(self.envelope) // 2)
			if num_bars > 10:
				step = len(self.envelope) // (num_bars * 2)
				max_amp = getattr(self, "max_amp", 1.0)

				for i in range(num_bars):
					idx = i * step * 2
					if idx >= len(self.envelope):
						break
					bar_x = int((i / num_bars) * w)
					amp = abs(float(self.envelope[idx])) / max_amp
					bar_h = max(2.0, amp * (h * 0.42))

					if bar_x <= play_x:
						painter.setPen(QPen(QColor("#4a9eff"), 1.8))
					else:
						painter.setPen(QPen(QColor("#334155"), 1.8))

					painter.drawLine(bar_x, int(mid_y - bar_h), bar_x, int(mid_y + bar_h))

		# Loop region highlight
		if self.loop_enabled and self.loop_end_ms > self.loop_start_ms and self.duration_ms > 0:
			x1 = int((self.loop_start_ms / self.duration_ms) * w)
			x2 = int((self.loop_end_ms / self.duration_ms) * w)
			painter.setPen(Qt.PenStyle.NoPen)
			painter.setBrush(QBrush(QColor(245, 158, 11, 45)))
			painter.drawRect(x1, 1, max(2, x2 - x1), h - 2)

			painter.setPen(QPen(QColor("#f59e0b"), 2))
			painter.drawLine(x1, 0, x1, h)
			painter.drawLine(x2, 0, x2, h)
			painter.drawLine(x1, 0, x1 + 6, 0)
			painter.drawLine(x1, h, x1 + 6, h)
			painter.drawLine(x2, 0, x2 - 6, 0)
			painter.drawLine(x2, h, x2 - 6, h)

		# Hover guide
		if self.hover_ms is not None and self.duration_ms > 0:
			hover_x = int((self.hover_ms / self.duration_ms) * w)
			painter.setPen(QPen(QColor(255, 255, 255, 70), 1, Qt.PenStyle.DotLine))
			painter.drawLine(hover_x, 0, hover_x, h)

		# Cursor playhead
		if self.duration_ms > 0:
			cur_x = int((self.position_ms / self.duration_ms) * w)
			painter.setPen(QPen(QColor("#ffffff"), 2))
			painter.drawLine(cur_x, 0, cur_x, h)

			painter.setPen(Qt.PenStyle.NoPen)
			painter.setBrush(QBrush(QColor("#00d2ff")))
			tri = QPolygonF([QPointF(cur_x - 5, 0), QPointF(cur_x + 5, 0), QPointF(cur_x, 7)])
			painter.drawPolygon(tri)


# ─────────────────────────────────────────────
# 10. Dedicated Blind Listening Test Widget
# ─────────────────────────────────────────────
class BlindTestWidget(QWidget):
	inspectRequested = pyqtSignal(int)

	def __init__(self, main_window, audio_controller):
		super().__init__()
		self.main_window = main_window
		self.audio = audio_controller
		self.session = None
		self.data1 = None
		self.data2 = None
		self.meta1 = {}
		self.meta2 = {}

		self.test_mode = "preference"  # "preference" or "abx"
		self.total_rounds = 5

		self.audio.positionChanged.connect(self._on_audio_pos)
		self.audio.trackChanged.connect(self._on_track_changed)
		self.audio.stateChanged.connect(self._on_audio_state)

		self._build_ui()

	def _build_ui(self):
		root_layout = QVBoxLayout(self)
		root_layout.setContentsMargins(16, 12, 16, 12)
		root_layout.setSpacing(12)

		# ── Header & Config Bar ──
		config_card = QFrame()
		config_card.setFixedHeight(50)
		config_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
		config_card.setStyleSheet("""
			QFrame { background: #141a29; border: 1px solid #2d3748; border-radius: 8px; }
			QLabel { color: #e2e8f0; font-size: 12px; }
		""")
		config_layout = QHBoxLayout(config_card)
		config_layout.setContentsMargins(12, 0, 12, 0)
		config_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)

		title_label = QLabel("🎧 Blind Listening Test")
		title_label.setStyleSheet("font-size: 15px; font-weight: bold; color: #4a9eff;")

		self.radio_pref = QRadioButton("🎵 Preference Test (Which sounds better?)")
		self.radio_abx = QRadioButton("🔬 ABX Test (Identify X)")
		self.radio_pref.setChecked(True)
		self.radio_pref.toggled.connect(self._on_test_mode_toggled)

		rounds_label = QLabel("Rounds:")
		self.btn_r1 = QPushButton("1 Round")
		self.btn_r5 = QPushButton("5 Rounds")
		self.btn_r10 = QPushButton("10 Rounds")
		for b in (self.btn_r1, self.btn_r5, self.btn_r10):
			b.setCheckable(True)
			b.setFixedHeight(26)
		self.btn_r5.setChecked(True)

		self.round_group = QButtonGroup(self)
		self.round_group.addButton(self.btn_r1, 1)
		self.round_group.addButton(self.btn_r5, 5)
		self.round_group.addButton(self.btn_r10, 10)
		self.round_group.idClicked.connect(self._on_rounds_changed)

		self.lbl_round_badge = QLabel("Round 1 of 5 | Masked 🔒")
		self.lbl_round_badge.setFixedHeight(28)
		self.lbl_round_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
		self.lbl_round_badge.setStyleSheet(
			"background: #2563eb; color: #fff; border-radius: 4px; padding: 4px 10px; font-weight: bold; font-size: 11px;"
		)

		self.btn_restart = QPushButton("🔄 Restart")
		self.btn_restart.setFixedHeight(28)
		self.btn_restart.clicked.connect(self.start_new_session)
		self.btn_restart.setStyleSheet("background: #374151; border-color: #4b5563; font-size: 12px;")

		config_layout.addWidget(title_label)
		config_layout.addSpacing(12)
		config_layout.addWidget(self.radio_pref)
		config_layout.addWidget(self.radio_abx)
		config_layout.addSpacing(16)
		config_layout.addWidget(rounds_label)
		config_layout.addWidget(self.btn_r1)
		config_layout.addWidget(self.btn_r5)
		config_layout.addWidget(self.btn_r10)
		config_layout.addStretch()
		config_layout.addWidget(self.lbl_round_badge)
		config_layout.addSpacing(8)
		config_layout.addWidget(self.btn_restart)
		root_layout.addWidget(config_card)

		# ── Active Test Deck ──
		self.deck_card = QFrame()
		self.deck_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
		self.deck_card.setStyleSheet("QFrame { background: #161e2e; border: 1px solid #2d3748; border-radius: 8px; }")
		deck_layout = QVBoxLayout(self.deck_card)
		deck_layout.setContentsMargins(14, 12, 14, 12)
		deck_layout.setSpacing(10)

		# Sample Selector Buttons
		selector_box = QHBoxLayout()
		selector_box.setSpacing(14)

		self.btn_sample_a = QPushButton("🅰️ Sample A\n(Key: 1 / A)")
		self.btn_sample_b = QPushButton("🅱️ Sample B\n(Key: 2 / B)")
		self.btn_sample_x = QPushButton("❓ Sample X\n(Key: 3 / X)")

		for b in (self.btn_sample_a, self.btn_sample_b, self.btn_sample_x):
			b.setFixedHeight(58)
			b.setCheckable(True)
			b.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))

		self.btn_sample_a.setStyleSheet("""
			QPushButton { font-size: 15px; font-weight: bold; background: #1e293b; color: #94a3b8; border: 2px solid #334155; border-radius: 8px; }
			QPushButton:hover { background: #2563eb; color: #fff; border-color: #60a5fa; }
			QPushButton:checked { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #1d4ed8, stop:1 #2563eb); color: #fff; border-color: #93c5fd; }
		""")
		self.btn_sample_b.setStyleSheet("""
			QPushButton { font-size: 15px; font-weight: bold; background: #1e293b; color: #94a3b8; border: 2px solid #334155; border-radius: 8px; }
			QPushButton:hover { background: #7c3aed; color: #fff; border-color: #a78bfa; }
			QPushButton:checked { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #6d28d9, stop:1 #7c3aed); color: #fff; border-color: #c4b5fd; }
		""")
		self.btn_sample_x.setStyleSheet("""
			QPushButton { font-size: 15px; font-weight: bold; background: #1e293b; color: #94a3b8; border: 2px solid #334155; border-radius: 8px; }
			QPushButton:hover { background: #d97706; color: #fff; border-color: #fbbf24; }
			QPushButton:checked { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #b45309, stop:1 #d97706); color: #fff; border-color: #fde68a; }
		""")

		self.sample_btn_group = QButtonGroup(self)
		self.sample_btn_group.addButton(self.btn_sample_a, 0)
		self.sample_btn_group.addButton(self.btn_sample_b, 1)
		self.sample_btn_group.addButton(self.btn_sample_x, 2)
		self.sample_btn_group.idClicked.connect(self._on_sample_btn_clicked)
		self.btn_sample_a.setChecked(True)
		self.btn_sample_x.setVisible(False)

		selector_box.addWidget(self.btn_sample_a)
		selector_box.addWidget(self.btn_sample_b)
		selector_box.addWidget(self.btn_sample_x)
		deck_layout.addLayout(selector_box)

		# Currently playing status banner
		self.lbl_now_playing = QLabel("Currently Listening to: Sample A")
		self.lbl_now_playing.setAlignment(Qt.AlignmentFlag.AlignCenter)
		self.lbl_now_playing.setStyleSheet("color: #38bdf8; font-size: 13px; font-weight: bold; padding: 2px;")
		deck_layout.addWidget(self.lbl_now_playing)

		# Scrubber
		self.scrubber = BlindScrubberWidget(self)
		self.scrubber.seekRequested.connect(self.audio.seek)
		deck_layout.addWidget(self.scrubber)

		# Transport Controls & Loop bar
		transport_layout = QHBoxLayout()

		self.btn_seek_back = QPushButton("⏪ -5s")
		self.btn_seek_back.clicked.connect(lambda: self.audio.seek_relative(-5000))

		self.btn_play_pause = QPushButton("▶ Play")
		self.btn_play_pause.setFixedWidth(85)
		self.btn_play_pause.setStyleSheet("background: #2563eb; color: #fff; font-weight: bold; border-color: #3b82f6;")
		self.btn_play_pause.clicked.connect(self.audio.toggle_play_pause)

		self.btn_seek_fwd = QPushButton("+5s ⏩")
		self.btn_seek_fwd.clicked.connect(lambda: self.audio.seek_relative(5000))

		self.lbl_time = QLabel("00:00.0 / 00:00.0")
		self.lbl_time.setStyleSheet("font-family: monospace; font-size: 12px; color: #cbd5e1;")

		sep_t1 = QFrame()
		sep_t1.setFrameShape(QFrame.Shape.VLine)
		sep_t1.setStyleSheet("color: #444;")

		self.btn_loop = QPushButton("🔁 Loop: Off")
		self.btn_loop.setCheckable(True)
		self.btn_loop.clicked.connect(self.toggle_loop)

		self.btn_set_in = QPushButton("[ Set In")
		self.btn_set_in.clicked.connect(self.set_loop_in)

		self.btn_set_out = QPushButton("Set Out ]")
		self.btn_set_out.clicked.connect(self.set_loop_out)

		self.btn_clear_loop = QPushButton("Clear")
		self.btn_clear_loop.clicked.connect(self.clear_loop)

		sep_t2 = QFrame()
		sep_t2.setFrameShape(QFrame.Shape.VLine)
		sep_t2.setStyleSheet("color: #444;")

		self.chk_loudness = QCheckBox("⚖️ Equalize Loudness (RMS)")
		self.chk_loudness.setToolTip("Normalizes playback levels so louder files do not bias hearing perception.")
		self.chk_loudness.toggled.connect(self._on_loudness_toggled)

		self.lbl_loudness_info = QLabel("RMS: —")
		self.lbl_loudness_info.setStyleSheet("color: #94a3b8; font-size: 11px;")

		sep_t3 = QFrame()
		sep_t3.setFrameShape(QFrame.Shape.VLine)
		sep_t3.setStyleSheet("color: #444;")

		vol_label = QLabel("🔊")
		self.slider_vol = QSlider(Qt.Orientation.Horizontal)
		self.slider_vol.setRange(0, 100)
		self.slider_vol.setValue(80)
		self.slider_vol.setFixedWidth(80)
		self.slider_vol.valueChanged.connect(self.audio.set_volume)

		transport_layout.addWidget(self.btn_seek_back)
		transport_layout.addWidget(self.btn_play_pause)
		transport_layout.addWidget(self.btn_seek_fwd)
		transport_layout.addWidget(self.lbl_time)
		transport_layout.addWidget(sep_t1)
		transport_layout.addWidget(self.btn_loop)
		transport_layout.addWidget(self.btn_set_in)
		transport_layout.addWidget(self.btn_set_out)
		transport_layout.addWidget(self.btn_clear_loop)
		transport_layout.addWidget(sep_t2)
		transport_layout.addWidget(self.chk_loudness)
		transport_layout.addWidget(self.lbl_loudness_info)
		transport_layout.addStretch()
		transport_layout.addWidget(sep_t3)
		transport_layout.addWidget(vol_label)
		transport_layout.addWidget(self.slider_vol)
		deck_layout.addLayout(transport_layout)

		# ── Time Offset Control Bar ──
		offset_layout = QHBoxLayout()
		offset_layout.setContentsMargins(2, 2, 2, 2)
		offset_layout.setSpacing(6)

		lbl_offset = QLabel("⏱ Time Offset (F2 vs F1):")
		lbl_offset.setStyleSheet("color: #cbd5e1; font-size: 11px; font-weight: bold;")
		lbl_offset.setToolTip("Adjusts timing if files have different leading silence.")

		self.btn_nudge_m50 = QPushButton("-50ms")
		self.btn_nudge_m10 = QPushButton("-10ms")
		self.btn_nudge_p10 = QPushButton("+10ms")
		self.btn_nudge_p50 = QPushButton("+50ms")
		for b in (
			self.btn_nudge_m50,
			self.btn_nudge_m10,
			self.btn_nudge_p10,
			self.btn_nudge_p50,
		):
			b.setFixedHeight(24)
			b.setStyleSheet("background: #334155; color: #f1f5f9; font-size: 11px; padding: 2px 6px;")

		self.btn_nudge_m50.clicked.connect(lambda: self._nudge_offset(-50))
		self.btn_nudge_m10.clicked.connect(lambda: self._nudge_offset(-10))
		self.btn_nudge_p10.clicked.connect(lambda: self._nudge_offset(10))
		self.btn_nudge_p50.clicked.connect(lambda: self._nudge_offset(50))

		self.spin_offset = QSpinBox()
		self.spin_offset.setRange(-60000, 60000)
		self.spin_offset.setSingleStep(10)
		self.spin_offset.setSuffix(" ms")
		self.spin_offset.setValue(0)
		self.spin_offset.setFixedHeight(24)
		self.spin_offset.setFixedWidth(92)
		self.spin_offset.setStyleSheet(
			"background: #0f172a; color: #38bdf8; font-weight: bold; border: 1px solid #475569;"
		)
		self.spin_offset.valueChanged.connect(self._on_offset_spin_changed)

		self.btn_reset_offset = QPushButton("Reset 0ms")
		self.btn_reset_offset.setFixedHeight(24)
		self.btn_reset_offset.setStyleSheet("background: #475569; color: #f1f5f9; font-size: 11px; padding: 2px 6px;")
		self.btn_reset_offset.clicked.connect(lambda: self.spin_offset.setValue(0))

		self.btn_auto_align = QPushButton("⚡ Auto-Align (Detect Delay)")
		self.btn_auto_align.setFixedHeight(24)
		self.btn_auto_align.setToolTip(
			"Automatically computes cross-correlation of audio envelopes to align the start of both files."
		)
		self.btn_auto_align.setStyleSheet(
			"background: #0d9488; color: #fff; font-size: 11px; font-weight: bold; padding: 2px 8px; border-radius: 4px;"
		)
		self.btn_auto_align.clicked.connect(self.auto_align_files)

		self.lbl_align_feedback = QLabel("")
		self.lbl_align_feedback.setStyleSheet("color: #10b981; font-size: 11px;")

		offset_layout.addWidget(lbl_offset)
		offset_layout.addWidget(self.btn_nudge_m50)
		offset_layout.addWidget(self.btn_nudge_m10)
		offset_layout.addWidget(self.spin_offset)
		offset_layout.addWidget(self.btn_nudge_p10)
		offset_layout.addWidget(self.btn_nudge_p50)
		offset_layout.addWidget(self.btn_reset_offset)
		offset_layout.addSpacing(10)
		offset_layout.addWidget(self.btn_auto_align)
		offset_layout.addWidget(self.lbl_align_feedback)
		offset_layout.addStretch()
		deck_layout.addLayout(offset_layout)

		root_layout.addWidget(self.deck_card)

		# ── Voting Deck ──
		self.vote_card = QFrame()
		self.vote_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
		self.vote_card.setStyleSheet(
			"QFrame { background: #141a29; border: 1px solid #2d3748; border-radius: 8px; padding: 6px; }"
		)
		vote_layout = QVBoxLayout(self.vote_card)
		vote_layout.setContentsMargins(12, 10, 12, 10)
		vote_layout.setSpacing(8)

		self.lbl_vote_prompt = QLabel("🤔 Which file sounds better to your ears?")
		self.lbl_vote_prompt.setAlignment(Qt.AlignmentFlag.AlignCenter)
		self.lbl_vote_prompt.setStyleSheet("font-size: 14px; font-weight: bold; color: #f1f5f9;")
		vote_layout.addWidget(self.lbl_vote_prompt)

		buttons_layout = QHBoxLayout()
		buttons_layout.setSpacing(12)

		self.btn_vote_a = QPushButton("👍 Sample A Sounds Better")
		self.btn_vote_b = QPushButton("👍 Sample B Sounds Better")
		self.btn_vote_tie = QPushButton("🤷 No Audible Difference / Same")

		self.btn_vote_a.setFixedHeight(44)
		self.btn_vote_b.setFixedHeight(44)
		self.btn_vote_tie.setFixedHeight(44)

		self.btn_vote_a.setStyleSheet(
			"background: #1e3a8a; color: #fff; font-size: 13px; font-weight: bold; border: 1px solid #3b82f6; border-radius: 6px;"
		)
		self.btn_vote_b.setStyleSheet(
			"background: #581c87; color: #fff; font-size: 13px; font-weight: bold; border: 1px solid #9333ea; border-radius: 6px;"
		)
		self.btn_vote_tie.setStyleSheet(
			"background: #334155; color: #e2e8f0; font-size: 13px; font-weight: bold; border: 1px solid #475569; border-radius: 6px;"
		)

		self.btn_vote_a.clicked.connect(lambda: self.submit_vote("A"))
		self.btn_vote_b.clicked.connect(lambda: self.submit_vote("B"))
		self.btn_vote_tie.clicked.connect(lambda: self.submit_vote("EQUAL"))

		buttons_layout.addWidget(self.btn_vote_a)
		buttons_layout.addWidget(self.btn_vote_b)
		buttons_layout.addWidget(self.btn_vote_tie)
		vote_layout.addLayout(buttons_layout)

		self.btn_reveal_early = QPushButton("🔓 Reveal Answer Now")
		self.btn_reveal_early.setStyleSheet("color: #94a3b8; font-size: 11px;")
		self.btn_reveal_early.clicked.connect(self._finish_and_reveal)
		vote_layout.addWidget(self.btn_reveal_early, alignment=Qt.AlignmentFlag.AlignRight)

		root_layout.addWidget(self.vote_card)

		# ── Reveal Results Card (Initially hidden) ──
		self.reveal_card = QFrame()
		self.reveal_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
		self.reveal_card.setStyleSheet(
			"QFrame { background: #111827; border: 2px solid #3b82f6; border-radius: 8px; padding: 8px; }"
		)
		self.reveal_layout = QVBoxLayout(self.reveal_card)
		self.reveal_layout.setContentsMargins(14, 12, 14, 12)
		self.reveal_layout.setSpacing(10)
		self.reveal_card.setVisible(False)
		root_layout.addWidget(self.reveal_card)

		root_layout.addStretch(1)

	# ── File and Session Setup ─────────────────────────────────
	def set_files(self, data1, data2, meta1, meta2):
		self.data1 = data1
		self.data2 = data2
		self.meta1 = meta1 or {}
		self.meta2 = meta2 or {}

		# Prepare scrubber envelope (average of envelopes if both loaded)
		if data1 and data2:
			env = (data1[1] + data2[1]) * 0.5
			dur_ms = int(max(data1[0][-1], data2[0][-1]) * 1000)
		elif data1:
			env = data1[1]
			dur_ms = int(data1[0][-1] * 1000)
		elif data2:
			env = data2[1]
			dur_ms = int(data2[0][-1] * 1000)
		else:
			env = None
			dur_ms = 0

		self.scrubber.set_data(env, dur_ms)

		# Update loudness info label
		if self.meta1.get("rms_db") is not None and self.meta2.get("rms_db") is not None:
			diff = self.meta1["rms_db"] - self.meta2["rms_db"]
			self.lbl_loudness_info.setText(
				f"RMS: F1 {self.meta1['rms_db']:.1f} dB | F2 {self.meta2['rms_db']:.1f} dB (Δ {abs(diff):.1f} dB)"
			)
			if self.chk_loudness.isChecked():
				self.audio.set_gain_offset(diff)
		else:
			self.lbl_loudness_info.setText("RMS: —")

		self.start_new_session()

	def on_enter_mode(self):
		if not self.data1 or not self.data2:
			self.lbl_vote_prompt.setText("⚠️ Please load File 1 and File 2 to start a Blind Test.")
			self.btn_vote_a.setEnabled(False)
			self.btn_vote_b.setEnabled(False)
			self.btn_vote_tie.setEnabled(False)
		else:
			self.btn_vote_a.setEnabled(True)
			self.btn_vote_b.setEnabled(True)
			self.btn_vote_tie.setEnabled(True)
			if not self.session:
				self.start_new_session()

	def start_new_session(self):
		if not self.data1 or not self.data2:
			return

		file1 = self.data1[7]
		file2 = self.data2[7]
		self.session = BlindTestSession(file1, file2, mode=self.test_mode, total_rounds=self.total_rounds)
		self.audio.set_mapping(self.session.get_current_mapping(), self.session.get_target_x())
		self.select_sample("A")

		self.reveal_card.setVisible(False)
		self.deck_card.setVisible(True)
		self.vote_card.setVisible(True)
		self._update_round_ui()

	def _update_round_ui(self):
		if not self.session:
			return
		self.lbl_round_badge.setText(f"Round {self.session.current_round} of {self.session.total_rounds} | Masked 🔒")
		if self.test_mode == "abx":
			self.btn_sample_x.setVisible(True)
			self.lbl_vote_prompt.setText("🎯 Which reference file matches Sample X?")
			self.btn_vote_a.setText("🅰️ Sample X is Sample A")
			self.btn_vote_b.setText("🅱️ Sample X is Sample B")
			self.btn_vote_tie.setVisible(False)
		else:
			self.btn_sample_x.setVisible(False)
			self.lbl_vote_prompt.setText("🤔 Which file sounds better to your ears?")
			self.btn_vote_a.setText("👍 Sample A Sounds Better")
			self.btn_vote_b.setText("👍 Sample B Sounds Better")
			self.btn_vote_tie.setVisible(True)

	def _on_test_mode_toggled(self):
		self.test_mode = "preference" if self.radio_pref.isChecked() else "abx"
		self.start_new_session()

	def _on_rounds_changed(self, count):
		self.total_rounds = count
		self.start_new_session()

	def _on_sample_btn_clicked(self, idx):
		sample_keys = ["A", "B", "X"]
		self.select_sample(sample_keys[idx])

	def select_sample(self, key):
		if key == "A":
			self.btn_sample_a.setChecked(True)
			self.audio.set_active_track("A")
			self.lbl_now_playing.setText("Currently Listening to: Sample A")
			self.lbl_now_playing.setStyleSheet("color: #60a5fa; font-size: 13px; font-weight: bold;")
		elif key == "B":
			self.btn_sample_b.setChecked(True)
			self.audio.set_active_track("B")
			self.lbl_now_playing.setText("Currently Listening to: Sample B")
			self.lbl_now_playing.setStyleSheet("color: #c084fc; font-size: 13px; font-weight: bold;")
		elif key == "X":
			self.btn_sample_x.setChecked(True)
			self.audio.set_active_track("X")
			self.lbl_now_playing.setText("Currently Listening to: Mystery Sample X")
			self.lbl_now_playing.setStyleSheet("color: #f59e0b; font-size: 13px; font-weight: bold;")

	def submit_vote(self, choice):
		if not self.session:
			return
		self.session.submit_vote(choice)
		if self.session.is_finished:
			self._finish_and_reveal()
		else:
			self.audio.active_track = None
			self.audio.set_mapping(self.session.get_current_mapping(), self.session.get_target_x())
			self.select_sample("A")
			self._update_round_ui()

	def _finish_and_reveal(self):
		if not self.session:
			return
		self.session.is_finished = True
		stats = self.session.compute_statistics()
		self._display_reveal(stats)

	def _clear_layout(self, layout):
		while layout.count():
			item = layout.takeAt(0)
			if item.widget():
				item.widget().deleteLater()
			elif item.layout():
				self._clear_layout(item.layout())

	def _display_reveal(self, stats):
		self.audio.pause()
		self.deck_card.setVisible(False)
		self.vote_card.setVisible(False)
		self.reveal_card.setVisible(True)

		# Recursively clear old widgets and child layouts in reveal layout
		self._clear_layout(self.reveal_layout)

		# 1. Headline
		headline = QLabel("🎉 Blind Test Results — Identities Revealed")
		headline.setStyleSheet("font-size: 16px; font-weight: bold; color: #38bdf8;")
		headline.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
		self.reveal_layout.addWidget(headline)

		# 2. Verdict Banner
		verdict_frame = QFrame()
		verdict_frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
		verdict_layout = QVBoxLayout(verdict_frame)
		verdict_layout.setContentsMargins(12, 10, 12, 10)
		verdict_layout.setSpacing(4)

		fname1 = os.path.basename(self.session.file1)
		fname2 = os.path.basename(self.session.file2)

		if stats["mode"] == "preference":
			winner = stats["winner_file"]
			pref1 = stats["preference_counts"][self.session.file1]
			pref2 = stats["preference_counts"][self.session.file2]
			ties = stats["preference_counts"].get("equal", 0)

			if winner == self.session.file1:
				summary_text = f"🏆 You preferred File 1: {fname1} ({pref1} vs {pref2} votes)"
			elif winner == self.session.file2:
				summary_text = f"🏆 You preferred File 2: {fname2} ({pref2} vs {pref1} votes)"
			else:
				summary_text = f"🤝 Tied Preference ({pref1} vs {pref2}, {ties} ties)"

			p_val = stats["p_value"]
			if p_val < 0.05:
				sig_text = f"Confidence: {stats['confidence_pct']:.1f}% (p = {p_val:.4f} — Statistically Significant! You reliably hear the difference.)"
				verdict_frame.setStyleSheet("background: #064e3b; border: 1px solid #10b981; border-radius: 6px;")
			else:
				sig_text = f"Confidence: {stats['confidence_pct']:.1f}% (p = {p_val:.4f} — Not statistically significant, differences may be subtle or inaudible.)"
				verdict_frame.setStyleSheet("background: #312e81; border: 1px solid #6366f1; border-radius: 6px;")
		else:
			summary_text = f"🎯 ABX Accuracy: {stats['accuracy_pct']:.1f}% ({stats['correct_count']} / {stats['total_trials']} Correct)"
			p_val = stats["p_value"]
			if p_val < 0.05:
				sig_text = f"Statistical Confidence: {stats['confidence_pct']:.1f}% (p = {p_val:.4f} — Positive Identification! Differences are audibly distinct.)"
				verdict_frame.setStyleSheet("background: #064e3b; border: 1px solid #10b981; border-radius: 6px;")
			else:
				sig_text = f"Statistical Confidence: {stats['confidence_pct']:.1f}% (p = {p_val:.4f} — Inconclusive audibility.)"
				verdict_frame.setStyleSheet("background: #312e81; border: 1px solid #6366f1; border-radius: 6px;")

		lbl_verdict = QLabel(summary_text)
		lbl_verdict.setStyleSheet("font-size: 14px; font-weight: bold; color: #f8fafc;")
		lbl_sig = QLabel(sig_text)
		lbl_sig.setStyleSheet("font-size: 12px; color: #e2e8f0;")
		verdict_layout.addWidget(lbl_verdict)
		verdict_layout.addWidget(lbl_sig)
		self.reveal_layout.addWidget(verdict_frame)

		# 3. Side-by-Side Metadata Cards
		cards_layout = QHBoxLayout()
		card1 = self._build_meta_card("File 1", self.session.file1, self.meta1, "#1f77b4")
		card2 = self._build_meta_card("File 2", self.session.file2, self.meta2, "#d62728")
		cards_layout.addWidget(card1)
		cards_layout.addWidget(card2)
		self.reveal_layout.addLayout(cards_layout)

		# 4. Trials Breakdown Table
		table = QTableWidget()
		table.setColumnCount(5)
		table.setHorizontalHeaderLabels(["Round", "Sample A Was", "Sample B Was", "Your Selection", "Outcome"])
		table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
		table.setRowCount(len(self.session.trials))
		table.setStyleSheet("""
			QTableWidget { background: #0f172a; gridline-color: #334155; border: 1px solid #334155; color: #f1f5f9; }
			QHeaderView::section { background: #1e293b; color: #94a3b8; font-weight: bold; padding: 4px; }
		""")
		for row, trial in enumerate(self.session.trials):
			mapping = trial["mapping"]
			f1_name = os.path.basename(mapping["A"])
			f2_name = os.path.basename(mapping["B"])
			choice = trial["choice"]

			if stats["mode"] == "preference":
				pref_f = trial.get("preferred_file")
				pref_name = os.path.basename(pref_f) if pref_f else "Equal / Tie"
				outcome = f"Preferred: {pref_name}"
			else:
				correct = trial.get("correct", False)
				outcome = "✅ Correct" if correct else "❌ Incorrect"

			table.setItem(row, 0, QTableWidgetItem(f"Round {trial['round']}"))
			table.setItem(row, 1, QTableWidgetItem(f1_name))
			table.setItem(row, 2, QTableWidgetItem(f2_name))
			table.setItem(row, 3, QTableWidgetItem(choice))
			table.setItem(row, 4, QTableWidgetItem(outcome))

		table.setFixedHeight(min(140, 30 + len(self.session.trials) * 26))
		self.reveal_layout.addWidget(table)

		# 5. Action Buttons (Inspect in Spectrogram)
		action_layout = QHBoxLayout()
		btn_swipe = QPushButton("🔍 Inspect Difference in Swipe View")
		btn_swipe.setStyleSheet("background: #0284c7; color: #fff; font-weight: bold; padding: 8px;")
		btn_swipe.clicked.connect(lambda: self.inspectRequested.emit(1))

		btn_2up = QPushButton("⊞ Inspect in 2-Up View")
		btn_2up.setStyleSheet("background: #374151; color: #fff; padding: 8px;")
		btn_2up.clicked.connect(lambda: self.inspectRequested.emit(0))

		btn_restart2 = QPushButton("🔄 Start Another Blind Test")
		btn_restart2.setStyleSheet("background: #059669; color: #fff; font-weight: bold; padding: 8px;")
		btn_restart2.clicked.connect(self.start_new_session)

		action_layout.addWidget(btn_swipe)
		action_layout.addWidget(btn_2up)
		action_layout.addStretch()
		action_layout.addWidget(btn_restart2)
		self.reveal_layout.addLayout(action_layout)
		self.reveal_layout.addStretch(1)

	def _build_meta_card(self, title, filepath, meta, border_color):
		card = QFrame()
		card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
		card.setStyleSheet(f"""
			QFrame {{ background: #1e293b; border: 1px solid {border_color}; border-radius: 6px; padding: 6px; }}
			QLabel {{ color: #cbd5e1; font-size: 11px; }}
		""")
		layout = QVBoxLayout(card)
		layout.setContentsMargins(10, 8, 10, 8)
		layout.setSpacing(3)

		fname = os.path.basename(filepath)
		t_label = QLabel(f"<b>{title}: {fname}</b>")
		t_label.setStyleSheet(f"font-size: 12px; color: {border_color};")
		layout.addWidget(t_label)

		codec = meta.get("codec_name", "Unknown")
		sr = meta.get("sample_rate", "Unknown")
		ch = meta.get("channels", "Unknown")
		br = format_bitrate(meta.get("bit_rate"))
		sz = format_filesize(meta.get("size"))
		rms = f"{meta['rms_db']:.1f} dB" if "rms_db" in meta else "—"

		layout.addWidget(QLabel(f"Codec: <b>{codec}</b> | Channels: <b>{ch}</b>"))
		layout.addWidget(QLabel(f"Sample Rate: <b>{sr} Hz</b> | Bitrate: <b>{br}</b>"))
		layout.addWidget(QLabel(f"File Size: <b>{sz}</b> | RMS Loudness: <b>{rms}</b>"))
		return card

	# ── Audio and Loop Handlers ────────────────────────────────
	def _on_audio_pos(self, pos_ms):
		self.scrubber.set_position(pos_ms)
		total_ms = self.audio.duration()
		self.lbl_time.setText(f"{format_time_ms(pos_ms)} / {format_time_ms(total_ms)}")

	def _on_track_changed(self, track):
		if track == "A":
			self.btn_sample_a.setChecked(True)
		elif track == "B":
			self.btn_sample_b.setChecked(True)
		elif track == "X":
			self.btn_sample_x.setChecked(True)

	def _on_audio_state(self, state):
		if state == QMediaPlayer.PlaybackState.PlayingState:
			self.btn_play_pause.setText("⏸ Pause")
			self.btn_play_pause.setStyleSheet(
				"background: #ea580c; color: #fff; font-weight: bold; border-color: #f97316;"
			)
		else:
			self.btn_play_pause.setText("▶ Play")
			self.btn_play_pause.setStyleSheet(
				"background: #2563eb; color: #fff; font-weight: bold; border-color: #3b82f6;"
			)

	def toggle_loop(self):
		is_checked = self.btn_loop.isChecked()
		self.btn_loop.setText("🔁 Loop: On" if is_checked else "🔁 Loop: Off")
		self.audio.set_loop(is_checked)
		self.scrubber.set_loop(is_checked, self.audio.loop_start_ms, self.audio.loop_end_ms)

	def set_loop_in(self):
		pos = self.audio.position()
		self.audio.set_loop(self.btn_loop.isChecked(), start_ms=pos)
		self.scrubber.set_loop(self.btn_loop.isChecked(), pos, self.audio.loop_end_ms)

	def set_loop_out(self):
		pos = self.audio.position()
		self.audio.set_loop(self.btn_loop.isChecked(), end_ms=pos)
		self.scrubber.set_loop(self.btn_loop.isChecked(), self.audio.loop_start_ms, pos)

	def clear_loop(self):
		self.btn_loop.setChecked(False)
		self.btn_loop.setText("🔁 Loop: Off")
		self.audio.set_loop(False, start_ms=0, end_ms=0)
		self.scrubber.set_loop(False, 0, 0)

	def _on_loudness_toggled(self, checked):
		if checked and self.meta1.get("rms_db") is not None and self.meta2.get("rms_db") is not None:
			diff = self.meta1["rms_db"] - self.meta2["rms_db"]
			self.audio.set_gain_offset(diff)
		else:
			self.audio.set_gain_offset(0.0)

	def _nudge_offset(self, delta_ms):
		val = self.spin_offset.value() + delta_ms
		self.spin_offset.setValue(val)

	def _on_offset_spin_changed(self, val):
		self.audio.set_time_offset(val)

	def auto_align_files(self):
		if not self.data1 or not self.data2:
			self.lbl_align_feedback.setText("⚠️ Load both files first")
			return
		env1 = self.data1[1]
		env2 = self.data2[1]
		t1 = self.data1[0]
		t2 = self.data2[0]
		dur_sec = max(t1[-1], t2[-1])
		if len(env1) < 10 or len(env2) < 10 or dur_sec <= 0:
			self.lbl_align_feedback.setText("⚠️ Insufficient audio data")
			return

		# Standardized cross-correlation on normalized envelopes
		e1 = env1 - np.mean(env1)
		e2 = env2 - np.mean(env2)
		norm1 = np.linalg.norm(e1)
		norm2 = np.linalg.norm(e2)
		if norm1 == 0 or norm2 == 0:
			self.lbl_align_feedback.setText("⚠️ Silent audio file")
			return

		e1 = e1 / norm1
		e2 = e2 / norm2

		corr = np.correlate(e2, e1, mode="full")
		lags = np.arange(-len(e1) + 1, len(e1))
		dt = dur_sec / len(e1)
		best_lag = lags[np.argmax(corr)]
		offset_ms = round(best_lag * dt * 1000)

		self.spin_offset.setValue(offset_ms)
		sign = "+" if offset_ms >= 0 else ""
		self.lbl_align_feedback.setText(f"✓ Detected {sign}{offset_ms} ms delay")

	def handle_key(self, event):
		key = event.key()
		if key == Qt.Key.Key_Space:
			self.audio.toggle_play_pause()
		elif key in (Qt.Key.Key_A, Qt.Key.Key_1):
			self.select_sample("A")
		elif key in (Qt.Key.Key_B, Qt.Key.Key_2):
			self.select_sample("B")
		elif key in (Qt.Key.Key_X, Qt.Key.Key_3) and self.test_mode == "abx":
			self.select_sample("X")
		elif key == Qt.Key.Key_L:
			self.btn_loop.toggle()
			self.toggle_loop()
		elif key == Qt.Key.Key_Left:
			self.audio.seek_relative(-5000)
		elif key == Qt.Key.Key_Right:
			self.audio.seek_relative(5000)


# ─────────────────────────────────────────────
# 11. Main Window
# ─────────────────────────────────────────────
class MainWindow(QMainWindow):
	def __init__(self, file1=None, file2=None):
		super().__init__()
		self.setWindowTitle("🦫 Espectrograma del Carpincho — Comparador de Audio & Test a Ciegas 🧉")
		self.resize(1540, 980)

		# Ícono oficial del carpincho
		icon_path = Path(__file__).resolve().parent / "icon.png"
		if icon_path.exists():
			self.setWindowIcon(QIcon(str(icon_path)))

		# Style
		self.setStyleSheet("""
			QMainWindow { background: #1a1a2e; }
			QWidget { background: #1a1a2e; color: #e0e0e0; font-family: 'Segoe UI', sans-serif; }
			QPushButton { background: #16213e; color: #e0e0e0; border: 1px solid #444; border-radius: 6px; padding: 6px 14px; font-size: 12px; }
			QPushButton:hover { background: #0f3460; border-color: #4a9eff; }
			QPushButton:checked { background: #4a9eff; color: #fff; border-color: #4a9eff; }
			QPushButton:disabled { background: #111; color: #555; }
			QLabel { color: #aaa; font-size: 11px; }
			QSlider::groove:horizontal { background: #333; height: 4px; border-radius: 2px; }
			QSlider::handle:horizontal { background: #4a9eff; width: 14px; height: 14px; border-radius: 7px; margin: -5px 0; }
		""")

		self.thread1, self.thread2 = None, None
		self.data1, self.data2 = None, None
		self.meta1, self.meta2 = None, None
		self.current_mode = "2up"

		self.audio_controller = AudioSyncController(self)
		self.audio_controller.positionChanged.connect(self._on_audio_position)
		self.audio_controller.stateChanged.connect(self._on_audio_state)

		self._build_ui()

		if file1:
			self.start_loading1(os.path.abspath(os.path.expanduser(file1)))
		if file2:
			self.start_loading2(os.path.abspath(os.path.expanduser(file2)))

	def _build_ui(self):
		root = QWidget()
		self.setCentralWidget(root)
		root_layout = QVBoxLayout(root)
		root_layout.setContentsMargins(8, 8, 8, 8)
		root_layout.setSpacing(6)

		# ── Toolbar ──
		toolbar = QWidget()
		toolbar_layout = QHBoxLayout(toolbar)
		toolbar_layout.setContentsMargins(0, 0, 0, 0)

		self.btn_load1 = QPushButton("📂 Load File 1")
		self.btn_load1.clicked.connect(self.load_file1_dialog)
		self.label1 = QLabel("File 1: —")

		self.btn_load2 = QPushButton("📂 Load File 2")
		self.btn_load2.clicked.connect(self.load_file2_dialog)
		self.label2 = QLabel("File 2: —")

		sep1 = QFrame()
		sep1.setFrameShape(QFrame.Shape.VLine)
		sep1.setStyleSheet("color: #444;")

		# Zoom Reset & Save
		self.btn_reset_zoom = QPushButton("🔍 Reset Zoom")
		self.btn_reset_zoom.clicked.connect(self.reset_zoom)
		self.btn_reset_zoom.setStyleSheet("background: #5a3a2b; border-color: #7a4a3b;")

		self.btn_save = QPushButton("💾 Save Image")
		self.btn_save.clicked.connect(self.save_image)
		self.btn_save.setStyleSheet("background: #2a5a3b; border-color: #3a7a4b;")

		sep2 = QFrame()
		sep2.setFrameShape(QFrame.Shape.VLine)
		sep2.setStyleSheet("color: #444;")

		# Mode buttons
		mode_label = QLabel("View:")
		mode_label.setStyleSheet("color: #888; font-weight: bold;")

		self.btn_2up = QPushButton("⊞ 2-Up")
		self.btn_swipe = QPushButton("⇔ Swipe")
		self.btn_onion = QPushButton("⊙ Onion")
		self.btn_overlay = QPushButton("疊 Overlay")
		self.btn_toggle = QPushButton("🖱 Toggle")
		self.btn_blind = QPushButton("🎧 Blind Test")
		self.btn_blind.setStyleSheet(
			"QPushButton:checked { background: #9c27b0; border-color: #ba68c8; color: #fff; font-weight: bold; }"
		)

		for b in (
			self.btn_2up,
			self.btn_swipe,
			self.btn_onion,
			self.btn_overlay,
			self.btn_toggle,
			self.btn_blind,
		):
			b.setCheckable(True)
		self.btn_2up.setChecked(True)

		self.mode_group = QButtonGroup()
		self.mode_group.addButton(self.btn_2up, 0)
		self.mode_group.addButton(self.btn_swipe, 1)
		self.mode_group.addButton(self.btn_onion, 2)
		self.mode_group.addButton(self.btn_overlay, 3)
		self.mode_group.addButton(self.btn_toggle, 4)
		self.mode_group.addButton(self.btn_blind, 5)
		self.mode_group.idClicked.connect(self._on_mode_change)

		self.onion_controls = QWidget()
		oc_layout = QHBoxLayout(self.onion_controls)
		oc_layout.setContentsMargins(4, 0, 4, 0)
		oc_layout.addWidget(QLabel("F1 α:"))
		self.slider_alpha1 = QSlider(Qt.Orientation.Horizontal)
		self.slider_alpha1.setRange(10, 100)
		self.slider_alpha1.setValue(70)
		self.slider_alpha1.setFixedWidth(80)
		self.slider_alpha1.valueChanged.connect(self._refresh_onion)
		oc_layout.addWidget(self.slider_alpha1)
		oc_layout.addWidget(QLabel("F2 α:"))
		self.slider_alpha2 = QSlider(Qt.Orientation.Horizontal)
		self.slider_alpha2.setRange(10, 100)
		self.slider_alpha2.setValue(50)
		self.slider_alpha2.setFixedWidth(80)
		self.slider_alpha2.valueChanged.connect(self._refresh_onion)
		oc_layout.addWidget(self.slider_alpha2)
		self.onion_controls.setVisible(False)

		toolbar_layout.addWidget(self.btn_load1)
		toolbar_layout.addWidget(self.label1)
		toolbar_layout.addWidget(sep1)
		toolbar_layout.addWidget(self.btn_load2)
		toolbar_layout.addWidget(self.label2)
		toolbar_layout.addStretch()
		toolbar_layout.addWidget(QLabel("💡 Hint: Scroll to Zoom | Right-Click to Pan"))
		toolbar_layout.addWidget(self.btn_reset_zoom)
		toolbar_layout.addWidget(self.btn_save)
		toolbar_layout.addWidget(sep2)
		toolbar_layout.addWidget(mode_label)
		toolbar_layout.addWidget(self.btn_2up)
		toolbar_layout.addWidget(self.btn_swipe)
		toolbar_layout.addWidget(self.btn_onion)
		toolbar_layout.addWidget(self.btn_overlay)
		toolbar_layout.addWidget(self.btn_toggle)
		toolbar_layout.addWidget(self.btn_blind)
		toolbar_layout.addWidget(self.onion_controls)
		root_layout.addWidget(toolbar)

		self.swipe_hint = QLabel("← Drag to swipe between files →")
		self.swipe_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
		self.swipe_hint.setStyleSheet("color: #4a9eff; font-size: 11px;")
		self.swipe_hint.setVisible(False)
		root_layout.addWidget(self.swipe_hint)

		# ── Stacked Views ──
		self.stack = QStackedWidget()
		root_layout.addWidget(self.stack, stretch=1)

		# 0: 2-Up
		page_2up = QWidget()
		layout_2up = QHBoxLayout(page_2up)
		layout_2up.setContentsMargins(0, 0, 0, 0)
		left_col, right_col = QVBoxLayout(), QVBoxLayout()
		self.canvas1 = AudioPlotCanvas(self, width=6, height=9)
		self.canvas2 = AudioPlotCanvas(self, width=6, height=9)
		left_col.addWidget(self.canvas1)
		right_col.addWidget(self.canvas2)
		layout_2up.addLayout(left_col)
		layout_2up.addLayout(right_col)
		self.stack.addWidget(page_2up)

		# 1: Swipe
		page_swipe = QWidget()
		layout_swipe = QVBoxLayout(page_swipe)
		layout_swipe.setContentsMargins(0, 0, 0, 0)
		self.swipe_canvas = SwipeCanvas(self, width=12, height=9)
		self.swipe_canvas.setCursor(QCursor(Qt.CursorShape.SplitHCursor))
		layout_swipe.addWidget(self.swipe_canvas)
		self.stack.addWidget(page_swipe)

		# 2: Onion Skin
		page_onion = QWidget()
		layout_onion = QVBoxLayout(page_onion)
		layout_onion.setContentsMargins(0, 0, 0, 0)
		self.onion_canvas = OnionSkinCanvas(self, width=10, height=9)
		layout_onion.addWidget(self.onion_canvas)
		self.stack.addWidget(page_onion)

		# 3: Overlay
		page_overlay = QWidget()
		layout_overlay = QVBoxLayout(page_overlay)
		layout_overlay.setContentsMargins(0, 0, 0, 0)
		self.overlay_canvas = OverlayCanvas(self, width=10, height=9)
		layout_overlay.addWidget(self.overlay_canvas)
		self.stack.addWidget(page_overlay)

		# 4: Toggle
		page_toggle = QWidget()
		layout_toggle = QVBoxLayout(page_toggle)
		layout_toggle.setContentsMargins(0, 0, 0, 0)
		self.toggle_canvas = ToggleCanvas(self, width=10, height=9)
		layout_toggle.addWidget(self.toggle_canvas)
		self.stack.addWidget(page_toggle)

		# 5: Blind Test View
		self.blind_widget = BlindTestWidget(self, self.audio_controller)
		self.blind_widget.inspectRequested.connect(self._switch_to_visual_inspect)
		self.stack.addWidget(self.blind_widget)

		self.all_canvases = [
			self.canvas1,
			self.canvas2,
			self.swipe_canvas,
			self.onion_canvas,
			self.overlay_canvas,
			self.toggle_canvas,
		]

		# ── Bottom Player Bar (For standard visual views) ──
		self.bottom_player_bar = QWidget()
		bp_layout = QHBoxLayout(self.bottom_player_bar)
		bp_layout.setContentsMargins(6, 4, 6, 4)

		self.bp_play_btn = QPushButton("▶ Play")
		self.bp_play_btn.setFixedWidth(75)
		self.bp_play_btn.setStyleSheet("background: #2563eb; color: #fff; font-weight: bold;")
		self.bp_play_btn.clicked.connect(self.audio_controller.toggle_play_pause)

		self.bp_btn_f1 = QPushButton("F1")
		self.bp_btn_f2 = QPushButton("F2")
		for b in (self.bp_btn_f1, self.bp_btn_f2):
			b.setCheckable(True)
			b.setFixedWidth(42)
		self.bp_btn_f1.setChecked(True)
		self.bp_btn_f1.setStyleSheet("QPushButton:checked { background: #1f77b4; color: #fff; }")
		self.bp_btn_f2.setStyleSheet("QPushButton:checked { background: #d62728; color: #fff; }")

		self.bp_track_group = QButtonGroup(self)
		self.bp_track_group.addButton(self.bp_btn_f1, 1)
		self.bp_track_group.addButton(self.bp_btn_f2, 2)
		self.bp_track_group.idClicked.connect(self._on_bp_track_changed)

		self.bp_slider = QSlider(Qt.Orientation.Horizontal)
		self.bp_slider.setRange(0, 1000)
		self.bp_slider.sliderMoved.connect(
			lambda val: self.audio_controller.seek(int(val / 1000.0 * max(1, self.audio_controller.duration())))
		)

		self.bp_time_label = QLabel("00:00.0 / 00:00.0")
		self.bp_time_label.setStyleSheet("font-family: monospace; font-size: 11px;")

		bp_vol_lbl = QLabel("🔊")
		self.bp_slider_vol = QSlider(Qt.Orientation.Horizontal)
		self.bp_slider_vol.setRange(0, 100)
		self.bp_slider_vol.setValue(80)
		self.bp_slider_vol.setFixedWidth(70)
		self.bp_slider_vol.valueChanged.connect(self.audio_controller.set_volume)

		bp_layout.addWidget(self.bp_play_btn)
		bp_layout.addWidget(self.bp_btn_f1)
		bp_layout.addWidget(self.bp_btn_f2)
		bp_layout.addWidget(self.bp_slider)
		bp_layout.addWidget(self.bp_time_label)
		bp_layout.addWidget(bp_vol_lbl)
		bp_layout.addWidget(self.bp_slider_vol)
		root_layout.addWidget(self.bottom_player_bar)

	# ── Synced Zoom & Pan ──────────────────────────────────────
	def apply_zoom_pan(self, source_ax, new_xlim, new_ylim, reset_limits=None):
		category = None
		if source_ax and hasattr(source_ax, "tag_cat"):
			category = source_ax.tag_cat

		for canvas in self.all_canvases:
			is_vis = canvas.isVisible()
			for ax in canvas.fig.axes:
				if not hasattr(ax, "tag_cat"):
					continue

				if reset_limits:
					if ax.tag_cat == "wave":
						ax.set_xlim([0, reset_limits["max_time"]])
						ax.set_ylim([reset_limits["min_env"], reset_limits["max_env"]])
					elif ax.tag_cat == "spec":
						ax.set_xlim([0, reset_limits["max_time"]])
						ax.set_ylim([0, reset_limits["max_freq"]])
					elif ax.tag_cat == "fft":
						ax.set_xlim([0, reset_limits["max_freq"]])
						ax.set_ylim([reset_limits["min_psd"], reset_limits["max_psd"]])
					continue

				if new_xlim is not None and (
					(category in ["wave", "spec"] and ax.tag_cat in ["wave", "spec"])
					or (category == "fft" and ax.tag_cat == "fft")
				):
					ax.set_xlim(new_xlim)

				if new_ylim is not None and category == ax.tag_cat:
					ax.set_ylim(new_ylim)

			# Performance: Only redraw the currently active/visible canvas!
			if is_vis:
				if hasattr(canvas, "_update_clip_geometry"):
					canvas._update_clip_geometry()
				canvas.draw_idle()

	def reset_zoom(self):
		if self.data1 or self.data2:
			limits = self.calculate_global_limits()
			self.apply_zoom_pan(None, None, None, reset_limits=limits)

	# ── Tools & Files ──────────────────────────────────────────
	def save_image(self):
		if not self.data1 and not self.data2:
			return
		filename, _ = QFileDialog.getSaveFileName(
			self,
			"Save Image",
			"audio_comparison.png",
			"PNG Files (*.png);;JPEG Files (*.jpg);;All Files (*)",
		)
		if filename:
			self.stack.grab().save(filename)

	def _on_bp_track_changed(self, idx):
		self.audio_controller.set_active_track(str(idx))
		if self.current_mode == "toggle" and hasattr(self, "toggle_canvas"):
			self.toggle_canvas.showing_f2 = idx == 2
			self.toggle_canvas._update_visibility()

	def _on_mode_change(self, idx):
		modes = ["2up", "swipe", "onion", "overlay", "toggle", "blind"]
		self.current_mode = modes[idx]
		self.stack.setCurrentIndex(idx)
		self.swipe_hint.setVisible(self.current_mode == "swipe")
		self.onion_controls.setVisible(self.current_mode == "onion")
		self.bottom_player_bar.setVisible(self.current_mode != "blind")

		if self.current_mode == "blind":
			self.blind_widget.on_enter_mode()
		else:
			track = "2" if self.bp_btn_f2.isChecked() else "1"
			self.audio_controller.set_active_track(track)
			if self.current_mode == "toggle" and hasattr(self, "toggle_canvas"):
				self.toggle_canvas.showing_f2 = track == "2"
				self.toggle_canvas._update_visibility()
			self.update_all_plots(force=True)

	def _switch_to_visual_inspect(self, mode_idx):
		self.mode_group.button(mode_idx).setChecked(True)
		self._on_mode_change(mode_idx)

	def load_file1_dialog(self):
		filename, _ = QFileDialog.getOpenFileName(
			self, "Open File 1", "", "Audio Files (*.wav *.flac *.mp3 *.ogg *.m4a)"
		)
		if filename:
			self.start_loading1(filename)

	def start_loading1(self, filename):
		if filename:
			filename = os.path.abspath(os.path.expanduser(filename))
		self.btn_load1.setEnabled(False)
		self.label1.setText("Decoding with FFmpeg... Please wait.")
		self.thread1 = FastAudioProcessor(filename)
		self.thread1.metadata.connect(self.on_file1_metadata)
		self.thread1.finished.connect(self.on_file1_ready)
		self.thread1.error.connect(lambda path, err: self.handle_error(self.canvas1, self.label1, self.btn_load1, err))
		self.thread1.start()

	def load_file2_dialog(self):
		filename, _ = QFileDialog.getOpenFileName(
			self, "Open File 2", "", "Audio Files (*.wav *.flac *.mp3 *.ogg *.m4a)"
		)
		if filename:
			self.start_loading2(filename)

	def start_loading2(self, filename):
		if filename:
			filename = os.path.abspath(os.path.expanduser(filename))
		self.btn_load2.setEnabled(False)
		self.label2.setText("Decoding with FFmpeg... Please wait.")
		self.thread2 = FastAudioProcessor(filename)
		self.thread2.metadata.connect(self.on_file2_metadata)
		self.thread2.finished.connect(self.on_file2_ready)
		self.thread2.error.connect(lambda path, err: self.handle_error(self.canvas2, self.label2, self.btn_load2, err))
		self.thread2.start()

	def on_file1_metadata(self, meta):
		self.meta1 = meta

	def on_file2_metadata(self, meta):
		self.meta2 = meta

	def on_file1_ready(self, t_env, env, Pxx_db, bins, freqs, psd_mag_db, psd_freqs, file_path):
		self.data1 = (t_env, env, Pxx_db, bins, freqs, psd_mag_db, psd_freqs, file_path)
		self.label1.setText(f"F1: {file_path.split('/')[-1]}")
		self.btn_load1.setEnabled(True)
		self.audio_controller.set_files(self.data1[7], self.data2[7] if self.data2 else None)
		self.blind_widget.set_files(self.data1, self.data2, self.meta1, self.meta2)
		self.update_all_plots(force=True)

	def on_file2_ready(self, t_env, env, Pxx_db, bins, freqs, psd_mag_db, psd_freqs, file_path):
		self.data2 = (t_env, env, Pxx_db, bins, freqs, psd_mag_db, psd_freqs, file_path)
		self.label2.setText(f"F2: {file_path.split('/')[-1]}")
		self.btn_load2.setEnabled(True)
		self.audio_controller.set_files(self.data1[7] if self.data1 else None, self.data2[7])
		self.blind_widget.set_files(self.data1, self.data2, self.meta1, self.meta2)
		self.update_all_plots(force=True)

	# ── Audio Playhead Handlers ────────────────────────────────
	def _on_audio_position(self, pos_ms):
		dur_ms = self.audio_controller.duration()
		if dur_ms > 0:
			self.bp_slider.blockSignals(True)
			self.bp_slider.setValue(int(pos_ms / dur_ms * 1000))
			self.bp_slider.blockSignals(False)
		self.bp_time_label.setText(f"{format_time_ms(pos_ms)} / {format_time_ms(dur_ms)}")

		# Draw playhead cursor across active visual plots if in visual mode
		if self.current_mode != "blind" and (self.data1 or self.data2):
			# Performance throttle: limit playhead canvas redraws to ~30 FPS
			now = time.time()
			if now - getattr(self, "_last_playhead_draw", 0) < 0.033:
				return
			self._last_playhead_draw = now

			t_sec = pos_ms / 1000.0
			for canvas in self.all_canvases:
				if not canvas.isVisible():
					continue
				for ax in canvas.fig.axes:
					if getattr(ax, "tag_cat", None) in ("wave", "spec"):
						found_line = None
						for line in ax.lines:
							if getattr(line, "_is_playhead", False):
								found_line = line
								break
						if found_line:
							found_line.set_xdata([t_sec, t_sec])
						else:
							nl = ax.axvline(t_sec, color="#00ffff", linewidth=1.2, alpha=0.85, zorder=50)
							nl._is_playhead = True
				canvas.draw_idle()

	def _on_audio_state(self, state):
		if state == QMediaPlayer.PlaybackState.PlayingState:
			self.bp_play_btn.setText("⏸ Pause")
			self.bp_play_btn.setStyleSheet("background: #ea580c; color: #fff; font-weight: bold;")
		else:
			self.bp_play_btn.setText("▶ Play")
			self.bp_play_btn.setStyleSheet("background: #2563eb; color: #fff; font-weight: bold;")

	def keyPressEvent(self, event):
		if self.current_mode == "blind":
			self.blind_widget.handle_key(event)
		else:
			key = event.key()
			if key == Qt.Key.Key_Space:
				self.audio_controller.toggle_play_pause()
			elif key == Qt.Key.Key_1:
				self.bp_btn_f1.setChecked(True)
				self.audio_controller.set_active_track("1")
				if self.current_mode == "toggle" and hasattr(self, "toggle_canvas"):
					self.toggle_canvas.showing_f2 = False
					self.toggle_canvas._update_visibility()
			elif key == Qt.Key.Key_2:
				self.bp_btn_f2.setChecked(True)
				self.audio_controller.set_active_track("2")
				if self.current_mode == "toggle" and hasattr(self, "toggle_canvas"):
					self.toggle_canvas.showing_f2 = True
					self.toggle_canvas._update_visibility()
			elif key == Qt.Key.Key_Left:
				self.audio_controller.seek_relative(-5000)
			elif key == Qt.Key.Key_Right:
				self.audio_controller.seek_relative(5000)
		super().keyPressEvent(event)

	# ── Core Update Flow ───────────────────────────────────────
	def calculate_global_limits(self):
		limits = {
			"max_time": 1,
			"max_freq": 22050,
			"min_env": -1.0,
			"max_env": 1.0,
			"min_pxx": -100,
			"max_pxx": 0,
			"min_psd": -100,
			"max_psd": 0,
		}
		datasets = [d for d in (self.data1, self.data2) if d is not None]
		if not datasets:
			return limits

		limits["max_time"] = max(d[0][-1] for d in datasets)
		limits["max_freq"] = max(d[4][-1] for d in datasets)
		limits["min_env"] = min(np.min(d[1]) for d in datasets)
		limits["max_env"] = max(np.max(d[1]) for d in datasets)
		limits["min_pxx"] = min(np.min(d[2]) for d in datasets)
		limits["max_pxx"] = max(np.max(d[2]) for d in datasets)
		limits["min_psd"] = min(np.min(d[5]) for d in datasets)
		limits["max_psd"] = max(np.max(d[5]) for d in datasets)

		env_pad = max(0.02, (limits["max_env"] - limits["min_env"]) * 0.05)
		limits["min_env"] -= env_pad
		limits["max_env"] += env_pad

		psd_pad = max(1.0, (limits["max_psd"] - limits["min_psd"]) * 0.05)
		limits["min_psd"] -= psd_pad
		limits["max_psd"] += psd_pad

		if limits["max_psd"] - limits["min_psd"] < 1.0:
			limits["min_psd"] -= 0.5
			limits["max_psd"] += 0.5

		return limits

	def update_all_plots(self, force=False):
		limits = self.calculate_global_limits()
		mode = self.current_mode

		sig = (id(self.data1), id(self.data2))

		if mode == "2up":
			if self.data1 and (force or getattr(self.canvas1, "_drawn_sig", None) != sig):
				self.draw_single_canvas(self.canvas1, self.data1, limits)
				self.canvas1._drawn_sig = sig
			if self.data2 and (force or getattr(self.canvas2, "_drawn_sig", None) != sig):
				self.draw_single_canvas(self.canvas2, self.data2, limits)
				self.canvas2._drawn_sig = sig
		elif mode == "swipe" and self.data1 and self.data2:
			if force or getattr(self.swipe_canvas, "_drawn_sig", None) != sig:
				self.swipe_canvas.draw_swipe(self.data1, self.data2, limits)
				self.swipe_canvas._drawn_sig = sig
		elif mode == "onion" and self.data1 and self.data2:
			if force or getattr(self.onion_canvas, "_drawn_sig", None) != sig:
				self.onion_canvas.draw_onion(
					self.data1,
					self.data2,
					limits,
					self.slider_alpha1.value() / 100.0,
					self.slider_alpha2.value() / 100.0,
				)
				self.onion_canvas._drawn_sig = sig
		elif mode == "overlay" and self.data1 and self.data2:
			if force or getattr(self.overlay_canvas, "_drawn_sig", None) != sig:
				self.overlay_canvas.draw_overlay(self.data1, self.data2, limits)
				self.overlay_canvas._drawn_sig = sig
		elif (
			mode == "toggle"
			and self.data1
			and self.data2
			and (force or getattr(self.toggle_canvas, "_drawn_sig", None) != sig)
		):
			self.toggle_canvas.draw_data(self.data1, self.data2, limits)
			self.toggle_canvas._drawn_sig = sig

	def _refresh_onion(self):
		if self.data1 and self.data2 and hasattr(self.onion_canvas, "im1"):
			self.onion_canvas.update_alphas(self.slider_alpha1.value() / 100.0, self.slider_alpha2.value() / 100.0)

	def draw_single_canvas(self, canvas, data, limits):
		t_env, env, Pxx_db, bins, freqs, psd_mag_db, psd_freqs, file_path = data
		canvas.ax_wave.cla()
		canvas.ax_spec.cla()
		canvas.ax_fft.cla()

		if getattr(canvas, "cbar", None):
			try:
				canvas.cbar.remove()
			except (ValueError, AttributeError, KeyError):
				pass
			canvas.cbar = None

		canvas.ax_wave.plot(t_env, env, color="#1f77b4", linewidth=0.5)
		canvas.ax_wave.set_title("Waveform")
		canvas.ax_wave.set_ylabel("Amplitude")
		canvas.ax_wave.set_xlim([0, limits["max_time"]])
		canvas.ax_wave.set_ylim([limits["min_env"], limits["max_env"]])
		canvas.ax_wave.grid(True, alpha=0.3)

		im = canvas.ax_spec.imshow(
			Pxx_db,
			aspect="auto",
			origin="lower",
			extent=[bins[0], bins[-1], freqs[0], freqs[-1]],
			cmap="magma",
			interpolation="nearest",
			vmin=limits["min_pxx"],
			vmax=limits["max_pxx"],
		)
		canvas.ax_spec.set_facecolor("#222222")
		canvas.ax_spec.set_title("Spectrogram")
		canvas.ax_spec.set_ylabel("Frequency (Hz)")
		canvas.ax_spec.set_xlabel("Time (s)")
		canvas.ax_spec.set_xlim([0, limits["max_time"]])
		canvas.ax_spec.set_ylim([0, limits["max_freq"]])
		canvas.cbar = canvas.fig.colorbar(im, ax=canvas.ax_spec, format="%+2.0f dB")
		canvas.ax_spec.axhline(y=16000, color="r", linestyle="--", alpha=0.5, linewidth=1)
		canvas.ax_spec.axhline(y=20000, color="orange", linestyle="--", alpha=0.5, linewidth=1)

		canvas.ax_fft.plot(psd_freqs, psd_mag_db, color="#2ca02c", linewidth=0.8)
		canvas.ax_fft.set_title("Average Frequency Spectrum (Detailed PSD)")
		canvas.ax_fft.set_ylabel("Power (dB)")
		canvas.ax_fft.set_xlabel("Frequency (Hz)")
		canvas.ax_fft.set_xlim([0, limits["max_freq"]])
		canvas.ax_fft.set_ylim([limits["min_psd"], limits["max_psd"]])
		canvas.ax_fft.grid(True, alpha=0.3)
		canvas.ax_fft.axvline(x=16000, color="r", linestyle="--", alpha=0.5, label="16 kHz")
		canvas.ax_fft.axvline(x=20000, color="orange", linestyle="--", alpha=0.5, label="20 kHz")
		canvas.ax_fft.legend(loc="lower left", fontsize="small")

		canvas.fig.suptitle(f"File: {file_path.split('/')[-1]}", fontsize=11, fontweight="bold")
		canvas.fig.tight_layout(pad=3.0, rect=[0, 0, 1, 0.96])
		canvas.draw()

	def handle_error(self, canvas, label, button, error_msg):
		label.setText("Error loading file")
		button.setEnabled(True)
		canvas.ax_wave.cla()
		canvas.ax_spec.cla()
		canvas.ax_fft.cla()
		canvas.ax_wave.text(0.5, 0.5, error_msg, ha="center", va="center", color="red", wrap=True)
		canvas.draw()


if __name__ == "__main__":
	parser = argparse.ArgumentParser()
	parser.add_argument("files", nargs="*", help="Up to 2 audio files to load")
	args = parser.parse_args()
	files = [os.path.abspath(os.path.expanduser(f)) for f in args.files]
	app = QApplication(sys.argv)
	window = MainWindow(
		files[0] if len(files) > 0 else None,
		files[1] if len(files) > 1 else None,
	)
	window.show()
	sys.exit(app.exec())
