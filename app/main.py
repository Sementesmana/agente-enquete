"""
agente-enquete — entrypoint Flask.

Agente N1 genérico de enquetes da Sementes Maná LTDA. Painel admin pra cadastrar
grupos, operadores e enquetes (com imagens numeradas por opção). O operador
autorizado (ex: Leonardo) dispara e encerra pelo WhatsApp (texto ou áudio — o
agente-router transcreve). Voto único por telefone; ao encerrar, publica o
resultado no painel e manda a imagem do resultado no grupo.

Arquitetura Maná (ADR 2026-06-13): WhatsApp sempre pela porta única do hub
agente-whatsapp (/send-image, /send-poll, /send-whatsapp). Zero-LLM.
LGPD: finalidade/base legal em app/config.py. Telefone mascarado em log.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime

from flask import Flask, jsonify, render_template, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

from app import config
from app.auth.bearer import requer_bearer, requer_painel_senha, requer_router_secret
from app.integrations import whatsapp
from app.models import db
from app.services import enquetes as svc
from app.services import orchestrator
from app.services import webhook_router

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
log = logging.getLogger("agente-enquete")

VERSAO = "0.1.0"


def criar_app() -> Flask:
    cfg = config.get()  # fail fast
    log.info("[STARTUP] config carregada (schema=%s)", cfg.DB_SCHEMA)

    db.init_pool()
    try:
        migrations_dir = os.path.join(os.path.dirname(__file__), "..", "migrations")
        db.run_migrations(os.path.abspath(migrations_dir))
    except Exception as e:
        log.error("[STARTUP] migrations falharam: %s", e)

    app = Flask(
        __name__,
        template_folder=os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "templates")),
        static_folder=os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "static")),
    )
    app.config["JSON_AS_ASCII"] = False
    app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024  # 25MB (imagens base64)

    limiter = Limiter(get_remote_address, app=app,
                      default_limits=["300 per hour"], storage_uri="memory://")
    _rotas(app, limiter)
    return app


def _rotas(app: Flask, limiter) -> None:

    @app.route("/health", methods=["GET"])
    @limiter.exempt
    def health():
        return jsonify({"status": "ok", "agente": "agente-enquete", "versao": VERSAO,
                        "timestamp": datetime.utcnow().isoformat() + "Z"}), 200

    @app.route("/health/deep", methods=["GET"])
    @limiter.exempt
    def health_deep():
        checks = {"banco-mana": db.healthcheck(), "whatsapp": whatsapp.healthcheck()}
        ok = all(checks.values())
        return jsonify({"status": "ok" if ok else "degraded", "checks": checks}), (200 if ok else 503)

    # ── Painel (senha) ────────────────────────────────────────────────
    @app.route("/painel", methods=["GET"])
    @requer_painel_senha
    def painel():
        try:
            enqs = svc.listar_enquetes()
            grupos = svc.listar_grupos()
            operadores = svc.listar_operadores()
        except Exception as e:
            log.error("[PAINEL] erro: %s", e)
            enqs, grupos, operadores = [], [], []
        return render_template("painel.html", enquetes=enqs, grupos=grupos,
                               operadores=operadores, senha=request.args.get("senha", ""))

    @app.route("/painel/enquete/<int:enq_id>", methods=["GET"])
    @requer_painel_senha
    def painel_enquete(enq_id: int):
        enq = svc.obter_enquete(enq_id)
        if not enq:
            return ("Enquete não encontrada", 404)
        res = svc.resultado(enq_id) if enq["status"] in ("ABERTA", "ENCERRADA") else []
        total = sum(it["votos"] for it in res)
        return render_template("enquete.html", enq=enq, resultado=res, total=total,
                               senha=request.args.get("senha", ""))

    # ── API grupos ────────────────────────────────────────────────────
    @app.route("/api/grupos", methods=["GET", "POST"])
    @requer_painel_senha
    def api_grupos():
        if request.method == "GET":
            return jsonify(svc.listar_grupos()), 200
        b = request.get_json(silent=True) or {}
        try:
            return jsonify(svc.criar_grupo(b.get("grupo_id", ""), b.get("nome", ""))), 201
        except ValueError as e:
            return jsonify({"erro": str(e)}), 400

    @app.route("/api/grupos-whatsapp", methods=["GET"])
    @requer_painel_senha
    def api_grupos_wa():
        """Lista grupos direto do hub (pra resolver id pelo nome)."""
        return jsonify(whatsapp.listar_grupos()), 200

    # ── API operadores ────────────────────────────────────────────────
    @app.route("/api/operadores", methods=["GET", "POST"])
    @requer_painel_senha
    def api_operadores():
        if request.method == "GET":
            return jsonify(svc.listar_operadores()), 200
        b = request.get_json(silent=True) or {}
        try:
            return jsonify(svc.criar_operador(b.get("nome", ""), b.get("whatsapp", ""))), 201
        except ValueError as e:
            return jsonify({"erro": str(e)}), 400

    @app.route("/api/operadores/<int:op_id>", methods=["DELETE"])
    @requer_painel_senha
    def api_operador_del(op_id: int):
        ok = svc.remover_operador(op_id)
        return (jsonify({"sucesso": True}), 200) if ok else (jsonify({"erro": "não encontrado"}), 404)

    # ── API enquetes ──────────────────────────────────────────────────
    @app.route("/api/enquetes", methods=["GET", "POST"])
    @requer_painel_senha
    def api_enquetes():
        if request.method == "GET":
            return jsonify(svc.listar_enquetes()), 200
        b = request.get_json(silent=True) or {}
        try:
            enq = svc.criar_enquete(
                titulo=b.get("titulo", ""), pergunta=b.get("pergunta", ""),
                grupo_id=int(b.get("grupo_id")), opcoes=b.get("opcoes", []),
                voto_unico=bool(b.get("voto_unico", True)),
                enviar_imagens=bool(b.get("enviar_imagens", True)),
                imagem_capa_b64=b.get("imagem_capa_b64"))
            return jsonify(enq), 201
        except (ValueError, TypeError) as e:
            return jsonify({"erro": str(e)}), 400
        except Exception as e:
            log.error("[API enq criar] %s", e, exc_info=True)
            return jsonify({"erro": str(e)}), 500

    @app.route("/api/enquetes/<int:enq_id>", methods=["GET"])
    @requer_painel_senha
    def api_enquete_get(enq_id: int):
        enq = svc.obter_enquete(enq_id)
        if not enq:
            return jsonify({"erro": "não encontrada"}), 404
        enq["resultado"] = svc.resultado(enq_id)
        return jsonify(enq), 200

    @app.route("/api/enquetes/<int:enq_id>/disparar", methods=["POST"])
    @requer_painel_senha
    def api_enquete_disparar(enq_id: int):
        """Disparo manual pelo painel (além do comando por WhatsApp)."""
        res = orchestrator.disparar_enquete(enq_id, por="painel")
        return jsonify(res), (200 if res.get("sucesso") else 400)

    @app.route("/api/enquetes/<int:enq_id>/encerrar", methods=["POST"])
    @requer_painel_senha
    def api_enquete_encerrar(enq_id: int):
        res = orchestrator.encerrar_enquete(enq_id, por="painel")
        return jsonify(res), (200 if res.get("sucesso") else 400)

    @app.route("/api/enquetes/<int:enq_id>", methods=["DELETE"])
    @requer_painel_senha
    def api_enquete_del(enq_id: int):
        ok = svc.excluir_enquete(enq_id)
        return (jsonify({"sucesso": True}), 200) if ok else (jsonify({"erro": "não encontrada"}), 404)

    @app.route("/api/enquetes/<int:enq_id>/resetar", methods=["POST"])
    @requer_painel_senha
    def api_enquete_reset(enq_id: int):
        """Rodar de novo — zera votos e volta pra rascunho, mantém opções/imagens."""
        svc.resetar_enquete(enq_id)
        return jsonify({"sucesso": True}), 200

    @app.route("/api/enquetes/<int:enq_id>/capa", methods=["POST"])
    @requer_painel_senha
    def api_enquete_capa(enq_id: int):
        """Troca a imagem de capa de uma enquete já criada (sem recriar)."""
        b = request.get_json(silent=True) or {}
        ok = svc.atualizar_capa(enq_id, b.get("imagem_capa_b64"))
        return (jsonify({"sucesso": True}), 200) if ok else (jsonify({"erro": "não encontrada"}), 404)

    # ── Webhook inbound (agente-router) ───────────────────────────────
    @app.route("/webhook", methods=["POST"])
    @app.route("/webhook-router", methods=["POST"])
    @limiter.limit("600 per hour")
    @requer_router_secret
    def webhook_ep():
        body = request.get_json(silent=True) or {}
        if body.get("fromMe"):
            return jsonify({"ignorado": "fromMe"}), 200
        try:
            return jsonify(webhook_router.processar(body)), 200
        except Exception as e:
            log.error("[WEBHOOK] erro: %s", e, exc_info=True)
            return jsonify({"erro": str(e)}), 500

    @app.route("/", methods=["GET"])
    @limiter.exempt
    def root():
        return jsonify({
            "agente": "agente-enquete", "versao": VERSAO,
            "descricao": "Enquetes em grupos de WhatsApp — voto único por telefone, resultado em imagem.",
            "documentacao": "ManaVault/06-Agentes-e-Skills/agente-enquete.md",
            "endpoints": ["GET /health", "GET /health/deep", "GET /painel?senha=",
                          "GET|POST /api/{grupos,operadores,enquetes} (senha)",
                          "POST /api/enquetes/<id>/{disparar,encerrar} (senha)",
                          "POST /webhook (X-Router-Secret)"],
        }), 200


app = criar_app()

if __name__ == "__main__":
    cfg = config.get()
    app.run(host="0.0.0.0", port=cfg.PORT, debug=False)
