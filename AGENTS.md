# Development Guidelines — Multimedia & System CLI Toolkit

## 🎯 Target Platforms & Distribution

- **First-Class Targets**: Linux (`x86_64`), with cross-platform XDG/Windows path helpers (`carpincho_paths.py`).

---

## 🧉 Identity & Tone

- User-facing logs, CLI wizards, and GUI copy embrace an authentic, friendly Argentine tone (_"ojo al piojo"_, _"joyita"_, _"cortala de una"_, _"más manija"_).
- Internal code remains clean, modular, and strongly typed.
- Every script must have a header comment/docstring explaining what it does and how to use it.
- Every comment must be in Argentine Spanish.
- Carpincho-inspired warm amber/stone colorscheme.
- Conventional commits with title AND body in Argentine Spanish (friendly Argentine tone); never add `Co-Authored-By` or AI attribution.

---

## 🏗️ Architecture & Technical Overview

Standalone PyQt6 desktop utilities and Python CLI tools sharing portable XDG/Windows config resolution (`carpincho_paths.py`).

- **Audio & Media GUI (PyQt6)**:
  - `spectogram.py`: spectral audio analyzer (LUFS/RMS/True Peak) + double-blind ABX listening test.
  - `art.py`: high-res album cover scraper (Deezer, iTunes, Spotify) + tag embedding + MPRIS.
  - `musictom4a.py`: batch audio converter to M4A/AAC preserving metadata, covers, and lyrics.
- **CLI & System Utilities**:
  - `audiodiff.py`: acoustic duplicate detector (Haitsma-Kalker / Chromaprint).
  - `mpv.py`: interactive Dufs-to-MPV streaming browser (reads `~/.config/carpincho/mpv.json`).
  - `play_ass.py`: recursive video + `.ass` subtitle playlist launcher for MPV.
  - `auditor_aur_carpincho.py`: Arch Linux AUR PKGBUILD & supply-chain security auditor.
  - `wallhaven.py`: Wallhaven wallpaper rotation daemon with weather overlay (reads `~/.config/carpincho/wallhaven.json`).
  - `servers.html`: static service status dashboard (ports `17290–17298`).

---

## ✅ Mandatory Verification & Quality Standards

Whenever changes are made to Python code, **always** execute the complete quality suite before finalizing:

1. **Formatting**: `ruff format .`
2. **Linting**: `ruff check .`
3. **Compilation**: `python3 -m compileall -q .`
4. **Testing**: `QT_QPA_PLATFORM=offscreen pytest`
5. **Commit**: After completing and verifying each change, create a conventional commit with both title and body in Argentine Spanish (friendly Argentine tone); never add `Co-Authored-By` or AI attribution.

### Force TDD

Whenever changes are about to be made, first create the tests, make sure they fail, and then start implementing the changes.
