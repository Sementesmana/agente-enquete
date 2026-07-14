"""
Gera o PNG do resultado da enquete na identidade visual Maná (verde/ouro).
Enviado ao grupo via /send-image quando o operador encerra a enquete.

Sem dependência de fonte externa: usa DejaVu (empacotada com Pillow/matplotlib
no ambiente Railway); cai pra fonte default se não achar.
"""

from __future__ import annotations

import base64
import io
import logging
import os
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger(__name__)

# Paleta Maná
VERDE = (29, 107, 62)
VERDE_ESCURO = (19, 77, 44)
VERDE_CLARO = (42, 138, 82)
OURO = (184, 134, 11)
OURO_CLARO = (212, 160, 23)
CINZA_BG = (245, 243, 239)
CARD = (255, 255, 255)
TEXTO = (26, 26, 26)
TEXTO_LEVE = (95, 95, 95)
BARRA_BG = (232, 228, 220)

_FONT_DIRS = [
    # fonte EMBUTIDA no repo (garante glifos á/ê/★ na Railway) — prioridade
    os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "static", "fonts")),
    "/usr/share/fonts/truetype/dejavu",
    "/usr/share/fonts/dejavu",
    os.path.dirname(__file__),
]

# Logo Maná (RGBA com transparência) — empacotada no repo, deploya junto.
_LOGO_PATH = os.path.abspath(os.path.join(
    os.path.dirname(__file__), "..", "..", "static", "img", "logo-mana.png"))
_LOGO_CACHE: "Image.Image | None" = None


def _logo() -> "Image.Image | None":
    global _LOGO_CACHE
    if _LOGO_CACHE is None and os.path.exists(_LOGO_PATH):
        try:
            _LOGO_CACHE = Image.open(_LOGO_PATH).convert("RGBA")
        except Exception as e:
            log.warning("[LOGO] não carregou: %s", e)
    return _LOGO_CACHE


def _colar_logo(img, draw, W: int, pad: int) -> None:
    """Selo branco arredondado no canto do header + logo Maná dentro (lê em qualquer fundo)."""
    logo = _logo()
    if logo is None:
        return
    chip_w, chip_h = 300, 96
    x1 = W - pad
    x0 = x1 - chip_w
    y0 = 34
    y1 = y0 + chip_h
    draw.rounded_rectangle([x0, y0, x1, y1], radius=16, fill=(255, 255, 255))
    # ajusta a logo pra caber com folga dentro do selo
    inner_w, inner_h = chip_w - 34, chip_h - 30
    lw, lh = logo.size
    escala = min(inner_w / lw, inner_h / lh)
    nw, nh = max(1, int(lw * escala)), max(1, int(lh * escala))
    logo_r = logo.resize((nw, nh), Image.LANCZOS)
    px = x0 + (chip_w - nw) // 2
    py = y0 + (chip_h - nh) // 2
    img.paste(logo_r, (px, py), logo_r)  # usa o alpha como máscara


def _font(size: int, bold: bool = False):
    nome = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    for d in _FONT_DIRS:
        p = os.path.join(d, nome)
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    try:
        return ImageFont.truetype(nome, size)
    except Exception:
        return ImageFont.load_default()


def _text_w(draw, txt, font):
    b = draw.textbbox((0, 0), txt, font=font)
    return b[2] - b[0]


def gerar_png_resultado(titulo: str, pergunta: str, itens: list[dict],
                        total_votos: int, esperado: Optional[int] = None) -> bytes:
    """
    itens: [{ordem, rotulo, descricao, votos}, ...]
    Retorna PNG em bytes. Barras horizontais ordenadas por votos (vencedor destacado).
    """
    W = 1080
    pad = 56
    header_h = 190
    row_h = 104
    n = max(1, len(itens))
    footer_h = 96
    H = header_h + 40 + n * row_h + footer_h

    img = Image.new("RGB", (W, H), CINZA_BG)
    d = ImageDraw.Draw(img)

    # Header verde
    d.rectangle([0, 0, W, header_h], fill=VERDE_ESCURO)
    d.rectangle([0, header_h - 8, W, header_h], fill=OURO)
    _colar_logo(img, d, W, pad)   # selo branco com a logo Maná no canto direito
    d.text((pad, 40), "RESULTADO DA ENQUETE", font=_font(20, bold=True), fill=OURO_CLARO)
    tit = titulo if len(titulo) <= 30 else titulo[:29] + "…"
    d.text((pad, 70), tit, font=_font(42, bold=True), fill=(255, 255, 255))
    perg = pergunta if len(pergunta) <= 66 else pergunta[:63] + "…"
    d.text((pad, 132), perg, font=_font(23), fill=(214, 226, 218))

    votos_max = max((it.get("votos", 0) for it in itens), default=0) or 1
    ordenados = sorted(itens, key=lambda it: (-it.get("votos", 0), it.get("ordem", 0)))
    vencedor_votos = ordenados[0].get("votos", 0) if ordenados else 0

    y = header_h + 40
    bar_x = pad + 132
    bar_w_max = W - bar_x - pad - 120
    for it in ordenados:
        votos = it.get("votos", 0)
        pct = (votos / total_votos * 100) if total_votos else 0
        vencedor = votos == vencedor_votos and votos > 0
        cor = OURO if vencedor else VERDE_CLARO

        # selo da ordem (número)
        num = f"{it.get('ordem', 0):02d}"
        d.rounded_rectangle([pad, y + 14, pad + 108, y + row_h - 14], radius=14,
                            fill=VERDE if not vencedor else OURO)
        nf = _font(40, bold=True)
        d.text((pad + 54 - _text_w(d, num, nf) / 2, y + 30), num, font=nf, fill=(255, 255, 255))

        # rótulo + descrição
        rot = it.get("rotulo", "")
        d.text((bar_x, y + 12), rot, font=_font(28, bold=True), fill=TEXTO)
        if it.get("descricao"):
            desc = it["descricao"]
            desc = desc if len(desc) <= 60 else desc[:57] + "…"
            d.text((bar_x, y + 46), desc, font=_font(18), fill=TEXTO_LEVE)

        # barra
        by = y + 74
        d.rounded_rectangle([bar_x, by, bar_x + bar_w_max, by + 20], radius=10, fill=BARRA_BG)
        largura = int(bar_w_max * (votos / votos_max)) if votos_max else 0
        if largura > 0:
            d.rounded_rectangle([bar_x, by, bar_x + max(largura, 20), by + 20], radius=10, fill=cor)

        # contagem à direita
        cnt = f"{votos}"
        sub = f"{pct:.0f}%"
        cf = _font(34, bold=True)
        d.text((W - pad - _text_w(d, cnt, cf), y + 22), cnt, font=cf, fill=cor)
        sf = _font(18)
        d.text((W - pad - _text_w(d, sub, sf), y + 62), sub, font=sf, fill=TEXTO_LEVE)

        if vencedor:
            tf = _font(16, bold=True)
            d.text((bar_x, by + 26), "★ MAIS VOTADA", font=tf, fill=OURO)
        y += row_h

    # Footer
    fy = H - footer_h
    d.rectangle([0, fy, W, H], fill=VERDE_ESCURO)
    esp_txt = f" de {esperado}" if esperado else ""
    d.text((pad, fy + 30), f"Total de votos: {total_votos}{esp_txt}",
           font=_font(26, bold=True), fill=(255, 255, 255))
    marca = "Resultado consolidado"
    d.text((W - pad - _text_w(d, marca, _font(20)), fy + 36), marca,
           font=_font(20), fill=(214, 226, 218))

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def gerar_b64_resultado(*args, **kwargs) -> str:
    return base64.b64encode(gerar_png_resultado(*args, **kwargs)).decode()


def montar_opcoes_composite(opcoes: list[dict], altura: int = 900) -> Optional[str]:
    """
    Monta UMA imagem horizontal com as opções lado a lado (em vez de N imagens
    separadas no grupo). Cada opção recebe um selo com o número (01, 02, ...) no
    topo; a imagem da opção fica embaixo, todas na mesma altura.

    opcoes: [{ordem, rotulo, imagem_b64}, ...] — só entram as que têm imagem.
    Retorna base64 PNG (sem data-uri) ou None se nenhuma opção tiver imagem.
    """
    itens = [op for op in opcoes if op.get("imagem_b64")]
    if not itens:
        return None

    gap = 14
    cols = []
    for op in itens:
        try:
            im = Image.open(io.BytesIO(base64.b64decode(op["imagem_b64"]))).convert("RGB")
        except Exception as e:
            log.warning("[COMPOSITE] opção %s sem imagem válida: %s", op.get("ordem"), e)
            continue
        w, h = im.size
        nw = max(1, int(w * altura / h))
        cols.append((op, im.resize((nw, altura), Image.LANCZOS)))
    if not cols:
        return None

    total_w = sum(c[1].width for c in cols) + gap * (len(cols) + 1)
    total_h = altura + gap * 2
    canvas = Image.new("RGB", (total_w, total_h), CINZA_BG)

    # As imagens já trazem o número/rótulo embutidos — só concatena, sem selo por cima.
    x = gap
    for _op, im in cols:
        canvas.paste(im, (x, gap))
        x += im.width + gap

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()
