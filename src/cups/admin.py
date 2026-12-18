# -*- coding: utf-8 -*-
"""
CUPS local server administration, queue inspection, device/driver discovery,
endpoint connectivity testing, and safe script builders for installation/reinstallation (#1, #2).
"""

import os
import re
import shlex
import socket
import subprocess
from urllib.parse import urlparse

from src.config import get_clean_host_env, logger
from src.cups.maintenance import _extract_web_url


_STATE_LABELS = {
    "3": "Pronta",
    "4": "Imprimindo",
    "5": "Pausada",
}

_DRIVERS_CACHE = None


def get_local_cups_env(force_c_locale=True):
    env = get_clean_host_env()
    env.pop("CUPS_SERVER", None)
    if force_c_locale:
        env["LC_ALL"] = "C"
    return env


def validate_queue_name(name):
    """Valida nome de fila CUPS (sem espaços, '/', '#' ou caracteres de controle)."""
    clean = (name or "").strip()
    if not clean:
        return False, "Informe o nome da fila de impressão."
    if len(clean) > 127:
        return False, "O nome da fila deve ter no máximo 127 caracteres."
    if not re.match(r'^[A-Za-z0-9._-]+$', clean):
        return False, "Use apenas letras, números, hífen (-), sublinhado (_) ou ponto (.) sem espaços."
    return True, clean


def _read_printers_conf_metadata():
    """Tenta ler ErrorPolicy e Shared por fila em /etc/cups/printers.conf quando legível sem root."""
    meta = {}
    conf_path = "/etc/cups/printers.conf"
    if not os.path.exists(conf_path):
        return meta
    try:
        with open(conf_path, "r", encoding="utf-8", errors="ignore") as f:
            curr_queue = None
            for line in f:
                s = line.strip()
                m = re.match(r'^<(?:Default)?Printer\s+([^>]+)>$', s)
                if m:
                    curr_queue = m.group(1).strip()
                    meta.setdefault(curr_queue, {})
                    continue
                if s.startswith("</"):
                    curr_queue = None
                    continue
                if not curr_queue:
                    continue
                low = s.lower()
                if low.startswith("errorpolicy "):
                    meta[curr_queue]["error_policy"] = s.split(None, 1)[1].strip()
                elif low.startswith("shared "):
                    meta[curr_queue]["shared"] = s.split(None, 1)[1].strip().lower() in ("yes", "true", "on", "1")
    except Exception:
        pass
    return meta


def _read_ppd_nickname(ppd_path):
    """Lê *NickName do PPD quando o arquivo é legível pelo usuário atual."""
    if not ppd_path or not os.path.exists(ppd_path):
        return ""
    try:
        with open(ppd_path, "r", encoding="utf-8", errors="ignore") as f:
            for _ in range(120):
                line = f.readline()
                if not line:
                    break
                if line.startswith("*NickName:"):
                    m = re.search(r'"([^"]+)"', line)
                    if m:
                        return m.group(1).strip()
    except Exception:
        pass
    return ""


def get_cups_server_diagnostics():
    """Consulta estado do cups.service, avahi-daemon e diretivas globais via cupsctl."""
    diag = {
        "cups_status": "unknown",
        "avahi_status": "unknown",
        "share_printers": False,
        "remote_any": False,
        "debug_logging": False,
        "error_policy": "desconhecido",
        "max_clients": 100,
        "max_clients_explicit": False,
        "web_interface": False,
        "issues": [],
    }
    env = get_local_cups_env()

    try:
        diag["cups_status"] = subprocess.check_output(
            ["systemctl", "is-active", "cups"], text=True, stderr=subprocess.DEVNULL, timeout=1.5
        ).strip()
    except Exception:
        diag["cups_status"] = "inactive"

    try:
        diag["avahi_status"] = subprocess.check_output(
            ["systemctl", "is-active", "avahi-daemon"], text=True, stderr=subprocess.DEVNULL, timeout=1.5
        ).strip()
    except Exception:
        diag["avahi_status"] = "inactive"

    try:
        out_ctl = subprocess.check_output(
            ["cupsctl"], env=env, text=True, stderr=subprocess.DEVNULL, timeout=2.0
        )
        kv = {}
        for line in out_ctl.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                kv[k.strip()] = v.strip()
        diag["share_printers"] = kv.get("_share_printers") == "1"
        diag["remote_any"] = kv.get("_remote_any") == "1"
        diag["debug_logging"] = kv.get("_debug_logging") == "1"
        diag["error_policy"] = kv.get("ErrorPolicy", "stop-printer")
        diag["web_interface"] = kv.get("WebInterface", "").lower() in ("yes", "on", "1", "true")
        if "MaxClients" in kv and kv["MaxClients"].isdigit():
            diag["max_clients"] = int(kv["MaxClients"])
            diag["max_clients_explicit"] = True
    except Exception as e:
        logger.debug("Falha ao consultar cupsctl: %s", e)

    issues = []
    if diag["error_policy"] != "retry-job":
        issues.append(f"ErrorPolicy global está em '{diag['error_policy']}' (recomendado: retry-job)")
    if diag["max_clients"] < 500:
        issues.append(f"MaxClients={diag['max_clients']} (recomendado: 500 para servidor compartilhado)")
    if diag["debug_logging"]:
        issues.append("DebugLogging ativado (consome disco e CPU em produção)")
    diag["issues"] = issues
    return diag


def get_default_local_printer():
    """Retorna o nome da impressora padrão local do sistema (ou '' se não definida)."""
    env = get_local_cups_env()
    try:
        out = subprocess.check_output(["lpstat", "-d"], env=env, text=True, stderr=subprocess.DEVNULL, timeout=2.0).strip()
        m = re.search(r'system default destination:\s*(\S+)', out, re.IGNORECASE)
        if m:
            return m.group(1).strip()
    except Exception:
        pass
    return ""


def list_local_queues_detailed(diag=None):
    """
    Retorna lista de dicts com metadados detalhados de cada fila local do CUPS.
    Usa uma única chamada combinada `lpstat -d -v -a -l -p` (~1s no total em vez de N*1s).
    """
    env = get_local_cups_env()
    try:
        out = subprocess.check_output(
            ["lpstat", "-d", "-v", "-a", "-l", "-p"],
            env=env,
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=6.0,
        )
    except Exception as e:
        logger.debug("Falha ao listar filas locais via lpstat: %s", e)
        return []

    default_q = ""
    devices = {}
    accepting = {}
    order = []
    details = {}
    curr_q = None

    for raw_line in out.splitlines():
        if not raw_line.strip():
            continue

        if raw_line[0].isspace():
            if curr_q and curr_q in details:
                s = raw_line.strip()
                if s.startswith("Description:"):
                    details[curr_q]["description"] = s.split(":", 1)[1].strip()
                elif s.startswith("Location:"):
                    details[curr_q]["location"] = s.split(":", 1)[1].strip()
                elif s.startswith("Alerts:"):
                    details[curr_q]["state_reasons"] = s.split(":", 1)[1].strip()
                elif s.startswith("Interface:"):
                    details[curr_q]["ppd_path"] = s.split(":", 1)[1].strip()
            continue

        curr_q = None

        m_def = re.match(r'^system default destination:\s*(\S+)', raw_line, re.IGNORECASE)
        if m_def:
            default_q = m_def.group(1).strip()
            continue

        m_dev = re.match(r'^device for\s+([^:]+):\s*(.+)$', raw_line)
        if m_dev:
            qname = m_dev.group(1).strip()
            uri = m_dev.group(2).strip()
            if uri.startswith("///"):
                uri = f"file:{uri}"
            devices[qname] = uri
            continue

        m_acc = re.match(r'^(\S+)\s+(not accepting|accepting)\s+requests\b', raw_line)
        if m_acc:
            qname = m_acc.group(1).strip()
            accepting[qname] = (m_acc.group(2) == "accepting")
            continue

        m_p = re.match(r'^printer\s+(\S+)\s+(.*)$', raw_line)
        if m_p:
            qname = m_p.group(1).strip()
            rest = m_p.group(2).strip().lower()
            if qname not in details:
                order.append(qname)
            if "disabled" in rest:
                state_code = "5"
            elif "now printing" in rest:
                state_code = "4"
            else:
                state_code = "3"
            details[qname] = {
                "state": state_code,
                "description": qname,
                "location": "",
                "state_reasons": "none",
                "ppd_path": f"/etc/cups/ppd/{qname}.ppd",
            }
            curr_q = qname

    if not order:
        return []

    conf_meta = _read_printers_conf_metadata()
    if diag is None:
        diag = get_cups_server_diagnostics()
    global_policy = diag.get("error_policy", "desconhecido")
    global_shared = bool(diag.get("share_printers", False))

    queues = []
    for qname in order:
        info = details[qname]
        q_meta = conf_meta.get(qname, {})
        uri = devices.get(qname, "")
        ppd_path = info.get("ppd_path") or f"/etc/cups/ppd/{qname}.ppd"
        policy = q_meta.get("error_policy") or f"{global_policy} (global)"
        shared = q_meta["shared"] if "shared" in q_meta else global_shared
        state_code = info["state"]

        queues.append({
            "name": qname,
            "is_default": (qname == default_q),
            "state": state_code,
            "state_label": _STATE_LABELS.get(state_code, f"Estado {state_code}"),
            "state_reasons": info.get("state_reasons", "none"),
            "accepting": accepting.get(qname, True),
            "shared": shared,
            "error_policy": policy,
            "device_uri": uri,
            "web_url": _extract_web_url(uri),
            "model": _read_ppd_nickname(ppd_path),
            "description": info.get("description") or qname,
            "location": info.get("location", ""),
            "ppd_exists": os.path.exists(ppd_path),
            "ppd_path": ppd_path,
        })

    return queues


def get_active_jobs_for_queue(queue_name):
    """Retorna lista de IDs de trabalhos ativos na fila local informada."""
    if not queue_name:
        return []
    env = get_local_cups_env()
    try:
        out = subprocess.check_output(
            ["lpstat", "-o", queue_name], env=env, text=True, stderr=subprocess.DEVNULL, timeout=2.0
        ).strip()
        if not out:
            return []
        return [line.split()[0] for line in out.splitlines() if line.strip()]
    except Exception:
        return []


def discover_available_devices(timeout=18.0):
    """
    Descobre impressoras disponíveis via `lpinfo -v` (rede IPP/Socket/LPD/DNSSD e USB).
    Retorna lista de dicts: {"scheme": ..., "uri": ..., "kind": ..., "label": ...}.
    """
    env = get_local_cups_env()
    devices = []
    try:
        out = subprocess.check_output(
            ["lpinfo", "-v"], env=env, text=True, stderr=subprocess.DEVNULL, timeout=timeout
        )
    except Exception as e:
        logger.debug("lpinfo -v falhou: %s", e)
        return devices

    for line in out.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        kind, uri = parts[0].strip(), parts[1].strip()
        # Ignora backends genéricos sem endereço (ex.: "network http", "network socket")
        if "://" not in uri:
            continue
        scheme = uri.split("://", 1)[0].lower()
        kind_pt = "USB / Direta" if kind == "direct" else "Rede"
        devices.append({
            "kind": kind,
            "scheme": scheme,
            "uri": uri,
            "label": f"[{kind_pt} · {scheme.upper()}] {uri}",
        })
    return devices


def list_available_drivers(timeout=35.0, use_cache=True):
    """
    Lista drivers/PPDs disponíveis no CUPS via `lpinfo -m`.
    Inclui sempre 'everywhere' (IPP Everywhere) no topo e usa cache em memória.
    Retorna lista de tuplas (driver_uri, display_name).
    """
    global _DRIVERS_CACHE
    if use_cache and _DRIVERS_CACHE is not None:
        return list(_DRIVERS_CACHE)

    drivers = [
        ("everywhere", "IPP Everywhere / Driverless (Recomendado para rede moderna)"),
    ]
    env = get_local_cups_env()
    try:
        out = subprocess.check_output(
            ["lpinfo", "-m"], env=env, text=True, stderr=subprocess.DEVNULL, timeout=timeout
        )
        seen = {"everywhere"}
        for line in out.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) != 2:
                continue
            drv_uri, desc = parts[0].strip(), parts[1].strip()
            if drv_uri in seen:
                continue
            seen.add(drv_uri)
            drivers.append((drv_uri, desc))
        if len(drivers) > 1:
            _DRIVERS_CACHE = list(drivers)
    except Exception as e:
        logger.debug("lpinfo -m falhou: %s", e)
    return drivers


def test_printer_endpoint(uri_or_ip, timeout=2.0):
    """
    Testa conectividade TCP para uma URI de impressora ou IP puro.
    Retorna (ok: bool, message: str, normalized_uri: str).
    """
    raw = (uri_or_ip or "").strip()
    if not raw:
        return False, "Informe o endereço IP ou URI da impressora.", ""

    if raw.lower().startswith("usb://"):
        return True, "URI USB local informada (verifique se o cabo USB está conectado).", raw

    if raw.lower().startswith("dnssd://"):
        return True, "URI mDNS/Avahi (dnssd://) detectada na rede.", raw

    # IP ou hostname puro (sem esquema): testa porta 631 (IPP) e 9100 (JetDirect/Socket)
    if "://" not in raw:
        host = raw.split(":")[0].strip()
        port_override = None
        if ":" in raw and raw.rsplit(":", 1)[1].isdigit():
            port_override = int(raw.rsplit(":", 1)[1])

        if port_override:
            try:
                with socket.create_connection((host, port_override), timeout=timeout):
                    uri = f"ipp://{host}:{port_override}/ipp/print" if port_override == 631 else f"socket://{host}:{port_override}"
                    return True, f"Conexão bem-sucedida em {host}:{port_override}.", uri
            except Exception as e:
                return False, f"Sem resposta em {host}:{port_override}: {e}", f"socket://{host}:{port_override}"

        open_ports = []
        for port in (631, 9100):
            try:
                with socket.create_connection((host, port), timeout=timeout):
                    open_ports.append(port)
            except Exception:
                pass
        if 631 in open_ports and 9100 in open_ports:
            return True, f"Impressora acessível em {host} (IPP 631 e Socket 9100 abertas).", f"ipp://{host}/ipp/print"
        if 631 in open_ports:
            return True, f"Impressora acessível em {host} via IPP (porta 631).", f"ipp://{host}/ipp/print"
        if 9100 in open_ports:
            return True, f"Impressora acessível em {host} via Socket/JetDirect (porta 9100).", f"socket://{host}:9100"
        return False, f"Nenhuma resposta de {host} nas portas 631 (IPP) ou 9100 (Socket).", f"ipp://{host}/ipp/print"

    try:
        parsed = urlparse(raw)
        scheme = (parsed.scheme or "").lower()
        host = parsed.hostname
        if not host:
            return False, f"URI inválida: '{raw}'.", raw
        default_ports = {"ipp": 631, "ipps": 631, "http": 80, "https": 443, "socket": 9100, "lpd": 515}
        port = parsed.port or default_ports.get(scheme, 9100)
        with socket.create_connection((host, port), timeout=timeout):
            return True, f"Conexão bem-sucedida em {host}:{port} ({scheme.upper()}).", raw
    except Exception as e:
        return False, f"Falha ao conectar em '{raw}': {e}", raw


def build_best_practices_script(queue_names):
    """
    Gera script bash seguro para aplicar Boas Práticas de servidor CUPS:
      - ErrorPolicy=retry-job (global e em todas as filas)
      - MaxClients=500
      - --no-debug-logging
    """
    lines = [
        "set -e",
        "cupsctl ErrorPolicy=retry-job MaxClients=500 --no-debug-logging",
    ]
    for q in queue_names or []:
        if q:
            lines.append(f"lpadmin -p {shlex.quote(q)} -o printer-error-policy=retry-job")
    lines.append("systemctl reload-or-restart cups || systemctl restart cups")
    return "\n".join(lines) + "\n"


def build_queue_action_script(action, queue_name):
    """Gera comando bash seguro para ação rápida sobre uma fila local."""
    q = shlex.quote(queue_name)
    if action == "pause":
        return f"cupsdisable {q}"
    if action == "resume":
        return f"cupsenable {q} && cupsaccept {q}"
    if action == "retry_job":
        return f"lpadmin -p {q} -o printer-error-policy=retry-job"
    if action == "set_default":
        return f"lpadmin -d {q}"
    if action == "share_on":
        return f"lpadmin -p {q} -o printer-is-shared=true"
    if action == "share_off":
        return f"lpadmin -p {q} -o printer-is-shared=false"
    if action == "remove":
        return f"lpadmin -x {q}"
    raise ValueError(f"Ação de fila desconhecida: {action}")


def build_install_batch_script(tasks, continue_on_error=True):
    """
    Gera um único script bash para instalar/reinstalar 1 ou N impressoras em sequência
    sob um único prompt `pkexec`, emitindo marcadores de progresso por item:
      __GIP_STEP_START__:<idx>:<queue>
      __GIP_STEP_OK__:<idx>:<queue>
      __GIP_STEP_ERR__:<idx>:<queue>
    """
    lines = [
        "#!/usr/bin/env bash",
        "set -u",
        "FAILED_COUNT=0",
    ]

    for idx, task in enumerate(tasks):
        queue = task["queue_name"].strip()
        uri = task["uri"].strip()
        driver = (task.get("driver") or "everywhere").strip()
        is_ppd_file = bool(task.get("driver_is_ppd_file", False))
        desc = (task.get("description") or queue).strip()
        loc = (task.get("location") or "").strip()
        shared = bool(task.get("shared", True))
        retry_job = bool(task.get("retry_job", True))
        reinstall = bool(task.get("reinstall", False))
        cancel_jobs = bool(task.get("cancel_active_jobs", False))
        backup_dir = task.get("backup_dir") or "/tmp/gip_ppd_backups"

        qq = shlex.quote(queue)
        qu = shlex.quote(uri)
        qd = shlex.quote(driver)
        qdesc = shlex.quote(desc)
        qloc = shlex.quote(loc)
        qbdir = shlex.quote(backup_dir)

        driver_flag = f"-P {qd}" if is_ppd_file else f"-m {qd}"
        shared_val = "true" if shared else "false"
        policy_opt = " -o printer-error-policy=retry-job" if retry_job else ""

        start_marker = shlex.quote(f"__GIP_STEP_START__:{idx}:{queue}")
        ok_marker = shlex.quote(f"__GIP_STEP_OK__:{idx}:{queue}")
        err_marker = shlex.quote(f"__GIP_STEP_ERR__:{idx}:{queue}")
        backup_msg = shlex.quote(f"[backup] PPD anterior salvo em {backup_dir}")

        lines.append(f"echo {start_marker}")
        lines.append("(")
        lines.append("  set -e")
        if reinstall:
            lines.append(f"  mkdir -p {qbdir}")
            lines.append(f"  _GIP_BKP_PPD={qbdir}/{qq}_$(date +%Y%m%d_%H%M%S).ppd")
            lines.append(
                f"  if [ -f /etc/cups/ppd/{qq}.ppd ]; then "
                f"cp -a /etc/cups/ppd/{qq}.ppd \"$_GIP_BKP_PPD\"; "
                f"echo {backup_msg}; fi"
            )
            if is_ppd_file and driver == f"/etc/cups/ppd/{queue}.ppd":
                driver_flag = '-P "$_GIP_BKP_PPD"'
            if cancel_jobs:
                lines.append(f"  cancel -a {qq} 2>/dev/null || true")
            lines.append(f"  lpadmin -x {qq} 2>/dev/null || true")

        lpadmin_cmd = (
            f"  lpadmin -p {qq} -E -v {qu} {driver_flag} "
            f"-D {qdesc} -L {qloc} -o printer-is-shared={shared_val}{policy_opt}"
        )
        lines.append(lpadmin_cmd)
        lines.append(f"  cupsenable {qq}")
        lines.append(f"  cupsaccept {qq}")
        lines.append(")")
        lines.append("if [ $? -eq 0 ]; then")
        lines.append(f"  echo {ok_marker}")
        lines.append("else")
        lines.append(f"  echo {err_marker}")
        lines.append("  FAILED_COUNT=$((FAILED_COUNT + 1))")
        if not continue_on_error:
            lines.append("  exit 1")
        lines.append("fi")

    lines.append("if [ \"$FAILED_COUNT\" -gt 0 ]; then exit 2; fi")
    return "\n".join(lines) + "\n"


# =============================================================================
# Issue #3 — Visualizador de error_log e Limpeza Segura de Spool/Jobs Antigos
# =============================================================================

def format_bytes_human(num_bytes):
    """Formata tamanho em bytes para leitura humana (B, KB, MB, GB)."""
    if num_bytes is None or num_bytes < 0:
        return "--"
    val = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{int(val)} B"
            return f"{val:.1f} {unit}".replace(".", ",")
        val /= 1024.0
    return f"{val:.1f} TB"


def _classify_cups_log_line(line):
    """Classifica uma linha de log do CUPS em 'E', 'W', 'I', 'D' ou 'OTHER'."""
    s = line.lstrip()
    if len(s) >= 2 and s[0] in ("E", "W", "I", "D", "X", "C", "A") and s[1] == " ":
        return "E" if s[0] in ("E", "X", "C", "A") else s[0]
    low = s.lower()
    if "error" in low or "failed" in low or "unable to" in low:
        return "E"
    if "warn" in low or "deprecated" in low:
        return "W"
    return "I"


def read_cups_error_log(max_lines=200, level_filter="ALL", log_path="/var/log/cups/error_log"):
    """
    Lê as últimas linhas do error_log do CUPS (com fallback para journalctl -u cups).
    level_filter: 'ALL' | 'ERRORS' | 'WARNINGS' (Erros + Avisos).
    """
    max_lines = max(20, min(int(max_lines or 200), 2000))
    result = {
        "source": log_path,
        "lines": [],
        "total_lines": 0,
        "error_count": 0,
        "warning_count": 0,
        "readable": False,
        "error_msg": "",
    }

    raw_lines = None
    if log_path and os.path.exists(log_path):
        try:
            with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                all_lines = f.read().splitlines()
            raw_lines = all_lines[-max_lines:]
            result["readable"] = True
        except PermissionError:
            result["error_msg"] = f"Sem permissão para ler {log_path}."
        except Exception as e:
            result["error_msg"] = f"Falha ao ler {log_path}: {e}"

    if raw_lines is None:
        # Fallback via journalctl -u cups quando error_log não existir ou exigir root
        try:
            env = get_local_cups_env()
            out = subprocess.check_output(
                ["journalctl", "-u", "cups", "-n", str(max_lines), "--no-pager"],
                env=env,
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=4.0,
            )
            raw_lines = out.splitlines()
            result["source"] = "journalctl -u cups"
            result["readable"] = True
            result["error_msg"] = ""
        except Exception:
            if not result["error_msg"]:
                result["error_msg"] = f"Arquivo {log_path} não encontrado e journalctl indisponível."
            return result

    result["total_lines"] = len(raw_lines)
    filtered = []
    err_count = 0
    warn_count = 0
    level_upper = (level_filter or "ALL").upper()

    for line in raw_lines:
        lvl = _classify_cups_log_line(line)
        if lvl == "E":
            err_count += 1
        elif lvl == "W":
            warn_count += 1

        if level_upper == "ERRORS" and lvl != "E":
            continue
        if level_upper == "WARNINGS" and lvl not in ("E", "W"):
            continue
        filtered.append((lvl, line))

    result["lines"] = filtered
    result["error_count"] = err_count
    result["warning_count"] = warn_count
    return result


def get_cups_spool_info(spool_dir="/var/spool/cups"):
    """
    Inspeciona uso de disco em /var/spool/cups (quando legível) e lista jobs
    ativos e concluídos no CUPS local via lpstat.
    """
    info = {
        "spool_dir": spool_dir,
        "disk_readable": False,
        "disk_bytes": None,
        "disk_human": "Restrito ao grupo cups",
        "file_count": None,
        "active_jobs": [],
        "completed_jobs": [],
        "completed_bytes": 0,
        "completed_human": "0 B",
    }

    if spool_dir and os.path.isdir(spool_dir):
        try:
            total_bytes = 0
            total_files = 0
            for root, _dirs, files in os.walk(spool_dir):
                for fname in files:
                    fpath = os.path.join(root, fname)
                    try:
                        total_bytes += os.path.getsize(fpath)
                        total_files += 1
                    except OSError:
                        pass
            info["disk_readable"] = True
            info["disk_bytes"] = total_bytes
            info["disk_human"] = format_bytes_human(total_bytes)
            info["file_count"] = total_files
        except PermissionError:
            pass
        except Exception as e:
            logger.debug("Falha ao inspecionar spool %s: %s", spool_dir, e)

    env = get_local_cups_env()
    try:
        out_act = subprocess.check_output(
            ["lpstat", "-W", "not-completed", "-o"],
            env=env,
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=3.0,
        )
        info["active_jobs"] = [ln.split()[0] for ln in out_act.splitlines() if ln.strip()]
    except Exception:
        pass

    try:
        out_comp = subprocess.check_output(
            ["lpstat", "-W", "completed", "-o"],
            env=env,
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=3.0,
        )
        comp_ids = []
        comp_bytes = 0
        for ln in out_comp.splitlines():
            parts = ln.split()
            if not parts:
                continue
            comp_ids.append(parts[0])
            if len(parts) >= 3 and parts[2].isdigit():
                comp_bytes += int(parts[2])
        info["completed_jobs"] = comp_ids
        info["completed_bytes"] = comp_bytes
        info["completed_human"] = format_bytes_human(comp_bytes)
    except Exception:
        pass

    return info


def build_cleanup_spool_script(completed_job_ids=None, purge_all=False):
    """
    Gera script bash seguro para limpar spool/jobs antigos do CUPS:
      - purge_all=True: executa `cancel -a -x` (cancela ativos e purga todo o histórico/spool).
      - purge_all=False: purga apenas os IDs concluídos informados com `cancel -x <ids>`,
        preservando trabalhos ativos em andamento.
    """
    if purge_all:
        return "set -e\ncancel -a -x\n"

    clean_ids = [str(jid).strip() for jid in (completed_job_ids or []) if str(jid).strip()]
    if not clean_ids:
        return "set -e\ncancel -a -x\n"

    lines = ["set -e"]
    chunk_size = 50
    for i in range(0, len(clean_ids), chunk_size):
        chunk = " ".join(shlex.quote(jid) for jid in clean_ids[i:i + chunk_size])
        lines.append(f"cancel -x {chunk} || true")
    return "\n".join(lines) + "\n"
