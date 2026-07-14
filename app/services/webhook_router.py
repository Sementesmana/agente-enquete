"""
Processa o que chega do agente-router:

  1. COMANDO de operador (texto/áudio-transcrito) num grupo:
       "gerar enquete <nome>"   → dispara a enquete no grupo
       "encerrar enquete <nome>" / "finalizar enquete <nome>" → encerra + publica
     Só operador na allowlist executa (o número vem no payload).

  2. VOTO de enquete (pollUpdateMessage da Z-API, repassado pelo router):
       agrega por votante (1 voto/telefone), confirma no grupo, e se todos
       votaram avisa o operador que pode encerrar.

Zero-LLM: comando casado por palavra-chave (unicode-normalizado → pega voz também).
"""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any, Optional

from app.services import enquetes as svc
from app.services import orchestrator

log = logging.getLogger(__name__)


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s).strip().lower()


# gerar/abrir/iniciar/disparar | encerrar/finalizar/fechar
_RE_GERAR = re.compile(r"\b(gerar|abrir|iniciar|disparar|criar|lancar)\s+(a\s+)?enquete\b")
_RE_ENCERRAR = re.compile(r"\b(encerrar|finalizar|fechar|terminar)\s+(a\s+)?enquete\b")


def _extrair_nome(texto_norm: str) -> str:
    """Tira o verbo+'enquete' e devolve o resto (o nome/termo da enquete)."""
    t = _RE_GERAR.sub("", texto_norm)
    t = _RE_ENCERRAR.sub("", t)
    return t.strip(" :-—\t")


def processar(payload: dict[str, Any]) -> dict[str, Any]:
    """Ponto de entrada — decide se é voto ou comando."""
    # Auto-cadastra o grupo na 1ª vez que um evento dele chega (resolve o cache
    # do Z-API que não lista grupo novo). O router só relaya evento de grupo de
    # enquete, então isso não polui com grupos alheios.
    grupo_wa_id = (payload.get("phone") or payload.get("grupo_id") or payload.get("chatId") or "").strip()
    if grupo_wa_id.endswith(("-group", "@g.us")):
        try:
            svc.garantir_grupo(grupo_wa_id, payload.get("chatName") or payload.get("groupName"))
        except Exception as e:
            log.warning("[GRUPO] auto-cadastro falhou: %s", e)

    tipo = (payload.get("typeMessage") or payload.get("type") or "").strip()
    # Voto de enquete
    if "poll" in tipo.lower() or payload.get("pollVote") or payload.get("votes"):
        return _processar_voto(payload)
    # Comando textual
    return _processar_comando(payload)


# ── Comando de operador ──────────────────────────────────────────────────────

def _processar_comando(payload: dict[str, Any]) -> dict[str, Any]:
    texto = (
        (payload.get("text") or {}).get("message")
        or payload.get("texto") or payload.get("mensagem") or payload.get("message") or ""
    ).strip()
    grupo_wa_id = (payload.get("phone") or payload.get("grupo_id") or payload.get("chatId") or "").strip()
    # quem mandou (no grupo, o participante vem em participantPhone/senderPhone)
    remetente = (payload.get("participantPhone") or payload.get("senderPhone")
                 or payload.get("author") or payload.get("remetente") or "").strip()

    if not texto:
        return {"ignorado": "sem texto"}
    tn = _norm(texto)
    is_gerar = bool(_RE_GERAR.search(tn))
    is_encerrar = bool(_RE_ENCERRAR.search(tn))
    if not (is_gerar or is_encerrar):
        return {"ignorado": "sem comando de enquete"}

    # Autorização — só operador na allowlist
    op = svc.operador_autorizado(remetente)
    if not op:
        log.warning("[CMD] não-autorizado tentou comandar (%s)", svc.norm_tel(remetente)[-4:] or "?")
        return {"ignorado": "remetente não autorizado"}

    termo = _extrair_nome(tn)

    if is_gerar:
        enq = svc.buscar_enquete_por_nome(termo, status="RASCUNHO") \
            or svc.buscar_enquete_por_nome(termo)
        if not enq:
            return {"erro": f"não achei enquete em rascunho pra '{termo}'"}
        return orchestrator.disparar_enquete(enq["id"], por=op["nome"])

    # encerrar
    enq = svc.buscar_enquete_por_nome(termo, status="ABERTA") \
        or svc.enquete_aberta_do_grupo(grupo_wa_id)
    if not enq:
        return {"erro": f"não achei enquete aberta pra '{termo}'"}
    return orchestrator.encerrar_enquete(enq["id"], por=op["nome"])


# ── Voto ─────────────────────────────────────────────────────────────────────

def _extrair_votos(payload: dict[str, Any]) -> tuple[str, Optional[str], list[str]]:
    """
    Normaliza formatos possíveis do webhook de voto.
    Retorna (votante_tel, votante_nome, opcoes_selecionadas[str]).
    Z-API (pollUpdateMessage): votante em 'participantPhone'/'phone'; seleção em
    'poll.selectedOptions'|'votes'|'pollVote.selectedOptions' (lista de nomes).
    """
    tel = (payload.get("participantPhone") or payload.get("senderPhone")
           or payload.get("phone") or payload.get("author") or "").strip()
    nome = (payload.get("senderName") or payload.get("participantName")
            or payload.get("chatName") or None)

    sel: list[str] = []
    cand = (payload.get("pollVote") or payload.get("poll") or {})
    for chave in ("selectedOptions", "options", "votes"):
        v = cand.get(chave) if isinstance(cand, dict) else None
        v = v if v is not None else payload.get(chave)
        if isinstance(v, list) and v:
            for item in v:
                if isinstance(item, dict):
                    sel.append(str(item.get("name") or item.get("optionName") or item.get("rotulo") or "").strip())
                else:
                    sel.append(str(item).strip())
            break
    sel = [s for s in sel if s]
    return tel, nome, sel


def _ordem_do_rotulo(rotulo: str) -> Optional[int]:
    """Extrai o número inicial do rótulo ('04 — DNA Seed' → 4)."""
    m = re.match(r"\s*0*(\d{1,2})", rotulo or "")
    return int(m.group(1)) if m else None


def _processar_voto(payload: dict[str, Any]) -> dict[str, Any]:
    grupo_wa_id = (payload.get("phone") or payload.get("grupo_id") or payload.get("chatId") or "").strip()
    enq = svc.enquete_aberta_do_grupo(grupo_wa_id)
    if not enq:
        return {"ignorado": "sem enquete aberta nesse grupo"}

    tel, nome, selecionadas = _extrair_votos(payload)
    if not tel:
        return {"ignorado": "voto sem remetente"}
    if not selecionadas:
        # WhatsApp manda um update vazio quando a pessoa DESmarca — ignorar silenciosamente
        return {"ignorado": "seleção vazia (desmarcou)"}

    rotulo = selecionadas[0]  # voto único
    ordem = _ordem_do_rotulo(rotulo)
    res = svc.registrar_voto(enq["id"], tel, ordem_opcao=ordem,
                             opcao_rotulo=rotulo, votante_nome=nome)
    if not res.get("sucesso"):
        return res

    orchestrator.pos_voto(enq["id"], votante_nome=nome, fora_recorte=res.get("fora_recorte", False))
    return {"sucesso": True, "voto": "registrado", "novo": res.get("novo")}
