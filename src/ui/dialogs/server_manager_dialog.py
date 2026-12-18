# -*- coding: utf-8 -*-
"""
ServerManagerDialog (Central do Servidor CUPS e Instalador de Drivers).
Cobre administração do servidor local (#2), tabela interativa de filas,
boas práticas (retry-job / MaxClients), assistente de instalação/reinstalação
individual e em lote com pkexec único (#1), ajustes PPD e logs/spool (#3).
"""

import html
import os
import re
import sys
import tempfile
import subprocess

from PyQt5.QtCore import QProcess, Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import (
    QApplication, QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QGroupBox, QFormLayout,
    QLabel, QLineEdit, QPushButton, QTextEdit, QTabWidget, QTableWidget,
    QTableWidgetItem, QHeaderView, QWidget, QFileDialog, QMessageBox,
    QComboBox, QCheckBox, QScrollArea, QFrame, QStyle
)

from src.config import load_settings, get_clean_host_env, logger
from src.cups.admin import (
    get_cups_server_diagnostics,
    list_local_queues_detailed,
    get_active_jobs_for_queue,
    discover_available_devices,
    list_available_drivers,
    test_printer_endpoint,
    validate_queue_name,
    build_best_practices_script,
    build_queue_action_script,
    build_install_batch_script,
    read_cups_error_log,
    get_cups_spool_info,
    build_cleanup_spool_script,
)
from src.cups.maintenance import send_cups_test_page
from src.ui.widgets.icons import get_ui_icon, apply_button_icon


class ServerStatusThread(QThread):
    finished_status = pyqtSignal(dict, list)

    def run(self):
        diag = get_cups_server_diagnostics()
        queues = list_local_queues_detailed(diag=diag)
        self.finished_status.emit(diag, queues)


class DeviceDiscoveryThread(QThread):
    finished_discovery = pyqtSignal(list)

    def run(self):
        devices = discover_available_devices(timeout=18.0)
        self.finished_discovery.emit(devices)


class DriverListThread(QThread):
    finished_drivers = pyqtSignal(list)

    def run(self):
        drivers = list_available_drivers(timeout=35.0)
        self.finished_drivers.emit(drivers)


class EndpointTestThread(QThread):
    finished_test = pyqtSignal(bool, str, str)

    def __init__(self, uri_or_ip):
        super().__init__()
        self.uri_or_ip = uri_or_ip

    def run(self):
        ok, msg, norm_uri = test_printer_endpoint(self.uri_or_ip, timeout=2.0)
        self.finished_test.emit(ok, msg, norm_uri)


class LogsSpoolThread(QThread):
    finished_logs_spool = pyqtSignal(dict, dict)

    def __init__(self, max_lines=200, level_filter="ALL"):
        super().__init__()
        self.max_lines = max_lines
        self.level_filter = level_filter

    def run(self):
        log_data = read_cups_error_log(max_lines=self.max_lines, level_filter=self.level_filter)
        spool_data = get_cups_spool_info()
        self.finished_logs_spool.emit(log_data, spool_data)


class ServerManagerDialog(QDialog):
    def __init__(self, main_app, parent=None):
        super().__init__(parent)
        self.main_app = main_app
        if hasattr(main_app, "settings"):
            self.settings = main_app.settings
        else:
            self.settings = main_app if isinstance(main_app, dict) else load_settings()

        self.setWindowTitle("Central do Servidor CUPS e Instalador de Drivers")
        self.resize(880, 650)

        self.batch_process = None
        self._batch_script_tmp = ""
        self._status_thread = None
        self._discovery_thread = None
        self._driver_thread = None
        self._endpoint_thread = None
        self._logs_thread = None
        self._drivers_loaded_once = False
        self._logs_loaded_once = False

        self.local_queues = []
        self.server_diag = {}
        self.last_log_data = {}
        self.last_spool_data = {}
        self.all_drivers = [("everywhere", "IPP Everywhere / Driverless (Recomendado para rede moderna)")]
        self.install_queue = []
        self._custom_ppd_path = ""

        main_layout = QVBoxLayout()
        main_layout.setContentsMargins(14, 14, 14, 14)
        main_layout.setSpacing(10)

        self.tabs = QTabWidget()
        self._build_tab_server()
        self._build_tab_installer()
        self._build_tab_ppd()
        self._build_tab_logs_spool()
        main_layout.addWidget(self.tabs)

        btn_close = QPushButton("Fechar")
        btn_close.clicked.connect(self.accept)
        main_layout.addWidget(btn_close)

        self.setLayout(main_layout)

        # Carregamento assíncrono para abrir a janela instantaneamente
        self.tabs.currentChanged.connect(self._on_tab_changed)
        QTimer.singleShot(30, self.check_local_server_status)
        if sys.platform.startswith("linux"):
            QTimer.singleShot(100, self.load_local_ppd_printers)

    # =========================================================================
    # ABA 1: Servidor CUPS Local + Tabela Interativa de Filas + Boas Práticas (#2)
    # =========================================================================
    def _build_tab_server(self):
        tab_server = QWidget()
        layout_server = QVBoxLayout(tab_server)
        layout_server.setSpacing(10)

        # Grupo de Status e Diagnóstico do Servidor
        group_status = QGroupBox("Estado dos Serviços e Diagnóstico do Servidor CUPS")
        grid_status = QGridLayout(group_status)
        grid_status.setHorizontalSpacing(14)
        grid_status.setVerticalSpacing(6)

        self.lbl_cups_service = QLabel("Consultando...")
        self.lbl_avahi_service = QLabel("Consultando...")
        self.lbl_sharing_status = QLabel("Consultando...")
        self.lbl_policy_status = QLabel("Consultando...")
        self.lbl_maxclients_status = QLabel("Consultando...")
        self.lbl_debug_status = QLabel("Consultando...")

        grid_status.addWidget(QLabel("<b>CUPS (cups.service):</b>"), 0, 0)
        grid_status.addWidget(self.lbl_cups_service, 0, 1)
        grid_status.addWidget(QLabel("<b>ErrorPolicy Global:</b>"), 0, 2)
        grid_status.addWidget(self.lbl_policy_status, 0, 3)

        grid_status.addWidget(QLabel("<b>Avahi (mDNS):</b>"), 1, 0)
        grid_status.addWidget(self.lbl_avahi_service, 1, 1)
        grid_status.addWidget(QLabel("<b>MaxClients:</b>"), 1, 2)
        grid_status.addWidget(self.lbl_maxclients_status, 1, 3)

        grid_status.addWidget(QLabel("<b>Compartilhamento Rede:</b>"), 2, 0)
        grid_status.addWidget(self.lbl_sharing_status, 2, 1)
        grid_status.addWidget(QLabel("<b>Log de Debug:</b>"), 2, 2)
        grid_status.addWidget(self.lbl_debug_status, 2, 3)

        grid_status.setColumnStretch(1, 1)
        grid_status.setColumnStretch(3, 1)

        self.lbl_best_practices_hint = QLabel("")
        self.lbl_best_practices_hint.setWordWrap(True)
        self.lbl_best_practices_hint.setStyleSheet("font-size: 11px; padding: 4px 6px; border-radius: 4px;")
        grid_status.addWidget(self.lbl_best_practices_hint, 3, 0, 1, 4)

        layout_server.addWidget(group_status)

        # Grupo de Ações Globais do Servidor
        group_actions = QGroupBox("Ações Administrativas do Servidor (Requer Administrador)")
        btns_admin_layout = QHBoxLayout(group_actions)
        btns_admin_layout.setSpacing(6)

        self.btn_refresh_status = QPushButton("Atualizar")
        apply_button_icon(self.btn_refresh_status, ["view-refresh"], QStyle.SP_BrowserReload)
        self.btn_refresh_status.clicked.connect(self.check_local_server_status)
        btns_admin_layout.addWidget(self.btn_refresh_status)

        self.btn_best_practices = QPushButton("Aplicar Boas Práticas")
        apply_button_icon(self.btn_best_practices, ["security-high", "dialog-ok-apply"], QStyle.SP_DialogApplyButton)
        self.btn_best_practices.setToolTip(
            "Configura ErrorPolicy=retry-job global e em todas as filas, MaxClients=500 e desativa DebugLogging."
        )
        self.btn_best_practices.setStyleSheet(
            "background-color: #0F766E; color: white; font-weight: bold; padding: 6px 10px; border-radius: 4px;"
        )
        self.btn_best_practices.clicked.connect(self.apply_best_practices)
        btns_admin_layout.addWidget(self.btn_best_practices)

        self.btn_enable_server = QPushButton("Ativar Modo Servidor")
        apply_button_icon(self.btn_enable_server, ["network-server", "network-workgroup"], QStyle.SP_DriveNetIcon)
        self.btn_enable_server.setStyleSheet(
            "background-color: #2563EB; color: white; font-weight: bold; padding: 6px 10px; border-radius: 4px;"
        )
        self.btn_enable_server.clicked.connect(self.enable_network_server)
        btns_admin_layout.addWidget(self.btn_enable_server)

        self.btn_restart_services = QPushButton("Reiniciar CUPS")
        apply_button_icon(self.btn_restart_services, ["view-refresh", "system-reboot"], QStyle.SP_BrowserReload)
        self.btn_restart_services.clicked.connect(self.restart_cups_services)
        btns_admin_layout.addWidget(self.btn_restart_services)

        self.btn_disable_server = QPushButton("Apenas Local")
        apply_button_icon(self.btn_disable_server, ["network-disconnect", "object-locked"], QStyle.SP_DialogCancelButton)
        self.btn_disable_server.clicked.connect(self.disable_network_server)
        btns_admin_layout.addWidget(self.btn_disable_server)

        self.btn_open_logs_tab = QPushButton("Logs e Spool...")
        apply_button_icon(self.btn_open_logs_tab, ["text-x-generic", "document-properties"], QStyle.SP_FileDialogContentsView)
        self.btn_open_logs_tab.setToolTip("Abrir visualizador de /var/log/cups/error_log e limpeza de spool/jobs antigos.")
        self.btn_open_logs_tab.clicked.connect(self.open_logs_spool_tab)
        btns_admin_layout.addWidget(self.btn_open_logs_tab)

        layout_server.addWidget(group_actions)

        # Tabela Interativa de Filas Locais
        group_printers = QGroupBox("Filas de Impressão Locais Instaladas")
        layout_printers = QVBoxLayout(group_printers)
        layout_printers.setSpacing(6)

        self.tbl_local_queues = QTableWidget()
        self.tbl_local_queues.setColumnCount(6)
        self.tbl_local_queues.setHorizontalHeaderLabels([
            "Fila", "Estado", "Aceitando", "ErrorPolicy", "Compartilhada", "Conexão (URI)"
        ])
        self.tbl_local_queues.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.tbl_local_queues.horizontalHeader().setSectionResizeMode(0, QHeaderView.Interactive)
        self.tbl_local_queues.setColumnWidth(0, 200)
        self.tbl_local_queues.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        self.tbl_local_queues.setSelectionBehavior(QTableWidget.SelectRows)
        self.tbl_local_queues.setSelectionMode(QTableWidget.SingleSelection)
        self.tbl_local_queues.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl_local_queues.itemSelectionChanged.connect(self._update_queue_action_buttons)
        layout_printers.addWidget(self.tbl_local_queues)

        q_actions_row = QHBoxLayout()
        q_actions_row.setSpacing(6)

        self.btn_q_pause_resume = QPushButton("Pausar / Retomar")
        apply_button_icon(self.btn_q_pause_resume, ["media-playback-start", "media-playback-pause"], QStyle.SP_MediaPlay)
        self.btn_q_pause_resume.clicked.connect(self.toggle_selected_queue_pause)
        q_actions_row.addWidget(self.btn_q_pause_resume)

        self.btn_q_retry = QPushButton("Aplicar retry-job")
        apply_button_icon(self.btn_q_retry, ["dialog-ok-apply"], QStyle.SP_DialogApplyButton)
        self.btn_q_retry.clicked.connect(lambda: self._run_selected_queue_action("retry_job", "Aplicar ErrorPolicy=retry-job"))
        q_actions_row.addWidget(self.btn_q_retry)

        self.btn_q_default = QPushButton("Definir Padrão")
        apply_button_icon(self.btn_q_default, ["favorites", "emblem-default"], QStyle.SP_DialogYesButton)
        self.btn_q_default.clicked.connect(lambda: self._run_selected_queue_action("set_default", "Definir Fila Padrão"))
        q_actions_row.addWidget(self.btn_q_default)

        self.btn_q_web = QPushButton("Painel Web")
        apply_button_icon(self.btn_q_web, ["applications-internet", "globe"], QStyle.SP_DriveNetIcon)
        self.btn_q_web.clicked.connect(self.open_selected_queue_web)
        q_actions_row.addWidget(self.btn_q_web)

        self.btn_q_reinstall = QPushButton("Reinstalar...")
        apply_button_icon(self.btn_q_reinstall, ["view-refresh", "system-software-install"], QStyle.SP_BrowserReload)
        self.btn_q_reinstall.setStyleSheet("color: #0284C7; border: 1px solid #0284C7; font-weight: bold; padding: 4px 8px; border-radius: 4px;")
        self.btn_q_reinstall.clicked.connect(self.prefill_reinstall_from_selected)
        q_actions_row.addWidget(self.btn_q_reinstall)

        self.btn_q_remove = QPushButton("Remover")
        apply_button_icon(self.btn_q_remove, ["edit-delete", "user-trash"], QStyle.SP_TrashIcon)
        self.btn_q_remove.setStyleSheet("color: #DC2626; border: 1px solid #DC2626; font-weight: bold; padding: 4px 8px; border-radius: 4px;")
        self.btn_q_remove.clicked.connect(self.remove_selected_queue)
        q_actions_row.addWidget(self.btn_q_remove)

        q_actions_row.addStretch()
        layout_printers.addLayout(q_actions_row)
        layout_server.addWidget(group_printers, stretch=1)

        self.tabs.addTab(
            tab_server,
            get_ui_icon(["network-server", "computer"], QStyle.SP_ComputerIcon),
            "Servidor CUPS Local",
        )

    # =========================================================================
    # ABA 2: Assistente de Instalação, Reinstalação e Lote Sequencial (#1)
    # =========================================================================
    def _build_tab_installer(self):
        tab_inst = QWidget()
        layout_inst = QVBoxLayout(tab_inst)
        layout_inst.setSpacing(8)

        if not sys.platform.startswith("linux"):
            lbl_win = QLabel(
                "<h3>Gerenciamento no Windows</h3>"
                "<p>A instalação e reinstalação direta de filas CUPS via <code>lpadmin</code> / <code>pkexec</code> "
                "é exclusiva para Linux.</p>"
            )
            lbl_win.setWordWrap(True)
            layout_inst.addWidget(lbl_win)
            layout_inst.addStretch()
            self.tabs.addTab(
                tab_inst,
                get_ui_icon(["printer", "list-add"], QStyle.SP_FileDialogNewFolder),
                "Instalar / Reinstalar",
            )
            return

        # Formulário de cadastro / reinstalação
        group_form = QGroupBox("Configurar Impressora (Nova ou Reinstalação)")
        form = QFormLayout(group_form)
        form.setVerticalSpacing(6)
        form.setHorizontalSpacing(10)

        # Descoberta de dispositivos na rede e USB
        disc_row = QHBoxLayout()
        disc_row.setSpacing(6)
        self.cb_discovered_devices = QComboBox()
        self.cb_discovered_devices.addItem("Clique em 'Procurar' ou informe IP/URI manualmente abaixo", "")
        self.cb_discovered_devices.currentIndexChanged.connect(self._on_discovered_device_selected)
        disc_row.addWidget(self.cb_discovered_devices, stretch=1)

        self.btn_discover_devices = QPushButton("Procurar na Rede e USB")
        apply_button_icon(self.btn_discover_devices, ["edit-find", "network-workgroup"], QStyle.SP_DriveNetIcon)
        self.btn_discover_devices.clicked.connect(self.discover_devices_async)
        disc_row.addWidget(self.btn_discover_devices)
        form.addRow("Descoberta:", disc_row)

        # Nome da fila + Descrição
        name_row = QHBoxLayout()
        name_row.setSpacing(6)
        self.txt_inst_queue = QLineEdit()
        self.txt_inst_queue.setPlaceholderText("Ex: EPSON_SECRETARIA (sem espaços)")
        name_row.addWidget(self.txt_inst_queue, stretch=1)

        name_row.addWidget(QLabel("Descrição:"))
        self.txt_inst_desc = QLineEdit()
        self.txt_inst_desc.setPlaceholderText("Opcional (ex: Epson L4260 Sala 1)")
        name_row.addWidget(self.txt_inst_desc, stretch=1)
        form.addRow("Nome da Fila:", name_row)

        # URI / IP + Testar conexão
        uri_row = QHBoxLayout()
        uri_row.setSpacing(6)
        self.txt_inst_uri = QLineEdit()
        self.txt_inst_uri.setPlaceholderText("Ex: 192.168.1.20 ou ipp://192.168.1.20/ipp/print ou socket://192.168.1.5:9100")
        uri_row.addWidget(self.txt_inst_uri, stretch=1)

        self.btn_test_endpoint = QPushButton("Testar Conexão")
        apply_button_icon(self.btn_test_endpoint, ["network-connect", "edit-find"], QStyle.SP_DialogApplyButton)
        self.btn_test_endpoint.clicked.connect(self.test_endpoint_async)
        uri_row.addWidget(self.btn_test_endpoint)
        form.addRow("IP ou URI:", uri_row)

        # Driver / PPD + filtro + arquivo PPD local
        drv_col = QVBoxLayout()
        drv_col.setSpacing(4)

        drv_filter_row = QHBoxLayout()
        drv_filter_row.setSpacing(6)
        self.txt_driver_filter = QLineEdit()
        self.txt_driver_filter.setPlaceholderText("Filtrar drivers instalados (ex: Epson L4260, Canon GX7000, Brother)...")
        self.txt_driver_filter.textChanged.connect(self._filter_drivers_combo)
        drv_filter_row.addWidget(self.txt_driver_filter, stretch=1)

        self.btn_browse_ppd = QPushButton("Arquivo .ppd...")
        apply_button_icon(self.btn_browse_ppd, ["document-open"], QStyle.SP_DirOpenIcon)
        self.btn_browse_ppd.clicked.connect(self.browse_local_ppd)
        drv_filter_row.addWidget(self.btn_browse_ppd)
        drv_col.addLayout(drv_filter_row)

        self.cb_inst_driver = QComboBox()
        self.cb_inst_driver.addItem("IPP Everywhere / Driverless (Recomendado para rede moderna)", "everywhere")
        drv_col.addWidget(self.cb_inst_driver)
        form.addRow("Driver / PPD:", drv_col)

        # Opções padrão seguras
        opts_row = QHBoxLayout()
        opts_row.setSpacing(12)
        self.chk_inst_retry = QCheckBox("ErrorPolicy=retry-job")
        self.chk_inst_retry.setChecked(True)
        self.chk_inst_retry.setToolTip("Evita que a fila pause e peça senha sudo em quedas momentâneas.")
        opts_row.addWidget(self.chk_inst_retry)

        self.chk_inst_shared = QCheckBox("Compartilhar na rede")
        self.chk_inst_shared.setChecked(True)
        opts_row.addWidget(self.chk_inst_shared)

        self.chk_inst_reinstall = QCheckBox("Reinstalar se já existir (com backup do PPD)")
        self.chk_inst_reinstall.setChecked(False)
        opts_row.addWidget(self.chk_inst_reinstall)
        opts_row.addStretch()
        form.addRow("Opções:", opts_row)

        # Botões do formulário
        form_btns = QHBoxLayout()
        form_btns.setSpacing(8)
        self.btn_add_to_batch = QPushButton("Adicionar à Fila de Instalação")
        apply_button_icon(self.btn_add_to_batch, ["list-add"], QStyle.SP_FileDialogNewFolder)
        self.btn_add_to_batch.clicked.connect(self.add_current_to_install_queue)
        form_btns.addWidget(self.btn_add_to_batch)

        self.btn_install_single = QPushButton("Instalar / Reinstalar Agora")
        apply_button_icon(self.btn_install_single, ["system-run", "dialog-ok-apply"], QStyle.SP_DialogApplyButton)
        self.btn_install_single.setStyleSheet(
            "background-color: #0284C7; color: white; font-weight: bold; padding: 5px 12px; border-radius: 4px;"
        )
        self.btn_install_single.clicked.connect(self.install_single_now)
        form_btns.addWidget(self.btn_install_single)
        form_btns.addStretch()
        form.addRow("", form_btns)

        layout_inst.addWidget(group_form)

        # Tabela de Lote Sequencial (1 único pkexec para N impressoras)
        group_batch = QGroupBox("Fila de Instalação em Sequência (1 única autenticação de administrador)")
        batch_layout = QVBoxLayout(group_batch)
        batch_layout.setSpacing(6)

        self.tbl_install_queue = QTableWidget()
        self.tbl_install_queue.setColumnCount(5)
        self.tbl_install_queue.setHorizontalHeaderLabels(["Fila", "Modo", "URI", "Driver", "Status"])
        self.tbl_install_queue.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.tbl_install_queue.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.tbl_install_queue.setSelectionBehavior(QTableWidget.SelectRows)
        self.tbl_install_queue.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl_install_queue.setMinimumHeight(110)
        batch_layout.addWidget(self.tbl_install_queue)

        batch_ctrl = QHBoxLayout()
        batch_ctrl.setSpacing(6)

        btn_b_rem = QPushButton("Remover Item")
        apply_button_icon(btn_b_rem, ["edit-delete"], QStyle.SP_TrashIcon)
        btn_b_rem.clicked.connect(self.remove_install_queue_item)
        batch_ctrl.addWidget(btn_b_rem)

        btn_b_clear = QPushButton("Limpar Lista")
        btn_b_clear.clicked.connect(self.clear_install_queue)
        batch_ctrl.addWidget(btn_b_clear)

        self.chk_continue_on_err = QCheckBox("Continuar lote se alguma falhar")
        self.chk_continue_on_err.setChecked(True)
        batch_ctrl.addWidget(self.chk_continue_on_err)

        batch_ctrl.addStretch()

        self.btn_run_batch_install = QPushButton("Instalar Todas em Sequência")
        apply_button_icon(self.btn_run_batch_install, ["system-run", "media-playback-start"], QStyle.SP_MediaPlay)
        self.btn_run_batch_install.setStyleSheet(
            "background-color: #10B981; color: white; font-weight: bold; padding: 6px 12px; border-radius: 4px;"
        )
        self.btn_run_batch_install.clicked.connect(self.run_install_queue)
        batch_ctrl.addWidget(self.btn_run_batch_install)
        batch_layout.addLayout(batch_ctrl)

        self.log_batch = QTextEdit()
        self.log_batch.setReadOnly(True)
        self.log_batch.setMaximumHeight(88)
        self.log_batch.setStyleSheet(
            "background-color: #0F172A; color: #38BDF8; font-family: monospace; font-size: 11px; border-radius: 4px;"
        )
        self.log_batch.setPlaceholderText("Saída detalhada da instalação aparecerá aqui...")
        batch_layout.addWidget(self.log_batch)

        layout_inst.addWidget(group_batch, stretch=1)

        self.tabs.addTab(
            tab_inst,
            get_ui_icon(["printer", "list-add"], QStyle.SP_FileDialogNewFolder),
            "Instalar / Reinstalar",
        )

    # =========================================================================
    # ABA 3: Ajustes de PPD e Drivers
    # =========================================================================
    def _build_tab_ppd(self):
        tab_ppd = QWidget()
        layout_ppd = QVBoxLayout(tab_ppd)
        layout_ppd.setSpacing(10)

        if sys.platform.startswith("linux"):
            ppd_info = QLabel(
                "<b>Ajustes Avançados de Drivers e Arquivos PPD:</b><br>"
                "Drivers de impressoras no Linux frequentemente omitem diretivas essenciais ou vêm com opções de fábrica desligadas. "
                "Aqui você ajusta a <b>rotação do verso no duplex</b>, elimina páginas em branco extras e desbloqueia gavetas opcionais."
            )
            ppd_info.setWordWrap(True)
            ppd_info.setStyleSheet("border: 1px solid #94A3B8; padding: 10px; border-radius: 6px;")
            layout_ppd.addWidget(ppd_info)

            group_select_queue = QGroupBox("Selecione a Impressora Local")
            layout_select_queue = QHBoxLayout(group_select_queue)
            layout_select_queue.setSpacing(10)

            self.cb_ppd_printers = QComboBox()
            self.cb_ppd_printers.currentIndexChanged.connect(self.on_ppd_printer_changed)
            layout_select_queue.addWidget(self.cb_ppd_printers, stretch=1)

            btn_refresh_ppds = QPushButton("Recarregar Filas")
            apply_button_icon(btn_refresh_ppds, ["view-refresh"], QStyle.SP_BrowserReload)
            btn_refresh_ppds.clicked.connect(self.load_local_ppd_printers)
            layout_select_queue.addWidget(btn_refresh_ppds)
            layout_ppd.addWidget(group_select_queue)

            scroll_ppd = QScrollArea()
            scroll_ppd.setWidgetResizable(True)
            scroll_ppd.setFrameShape(QFrame.NoFrame)

            content_ppd = QWidget()
            layout_opts_ppd = QVBoxLayout(content_ppd)
            layout_opts_ppd.setSpacing(10)

            group_tweaks = QGroupBox("Otimizações e Correções Disponíveis")
            grid_tweaks = QGridLayout(group_tweaks)
            grid_tweaks.setHorizontalSpacing(18)
            grid_tweaks.setVerticalSpacing(10)
            grid_tweaks.setColumnStretch(0, 1)

            self.chk_opt_backside = QCheckBox("Inverter Rotação do Verso Duplex (*cupsBackSide: Rotated)")
            self.chk_opt_backside.setToolTip("Aplica rotação de 180° automática na face do verso pelo filtro pdftopdf.")
            self.lbl_status_backside = QLabel("Verificando...")
            self.lbl_status_backside.setStyleSheet("font-weight: bold;")
            grid_tweaks.addWidget(self.chk_opt_backside, 0, 0, Qt.AlignLeft | Qt.AlignVCenter)
            grid_tweaks.addWidget(self.lbl_status_backside, 0, 1, Qt.AlignLeft | Qt.AlignVCenter)

            self.chk_opt_evenduplex = QCheckBox("Evitar Folha em Branco no Duplex (*cupsEvenDuplex: True)")
            self.lbl_status_evenduplex = QLabel("Verificando...")
            self.lbl_status_evenduplex.setStyleSheet("font-weight: bold;")
            grid_tweaks.addWidget(self.chk_opt_evenduplex, 1, 0, Qt.AlignLeft | Qt.AlignVCenter)
            grid_tweaks.addWidget(self.lbl_status_evenduplex, 1, 1, Qt.AlignLeft | Qt.AlignVCenter)

            self.chk_opt_installed_duplex = QCheckBox("Habilitar Unidade Duplex de Hardware (InstalledDuplex=True)")
            self.lbl_status_installed_duplex = QLabel("Verificando...")
            self.lbl_status_installed_duplex.setStyleSheet("font-weight: bold;")
            grid_tweaks.addWidget(self.chk_opt_installed_duplex, 2, 0, Qt.AlignLeft | Qt.AlignVCenter)
            grid_tweaks.addWidget(self.lbl_status_installed_duplex, 2, 1, Qt.AlignLeft | Qt.AlignVCenter)

            self.chk_opt_lower_tray = QCheckBox("Habilitar Bandeja Inferior / Gaveta 2 (LowerTray=Installed)")
            self.lbl_status_lower_tray = QLabel("Verificando...")
            self.lbl_status_lower_tray.setStyleSheet("font-weight: bold;")
            grid_tweaks.addWidget(self.chk_opt_lower_tray, 3, 0, Qt.AlignLeft | Qt.AlignVCenter)
            grid_tweaks.addWidget(self.lbl_status_lower_tray, 3, 1, Qt.AlignLeft | Qt.AlignVCenter)

            self.chk_opt_default_duplex = QCheckBox("Definir Duplex (Borda Longa) como Padrão de Fábrica")
            self.lbl_status_default_duplex = QLabel("Verificando...")
            self.lbl_status_default_duplex.setStyleSheet("font-weight: bold;")
            grid_tweaks.addWidget(self.chk_opt_default_duplex, 4, 0, Qt.AlignLeft | Qt.AlignVCenter)
            grid_tweaks.addWidget(self.lbl_status_default_duplex, 4, 1, Qt.AlignLeft | Qt.AlignVCenter)

            layout_opts_ppd.addWidget(group_tweaks)

            self.btn_apply_ppd_tweaks = QPushButton("Aplicar Otimizações Selecionadas (Requer Administrador)")
            apply_button_icon(self.btn_apply_ppd_tweaks, ["dialog-ok-apply", "system-run"], QStyle.SP_DialogApplyButton)
            self.btn_apply_ppd_tweaks.setStyleSheet(
                "background-color: #0284C7; color: white; font-weight: bold; padding: 10px; border-radius: 6px; font-size: 13px;"
            )
            self.btn_apply_ppd_tweaks.clicked.connect(self.apply_ppd_tweaks)
            layout_opts_ppd.addWidget(self.btn_apply_ppd_tweaks)

            self.lbl_ppd_action_status = QLabel("")
            self.lbl_ppd_action_status.setAlignment(Qt.AlignCenter)
            self.lbl_ppd_action_status.setStyleSheet("font-weight: bold; color: #059669;")
            layout_opts_ppd.addWidget(self.lbl_ppd_action_status)

            layout_opts_ppd.addStretch()
            scroll_ppd.setWidget(content_ppd)
            layout_ppd.addWidget(scroll_ppd)
        else:
            win_notice_ppd = QLabel(
                "<h3>Gerenciamento no Windows</h3>"
                "<p>A edição direta de arquivos PPD e comandos de driver CUPS é exclusiva para Linux.</p>"
            )
            win_notice_ppd.setWordWrap(True)
            layout_ppd.addWidget(win_notice_ppd)
            layout_ppd.addStretch()

        self.tabs.addTab(
            tab_ppd,
            get_ui_icon(["configure", "preferences-system"], QStyle.SP_FileDialogDetailedView),
            "Ajustes de PPD e Drivers",
        )

    # =========================================================================
    # ABA 5: Diagnóstico Rápido — Logs do CUPS (error_log) e Spool (#3)
    # =========================================================================
    def _build_tab_logs_spool(self):
        self.tab_logs = QWidget()
        layout_logs = QVBoxLayout(self.tab_logs)
        layout_logs.setSpacing(10)

        if not sys.platform.startswith("linux"):
            win_notice = QLabel(
                "<h3>Logs e Spool do CUPS</h3>"
                "<p>O visualizador de <code>/var/log/cups/error_log</code> e limpeza de "
                "<code>/var/spool/cups</code> está disponível apenas no Linux.</p>"
            )
            win_notice.setWordWrap(True)
            layout_logs.addWidget(win_notice)
            layout_logs.addStretch()
            self.tabs.addTab(
                self.tab_logs,
                get_ui_icon(["text-x-generic", "document-properties"], QStyle.SP_FileDialogContentsView),
                "Logs e Spool",
            )
            return

        # Grupo 1: Spool e Jobs Antigos
        group_spool = QGroupBox("Spool do CUPS (/var/spool/cups) e Jobs Antigos")
        spool_layout = QHBoxLayout(group_spool)
        spool_layout.setSpacing(10)

        self.lbl_spool_summary = QLabel("Clique em 'Recarregar' ou aguarde a leitura do spool...")
        self.lbl_spool_summary.setWordWrap(True)
        spool_layout.addWidget(self.lbl_spool_summary, stretch=1)

        self.btn_clean_spool = QPushButton("Limpar Jobs Concluídos / Spool")
        apply_button_icon(self.btn_clean_spool, ["edit-clear-all", "edit-delete"], QStyle.SP_TrashIcon)
        self.btn_clean_spool.setToolTip(
            "Remove arquivos de dados de jobs antigos concluídos no spool do CUPS (requer administrador)."
        )
        self.btn_clean_spool.setStyleSheet(
            "background-color: #B45309; color: white; font-weight: bold; padding: 6px 10px; border-radius: 4px;"
        )
        self.btn_clean_spool.clicked.connect(self.cleanup_cups_spool)
        spool_layout.addWidget(self.btn_clean_spool)

        layout_logs.addWidget(group_spool)

        # Grupo 2: Visualizador de error_log
        group_log = QGroupBox("Visualizador Rápido de Logs do CUPS (/var/log/cups/error_log)")
        log_layout = QVBoxLayout(group_log)
        log_layout.setSpacing(8)

        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(6)

        ctrl_row.addWidget(QLabel("Nível:"))
        self.cb_log_level = QComboBox()
        self.cb_log_level.addItem("Todos os níveis", "ALL")
        self.cb_log_level.addItem("Erros e Avisos (E + W)", "WARNINGS")
        self.cb_log_level.addItem("Apenas Erros (E)", "ERRORS")
        self.cb_log_level.currentIndexChanged.connect(self.refresh_logs_and_spool)
        ctrl_row.addWidget(self.cb_log_level)

        ctrl_row.addWidget(QLabel("Últimas:"))
        self.cb_log_lines = QComboBox()
        for n in (100, 200, 500):
            self.cb_log_lines.addItem(f"{n} linhas", n)
        self.cb_log_lines.setCurrentIndex(1)
        self.cb_log_lines.currentIndexChanged.connect(self.refresh_logs_and_spool)
        ctrl_row.addWidget(self.cb_log_lines)

        self.txt_log_search = QLineEdit()
        self.txt_log_search.setPlaceholderText("Filtrar texto no log (ex.: nome da fila, filter, timeout)...")
        self.txt_log_search.textChanged.connect(self._render_log_viewer)
        ctrl_row.addWidget(self.txt_log_search, stretch=1)

        self.btn_reload_logs = QPushButton("Recarregar")
        apply_button_icon(self.btn_reload_logs, ["view-refresh"], QStyle.SP_BrowserReload)
        self.btn_reload_logs.clicked.connect(self.refresh_logs_and_spool)
        ctrl_row.addWidget(self.btn_reload_logs)
        log_layout.addLayout(ctrl_row)

        self.lbl_log_meta = QLabel("Aguardando leitura do log...")
        self.lbl_log_meta.setStyleSheet("font-size: 11px; color: #64748B;")
        log_layout.addWidget(self.lbl_log_meta)

        self.txt_error_log = QTextEdit()
        self.txt_error_log.setReadOnly(True)
        self.txt_error_log.setStyleSheet(
            "background-color: #0F172A; color: #E2E8F0; font-family: monospace; font-size: 11px; border-radius: 4px;"
        )
        self.txt_error_log.setPlaceholderText("As linhas do error_log do CUPS aparecerão aqui...")
        log_layout.addWidget(self.txt_error_log, stretch=1)

        export_row = QHBoxLayout()
        export_row.setSpacing(8)
        self.btn_copy_diag = QPushButton("Copiar Diagnóstico")
        apply_button_icon(self.btn_copy_diag, ["edit-copy"], QStyle.SP_DialogSaveButton)
        self.btn_copy_diag.clicked.connect(self.copy_diagnostic_report)
        export_row.addWidget(self.btn_copy_diag)

        self.btn_export_diag = QPushButton("Exportar Diagnóstico (.txt)...")
        apply_button_icon(self.btn_export_diag, ["document-save"], QStyle.SP_DialogSaveButton)
        self.btn_export_diag.clicked.connect(self.export_diagnostic_report)
        export_row.addWidget(self.btn_export_diag)
        export_row.addStretch()
        log_layout.addLayout(export_row)

        layout_logs.addWidget(group_log, stretch=1)

        self.tabs.addTab(
            self.tab_logs,
            get_ui_icon(["text-x-generic", "document-properties"], QStyle.SP_FileDialogContentsView),
            "Logs e Spool",
        )

    # =========================================================================
    # Métodos da Aba 1 — Servidor CUPS Local e Tabela de Filas (#2)
    # =========================================================================
    def open_logs_spool_tab(self):
        if hasattr(self, "tab_logs"):
            self.tabs.setCurrentWidget(self.tab_logs)

    def _on_tab_changed(self, idx):
        # Carrega catálogo completo de drivers (lpinfo -m) apenas sob demanda na Aba 2
        if idx == 1 and sys.platform.startswith("linux") and not self._drivers_loaded_once:
            self.load_drivers_async()
        # Carrega logs e spool sob demanda ao abrir a Aba 5
        if hasattr(self, "tab_logs") and idx == self.tabs.indexOf(self.tab_logs) and sys.platform.startswith("linux"):
            if not self._logs_loaded_once:
                self.refresh_logs_and_spool()

    def check_local_server_status(self):
        if not sys.platform.startswith("linux"):
            for lbl in (
                self.lbl_cups_service, self.lbl_avahi_service, self.lbl_sharing_status,
                self.lbl_policy_status, self.lbl_maxclients_status, self.lbl_debug_status,
            ):
                lbl.setText("Não aplicável (Windows)")
            return

        if self._status_thread and self._status_thread.isRunning():
            return

        self.lbl_best_practices_hint.setText("Consultando servidor CUPS local e filas...")
        self._status_thread = ServerStatusThread()
        self._status_thread.finished_status.connect(self._apply_local_server_status)
        self._status_thread.start()

    def _apply_local_server_status(self, diag, queues):
        self.server_diag = diag

        if diag["cups_status"] == "active":
            self.lbl_cups_service.setText("<span style='color:#10B981'>●</span> <b>Ativo</b>")
        else:
            self.lbl_cups_service.setText(f"<span style='color:#EF4444'>●</span> <b>{diag['cups_status'].capitalize()}</b>")

        if diag["avahi_status"] == "active":
            self.lbl_avahi_service.setText("<span style='color:#10B981'>●</span> <b>Ativo</b>")
        else:
            self.lbl_avahi_service.setText(f"<span style='color:#94A3B8'>●</span> <b>{diag['avahi_status'].capitalize()}</b>")

        if diag["share_printers"] and diag["remote_any"]:
            self.lbl_sharing_status.setText("<span style='color:#10B981'>●</span> <b>Ativado (Rede)</b>")
        else:
            self.lbl_sharing_status.setText("<span style='color:#94A3B8'>●</span> <b>Apenas Local</b>")

        pol = diag["error_policy"]
        if pol == "retry-job":
            self.lbl_policy_status.setText("<span style='color:#10B981'>●</span> <b>retry-job</b>")
        else:
            self.lbl_policy_status.setText(f"<span style='color:#F59E0B'>●</span> <b>{pol}</b>")

        mc = diag["max_clients"]
        mc_color = "#10B981" if mc >= 500 else "#F59E0B"
        mc_note = "" if diag["max_clients_explicit"] else " (padrão)"
        self.lbl_maxclients_status.setText(f"<span style='color:{mc_color}'>●</span> <b>{mc}</b>{mc_note}")

        if diag["debug_logging"]:
            self.lbl_debug_status.setText("<span style='color:#F59E0B'>●</span> <b>Ativado (verboso)</b>")
        else:
            self.lbl_debug_status.setText("<span style='color:#10B981'>●</span> <b>Desativado</b>")

        if diag["issues"]:
            self.lbl_best_practices_hint.setText("Recomendações pendentes: " + " · ".join(diag["issues"]))
            self.lbl_best_practices_hint.setStyleSheet(
                "font-size: 11px; color: #B45309; background-color: rgba(245, 158, 11, 0.12); "
                "border: 1px solid rgba(245, 158, 11, 0.35); border-radius: 4px; padding: 5px 8px;"
            )
        else:
            self.lbl_best_practices_hint.setText(
                "Servidor otimizado: ErrorPolicy=retry-job, MaxClients adequado e DebugLogging desligado."
            )
            self.lbl_best_practices_hint.setStyleSheet(
                "font-size: 11px; color: #047857; background-color: rgba(16, 185, 129, 0.10); "
                "border: 1px solid rgba(16, 185, 129, 0.30); border-radius: 4px; padding: 5px 8px;"
            )

        # Popula tabela interativa de filas locais
        self.local_queues = list(queues)
        self.tbl_local_queues.setRowCount(len(self.local_queues))
        for row, q in enumerate(self.local_queues):
            name_disp = f"★ {q['name']}" if q["is_default"] else q["name"]
            st_item = QTableWidgetItem(q["state_label"])
            acc_item = QTableWidgetItem("Sim" if q["accepting"] else "Não")
            pol_item = QTableWidgetItem(q["error_policy"])
            sh_item = QTableWidgetItem("Sim" if q["shared"] else "Não")
            uri_item = QTableWidgetItem(q["device_uri"] or "-")
            uri_item.setToolTip(q["model"] or q["device_uri"])

            self.tbl_local_queues.setItem(row, 0, QTableWidgetItem(name_disp))
            self.tbl_local_queues.setItem(row, 1, st_item)
            self.tbl_local_queues.setItem(row, 2, acc_item)
            self.tbl_local_queues.setItem(row, 3, pol_item)
            self.tbl_local_queues.setItem(row, 4, sh_item)
            self.tbl_local_queues.setItem(row, 5, uri_item)

        self._update_queue_action_buttons()

    def _get_selected_queue_info(self):
        row = self.tbl_local_queues.currentRow()
        if 0 <= row < len(self.local_queues):
            return self.local_queues[row]
        return None

    def _update_queue_action_buttons(self):
        q = self._get_selected_queue_info()
        has_q = q is not None
        for btn in (
            self.btn_q_pause_resume, self.btn_q_retry, self.btn_q_default,
            self.btn_q_reinstall, self.btn_q_remove,
        ):
            btn.setEnabled(has_q)
        self.btn_q_web.setEnabled(bool(q and q.get("web_url")))
        if q:
            self.btn_q_pause_resume.setText("Retomar Fila" if q["state"] == "5" or not q["accepting"] else "Pausar Fila")
        else:
            self.btn_q_pause_resume.setText("Pausar / Retomar")

    def toggle_selected_queue_pause(self):
        q = self._get_selected_queue_info()
        if not q:
            return
        action = "resume" if (q["state"] == "5" or not q["accepting"]) else "pause"
        label = "Retomar Fila" if action == "resume" else "Pausar Fila"
        self._run_selected_queue_action(action, label)

    def _run_selected_queue_action(self, action, action_label):
        q = self._get_selected_queue_info()
        if not q:
            return
        cmd = build_queue_action_script(action, q["name"])
        self.execute_admin_command(cmd, f"{action_label} ({q['name']})")
        if hasattr(self.main_app, "load_printers"):
            self.main_app.load_printers()

    def open_selected_queue_web(self):
        q = self._get_selected_queue_info()
        if q and q.get("web_url"):
            QDesktopServices.openUrl(QUrl(q["web_url"]))

    def remove_selected_queue(self):
        q = self._get_selected_queue_info()
        if not q:
            return
        active_jobs = get_active_jobs_for_queue(q["name"])
        extra = f"\n\nATENÇÃO: existem {len(active_jobs)} trabalho(s) ativo(s) nesta fila!" if active_jobs else ""
        reply = QMessageBox.question(
            self,
            "Remover Impressora",
            f"Deseja remover permanentemente a fila local '{q['name']}'?{extra}",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            self._run_selected_queue_action("remove", "Remoção da Fila")
            self.load_local_ppd_printers()

    def prefill_reinstall_from_selected(self):
        """Pré-carrega os dados da fila selecionada na aba Instalar / Reinstalar (#1)."""
        q = self._get_selected_queue_info()
        if not q or not hasattr(self, "txt_inst_queue"):
            return
        self.txt_inst_queue.setText(q["name"])
        self.txt_inst_desc.setText(q.get("description") or q["name"])
        self.txt_inst_uri.setText(q.get("device_uri") or "")
        self.chk_inst_retry.setChecked(True)
        self.chk_inst_shared.setChecked(bool(q.get("shared", True)))
        self.chk_inst_reinstall.setChecked(True)
        if q.get("model"):
            # Ajuda o filtro a destacar o driver compatível
            model_hint = " ".join(q["model"].split()[:2])
            self.txt_driver_filter.setText(model_hint)
        self.tabs.setCurrentIndex(1)

    def apply_best_practices(self):
        if not sys.platform.startswith("linux"):
            return
        q_names = [q["name"] for q in self.local_queues]
        reply = QMessageBox.question(
            self,
            "Aplicar Boas Práticas do Servidor CUPS",
            "As seguintes configurações serão aplicadas com privilégios de administrador:\n\n"
            "• ErrorPolicy=retry-job global e em todas as filas locais (" + str(len(q_names)) + " fila(s))\n"
            "• MaxClients=500 (evita erro 'Max clients reached')\n"
            "• Desativar DebugLogging excessivo (--no-debug-logging)\n"
            "• Recarregar/reiniciar serviço CUPS sem cancelar trabalhos\n\n"
            "Deseja continuar?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if reply != QMessageBox.Yes:
            return

        script_body = build_best_practices_script(q_names)
        self._execute_admin_script_text(script_body, "Aplicação de Boas Práticas do Servidor CUPS")

    def enable_network_server(self):
        if not sys.platform.startswith("linux"):
            return
        cmd = "cupsctl --remote-any --share-printers && systemctl enable --now cups avahi-daemon"
        self.execute_admin_command(cmd, "Ativação do Modo Servidor de Rede")

    def restart_cups_services(self):
        if not sys.platform.startswith("linux"):
            return
        cmd = "systemctl restart cups avahi-daemon"
        self.execute_admin_command(cmd, "Reinicialização dos Serviços CUPS e Avahi")

    def disable_network_server(self):
        if not sys.platform.startswith("linux"):
            return
        cmd = "cupsctl --no-remote-any --no-share-printers"
        self.execute_admin_command(cmd, "Desativação do Compartilhamento de Rede")

    def execute_admin_command(self, bash_cmd, action_name):
        self._execute_admin_script_text(f"set -e\n{bash_cmd}\n", action_name)

    def _execute_admin_script_text(self, script_text, action_name):
        tmp_path = ""
        try:
            with tempfile.NamedTemporaryFile("w", suffix=".sh", encoding="utf-8", delete=False) as tmp:
                tmp.write("#!/usr/bin/env bash\n")
                tmp.write(script_text)
                tmp_path = tmp.name
            os.chmod(tmp_path, 0o700)
            res = subprocess.run(["pkexec", "bash", tmp_path], text=True, capture_output=True)
            if res.returncode == 0:
                QMessageBox.information(self, "Sucesso", f"{action_name} concluída com sucesso!")
                self.check_local_server_status()
            else:
                err = res.stderr.strip() or res.stdout.strip() or f"Código de saída: {res.returncode}"
                QMessageBox.warning(self, "Aviso", f"Não foi possível concluir a ação:\n{err}")
        except Exception as e:
            logger.error(f"Erro ao executar comando administrativo: {e}")
            QMessageBox.critical(self, "Erro", f"Falha ao executar comando:\n{str(e)}")
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass

    # =========================================================================
    # Métodos da Aba 2 — Assistente de Instalação, Reinstalação e Lote (#1)
    # =========================================================================
    def discover_devices_async(self):
        if self._discovery_thread and self._discovery_thread.isRunning():
            return
        self.btn_discover_devices.setEnabled(False)
        self.btn_discover_devices.setText("Procurando...")
        self._discovery_thread = DeviceDiscoveryThread()
        self._discovery_thread.finished_discovery.connect(self._on_devices_discovered)
        self._discovery_thread.start()

    def _on_devices_discovered(self, devices):
        self.btn_discover_devices.setEnabled(True)
        self.btn_discover_devices.setText("Procurar na Rede e USB")
        self.cb_discovered_devices.blockSignals(True)
        self.cb_discovered_devices.clear()
        if devices:
            self.cb_discovered_devices.addItem(f"{len(devices)} dispositivo(s) encontrado(s) — selecione...", "")
            for dev in devices:
                self.cb_discovered_devices.addItem(dev["label"], dev["uri"])
        else:
            self.cb_discovered_devices.addItem("Nenhum dispositivo detectado automaticamente (informe IP/URI abaixo)", "")
        self.cb_discovered_devices.blockSignals(False)

    def _on_discovered_device_selected(self):
        uri = self.cb_discovered_devices.currentData()
        if not uri:
            return
        self.txt_inst_uri.setText(uri)
        if not self.txt_inst_queue.text().strip():
            # Sugere nome limpo com base no host/dispositivo
            suggested = re.sub(r'[^A-Za-z0-9._-]+', '_', uri.split("://", 1)[-1].split("/")[0]).strip("_")
            if suggested:
                self.txt_inst_queue.setText(f"IMP_{suggested[:24]}")

    def load_drivers_async(self):
        if self._driver_thread and self._driver_thread.isRunning():
            return
        self._drivers_loaded_once = True
        if hasattr(self, "txt_driver_filter"):
            self.txt_driver_filter.setPlaceholderText("Carregando catálogo de drivers do CUPS em segundo plano...")
        self._driver_thread = DriverListThread()
        self._driver_thread.finished_drivers.connect(self._on_drivers_loaded)
        self._driver_thread.start()

    def _on_drivers_loaded(self, drivers):
        self.all_drivers = drivers or [("everywhere", "IPP Everywhere / Driverless")]
        if hasattr(self, "txt_driver_filter"):
            self.txt_driver_filter.setPlaceholderText(
                f"Filtrar entre {len(self.all_drivers)} drivers (ex: Epson, Brother, HP, everywhere)..."
            )
        self._filter_drivers_combo()

    def _filter_drivers_combo(self):
        if not hasattr(self, "cb_inst_driver"):
            return
        query = (self.txt_driver_filter.text() or "").strip().lower()
        terms = [t for t in query.split() if t]
        curr_data = self.cb_inst_driver.currentData()

        self.cb_inst_driver.blockSignals(True)
        self.cb_inst_driver.clear()
        if self._custom_ppd_path:
            self.cb_inst_driver.addItem(f"[PPD Local] {os.path.basename(self._custom_ppd_path)}", ("ppd_file", self._custom_ppd_path))

        added = 0
        for drv_uri, desc in self.all_drivers:
            hay = f"{drv_uri} {desc}".lower()
            if terms and not all(t in hay for t in terms):
                continue
            self.cb_inst_driver.addItem(desc, ("model", drv_uri))
            added += 1
            if added >= 250:
                break

        if self.cb_inst_driver.count() == 0:
            self.cb_inst_driver.addItem("IPP Everywhere / Driverless (padrão)", ("model", "everywhere"))
        elif curr_data:
            for i in range(self.cb_inst_driver.count()):
                if self.cb_inst_driver.itemData(i) == curr_data:
                    self.cb_inst_driver.setCurrentIndex(i)
                    break
        self.cb_inst_driver.blockSignals(False)

    def browse_local_ppd(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Selecionar Arquivo PPD", "/usr/share/cups/model",
            "Arquivos PPD (*.ppd *.ppd.gz);;Todos os Arquivos (*)"
        )
        if path:
            self._custom_ppd_path = path
            self._filter_drivers_combo()
            self.cb_inst_driver.setCurrentIndex(0)

    def test_endpoint_async(self):
        raw = self.txt_inst_uri.text().strip()
        if not raw:
            QMessageBox.warning(self, "Aviso", "Informe o IP ou URI da impressora para testar.")
            return
        if self._endpoint_thread and self._endpoint_thread.isRunning():
            return
        self.btn_test_endpoint.setEnabled(False)
        self.btn_test_endpoint.setText("Testando...")
        self._endpoint_thread = EndpointTestThread(raw)
        self._endpoint_thread.finished_test.connect(self._on_endpoint_tested)
        self._endpoint_thread.start()

    def _on_endpoint_tested(self, ok, msg, norm_uri):
        self.btn_test_endpoint.setEnabled(True)
        self.btn_test_endpoint.setText("Testar Conexão")
        if ok:
            if norm_uri and "://" not in self.txt_inst_uri.text().strip():
                self.txt_inst_uri.setText(norm_uri)
            QMessageBox.information(self, "Teste de Conexão", f"{msg}\n\nURI pronta: {norm_uri}")
        else:
            QMessageBox.warning(self, "Falha na Conexão", msg)

    def _collect_current_install_task(self):
        ok_name, name_or_err = validate_queue_name(self.txt_inst_queue.text())
        if not ok_name:
            QMessageBox.warning(self, "Nome de Fila Inválido", name_or_err)
            return None

        raw_uri = self.txt_inst_uri.text().strip()
        if not raw_uri:
            QMessageBox.warning(self, "URI Obrigatória", "Informe o endereço IP ou a URI da impressora.")
            return None
        if "://" not in raw_uri:
            raw_uri = f"ipp://{raw_uri}/ipp/print"

        drv_data = self.cb_inst_driver.currentData()
        if isinstance(drv_data, tuple) and len(drv_data) == 2:
            drv_kind, drv_val = drv_data
            is_ppd_file = (drv_kind == "ppd_file")
        else:
            drv_val = str(drv_data or "everywhere")
            is_ppd_file = False

        existing_names = {q["name"] for q in self.local_queues}
        reinstall = self.chk_inst_reinstall.isChecked()
        if name_or_err in existing_names and not reinstall:
            ans = QMessageBox.question(
                self,
                "Fila Já Existe",
                f"A impressora '{name_or_err}' já está instalada neste computador.\n\n"
                "Deseja marcá-la para REINSTALAÇÃO (fazendo backup do PPD anterior)?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if ans != QMessageBox.Yes:
                return None
            reinstall = True

        return {
            "queue_name": name_or_err,
            "description": self.txt_inst_desc.text().strip() or name_or_err,
            "uri": raw_uri,
            "driver": drv_val,
            "driver_label": self.cb_inst_driver.currentText(),
            "driver_is_ppd_file": is_ppd_file,
            "shared": self.chk_inst_shared.isChecked(),
            "retry_job": self.chk_inst_retry.isChecked(),
            "reinstall": reinstall,
            "cancel_active_jobs": False,
            "status": "Aguardando",
        }

    def add_current_to_install_queue(self):
        task = self._collect_current_install_task()
        if not task:
            return
        # Atualiza item se já existir na fila de lote com o mesmo nome
        for idx, existing in enumerate(self.install_queue):
            if existing["queue_name"] == task["queue_name"]:
                self.install_queue[idx] = task
                self._refresh_install_queue_table()
                return
        self.install_queue.append(task)
        self._refresh_install_queue_table()
        # Limpa campos para agilizar inserção da próxima impressora na sequência
        self.txt_inst_queue.clear()
        self.txt_inst_desc.clear()
        self.txt_inst_uri.clear()
        self.chk_inst_reinstall.setChecked(False)

    def _refresh_install_queue_table(self):
        self.tbl_install_queue.setRowCount(len(self.install_queue))
        for row, task in enumerate(self.install_queue):
            mode_txt = "Reinstalar" if task["reinstall"] else "Instalar"
            self.tbl_install_queue.setItem(row, 0, QTableWidgetItem(task["queue_name"]))
            self.tbl_install_queue.setItem(row, 1, QTableWidgetItem(mode_txt))
            self.tbl_install_queue.setItem(row, 2, QTableWidgetItem(task["uri"]))
            self.tbl_install_queue.setItem(row, 3, QTableWidgetItem(task.get("driver_label", task["driver"])))
            self.tbl_install_queue.setItem(row, 4, QTableWidgetItem(task.get("status", "Aguardando")))

    def remove_install_queue_item(self):
        row = self.tbl_install_queue.currentRow()
        if 0 <= row < len(self.install_queue):
            self.install_queue.pop(row)
            self._refresh_install_queue_table()

    def clear_install_queue(self):
        self.install_queue = []
        self._refresh_install_queue_table()

    def install_single_now(self):
        task = self._collect_current_install_task()
        if not task:
            return
        self.install_queue = [task]
        self._refresh_install_queue_table()
        self.run_install_queue()

    def run_install_queue(self):
        if not self.install_queue:
            QMessageBox.warning(self, "Fila Vazia", "Adicione pelo menos uma impressora antes de executar.")
            return
        if self.batch_process and self.batch_process.state() != QProcess.NotRunning:
            return

        # Confirmação segura para filas em reinstalação com trabalhos ativos
        reinstall_warnings = []
        for task in self.install_queue:
            if task["reinstall"]:
                jobs = get_active_jobs_for_queue(task["queue_name"])
                if jobs:
                    reinstall_warnings.append((task, jobs))

        if reinstall_warnings:
            detail_lines = [f"• {t['queue_name']}: {len(j)} trabalho(s) ativo(s)" for t, j in reinstall_warnings]
            ans = QMessageBox.question(
                self,
                "Trabalhos Ativos na Fila",
                "As seguintes filas marcadas para reinstalação possuem trabalhos ativos:\n\n"
                + "\n".join(detail_lines)
                + "\n\nDeseja cancelar esses trabalhos e prosseguir com a reinstalação?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                return
            for t, _ in reinstall_warnings:
                t["cancel_active_jobs"] = True

        # Resumo de confirmação antes de pedir pkexec
        summary_lines = [
            f"• {'[Reinstalar]' if t['reinstall'] else '[Instalar]'} {t['queue_name']} -> {t['uri']}"
            for t in self.install_queue
        ]
        confirm = QMessageBox.question(
            self,
            "Confirmar Instalação em Sequência",
            f"Executar {len(self.install_queue)} operação(ões) no CUPS local com uma única senha de administrador?\n\n"
            + "\n".join(summary_lines[:12]),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if confirm != QMessageBox.Yes:
            return

        for t in self.install_queue:
            t["status"] = "Aguardando"
        self._refresh_install_queue_table()
        self.log_batch.clear()

        script_text = build_install_batch_script(
            self.install_queue,
            continue_on_error=self.chk_continue_on_err.isChecked(),
        )
        with tempfile.NamedTemporaryFile("w", suffix=".sh", encoding="utf-8", delete=False) as tmp:
            tmp.write(script_text)
            self._batch_script_tmp = tmp.name
        os.chmod(self._batch_script_tmp, 0o700)

        self.btn_run_batch_install.setEnabled(False)
        self.btn_install_single.setEnabled(False)
        self.log_batch.append(f"[*] Iniciando lote de {len(self.install_queue)} impressora(s) via pkexec...")

        self.batch_process = QProcess(self)
        self.batch_process.readyReadStandardOutput.connect(self._on_batch_stdout)
        self.batch_process.readyReadStandardError.connect(self._on_batch_stderr)
        self.batch_process.finished.connect(self._on_batch_finished)
        self.batch_process.start("pkexec", ["bash", self._batch_script_tmp])

    def _handle_batch_output(self, text):
        for line in text.splitlines():
            if line.startswith("__GIP_STEP_START__:"):
                parts = line.split(":", 2)
                if len(parts) == 3 and parts[1].isdigit():
                    idx = int(parts[1])
                    if 0 <= idx < len(self.install_queue):
                        self.install_queue[idx]["status"] = "Instalando..."
                        self._refresh_install_queue_table()
                continue
            if line.startswith("__GIP_STEP_OK__:"):
                parts = line.split(":", 2)
                if len(parts) == 3 and parts[1].isdigit():
                    idx = int(parts[1])
                    if 0 <= idx < len(self.install_queue):
                        self.install_queue[idx]["status"] = "Concluída"
                        self._refresh_install_queue_table()
                continue
            if line.startswith("__GIP_STEP_ERR__:"):
                parts = line.split(":", 2)
                if len(parts) == 3 and parts[1].isdigit():
                    idx = int(parts[1])
                    if 0 <= idx < len(self.install_queue):
                        self.install_queue[idx]["status"] = "Erro"
                        self._refresh_install_queue_table()
                continue
            if line.strip():
                self.log_batch.append(line)

    def _on_batch_stdout(self):
        if self.batch_process:
            data = self.batch_process.readAllStandardOutput().data().decode("utf-8", errors="replace")
            self._handle_batch_output(data)

    def _on_batch_stderr(self):
        if self.batch_process:
            data = self.batch_process.readAllStandardError().data().decode("utf-8", errors="replace")
            self._handle_batch_output(data)

    def _on_batch_finished(self, exit_code, _exit_status):
        self.btn_run_batch_install.setEnabled(True)
        self.btn_install_single.setEnabled(True)
        if self._batch_script_tmp and os.path.exists(self._batch_script_tmp):
            try:
                os.remove(self._batch_script_tmp)
            except Exception:
                pass
            self._batch_script_tmp = ""

        self.check_local_server_status()
        self.load_local_ppd_printers()
        if hasattr(self.main_app, "load_printers"):
            self.main_app.load_printers()

        ok_queues = [t["queue_name"] for t in self.install_queue if t.get("status") == "Concluída"]
        err_queues = [t["queue_name"] for t in self.install_queue if t.get("status") == "Erro"]

        if exit_code == 0 and ok_queues:
            self.log_batch.append(f"\n[OK] {len(ok_queues)} impressora(s) configurada(s) com sucesso!")
            if len(ok_queues) == 1:
                ans = QMessageBox.question(
                    self,
                    "Instalação Concluída",
                    f"Impressora '{ok_queues[0]}' configurada com sucesso!\n\nDeseja enviar uma Página de Teste agora?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                if ans == QMessageBox.Yes:
                    try:
                        send_cups_test_page(ok_queues[0], cups_server="")
                        QMessageBox.information(self, "Página de Teste", f"Página de teste enviada para '{ok_queues[0]}'.")
                    except Exception as e:
                        QMessageBox.warning(self, "Aviso", f"Não foi possível enviar página de teste:\n{e}")
            else:
                QMessageBox.information(
                    self,
                    "Lote Concluído",
                    f"{len(ok_queues)} impressora(s) instalada(s)/reinstalada(s) com sucesso!",
                )
        else:
            self.log_batch.append(f"\n[X] Processo finalizado (código {exit_code}). Sucesso: {len(ok_queues)} | Erros: {len(err_queues)}")
            QMessageBox.warning(
                self,
                "Instalação Finalizada com Avisos",
                f"Concluídas: {len(ok_queues)}\nCom erro: {len(err_queues)}\n\nVerifique o log abaixo para detalhes.",
            )

    # =========================================================================
    # Métodos da Aba 3 — Ajustes de PPD e Drivers
    # =========================================================================
    def load_local_ppd_printers(self):
        if not sys.platform.startswith("linux") or not hasattr(self, "cb_ppd_printers"):
            return
        self.cb_ppd_printers.blockSignals(True)
        self.cb_ppd_printers.clear()

        printers = []
        ppd_dir = "/etc/cups/ppd"
        if os.path.exists(ppd_dir):
            try:
                for f in sorted(os.listdir(ppd_dir)):
                    if f.endswith(".ppd"):
                        printers.append(f[:-4])
            except Exception as e:
                logger.warning(f"Erro ao listar diretório {ppd_dir}: {e}")

        if not printers:
            printers = [q["name"] for q in self.local_queues]

        for p in printers:
            self.cb_ppd_printers.addItem(p)

        self.cb_ppd_printers.blockSignals(False)
        self.lbl_ppd_action_status.setText("")
        self.on_ppd_printer_changed()

    def on_ppd_printer_changed(self):
        queue = self.cb_ppd_printers.currentText().strip()
        if not queue:
            self.btn_apply_ppd_tweaks.setEnabled(False)
            for lbl in (
                self.lbl_status_backside, self.lbl_status_evenduplex,
                self.lbl_status_installed_duplex, self.lbl_status_lower_tray,
                self.lbl_status_default_duplex,
            ):
                lbl.setText("--")
            return

        self.btn_apply_ppd_tweaks.setEnabled(True)
        self.check_printer_ppd_status(queue)

    def check_printer_ppd_status(self, queue):
        ppd_path = f"/etc/cups/ppd/{queue}.ppd"

        has_backside = False
        has_evenduplex = False
        try:
            res_bs = subprocess.run(f"grep -i 'cupsbackside' '{ppd_path}'", shell=True, capture_output=True, text=True)
            if res_bs.returncode == 0 and "rotated" in res_bs.stdout.lower():
                has_backside = True
            res_ed = subprocess.run(f"grep -i 'cupsevenduplex' '{ppd_path}'", shell=True, capture_output=True, text=True)
            if res_ed.returncode == 0 and "true" in res_ed.stdout.lower():
                has_evenduplex = True
        except Exception as e:
            logger.debug(f"Falha ao ler PPD via grep: {e}")

        if has_backside:
            self.lbl_status_backside.setText("● Ativado (Rotated)")
            self.lbl_status_backside.setStyleSheet("color: #10B981; font-weight: bold;")
            self.chk_opt_backside.setChecked(True)
        else:
            self.lbl_status_backside.setText("● Padrão / Não configurado")
            self.lbl_status_backside.setStyleSheet("color: #94A3B8; font-weight: normal;")
            self.chk_opt_backside.setChecked(False)

        if has_evenduplex:
            self.lbl_status_evenduplex.setText("● Ativado (True)")
            self.lbl_status_evenduplex.setStyleSheet("color: #10B981; font-weight: bold;")
            self.chk_opt_evenduplex.setChecked(True)
        else:
            self.lbl_status_evenduplex.setText("● Padrão / Não configurado")
            self.lbl_status_evenduplex.setStyleSheet("color: #94A3B8; font-weight: normal;")
            self.chk_opt_evenduplex.setChecked(False)

        opts_out = ""
        try:
            env_local = get_clean_host_env()
            env_local.pop("CUPS_SERVER", None)
            res_opt = subprocess.run(["lpoptions", "-p", queue, "-l"], env=env_local, capture_output=True, text=True, timeout=1.5)
            opts_out = res_opt.stdout
        except Exception:
            pass

        if "InstalledDuplex" in opts_out or "Option1" in opts_out:
            if "*True" in opts_out or "*Installed" in opts_out:
                self.lbl_status_installed_duplex.setText("● Ativado")
                self.lbl_status_installed_duplex.setStyleSheet("color: #10B981; font-weight: bold;")
                self.chk_opt_installed_duplex.setChecked(True)
            else:
                self.lbl_status_installed_duplex.setText("● Desativado / Opcional")
                self.lbl_status_installed_duplex.setStyleSheet("color: #94A3B8; font-weight: normal;")
                self.chk_opt_installed_duplex.setChecked(False)
        else:
            self.lbl_status_installed_duplex.setText("● Não listado no driver")
            self.lbl_status_installed_duplex.setStyleSheet("color: #94A3B8; font-weight: normal;")
            self.chk_opt_installed_duplex.setChecked(False)

        if "LowerTray" in opts_out:
            if "*Installed" in opts_out or "*True" in opts_out:
                self.lbl_status_lower_tray.setText("● Ativada")
                self.lbl_status_lower_tray.setStyleSheet("color: #10B981; font-weight: bold;")
                self.chk_opt_lower_tray.setChecked(True)
            else:
                self.lbl_status_lower_tray.setText("● Desativada")
                self.lbl_status_lower_tray.setStyleSheet("color: #94A3B8; font-weight: normal;")
                self.chk_opt_lower_tray.setChecked(False)
        else:
            self.lbl_status_lower_tray.setText("● Não aplicável / Não listado")
            self.lbl_status_lower_tray.setStyleSheet("color: #94A3B8; font-weight: normal;")
            self.chk_opt_lower_tray.setChecked(False)

        if "two-sided-long-edge" in opts_out:
            if "*two-sided-long-edge" in opts_out:
                self.lbl_status_default_duplex.setText("● Padrão Ativo (Borda Longa)")
                self.lbl_status_default_duplex.setStyleSheet("color: #10B981; font-weight: bold;")
                self.chk_opt_default_duplex.setChecked(True)
            else:
                self.lbl_status_default_duplex.setText("● Um lado (one-sided)")
                self.lbl_status_default_duplex.setStyleSheet("color: #94A3B8; font-weight: normal;")
                self.chk_opt_default_duplex.setChecked(False)
        else:
            self.lbl_status_default_duplex.setText("● Fila sem duplex nativo")
            self.lbl_status_default_duplex.setStyleSheet("color: #94A3B8; font-weight: normal;")
            self.chk_opt_default_duplex.setChecked(False)

    def apply_ppd_tweaks(self):
        queue = self.cb_ppd_printers.currentText().strip()
        if not queue:
            QMessageBox.warning(self, "Aviso", "Selecione uma fila de impressão primeiro.")
            return

        ppd_path = f"/etc/cups/ppd/{queue}.ppd"
        bash_cmds = []

        if self.chk_opt_backside.isChecked():
            bash_cmds.append(f"sed -i '/\\*cupsBackSide:/d' '{ppd_path}'")
            bash_cmds.append(
                f"if grep -q '\\*CloseUI: \\*Duplex' '{ppd_path}'; then "
                f"sed -i '/\\*CloseUI: \\*Duplex/a *cupsBackSide: Rotated' '{ppd_path}'; "
                f"else echo '*cupsBackSide: Rotated' >> '{ppd_path}'; fi"
            )
        else:
            bash_cmds.append(f"sed -i '/\\*cupsBackSide:/d' '{ppd_path}'")

        if self.chk_opt_evenduplex.isChecked():
            bash_cmds.append(f"sed -i '/\\*cupsEvenDuplex:/d' '{ppd_path}'")
            bash_cmds.append(
                f"if grep -q '\\*CloseUI: \\*Duplex' '{ppd_path}'; then "
                f"sed -i '/\\*CloseUI: \\*Duplex/a *cupsEvenDuplex: True' '{ppd_path}'; "
                f"else echo '*cupsEvenDuplex: True' >> '{ppd_path}'; fi"
            )
        else:
            bash_cmds.append(f"sed -i '/\\*cupsEvenDuplex:/d' '{ppd_path}'")

        if self.chk_opt_installed_duplex.isChecked():
            bash_cmds.append(f"lpadmin -p '{queue}' -o InstalledDuplex=True || true")
            bash_cmds.append(f"lpadmin -p '{queue}' -o Option1=True || true")
        else:
            bash_cmds.append(f"lpadmin -p '{queue}' -o InstalledDuplex=False || true")

        if self.chk_opt_lower_tray.isChecked():
            bash_cmds.append(f"lpadmin -p '{queue}' -o LowerTray=Installed || true")

        if self.chk_opt_default_duplex.isChecked():
            bash_cmds.append(f"lpadmin -p '{queue}' -o sides=two-sided-long-edge || true")
        else:
            bash_cmds.append(f"lpadmin -p '{queue}' -o sides=one-sided || true")

        bash_cmds.append("systemctl restart cups")
        full_bash = "\n".join(bash_cmds) + "\n"

        self.lbl_ppd_action_status.setText("Aplicando ajustes com privilégios de administrador...")
        self.btn_apply_ppd_tweaks.setEnabled(False)
        try:
            self._execute_admin_script_text(full_bash, f"Otimizações PPD ({queue})")
            self.lbl_ppd_action_status.setText("Otimizações processadas.")
            self.check_printer_ppd_status(queue)
            if hasattr(self.main_app, "load_printers"):
                self.main_app.load_printers()
        finally:
            self.btn_apply_ppd_tweaks.setEnabled(True)

    # =========================================================================
    # Métodos da Aba 5 — Logs do CUPS (error_log) e Limpeza de Spool (#3)
    # =========================================================================
    def refresh_logs_and_spool(self):
        if not sys.platform.startswith("linux") or not hasattr(self, "txt_error_log"):
            return
        if self._logs_thread and self._logs_thread.isRunning():
            return
        self._logs_loaded_once = True
        self.btn_reload_logs.setEnabled(False)
        self.lbl_log_meta.setText("Carregando logs do CUPS e informações do spool...")
        max_lines = int(self.cb_log_lines.currentData() or 200)
        level_filter = str(self.cb_log_level.currentData() or "ALL")
        self._logs_thread = LogsSpoolThread(max_lines=max_lines, level_filter=level_filter)
        self._logs_thread.finished_logs_spool.connect(self._apply_logs_and_spool)
        self._logs_thread.start()

    def _apply_logs_and_spool(self, log_data, spool_data):
        self.btn_reload_logs.setEnabled(True)
        self.last_log_data = log_data or {}
        self.last_spool_data = spool_data or {}

        active_n = len(self.last_spool_data.get("active_jobs", []))
        comp_n = len(self.last_spool_data.get("completed_jobs", []))
        comp_human = self.last_spool_data.get("completed_human", "0 B")
        if self.last_spool_data.get("disk_readable"):
            disk_str = f"<b>{self.last_spool_data.get('disk_human', '--')}</b> ({self.last_spool_data.get('file_count', 0)} arquivo(s))"
        else:
            disk_str = f"<b>{comp_human}</b> estimados nos jobs concluídos <i>(diretório restrito ao grupo cups)</i>"

        self.lbl_spool_summary.setText(
            f"Espaço ocupado: {disk_str}<br>"
            f"Jobs ativos na fila: <b>{active_n}</b> · Jobs concluídos no histórico do spool: <b>{comp_n}</b>"
        )
        self._render_log_viewer()

    def _render_log_viewer(self):
        if not hasattr(self, "txt_error_log"):
            return
        log_data = self.last_log_data or {}
        if not log_data:
            return
        if not log_data.get("readable"):
            err_msg = log_data.get("error_msg") or "Não foi possível ler os logs do CUPS."
            self.lbl_log_meta.setText(f"Fonte indisponível: {err_msg}")
            self.txt_error_log.setPlainText(err_msg)
            return

        query = (self.txt_log_search.text() or "").strip().lower()
        entries = log_data.get("lines", [])
        shown = []
        html_lines = []
        for lvl, line in entries:
            if query and query not in line.lower():
                continue
            shown.append(line)
            escaped = html.escape(line)
            if lvl == "E":
                html_lines.append(f"<span style='color:#F87171; font-weight:bold;'>{escaped}</span>")
            elif lvl == "W":
                html_lines.append(f"<span style='color:#FBBF24;'>{escaped}</span>")
            elif lvl == "D":
                html_lines.append(f"<span style='color:#94A3B8;'>{escaped}</span>")
            else:
                html_lines.append(f"<span style='color:#CBD5E1;'>{escaped}</span>")

        source = log_data.get("source", "/var/log/cups/error_log")
        total = log_data.get("total_lines", 0)
        errs = log_data.get("error_count", 0)
        warns = log_data.get("warning_count", 0)
        self.lbl_log_meta.setText(
            f"Fonte: {source} · Exibindo {len(shown)} de {total} linha(s) recente(s) · "
            f"Erros (E): {errs} · Avisos (W): {warns}"
        )
        if html_lines:
            self.txt_error_log.setHtml("<pre style='margin:0; white-space:pre-wrap;'>" + "\n".join(html_lines) + "</pre>")
        else:
            self.txt_error_log.setPlainText("Nenhuma linha encontrada para os filtros selecionados.")

    def _build_diagnostic_text(self):
        diag = self.server_diag or {}
        spool = self.last_spool_data or {}
        log_data = self.last_log_data or {}
        query = (self.txt_log_search.text() or "").strip().lower()
        log_lines = [
            line for _lvl, line in log_data.get("lines", [])
            if (not query or query in line.lower())
        ]
        header = [
            "=== Diagnóstico do Servidor CUPS — Gerenciador de Impressões Pro ===",
            f"CUPS: {diag.get('cups_status', '?')} | Avahi: {diag.get('avahi_status', '?')} | "
            f"ErrorPolicy: {diag.get('error_policy', '?')} | MaxClients: {diag.get('max_clients', '?')} | "
            f"DebugLogging: {diag.get('debug_logging', '?')}",
            f"Filas locais: {len(self.local_queues)}",
            f"Spool: disco={spool.get('disk_human', '?')} | ativos={len(spool.get('active_jobs', []))} | "
            f"concluídos={len(spool.get('completed_jobs', []))} ({spool.get('completed_human', '0 B')})",
            f"Log ({log_data.get('source', '/var/log/cups/error_log')}): "
            f"Erros={log_data.get('error_count', 0)}, Avisos={log_data.get('warning_count', 0)}",
            "-" * 72,
        ]
        return "\n".join(header + log_lines) + "\n"

    def copy_diagnostic_report(self):
        report = self._build_diagnostic_text()
        QApplication.clipboard().setText(report)
        QMessageBox.information(
            self,
            "Diagnóstico Copiado",
            "Resumo do servidor CUPS, spool e linhas filtradas do error_log copiados para a área de transferência.",
        )

    def export_diagnostic_report(self):
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Exportar Diagnóstico CUPS",
            os.path.expanduser("~/diagnostico_cups.txt"),
            "Arquivos de Texto (*.txt);;Logs (*.log);;Todos os Arquivos (*)",
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self._build_diagnostic_text())
            QMessageBox.information(self, "Exportado", f"Diagnóstico salvo em:\n{path}")
        except Exception as e:
            QMessageBox.critical(self, "Erro ao Exportar", f"Não foi possível salvar o arquivo:\n{e}")

    def cleanup_cups_spool(self):
        if not sys.platform.startswith("linux"):
            return
        spool = self.last_spool_data or get_cups_spool_info()
        active_jobs = spool.get("active_jobs", [])
        completed_jobs = spool.get("completed_jobs", [])

        if active_jobs:
            msg_box = QMessageBox(self)
            msg_box.setWindowTitle("Limpar Spool / Jobs Antigos")
            msg_box.setIcon(QMessageBox.Warning)
            msg_box.setText(
                f"Existem {len(active_jobs)} trabalho(s) ativo(s) em impressão e {len(completed_jobs)} concluído(s).\n\n"
                "Como deseja limpar o spool?"
            )
            btn_completed = msg_box.addButton("Apenas Concluídos (Seguro)", QMessageBox.AcceptRole)
            btn_all = msg_box.addButton("Cancelar Tudo e Purgar (cancel -a -x)", QMessageBox.DestructiveRole)
            btn_cancel = msg_box.addButton("Cancelar", QMessageBox.RejectRole)
            msg_box.setDefaultButton(btn_completed)
            msg_box.exec_()
            clicked = msg_box.clickedButton()
            if clicked == btn_cancel or clicked is None:
                return
            if clicked == btn_completed:
                if not completed_jobs:
                    QMessageBox.information(self, "Spool Limpo", "Não há jobs concluídos para remover.")
                    return
                script_body = build_cleanup_spool_script(completed_job_ids=completed_jobs, purge_all=False)
                action_label = "Limpeza de Jobs Concluídos do Spool"
            else:
                script_body = build_cleanup_spool_script(purge_all=True)
                action_label = "Limpeza Completa do Spool (cancel -a -x)"
        else:
            reply = QMessageBox.question(
                self,
                "Limpar Spool e Jobs Antigos",
                f"Não há trabalhos ativos no momento ({len(completed_jobs)} job(s) concluído(s) no histórico).\n\n"
                "Deseja purgar os jobs antigos e liberar arquivos do spool do CUPS (cancel -a -x)?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return
            script_body = build_cleanup_spool_script(purge_all=True)
            action_label = "Limpeza do Spool e Jobs Antigos"

        self._execute_admin_script_text(script_body, action_label)
        self.refresh_logs_and_spool()

    # =========================================================================
    # Encerramento limpo de threads
    # =========================================================================
    def _wait_bg_threads(self):
        for t in (self._status_thread, self._discovery_thread, self._driver_thread, self._endpoint_thread, self._logs_thread):
            if t and t.isRunning():
                try:
                    t.blockSignals(True)
                except Exception:
                    pass
                if not t.wait(800):
                    t.terminate()
                    t.wait(500)

    def accept(self):
        self._wait_bg_threads()
        super().accept()

    def reject(self):
        self._wait_bg_threads()
        super().reject()

    def closeEvent(self, event):
        self._wait_bg_threads()
        super().closeEvent(event)


# Alias para retrocompatibilidade
PrinterInstallerDialog = ServerManagerDialog
