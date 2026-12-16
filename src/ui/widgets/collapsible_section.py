# -*- coding: utf-8 -*-
"""
CollapsibleSection: painel expansível/recolhível leve com badge de resumo ativo
para reduzir a poluição visual sem esconder opções avançadas ativas.
"""

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget


class CollapsibleSection(QFrame):
    toggled = pyqtSignal(bool)

    def __init__(self, title, expanded=False, parent=None):
        super().__init__(parent)
        self._title = title
        self._expanded = bool(expanded)

        self.setFrameShape(QFrame.StyledPanel)
        self.setObjectName("collapsible_section")
        self.setStyleSheet("""
            #collapsible_section {
                border: 1px solid rgba(148, 163, 184, 0.35);
                border-radius: 6px;
            }
        """)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        header = QWidget()
        header.setCursor(Qt.PointingHandCursor)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(8, 6, 8, 6)
        header_layout.setSpacing(6)

        self.btn_toggle = QPushButton()
        self.btn_toggle.setCheckable(True)
        self.btn_toggle.setChecked(self._expanded)
        self.btn_toggle.setFlat(True)
        self.btn_toggle.setCursor(Qt.PointingHandCursor)
        self.btn_toggle.setStyleSheet("""
            QPushButton {
                text-align: left;
                font-weight: bold;
                font-size: 12px;
                border: none;
                padding: 2px 0px;
                background: transparent;
            }
        """)
        self.btn_toggle.clicked.connect(self._on_toggle_clicked)
        header_layout.addWidget(self.btn_toggle, stretch=1)

        self.lbl_summary = QLabel("")
        self.lbl_summary.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.lbl_summary.setStyleSheet("font-size: 11px; color: #64748B;")
        header_layout.addWidget(self.lbl_summary)

        outer.addWidget(header)

        self.content_widget = QWidget()
        self.content_layout = QVBoxLayout(self.content_widget)
        self.content_layout.setContentsMargins(10, 4, 10, 10)
        self.content_layout.setSpacing(6)
        self.content_widget.setVisible(self._expanded)
        outer.addWidget(self.content_widget)

        self._update_arrow()

    def _update_arrow(self):
        arrow = "▾" if self._expanded else "▸"
        self.btn_toggle.setText(f"{arrow}  {self._title}")

    def _on_toggle_clicked(self, checked):
        self.set_expanded(checked)

    def set_expanded(self, expanded):
        expanded = bool(expanded)
        self._expanded = expanded
        self.btn_toggle.blockSignals(True)
        self.btn_toggle.setChecked(expanded)
        self.btn_toggle.blockSignals(False)
        self.content_widget.setVisible(expanded)
        self._update_arrow()
        self.toggled.emit(expanded)

    def is_expanded(self):
        return self._expanded

    def set_summary(self, text, highlighted=False):
        self.lbl_summary.setText(text or "")
        if highlighted and text:
            self.lbl_summary.setStyleSheet(
                "font-size: 10px; font-weight: bold; color: #0F766E; "
                "background-color: rgba(15, 118, 110, 0.12); "
                "border: 1px solid rgba(15, 118, 110, 0.30); "
                "border-radius: 4px; padding: 1px 6px;"
            )
        else:
            self.lbl_summary.setStyleSheet("font-size: 11px; color: #64748B; padding: 1px 2px;")
