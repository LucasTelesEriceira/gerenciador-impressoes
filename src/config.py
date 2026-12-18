import os
import json
import logging
from logging.handlers import RotatingFileHandler

# Versão Oficial do Sistema
CURRENT_VERSION = "v1.6.0"

# Diretórios e Arquivos de Configuração
SETTINGS_DIR = os.path.expanduser("~/.config/gerenciador_impressoes_pro")
CONFIG_DIR = SETTINGS_DIR
LOGS_DIR = os.path.join(SETTINGS_DIR, "logs")
SETTINGS_FILE = os.path.join(SETTINGS_DIR, "settings.json")
HISTORY_FILE = os.path.join(SETTINGS_DIR, "history.json")
LOG_FILE = os.path.join(LOGS_DIR, "app.log")

# Garantir existência dos diretórios
os.makedirs(SETTINGS_DIR, exist_ok=True)
os.makedirs(LOGS_DIR, exist_ok=True)

# Configuração do Sistema Estruturado de Logging
logger = logging.getLogger("GerenciadorImpressoes")
logger.setLevel(logging.INFO)

if not logger.handlers:
    # Handler de rotação em arquivo (máx 5MB, até 3 backups)
    file_handler = RotatingFileHandler(LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    formatter = logging.Formatter("[%(asctime)s] [%(levelname)s] [%(name)s:%(filename)s:%(lineno)d]: %(message)s")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    # Handler para saída no terminal/console
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
    logger.addHandler(console_handler)

# Garantir localização dos certificados CA raiz para conexões seguras
if "SSL_CERT_FILE" not in os.environ:
    for _ca_bundle in [
        "/etc/ssl/certs/ca-certificates.crt",
        "/etc/pki/tls/certs/ca-bundle.crt",
        "/etc/ssl/ca-bundle.pem",
        "/etc/ssl/cert.pem"
    ]:
        if os.path.exists(_ca_bundle):
            os.environ["SSL_CERT_FILE"] = _ca_bundle
            break


def get_clean_host_env():
    """
    Retorna o ambiente do sistema host limpo de variáveis injetadas pelo AppImage ou PyInstaller
    (como LD_LIBRARY_PATH, LD_PRELOAD, PYTHONHOME, PYTHONPATH).
    Isso impede que binários do sistema operacional (pdftoppm, libreoffice, lp, etc.)
    tentem carregar bibliotecas empacotadas no AppImage que causam incompatibilidade de versão (ex: libstdc++.so.6).
    """
    env = os.environ.copy()
    if "ORIG_LD_LIBRARY_PATH" in env:
        env["LD_LIBRARY_PATH"] = env["ORIG_LD_LIBRARY_PATH"]
    else:
        env.pop("LD_LIBRARY_PATH", None)
    env.pop("LD_PRELOAD", None)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    return env


SUPPORTED_EXTENSIONS = [
    '.pdf',
    '.docx', '.doc', '.odt', '.rtf', '.txt',
    '.xlsx', '.xls', '.ods', '.csv',
    '.pptx', '.ppt', '.odp'
]

SUPPORTED_MIME_TYPES = (
    "application/pdf;"
    "application/vnd.oasis.opendocument.text;"
    "application/vnd.oasis.opendocument.spreadsheet;"
    "application/vnd.oasis.opendocument.presentation;"
    "application/msword;"
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document;"
    "application/vnd.ms-excel;"
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet;"
    "application/vnd.ms-powerpoint;"
    "application/vnd.openxmlformats-officedocument.presentationml.presentation;"
    "text/plain;"
    "text/rtf;"
    "text/csv;"
)


BUILTIN_PRESETS = {
    "Padrão do Sistema (Manual)": {},
    "Sublimação / Transfer (Canecas/Brindes)": {
        "mirror_horizontal": True,
        "quality_level": "high",
        "media_type_pref": ["glossy", "photo", "matte", "special"],
        "nup": "1 por folha",
        "poster": "Desativado",
        "cut_marks": "Desativado"
    },
    "Adesivo / Foto Glossy (Alta Definição)": {
        "mirror_horizontal": False,
        "quality_level": "high",
        "media_type_pref": ["glossy", "photo"],
        "speed_level": "normal",
        "nup": "1 por folha",
        "poster": "Desativado",
        "cut_marks": "Marcas de Corte nos Cantos (Cruzetas)"
    },
    "Escola: Provas e Atividades (Econômico)": {
        "color": "Preto e Branco",
        "quality_level": "draft",
        "speed_level": "fast",
        "media_type_pref": ["plain", "stationery"],
        "nup": "1 por folha",
        "poster": "Desativado",
        "mirror_horizontal": False,
        "cut_marks": "Desativado"
    },
    "Escola: Apostila Frente e Verso (2 em 1)": {
        "nup": "2 por folha",
        "duplex": "Frente e Verso (Borda Maior)",
        "color": "Preto e Branco",
        "poster": "Desativado",
        "mirror_horizontal": False,
        "cut_marks": "Linha Guia Pontilhada"
    },
    "Mural Escolar: Cartaz 2x2 (4 Folhas)": {
        "poster": "Cartaz 2x2 (4 folhas)",
        "poster_overlap_mm": 5.0,
        "nup": "1 por folha",
        "mirror_horizontal": False,
        "cut_marks": "Desativado"
    }
}


def get_all_presets(settings_dict):
    """Retorna dicionário unindo os presets de fábrica aos presets customizados do usuário."""
    presets = dict(BUILTIN_PRESETS)
    user_presets = settings_dict.get("custom_presets", {})
    if isinstance(user_presets, dict):
        presets.update(user_presets)
    return presets


BUILTIN_SERVER_PROFILE_NAME = "Local (Este Computador)"


def get_cups_server_profiles(settings_dict):
    """
    Retorna a lista de perfis de servidor CUPS sempre com o perfil local embutido
    no topo, seguido pelos perfis customizados salvos pelo usuário.
    """
    profiles = [
        {
            "name": BUILTIN_SERVER_PROFILE_NAME,
            "server": "",
            "port": 631,
            "builtin": True,
        }
    ]
    seen = {BUILTIN_SERVER_PROFILE_NAME.lower()}
    raw_profiles = (settings_dict or {}).get("cups_server_profiles", [])
    if isinstance(raw_profiles, list):
        for item in raw_profiles:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            try:
                port = int(item.get("port", 631))
                if not (1 <= port <= 65535):
                    port = 631
            except Exception:
                port = 631
            profiles.append({
                "name": name,
                "server": str(item.get("server", "")).strip(),
                "port": port,
                "builtin": False,
            })
    return profiles


def build_cups_admin_url(server="", port=631):
    """Monta a URL da interface administrativa web do CUPS (ex.: http://localhost:631/admin)."""
    raw = (server or "").strip()
    try:
        port_num = int(port)
        if not (1 <= port_num <= 65535):
            port_num = 631
    except Exception:
        port_num = 631

    if not raw:
        return f"http://localhost:{port_num}/admin"

    scheme = "http"
    host_part = raw
    if "://" in raw:
        scheme_candidate, rest = raw.split("://", 1)
        if scheme_candidate.lower() in ("http", "https"):
            scheme = scheme_candidate.lower()
        host_part = rest.split("/", 1)[0]
    else:
        host_part = raw.split("/", 1)[0]

    if ":" in host_part and not host_part.endswith("]"):
        return f"{scheme}://{host_part}/admin"
    return f"{scheme}://{host_part}:{port_num}/admin"


def load_settings():
    default_settings = {
        "cups_server": "",
        "cups_port": 631,
        "cups_server_profiles": [],
        "active_cups_profile": BUILTIN_SERVER_PROFILE_NAME,
        "default_printer": "Salvar como PDF",
        "default_paper": "A4",
        "default_media_type": "Papel Comum (Padrão)",
        "default_quality": "Normal (Padrão)",
        "default_print_speed": "Normal (Padrão)",
        "cost_per_sheet_cents": 5.0,
        "cost_per_page_ink_cents": 10.0,
        "keep_history": True,
        "max_history_entries": 100,
        "script_url": "https://raw.githubusercontent.com/LucasTelesEriceira/gerenciador-impressoes/main/instalar_impressoras.sh"
    }
    if os.path.exists(SETTINGS_FILE):
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                default_settings.update(data)
        except Exception as e:
            logger.warning(f"Falha ao carregar settings.json: {e}")
    return default_settings


def save_settings(settings_dict):
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(settings_dict, f, indent=4, ensure_ascii=False)
        logger.info("Configurações salvas com sucesso.")
    except Exception as e:
        logger.error(f"Erro ao salvar configurações em {SETTINGS_FILE}: {e}")


def load_history():
    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.warning(f"Falha ao carregar history.json: {e}")
    return []


def save_history_entry(entry):
    settings = load_settings()
    if not settings.get("keep_history", True):
        return
    history = load_history()
    history.insert(0, entry)
    max_entries = settings.get("max_history_entries", 100)
    history = history[:max_entries]
    try:
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(history, f, indent=4, ensure_ascii=False)
    except Exception as e:
        logger.error(f"Erro ao salvar entrada no histórico: {e}")


def clear_history():
    if os.path.exists(HISTORY_FILE):
        try:
            os.remove(HISTORY_FILE)
            logger.info("Histórico de impressões apagado.")
        except Exception as e:
            logger.error(f"Erro ao limpar histórico: {e}")
