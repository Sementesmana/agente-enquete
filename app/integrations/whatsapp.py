"""
Cliente do agente-whatsapp — envio outbound via porta única do hub.

Princípio Maná (ADR 2026-06-13): nunca bater direto na Z-API. Sempre via
agente-whatsapp, o hub outbound consolidado, com o campo `agente` na origem.

Este agente usa:
  - /send-image  → imagens numeradas das opções + imagem do resultado
  - /send-poll   → a enquete nativa (endpoint ADITIVO no hub — ver nota do agente)
  - /send-whatsapp → mensagens de texto (confirmação de voto, aviso "todos votaram")
  - /grupos      → resolver o id do grupo pelo nome
"""

from __future__ import annotations

import logging
from typing import Any, Optional

import requests

from app import config

log = logging.getLogger(__name__)

AGENTE = "agente-enquete"


def _headers() -> dict[str, str]:
    cfg = config.get()
    return {"X-API-Key": cfg.WHATSAPP_API_KEY, "Content-Type": "application/json"}


def enviar_texto(destino: str, mensagem: str, classe: str = "conversacional",
                 idempotency_key: Optional[str] = None, timeout: int = 15) -> dict[str, Any]:
    """Envia texto ao grupo/DM via /send-whatsapp."""
    import uuid
    cfg = config.get()
    url = f"{cfg.WHATSAPP_URL.rstrip('/')}/send-whatsapp"
    payload = {
        "telefone": destino,
        "mensagem": mensagem,
        "classe": classe,
        "idempotency_key": idempotency_key or uuid.uuid4().hex,
        "agente": AGENTE,
    }
    masc = config.mascarar_tel(destino) if not str(destino).endswith("-group") else "grupo"
    try:
        r = requests.post(url, json=payload, headers=_headers(), timeout=timeout)
        if r.status_code != 200:
            log.error("[WA] HTTP %d (%s): %s", r.status_code, masc, r.text[:200])
            return {"sucesso": False, "erro": f"HTTP {r.status_code}"}
        data = r.json() if r.text else {}
        zaap_id = data.get("zaapi_id") or data.get("zaap_id") or data.get("id") or ""
        log.info("[WA] texto enviado (%s, zaap_id=%s)", masc, zaap_id)
        return {"sucesso": True, "zaap_id": zaap_id, "raw": data}
    except requests.RequestException as e:
        log.error("[WA] erro de rede (%s): %s", masc, e)
        return {"sucesso": False, "erro": str(e)}


def enviar_imagem(destino: str, img_b64: str, caption: Optional[str] = None,
                  extension: str = "png", timeout: int = 30) -> dict[str, Any]:
    """Imagem inline (preview no chat) via /send-image."""
    cfg = config.get()
    if not destino:
        return {"sucesso": False, "erro": "destino vazio"}
    url = f"{cfg.WHATSAPP_URL.rstrip('/')}/send-image"
    payload = {"telefone": destino, "imagem": img_b64, "extension": extension, "agente": AGENTE}
    if caption:
        payload["caption"] = caption
    masc = config.mascarar_tel(destino) if not str(destino).endswith("-group") else "grupo"
    try:
        r = requests.post(url, json=payload, headers=_headers(), timeout=timeout)
        if r.status_code != 200:
            log.error("[WA-IMG] HTTP %d (%s): %s", r.status_code, masc, r.text[:200])
            return {"sucesso": False, "erro": f"HTTP {r.status_code}"}
        data = r.json() if r.text else {}
        zaap_id = data.get("zaapi_id") or data.get("zaap_id") or data.get("id") or ""
        log.info("[WA-IMG] imagem enviada (%s, zaap_id=%s)", masc, zaap_id)
        return {"sucesso": True, "zaap_id": zaap_id, "raw": data}
    except requests.RequestException as e:
        log.error("[WA-IMG] erro de rede (%s): %s", masc, e)
        return {"sucesso": False, "erro": str(e)}


def enviar_enquete(destino: str, pergunta: str, opcoes: list[str],
                   voto_unico: bool = True, timeout: int = 20) -> dict[str, Any]:
    """
    Posta a enquete nativa via porta única do hub (/send-poll — ADITIVO).

    O hub encapsula a Z-API `send-poll`: body {phone, message, poll:[{name}], pollMaxOptions}.
    voto_unico=True → pollMaxOptions=1 (uma escolha por pessoa).

    Returns dict {sucesso, poll_message_id?, zaap_id?, erro?}. O poll_message_id
    (stanzaId) é o que casa os votos que voltam pelo webhook.
    """
    import uuid
    cfg = config.get()
    if not destino:
        return {"sucesso": False, "erro": "destino vazio"}
    if not (2 <= len(opcoes) <= 12):
        return {"sucesso": False, "erro": f"enquete precisa de 2 a 12 opcoes (recebi {len(opcoes)})"}
    url = f"{cfg.WHATSAPP_URL.rstrip('/')}/send-poll"
    payload = {
        "telefone": destino,
        "pergunta": pergunta,
        "opcoes": opcoes,
        "voto_unico": bool(voto_unico),
        "idempotency_key": uuid.uuid4().hex,
        "agente": AGENTE,
    }
    try:
        r = requests.post(url, json=payload, headers=_headers(), timeout=timeout)
        if r.status_code != 200:
            log.error("[WA-POLL] HTTP %d: %s", r.status_code, r.text[:200])
            return {"sucesso": False, "erro": f"HTTP {r.status_code}: {r.text[:150]}"}
        data = r.json() if r.text else {}
        pmid = (data.get("poll_message_id") or data.get("messageId")
                or data.get("zaapi_id") or data.get("id") or "")
        log.info("[WA-POLL] enquete postada (grupo, poll_message_id=%s)", pmid)
        return {"sucesso": True, "poll_message_id": pmid, "raw": data}
    except requests.RequestException as e:
        log.error("[WA-POLL] erro de rede: %s", e)
        return {"sucesso": False, "erro": str(e)}


def listar_grupos(timeout: int = 15) -> dict[str, Any]:
    """Lista grupos disponíveis via /grupos do hub (pra resolver id pelo nome)."""
    cfg = config.get()
    url = f"{cfg.WHATSAPP_URL.rstrip('/')}/grupos"
    try:
        r = requests.get(url, headers=_headers(), timeout=timeout)
        if r.status_code != 200:
            return {"sucesso": False, "erro": f"HTTP {r.status_code}"}
        return {"sucesso": True, "grupos": r.json() if r.text else []}
    except requests.RequestException as e:
        return {"sucesso": False, "erro": str(e)}


def healthcheck() -> bool:
    cfg = config.get()
    try:
        r = requests.get(f"{cfg.WHATSAPP_URL.rstrip('/')}/health", timeout=5)
        return r.status_code == 200
    except requests.RequestException:
        return False
