# -*- coding: utf-8 -*-
"""
QueueDialog for Gerenciador de Impressões Pro.
Inspects and manages CUPS print queue jobs (lpstat -o / -W completed, hold/resume, cancel, cancel all).
"""

import subprocess
import logging
from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QComboBox,
    QCheckBox, QTableWidget, QTableWidgetItem, QHeaderView, QMessageBox, QStyle
)

from src.config import get_clean_host_env
from src.ui.widgets.icons import apply_button_icon

logger = logging.getLogger("GerenciadorImpressaoPro.QueueDialog")


class QueueDialog(QDialog):
    def __init__(self, main_app, parent=None):
        super().__init__(parent)
        self.main_app = main_app
        self.setWindowTitle("Fila de Impressão CUPS")
        self.resize(780, 460)

        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(3000)
        self.refresh_timer.timeout.connect(self.load_queue)

        layout = QVBoxLayout()
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        # Barra superior: Servidor ativo + Filtros + Auto-refresh
        top_bar = QHBoxLayout()
        top_bar.setSpacing(8)

        self.lbl_server_info = QLabel("")
        self.lbl_server_info.setStyleSheet("font-size: 11px; color: #64748B; font-weight: bold;")
        top_bar.addWidget(self.lbl_server_info)
        top_bar.addStretch()

        top_bar.addWidget(QLabel("Impressora:"))
        self.cb_printer_filter = QComboBox()
        self.cb_printer_filter.setMinimumWidth(160)
        self.cb_printer_filter.addItem("Todas as Impressoras")
        if hasattr(main_app, "cb_printers"):
            for i in range(main_app.cb_printers.count()):
                p = main_app.cb_printers.itemText(i)
                if p and p != "Salvar como PDF":
                    self.cb_printer_filter.addItem(p)
        self.cb_printer_filter.currentIndexChanged.connect(self.load_queue)
        top_bar.addWidget(self.cb_printer_filter)

        top_bar.addWidget(QLabel("Exibir:"))
        self.cb_status_filter = QComboBox()
        self.cb_status_filter.addItems(["Trabalhos Ativos", "Concluídos Recentes"])
        self.cb_status_filter.currentIndexChanged.connect(self._on_status_filter_changed)
        top_bar.addWidget(self.cb_status_filter)

        self.chk_auto_refresh = QCheckBox("Auto (3s)")
        self.chk_auto_refresh.setToolTip("Atualiza a fila automaticamente a cada 3 segundos.")
        self.chk_auto_refresh.stateChanged.connect(self._on_auto_refresh_toggled)
        top_bar.addWidget(self.chk_auto_refresh)

        layout.addLayout(top_bar)

        # Tabela de Jobs
        self.table = QTableWidget()
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(["ID do Job", "Impressora", "Usuário", "Tamanho", "Data / Status"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        layout.addWidget(self.table)

        # Rodapé de contagem + ações
        self.lbl_summary = QLabel("0 trabalho(s) na fila.")
        self.lbl_summary.setStyleSheet("font-size: 11px; color: #64748B;")
        layout.addWidget(self.lbl_summary)

        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(6)

        self.btn_refresh = QPushButton("Atualizar")
        apply_button_icon(self.btn_refresh, ["view-refresh"], QStyle.SP_BrowserReload)
        self.btn_refresh.setCursor(Qt.PointingHandCursor)
        self.btn_refresh.clicked.connect(self.load_queue)
        btn_layout.addWidget(self.btn_refresh)

        self.btn_hold_job = QPushButton("Pausar")
        apply_button_icon(self.btn_hold_job, ["media-playback-pause"], QStyle.SP_MediaPause)
        self.btn_hold_job.setToolTip("Coloca o trabalho selecionado em espera (hold).")
        self.btn_hold_job.setCursor(Qt.PointingHandCursor)
        self.btn_hold_job.clicked.connect(lambda: self._change_job_hold(hold=True))
        btn_layout.addWidget(self.btn_hold_job)

        self.btn_resume_job = QPushButton("Retomar")
        apply_button_icon(self.btn_resume_job, ["media-playback-start"], QStyle.SP_MediaPlay)
        self.btn_resume_job.setToolTip("Libera um trabalho pausado para impressão (resume).")
        self.btn_resume_job.setCursor(Qt.PointingHandCursor)
        self.btn_resume_job.clicked.connect(lambda: self._change_job_hold(hold=False))
        btn_layout.addWidget(self.btn_resume_job)

        self.btn_cancel_job = QPushButton("Cancelar Selecionado")
        apply_button_icon(self.btn_cancel_job, ["process-stop", "dialog-cancel"], QStyle.SP_DialogCancelButton)
        self.btn_cancel_job.setCursor(Qt.PointingHandCursor)
        self.btn_cancel_job.setStyleSheet("background-color: #DC2626; color: white; font-weight: bold; padding: 5px 10px; border-radius: 4px;")
        self.btn_cancel_job.clicked.connect(self.cancel_selected_job)
        btn_layout.addWidget(self.btn_cancel_job)

        self.btn_cancel_all = QPushButton("Cancelar Todos")
        apply_button_icon(self.btn_cancel_all, ["edit-delete", "user-trash"], QStyle.SP_TrashIcon)
        self.btn_cancel_all.setToolTip("Cancela todos os trabalhos pendentes da impressora filtrada (ou de todas).")
        self.btn_cancel_all.setCursor(Qt.PointingHandCursor)
        self.btn_cancel_all.setStyleSheet("color: #DC2626; border: 1px solid #DC2626; font-weight: bold; padding: 5px 8px; border-radius: 4px;")
        self.btn_cancel_all.clicked.connect(self.cancel_all_jobs)
        btn_layout.addWidget(self.btn_cancel_all)

        btn_layout.addStretch()
        btn_close = QPushButton("Fechar")
        btn_close.clicked.connect(self.accept)
        btn_layout.addWidget(btn_close)

        layout.addLayout(btn_layout)
        self.setLayout(layout)
        self.load_queue()

    def _effective_cups_server(self):
        if hasattr(self.main_app, "get_effective_cups_server"):
            return self.main_app.get_effective_cups_server()
        server = self.main_app.settings.get("cups_server", "").strip() if hasattr(self.main_app, "settings") else ""
        port = self.main_app.settings.get("cups_port", 631) if hasattr(self.main_app, "settings") else 631
        if server:
            return f"{server}:{port}" if ":" not in server else server
        return ""

    def _cups_env_and_host_args(self):
        env = get_clean_host_env()
        target = self._effective_cups_server()
        if target:
            env["CUPS_SERVER"] = target
            return env, ["-h", target], target
        env.pop("CUPS_SERVER", None)
        return env, [], ""

    def _on_auto_refresh_toggled(self, state):
        if state == Qt.Checked:
            self.refresh_timer.start()
        else:
            self.refresh_timer.stop()

    def _on_status_filter_changed(self):
        is_completed = (self.cb_status_filter.currentIndex() == 1)
        for btn in (self.btn_hold_job, self.btn_resume_job, self.btn_cancel_job, self.btn_cancel_all):
            btn.setEnabled(not is_completed)
        self.load_queue()

    def load_queue(self):
        self.table.setRowCount(0)
        env, host_args, target = self._cups_env_and_host_args()
        self.lbl_server_info.setText(f"CUPS: {target}" if target else "CUPS: Local")

        is_completed = (self.cb_status_filter.currentIndex() == 1)
        printer_filter = self.cb_printer_filter.currentText()
        filter_queue = "" if printer_filter == "Todas as Impressoras" else printer_filter

        cmd = ["lpstat"] + host_args
        if is_completed:
            cmd.extend(["-W", "completed"])
        cmd.append("-o")
        if filter_queue:
            cmd.append(filter_queue)

        try:
            output = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL, env=env, timeout=3.0).strip()
        except Exception as e:
            logger.debug("Falha ao ler fila de impressão: %s", e)
            self.lbl_summary.setText("Não foi possível consultar a fila CUPS no momento.")
            return

        if not output:
            label = "concluído(s)" if is_completed else "ativo(s)"
            self.lbl_summary.setText(f"0 trabalho(s) {label}.")
            return

        rows_parsed = []
        lines = output.splitlines()
        if is_completed:
            lines = list(reversed(lines))[:50]

        for line in lines:
            parts = line.split()
            if len(parts) >= 4:
                job_id = parts[0]
                user = parts[1]
                size = parts[2]
                date_str = " ".join(parts[3:])
                printer = job_id.rsplit("-", 1)[0] if "-" in job_id else job_id
                if filter_queue and printer != filter_queue:
                    continue
                rows_parsed.append((job_id, printer, user, size, date_str))

        self.table.setRowCount(len(rows_parsed))
        for row, (job_id, printer, user, size, date_str) in enumerate(rows_parsed):
            self.table.setItem(row, 0, QTableWidgetItem(job_id))
            self.table.setItem(row, 1, QTableWidgetItem(printer))
            self.table.setItem(row, 2, QTableWidgetItem(user))
            self.table.setItem(row, 3, QTableWidgetItem(size))
            self.table.setItem(row, 4, QTableWidgetItem(date_str))

        label = "concluído(s) recente(s)" if is_completed else "ativo(s) na fila"
        self.lbl_summary.setText(f"{len(rows_parsed)} trabalho(s) {label}.")

    def _selected_job_id(self):
        selected = self.table.selectedItems()
        if not selected:
            QMessageBox.warning(self, "Aviso", "Selecione um trabalho na tabela primeiro.")
            return None
        row = selected[0].row()
        item = self.table.item(row, 0)
        return item.text() if item else None

    def _change_job_hold(self, hold=True):
        job_id = self._selected_job_id()
        if not job_id:
            return
        env, host_args, _ = self._cups_env_and_host_args()
        action = "hold" if hold else "resume"
        action_pt = "pausado" if hold else "retomado"
        try:
            cmd = ["lp"] + host_args + ["-i", job_id, "-H", action]
            subprocess.check_call(cmd, stderr=subprocess.DEVNULL, env=env, timeout=4.0)
            QMessageBox.information(self, "Fila de Impressão", f"Trabalho '{job_id}' {action_pt} com sucesso.")
            self.load_queue()
        except Exception as e:
            logger.error("Erro ao executar %s no job %s: %s", action, job_id, e)
            QMessageBox.critical(self, "Erro", f"Não foi possível alterar o trabalho '{job_id}':\n{str(e)}")

    def cancel_selected_job(self):
        job_id = self._selected_job_id()
        if not job_id:
            return

        reply = QMessageBox.question(
            self, "Cancelar Trabalho", f"Deseja realmente cancelar o trabalho '{job_id}'?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes
        )
        if reply == QMessageBox.Yes:
            env, host_args, _ = self._cups_env_and_host_args()
            try:
                cmd = ["cancel"] + host_args + [job_id]
                subprocess.check_call(cmd, stderr=subprocess.DEVNULL, env=env, timeout=4.0)
                QMessageBox.information(self, "Sucesso", f"Trabalho '{job_id}' cancelado com sucesso!")
                self.load_queue()
            except Exception as e:
                logger.error("Erro ao cancelar job %s: %s", job_id, e)
                QMessageBox.critical(self, "Erro", f"Falha ao cancelar trabalho:\n{str(e)}")

    def cancel_all_jobs(self):
        printer_filter = self.cb_printer_filter.currentText()
        target_queue = "" if printer_filter == "Todas as Impressoras" else printer_filter
        scope_txt = f"da impressora '{target_queue}'" if target_queue else "de TODAS as impressoras"

        reply = QMessageBox.question(
            self,
            "Cancelar Todos os Trabalhos",
            f"Deseja realmente cancelar TODOS os trabalhos ativos {scope_txt}?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return

        env, host_args, _ = self._cups_env_and_host_args()
        try:
            cmd = ["cancel"] + host_args + ["-a"]
            if target_queue:
                cmd.append(target_queue)
            subprocess.check_call(cmd, stderr=subprocess.DEVNULL, env=env, timeout=5.0)
            QMessageBox.information(self, "Sucesso", f"Todos os trabalhos {scope_txt} foram cancelados.")
            self.load_queue()
        except Exception as e:
            logger.error("Erro ao cancelar todos os jobs (%s): %s", scope_txt, e)
            QMessageBox.critical(self, "Erro", f"Falha ao cancelar trabalhos:\n{str(e)}")

    def _stop_timer(self):
        if self.refresh_timer.isActive():
            self.refresh_timer.stop()

    def accept(self):
        self._stop_timer()
        super().accept()

    def reject(self):
        self._stop_timer()
        super().reject()

    def closeEvent(self, event):
        self._stop_timer()
        super().closeEvent(event)
