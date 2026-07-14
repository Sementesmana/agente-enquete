"""
Auth middleware — Bearer Token + senha de painel + segredo do router.

Endpoints públicos (sem auth): apenas /health e /health/deep.
Endpoints internos: exigem Bearer.
Painel HTML + APIs do painel: senha via query string.
Webhook router: token compartilhado dedicado (X-Router-Secret).
"""

from __future__ import annotations

import logging
from functools import wraps
from typing import Callable

from flask import jsonify, request

from app import config

log = logging.getLogger(__name__)


def requer_bearer(fn: Callable) -> Callable:
    """Decorator — exige header Authorization: Bearer <BEARER_TOKEN>"""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        cfg = config.get()
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            log.warning("[AUTH] sem Bearer header em %s", request.path)
            return jsonify({"erro": "unauthorized"}), 401
        token = auth.split(" ", 1)[1].strip()
        if token != cfg.BEARER_TOKEN:
            log.warning("[AUTH] Bearer inválido em %s", request.path)
            return jsonify({"erro": "unauthorized"}), 401
        return fn(*args, **kwargs)

    return wrapper


def requer_painel_senha(fn: Callable) -> Callable:
    """Decorator — exige ?senha=... matching PAINEL_SENHA."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        cfg = config.get()
        senha = (request.args.get("senha") or "").strip()
        if senha != cfg.PAINEL_SENHA:
            return ("Acesso negado. Adicione ?senha=... na URL.", 401)
        return fn(*args, **kwargs)

    return wrapper


def requer_router_secret(fn: Callable) -> Callable:
    """Decorator — webhook do agente-router exige X-Router-Secret."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        cfg = config.get()
        if not cfg.ROUTER_SHARED_SECRET:
            log.warning("[AUTH] ROUTER_SHARED_SECRET não configurado — webhook bloqueado")
            return jsonify({"erro": "webhook desabilitado"}), 503
        secret = (
            request.headers.get("X-Router-Secret", "").strip()
            or request.headers.get("Authorization", "").replace("Bearer ", "").strip()
        )
        if secret != cfg.ROUTER_SHARED_SECRET:
            log.warning("[AUTH] router secret inválido")
            return jsonify({"erro": "unauthorized"}), 401
        return fn(*args, **kwargs)

    return wrapper
