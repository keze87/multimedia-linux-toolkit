"""carpincho_paths.py — Utilidad compartida de rutas XDG/Windows para Carpincho Suite."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any


def get_config_dir() -> Path:
	"""Devuelve el directorio de configuración unificado (~/.config/carpincho o equivalente)."""
	env_cfg = os.environ.get("CARPINCHO_CONFIG_DIR", "").strip()
	if env_cfg:
		cfg_dir = Path(env_cfg).expanduser().resolve()
	elif sys.platform == "win32":
		cfg_dir = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming"))) / "carpincho"
	elif sys.platform == "darwin":
		cfg_dir = Path.home() / "Library" / "Application Support" / "carpincho"
	else:
		cfg_dir = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "carpincho"
	cfg_dir.mkdir(parents=True, exist_ok=True)
	return cfg_dir


def get_data_dir() -> Path:
	"""Devuelve el directorio de datos unificado (~/.local/share/carpincho o equivalente)."""
	env_data = os.environ.get("CARPINCHO_DATA_DIR", "").strip()
	if env_data:
		data_dir = Path(env_data).expanduser().resolve()
	elif sys.platform == "win32":
		data_dir = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "carpincho"
	elif sys.platform == "darwin":
		data_dir = Path.home() / "Library" / "Application Support" / "carpincho"
	else:
		data_dir = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share"))) / "carpincho"
	data_dir.mkdir(parents=True, exist_ok=True)
	return data_dir


def load_service_config(service_name: str) -> dict[str, Any]:
	"""Carga `<CARPINCHO_CONFIG_DIR>/<service_name>.json` si existe; si no, devuelve dict vacío."""
	cfg_file = get_config_dir() / f"{service_name}.json"
	if cfg_file.is_file():
		try:
			data = json.loads(cfg_file.read_text(encoding="utf-8"))
			if isinstance(data, dict):
				return data
		except (OSError, ValueError):
			pass
	return {}
