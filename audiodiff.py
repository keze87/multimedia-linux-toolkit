#!/usr/bin/env python3
"""
audiodiff.py — Comparador Acústico de Audio y Detector de Duplicados del Carpincho.

Compara colecciones de audio entre dos carpetas utilizando una estrategia de dos fases:
  1. Filtrado rápido de duración mediante ffprobe (tolerancia +/- 1.5s).
  2. Huella acústica binarizada de tiempo-frecuencia (algoritmo Haitsma-Kalker / Philips)
     y distancia Hamming bit a bit (o fpcalc/Chromaprint si está disponible).
     Resistente a falsos positivos sin necesidad de numpy, scipy ni librosa.

Uso:
  $ python3 audiodiff.py <carpeta_a> <carpeta_b>
  $ python3 audiodiff.py <carpeta_a> <carpeta_b> --tolerance 2.0 --threshold 0.75 --json
  $ python3 audiodiff.py <carpeta_a> <carpeta_b> --delete-source

Ejemplo:
  $ python3 audiodiff.py ~/Music/Original ~/Music/Descargas
"""

from __future__ import annotations

import argparse
import cmath
import contextlib
import json
import logging
import math
import os
import shutil
import struct
import subprocess
import sys
from collections.abc import Callable, Generator, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

logger = logging.getLogger("audiodiff")

SUPPORTED_EXTENSIONS = (
	".mp3",
	".flac",
	".m4a",
	".ogg",
	".wav",
	".aac",
	".wma",
	".bak",
)

fingerprint_cache: dict[str, list[int]] = {}
HAS_FPCALC = shutil.which("fpcalc") is not None


@dataclass
class AudioMatch:
	path_a: str
	path_b: str
	similarity: float


@dataclass
class DiffResult:
	folder_a: str
	folder_b: str
	matches: list[AudioMatch]
	only_in_a: list[str]
	only_in_b: list[str]

	def to_dict(self) -> dict:
		return asdict(self)


def print_progress_bar(
	current: int,
	total: int,
	prefix: str = "Progreso",
	suffix: str = "",
	bar_length: int = 28,
) -> None:
	"""Render a sleek, responsive Unicode progress bar in the terminal."""
	if total <= 0:
		return

	ratio = min(1.0, max(0.0, current / total))
	filled = round(bar_length * ratio)
	bar = "█" * filled + "░" * (bar_length - filled)
	percent = ratio * 100

	# Adapt width to terminal columns to prevent wrapping glitches
	term_width = shutil.get_terminal_size((100, 20)).columns
	clean_suffix = suffix.replace("\n", " ").strip()
	line = f"\r  {prefix} │{bar}│ {percent:5.1f}% ({current}/{total}) {clean_suffix}"

	if len(line) > term_width - 1:
		line = line[: term_width - 4] + "..."

	# Pad with spaces to overwrite previous longer lines cleanly
	padded_line = line.ljust(term_width - 1)
	sys.stdout.write(padded_line)
	if current >= total:
		sys.stdout.write("\n")
	sys.stdout.flush()


def check_dependencies() -> bool:
	"""Ensure ffmpeg and ffprobe are available in system PATH."""
	for tool in ("ffmpeg", "ffprobe"):
		if not shutil.which(tool):
			sys.stderr.write(f"Error: Required tool '{tool}' is not installed or not found in system PATH.\n")
			return False
	return True


def bit_hamming_similarity(fp1: list[int], fp2: list[int]) -> float:
	"""Calculate similarity (1.0 - Bit Error Rate) between two 32-bit sub-fingerprint sequences.

	Unrelated tracks yield ~0.50 similarity, while identical/re-encoded tracks yield >0.75-1.00.
	"""
	if not fp1 or not fp2:
		return 0.0

	max_sim = 0.0
	len1, len2 = len(fp1), len(fp2)

	# Try small frame alignments (-5 to +5 frames) to account for offset shifts
	for offset in range(-5, 6):
		diff_bits = 0
		total_bits = 0

		start1 = max(0, -offset)
		start2 = max(0, offset)
		count = min(len1 - start1, len2 - start2)

		if count <= 0:
			continue

		for i in range(count):
			diff_bits += (fp1[start1 + i] ^ fp2[start2 + i]).bit_count()
			total_bits += 32

		if total_bits > 0:
			sim = 1.0 - (diff_bits / total_bits)
			max_sim = max(max_sim, sim)

	return max_sim


def get_audio_files(directory: str | Path) -> Generator[str, None, None]:
	"""Recursively find supported audio files, traversing symlinks."""
	for root, _, files in os.walk(directory, followlinks=True):
		for file in files:
			if file.lower().endswith(SUPPORTED_EXTENSIONS):
				yield os.path.join(root, file)


def get_audio_duration(filepath: str | Path) -> float | None:
	"""Pass 1 helper: Get audio duration in seconds using ffprobe JSON inspection."""
	cmd = [
		"ffprobe",
		"-v",
		"error",
		"-print_format",
		"json",
		"-show_entries",
		"format=duration:stream=duration",
		str(filepath),
	]
	try:
		result = subprocess.run(cmd, capture_output=True, text=True, check=True)
		data = json.loads(result.stdout)

		format_dur = data.get("format", {}).get("duration")
		if format_dur and format_dur != "N/A":
			return float(format_dur)

		for stream in data.get("streams", []):
			stream_dur = stream.get("duration")
			if stream_dur and stream_dur != "N/A":
				return float(stream_dur)

	except (subprocess.SubprocessError, ValueError, json.JSONDecodeError) as exc:
		logger.debug("Failed to read duration from %s via ffprobe: %s", filepath, exc)

	return None


def parse_directory_durations(
	directory: str | Path,
	show_progress: bool = False,
	label: str = "Escaneando",
) -> dict[str, float]:
	"""Pass 1: Get durations rapidly using ffprobe without full decoding."""
	files = list(get_audio_files(directory))
	durations: dict[str, float] = {}
	total = len(files)

	for idx, filepath in enumerate(files, 1):
		if show_progress:
			print_progress_bar(idx, total, prefix=label, suffix=os.path.basename(filepath))
		duration = get_audio_duration(filepath)
		if duration is not None:
			durations[filepath] = duration

	if total > 0 and len(durations) == 0:
		sys.stderr.write(
			f"Warning: Found {total} audio files in '{directory}', but ffprobe could not read duration from any of them.\n"
		)
	return durations


def _fft_pow2(x: list[complex]) -> list[complex]:
	"""Cooley-Tukey Radix-2 FFT in pure Python."""
	n = len(x)
	if n <= 1:
		return x
	even = _fft_pow2(x[0::2])
	odd = _fft_pow2(x[1::2])
	factor = [cmath.exp(-2j * cmath.pi * k / n) for k in range(n // 2)]
	return [even[k] + factor[k] * odd[k] for k in range(n // 2)] + [even[k] - factor[k] * odd[k] for k in range(n // 2)]


def load_audio_samples(
	filepath: str | Path,
	offset: float = 0.0,
	duration: float = 12.0,
	sr: int = 11025,
) -> list[float]:
	"""Decode an audio segment into normalized float samples using ffmpeg."""
	cmd = [
		"ffmpeg",
		"-ss",
		str(offset),
		"-i",
		str(filepath),
		"-t",
		str(duration),
		"-f",
		"s16le",
		"-ac",
		"1",
		"-ar",
		str(sr),
		"-v",
		"error",
		"-",
	]
	try:
		result = subprocess.run(cmd, capture_output=True, check=True)
		raw = result.stdout
		num_samples = len(raw) // 2
		if num_samples == 0:
			return []
		return [s / 32768.0 for (s,) in struct.iter_unpack("<h", raw)]
	except subprocess.SubprocessError as exc:
		logger.debug("Failed decoding audio from %s: %s", filepath, exc)
		return []


def get_chromaprint_fp(filepath: str | Path) -> list[int] | None:
	"""Extract Chromaprint raw fingerprint using fpcalc binary if installed."""
	if not HAS_FPCALC:
		return None
	cmd = ["fpcalc", "-raw", "-json", str(filepath)]
	try:
		res = subprocess.run(cmd, capture_output=True, text=True, check=True)
		data = json.loads(res.stdout)
		raw_fp = data.get("fingerprint", [])
		if not raw_fp:
			return None
		return [int(val) & 0xFFFFFFFF for val in raw_fp]
	except Exception as exc:  # noqa: BLE001
		logger.debug("fpcalc failed for %s: %s", filepath, exc)
		return None


def compute_haitsma_kalker_fp(filepath: str | Path, duration: float) -> list[int]:
	"""Pure Python implementation of Haitsma-Kalker (Philips) sub-fingerprints.

	Generates 32-bit sub-fingerprints per time frame by comparing spectral energy shifts
	across 33 logarithmic frequency bands (300 Hz - 3500 Hz).
	"""
	offset = max(0.0, (duration / 2.0) - 6.0)
	samples = load_audio_samples(filepath, offset=offset, duration=12.0, sr=11025)

	n_fft = 1024
	hop_size = 368  # ~33ms per sub-fingerprint frame
	if len(samples) < n_fft + hop_size:
		return []

	f_min, f_max = 300.0, 3500.0
	sr = 11025
	band_edges_hz = [f_min * ((f_max / f_min) ** (i / 33.0)) for i in range(34)]
	band_bins = [max(1, min(n_fft // 2 - 1, round(f * n_fft / sr))) for f in band_edges_hz]

	window = [0.5 * (1.0 - math.cos(2.0 * math.pi * j / (n_fft - 1))) for j in range(n_fft)]

	energies: list[list[float]] = []
	num_frames = (len(samples) - n_fft) // hop_size

	for idx in range(num_frames):
		start = idx * hop_size
		frame = samples[start : start + n_fft]

		windowed = [complex(f * w, 0.0) for f, w in zip(frame, window)]
		spectrum = _fft_pow2(windowed)
		mags = [abs(spectrum[k]) for k in range(n_fft // 2)]

		frame_energy: list[float] = []
		for b in range(33):
			b_low, b_high = band_bins[b], band_bins[b + 1]
			if b_high <= b_low:
				b_high = b_low + 1
			e = sum(mags[k] for k in range(b_low, b_high))
			frame_energy.append(e)
		energies.append(frame_energy)

	if len(energies) < 2:
		return []

	sub_fingerprints: list[int] = []
	for t in range(1, len(energies)):
		sub_fp = 0
		for m in range(32):
			h = (energies[t][m] - energies[t][m + 1]) - (energies[t - 1][m] - energies[t - 1][m + 1])
			if h > 0:
				sub_fp |= 1 << m
		sub_fingerprints.append(sub_fp)

	return sub_fingerprints


def get_audio_fingerprint(
	filepath: str | Path,
	duration: float,
	cache: dict[str, list[int]] | None = None,
) -> list[int]:
	"""Pass 2: Extract a 32-bit sub-fingerprint sequence (via fpcalc or Haitsma-Kalker)."""
	active_cache = fingerprint_cache if cache is None else cache
	str_path = str(filepath)
	if str_path in active_cache:
		return active_cache[str_path]

	fp_chroma = get_chromaprint_fp(str_path)
	if fp_chroma is not None and len(fp_chroma) > 0:
		active_cache[str_path] = fp_chroma
		return fp_chroma

	fp_hk = compute_haitsma_kalker_fp(str_path, duration)
	active_cache[str_path] = fp_hk
	return fp_hk


def _verify_copy_integrity(src: str | Path, dst: str | Path) -> bool:
	"""Verify that destination exists and has the exact same byte size as source."""
	try:
		return os.path.isfile(dst) and os.path.getsize(src) == os.path.getsize(dst)
	except OSError:
		return False


def _is_same_file(path_1: str | Path, path_2: str | Path) -> bool:
	"""Check whether two paths refer to the same underlying file (resolving symlinks/hardlinks)."""
	try:
		return os.path.samefile(path_1, path_2)
	except OSError:
		return os.path.abspath(path_1) == os.path.abspath(path_2)


def sync_missing_a_to_b(
	only_in_a: list[str],
	folder_a: str | Path,
	folder_b: str | Path,
	delete_source: bool = False,
	show_progress: bool = True,
) -> None:
	"""Copy files present in A but missing in B to folder B, optionally deleting source in A upon success."""
	action_label = "Moviendo" if delete_source else "Copiando"
	print(f"\n📂 {action_label} {len(only_in_a)} archivos faltantes desde '{folder_a}' hacia '{folder_b}'...")
	copied = 0
	deleted = 0
	errors: list[str] = []
	total = len(only_in_a)

	for idx, path_a in enumerate(only_in_a, 1):
		rel_path = os.path.relpath(path_a, folder_a)
		if show_progress:
			print_progress_bar(idx, total, prefix=f"📦 {action_label}", suffix=rel_path)

		try:
			dest_path = os.path.join(folder_b, rel_path)
			os.makedirs(os.path.dirname(dest_path), exist_ok=True)
			shutil.copy2(path_a, dest_path)

			if _verify_copy_integrity(path_a, dest_path):
				copied += 1
				if delete_source:
					os.remove(path_a)
					deleted += 1
			else:
				errors.append(f"❌ Verificación de integridad fallida para {rel_path} (no se borró origen)")
		except Exception as exc:  # noqa: BLE001
			errors.append(f"❌ Error al procesar {path_a}: {exc}")

	for err in errors:
		print(f"  {err}")

	if delete_source:
		print(f"✨ Proceso completado: {copied}/{total} copiados y {deleted} eliminados de origen.\n")
	else:
		print(f"✨ Proceso completado: {copied}/{total} archivos copiados.\n")


def update_matched_in_b(
	matches: list[AudioMatch],
	folder_a: str | Path,
	folder_b: str | Path,
	delete_source: bool = False,
	show_progress: bool = True,
) -> None:
	"""Update matched files in B using files from A, optionally deleting source in A upon success."""
	print(
		f"\n🔄 Actualizando {len(matches)} archivos duplicados en '{folder_b}' usando las versiones de '{folder_a}'..."
	)
	updated = 0
	deleted = 0
	skipped = 0
	errors: list[str] = []
	total = len(matches)

	for idx, m in enumerate(matches, 1):
		path_a = m.path_a
		path_b = m.path_b
		filename_a = os.path.basename(path_a)

		if show_progress:
			print_progress_bar(idx, total, prefix="🔄 Actualizando", suffix=filename_a)

		temp_dest: str | None = None
		try:
			if path_b.lower().endswith(".bak"):
				skipped += 1
				continue

			dest_dir = os.path.dirname(path_b)
			dest_path = os.path.join(dest_dir, filename_a)
			os.makedirs(dest_dir, exist_ok=True)

			# Copy to temporary file first so we never lose data in B if copy fails
			temp_dest = f"{dest_path}.tmp_audiodiff"
			shutil.copy2(path_a, temp_dest)

			if not _verify_copy_integrity(path_a, temp_dest):
				errors.append(f"❌ Falló verificación al copiar {filename_a}; archivo original intacto.")
				continue

			# Remove old file in B (handles extension changes) and promote temp file
			if os.path.exists(path_b) and not _is_same_file(path_b, dest_path):
				os.remove(path_b)
			os.replace(temp_dest, dest_path)

			updated += 1
			if delete_source and not _is_same_file(path_a, dest_path):
				os.remove(path_a)
				deleted += 1

		except Exception as exc:  # noqa: BLE001
			errors.append(f"❌ Error al actualizar {m.path_b}: {exc}")
		finally:
			if temp_dest and os.path.exists(temp_dest):
				with contextlib.suppress(OSError):
					os.remove(temp_dest)

	for err in errors:
		print(f"  {err}")

	extra_del = f", {deleted} eliminados de origen" if delete_source else ""
	print(f"✨ Proceso completado: {updated} actualizados{extra_del}, {skipped} omitidos por .bak ({total} total).\n")


def compare_directories(
	folder_a: str | Path,
	folder_b: str | Path,
	duration_tolerance: float = 1.5,
	similarity_threshold: float = 0.75,
	cache: dict[str, list[int]] | None = None,
	progress_cb: Callable[[int, int, str], None] | None = None,
	show_scan_progress: bool = False,
) -> DiffResult:
	"""Compare audio files in two directories using duration pre-filtering and bit-wise Hamming distance matching."""
	tracks_a = parse_directory_durations(folder_a, show_progress=show_scan_progress, label="🐾 Carpeta A")
	tracks_b = parse_directory_durations(folder_b, show_progress=show_scan_progress, label="🐾 Carpeta B")

	matched_in_b: set[str] = set()
	matches: list[AudioMatch] = []
	only_in_a: list[str] = []

	total_a = len(tracks_a)
	for i, (a_path, a_dur) in enumerate(tracks_a.items(), 1):
		if progress_cb:
			progress_cb(i, total_a, a_path)

		match_found = False

		# 1. Filter Folder B for files with similar duration (+/- duration_tolerance)
		potential_matches = [
			b_path
			for b_path, b_dur in tracks_b.items()
			if abs(a_dur - b_dur) <= duration_tolerance and b_path not in matched_in_b
		]

		if potential_matches:
			try:
				fp_a = get_audio_fingerprint(a_path, a_dur, cache=cache)
				for b_path in potential_matches:
					try:
						fp_b = get_audio_fingerprint(b_path, tracks_b[b_path], cache=cache)
						similarity = bit_hamming_similarity(fp_a, fp_b)

						if similarity >= similarity_threshold:
							matched_in_b.add(b_path)
							matches.append(
								AudioMatch(
									path_a=a_path,
									path_b=b_path,
									similarity=similarity,
								)
							)
							match_found = True
							break
					except Exception as exc:  # noqa: BLE001
						logger.debug("Failed computing fingerprint for %s: %s", b_path, exc)
			except Exception as exc:  # noqa: BLE001
				logger.debug("Failed computing fingerprint for %s: %s", a_path, exc)

		if not match_found:
			only_in_a.append(a_path)

	only_in_b = [b for b in tracks_b if b not in matched_in_b]

	return DiffResult(
		folder_a=str(folder_a),
		folder_b=str(folder_b),
		matches=matches,
		only_in_a=only_in_a,
		only_in_b=only_in_b,
	)


def _ask_yes_no(prompt: str) -> bool:
	"""Helper to prompt user for a yes/no confirmation."""
	try:
		ans = input(prompt).strip().lower()
	except (EOFError, KeyboardInterrupt):
		return False
	return ans in ("s", "si", "sí", "y", "yes")


def main(argv: Sequence[str] | None = None) -> int:
	parser = argparse.ArgumentParser(
		description="🦫 Comparador Acústico del Carpincho — Detecta duplicados mediante huella acústica binarizada y duración."
	)
	parser.add_argument("folder_a", help="Path to first folder")
	parser.add_argument("folder_b", help="Path to second folder")
	parser.add_argument(
		"--tolerance",
		type=float,
		default=1.5,
		help="Duration tolerance in seconds for candidates filtering (default: 1.5s)",
	)
	parser.add_argument(
		"--threshold",
		type=float,
		default=0.75,
		help="Bit Hamming similarity threshold (default: 0.75; 0.50 = random noise, >0.70 = duplicate match)",
	)
	parser.add_argument(
		"-d",
		"--delete-source",
		action="store_true",
		help="Delete source file in folder_a after verifying successful copy to folder_b",
	)
	parser.add_argument(
		"--json",
		action="store_true",
		dest="json_output",
		help="Output results in JSON format",
	)
	parser.add_argument(
		"-q",
		"--quiet",
		action="store_true",
		help="Suppress progress display",
	)
	args = parser.parse_args(argv)

	if not check_dependencies():
		return 1

	if not os.path.isdir(args.folder_a):
		sys.stderr.write(f"Error: Folder '{args.folder_a}' does not exist or is not a directory.\n")
		return 1
	if not os.path.isdir(args.folder_b):
		sys.stderr.write(f"Error: Folder '{args.folder_b}' does not exist or is not a directory.\n")
		return 1

	show_ui = not args.quiet and not args.json_output

	def progress(current: int, total: int, current_path: str) -> None:
		if show_ui:
			print_progress_bar(
				current,
				total,
				prefix="🧉 Huellas  ",
				suffix=os.path.basename(current_path),
			)

	if show_ui:
		print("🦫 Comparador Acústico del Carpincho 🧉\n")

	result = compare_directories(
		folder_a=args.folder_a,
		folder_b=args.folder_b,
		duration_tolerance=args.tolerance,
		similarity_threshold=args.threshold,
		progress_cb=progress,
		show_scan_progress=show_ui,
	)

	if args.json_output:
		print(json.dumps(result.to_dict(), indent=2))
		return 0

	if result.matches:
		print("\n" + "=" * 60)
		print(f"Matched Songs: {len(result.matches)}")
		print("=" * 60)
		for m in result.matches:
			print(f"{os.path.basename(m.path_a)} <-> {os.path.basename(m.path_b)} (sim: {m.similarity:.3f})")

	print("\n" + "=" * 60)
	print(f"Songs ONLY in '{args.folder_a}': {len(result.only_in_a)}")
	print("=" * 60)
	for track in result.only_in_a:
		print(track)

	print("\n" + "=" * 60)
	print(f"Songs ONLY in '{args.folder_b}': {len(result.only_in_b)}")
	print("=" * 60)
	for track in result.only_in_b:
		print(track)

	# Preguntas interactivas al finalizar el escaneo (solo en modo interactivo con TTY)
	is_interactive = not args.quiet and sys.stdin.isatty()
	if is_interactive and result.only_in_a:
		print()
		if _ask_yes_no(
			f"¿Deseas copiar los {len(result.only_in_a)} archivos faltantes de '{args.folder_a}' hacia '{args.folder_b}'? [s/N]: "
		):
			delete_src = args.delete_source or _ask_yes_no(
				f"🗑️  ¿Deseas BORRAR cada archivo de '{args.folder_a}' una vez que se copie exitosamente? [s/N]: "
			)
			sync_missing_a_to_b(
				result.only_in_a,
				args.folder_a,
				args.folder_b,
				delete_source=delete_src,
				show_progress=not args.quiet,
			)

	if is_interactive and result.matches:
		print()
		if _ask_yes_no(
			f"¿Deseas actualizar los {len(result.matches)} archivos duplicados en '{args.folder_b}' usando las versiones de '{args.folder_a}'? (elimina la versión vieja en B para actualizar metadatos/extensión) [s/N]: "
		):
			delete_src = args.delete_source or _ask_yes_no(
				f"🗑️  ¿Deseas BORRAR también el archivo original en '{args.folder_a}' tras actualizarlo exitosamente en B? [s/N]: "
			)
			update_matched_in_b(
				result.matches,
				args.folder_a,
				args.folder_b,
				delete_source=delete_src,
				show_progress=not args.quiet,
			)

	return 0


if __name__ == "__main__":
	sys.exit(main())
