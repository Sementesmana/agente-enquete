"""
Regras de negócio do agente-enquete.

Fluxo:
  criar_enquete (RASCUNHO) → disparar (ABERTA: posta imagens + enquete nativa)
  → registrar_voto (webhook do router; 1 voto/telefone, troca atualiza)
  → (todos votaram → avisa operador) → encerrar (ENCERRADA: publica resultado
     no painel + imagem no grupo).

Zero-LLM: nenhuma chamada a modelo de IA. Comando casado por palavra-chave.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

from app.models import db

log = logging.getLogger(__name__)


# ── Normalização ─────────────────────────────────────────────────────────────

def norm_tel(numero: str) -> str:
    """Só dígitos. Ex: '+55 (19) 99999-9999' → '5519999999999'."""
    return "".join(c for c in str(numero or "") if c.isdigit())


def _norm_txt(s: str) -> str:
    """lower + sem acento + colapsa espaços (pra casar comando)."""
    import unicodedata
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s).strip().lower()


# ── Operadores (allowlist de quem comanda) ───────────────────────────────────

def operador_autorizado(tel: str) -> Optional[dict]:
    d = norm_tel(tel)
    if len(d) < 8:
        return None
    ult8 = d[-8:]
    with db.cursor() as cur:
        # Match tolerante por ÚLTIMOS 8 DÍGITOS (padrão Maná, igual agente-tms):
        # resolve o 9º dígito do celular BR (o número cadastrado no painel e o
        # que o WhatsApp/Z-API envia divergem no "9"). Últimos 8 são únicos o
        # suficiente e estáveis com ou sem o 9.
        cur.execute(
            "SELECT * FROM operadores WHERE ativo = TRUE "
            "AND right(regexp_replace(whatsapp_numero, '[^0-9]', '', 'g'), 8) = %s "
            "ORDER BY id LIMIT 1", (ult8,))
        return cur.fetchone()


def listar_operadores() -> list[dict]:
    with db.cursor() as cur:
        cur.execute("SELECT * FROM operadores ORDER BY nome")
        return [dict(r) for r in cur.fetchall()]


def criar_operador(nome: str, whatsapp: str) -> dict:
    nome = (nome or "").strip()
    tel = norm_tel(whatsapp)
    if not nome:
        raise ValueError("nome obrigatório")
    if not re.match(r"^55[0-9]{10,11}$", tel):
        raise ValueError("whatsapp inválido — formato 55DDDNNNNNNNNN")
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO operadores (nome, whatsapp_numero) VALUES (%s, %s) "
            "ON CONFLICT (whatsapp_numero) DO UPDATE SET nome = EXCLUDED.nome, ativo = TRUE "
            "RETURNING *", (nome, tel))
        return dict(cur.fetchone())


def remover_operador(op_id: int) -> bool:
    with db.cursor() as cur:
        cur.execute("DELETE FROM operadores WHERE id = %s", (op_id,))
        return cur.rowcount > 0


# ── Grupos ───────────────────────────────────────────────────────────────────

def listar_grupos() -> list[dict]:
    with db.cursor() as cur:
        cur.execute("SELECT * FROM grupos ORDER BY nome")
        return [dict(r) for r in cur.fetchall()]


def criar_grupo(grupo_id: str, nome: str) -> dict:
    grupo_id = (grupo_id or "").strip()
    nome = (nome or "").strip()
    if not grupo_id or not nome:
        raise ValueError("grupo_id e nome obrigatórios")
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO grupos (grupo_id, nome) VALUES (%s, %s) "
            "ON CONFLICT (grupo_id) DO UPDATE SET nome = EXCLUDED.nome, ativo = TRUE "
            "RETURNING *", (grupo_id, nome))
        return dict(cur.fetchone())


def garantir_grupo(grupo_wa_id: str, nome: Optional[str] = None) -> Optional[int]:
    """
    Auto-cadastra o grupo na 1ª vez que um evento dele chega (via router).
    Resolve o gap do cache do Z-API (/grupos não lista grupo novo). Idempotente:
    se já existe, não sobrescreve o nome que o Xayer possa ter ajustado no painel.
    """
    grupo_wa_id = (grupo_wa_id or "").strip()
    if not grupo_wa_id:
        return None
    nome = (nome or "").strip() or grupo_wa_id
    with db.cursor() as cur:
        cur.execute("SELECT id FROM grupos WHERE grupo_id = %s", (grupo_wa_id,))
        r = cur.fetchone()
        if r:
            return r["id"]
        cur.execute(
            "INSERT INTO grupos (grupo_id, nome) VALUES (%s, %s) "
            "ON CONFLICT (grupo_id) DO NOTHING RETURNING id", (grupo_wa_id, nome))
        row = cur.fetchone()
    log.info("[GRUPO] auto-cadastrado %s ('%s')", grupo_wa_id[-8:], nome[:30])
    return row["id"] if row else None


# ── Enquetes ─────────────────────────────────────────────────────────────────

def criar_enquete(titulo: str, pergunta: str, grupo_id: int, opcoes: list[dict],
                  voto_unico: bool = True, enviar_imagens: bool = True,
                  imagem_capa_b64: Optional[str] = None) -> dict:
    """opcoes: [{rotulo, descricao?, imagem_b64?}, ...] na ordem desejada.
    imagem_capa_b64: arte pronta enviada no disparo (no lugar da composição)."""
    titulo = (titulo or "").strip()
    pergunta = (pergunta or "").strip()
    if not titulo or not pergunta:
        raise ValueError("titulo e pergunta obrigatórios")
    if not (2 <= len(opcoes) <= 12):
        raise ValueError("enquete precisa de 2 a 12 opções")
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO enquetes (titulo, pergunta, grupo_id, voto_unico, enviar_imagens, imagem_capa_b64) "
            "VALUES (%s, %s, %s, %s, %s, %s) RETURNING *",
            (titulo, pergunta, grupo_id, bool(voto_unico), bool(enviar_imagens),
             (imagem_capa_b64 or None)))
        enq = dict(cur.fetchone())
        for i, op in enumerate(opcoes, start=1):
            cur.execute(
                "INSERT INTO opcoes (enquete_id, ordem, rotulo, descricao, imagem_b64) "
                "VALUES (%s, %s, %s, %s, %s)",
                (enq["id"], i, (op.get("rotulo") or "").strip(),
                 (op.get("descricao") or "").strip() or None, op.get("imagem_b64") or None))
    log.info("[ENQ] criada id=%s '%s' (%d opções)", enq["id"], titulo, len(opcoes))
    return obter_enquete(enq["id"])


def obter_enquete(enq_id: int) -> Optional[dict]:
    with db.cursor() as cur:
        cur.execute("""
            SELECT e.*, g.grupo_id AS grupo_wa_id, g.nome AS grupo_nome
            FROM enquetes e JOIN grupos g ON g.id = e.grupo_id WHERE e.id = %s""", (enq_id,))
        enq = cur.fetchone()
        if not enq:
            return None
        enq = dict(enq)
        # não devolve o base64 pesado da capa — só um flag
        enq["tem_capa"] = bool(enq.pop("imagem_capa_b64", None))
        cur.execute("SELECT id, ordem, rotulo, descricao, "
                    "(imagem_b64 IS NOT NULL) AS tem_imagem FROM opcoes "
                    "WHERE enquete_id = %s ORDER BY ordem", (enq_id,))
        enq["opcoes"] = [dict(r) for r in cur.fetchall()]
        return enq


def capa_b64(enq_id: int) -> Optional[str]:
    """Base64 da imagem de capa (arte pronta) da enquete, ou None."""
    with db.cursor() as cur:
        cur.execute("SELECT imagem_capa_b64 FROM enquetes WHERE id = %s", (enq_id,))
        r = cur.fetchone()
        return (r["imagem_capa_b64"] if r else None) or None


def listar_enquetes() -> list[dict]:
    with db.cursor() as cur:
        cur.execute("""
            SELECT e.id, e.titulo, e.status, e.criado_em, e.aberta_em, e.encerrada_em,
                   e.esperado_total, g.nome AS grupo_nome,
                   (SELECT COUNT(*) FROM opcoes o WHERE o.enquete_id = e.id) AS n_opcoes,
                   (SELECT COUNT(*) FROM votos v WHERE v.enquete_id = e.id AND v.fora_recorte = FALSE) AS n_votos
            FROM enquetes e JOIN grupos g ON g.id = e.grupo_id
            ORDER BY e.criado_em DESC""")
        return [dict(r) for r in cur.fetchall()]


def opcoes_com_imagem(enq_id: int) -> list[dict]:
    with db.cursor() as cur:
        cur.execute("SELECT id, ordem, rotulo, descricao, imagem_b64 FROM opcoes "
                    "WHERE enquete_id = %s ORDER BY ordem", (enq_id,))
        return [dict(r) for r in cur.fetchall()]


def marcar_aberta(enq_id: int, poll_message_id: str, esperado_total: Optional[int]) -> None:
    with db.cursor() as cur:
        cur.execute(
            "UPDATE enquetes SET status='ABERTA', aberta_em=NOW(), "
            "poll_message_id=%s, esperado_total=%s WHERE id=%s",
            (poll_message_id or None, esperado_total, enq_id))


def marcar_encerrada(enq_id: int) -> None:
    with db.cursor() as cur:
        cur.execute("UPDATE enquetes SET status='ENCERRADA', encerrada_em=NOW() WHERE id=%s", (enq_id,))


def enquete_aberta_do_grupo(grupo_wa_id: str) -> Optional[dict]:
    with db.cursor() as cur:
        cur.execute("""
            SELECT e.* FROM enquetes e JOIN grupos g ON g.id = e.grupo_id
            WHERE g.grupo_id = %s AND e.status = 'ABERTA' LIMIT 1""", (grupo_wa_id,))
        r = cur.fetchone()
        return dict(r) if r else None


def buscar_enquete_por_nome(termo: str, status: Optional[str] = None) -> Optional[dict]:
    """Casa uma enquete pelo título (usado no comando 'gerar/encerrar enquete X')."""
    termo = _norm_txt(termo)
    if not termo:
        return None
    with db.cursor() as cur:
        q = "SELECT id, titulo, status FROM enquetes"
        params: list[Any] = []
        if status:
            q += " WHERE status = %s"
            params.append(status)
        q += " ORDER BY criado_em DESC"
        cur.execute(q, params)
        rows = [dict(r) for r in cur.fetchall()]
    for r in rows:
        if termo in _norm_txt(r["titulo"]):
            return r
    return None


# ── Votos ────────────────────────────────────────────────────────────────────

def registrar_voto(enquete_id: int, votante_tel: str, ordem_opcao: Optional[int],
                   opcao_rotulo: Optional[str], votante_nome: Optional[str]) -> dict:
    """
    Registra/atualiza o voto de um telefone (1 voto por telefone; troca atualiza).
    Casa a opção por `ordem_opcao` (preferido) ou pelo texto do rótulo.
    Marca fora_recorte se houver exceção EXCLUIR pra esse telefone.
    """
    tel = norm_tel(votante_tel)
    if not tel:
        return {"sucesso": False, "erro": "telefone vazio"}
    with db.cursor() as cur:
        # exceção EXCLUIR → conta como fora do recorte
        cur.execute("SELECT 1 FROM excecoes WHERE enquete_id=%s AND votante_tel=%s AND tipo='EXCLUIR'",
                    (enquete_id, tel))
        fora = cur.fetchone() is not None

        opcao_id = None
        ordem = ordem_opcao
        if ordem_opcao is not None:
            cur.execute("SELECT id, ordem FROM opcoes WHERE enquete_id=%s AND ordem=%s",
                        (enquete_id, ordem_opcao))
        elif opcao_rotulo:
            cur.execute("SELECT id, ordem FROM opcoes WHERE enquete_id=%s AND lower(rotulo)=lower(%s)",
                        (enquete_id, opcao_rotulo.strip()))
        else:
            cur.execute("SELECT id, ordem FROM opcoes WHERE FALSE")
        row = cur.fetchone()
        if row:
            opcao_id, ordem = row["id"], row["ordem"]

        cur.execute("""
            INSERT INTO votos (enquete_id, votante_tel, votante_nome, opcao_id, ordem_opcao, fora_recorte)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (enquete_id, votante_tel) DO UPDATE SET
                opcao_id = EXCLUDED.opcao_id, ordem_opcao = EXCLUDED.ordem_opcao,
                votante_nome = COALESCE(EXCLUDED.votante_nome, votos.votante_nome),
                fora_recorte = EXCLUDED.fora_recorte, atualizado_em = NOW()
            RETURNING (xmax = 0) AS inserido""",
            (enquete_id, tel, (votante_nome or None), opcao_id, ordem, fora))
        inserido = cur.fetchone()["inserido"]
    return {"sucesso": True, "novo": inserido, "opcao_id": opcao_id,
            "ordem": ordem, "fora_recorte": fora}


def contar(enquete_id: int) -> dict:
    with db.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS n FROM votos WHERE enquete_id=%s AND fora_recorte=FALSE",
                    (enquete_id,))
        votos = cur.fetchone()["n"]
        cur.execute("SELECT esperado_total FROM enquetes WHERE id=%s", (enquete_id,))
        esp = cur.fetchone()["esperado_total"]
    return {"votos": votos, "esperado": esp}


def atualizar_capa(enquete_id: int, imagem_capa_b64: Optional[str]) -> bool:
    """Troca (ou remove, se None) a imagem de capa de uma enquete existente."""
    with db.cursor() as cur:
        cur.execute("UPDATE enquetes SET imagem_capa_b64 = %s WHERE id = %s",
                    (imagem_capa_b64 or None, enquete_id))
        return cur.rowcount > 0


def excluir_enquete(enquete_id: int) -> bool:
    """Exclui a enquete (opções e votos caem por CASCADE). Pra recriar/gerar de novo."""
    with db.cursor() as cur:
        cur.execute("DELETE FROM enquetes WHERE id = %s", (enquete_id,))
        return cur.rowcount > 0


def resetar_votos(enquete_id: int) -> None:
    """Zera os votos de uma enquete (usado no 'rodar de novo' de uma encerrada)."""
    with db.cursor() as cur:
        cur.execute("DELETE FROM votos WHERE enquete_id = %s", (enquete_id,))
        cur.execute("UPDATE enquetes SET avisou_todos = FALSE, poll_message_id = NULL "
                    "WHERE id = %s", (enquete_id,))
    log.info("[RESET] votos zerados da enquete %s", enquete_id)


def resetar_enquete(enquete_id: int) -> None:
    """
    'Rodar de novo': zera os votos e volta a enquete pra RASCUNHO, MANTENDO
    opções e imagens. Permite disparar de novo sem recriar nem re-subir imagem.
    """
    resetar_votos(enquete_id)
    with db.cursor() as cur:
        cur.execute("UPDATE enquetes SET status='RASCUNHO', aberta_em=NULL, "
                    "encerrada_em=NULL WHERE id=%s", (enquete_id,))
    log.info("[RESET] enquete %s voltou pra RASCUNHO (pronta pra disparar de novo)", enquete_id)


def resultado(enquete_id: int) -> list[dict]:
    with db.cursor() as cur:
        cur.execute("SELECT ordem, rotulo, descricao, votos FROM v_resultado WHERE enquete_id=%s ORDER BY ordem",
                    (enquete_id,))
        return [dict(r) for r in cur.fetchall()]
