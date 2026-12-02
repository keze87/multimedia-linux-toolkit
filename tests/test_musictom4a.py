#!/usr/bin/env python3
import os
import sys
import time
import zlib
from pathlib import Path
from unittest.mock import patch

# Ensure parent directory is in sys.path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from musictom4a import (
	EXTS_AUDIO_SOPORTADAS,
	calcular_crc32,
	extraer_letras_de_ass,
	filtrar_archivo,
	parsear_extensiones,
	procesar_archivo_sinc,
	recolectar_archivos,
	sanitizar_nombre,
	verificar_dependencias,
)


def test_sanitizar_nombre_basico():
	assert sanitizar_nombre("") == "Desconocido"
	assert sanitizar_nombre(None) == "Desconocido"
	assert sanitizar_nombre("   ") == "Desconocido"
	assert sanitizar_nombre("Queen - Bohemian Rhapsody") == "Queen - Bohemian Rhapsody"


def test_sanitizar_nombre_caracteres_prohibidos():
	# Should replace forbidden chars like : / \ * ? < > |
	nombre_feo = 'AC/DC: Back "In" Black? *<Remaster>|\\2020'
	sanitizado = sanitizar_nombre(nombre_feo)
	for c in '/\\:*?"<>|':
		assert c not in sanitizado


def test_calcular_crc32(tmp_path):
	test_file = tmp_path / "sample.bin"
	content = b"Carpincho Audio 12345"
	test_file.write_bytes(content)

	expected_crc = f"{zlib.crc32(content) & 0xFFFFFFFF:08x}"
	actual_crc = calcular_crc32(str(test_file))
	assert actual_crc == expected_crc


def test_calcular_crc32_archivo_inexistente(tmp_path):
	non_existent = tmp_path / "fantasma.mp3"
	assert calcular_crc32(str(non_existent)) == "00000000"


def test_verificar_dependencias():
	with patch("shutil.which") as mock_which:
		# All found
		mock_which.return_value = "/usr/bin/tool"
		assert verificar_dependencias() == []

		# Some missing
		def fake_which(cmd):
			if cmd == "fpcalc":
				return None
			return f"/usr/bin/{cmd}"

		mock_which.side_effect = fake_which
		assert verificar_dependencias() == ["fpcalc"]


def test_procesar_archivo_letras_lrc_y_ass(tmp_path):
	# Create dummy audio file, lrc, and ass
	audio_file = tmp_path / "cancion.wav"
	audio_file.write_bytes(b"RIFF" + b"\x00" * 200)

	lrc_file = tmp_path / "cancion.lrc"
	lrc_file.write_text("[00:01.00]Letra de prueba en LRC", encoding="utf-8")

	ass_file = tmp_path / "cancion.ass"
	ass_file.write_text("[Events]\nDialogue: 0,0:00:01.00,0:00:05.00,Default,,0,0,0,,Letra en ASS", encoding="utf-8")

	out_dir = tmp_path / "salida"
	out_dir.mkdir()

	with (
		patch("musictom4a.obtener_metadatos") as mock_meta,
		patch("subprocess.run") as mock_ffmpeg,
	):
		mock_meta.return_value = ("Queen", "Bohemian Rhapsody", "A Night at the Opera", "5:55", False, [])
		mock_ffmpeg.return_value.returncode = 0

		estado, msg = procesar_archivo_sinc(
			ruta_archivo=str(audio_file),
			dir_salida=str(out_dir),
			tasa_bits=192,
			m4a_passthrough=False,
			formato_salida="m4a",
			resolucion_arte="Original",
			prefijo_random=False,
		)

		assert estado == "success"
		assert "lrc+ass" in msg

		# Both files should be copied to out_dir
		lrc_copies = list(out_dir.glob("*.lrc"))
		ass_copies = list(out_dir.glob("*.ass"))
		assert len(lrc_copies) == 1
		assert len(ass_copies) == 1
		assert lrc_copies[0].read_text(encoding="utf-8") == "[00:01.00]Letra de prueba en LRC"
		assert "Letra en ASS" in ass_copies[0].read_text(encoding="utf-8")

		# Check that ffmpeg command received the lyrics metadata
		called_cmd = mock_ffmpeg.call_args[0][0]
		assert "-metadata" in called_cmd
		# Check if any lyrics argument contains the lrc lyrics
		assert any("lyrics=[00:01.00]" in arg for arg in called_cmd)


def test_extraer_letras_de_ass():
	ass_script = """[Script Info]
Title: Sample
ScriptType: v4.00+

[V4+ Styles]
Format: Name, Fontname, Fontsize
Style: Default,Arial,20

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Comment: 0,0:00:00.00,0:00:05.00,Default,,0,0,0,,Ignored Comment Line
Dialogue: 0,0:00:01.00,0:00:05.00,Default,,0,0,0,,{\\k10}Is this the {\\k20}real life?\\N{\\k30}Is this just fantasy?
Dialogue: 0,0:00:06.00,0:00:10.00,Default,,0,0,0,,{\\fad(200,200)}Caught in a landslide\\hno escape
"""
	cleaned = extraer_letras_de_ass(ass_script)
	assert "[Script Info]" not in cleaned
	assert "[V4+ Styles]" not in cleaned
	assert "Comment:" not in cleaned
	assert "Dialogue:" not in cleaned
	assert "{\\k10}" not in cleaned
	assert "{\\fad" not in cleaned
	assert "\\N" not in cleaned
	assert "\\h" not in cleaned

	lines = cleaned.splitlines()
	assert lines[0] == "Is this the real life?"
	assert lines[1] == "Is this just fantasy?"
	assert lines[2] == "Caught in a landslide no escape"


def test_procesar_archivo_solo_ass(tmp_path):
	audio_file = tmp_path / "track.wav"
	audio_file.write_bytes(b"RIFF" + b"\x00" * 200)

	ass_file = tmp_path / "track.ass"
	ass_file.write_text(
		"[Script Info]\nTitle: Test\n[Events]\nDialogue: 0,0:00:01.00,0:00:05.00,Default,,0,0,0,,{\\k10}Línea Limpia de Canción",
		encoding="utf-8",
	)

	out_dir = tmp_path / "salida"
	out_dir.mkdir()

	with (
		patch("musictom4a.obtener_metadatos") as mock_meta,
		patch("subprocess.run") as mock_ffmpeg,
	):
		mock_meta.return_value = ("Queen", "Bohemian Rhapsody", "A Night at the Opera", "5:55", False, [])
		mock_ffmpeg.return_value.returncode = 0

		estado, msg = procesar_archivo_sinc(
			ruta_archivo=str(audio_file),
			dir_salida=str(out_dir),
			tasa_bits=192,
			m4a_passthrough=False,
			formato_salida="m4a",
			resolucion_arte="Original",
			prefijo_random=False,
		)

		assert estado == "success"
		assert "(ass)" in msg

		called_cmd = mock_ffmpeg.call_args[0][0]
		assert "-metadata" in called_cmd
		# The lyrics tag must contain the cleaned text and must NOT contain [Script Info] or [Events]
		lyrics_args = [arg for arg in called_cmd if arg.startswith("lyrics=")]
		assert len(lyrics_args) == 1
		assert lyrics_args[0] == "lyrics=Línea Limpia de Canción"
		assert "[Script Info]" not in lyrics_args[0]


def test_trabajador_detener():
	from musictom4a import TrabajadorConversion

	worker = TrabajadorConversion(
		dir_entrada="/tmp/dummy",
		dir_salida="/tmp/out",
		tasa_bits=192,
		trabajadores=4,
		passthrough=True,
		formato="m4a",
		res_arte="Original",
		prefix_rnd=False,
	)
	assert worker._activo is True
	worker.detener()
	assert worker._activo is False


def test_parsear_extensiones():
	assert parsear_extensiones(None) == set(EXTS_AUDIO_SOPORTADAS)
	assert parsear_extensiones("") == set(EXTS_AUDIO_SOPORTADAS)
	assert parsear_extensiones("todos") == set(EXTS_AUDIO_SOPORTADAS)
	assert parsear_extensiones("Todos los formatos (*)") == set(EXTS_AUDIO_SOPORTADAS)
	assert parsear_extensiones("*") == set(EXTS_AUDIO_SOPORTADAS)

	assert parsear_extensiones("flac") == {".flac"}
	assert parsear_extensiones(".FLAC") == {".flac"}
	assert parsear_extensiones("flac, mp3") == {".flac", ".mp3"}
	assert parsear_extensiones(".flac ; .wav , opus") == {".flac", ".wav", ".opus"}
	assert parsear_extensiones(["flac", ".ogg"]) == {".flac", ".ogg"}


def test_filtrar_archivo(tmp_path):
	flac_file = tmp_path / "tema.flac"
	flac_file.write_bytes(b"dummy flac")

	mp3_file = tmp_path / "tema.mp3"
	mp3_file.write_bytes(b"dummy mp3")

	txt_file = tmp_path / "leeme.txt"
	txt_file.write_bytes(b"texto")

	# Filtro por extension
	assert filtrar_archivo(str(flac_file), extensiones_validas={".flac"}) is True
	assert filtrar_archivo(str(mp3_file), extensiones_validas={".flac"}) is False
	assert filtrar_archivo(str(txt_file), extensiones_validas={".flac", ".mp3"}) is False

	# Filtro por fecha de modificacion
	ahora = time.time()
	hace_10_dias = ahora - (10 * 86400)
	hace_90_dias = ahora - (90 * 86400)

	os.utime(str(flac_file), (hace_10_dias, hace_10_dias))
	os.utime(str(mp3_file), (hace_90_dias, hace_90_dias))

	cutoff_60_dias = ahora - (60 * 86400)

	# flac_file tiene 10 dias: es >= cutoff (ultimos 60 dias)
	assert filtrar_archivo(str(flac_file), cutoff_timestamp=cutoff_60_dias) is True
	# mp3_file tiene 90 dias: es < cutoff (mas viejo que 60 dias)
	assert filtrar_archivo(str(mp3_file), cutoff_timestamp=cutoff_60_dias) is False

	# Archivo inexistente
	assert filtrar_archivo(str(tmp_path / "inexistente.flac"), cutoff_timestamp=cutoff_60_dias) is False


def test_recolectar_archivos(tmp_path):
	sub_dir = tmp_path / "subcarpeta"
	sub_dir.mkdir()

	tema1 = tmp_path / "reciente.flac"
	tema1.write_bytes(b"1")
	tema2 = sub_dir / "viejo.flac"
	tema2.write_bytes(b"2")
	tema3 = tmp_path / "reciente.mp3"
	tema3.write_bytes(b"3")
	tema4 = sub_dir / "viejo.mp3"
	tema4.write_bytes(b"4")
	otro = tmp_path / "nota.txt"
	otro.write_bytes(b"5")

	ahora = time.time()
	hace_15_dias = ahora - (15 * 86400)
	hace_100_dias = ahora - (100 * 86400)

	os.utime(str(tema1), (hace_15_dias, hace_15_dias))
	os.utime(str(tema2), (hace_100_dias, hace_100_dias))
	os.utime(str(tema3), (hace_15_dias, hace_15_dias))
	os.utime(str(tema4), (hace_100_dias, hace_100_dias))

	cutoff_60_dias = ahora - (60 * 86400)

	# 1. Sin filtros adicionales (todos los audios)
	todos = recolectar_archivos(str(tmp_path))
	assert set(todos) == {str(tema1), str(tema2), str(tema3), str(tema4)}

	# 2. Solo FLAC
	solo_flac = recolectar_archivos(str(tmp_path), extensiones_validas={".flac"})
	assert set(solo_flac) == {str(tema1), str(tema2)}

	# 3. Solo ultimos 2 meses (60 dias)
	ultimos_2_meses = recolectar_archivos(str(tmp_path), cutoff_timestamp=cutoff_60_dias)
	assert set(ultimos_2_meses) == {str(tema1), str(tema3)}

	# 4. Combinado: Solo FLAC y ultimos 2 meses
	flac_2_meses = recolectar_archivos(str(tmp_path), extensiones_validas={".flac"}, cutoff_timestamp=cutoff_60_dias)
	assert set(flac_2_meses) == {str(tema1)}

	# 5. Cancelacion via callback
	assert recolectar_archivos(str(tmp_path), activo_callback=lambda: False) == []


def test_trabajador_con_filtros(tmp_path):
	from musictom4a import TrabajadorConversion

	flac_reciente = tmp_path / "nuevo.flac"
	flac_reciente.write_bytes(b"RIFF" + bytes(200))

	mp3_viejo = tmp_path / "viejo.mp3"
	mp3_viejo.write_bytes(b"RIFF" + bytes(200))

	ahora = time.time()
	hace_5_dias = ahora - (5 * 86400)
	hace_90_dias = ahora - (90 * 86400)
	os.utime(str(flac_reciente), (hace_5_dias, hace_5_dias))
	os.utime(str(mp3_viejo), (hace_90_dias, hace_90_dias))

	out_dir = tmp_path / "salida"

	worker = TrabajadorConversion(
		dir_entrada=str(tmp_path),
		dir_salida=str(out_dir),
		tasa_bits=192,
		trabajadores=2,
		passthrough=False,
		formato="m4a",
		res_arte="Original",
		prefix_rnd=False,
		filtro_ext="flac",
		dias_modificado=60,
	)

	logs = []
	worker.senal_log.connect(logs.append)

	with (
		patch("musictom4a.obtener_metadatos") as mock_meta,
		patch("subprocess.run") as mock_ffmpeg,
	):
		mock_meta.return_value = ("Artista", "Titulo", "Album", "3:00", False, [])
		mock_ffmpeg.return_value.returncode = 0

		worker.run()

	assert any("Filtros aplicados" in msg for msg in logs)
	assert any("Encontré 1 archivos" in msg for msg in logs)
	assert any("Convertido (m4a)" in msg for msg in logs)


def test_ventana_principal_filtros():
	from PyQt6.QtWidgets import QApplication

	from musictom4a import VentanaPrincipal

	app = QApplication.instance()
	if not app:
		app = QApplication([])

	ventana = VentanaPrincipal()

	# Estado inicial
	assert ventana.combo_filtro_ext.currentData() == "todos"
	assert ventana.input_filtro_ext_custom.isEnabled() is False
	assert ventana.combo_filtro_fecha.currentData() == 0
	assert ventana.spin_filtro_dias.isEnabled() is False

	# Cambiar a personalizado en extension
	idx_custom = ventana.combo_filtro_ext.findData("custom")
	ventana.combo_filtro_ext.setCurrentIndex(idx_custom)
	assert ventana.input_filtro_ext_custom.isEnabled() is True

	# Cambiar a FLAC
	idx_flac = ventana.combo_filtro_ext.findData("flac")
	ventana.combo_filtro_ext.setCurrentIndex(idx_flac)
	assert ventana.input_filtro_ext_custom.isEnabled() is False

	# Cambiar a 60 dias
	idx_60 = ventana.combo_filtro_fecha.findData(60)
	ventana.combo_filtro_fecha.setCurrentIndex(idx_60)
	assert ventana.spin_filtro_dias.isEnabled() is False

	# Cambiar a personalizado en fecha
	idx_custom_fecha = ventana.combo_filtro_fecha.findData(-1)
	ventana.combo_filtro_fecha.setCurrentIndex(idx_custom_fecha)
	assert ventana.spin_filtro_dias.isEnabled() is True


def test_calcular_fingerprint_success_and_fallback():
	import subprocess
	from unittest.mock import MagicMock

	from musictom4a import calcular_fingerprint

	# Success
	mock_res = MagicMock()
	mock_res.stdout = "DURATION=100\nFINGERPRINT=AQADtEqSJEmmRIkS\n"
	with patch("subprocess.run", return_value=mock_res):
		h = calcular_fingerprint("/path/song.mp3")
		assert len(h) == 10

	# Empty fingerprint
	mock_empty = MagicMock()
	mock_empty.stdout = "DURATION=100\n"
	with patch("subprocess.run", return_value=mock_empty):
		assert calcular_fingerprint("/path/song.mp3") == "00000000"

	# SubprocessError
	with patch("subprocess.run", side_effect=subprocess.SubprocessError("fpcalc missing")):
		assert calcular_fingerprint("/path/song.mp3") == "0123456789"


def test_obtener_metadatos_branches():
	import json
	from unittest.mock import MagicMock

	from musictom4a import obtener_metadatos

	mock_res = MagicMock()
	mock_res.stdout = json.dumps(
		{
			"format": {
				"tags": {"artist": "The Beatles", "title": "Help!", "album": "Help!"},
				"duration": "138.5",
			},
			"streams": [
				{"codec_type": "audio"},
				{"codec_type": "video"},
			],
		}
	)
	with patch("subprocess.run", return_value=mock_res):
		artista, titulo, album, dur, tiene_arte, _ = obtener_metadatos("/path/song.mp3")
		assert artista == "The Beatles"
		assert titulo == "Help!"
		assert album == "Help!"
		assert dur == "2:18"
		assert tiene_arte is True

	# Failure returns None
	with patch("subprocess.run", side_effect=OSError("ffprobe missing")):
		assert obtener_metadatos("/path/song.mp3") == (
			"Artista Desconocido",
			"song",
			"",
			None,
			False,
			["artista", "título", "álbum", "carátula"],
		)


def test_procesar_audio_formats_and_artwork(tmp_path):
	import subprocess
	from unittest.mock import MagicMock

	from musictom4a import procesar_archivo_sinc

	f = tmp_path / "song.flac"
	f.touch()
	out_dir = tmp_path / "out"
	out_dir.mkdir()

	with (
		patch("musictom4a.obtener_metadatos", return_value=("Artista", "Titulo", "Album", "3:00", True, [])),
		patch("subprocess.run") as mock_sub,
	):
		mock_sub.return_value = MagicMock(returncode=0)
		# mp3 format with artwork scaling
		st, msg = procesar_archivo_sinc(
			ruta_archivo=str(f),
			dir_salida=str(out_dir),
			tasa_bits=192,
			m4a_passthrough=False,
			formato_salida="mp3",
			resolucion_arte="500x500",
			prefijo_random=False,
		)
		assert st == "success"

		# opus format
		st, msg = procesar_archivo_sinc(
			ruta_archivo=str(f),
			dir_salida=str(out_dir),
			tasa_bits=128,
			m4a_passthrough=False,
			formato_salida="opus",
			resolucion_arte="Original",
			prefijo_random=False,
		)
		assert st == "success"
		assert "opus" in msg

		# CalledProcessError
		mock_sub.side_effect = subprocess.CalledProcessError(1, ["ffmpeg"], stderr=b"Error detail\n")
		st_err, msg_err = procesar_archivo_sinc(
			ruta_archivo=str(f),
			dir_salida=str(out_dir),
			tasa_bits=192,
			m4a_passthrough=False,
			formato_salida="m4a",
			resolucion_arte="Original",
			prefijo_random=False,
		)
		assert st_err == "error"
		assert "FFmpeg derrapó" in msg_err


def test_auto_passthrough_flac_y_m4a(tmp_path):
	from unittest.mock import MagicMock

	out_dir = tmp_path / "out"
	out_dir.mkdir()

	for ext in ("flac", "m4a"):
		f = tmp_path / f"song.{ext}"
		f.write_bytes(b"\x00" * 64)

		with (
			patch("musictom4a.obtener_metadatos", return_value=("Artista", "Titulo", "Album", "3:00", False, [])),
			patch("subprocess.run") as mock_sub,
		):
			mock_sub.return_value = MagicMock(returncode=0)
			st, msg = procesar_archivo_sinc(
				ruta_archivo=str(f),
				dir_salida=str(out_dir),
				tasa_bits=192,
				m4a_passthrough=False,
				formato_salida="auto",
				resolucion_arte="Original",
				prefijo_random=False,
			)
			assert st == "success"
			assert "Pasó derecho" in msg
			assert f".{ext}" in msg
			cmd = mock_sub.call_args[0][0]
			assert "-c:a" in cmd
			assert cmd[cmd.index("-c:a") + 1] == "copy"
			assert cmd[-1].endswith(f".{ext}")


def test_auto_passthrough_otros_formatos_a_m4a(tmp_path):
	from unittest.mock import MagicMock

	out_dir = tmp_path / "out"
	out_dir.mkdir()

	f = tmp_path / "song.mp3"
	f.write_bytes(b"\x00" * 64)

	with (
		patch("musictom4a.obtener_metadatos", return_value=("Artista", "Titulo", "Album", "3:00", False, [])),
		patch("subprocess.run") as mock_sub,
	):
		mock_sub.return_value = MagicMock(returncode=0)
		st, msg = procesar_archivo_sinc(
			ruta_archivo=str(f),
			dir_salida=str(out_dir),
			tasa_bits=192,
			m4a_passthrough=True,
			formato_salida="auto",
			resolucion_arte="Original",
			prefijo_random=False,
		)
		assert st == "success"
		assert "Convertido (m4a)" in msg
		cmd = mock_sub.call_args[0][0]
		assert "-c:a" in cmd
		assert cmd[cmd.index("-c:a") + 1] == "aac"
		assert cmd[-1].endswith(".m4a")


def test_combo_format_incluye_auto_passthrough():
	from PyQt6.QtWidgets import QApplication

	from musictom4a import VentanaPrincipal

	app = QApplication.instance()
	if not app:
		app = QApplication([])

	ventana = VentanaPrincipal()
	try:
		idx = ventana.combo_format.findData("auto")
		assert idx != -1
		ventana.combo_format.setCurrentIndex(idx)
		assert ventana.combo_format.currentData() == "auto"
		assert not ventana.chk_passthrough.isEnabled()
	finally:
		ventana.close()


def test_output_filename_uses_ascii_separator_without_emojis(tmp_path):
	from unittest.mock import MagicMock

	out_dir = tmp_path / "out"
	out_dir.mkdir()
	f = tmp_path / "song.mp3"
	f.write_bytes(b"\x00" * 64)

	with (
		patch("musictom4a.obtener_metadatos", return_value=("Artista", "Titulo", "Album", "3:00", False, [])),
		patch("subprocess.run") as mock_sub,
	):
		mock_sub.return_value = MagicMock(returncode=0)
		st, _ = procesar_archivo_sinc(
			ruta_archivo=str(f),
			dir_salida=str(out_dir),
			tasa_bits=192,
			m4a_passthrough=False,
			formato_salida="m4a",
			resolucion_arte="Original",
			prefijo_random=False,
		)
		assert st == "success"
		output_path = Path(mock_sub.call_args[0][0][-1])
		filename = output_path.stem
		assert "🎷" not in filename
		assert " ~~ " in filename


def test_procesar_archivo_skips_existing_by_default_and_overwrites_when_enabled(tmp_path):
	from unittest.mock import MagicMock

	out_dir = tmp_path / "out"
	out_dir.mkdir()
	f = tmp_path / "song.mp3"
	f.write_bytes(b"\x00" * 64)

	with (
		patch("musictom4a.obtener_metadatos", return_value=("Artista", "Titulo", "Album", "3:00", False, [])),
		patch("musictom4a.calcular_crc32", return_value="DEADBEEF"),
		patch("subprocess.run") as mock_sub,
	):
		existing = out_dir / "Artista ~~ Titulo ~~ 3：00 ~~ DEADBEEF.m4a"
		existing.write_bytes(b"already there")

		# Default (sobrescribir=False) -> skips without calling ffmpeg
		st_skip, msg_skip = procesar_archivo_sinc(
			ruta_archivo=str(f),
			dir_salida=str(out_dir),
			tasa_bits=192,
			m4a_passthrough=False,
			formato_salida="m4a",
			resolucion_arte="Original",
			prefijo_random=False,
		)
		assert st_skip == "skipped"
		assert "Ya existe" in msg_skip
		assert mock_sub.call_count == 0

		# sobrescribir=True -> calls ffmpeg
		mock_sub.return_value = MagicMock(returncode=0)
		st_over, _ = procesar_archivo_sinc(
			ruta_archivo=str(f),
			dir_salida=str(out_dir),
			tasa_bits=192,
			m4a_passthrough=False,
			formato_salida="m4a",
			resolucion_arte="Original",
			prefijo_random=False,
			sobrescribir=True,
		)
		assert st_over == "success"
		assert mock_sub.call_count == 1


def test_procesar_archivo_skips_existing_with_different_random_prefix_by_duration_and_crc(tmp_path):
	out_dir = tmp_path / "out"
	out_dir.mkdir()
	f = tmp_path / "song.mp3"
	f.write_bytes(b"\x00" * 64)

	with (
		patch("musictom4a.obtener_metadatos", return_value=("Artista", "Titulo", "Album", "3:00", False, [])),
		patch("musictom4a.calcular_crc32", return_value="DEADBEEF"),
		patch("subprocess.run") as mock_sub,
	):
		# Existing file has a different random prefix ("ZZ "), same duration & CRC
		existing = out_dir / "ZZ Artista ~~ Titulo ~~ 3：00 ~~ DEADBEEF.m4a"
		existing.write_bytes(b"already there")

		st_skip, msg_skip = procesar_archivo_sinc(
			ruta_archivo=str(f),
			dir_salida=str(out_dir),
			tasa_bits=192,
			m4a_passthrough=False,
			formato_salida="m4a",
			resolucion_arte="Original",
			prefijo_random=True,
			sobrescribir=False,
		)
		assert st_skip == "skipped"
		assert "Ya existe" in msg_skip
		assert mock_sub.call_count == 0


def test_procesar_archivo_skips_existing_regardless_of_extension(tmp_path):
	out_dir = tmp_path / "out"
	out_dir.mkdir()
	f = tmp_path / "song.flac"
	f.write_bytes(b"\x00" * 64)

	with (
		patch("musictom4a.obtener_metadatos", return_value=("Artista", "Titulo", "Album", "3:00", False, [])),
		patch("musictom4a.calcular_crc32", return_value="DEADBEEF"),
		patch("subprocess.run") as mock_sub,
	):
		# Only a .lrc sidecar exists -> should NOT skip
		(out_dir / "ZZ Artista ~~ Titulo ~~ 3：00 ~~ DEADBEEF.lrc").write_text("[00:01]hi")
		# Existing .mp3 audio with same duration & CRC -> should skip even when target is .flac
		(out_dir / "ZZ Artista ~~ Titulo ~~ 3：00 ~~ DEADBEEF.mp3").write_bytes(b"old mp3")

		st_skip, msg_skip = procesar_archivo_sinc(
			ruta_archivo=str(f),
			dir_salida=str(out_dir),
			tasa_bits=192,
			m4a_passthrough=False,
			formato_salida="flac",
			resolucion_arte="Original",
			prefijo_random=True,
			sobrescribir=False,
		)
		assert st_skip == "skipped"
		assert "Ya existe" in msg_skip
		assert mock_sub.call_count == 0


def test_procesar_archivo_overwrites_and_replaces_different_extension(tmp_path):
	from unittest.mock import MagicMock

	out_dir = tmp_path / "out"
	out_dir.mkdir()
	f = tmp_path / "song.flac"
	f.write_bytes(b"\x00" * 64)

	old_mp3 = out_dir / "ZZ Artista ~~ Titulo ~~ 3：00 ~~ DEADBEEF.mp3"
	old_mp3.write_bytes(b"old mp3")

	with (
		patch("musictom4a.obtener_metadatos", return_value=("Artista", "Titulo", "Album", "3:00", False, [])),
		patch("musictom4a.calcular_crc32", return_value="DEADBEEF"),
		patch("subprocess.run") as mock_sub,
	):
		mock_sub.return_value = MagicMock(returncode=0)
		st_over, _ = procesar_archivo_sinc(
			ruta_archivo=str(f),
			dir_salida=str(out_dir),
			tasa_bits=192,
			m4a_passthrough=False,
			formato_salida="flac",
			resolucion_arte="Original",
			prefijo_random=False,
			sobrescribir=True,
		)
		assert st_over == "success"
		assert mock_sub.call_count == 1
		assert not old_mp3.exists()


def test_chk_sobrescribir_default_unchecked():
	from PyQt6.QtWidgets import QApplication

	from musictom4a import VentanaPrincipal

	app = QApplication.instance()
	if not app:
		app = QApplication([])

	ventana = VentanaPrincipal()
	try:
		assert hasattr(ventana, "chk_sobrescribir")
		assert not ventana.chk_sobrescribir.isChecked()
	finally:
		ventana.close()


def test_dividir_en_fases_1000_por_defecto():
	from musictom4a import TAMANO_FASE, dividir_en_fases

	assert TAMANO_FASE == 1000
	items = [f"track_{i}.mp3" for i in range(2500)]
	fases = dividir_en_fases(items)
	assert [len(fase) for fase in fases] == [1000, 1000, 500]


def test_trabajador_pausa_entre_fases_y_continua_o_frena(tmp_path):
	from musictom4a import TrabajadorConversion

	in_dir = tmp_path / "in"
	out_dir = tmp_path / "out"
	in_dir.mkdir()
	out_dir.mkdir()

	files = [str(in_dir / f"t{i}.mp3") for i in range(3)]
	procesados = []

	def fake_procesar(ruta, *_args, **_kwargs):
		procesados.append(ruta)
		return ("success", f"ok {ruta}")

	# Case 1: user continues after phase 1 (tamano_fase=2 -> 2 phases: [2, 1])
	worker = TrabajadorConversion(
		str(in_dir),
		str(out_dir),
		192,
		1,
		False,
		"m4a",
		"Original",
		False,
		tamano_fase=2,
	)
	confirmaciones = []
	worker.senal_confirmar_fase.connect(
		lambda fase, total, rest: (confirmaciones.append((fase, total, rest)), worker.responder_fase(True))
	)
	with (
		patch("musictom4a.recolectar_archivos", return_value=files),
		patch("musictom4a.procesar_archivo_sinc", side_effect=fake_procesar),
	):
		worker.run()

	assert confirmaciones == [(1, 2, 1)]
	assert len(procesados) == 3

	# Case 2: user declines after phase 1 -> stops without running phase 2
	procesados.clear()
	confirmaciones.clear()
	worker_stop = TrabajadorConversion(
		str(in_dir),
		str(out_dir),
		192,
		1,
		False,
		"m4a",
		"Original",
		False,
		tamano_fase=2,
	)
	worker_stop.senal_confirmar_fase.connect(
		lambda fase, total, rest: (confirmaciones.append((fase, total, rest)), worker_stop.responder_fase(False))
	)
	with (
		patch("musictom4a.recolectar_archivos", return_value=files),
		patch("musictom4a.procesar_archivo_sinc", side_effect=fake_procesar),
	):
		worker_stop.run()

	assert confirmaciones == [(1, 2, 1)]
	assert len(procesados) == 2
