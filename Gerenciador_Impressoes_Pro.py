#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gerenciador de Impressões Pro
Entrypoint do aplicativo.

Inicializa o runtime Qt, configura atributos High-DPI,
carrega a janela principal modular e despacha a execução.
"""

import sys
import os

# Adiciona o diretório raiz ao sys.path para importações absolutas do pacote src
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QApplication

# Aliases de compatibilidade para módulos legados
from src.config import (
    CURRENT_VERSION, SETTINGS_DIR, LOGS_DIR, SETTINGS_FILE, HISTORY_FILE,
    load_settings, save_settings, load_history, save_history_entry, clear_history,
    get_all_presets, BUILTIN_PRESETS, get_clean_host_env, logger
)
from src.core.geometry import parse_page_range, fit_page_to_orientation_and_scale
from src.core.layout import (
    apply_nup_to_pages, apply_poster_to_pages, apply_mirror_to_pages,
    apply_cut_marks_to_page, apply_cut_marks_to_pages
)
from src.core.raster import convert_to_pdf_via_libreoffice, rasterize_pdf_to_images_pdf
from src.cups.discovery import get_system_printers, is_monochrome_printer
from src.cups.ppd import (
    get_printer_trays, get_printer_qualities, get_printer_media_types, get_printer_speeds,
    map_media_type_to_ipp
)
from src.workers.printer_loader import PrinterLoaderThread
from src.workers.preview_worker import PreviewWorkerThread
from src.workers.print_worker import PrintWorkerThread, BatchPrintWorkerThread
from src.workers.updater_worker import UpdateCheckerThread, UpdateDownloadThread
from src.ui.widgets.drop_zone import DropZoneFrame
from src.ui.widgets.collapsible_section import CollapsibleSection
from src.ui.dialogs import (
    HistoryDialog, SettingsDialog, ServerManagerDialog, PrinterInstallerDialog,
    QueueDialog, AboutDialog, ShortcutsDialog
)
from src.ui.main_window import PrintManagerApp


def _resolve_desktop_file_name():
    """
    Resolve o app_id (.desktop sem extensão) para o compositor Wayland / KDE Plasma
    associar corretamente o ícone da janela e agrupar no ícone fixado da barra de tarefas.
    """
    default_id = "gerenciador-impressoes"
    if not sys.platform.startswith("linux"):
        return default_id

    apps_dir = os.path.expanduser("~/.local/share/applications")
    appimage_path = os.environ.get("APPIMAGE", "")
    if os.path.isdir(apps_dir):
        ail_match = ""
        try:
            for fn in sorted(os.listdir(apps_dir)):
                if fn.startswith("appimagekit_") and fn.endswith(".desktop"):
                    full = os.path.join(apps_dir, fn)
                    with open(full, "r", encoding="utf-8", errors="ignore") as f:
                        content = f.read()
                    if (appimage_path and appimage_path in content) or "gerenciador-impressoes" in content.lower():
                        ail_match = fn[:-8]
                        if appimage_path and appimage_path in content:
                            return ail_match
        except Exception:
            pass
        if appimage_path and ail_match:
            return ail_match
        if os.path.exists(os.path.join(apps_dir, f"{default_id}.desktop")):
            return default_id
        if ail_match:
            return ail_match
    return default_id


def _find_app_icon():
    for base in (getattr(sys, "_MEIPASS", None), PROJECT_ROOT, os.getcwd()):
        if base:
            candidate = os.path.join(base, "icon.png")
            if os.path.exists(candidate):
                return candidate
    return ""


def main():
    logger.info("Iniciando Gerenciador de Impressões Pro %s", CURRENT_VERSION)

    # Configurações de High-DPI para telas 2K/4K
    if hasattr(Qt, 'AA_EnableHighDpiScaling'):
        QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    if hasattr(Qt, 'AA_UseHighDpiPixmaps'):
        QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)

    app = QApplication(sys.argv)
    app.setApplicationName("gerenciador-impressoes")
    app.setApplicationDisplayName("Gerenciador de Impressões Pro")
    if hasattr(app, "setDesktopFileName"):
        app.setDesktopFileName(_resolve_desktop_file_name())

    icon_path = _find_app_icon()
    if icon_path:
        app.setWindowIcon(QIcon(icon_path))

    window = PrintManagerApp()

    # Abrir 1 ou vários documentos diretamente se passados por argumento (ex: botão direito -> 'Abrir com...')
    cli_files = [arg for arg in sys.argv[1:] if os.path.isfile(arg)]
    if cli_files:
        window.load_selected_files(cli_files, replace=True)

    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
