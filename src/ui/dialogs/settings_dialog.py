from PyQt5.QtCore import QUrl
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGroupBox, QFormLayout,
    QLabel, QLineEdit, QSpinBox, QDoubleSpinBox, QPushButton, QComboBox, QCheckBox,
    QDialogButtonBox, QMessageBox, QApplication, QInputDialog, QStyle
)
from src.config import (
    BUILTIN_SERVER_PROFILE_NAME,
    load_settings,
    save_settings,
    get_cups_server_profiles,
    build_cups_admin_url,
    logger,
)
from src.cups.discovery import get_system_printers
from src.ui.widgets.icons import apply_button_icon


class SettingsDialog(QDialog):
    def __init__(self, main_app, parent=None):
        super().__init__(parent)
        self.main_app = main_app
        self.setWindowTitle("Configurações e Preferências")
        self.resize(580, 480)

        self.settings = load_settings()
        self.server_profiles = get_cups_server_profiles(self.settings)

        main_layout = QVBoxLayout()
        main_layout.setContentsMargins(14, 14, 14, 14)
        main_layout.setSpacing(12)

        # ---------------------------------------------------------------------
        # SEÇÃO 1: Conexão com Servidor de Impressão CUPS (Perfis + Rede Local)
        # ---------------------------------------------------------------------
        group_server = QGroupBox("Servidor de Impressão CUPS (Perfis Salvos e Rede Local)")
        layout_server = QVBoxLayout(group_server)
        layout_server.setSpacing(10)

        self.lbl_server_status = QLabel()
        self.lbl_server_status.setWordWrap(True)
        layout_server.addWidget(self.lbl_server_status)

        form_server = QFormLayout()
        form_server.setVerticalSpacing(8)

        # Linha de Perfis Salvos (#4)
        profile_row = QHBoxLayout()
        profile_row.setSpacing(6)
        self.cb_server_profile = QComboBox()
        self.cb_server_profile.currentIndexChanged.connect(self.on_profile_selected)
        profile_row.addWidget(self.cb_server_profile, stretch=1)

        self.btn_save_profile = QPushButton("Salvar Perfil...")
        apply_button_icon(self.btn_save_profile, ["document-save", "list-add"], QStyle.SP_DialogSaveButton)
        self.btn_save_profile.setToolTip("Salva o endereço e a porta atuais como um perfil rápido (ex.: Escola, Escritório).")
        self.btn_save_profile.clicked.connect(self.save_current_profile)
        profile_row.addWidget(self.btn_save_profile)

        self.btn_delete_profile = QPushButton("Excluir")
        apply_button_icon(self.btn_delete_profile, ["edit-delete"], QStyle.SP_TrashIcon)
        self.btn_delete_profile.setToolTip("Remove o perfil de servidor selecionado.")
        self.btn_delete_profile.clicked.connect(self.delete_selected_profile)
        profile_row.addWidget(self.btn_delete_profile)
        form_server.addRow("Perfil de Servidor:", profile_row)

        self.txt_cups_server = QLineEdit(self.settings.get("cups_server", ""))
        self.txt_cups_server.setPlaceholderText("Ex: 192.168.1.28 ou servidor.local (deixe vazio para usar modo local)")
        self.txt_cups_server.textChanged.connect(self.on_server_text_changed)
        form_server.addRow("Endereço do Servidor (IP/Host):", self.txt_cups_server)

        self.sp_cups_port = QSpinBox()
        self.sp_cups_port.setRange(1, 65535)
        self.sp_cups_port.setValue(int(self.settings.get("cups_port", 631)))
        self.sp_cups_port.valueChanged.connect(self._update_admin_web_tooltip)
        form_server.addRow("Porta do Servidor:", self.sp_cups_port)

        layout_server.addLayout(form_server)

        btns_conn_layout = QHBoxLayout()
        btns_conn_layout.setSpacing(6)
        self.btn_test = QPushButton("Testar Conexão")
        apply_button_icon(self.btn_test, ["network-connect", "edit-find"], QStyle.SP_DriveNetIcon)
        self.btn_test.clicked.connect(lambda: self.test_connection(silent=False))
        btns_conn_layout.addWidget(self.btn_test)

        self.btn_use_local = QPushButton("Usar Impressoras Locais")
        apply_button_icon(self.btn_use_local, ["computer", "printer"], QStyle.SP_ComputerIcon)
        self.btn_use_local.clicked.connect(self.use_local_printers)
        btns_conn_layout.addWidget(self.btn_use_local)

        self.btn_open_cups_admin = QPushButton("Admin Web (:631/admin)")
        apply_button_icon(self.btn_open_cups_admin, ["internet-web-browser", "applications-internet"], QStyle.SP_DriveNetIcon)
        self.btn_open_cups_admin.clicked.connect(self.open_cups_admin_web)
        btns_conn_layout.addWidget(self.btn_open_cups_admin)

        layout_server.addLayout(btns_conn_layout)
        main_layout.addWidget(group_server)

        # ---------------------------------------------------------------------
        # SEÇÃO 2: Preferências Gerais de Impressão
        # ---------------------------------------------------------------------
        group_general = QGroupBox("Preferências Gerais")
        layout_general = QFormLayout(group_general)
        layout_general.setVerticalSpacing(8)

        self.cb_default_paper = QComboBox()
        self.cb_default_paper.addItems(["A4", "Carta (Letter)", "A3", "A5", "Ofício (Legal)"])
        self.cb_default_paper.setCurrentText(self.settings.get("default_paper", "A4"))
        layout_general.addRow("Tamanho de Papel Padrão:", self.cb_default_paper)

        self.cb_default_media_type = QComboBox()
        self.cb_default_media_type.addItems([
            "Papel Comum (Padrão)",
            "Papel Fotográfico Brilhoso (Glossy)",
            "Papel Fotográfico Fosco (Matte)",
            "Papel Fotográfico (Foto)",
            "Papel Reciclado",
            "Papel Cartão / Grosso",
            "Etiquetas / Adesivo",
            "Envelope",
            "Transparência"
        ])
        self.cb_default_media_type.setCurrentText(self.settings.get("default_media_type", "Papel Comum (Padrão)"))
        layout_general.addRow("Tipo de Papel Padrão:", self.cb_default_media_type)

        self.cb_default_quality = QComboBox()
        self.cb_default_quality.addItems(["Normal (Padrão)", "Rascunho (Econômico / Rápido)", "Alta Qualidade (Foto / Nítido)"])
        self.cb_default_quality.setCurrentText(self.settings.get("default_quality", "Normal (Padrão)"))
        layout_general.addRow("Qualidade de Impressão Padrão:", self.cb_default_quality)

        self.cb_default_print_speed = QComboBox()
        self.cb_default_print_speed.addItems(["Normal (Padrão)", "Rápida (Priorizar Velocidade)", "Lenta / Silenciosa (Maior Precisão)"])
        self.cb_default_print_speed.setCurrentText(self.settings.get("default_print_speed", "Normal (Padrão)"))
        layout_general.addRow("Velocidade de Impressão Padrão:", self.cb_default_print_speed)

        self.chk_keep_history = QCheckBox("Salvar histórico de arquivos impressos")
        self.chk_keep_history.setChecked(self.settings.get("keep_history", True))
        layout_general.addRow("Histórico:", self.chk_keep_history)

        self.sp_max_history = QSpinBox()
        self.sp_max_history.setRange(10, 1000)
        self.sp_max_history.setValue(int(self.settings.get("max_history_entries", 100)))
        layout_general.addRow("Máx. Registros do Histórico:", self.sp_max_history)

        self.sp_cost_sheet = QDoubleSpinBox()
        self.sp_cost_sheet.setRange(0.0, 100.0)
        self.sp_cost_sheet.setSingleStep(0.5)
        self.sp_cost_sheet.setDecimals(2)
        self.sp_cost_sheet.setValue(float(self.settings.get("cost_per_sheet_cents", 5.0)))
        self.sp_cost_sheet.setSuffix(" centavos (R$)")
        self.sp_cost_sheet.setToolTip("Custo médio de 1 folha de papel em centavos de Real (ex: 5.0 = R$ 0,05)")
        layout_general.addRow("Custo Médio por Folha:", self.sp_cost_sheet)

        self.sp_cost_ink = QDoubleSpinBox()
        self.sp_cost_ink.setRange(0.0, 100.0)
        self.sp_cost_ink.setSingleStep(1.0)
        self.sp_cost_ink.setDecimals(2)
        self.sp_cost_ink.setValue(float(self.settings.get("cost_per_page_ink_cents", 10.0)))
        self.sp_cost_ink.setSuffix(" centavos (R$)")
        self.sp_cost_ink.setToolTip("Custo médio estimado de tinta/toner por página A4 (5% de cobertura) em centavos (ex: 10.0 = R$ 0,10)")
        layout_general.addRow("Custo Médio de Tinta/Pág.:", self.sp_cost_ink)

        main_layout.addWidget(group_general)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.save_and_close)
        buttons.rejected.connect(self.reject)
        main_layout.addWidget(buttons)

        self.setLayout(main_layout)
        self._populate_profiles_combo(select_matching_current=True)
        self._update_admin_web_tooltip()
        self.refresh_initial_status()

    # =========================================================================
    # Perfis Salvos de Servidor CUPS e Atalho :631/admin (#4)
    # =========================================================================
    def _populate_profiles_combo(self, select_name=None, select_matching_current=False):
        self.cb_server_profile.blockSignals(True)
        self.cb_server_profile.clear()
        for prof in self.server_profiles:
            if prof.get("builtin"):
                label = prof["name"]
            else:
                host = prof.get("server") or "localhost"
                port = prof.get("port", 631)
                label = f"{prof['name']} ({host}:{port})"
            self.cb_server_profile.addItem(label, prof["name"])

        target_idx = 0
        if select_name:
            for i in range(self.cb_server_profile.count()):
                if self.cb_server_profile.itemData(i) == select_name:
                    target_idx = i
                    break
        elif select_matching_current:
            cur_srv = self.txt_cups_server.text().strip()
            cur_port = self.sp_cups_port.value()
            matched = False
            for i, prof in enumerate(self.server_profiles):
                if prof["server"] == cur_srv and int(prof["port"]) == int(cur_port):
                    target_idx = i
                    matched = True
                    break
            if not matched and cur_srv:
                self.cb_server_profile.addItem(f"Personalizado ({cur_srv}:{cur_port})", "__custom__")
                target_idx = self.cb_server_profile.count() - 1

        self.cb_server_profile.setCurrentIndex(target_idx)
        self.cb_server_profile.blockSignals(False)
        self._update_profile_buttons()

    def _get_selected_profile(self):
        name = self.cb_server_profile.currentData()
        for prof in self.server_profiles:
            if prof["name"] == name:
                return prof
        return None

    def _update_profile_buttons(self):
        prof = self._get_selected_profile()
        can_delete = bool(prof and not prof.get("builtin"))
        self.btn_delete_profile.setEnabled(can_delete)

    def on_profile_selected(self):
        prof = self._get_selected_profile()
        self._update_profile_buttons()
        if not prof:
            return
        self.txt_cups_server.blockSignals(True)
        self.sp_cups_port.blockSignals(True)
        self.txt_cups_server.setText(prof["server"])
        self.sp_cups_port.setValue(int(prof["port"]))
        self.txt_cups_server.blockSignals(False)
        self.sp_cups_port.blockSignals(False)
        self._update_admin_web_tooltip()
        if not prof["server"]:
            self.set_status_badge("Utilizando impressoras locais deste computador.", "local")
        else:
            self.set_status_badge(
                f"Perfil '{prof['name']}' selecionado ({prof['server']}:{prof['port']}). Clique em Testar ou OK.",
                "local",
            )

    def save_current_profile(self):
        server = self.txt_cups_server.text().strip()
        port = self.sp_cups_port.value()
        if not server:
            QMessageBox.warning(
                self,
                "Endereço Obrigatório",
                "Informe o endereço IP ou hostname do servidor CUPS antes de salvar um perfil.\n"
                f"Para impressoras locais, o perfil '{BUILTIN_SERVER_PROFILE_NAME}' já está sempre disponível.",
            )
            return

        current_prof = self._get_selected_profile()
        default_name = (
            current_prof["name"]
            if (current_prof and not current_prof.get("builtin"))
            else ""
        )
        name, ok = QInputDialog.getText(
            self,
            "Salvar Perfil de Servidor CUPS",
            f"Nome do perfil para {server}:{port} (ex.: Escola, Escritório, Laboratório):",
            text=default_name,
        )
        if not ok:
            return
        name = name.strip()
        if not name:
            return
        if name.lower() == BUILTIN_SERVER_PROFILE_NAME.lower():
            QMessageBox.warning(self, "Nome Reservado", "Escolha outro nome; esse nome pertence ao perfil local padrão.")
            return

        updated = False
        for prof in self.server_profiles:
            if not prof.get("builtin") and prof["name"].lower() == name.lower():
                prof["name"] = name
                prof["server"] = server
                prof["port"] = port
                updated = True
                break
        if not updated:
            self.server_profiles.append({
                "name": name,
                "server": server,
                "port": port,
                "builtin": False,
            })

        self._populate_profiles_combo(select_name=name)
        QMessageBox.information(self, "Perfil Salvo", f"Perfil '{name}' ({server}:{port}) adicionado à lista.")

    def delete_selected_profile(self):
        prof = self._get_selected_profile()
        if not prof or prof.get("builtin"):
            return
        ans = QMessageBox.question(
            self,
            "Excluir Perfil de Servidor",
            f"Deseja remover o perfil '{prof['name']}' ({prof['server']}:{prof['port']})?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return
        self.server_profiles = [p for p in self.server_profiles if p["name"] != prof["name"]]
        self._populate_profiles_combo(select_name=BUILTIN_SERVER_PROFILE_NAME)
        self.on_profile_selected()

    def _update_admin_web_tooltip(self):
        url = build_cups_admin_url(self.txt_cups_server.text(), self.sp_cups_port.value())
        self.btn_open_cups_admin.setToolTip(f"Abre a interface web administrativa do CUPS no navegador:\n{url}")

    def open_cups_admin_web(self):
        url = build_cups_admin_url(self.txt_cups_server.text(), self.sp_cups_port.value())
        QDesktopServices.openUrl(QUrl(url))

    def set_status_badge(self, text, status_type):
        if status_type == "connected":
            self.lbl_server_status.setText(f"● <b>Status: Conectado</b> — {text}")
            self.lbl_server_status.setStyleSheet("border: 1px solid #10B981; color: #10B981; padding: 8px; border-radius: 6px;")
        elif status_type == "error":
            self.lbl_server_status.setText(f"● <b>Status: Inacessível</b> — {text}")
            self.lbl_server_status.setStyleSheet("border: 1px solid #EF4444; color: #EF4444; padding: 8px; border-radius: 6px;")
        else:
            self.lbl_server_status.setText(f"● <b>Status: Modo Local</b> — {text}")
            self.lbl_server_status.setStyleSheet("border: 1px solid #94A3B8; color: #94A3B8; padding: 8px; border-radius: 6px;")

    def on_server_text_changed(self):
        self._update_admin_web_tooltip()
        current = self.txt_cups_server.text().strip()
        if not current:
            self.set_status_badge("Utilizando impressoras locais deste computador.", "local")

    def refresh_initial_status(self):
        server = self.txt_cups_server.text().strip()
        if not server:
            self.set_status_badge("Utilizando impressoras locais deste computador.", "local")
        else:
            self.test_connection(silent=True)

    def test_connection(self, silent=False):
        server = self.txt_cups_server.text().strip()
        port = self.sp_cups_port.value()
        if not server:
            self.set_status_badge("Nenhum servidor configurado. Utilizando impressoras locais.", "local")
            if not silent:
                QMessageBox.information(self, "Modo Local", "Nenhum endereço informado. O aplicativo está utilizando as impressoras locais.")
            return

        self.set_status_badge(f"Verificando comunicação com {server}:{port}...", "local")
        QApplication.processEvents()

        printers = get_system_printers(server, port)
        if printers:
            msg = f"{server}:{port} ({len(printers)} impressora(s) disponível(is))"
            self.set_status_badge(msg, "connected")
            if not silent:
                printers_str = "\n".join([f"• {p}" for p in printers])
                QMessageBox.information(self, "Conexão Bem-Sucedida", f"Conectado ao servidor CUPS em {server}:{port}!\n\nImpressoras encontradas:\n{printers_str}")
        else:
            msg = f"Não foi possível responder em {server}:{port}. Verifique o IP e a rede."
            self.set_status_badge(msg, "error")
            if not silent:
                QMessageBox.warning(self, "Falha de Conexão", f"Não foi possível obter resposta de '{server}:{port}'.\n\nVerifique se o servidor está ligado, na mesma rede e aceitando conexões.")

    def use_local_printers(self):
        self.txt_cups_server.clear()
        self.sp_cups_port.setValue(631)
        self._populate_profiles_combo(select_name=BUILTIN_SERVER_PROFILE_NAME)
        self.set_status_badge("Utilizando impressoras locais deste computador.", "local")
        QMessageBox.information(self, "Modo Local", "Campo do servidor limpo. Ao salvar, o aplicativo voltará a utilizar as impressoras locais.")

    def save_and_close(self):
        server = self.txt_cups_server.text().strip()
        port = self.sp_cups_port.value()
        custom_profiles = [
            {"name": p["name"], "server": p["server"], "port": int(p["port"])}
            for p in self.server_profiles
            if not p.get("builtin")
        ]
        selected_prof = self._get_selected_profile()
        if selected_prof and selected_prof["server"] == server and int(selected_prof["port"]) == int(port):
            active_name = selected_prof["name"]
        elif not server:
            active_name = BUILTIN_SERVER_PROFILE_NAME
        else:
            active_name = ""

        self.settings["cups_server"] = server
        self.settings["cups_port"] = port
        self.settings["cups_server_profiles"] = custom_profiles
        self.settings["active_cups_profile"] = active_name
        self.settings["default_paper"] = self.cb_default_paper.currentText()
        self.settings["default_media_type"] = self.cb_default_media_type.currentText()
        self.settings["default_quality"] = self.cb_default_quality.currentText()
        self.settings["default_print_speed"] = self.cb_default_print_speed.currentText()
        self.settings["keep_history"] = self.chk_keep_history.isChecked()
        self.settings["max_history_entries"] = self.sp_max_history.value()
        self.settings["cost_per_sheet_cents"] = self.sp_cost_sheet.value()
        self.settings["cost_per_page_ink_cents"] = self.sp_cost_ink.value()

        save_settings(self.settings)
        self.main_app.settings = self.settings
        self.main_app.apply_cups_environment()
        self.main_app.load_printers()
        if hasattr(self.main_app, "rebuild_server_profiles_menu"):
            self.main_app.rebuild_server_profiles_menu()
        if hasattr(self.main_app, "update_cost_estimate"):
            self.main_app.update_cost_estimate()
        self.accept()
        QMessageBox.information(self, "Sucesso", "Configurações salvas com sucesso!")
