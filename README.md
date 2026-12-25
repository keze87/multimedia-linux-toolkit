# 🧰 Multimedia & System CLI Toolkit

Colección de utilidades de escritorio (**PyQt6**) y línea de comandos (**Python 3.11+**) para análisis acústico de audio, gestión de bibliotecas musicales, reproducción remota con MPV, auditoría de seguridad en Arch Linux (AUR) y automatización de escritorio.

![Captura de Spectogram (Multimedia Linux Toolkit)](docs/screenshot.png)

## 📦 Herramientas incluidas

| Herramienta | Tipo | Descripción |
| :--- | :--- | :--- |
| `spectogram.py` | GUI (PyQt6) | Analizador espectral de audio, métricas LUFS/RMS/True Peak y plataforma de pruebas ciegas **ABX**. |
| `art.py` | GUI (PyQt6) | Buscador y gestor de carátulas HD con incrustación de tags. |
| `musictom4a.py` | GUI (PyQt6) | Conversor por lotes a M4A/AAC preservando metadatos, carátulas y letras sincronizadas. |
| `audiodiff.py` | CLI | Comparador acústico y detector de duplicados mediante huellas tiempo-frecuencia (Haitsma-Kalker / Chromaprint). |
| `mpv.py` | CLI | Navegador interactivo en terminal para streaming remoto desde servidores **Dufs** hacia **MPV**. |
| `auditor_aur_carpincho.py` | CLI | Auditor de seguridad para paquetes de **AUR** (Arch Linux) frente a riesgos de cadena de suministro. |
| `wallhaven.py` | CLI / Daemon | Rotador automático de fondos de pantalla desde Wallhaven con clima y lista negra. |
| `servers.html` | Web | Dashboard estático para monitorear los servicios del ecosistema en puertos `17290–17298`. |

## ⚙️ Configuración portable

Todas las utilidades usan `carpincho_paths.py` para resolver `~/.config/carpincho/` en Linux (`%APPDATA%\carpincho\` en Windows) o `CARPINCHO_CONFIG_DIR`:

- `mpv.py`: lee `mpv.json` (plantilla en [`mpv.example.json`](mpv.example.json)).
- `wallhaven.py`: lee `wallhaven.json` (plantilla en [`wallhaven.example.json`](wallhaven.example.json)).

## 🚀 Instalación y pruebas

```bash
pip install -r requirements.txt
pytest
```

### Dependencias del sistema (binarios externos)

Según las herramientas que uses, necesitás tener en el `PATH`:

- **`ffmpeg` y `ffprobe`**: requeridos por `spectogram.py`, `audiodiff.py`, `musictom4a.py` y `art.py`.
- **`fpcalc`** (`chromaprint`): requerido por `musictom4a.py` y opcional en `audiodiff.py` / `art.py` (AcoustID).
- **`mpv`** (o `vlc`): requerido por `mpv.py`.
- **`magick` / `convert`** (ImageMagick) y un gestor de fondos (`feh`, `swaybg`, `plasma-apply-wallpaperimage`, `gsettings`): requeridos por `wallhaven.py`.
- **`git`** (y `pacman` en Arch Linux si se auditan paquetes instalados): requerido por `auditor_aur_carpincho.py`.

### Dependencias Python opcionales

- `pyacoustid`: reconocimiento de huellas acústicas en `art.py`.
- `pydbus`: integración MPRIS en escritorio Linux para `art.py`.

---

## 🤖 Metodología de desarrollo

El código de este proyecto fue generado con asistencia de inteligencia artificial, bajo dirección humana continua en arquitectura, diseño de producto y revisión técnica. No se trata de generación sin control.

---

## 📜 Atribuciones y Licencias de Terceros

Este proyecto se distribuye bajo licencia [MIT](LICENSE).
