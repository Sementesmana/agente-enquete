"""
Configuração centralizada do agente-enquete.

LGPD — Finalidade do tratamento de dados pessoais:
    Rodar enquetes internas da Sementes Maná LTDA em grupos de WhatsApp. O agente
    posta uma enquete nativa (+ imagens numeradas das opções) no grupo, agrega os
    votos por participante, e publica o resultado quando o operador autorizado
    (ex: Leonardo) manda encerrar.

Base legal:
    Legítimo interesse (LGPD art. 7º, IX) — gestão/decisão interna da Maná.
    Participação em enquete de grupo do qual o titular já é membro.

Dados pessoais tratados:
    - Número de WhatsApp do votante (contato) e nome de exibição do WhatsApp.
    - Número de WhatsApp de quem pode comandar (allowlist de operadores).
    NÃO há tratamento de CPF, dado sensível, nem dado de cliente. Zero-LLM:
    nenhum dado pessoal é enviado a nenhuma API de terceiros / modelo de IA.

Retenção:
    Enquetes e votos: 2 anos (histórico de decisões). Telefone de operador:
    enquanto o operador estiver ativo.

Log policy:
    WhatsApp sempre mascarado em logs (só os últimos 4 dígitos, via mascarar_tel).
    Nunca logar payload completo do webhook do router.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Config:
    # ── Banco ─────────────────────────────────────────
    BANCO_MANA_URL: str
    DB_SCHEMA: str

    # ── agente-whatsapp (porta única outbound) ────────
    WHATSAPP_URL: str
    WHATSAPP_API_KEY: str

    # ── agente-router (inbound) ───────────────────────
    ROUTER_SHARED_SECRET: Optional[str]

    # ── Painel + Auth ─────────────────────────────────
    PAINEL_SENHA: str
    BEARER_TOKEN: str

    # ── Ambiente ──────────────────────────────────────
    PORT: int
    LOG_LEVEL: str
    TZ: str


def _required(name: str) -> str:
    """Lê env var obrigatória. Fail fast no startup se faltar."""
    val = os.environ.get(name, "").strip()
    if not val:
        raise RuntimeError(
            f"[CONFIG] variável obrigatória ausente: {name}. "
            f"Configure no Railway antes de subir."
        )
    return val


def _opcional(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def carregar() -> Config:
    return Config(
        BANCO_MANA_URL=_required("BANCO_MANA_URL"),
        DB_SCHEMA=_opcional("DB_SCHEMA", "enquete"),
        WHATSAPP_URL=_required("WHATSAPP_URL"),
        WHATSAPP_API_KEY=_required("WHATSAPP_API_KEY"),
        ROUTER_SHARED_SECRET=_opcional("ROUTER_SHARED_SECRET") or None,
        PAINEL_SENHA=_opcional("PAINEL_SENHA", "mana2026"),
        BEARER_TOKEN=_required("BEARER_TOKEN"),
        PORT=int(_opcional("PORT", "5000")),
        LOG_LEVEL=_opcional("LOG_LEVEL", "INFO").upper(),
        TZ=_opcional("TZ", "America/Sao_Paulo"),
    )


# Singleton — instanciado uma vez no startup
CONFIG: Optional[Config] = None


def get() -> Config:
    global CONFIG
    if CONFIG is None:
        CONFIG = carregar()
    return CONFIG


def mascarar_tel(numero: str) -> str:
    """Mascara WhatsApp pra logs: ***1234 (só últimos 4 dígitos)."""
    if not numero:
        return ""
    digits = "".join(c for c in str(numero) if c.isdigit())
    return f"***{digits[-4:]}" if len(digits) >= 4 else "***"
