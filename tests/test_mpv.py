import importlib.util
from pathlib import Path
from unittest.mock import MagicMock, patch

# Cargar explícitamente el script local mpv.py
# para evitar colisión con el paquete del sistema /usr/lib/python3.14/site-packages/mpv.py (python-mpv)
_script_path = Path(__file__).resolve().parents[1] / "mpv.py"
_spec = importlib.util.spec_from_file_location("mpv_carpincho", str(_script_path))
mpv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mpv)


# =============================================================================
# 1. Pruebas de Autenticación
# =============================================================================


def test_construir_auth_header():
	header = mpv._construir_auth_header("demo_user", "demo_pass")
	assert header == {"Authorization": "Basic ZGVtb191c2VyOmRlbW9fcGFzcw=="}


def test_construir_url_con_auth():
	url_simple = "http://192.168.1.99:7777/video.mp4"
	res = mpv._construir_url_con_auth(url_simple, "demo_user", "demo_pass")
	assert res == "http://demo_user:demo_pass@192.168.1.99:7777/video.mp4"

	# Con caracteres especiales
	res_special = mpv._construir_url_con_auth("http://localhost/test", "usuario@test", "p@ss word")
	assert "usuario%40test:p%40ss%20word@localhost" in res_special


def test_despojar_auth_url():
	# URL completa con usuario y password
	url = "http://demo_user:demo_pass@192.168.1.72:7777/Movies/ytdl/video.webm"
	url_limpia, creds = mpv.despojar_auth_url(url)
	assert url_limpia == "http://192.168.1.72:7777/Movies/ytdl/video.webm"
	assert creds == ("demo_user", "demo_pass")

	# URL sin credenciales
	url_simple = "http://192.168.1.72:7777/Movies/ytdl/video.webm"
	url_limpia, creds = mpv.despojar_auth_url(url_simple)
	assert url_limpia == url_simple
	assert creds is None

	# Host sin scheme
	host_con_auth = "demo_user:demo_pass@192.168.1.72:7777"
	host_limpio, creds = mpv.despojar_auth_url(host_con_auth)
	assert host_limpio == "192.168.1.72:7777"
	assert creds == ("demo_user", "demo_pass")

	# IPv6
	url_ipv6 = "http://demo_user:demo_pass@[::1]:7777/test"
	url_limpia, creds = mpv.despojar_auth_url(url_ipv6)
	assert url_limpia == "http://[::1]:7777/test"
	assert creds == ("demo_user", "demo_pass")

	# Caracteres escapados
	url_escapada = "http://user%40test:p%40ss@localhost:7777/file"
	url_limpia, creds = mpv.despojar_auth_url(url_escapada)
	assert url_limpia == "http://localhost:7777/file"
	assert creds == ("user@test", "p@ss")

	# Cadena vacía
	assert mpv.despojar_auth_url("") == ("", None)


def test_borrar_archivo_limpia_url_y_agrega_auth():
	url_con_auth = "http://demo_user:demo_pass@192.168.1.72:7777/Movies/ytdl/video.webm"
	mock_cm = MagicMock()
	mock_cm.__enter__.return_value.status = 204

	with (
		patch("urllib.request.urlopen", return_value=mock_cm) as mock_urlopen,
		patch("time.sleep"),
	):
		mpv.CACHE_JSON["http://192.168.1.72:7777/Movies/ytdl/"] = (123456, {"paths": []})
		resultado = mpv.borrar_archivo(url_con_auth)

		assert resultado is True
		# CACHE_JSON debe haberse limpiado
		assert len(mpv.CACHE_JSON) == 0

		# Verificar que urlopen recibió una Request a la URL limpia sin user:pass@
		mock_urlopen.assert_called_once()
		req = mock_urlopen.call_args[0][0]
		assert req.get_method() == "DELETE"
		assert req.full_url == "http://192.168.1.72:7777/Movies/ytdl/video.webm"
		assert "@" not in req.host
		assert req.headers.get("Authorization") == "Basic ZGVtb191c2VyOmRlbW9fcGFzcw=="


# =============================================================================
# 2. Pruebas de Normalización y Manejo Seguro de URLs
# =============================================================================


def test_normalizar_url_directorio():
	assert mpv.normalizar_url_directorio("192.168.1.99:7777") == "http://192.168.1.99:7777/"
	assert mpv.normalizar_url_directorio("http://media.local") == "http://media.local/"
	assert mpv.normalizar_url_directorio("http://media.local/musica/") == "http://media.local/musica/"
	assert mpv.normalizar_url_directorio("") == ""


def test_unir_url():
	base = "http://192.168.1.99:7777/musica/"
	assert mpv.unir_url(base, "rock/") == "http://192.168.1.99:7777/musica/rock/"
	assert mpv.unir_url(base, "/rock/") == "http://192.168.1.99:7777/musica/rock/"
	assert mpv.unir_url("http://media.local:7777", "cancion%201.mp3") == "http://media.local:7777/cancion%201.mp3"


def test_extraer_nombre_archivo():
	assert mpv.extraer_nombre_archivo("http://host:7777/musica/tema.mp3") == "tema.mp3"
	assert mpv.extraer_nombre_archivo("http://host:7777/musica/canci%C3%B3n%201.flac") == "canción 1.flac"
	assert mpv.extraer_nombre_archivo("http://host:7777/carpeta/") == "carpeta"
	assert mpv.extraer_nombre_archivo("http://host:7777/") == ""


def test_obtener_ruta_relativa():
	base = "http://192.168.1.99:7777/"
	assert mpv.obtener_ruta_relativa(base, "http://192.168.1.99:7777/") == "/"
	assert mpv.obtener_ruta_relativa(base, "http://192.168.1.99:7777/musica/rock/") == "/musica/rock"
	assert mpv.obtener_ruta_relativa(base, "http://otrohost:7777/test/") == "/"


def test_construir_dufs_api_url():
	url = "http://192.168.1.99:7777/series"
	api_url = mpv.construir_dufs_api_url(url, modo_orden="name", orden="asc")
	assert api_url == "http://192.168.1.99:7777/series/?json&sort=name&order=asc"


# =============================================================================
# 3. Pruebas de Ordenamiento
# =============================================================================


def test_obtener_direccion_orden():
	assert mpv.obtener_direccion_orden("name") == "asc"
	assert mpv.obtener_direccion_orden("size") == "desc"
	assert mpv.obtener_direccion_orden("mtime") == "desc"
	assert mpv.obtener_direccion_orden("name", orden_forzado="desc") == "desc"
	assert mpv.obtener_direccion_orden("size", orden_forzado="asc") == "asc"


def test_alternar_modo_orden():
	assert mpv.alternar_modo_orden("name") == "mtime"
	assert mpv.alternar_modo_orden("mtime") == "size"
	assert mpv.alternar_modo_orden("size") == "name"
	assert mpv.alternar_modo_orden("invalido") == "name"


# =============================================================================
# 4. Pruebas de Formateo
# =============================================================================


def test_formatear_tamano():
	assert mpv.formatear_tamano(None) == "-"
	assert mpv.formatear_tamano(500) == "500.00 B"
	assert mpv.formatear_tamano(1024) == "1.00 KB"
	assert mpv.formatear_tamano(1024 * 1024 * 5) == "5.00 MB"
	assert mpv.formatear_tamano(1024 * 1024 * 1024 * 2) == "2.00 GB"


def test_formatear_fecha():
	assert mpv.formatear_fecha(None) == "-"
	res = mpv.formatear_fecha(1767225600000)
	assert len(res) == 16
	assert "-" in res and ":" in res


# =============================================================================
# 5. Pruebas de Detección de Subred
# =============================================================================


def test_extraer_prefijo_de_ip():
	assert mpv._extraer_prefijo_de_ip("192.168.1.99") == "192.168.1."
	assert mpv._extraer_prefijo_de_ip("10.151.45.105") == "10.151.45."
	assert mpv._extraer_prefijo_de_ip("127.0.0.1") is None
	assert mpv._extraer_prefijo_de_ip("0.0.0.0") is None
	assert mpv._extraer_prefijo_de_ip("") is None
	assert mpv._extraer_prefijo_de_ip("not-an-ip") is None


def test_obtener_prefijo_red_via_ip_route():
	salida_simulada = (
		"default via 192.168.0.1 dev eth0 proto static metric 100 \n"
		"192.168.0.0/24 dev eth0 proto kernel scope link src 192.168.1.99 metric 100 \n"
	)
	with patch(
		"subprocess.run",
		return_value=MagicMock(returncode=0, stdout=salida_simulada),
	):
		prefijo = mpv.obtener_prefijo_red()
		assert prefijo == "192.168.1."


def test_obtener_prefijo_red_hotspot_offline():
	salida_simulada = "10.151.45.0/24 dev wlan0 proto kernel scope link src 10.151.45.105 \n"
	with patch(
		"subprocess.run",
		return_value=MagicMock(returncode=0, stdout=salida_simulada),
	):
		prefijo = mpv.obtener_prefijo_red()
		assert prefijo == "10.151.45."


def test_obtener_prefijo_red_fallback_total():
	with (
		patch("subprocess.run", side_effect=Exception("No command")),
		patch("socket.socket") as mock_sock_cls,
	):
		mock_sock = MagicMock()
		mock_sock.connect.side_effect = Exception("No network")
		mock_sock_cls.return_value = mock_sock
		prefijo = mpv.obtener_prefijo_red()
		assert prefijo == "192.168.0."


def test_mpv_usa_carpincho_data_dir():
	from carpincho_paths import get_data_dir

	data_dir = get_data_dir()
	assert Path(mpv.LOG_FILE).parent == data_dir
	assert Path(mpv.ARCHIVO_ESTADO).parent == data_dir
