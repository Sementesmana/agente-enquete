"""
Orquestra as ações de alto nível do agente-enquete, colando o serviço de
enquetes (banco) com o hub de WhatsApp (porta única).

  disparar_enquete → posta imagens numeradas + enquete nativa; marca ABERTA.
  pos_voto         → confirma no grupo; se todos votaram, avisa operador 1x.
  encerrar_enquete → gera imagem do resultado, posta no grupo, marca ENCERRADA.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from app.integrations import whatsapp
from app.services import enquetes as svc
from app.services import resultado_img

log = logging.getLogger(__name__)


def disparar_enquete(enq_id: int, por: str = "") -> dict[str, Any]:
    enq = svc.obter_enquete(enq_id)
    if not enq:
        return {"erro": "enquete não encontrada"}
    if enq["status"] == "ABERTA":
        return {"erro": "enquete já está aberta"}
    if enq["status"] == "ENCERRADA":
        return {"erro": "enquete já foi encerrada"}

    grupo = enq["grupo_wa_id"]
    opcoes = svc.opcoes_com_imagem(enq_id)
    if len(opcoes) < 2:
        return {"erro": "enquete precisa de ao menos 2 opções"}

    # 1) imagens numeradas (uma por opção que tiver imagem)
    imgs_enviadas = 0
    if enq["enviar_imagens"]:
        for op in opcoes:
            if op.get("imagem_b64"):
                cap = f"{op['ordem']:02d} — {op['rotulo']}"
                if op.get("descricao"):
                    cap += f"\n{op['descricao']}"
                r = whatsapp.enviar_imagem(grupo, op["imagem_b64"], caption=cap)
                if r.get("sucesso"):
                    imgs_enviadas += 1

    # 2) enquete nativa
    rotulos = [f"{op['ordem']:02d} — {op['rotulo']}" for op in opcoes]
    r = whatsapp.enviar_enquete(grupo, enq["pergunta"], rotulos,
                                voto_unico=enq["voto_unico"])
    if not r.get("sucesso"):
        return {"erro": f"falha ao postar enquete: {r.get('erro')}", "imagens_enviadas": imgs_enviadas}

    # 3) participantes esperados (snapshot do grupo, se o hub souber listar)
    esperado = _esperado_total(grupo)
    svc.marcar_aberta(enq_id, r.get("poll_message_id", ""), esperado)
    log.info("[DISPARO] enquete %s ABERTA por %s (imgs=%d, esperado=%s)",
             enq_id, por or "?", imgs_enviadas, esperado)
    return {"sucesso": True, "status": "ABERTA", "imagens_enviadas": imgs_enviadas,
            "poll_message_id": r.get("poll_message_id", ""), "esperado_total": esperado}


def pos_voto(enq_id: int, votante_nome: Optional[str] = None, fora_recorte: bool = False) -> None:
    """Confirma o voto no grupo e, se todos votaram, avisa o operador (1x)."""
    enq = svc.obter_enquete(enq_id)
    if not enq or enq["status"] != "ABERTA":
        return
    grupo = enq["grupo_wa_id"]
    c = svc.contar(enq_id)
    quem = (votante_nome or "alguém").split()[0]
    if fora_recorte:
        return  # voto fora do recorte não confirma nem conta
    parcial = f"{c['votos']}" + (f"/{c['esperado']}" if c.get("esperado") else "")
    # enquete pro grupo = transacional (outbox prioridade 5; e433cc4)
    whatsapp.enviar_texto(grupo, f"✅ Voto de {quem} registrado. ({parcial})",
                          classe="transacional")

    esperado = c.get("esperado")
    if esperado and c["votos"] >= esperado and not enq.get("avisou_todos"):
        _avisar_todos_votaram(enq_id)


def _avisar_todos_votaram(enq_id: int) -> None:
    enq = svc.obter_enquete(enq_id)
    if not enq:
        return
    grupo = enq["grupo_wa_id"]
    msg = (f"🗳️ *Todos já votaram* na enquete *{enq['titulo']}*.\n"
           f"O operador pode encerrar quando quiser mandando: "
           f"*encerrar enquete {enq['titulo']}*")
    whatsapp.enviar_texto(grupo, msg, classe="transacional")
    from app.models import db
    with db.cursor() as cur:
        cur.execute("UPDATE enquetes SET avisou_todos = TRUE WHERE id = %s", (enq_id,))
    log.info("[TODOS] enquete %s — todos votaram, avisado o grupo", enq_id)


def encerrar_enquete(enq_id: int, por: str = "") -> dict[str, Any]:
    enq = svc.obter_enquete(enq_id)
    if not enq:
        return {"erro": "enquete não encontrada"}
    if enq["status"] == "ENCERRADA":
        return {"erro": "enquete já encerrada"}
    if enq["status"] != "ABERTA":
        return {"erro": "enquete não está aberta"}

    grupo = enq["grupo_wa_id"]
    itens = svc.resultado(enq_id)
    total = sum(it["votos"] for it in itens)
    c = svc.contar(enq_id)

    png_b64 = resultado_img.gerar_b64_resultado(
        enq["titulo"], enq["pergunta"], itens, total, esperado=c.get("esperado"))
    vencedora = max(itens, key=lambda x: x["votos"]) if itens and total else None
    cap = f"🏆 Resultado — {enq['titulo']}"
    if vencedora and total:
        cap += f"\nMais votada: {vencedora['ordem']:02d} — {vencedora['rotulo']} ({vencedora['votos']} votos)"
    r = whatsapp.enviar_imagem(grupo, png_b64, caption=cap)

    svc.marcar_encerrada(enq_id)
    log.info("[ENCERRAMENTO] enquete %s ENCERRADA por %s (total=%d)", enq_id, por or "?", total)
    return {"sucesso": True, "status": "ENCERRADA", "total_votos": total,
            "imagem_enviada": r.get("sucesso", False), "resultado": itens}


def _esperado_total(grupo_wa_id: str) -> Optional[int]:
    """
    Nº de participantes esperados = membros do grupo (a régua de elegibilidade).
    Depende do hub expor metadados do grupo (/grupo-metadata — ADITIVO futuro).
    Enquanto não expõe, retorna None → o 'todos votaram' fica dormente e o
    operador encerra manualmente (o gate é dele de qualquer forma).
    """
    try:
        info = whatsapp.listar_grupos()
        if info.get("sucesso"):
            for g in info.get("grupos", []):
                gid = str(g.get("id") or g.get("phone") or g.get("grupo_id") or "")
                if gid == grupo_wa_id:
                    n = g.get("participantsCount") or g.get("size") or g.get("membros")
                    if isinstance(n, int) and n > 0:
                        return n
    except Exception as e:
        log.warning("[ESPERADO] não consegui contar membros: %s", e)
    return None
