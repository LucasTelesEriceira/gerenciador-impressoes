# -*- coding: utf-8 -*-
"""
Utilitário de ícones nativos Qt/Freedesktop com fallback QStyle.
Evita que emojis Unicode (CBDT/CBLC) sejam exibidos como quadradinhos (tofu) no Qt 5.
"""

from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QApplication, QStyle


def get_ui_icon(theme_names, fallback_sp=None):
    """
    Retorna o primeiro QIcon encontrado no tema do sistema (ex.: Breeze/Papirus)
    ou faz fallback para um QStyle.StandardPixmap quando indisponível (ex.: Windows).
    """
    if isinstance(theme_names, str):
        theme_names = [theme_names]

    for name in theme_names or ():
        if not name:
            continue
        icon = QIcon.fromTheme(name)
        if not icon.isNull():
            return icon

    if fallback_sp is not None:
        app = QApplication.instance()
        if app is not None and app.style() is not None:
            return app.style().standardIcon(fallback_sp)

    return QIcon()


def apply_button_icon(button, theme_names, fallback_sp=None):
    """Aplica um ícone nativo ao botão somente se encontrado."""
    icon = get_ui_icon(theme_names, fallback_sp=fallback_sp)
    if not icon.isNull():
        button.setIcon(icon)
    return button
