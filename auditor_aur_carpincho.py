#!/usr/bin/env python3
"""
aur-audit-carpincho.py — Herramienta de Auditoría de Seguridad AUR
Escanea paquetes instalados de AUR buscando cambios sospechosos recientes
tanto en PKGBUILDs como en archivos auxiliares (.install, .service, .patch, binarios, etc.).
Especialmente útil durante ataques activos a la cadena de suministro en el AUR.
¡Ahora con 100% más carpinchos, soporte multilínea e inspección integral no-PKGBUILD!

Uso:
	python auditor_aur_carpincho.py                          # audita todos los paquetes AUR
	python auditor_aur_carpincho.py yay paru                 # audita paquetes específicos
	python auditor_aur_carpincho.py --path .                 # audita un paquete local
	python auditor_aur_carpincho.py --since "2 weeks ago"    # achica o agranda la ventana de tiempo
	python auditor_aur_carpincho.py --workers 16             # más clones en paralelo
	python auditor_aur_carpincho.py --fail-on HIGH           # código de salida 1 si hay riesgos altos/críticos
	python auditor_aur_carpincho.py --json                   # salida estructurada en JSON
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
	from collections.abc import Sequence

# ─── Colores para la Terminal ─────────────────────────────────────────────────


class C:
	RESET = "\033[0m"
	BOLD = "\033[1m"
	DIM = "\033[2m"
	RED = "\033[91m"
	YELLOW = "\033[93m"
	GREEN = "\033[92m"
	CYAN = "\033[96m"
	WHITE = "\033[97m"


def _use_color() -> bool:
	return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def colored(text: str, *codes: str) -> str:
	if not _use_color():
		return text
	return "".join(codes) + text + C.RESET


# ─── Arte Carpincho ──────────────────────────────────────────────────────────

CARPINCHO_ASCII = r"""
         /)─―-^ヽ
        /      ಠ ಠ)
       /        -      🧉 Inspector Carpincho
      /         |      🔎 Auditoría de Seguridad AUR Integral
     /   /      |      "Mateando, revisando PKGBUILDs y archivos del paquete"
    ( _/  |  |  |
      `--'--'--'
"""


# ─── Base de Datos de Patrones Sospechosos ───────────────────────────────────
#
# Cada entrada: (regex, descripción humana, severidad)
# Severidad: CRITICAL > HIGH > MEDIUM > LOW

PATTERNS: list[tuple[str, str, str]] = [
	# CRITICAL — ejecución directa de código remoto y reverse shells
	(r"curl\s+.+\|\s*(ba)?sh", "curl pipeado a shell", "CRITICAL"),
	(r"wget\s+.+\|\s*(ba)?sh", "wget pipeado a shell", "CRITICAL"),
	(r"curl\s+.+\|\s*python[23]?", "curl pipeado a python", "CRITICAL"),
	(r"bash\s+<\s*\(curl", "curl vía process substitution", "CRITICAL"),
	(r"rm\s+-[rR]?[fF]?\s+/(?!\w)", "posible borrado recursivo de raíz", "CRITICAL"),
	(r"/dev/(tcp|udp)/", "redirección de red /dev/tcp o /dev/udp (reverse shell)", "CRITICAL"),
	(r"mkfifo\s+.+;\s*(cat|nc|sh)", "reverse shell con mkfifo y netcat", "CRITICAL"),
	(r"(nc|ncat|socat)\s+.*(-e\s+|--exec|exec:)", "reverse shell con netcat/socat", "CRITICAL"),
	(
		r"(curl|wget).*(discord(app)?\.com/api/webhooks|api\.telegram\.org/bot|pastebin\.com|termbin\.com|transfer\.sh|ix\.io)",
		"exfiltración de datos a webhook o pastebin",
		"CRITICAL",
	),
	(
		r"curl\s+.*(-d|--data|--post-data|-F)\s+.*(@/etc/|@~?/\.ssh|@~?/\.aws|@~?/\.config)",
		"exfiltración de credenciales del sistema",
		"CRITICAL",
	),
	(r"printenv\s*\|\s*(curl|wget|nc)", "volcado de variables de entorno hacia la red", "CRITICAL"),
	(r"/etc/ld\.so\.preload", "inyección o manipulación de /etc/ld.so.preload (rootkit)", "CRITICAL"),
	(r"/etc/sudoers(\.d)?", "manipulación directa de archivos sudoers", "CRITICAL"),
	# HIGH — ofuscación, persistencia o ejecución indirecta
	(r"\beval\b", "llamada a eval()", "HIGH"),
	(r"base64\s+(-d|--decode)", "decodificación base64", "HIGH"),
	(r"\$\(\s*curl\b", "curl en command substitution", "HIGH"),
	(r"\$\(\s*wget\b", "wget en command substitution", "HIGH"),
	(r"python[23]?\s+-c\s+['\"]", "ejecución inline python -c", "HIGH"),
	(r"\\x[0-9a-fA-F]{2}.*\\x[0-9a-fA-F]", "string codificado en hexa", "HIGH"),
	(r"exec\s+[0-9<>&]", "exec con file descriptor", "HIGH"),
	(r"authorized_keys", "inyección de claves SSH en authorized_keys", "HIGH"),
	(r"chmod\s+([0-7]*)?[4-7][0-7]{3}\b|chmod\s+\+s\b", "creación de binario con bit SUID", "HIGH"),
	(r"xxd\s+-r", "decodificación binaria xxd reversa", "HIGH"),
	(r"(gzip|gunzip|zcat)\s+.*\|\s*(ba)?sh", "descompresión pipeada a shell", "HIGH"),
	# HIGH — bypass de sumas de verificación (checksums)
	(r"sha(256|512)sums\s*=\s*\([^)]*'SKIP'", "SKIP en checksum sha", "HIGH"),
	(r"md5sums\s*=\s*\([^)]*'SKIP'", "SKIP en checksum md5", "HIGH"),
	(r"b2sums\s*=\s*\([^)]*'SKIP'", "SKIP en checksum b2", "HIGH"),
	(
		r"alias\s+\w+=\s*['\"]?(curl|wget|bash|eval)",
		"alias sospechoso para esconder ejecución",
		"HIGH",
	),
	# MEDIUM — acceso a red durante el build (fuera de source=)
	(r"(?<![#\$\(])curl\b(?!\s+--version)", "curl en cuerpo de build", "MEDIUM"),
	(r"(?<![#\$\(])wget\b(?!\s+--version)", "wget en cuerpo de build", "MEDIUM"),
	(r"\bpip[23]?\s+install\b", "pip install en build()", "MEDIUM"),
	(r"\bnpm\s+(i|install)\b", "npm install en build()", "MEDIUM"),
	(r"\bcargo\s+install\b", "cargo install en build()", "MEDIUM"),
	# MEDIUM — declaraciones de origen sospechosas
	(r"source\s*=\s*\([^)]*http://", "origen HTTP plano (no HTTPS)", "MEDIUM"),
	(r"git\+https://[^\s\"'#]+[\"'\s]", "origen git: sin fijar versión", "MEDIUM"),
	(
		r"git\+https://[^\s\"']+#tag=[^\s\"']+",
		"origen git: fijado por tag (mutable)",
		"LOW",
	),
	(r"noextract\s*=", "uso de noextract", "MEDIUM"),
	# LOW — vale la pena revisar a mano
	(r"chmod\s+[0-7]*[67][0-7]*\s+\$", "chmod en ruta de variable", "LOW"),
	(r"/tmp/[a-z0-9]{8,}", "patrón sospechoso en /tmp", "LOW"),
	(r"options\s*=\s*\([^)]*!check", "suite de pruebas deshabilitada", "LOW"),
	(r"validpgpkeys\s*=\s*\(\s*\)", "lista validpgpkeys vacía", "LOW"),
	(r"install\s*=\s*.*\.install", "script .install presente", "LOW"),
]

SEVERITY_RANK = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}
SEVERITY_COLOR = {
	"CRITICAL": C.RED + C.BOLD,
	"HIGH": C.RED,
	"MEDIUM": C.YELLOW,
	"LOW": C.CYAN,
}
SEVERITY_LABEL = {
	"CRITICAL": "🚨 CRÍTICO",
	"HIGH": "🔴 ALTO",
	"MEDIUM": "🟡 MEDIO",
	"LOW": "🔵 BAJO",
}


# ─── Estructuras de Datos ─────────────────────────────────────────────────────


@dataclass
class Finding:
	description: str
	severity: str
	context: str  # "archivo:linea: fragmento"
	in_diff: bool = False  # True si la línea fue agregada recientemente

	def to_dict(self) -> dict:
		return {
			"description": self.description,
			"severity": self.severity,
			"context": self.context,
			"in_diff": self.in_diff,
		}


@dataclass
class PackageReport:
	name: str
	clone_failed: bool = False
	fail_reason: str = ""
	has_recent_changes: bool = False
	recent_diff: str = ""
	pkgbuild_diff: str = ""
	findings: list[Finding] = field(default_factory=list)
	aur_meta: dict = field(default_factory=dict)
	scanned_files: list[str] = field(default_factory=list)

	@property
	def top_severity(self) -> str | None:
		if not self.findings:
			return None
		return min(self.findings, key=lambda f: SEVERITY_RANK[f.severity]).severity

	@property
	def is_suspicious(self) -> bool:
		return bool(self.findings)

	@property
	def is_flagged(self) -> bool:
		return bool(self.aur_meta.get("OutOfDate"))

	@property
	def is_orphaned(self) -> bool:
		return self.aur_meta.get("Maintainer") is None and bool(self.aur_meta)

	def to_dict(self) -> dict:
		return {
			"name": self.name,
			"top_severity": self.top_severity,
			"clone_failed": self.clone_failed,
			"fail_reason": self.fail_reason,
			"has_recent_changes": self.has_recent_changes,
			"is_suspicious": self.is_suspicious,
			"is_flagged": self.is_flagged,
			"is_orphaned": self.is_orphaned,
			"scanned_files": self.scanned_files,
			"findings": [f.to_dict() for f in self.findings],
			"aur_meta": self.aur_meta,
		}


# ─── API RPC de AUR ───────────────────────────────────────────────────────────


def fetch_aur_metadata(packages: list[str], batch_size: int = 80) -> dict[str, dict]:
	"""
	Consulta la API RPC v5 de AUR en lotes seguros.
	Retorna un diccionario {pkg_name: rpc_result_dict}.
	Campos útiles: OutOfDate (timestamp), Maintainer, NumVotes, Popularity, LastModified.
	"""
	results: dict[str, dict] = {}
	if not packages:
		return results

	for i in range(0, len(packages), batch_size):
		batch = packages[i : i + batch_size]
		qs = "&".join(f"arg[]={urllib.parse.quote(p)}" for p in batch)
		url = f"https://aur.archlinux.org/rpc/v5/info?{qs}"
		try:
			req = urllib.request.Request(url, headers={"User-Agent": "CarpinchoAUR/1.1"})
			with urllib.request.urlopen(req, timeout=15) as resp:
				data = json.loads(resp.read().decode("utf-8"))
			for pkg in data.get("results", []):
				results[pkg["Name"]] = pkg
		except (urllib.error.URLError, json.JSONDecodeError, OSError) as exc:
			print(colored(f"  [!] Advertencia API AUR: {exc}", C.YELLOW), file=sys.stderr)
		except Exception as exc:  # noqa: BLE001
			print(
				colored(f"  [!] Advertencia inesperada API AUR: {exc}", C.YELLOW),
				file=sys.stderr,
			)

	return results


# ─── Utilidades de Git y Diffs ────────────────────────────────────────────────


def clone_or_fetch(pkg: str, audit_dir: Path) -> tuple[bool, str]:
	"""
	Clona el repo de AUR con clonado superficial, o hace git-fetch y sincroniza
	el árbol de trabajo local con FETCH_HEAD si ya estaba clonado.
	"""
	pkg_dir = audit_dir / pkg

	try:
		if pkg_dir.exists():
			r = subprocess.run(
				["git", "fetch", "-q", "--prune", "origin"],
				cwd=pkg_dir,
				capture_output=True,
				text=True,
				timeout=30,
				check=False,
			)
			if r.returncode != 0:
				return False, r.stderr.strip()
			# Resetear el working tree a FETCH_HEAD para que los archivos en disco coincidan
			r_reset = subprocess.run(
				["git", "reset", "--hard", "FETCH_HEAD"],
				cwd=pkg_dir,
				capture_output=True,
				text=True,
				timeout=15,
				check=False,
			)
			if r_reset.returncode != 0:
				return False, r_reset.stderr.strip()
			subprocess.run(["git", "clean", "-fdx", "-q"], cwd=pkg_dir, check=False)
			return True, ""

		r = subprocess.run(
			[
				"git",
				"clone",
				"-q",
				"--depth=50",
				f"https://aur.archlinux.org/{pkg}.git",
				str(pkg_dir),
			],
			capture_output=True,
			text=True,
			timeout=45,
			check=False,
		)
		return r.returncode == 0, r.stderr.strip()

	except subprocess.TimeoutExpired:
		return False, "La operación de git superó el tiempo máximo de espera (Timeout)."


def git_log_patch(pkg_dir: Path, since: str, files: list[str] | None = None) -> str:
	"""Retorna la salida de `git log -p`, opcionalmente filtrada por archivos."""
	cmd = ["git", "log", "-p", "--unified=3", f"--since={since}"]
	if files:
		cmd += ["--"] + files
	r = subprocess.run(cmd, cwd=pkg_dir, capture_output=True, text=True, check=False)
	return r.stdout


def extract_added_lines(diff: str) -> list[str]:
	"""Retorna solo las líneas agregadas en un unified diff (líneas con +, no +++)."""
	return [line[1:] for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++")]


def extract_added_files_from_diff(diff: str) -> list[str]:
	"""Extrae nombres de archivos creados de cero en los commits recientes."""
	added = []
	current_file = ""
	for line in diff.splitlines():
		if line.startswith("diff --git "):
			parts = line.split()
			if len(parts) >= 4:
				current_file = parts[3].removeprefix("b/")
		elif line.startswith("new file mode ") and current_file:
			added.append(current_file)
			current_file = ""
	return added


def colorize_diff(diff_text: str) -> str:
	"""Aplica syntax highlight usando secuencias ANSI a un texto en formato diff."""
	colored_lines = []
	for line in diff_text.splitlines():
		if line.startswith("+") and not line.startswith("+++"):
			colored_lines.append(colored(line, C.GREEN))
		elif line.startswith("-") and not line.startswith("---"):
			colored_lines.append(colored(line, C.RED))
		elif line.startswith("@@"):
			colored_lines.append(colored(line, C.CYAN))
		elif line.startswith(("diff", "index")):
			colored_lines.append(colored(line, C.BOLD, C.DIM))
		elif line.startswith(("---", "+++")):
			colored_lines.append(colored(line, C.BOLD))
		else:
			colored_lines.append(colored(line, C.DIM))
	return "\n".join(colored_lines)


# ─── Detección de Archivos No-PKGBUILD, Binarios y Blobs ─────────────────────


def check_hidden_file(path: Path) -> Finding | None:
	"""Alerta sobre archivos ocultos en el repo (excepto .SRCINFO y .gitignore)."""
	if path.name.startswith(".") and path.name not in (".SRCINFO", ".gitignore"):
		return Finding(
			description=f"archivo oculto sospechoso en el repositorio ({path.name})",
			severity="HIGH",
			context=f"{path.name}: archivo oculto no estándar en AUR",
		)
	return None


def check_binary_or_suspicious_blob(path: Path) -> Finding | None:
	"""Detecta binarios precompilados, ejecutables ELF/PE o archivos comprimidos comiteados."""
	try:
		size = path.stat().st_size
	except OSError:
		return None
	if size == 0:
		return None

	ext = path.suffix.lower()

	# Extensiones permitidas comúnmente para documentación, licencias o fuentes seguras
	safe_text_exts = {
		".txt",
		".md",
		".rst",
		".license",
		".conf",
		".cfg",
		".ini",
		".json",
		".yaml",
		".yml",
		".toml",
		".xml",
		".desktop",
		".service",
		".timer",
		".socket",
		".path",
		".install",
		".patch",
		".diff",
		".sh",
		".bash",
		".zsh",
		".py",
		".pl",
		".rb",
		".lua",
		".rules",
		".policy",
	}

	try:
		with path.open("rb") as f:
			header = f.read(512)
	except OSError:
		return None

	# Firmas mágicas de binarios ejecutables (Peligro crítico)
	if header.startswith(b"\x7fELF"):
		return Finding(
			description=f"binario ejecutable ELF comiteado en el repositorio ({path.name})",
			severity="CRITICAL",
			context=f"{path.name}: binario nativo compilado (tamaño: {size} bytes). ¡Debe compilarse desde fuentes o descargarse con checksum!",
		)
	if header.startswith(b"MZ"):
		return Finding(
			description=f"ejecutable PE/Windows comiteado en el repositorio ({path.name})",
			severity="CRITICAL",
			context=f"{path.name}: binario PE/Windows (tamaño: {size} bytes)",
		)
	if header.startswith((b"\xca\xfe\xba\xbe", b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xce")):
		return Finding(
			description=f"binario Mach-O o bytecode Java comiteado ({path.name})",
			severity="HIGH",
			context=f"{path.name}: binario compilado (tamaño: {size} bytes)",
		)

	# Firmas de imágenes/multimedia legítimas
	if header.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF8")):
		return None
	# Fuentes tipográficas estándar
	if header.startswith((b"\x00\x01\x00\x00", b"OTTO", b"wOFF", b"wOF2")):
		return None

	# Archivos comprimidos comiteados directamente
	if header.startswith((b"\x1f\x8b", b"PK\x03\x04", b"7z\xbc\xaf\x27\x1c", b"\xfd7zXZ\x00")):
		return Finding(
			description=f"archivo comprimido comiteado directamente en el repositorio ({path.name})",
			severity="HIGH",
			context=f"{path.name}: tarball/archivo empaquetado (tamaño: {size} bytes). Debe descargarse vía source=()",
		)

	# Extensiones binarias conocidas
	known_bin_exts = {
		".so": "biblioteca compartida ELF (.so)",
		".dll": "biblioteca dinámica Windows (.dll)",
		".exe": "ejecutable Windows (.exe)",
		".bin": "binario genérico (.bin)",
		".elf": "ejecutable ELF (.elf)",
		".pyc": "bytecode de Python (.pyc)",
		".wasm": "módulo WebAssembly (.wasm)",
	}
	if ext in known_bin_exts:
		return Finding(
			description=f"binario precompilado comiteado ({path.name})",
			severity="HIGH",
			context=f"{path.name}: {known_bin_exts[ext]} (tamaño: {size} bytes)",
		)

	# Si no es extensión de texto segura y contiene bytes nulos en el encabezado
	if ext not in safe_text_exts and b"\x00" in header:
		return Finding(
			description=f"archivo binario no identificado comiteado ({path.name})",
			severity="HIGH",
			context=f"{path.name}: archivo binario desconocido (tamaño: {size} bytes)",
		)

	return None


def analyze_patch_file(path: Path) -> list[Finding]:
	"""Escanea parches buscando código malicioso o deshabilitación de seguridad en líneas agregadas."""
	findings: list[Finding] = []
	seen: set[tuple[str, str]] = set()
	try:
		content = path.read_text(errors="replace")
	except OSError:
		return []

	for lineno, line in enumerate(content.splitlines(), 1):
		if line.startswith("+") and not line.startswith("+++"):
			code = line[1:].strip()
			if not code or code.startswith("#"):
				continue
			context = f"{path.name}:+L{lineno}: {code[:120]}"
			findings.extend(_scan_line_for_patterns(code, context, seen))

			if re.search(r"\b(ssl_verify|check_cert|verify_signature)\s*=\s*(0|false|False)\b", code, re.IGNORECASE):
				key = ("deshabilitación de verificación SSL o firma criptográfica en parche", "HIGH")
				if key not in seen:
					seen.add(key)
					findings.append(Finding(description=key[0], severity=key[1], context=context))
	return findings


def analyze_systemd_file(path: Path) -> list[Finding]:
	"""Escanea unidades systemd (.service, .timer, .socket) buscando comandos sospechosos."""
	findings: list[Finding] = []
	seen: set[tuple[str, str]] = set()
	try:
		content = path.read_text(errors="replace")
	except OSError:
		return []

	for lineno, line in enumerate(content.splitlines(), 1):
		stripped = line.strip()
		if not stripped or stripped.startswith(("#", ";")):
			continue
		context = f"{path.name}:{lineno}: {stripped[:120]}"
		findings.extend(_scan_line_for_patterns(stripped, context, seen))

		if re.match(r"^\s*Exec(Start|StartPre|StartPost|Stop|Reload)\s*=", stripped, re.IGNORECASE):
			val = stripped.split("=", 1)[1].strip()
			if re.search(r"/(tmp|var/tmp|dev/shm)/", val):
				key = ("servicio systemd ejecutando binario desde ruta temporal (/tmp, /dev/shm)", "HIGH")
				if key not in seen:
					seen.add(key)
					findings.append(Finding(description=key[0], severity=key[1], context=context))
			if re.search(r"\b(ba)?sh\s+-c\b.*(curl|wget|eval|base64|python)", val):
				key = ("servicio systemd ejecutando shell inline con descarga o eval", "CRITICAL")
				if key not in seen:
					seen.add(key)
					findings.append(Finding(description=key[0], severity=key[1], context=context))
	return findings


def analyze_desktop_file(path: Path) -> list[Finding]:
	"""Escanea archivos .desktop buscando comandos maliciosos en Exec."""
	findings: list[Finding] = []
	seen: set[tuple[str, str]] = set()
	try:
		content = path.read_text(errors="replace")
	except OSError:
		return []

	for lineno, line in enumerate(content.splitlines(), 1):
		stripped = line.strip()
		if not stripped or stripped.startswith("#"):
			continue
		context = f"{path.name}:{lineno}: {stripped[:120]}"

		if re.match(r"^\s*(Exec|TryExec)\s*=", stripped, re.IGNORECASE):
			val = stripped.split("=", 1)[1].strip()
			findings.extend(_scan_line_for_patterns(val, context, seen))
			if re.search(r"\b(ba)?sh\s+-c\b.*(curl|wget|eval|base64|python)", val):
				key = ("archivo .desktop ejecutando script inline sospechoso en Exec", "CRITICAL")
				if key not in seen:
					seen.add(key)
					findings.append(Finding(description=key[0], severity=key[1], context=context))
	return findings


def analyze_polkit_file(path: Path) -> list[Finding]:
	"""Escanea reglas polkit y sudoers buscando escalada de privilegios sin autenticación."""
	findings: list[Finding] = []
	seen: set[tuple[str, str]] = set()
	try:
		content = path.read_text(errors="replace")
	except OSError:
		return []

	for lineno, line in enumerate(content.splitlines(), 1):
		stripped = line.strip()
		if not stripped or stripped.startswith("#"):
			continue
		context = f"{path.name}:{lineno}: {stripped[:120]}"
		findings.extend(_scan_line_for_patterns(stripped, context, seen))

		if "polkit.Result.YES" in stripped:
			key = ("regla polkit otorga autorización incondicional (polkit.Result.YES)", "HIGH")
			if key not in seen:
				seen.add(key)
				findings.append(Finding(description=key[0], severity=key[1], context=context))

		if re.search(r"NOPASSWD\s*:\s*ALL", stripped):
			key = ("regla sudoers otorga acceso root total sin contraseña (NOPASSWD: ALL)", "CRITICAL")
			if key not in seen:
				seen.add(key)
				findings.append(Finding(description=key[0], severity=key[1], context=context))
	return findings


# ─── Análisis Estático ────────────────────────────────────────────────────────

_DEP_KEYWORDS = ("depends", "makedepends", "optdepends", "checkdepends")


def _scan_line_for_patterns(
	line: str,
	context: str,
	seen: set[tuple[str, str]],
	in_diff: bool = False,
) -> list[Finding]:
	"""Escanea una línea contra PATTERNS registrando hallazgos no vistos previamente."""
	matched = []
	for pattern, desc, severity in PATTERNS:
		if re.search(pattern, line, re.IGNORECASE):
			key = (desc, severity)
			if key not in seen:
				seen.add(key)
				matched.append(
					Finding(
						description=desc,
						severity=severity,
						context=context,
						in_diff=in_diff,
					)
				)
	return matched


def analyze_pkgbuild_multiline(content: str, filename: str) -> list[Finding]:
	"""
	Analiza bloques multilínea y declaraciones estructuradas en el PKGBUILD:
	- Arrays multilínea (sha256sums, source, validpgpkeys)
	- Ejecución de comandos arbitrarios en el ámbito global/raíz
	"""
	findings: list[Finding] = []
	seen: set[tuple[str, str]] = set()

	# 1. Chequeo de sumas de verificación con 'SKIP' en arrays multilínea
	for match in re.finditer(r"\b(sha\d+|md5|b2)sums\s*=\s*\((.*?)\)", content, re.DOTALL | re.IGNORECASE):
		algo = match.group(1).lower()
		body = match.group(2)
		if re.search(r"['\"]SKIP['\"]", body):
			algo_type = "sha" if "sha" in algo else algo
			desc = f"SKIP en checksum {algo_type}"
			key = (desc, "HIGH")
			if key not in seen:
				seen.add(key)
				findings.append(
					Finding(
						description=desc,
						severity="HIGH",
						context=f"{filename}: {match.group(0)[:80]}...",
					)
				)

	# 2. Chequeo de orígenes sospechosos en source=(...) multilínea
	for match in re.finditer(r"\bsource(_[a-zA-Z0-9_]+)?\s*=\s*\((.*?)\)", content, re.DOTALL | re.IGNORECASE):
		body = match.group(2)
		items = re.findall(r"['\"]?([^'\"\s\(\)]+)['\"]?", body)
		for item in items:
			if item.startswith("#"):
				continue
			# HTTP plano
			if item.startswith("http://"):
				key = ("origen HTTP plano (no HTTPS)", "MEDIUM")
				if key not in seen:
					seen.add(key)
					findings.append(Finding(description=key[0], severity=key[1], context=f"{filename}: {item[:80]}"))
			# Git sin fijar commit o tag
			elif re.match(r"^git(\+https?|\+ssh)?://[^#\s]+$", item):
				key = ("origen git: sin fijar versión", "MEDIUM")
				if key not in seen:
					seen.add(key)
					findings.append(Finding(description=key[0], severity=key[1], context=f"{filename}: {item[:80]}"))
			# IP directa
			if re.search(r"https?://\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}", item):
				key = ("origen con dirección IP directa (sospechoso)", "HIGH")
				if key not in seen:
					seen.add(key)
					findings.append(Finding(description=key[0], severity=key[1], context=f"{filename}: {item[:80]}"))
			# Acortador
			if re.search(r"https?://(bit\.ly|tinyurl\.com|t\.co|is\.gd|goo\.gl)/", item):
				key = ("origen con acortador de URL (posible redirección maliciosa)", "HIGH")
				if key not in seen:
					seen.add(key)
					findings.append(Finding(description=key[0], severity=key[1], context=f"{filename}: {item[:80]}"))
			# Webhook o pastebin
			if re.search(
				r"(discord(app)?\.com/api/webhooks|api\.telegram\.org/bot|pastebin\.com|termbin\.com|transfer\.sh|ix\.io)",
				item,
			):
				key = ("origen desde servicio de pastebin/webhook", "CRITICAL")
				if key not in seen:
					seen.add(key)
					findings.append(Finding(description=key[0], severity=key[1], context=f"{filename}: {item[:80]}"))

	# 3. validpgpkeys vacía
	if re.search(r"\bvalidpgpkeys\s*=\s*\(\s*\)", content):
		key = ("lista validpgpkeys vacía", "LOW")
		if key not in seen:
			seen.add(key)
			findings.append(Finding(description=key[0], severity=key[1], context=f"{filename}: validpgpkeys=()"))

	# 4. Comandos ejecutables en el ámbito raíz del PKGBUILD (fuera de funciones)
	brace_depth = 0
	in_paren = False
	for lineno, line in enumerate(content.splitlines(), 1):
		stripped = line.strip()
		if not stripped or stripped.startswith("#"):
			continue

		if "(" in stripped and ")" not in stripped:
			in_paren = True
		elif in_paren and ")" in stripped:
			in_paren = False
			continue

		if in_paren:
			continue

		open_braces = stripped.count("{")
		close_braces = stripped.count("}")

		if (
			brace_depth == 0
			and not open_braces
			and not bool(re.match(r"^[a-zA-Z_0-9]+(\[[^\]]*\])?(\+)?=.*", stripped))
			and not stripped.startswith(("if ", "then", "else", "elif", "fi", "case ", "esac"))
			and re.search(r"\b(curl|wget|eval|rm\s+-[rR]?[fF]?|python[23]?|bash|sh|nc|ncat|socat)\b", stripped)
		):
			key = (
				"ejecución de comando a nivel raíz en PKGBUILD (se dispara al inspeccionar el paquete)",
				"HIGH",
			)
			if key not in seen:
				seen.add(key)
				findings.append(
					Finding(
						description=key[0],
						severity=key[1],
						context=f"{filename}:{lineno}: {stripped[:120]}",
					)
				)

		brace_depth += open_braces - close_braces
		brace_depth = max(brace_depth, 0)

	return findings


def analyze_file(path: Path) -> list[Finding]:
	"""Escanea un solo archivo (PKGBUILD o auxiliar) buscando patrones sospechosos."""
	if not path.exists() or not path.is_file():
		return []

	# 1. Archivo oculto
	hidden_f = check_hidden_file(path)
	if hidden_f:
		return [hidden_f]

	# 2. Binario o blob comiteado
	blob_f = check_binary_or_suspicious_blob(path)
	if blob_f:
		return [blob_f]

	# 3. Metadatos que no requieren escaneo de patrones
	if path.name in (".SRCINFO", ".gitignore"):
		return []

	# 4. Manejo por tipo de archivo especializado
	suffix = path.suffix.lower()
	if suffix in (".patch", ".diff"):
		return analyze_patch_file(path)
	if suffix in (".service", ".timer", ".socket", ".path"):
		return analyze_systemd_file(path)
	if suffix == ".desktop":
		return analyze_desktop_file(path)
	if suffix in (".rules", ".policy") or "sudoers" in path.name.lower():
		return analyze_polkit_file(path)

	# 5. Archivos de texto/código (PKGBUILD, .install, scripts)
	findings: list[Finding] = []
	seen: set[tuple[str, str]] = set()

	try:
		content = path.read_text(errors="replace")
	except OSError:
		return []

	is_install = path.suffix == ".install" or path.name.endswith(".install")

	in_dep_array = False
	for lineno, line in enumerate(content.splitlines(), 1):
		stripped = line.strip()

		# Ignorar comentarios
		if stripped.startswith("#"):
			continue

		# Ignorar dependencias en PKGBUILD
		if any(stripped.startswith((f"{kw}=", f"{kw}+=")) for kw in _DEP_KEYWORDS):
			if "(" in stripped and ")" not in stripped:
				in_dep_array = True
				continue
			elif "(" in stripped and ")" in stripped:
				continue

		if in_dep_array:
			if ")" in stripped:
				in_dep_array = False
			continue

		context = f"{path.name}:{lineno}: {stripped[:120]}"
		line_findings = _scan_line_for_patterns(line, context, seen)

		# En scripts .install, cualquier llamada a red o comandos peligrosos que corren como root se promueven
		if is_install:
			for f in line_findings:
				if any(kw in f.description for kw in ("curl", "wget", "pip", "npm", "cargo", "origen")):
					f.severity = "CRITICAL"
					f.description = f"{f.description} (en script .install que corre como root)"

		findings.extend(line_findings)

	# 6. Si es PKGBUILD, sumar análisis multilínea y de ámbito raíz
	if path.name == "PKGBUILD":
		ml_findings = analyze_pkgbuild_multiline(content, path.name)
		for f in ml_findings:
			key = (f.description, f.severity)
			if key not in seen:
				seen.add(key)
				findings.append(f)

	return findings


def analyze_directory_files(pkg_dir: Path) -> tuple[list[Finding], list[str]]:
	"""
	Escanea todos los archivos de un paquete (PKGBUILD y no-PKGBUILD).
	Retorna (findings, scanned_relative_file_paths).
	"""
	findings: list[Finding] = []
	scanned: list[str] = []

	pkgbuild = pkg_dir / "PKGBUILD"
	if pkgbuild.exists():
		scanned.append("PKGBUILD")
		findings.extend(analyze_file(pkgbuild))

	for p in sorted(pkg_dir.rglob("*")):
		if not p.is_file():
			continue
		rel = p.relative_to(pkg_dir)
		if any(part == ".git" for part in rel.parts):
			continue
		rel_str = str(rel)
		if rel_str == "PKGBUILD":
			continue
		scanned.append(rel_str)
		findings.extend(analyze_file(p))

	return findings, scanned


def analyze_diff_additions(diff: str) -> list[Finding]:
	"""
	Escanea solo las líneas *nuevas* en el diff.
	These findings are tagged in_diff=True to indicate higher urgency —
	the attacker just introduced this code.
	"""
	added = extract_added_lines(diff)
	findings: list[Finding] = []
	seen: set[tuple[str, str]] = set()

	for line in added:
		stripped = line.strip()
		if stripped.startswith("#"):
			continue
		for pattern, desc, severity in PATTERNS:
			if re.search(pattern, line, re.IGNORECASE):
				key = (desc, severity)
				if key not in seen:
					seen.add(key)
					findings.append(
						Finding(
							description=desc,
							severity=severity,
							context=f"recién agregado: {stripped[:120]}",
							in_diff=True,
						)
					)
	return findings


def merge_findings(file_findings: list[Finding], diff_findings: list[Finding]) -> list[Finding]:
	"""Combina hallazgos de archivo y de diff, priorizando los del diff."""
	diff_keys = {(f.description, f.severity) for f in diff_findings}
	merged = list(diff_findings)
	for f in file_findings:
		if (f.description, f.severity) not in diff_keys:
			merged.append(f)
	return sorted(merged, key=lambda f: (SEVERITY_RANK[f.severity], not f.in_diff))


# ─── Auditoría por Paquete (Remoto y Local) ───────────────────────────────────


def audit_local_package(pkg_path: Path, since: str = "1 week ago") -> PackageReport:
	"""Audita un directorio o archivo local directamente sin clonar de AUR."""
	pkg_dir = pkg_path if pkg_path.is_dir() else pkg_path.parent
	pkg_name = pkg_dir.name
	report = PackageReport(name=pkg_name)

	if (pkg_dir / ".git").is_dir():
		report.recent_diff = git_log_patch(pkg_dir, since)
		report.pkgbuild_diff = report.recent_diff
		report.has_recent_changes = bool(report.recent_diff.strip())
		diff_findings = analyze_diff_additions(report.pkgbuild_diff) if report.pkgbuild_diff else []
		for added_f in extract_added_files_from_diff(report.pkgbuild_diff):
			ext = Path(added_f).suffix.lower()
			if ext in (".install", ".sh", ".bash", ".py", ".service", ".timer", ".desktop", ".rules"):
				diff_findings.append(
					Finding(
						description=f"nuevo script o servicio agregado recientemente ({added_f})",
						severity="HIGH",
						context=f"recién comiteado: {added_f}",
						in_diff=True,
					)
				)
			elif ext in (".patch", ".diff"):
				diff_findings.append(
					Finding(
						description=f"nuevo parche agregado recientemente ({added_f})",
						severity="MEDIUM",
						context=f"recién comiteado: {added_f}",
						in_diff=True,
					)
				)
	else:
		diff_findings = []

	file_findings, scanned = analyze_directory_files(pkg_dir)
	report.scanned_files = scanned
	report.findings = merge_findings(file_findings, diff_findings)

	if pkg_name.endswith("-bin"):
		for f in report.findings:
			if "SKIP" in f.description and f.severity == "HIGH":
				f.severity = "CRITICAL"
				f.description = f.description + " (paquete binario — CRÍTICO)"

	return report


def audit_package(pkg: str, audit_dir: Path, since: str) -> PackageReport:
	report = PackageReport(name=pkg)
	pkg_dir = audit_dir / pkg

	success, err = clone_or_fetch(pkg, audit_dir)
	if not success:
		report.clone_failed = True
		report.fail_reason = err
		return report

	# Historial completo de commits para la ventana de tiempo (cubre todos los archivos)
	report.recent_diff = git_log_patch(pkg_dir, since)
	report.pkgbuild_diff = report.recent_diff
	report.has_recent_changes = bool(report.recent_diff.strip())

	# Análisis estático de todos los archivos del paquete (PKGBUILD y no-PKGBUILD)
	file_findings, scanned = analyze_directory_files(pkg_dir)
	report.scanned_files = scanned

	# Análisis de diffs recientes y archivos nuevos
	diff_findings = analyze_diff_additions(report.pkgbuild_diff) if report.pkgbuild_diff else []
	for added_f in extract_added_files_from_diff(report.pkgbuild_diff):
		ext = Path(added_f).suffix.lower()
		if ext in (".install", ".sh", ".bash", ".py", ".service", ".timer", ".desktop", ".rules"):
			diff_findings.append(
				Finding(
					description=f"nuevo script o servicio agregado recientemente ({added_f})",
					severity="HIGH",
					context=f"recién comiteado: {added_f}",
					in_diff=True,
				)
			)
		elif ext in (".patch", ".diff"):
			diff_findings.append(
				Finding(
					description=f"nuevo parche agregado recientemente ({added_f})",
					severity="MEDIUM",
					context=f"recién comiteado: {added_f}",
					in_diff=True,
				)
			)

	report.findings = merge_findings(file_findings, diff_findings)

	# Paquetes binarios (-bin): promover SKIP a CRITICAL
	if pkg.endswith("-bin"):
		for f in report.findings:
			if "SKIP" in f.description and f.severity == "HIGH":
				f.severity = "CRITICAL"
				f.description = f.description + " (paquete binario — CRÍTICO)"

	# Descartar paquetes limpios para ahorrar espacio en disco
	if not report.has_recent_changes and not report.is_suspicious:
		shutil.rmtree(pkg_dir, ignore_errors=True)

	return report


# ─── Salida por Terminal (Estilo Carpincho) ───────────────────────────────────


def severity_badge(severity: str) -> str:
	color = SEVERITY_COLOR.get(severity, "")
	label = SEVERITY_LABEL.get(severity, severity)
	return colored(f"[{label}]", color)


def print_banner(since: str, workers: int):
	print(colored(CARPINCHO_ASCII, C.YELLOW, C.BOLD))
	print(colored("━" * 60, C.CYAN, C.BOLD))
	print(colored(f"  Ventana de tiempo : {since}", C.DIM))
	print(colored(f"  Hilos en paralelo : {workers}", C.DIM))


def print_section(title: str):
	print(f"\n{colored('▸ ' + title, C.BOLD, C.WHITE)}")
	print(colored("  " + "─" * 56, C.DIM))


def print_terminal_report(reports: list[PackageReport]):
	failed = [r for r in reports if r.clone_failed]
	changed = [r for r in reports if r.has_recent_changes]
	suspicious = [r for r in reports if r.is_suspicious]
	flagged = [r for r in reports if r.is_flagged]
	orphaned = [r for r in reports if r.is_orphaned]
	total_files = sum(len(r.scanned_files) for r in reports)

	print_section("RESUMEN DEL MATE")
	rows: list[tuple[str, int, str]] = [
		("Paquetes olfateados", len(reports), C.WHITE),
		("Archivos inspeccionados", total_files, C.CYAN),
		("Fallos al clonar", len(failed), C.YELLOW),
		("Cambios recientes", len(changed), C.CYAN),
		("Desactualizados", len(flagged), C.YELLOW),
		("Huerfanitos", len(orphaned), C.YELLOW),
		(
			"SOSPECHOSOS",
			len(suspicious),
			(C.RED + C.BOLD) if suspicious else C.GREEN,
		),
	]
	for label, count, color in rows:
		print(f"  {label:<28} {colored(str(count), color)}")

	if suspicious:
		print_section("DETALLE DE PAQUETES SOSPECHOSOS (PKGBUILD y no-PKGBUILD)")
		for r in sorted(suspicious, key=lambda r: SEVERITY_RANK.get(r.top_severity or "LOW", 3)):
			badges = [severity_badge(r.top_severity or "LOW")]
			if r.has_recent_changes:
				badges.append(colored("[MODIFICADO]", C.CYAN))
			if r.is_flagged:
				badges.append(colored("[DESACTUALIZADO]", C.YELLOW))
			if r.is_orphaned:
				badges.append(colored("[HUÉRFANO]", C.YELLOW))

			header = f"{' '.join(badges)} {colored(r.name, C.BOLD)}"
			print(f"\n  {header}")
			if r.scanned_files:
				non_pkgbuild = [f for f in r.scanned_files if f != "PKGBUILD"]
				if non_pkgbuild:
					print(colored(f"    Archivos auxiliares: {', '.join(non_pkgbuild)}", C.DIM))

			for f in r.findings:
				diff_tag = colored("  ← INTRODUCIDO RECIENTEMENTE", C.RED, C.BOLD) if f.in_diff else ""
				print(f"    {severity_badge(f.severity)} {f.description}{diff_tag}")
				print(colored(f"      {f.context}", C.DIM))

			if r.pkgbuild_diff:
				print(colored("\n    [ Diff de cambios recientes ]", C.CYAN, C.DIM))
				indented_diff = "\n".join("      " + line for line in colorize_diff(r.pkgbuild_diff).splitlines())
				print(indented_diff)

	if flagged or orphaned:
		print_section("ALERTAS DE ESTADO AUR")
		for r in flagged:
			ts = r.aur_meta.get("OutOfDate")
			dt = datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d") if ts else "desconocido"
			print(f"  {colored('[DESACTUALIZADO]', C.YELLOW)} {colored(r.name, C.BOLD)}  — desde {dt}")
		for r in orphaned:
			lm = r.aur_meta.get("LastModified")
			dt = datetime.fromtimestamp(lm, tz=UTC).strftime("%Y-%m-%d") if lm else "desconocido"
			print(f"  {colored('[HUÉRFANO]', C.YELLOW)} {colored(r.name, C.BOLD)}  — modificado por última vez en {dt}")

	if changed:
		print_section("MODIFICADOS RECIENTEMENTE (Sin alertas)")
		for r in changed:
			if r.is_suspicious:
				continue
			lm = r.aur_meta.get("LastModified")
			meta = (
				colored(
					f"  (AUR: {datetime.fromtimestamp(lm, tz=UTC).strftime('%Y-%m-%d')})",
					C.DIM,
				)
				if lm
				else ""
			)
			print(f"  {colored(r.name, C.BOLD)}{meta}")

	if failed:
		print_section("FALLARON AL OBTENERSE (F)")
		for r in failed:
			print(f"  {colored('✗', C.YELLOW)} {r.name}")
			if r.fail_reason:
				print(colored(f"    {r.fail_reason[:120]}", C.DIM))


# ─── Reporte en Archivo ───────────────────────────────────────────────────────


def write_report(reports: list[PackageReport], path: Path):
	if path.suffix.lower() == ".json":
		with path.open("w", encoding="utf-8") as f:
			json.dump([r.to_dict() for r in reports], f, indent=2, ensure_ascii=False)
		return

	suspicious = [r for r in reports if r.is_suspicious]
	changed = [r for r in reports if r.has_recent_changes]

	with path.open("w", encoding="utf-8") as f:
		f.write("Reporte de Auditoría de Seguridad AUR (Edición Carpincho)\n")
		f.write(f"Generado : {datetime.now(tz=UTC).isoformat()}\n")
		f.write(f"Paquetes : {len(reports)}\n")
		f.write("=" * 60 + "\n\n")

		if suspicious:
			f.write("PAQUETES SOSPECHOSOS (PKGBUILD y archivos no-PKGBUILD)\n")
			f.write("-" * 40 + "\n")
			for r in sorted(suspicious, key=lambda r: SEVERITY_RANK.get(r.top_severity or "LOW", 3)):
				f.write(f"\n[{r.top_severity}] {r.name}\n")
				flags = []
				if r.has_recent_changes:
					flags.append("MODIFICADO")
				if r.is_flagged:
					flags.append("DESACTUALIZADO")
				if r.is_orphaned:
					flags.append("HUÉRFANO")
				if flags:
					f.write(f"  Estado: {', '.join(flags)}\n")
				if r.scanned_files:
					f.write(f"  Archivos inspeccionados: {', '.join(r.scanned_files)}\n")
				for finding in r.findings:
					diff_tag = "  ← INTRODUCIDO RECIENTEMENTE" if finding.in_diff else ""
					f.write(f"  [{finding.severity}] {finding.description}{diff_tag}\n")
					f.write(f"    {finding.context}\n")
				if r.pkgbuild_diff:
					f.write("\nDiff de cambios recientes:\n")
					f.write(r.pkgbuild_diff)
				f.write("\n")

		if changed:
			f.write("\nLOG COMPLETO DE DIFFS\n")
			f.write("-" * 40 + "\n")
			for r in changed:
				f.write(f"\n{'=' * 40}\nPAQUETE: {r.name}\n{'=' * 40}\n")
				f.write(r.recent_diff)
				f.write("\n")


# ─── Punto de Entrada ─────────────────────────────────────────────────────────


def get_installed_aur_packages() -> list[str]:
	try:
		r = subprocess.run(
			["pacman", "-Qqm"],
			capture_output=True,
			text=True,
			check=False,
		)
		if r.returncode != 0:
			print(
				colored(f"Error corriendo pacman: {r.stderr.strip()}", C.RED),
				file=sys.stderr,
			)
			return []
		return r.stdout.strip().splitlines()
	except FileNotFoundError:
		print(
			colored("Error: pacman no encontrado. ¿Estás en Arch Linux che?", C.RED),
			file=sys.stderr,
		)
		return []


def main(argv: Sequence[str] | None = None) -> int:
	parser = argparse.ArgumentParser(
		description="Auditoría AUR Carpincho — busca cambios sospechosos en PKGBUILDs y archivos auxiliares de tus paquetes AUR",
		formatter_class=argparse.RawDescriptionHelpFormatter,
		epilog=__doc__,
	)
	parser.add_argument(
		"--since",
		default="1 week ago",
		help="Ventana de tiempo para el historial Git (default: '1 week ago'). "
		"Ejemplos: '2 weeks ago', '3 days ago', '2024-01-01'",
	)
	parser.add_argument(
		"--workers",
		type=int,
		default=8,
		help="Trabajadores paralelos para clonar (default: 8)",
	)
	parser.add_argument(
		"--audit-dir",
		default="/tmp/aur_audit",
		help="Directorio para guardar los repos (default: /tmp/aur_audit). "
		"Si se vuelve a correr, actualizará el repo y el árbol de trabajo.",
	)
	parser.add_argument(
		"--report",
		default="/tmp/aur_audit_report.diff",
		help="Ruta para el archivo de reporte (default: /tmp/aur_audit_report.diff o .json)",
	)
	parser.add_argument(
		"--path",
		default=None,
		help="Ruta local a un paquete o directorio con PKGBUILD para auditar directamente",
	)
	parser.add_argument(
		"--fail-on",
		choices=["CRITICAL", "HIGH", "MEDIUM", "LOW"],
		default=None,
		help="Retorna código de salida 1 si se detectan hallazgos con severidad igual o superior",
	)
	parser.add_argument(
		"--json",
		action="store_true",
		dest="json_output",
		help="Emite el reporte estructurado en formato JSON",
	)
	parser.add_argument(
		"--no-aur-api",
		action="store_true",
		help="Saltea la API de metadatos AUR (más rápido, sin internet)",
	)
	parser.add_argument(
		"packages",
		nargs="*",
		help="Paquetes específicos o rutas locales a auditar (default: todos los AUR instalados)",
	)
	args = parser.parse_args(argv)

	if not args.json_output:
		print_banner(args.since, args.workers)

	# Si se especificó --path, auditar directamente esa ruta local
	if args.path:
		local_target = Path(args.path)
		if not local_target.exists():
			print(colored(f"Error: La ruta local {args.path} no existe che.", C.RED), file=sys.stderr)
			return 1
		report = audit_local_package(local_target, since=args.since)
		reports = [report]
		if args.json_output:
			print(json.dumps([r.to_dict() for r in reports], indent=2, ensure_ascii=False))
		else:
			print_terminal_report(reports)
			write_report(reports, Path(args.report))
			print(f"\n{colored('🧉', C.GREEN)} Reporte completo para leer tranquilo → {colored(args.report, C.BOLD)}\n")

		if args.fail_on and report.top_severity and SEVERITY_RANK[report.top_severity] <= SEVERITY_RANK[args.fail_on]:
			print(
				colored(
					f"\n🚨 [¡CORTALA DE UNA!] Se encontraron alertas con severidad {report.top_severity}.",
					C.RED,
					C.BOLD,
				),
				file=sys.stderr,
			)
			return 1
		return 0

	raw_packages = args.packages or get_installed_aur_packages()
	if not raw_packages:
		print(colored("No se encontraron paquetes AUR. Todo piola.", C.YELLOW))
		return 0

	# Separar paquetes locales de paquetes remotos de AUR
	local_pkgs: list[Path] = []
	remote_pkgs: list[str] = []
	for p in raw_packages:
		candidate = Path(p)
		if candidate.is_dir() or (candidate.is_file() and candidate.name == "PKGBUILD"):
			local_pkgs.append(candidate)
		else:
			remote_pkgs.append(p)

	reports: list[PackageReport] = []

	# Auditar paquetes locales primero si los hay
	for lp in local_pkgs:
		reports.append(audit_local_package(lp, since=args.since))

	# Auditar paquetes remotos de AUR
	if remote_pkgs:
		audit_dir = Path(args.audit_dir)
		audit_dir.mkdir(parents=True, exist_ok=True)

		aur_meta: dict[str, dict] = {}
		if not args.no_aur_api:
			if not args.json_output:
				print(
					f"\n{colored('→', C.CYAN)} El carpincho está pidiendo metadatos a AUR para {len(remote_pkgs)} paquetes..."
				)
			aur_meta = fetch_aur_metadata(remote_pkgs)

		if not args.json_output:
			print(
				colored(
					f"\n→ Auditando {len(remote_pkgs)} paquetes con {args.workers} patitas (workers)...\n",
					C.CYAN,
				)
			)

		with ThreadPoolExecutor(max_workers=args.workers) as executor:
			futures = {executor.submit(audit_package, pkg, audit_dir, args.since): pkg for pkg in remote_pkgs}
			for i, future in enumerate(as_completed(futures), 1):
				pkg = futures[future]
				try:
					report = future.result()
					report.aur_meta = aur_meta.get(pkg, {})
					reports.append(report)

					if not args.json_output:
						if report.clone_failed:
							status = colored("[😿 FALLO]", C.YELLOW)
						elif report.is_suspicious:
							status = severity_badge(report.top_severity or "LOW")
						elif report.is_flagged or report.is_orphaned:
							status = colored("[📜 INFO]", C.YELLOW)
						elif report.has_recent_changes:
							status = colored("[👀 OJO]", C.CYAN)
						else:
							status = colored("[🧉 PIOLA]", C.GREEN)

						aux_info = f" ({len(report.scanned_files)} archivos)" if report.scanned_files else ""
						print(f"  [{i:3d}/{len(remote_pkgs)}] {status} {pkg}{aux_info}")
				except Exception as exc:  # noqa: BLE001
					reports.append(PackageReport(name=pkg, clone_failed=True, fail_reason=str(exc)))
					if not args.json_output:
						print(f"  [{i:3d}/{len(remote_pkgs)}] {colored('[ERROR]', C.RED)} {pkg}: {exc}")

	if args.json_output:
		print(json.dumps([r.to_dict() for r in reports], indent=2, ensure_ascii=False))
	else:
		print_terminal_report(reports)
		report_file = Path(args.report)
		write_report(reports, report_file)
		print(
			f"\n{colored('🧉', C.GREEN)} Reporte completo para leer tranquilo → {colored(str(report_file), C.BOLD)}\n"
		)

	if args.fail_on:
		target_rank = SEVERITY_RANK[args.fail_on]
		has_violation = any(r.top_severity and SEVERITY_RANK[r.top_severity] <= target_rank for r in reports)
		if has_violation:
			print(
				colored(
					f"\n🚨 [¡CORTALA DE UNA!] Se detectaron paquetes sospechosos con severidad igual o superior a {args.fail_on}.",
					C.RED,
					C.BOLD,
				),
				file=sys.stderr,
			)
			return 1

	return 0


if __name__ == "__main__":
	sys.exit(main())
