import hashlib
import importlib.util
import os
import shutil
import subprocess
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

# Dynamically import wallhaven.py
_script_path = Path(__file__).resolve().parents[1] / "wallhaven.py"
_spec = importlib.util.spec_from_file_location("wallhaven", str(_script_path))
wallhaven = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wallhaven)


# =============================================================================
# 1. Pango ANSI Conversion Tests
# =============================================================================


def test_ansi_a_pango_html_escaping():
	raw = 'Rain & Cold <Wind> "Safe"'
	result = wallhaven.ansi_a_pango(raw)
	assert "&amp;" in result
	assert "&lt;" in result
	assert "&gt;" in result
	assert result.startswith('<span foreground="white">')
	assert result.endswith("</span>")


def test_ansi_a_pango_basic_colors():
	# Red: 31, Green: 32, Reset: 0
	raw = "\x1b[31mRed Text\x1b[0m Normal"
	result = wallhaven.ansi_a_pango(raw)
	assert '<span foreground="#CD0000">Red Text</span>' in result
	assert "Normal</span>" in result


def test_ansi_a_pango_256_colors_standard():
	# Color 1 is system standard red (#CD0000)
	raw = "\x1b[38;5;1mRed 256\x1b[0m"
	result = wallhaven.ansi_a_pango(raw)
	assert '<span foreground="#CD0000">Red 256</span>' in result


def test_ansi_a_pango_256_colors_rgb_cube():
	# Color 196 in 6x6x6 cube: 196 - 16 = 180.
	# r = (180 // 36) * 51 = 5 * 51 = 255 (0xff)
	# g = ((180 % 36) // 6) * 51 = 0 * 51 = 0 (0x00)
	# b = (180 % 6) * 51 = 0 * 51 = 0 (0x00) -> #ff0000
	raw = "\x1b[38;5;196mBright Red\x1b[0m"
	result = wallhaven.ansi_a_pango(raw)
	assert '<span foreground="#ff0000">Bright Red</span>' in result


def test_ansi_a_pango_256_colors_grayscale():
	# Color 240 is grayscale: (240 - 232) * 10 + 8 = 88 (0x58) -> #585858
	raw = "\x1b[38;5;240mGray Text\x1b[0m"
	result = wallhaven.ansi_a_pango(raw)
	assert '<span foreground="#585858">Gray Text</span>' in result


# =============================================================================
# 2. File Hashing Tests
# =============================================================================


def test_calcular_hash_archivo(tmp_path):
	test_file = tmp_path / "test.jpg"
	content = b"fake wallpaper image bytes 12345"
	test_file.write_bytes(content)

	expected_hash = hashlib.md5(content).hexdigest()
	assert wallhaven.calcular_hash_archivo(str(test_file)) == expected_hash

	# Non-existent file returns None
	assert wallhaven.calcular_hash_archivo(str(tmp_path / "non_existent.jpg")) is None


# =============================================================================
# 3. Cache & Directory Cleanup Tests
# =============================================================================


def test_limpiar_el_chiquero_removes_duplicates(tmp_path, monkeypatch):
	monkeypatch.setattr(wallhaven, "AGUANTADERO_DE_WALLPAPERS", str(tmp_path))
	monkeypatch.setattr(wallhaven, "TOPE_DE_COSO", 2)

	file1 = tmp_path / "wall1.jpg"
	file2 = tmp_path / "wall2.jpg"
	file3 = tmp_path / "wall3.png"

	# file1 and file2 have identical content
	file1.write_bytes(b"duplicate_content_data")
	time.sleep(0.01)
	file2.write_bytes(b"duplicate_content_data")
	file3.write_bytes(b"unique_content_data")

	wallhaven.limpiar_el_chiquero()

	remaining_files = sorted([f.name for f in tmp_path.glob("*")])
	# One of the duplicates should be removed, leaving 2 files
	assert len(remaining_files) == 2
	assert "wall3.png" in remaining_files


def test_limpiar_el_chiquero_prunes_oldest(tmp_path, monkeypatch):
	monkeypatch.setattr(wallhaven, "AGUANTADERO_DE_WALLPAPERS", str(tmp_path))
	monkeypatch.setattr(wallhaven, "TOPE_DE_COSO", 2)

	# Create 4 unique files with different mtimes
	files = []
	for i in range(4):
		f = tmp_path / f"wall_{i}.jpg"
		f.write_bytes(f"unique_data_{i}".encode())
		os.utime(str(f), (1000 + i * 10, 1000 + i * 10))
		files.append(f)

	wallhaven.limpiar_el_chiquero()

	remaining_files = [f.name for f in tmp_path.glob("*.jpg")]
	assert len(remaining_files) == 2
	# The two newest (wall_2.jpg and wall_3.jpg) should remain
	assert "wall_2.jpg" in remaining_files
	assert "wall_3.jpg" in remaining_files
	assert "wall_0.jpg" not in remaining_files
	assert "wall_1.jpg" not in remaining_files


# =============================================================================
# 4. Environment & Weather Query Tests
# =============================================================================


def test_chusmear_el_ambiente_rain(monkeypatch):
	mock_response = MagicMock()
	mock_response.status_code = 200
	mock_response.text = "Heavy Rain"

	monkeypatch.setattr(wallhaven, "CACHE_CONDICION_CLIMA", {"texto": "", "timestamp": 0})
	with patch("requests.get", return_value=mock_response):
		keywords, _ = wallhaven.chusmear_el_ambiente()
		assert "rain" in keywords
		assert "storm" in keywords
		assert "moody" in keywords


def test_chusmear_el_ambiente_uses_cache(monkeypatch):
	monkeypatch.setattr(
		wallhaven,
		"CACHE_CONDICION_CLIMA",
		{"texto": "light drizzle", "timestamp": time.time()},
	)
	with patch("requests.get") as mock_get:
		keywords, _ = wallhaven.chusmear_el_ambiente()
		# Should not make an HTTP call because cache is fresh
		mock_get.assert_not_called()
		assert "rain" in keywords or "storm" in keywords


# =============================================================================
# 5. Blacklist & Wallpaper Dispatching Tests
# =============================================================================


def test_estampar_el_fondo_respects_blacklist(tmp_path, monkeypatch):
	blacklist_file = tmp_path / "out.txt"
	blacklist_file.write_text("bad_wall.jpg\nanother_bad.png\n")

	monkeypatch.setattr(wallhaven, "LISTA_NEGRA", str(blacklist_file))

	local_called = []
	monkeypatch.setattr(wallhaven, "intentar_con_local", lambda: local_called.append(True))
	monkeypatch.setattr(wallhaven, "enchular_con_el_clima", lambda p: p)

	target = tmp_path / "bad_wall.jpg"
	target.write_bytes(b"dummy")

	wallhaven.estampar_el_fondo(str(target))
	assert local_called == [True]


def test_estampar_el_fondo_dispatches_plasma(tmp_path, monkeypatch):
	monkeypatch.setattr(wallhaven, "LISTA_NEGRA", str(tmp_path / "nonexistent.txt"))
	monkeypatch.setattr(wallhaven, "enchular_con_el_clima", lambda p: p)

	# Mock process check to identify Plasma
	def fake_pgrep(cmd, **kwargs):
		proc_name = cmd[-1]
		if proc_name in ("startplasma", "plasmashell"):
			return 0
		raise wallhaven.subprocess.CalledProcessError(1, cmd)

	monkeypatch.setattr(wallhaven.subprocess, "check_call", fake_pgrep)
	monkeypatch.setattr(
		wallhaven.shutil,
		"which",
		lambda name: "/usr/bin/plasma-apply-wallpaperimage" if name == "plasma-apply-wallpaperimage" else None,
	)

	executed_cmds = []

	def fake_run(cmd, **kwargs):
		executed_cmds.append(cmd)
		return MagicMock(returncode=0)

	monkeypatch.setattr(wallhaven.subprocess, "run", fake_run)

	target = tmp_path / "nice_wall.jpg"
	target.write_bytes(b"dummy")

	wallhaven.estampar_el_fondo(str(target))
	assert len(executed_cmds) > 0
	assert executed_cmds[0][0] == "plasma-apply-wallpaperimage"
	assert str(target.resolve()) in executed_cmds[0][1]


def test_estampar_el_fondo_dispatches_gnome(tmp_path, monkeypatch):
	monkeypatch.setattr(wallhaven, "LISTA_NEGRA", str(tmp_path / "nonexistent.txt"))
	monkeypatch.setattr(wallhaven, "enchular_con_el_clima", lambda p: p)

	def fake_pgrep(cmd, **kwargs):
		proc_name = cmd[-1]
		if proc_name == "gnome-shell":
			return 0
		raise wallhaven.subprocess.CalledProcessError(1, cmd)

	monkeypatch.setattr(wallhaven.subprocess, "check_call", fake_pgrep)

	executed_cmds = []

	def fake_run(cmd, **kwargs):
		executed_cmds.append(cmd)
		return MagicMock(returncode=0)

	monkeypatch.setattr(wallhaven.subprocess, "run", fake_run)

	target = tmp_path / "gnome_wall.jpg"
	target.write_bytes(b"dummy")

	wallhaven.estampar_el_fondo(str(target))
	assert len(executed_cmds) >= 2
	assert executed_cmds[0][:3] == ["gsettings", "set", "org.gnome.desktop.background"]
	assert executed_cmds[0][3] == "picture-uri-dark"


def test_estampar_el_fondo_dispatches_lxqt(tmp_path, monkeypatch):
	monkeypatch.setattr(wallhaven, "LISTA_NEGRA", str(tmp_path / "nonexistent.txt"))
	monkeypatch.setattr(wallhaven, "enchular_con_el_clima", lambda p: p)

	def fake_pgrep(cmd, **kwargs):
		proc_name = cmd[-1]
		if proc_name == "lxqt-session":
			return 0
		raise wallhaven.subprocess.CalledProcessError(1, cmd)

	monkeypatch.setattr(wallhaven.subprocess, "check_call", fake_pgrep)
	monkeypatch.setattr(
		wallhaven.shutil,
		"which",
		lambda name: "/usr/bin/pcmanfm-qt" if name == "pcmanfm-qt" else None,
	)

	executed_cmds = []

	def fake_run(cmd, **kwargs):
		executed_cmds.append(cmd)
		return MagicMock(returncode=0)

	monkeypatch.setattr(wallhaven.subprocess, "run", fake_run)

	target = tmp_path / "lxqt_wall.jpg"
	target.write_bytes(b"dummy")

	wallhaven.estampar_el_fondo(str(target))
	assert len(executed_cmds) == 1
	assert executed_cmds[0][0] == "pcmanfm-qt"
	assert "--set-wallpaper" in executed_cmds[0]


def test_limpiar_mugre_preserves_lockfile_when_not_owner(tmp_path, monkeypatch):
	fake_lock = tmp_path / "wallhaven.lock"
	fake_lock.write_text("12345")
	monkeypatch.setattr(wallhaven, "RUTA_LOCK", str(fake_lock))
	monkeypatch.setattr(wallhaven, "ARCHIVO_LOCK", None)
	monkeypatch.setattr(wallhaven, "RUTA_CLIMA_TEMPORAL", None)
	monkeypatch.setattr(wallhaven, "RUTA_FONDO_ENCHULADO", None)

	wallhaven.limpiar_mugre()
	assert fake_lock.exists()


def test_limpiar_mugre_removes_lockfile_when_owner(tmp_path, monkeypatch):
	fake_lock = tmp_path / "wallhaven.lock"
	fake_lock.write_text("12345")
	mock_file = MagicMock()
	monkeypatch.setattr(wallhaven, "RUTA_LOCK", str(fake_lock))
	monkeypatch.setattr(wallhaven, "ARCHIVO_LOCK", mock_file)
	monkeypatch.setattr(wallhaven, "RUTA_CLIMA_TEMPORAL", None)
	monkeypatch.setattr(wallhaven, "RUTA_FONDO_ENCHULADO", None)

	wallhaven.limpiar_mugre()
	mock_file.close.assert_called_once()
	assert not fake_lock.exists()


def test_despertar_al_toque():
	wallhaven.ROMPER_LA_SIESTA.clear()
	wallhaven.despertar_al_toque(10, None)
	assert wallhaven.ROMPER_LA_SIESTA.is_set()


def test_manejar_salida_sistema():
	import pytest

	with pytest.raises(SystemExit) as exc:
		wallhaven.manejar_salida_sistema(15, None)
	assert exc.value.code == 0


def test_chequear_si_funca_todo_missing_deps_and_ok(monkeypatch):
	import pytest

	# Missing ImageMagick
	monkeypatch.setattr(wallhaven.shutil, "which", lambda cmd: None)
	with pytest.raises(SystemExit) as exc:
		wallhaven.chequear_si_funca_todo()
	assert exc.value.code == 3

	# All present
	def fake_which(cmd):
		return f"/usr/bin/{cmd}"

	monkeypatch.setattr(wallhaven.shutil, "which", fake_which)
	wallhaven.chequear_si_funca_todo()  # Should not raise


def test_limpiar_mugre_temp_files(tmp_path, monkeypatch):
	clima = tmp_path / "clima.png"
	clima.write_bytes(b"clima")
	fondo = tmp_path / "fondo.jpg"
	fondo.write_bytes(b"fondo")

	monkeypatch.setattr(wallhaven, "RUTA_CLIMA_TEMPORAL", str(clima))
	monkeypatch.setattr(wallhaven, "RUTA_FONDO_ENCHULADO", str(fondo))
	monkeypatch.setattr(wallhaven, "ARCHIVO_LOCK", None)

	wallhaven.limpiar_mugre()
	assert not clima.exists()
	assert not fondo.exists()


def test_chusmear_al_log():
	with patch("wallhaven.subprocess.Popen") as mock_popen:
		mock_proc = MagicMock()
		mock_popen.return_value = mock_proc
		wallhaven.chusmear_al_log("Mensaje de prueba", "info")
		assert mock_popen.called


def test_enchular_con_el_clima_conserva_colores(tmp_path, monkeypatch):
	# Test that weather overlay image retains sRGB colorspace and does not degrade to Gray
	cmd_magick = shutil.which("magick") or shutil.which("convert")
	if not cmd_magick:
		return

	dummy_bg = tmp_path / "dummy_bg.png"
	subprocess.run([cmd_magick, "-size", "1920x1080", "xc:blue", str(dummy_bg)], check=True)

	mock_resp = MagicMock()
	mock_resp.status_code = 200
	mock_resp.text = "Header\n\x1b[38;5;226mSun\x1b[0m\n┌───┐\n│Day│\n└───┘\n"

	monkeypatch.setattr(wallhaven, "RUTA_CLIMA_TEMPORAL", None)
	monkeypatch.setattr(wallhaven, "RUTA_FONDO_ENCHULADO", None)

	with patch("wallhaven.requests.get", return_value=mock_resp):
		resultado = wallhaven.enchular_con_el_clima(str(dummy_bg))

	assert resultado != str(dummy_bg)
	clima_img = wallhaven.RUTA_CLIMA_TEMPORAL
	assert clima_img is not None and os.path.exists(clima_img)

	cmd_identify = f"{cmd_magick} identify" if shutil.which("magick") else "identify"
	colorspace = subprocess.check_output(
		f'{cmd_identify} -format "%[colorspace]" "{clima_img}"', shell=True, text=True
	).strip()
	assert colorspace == "sRGB"
