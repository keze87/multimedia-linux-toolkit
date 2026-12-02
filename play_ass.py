#!/usr/bin/env python3
"""
play_ass.py — Reproductor Aleatorio de Medios con Subtítulos ASS Carpincho.

Escanea de forma recursiva un directorio en busca de archivos multimedia que posean
un archivo de subtítulos `.ass` con el mismo nombre, genera una lista de reproducción
temporal (.m3u) y la lanza inmediatamente en MPV.

Uso:
  $ python3 play_ass.py                      # Escanea el directorio actual
  $ python3 play_ass.py /ruta/a/videos       # Escanea un directorio específico
  $ python3 play_ass.py --dry-run            # Lista los archivos encontrados sin abrir MPV
  $ python3 play_ass.py --no-shuffle         # Mantiene el orden alfabético
  $ python3 play_ass.py --loop               # Habilita repetición de lista en MPV
"""

from __future__ import annotations

import argparse
import random
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

# Media extensions recognized as playable video/audio
MEDIA_EXTENSIONS = {
	".mkv",
	".mp4",
	".webm",
	".flv",
	".avi",
	".m4a",
	".flac",
	".mp3",
	".ogg",
	".opus",
	".wav",
}


def scan_media_ass_pairs(
	folder_path: str | Path,
	extensions: set[str] | None = None,
) -> list[Path]:
	"""Recursively scan folder_path for media files that have a matching .ass subtitle."""
	valid_exts = MEDIA_EXTENSIONS if extensions is None else {e.lower() for e in extensions}
	target_dir = Path(folder_path)

	if not target_dir.exists() or not target_dir.is_dir():
		return []

	matched_files: list[Path] = []
	for file_path in target_dir.rglob("*"):
		if file_path.is_file() and file_path.suffix.lower() in valid_exts:
			ass_path = file_path.with_suffix(".ass")
			if ass_path.is_file():
				matched_files.append(file_path.resolve())

	return sorted(matched_files)


def create_playlist_m3u(
	entries: Sequence[str | Path],
	output_path: str | Path | None = None,
	shuffle: bool = True,
) -> Path:
	"""Generate an .m3u playlist from the given entries, optionally shuffled."""
	items = [str(Path(e).resolve()) for e in entries]
	if shuffle:
		random.shuffle(items)

	if output_path is not None:
		playlist_file = Path(output_path).resolve()
		playlist_file.write_text("\n".join(items) + "\n", encoding="utf-8")
		return playlist_file

	with tempfile.NamedTemporaryFile(mode="w", suffix=".m3u", encoding="utf-8", delete=False) as tmp_playlist:
		for entry in items:
			tmp_playlist.write(entry + "\n")
		return Path(tmp_playlist.name)


def build_mpv_command(
	playlist_path: str | Path,
	loop: bool = False,
	fullscreen: bool = False,
	extra_args: Sequence[str] | None = None,
) -> list[str]:
	"""Construct command arguments to launch MPV with the playlist."""
	cmd = ["mpv", str(playlist_path)]
	if loop:
		cmd.append("--loop-playlist=inf")
	if fullscreen:
		cmd.append("--fs")
	if extra_args:
		cmd.extend(extra_args)
	return cmd


def launch_mpv(
	mpv_command: Sequence[str],
	detach: bool = True,
) -> subprocess.Popen:
	"""Launch MPV as a detached process or foreground process."""
	kwargs: dict = {}
	if detach:
		if sys.platform == "win32":
			kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
				subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
			)
		else:
			kwargs["start_new_session"] = True

	return subprocess.Popen(
		list(mpv_command),
		stdout=subprocess.DEVNULL if detach else None,
		stderr=subprocess.DEVNULL if detach else None,
		**kwargs,
	)


def main(argv: Sequence[str] | None = None) -> int:
	parser = argparse.ArgumentParser(
		description=(
			"🦫 Reproductor Aleatorio de Medios con Subtítulos ASS Carpincho — "
			"Escanea y reproduce videos con subtítulos .ass en MPV."
		)
	)
	parser.add_argument(
		"directory",
		nargs="?",
		default=".",
		help="Path to folder to scan (default: current directory)",
	)
	parser.add_argument(
		"--no-shuffle",
		action="store_true",
		help="Play files in sorted alphabetical order instead of shuffled",
	)
	parser.add_argument(
		"--loop",
		action="store_true",
		help="Enable infinite loop for the playlist in MPV",
	)
	parser.add_argument(
		"--fs",
		"--fullscreen",
		action="store_true",
		dest="fullscreen",
		help="Start MPV in fullscreen mode",
	)
	parser.add_argument(
		"--output",
		"-o",
		type=str,
		default=None,
		help="Save the generated .m3u playlist to a specific file instead of a temp file",
	)
	parser.add_argument(
		"--dry-run",
		action="store_true",
		help="List matched media files without launching MPV",
	)

	args = parser.parse_args(argv)
	folder_path = Path(args.directory).resolve()

	if not folder_path.exists():
		sys.stderr.write(f"Error: The folder '{folder_path}' does not exist.\n")
		return 1

	print("🦫 Reproductor de Anime & Subtítulos del Carpincho 🧉")
	print(f"🐾 Olfateando en la laguna: {folder_path} ...")
	matched_entries = scan_media_ass_pairs(folder_path)

	if not matched_entries:
		print("No media files with matching .ass subtitles found.")
		return 1

	print(f"Found {len(matched_entries)} media files with matching .ass subtitles.")

	if args.dry_run:
		for entry in matched_entries:
			print(f"  - {entry}")
		return 0

	try:
		playlist_path = create_playlist_m3u(
			matched_entries,
			output_path=args.output,
			shuffle=not args.no_shuffle,
		)
	except OSError as e:
		sys.stderr.write(f"Error creating playlist: {e}\n")
		return 1

	print(f"Queueing {len(matched_entries)} matched files.")
	print(f"Playlist created at: {playlist_path}")
	print("Detaching process. Enjoy your show!")

	mpv_cmd = build_mpv_command(
		playlist_path=playlist_path,
		loop=args.loop,
		fullscreen=args.fullscreen,
	)

	try:
		launch_mpv(mpv_cmd, detach=True)
	except (OSError, subprocess.SubprocessError) as e:
		sys.stderr.write(f"Failed to launch mpv: {e}\n")
		return 1

	return 0


if __name__ == "__main__":
	sys.exit(main())
