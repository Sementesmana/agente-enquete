-- ============================================================================
-- agente-enquete — schema inicial
-- Sementes Maná LTDA — banco-mana (PostgreSQL Railway)
-- ============================================================================
-- Finalidade LGPD: rodar enquetes internas em grupos de WhatsApp, agregar votos
--                  por participante e publicar resultado. Legítimo interesse
--                  (gestão/decisão interna). Sem CPF nem dado sensível. Zero-LLM.
-- Elegibilidade: quem está no grupo do WhatsApp está apto a votar (o grupo é a
--                régua). O admin só administra enquetes, operadores e exceções.
-- Retenção: enquetes/opções/votos 2 anos; operadores enquanto ativos.
-- {{SCHEMA}} é substituído por CONFIG.DB_SCHEMA (default enquete) no startup.
-- ============================================================================

CREATE SCHEMA IF NOT EXISTS {{SCHEMA}};

-- ─── Grupos WhatsApp cadastrados (a régua de elegibilidade) ──────────────────
CREATE TABLE IF NOT EXISTS {{SCHEMA}}.grupos (
    id          SERIAL PRIMARY KEY,
    grupo_id    VARCHAR(80) NOT NULL UNIQUE,   -- id Z-API do grupo ("...-group")
    nome        TEXT NOT NULL,                 -- nome amigável ("Maná Enquete Big Bags")
    ativo       BOOLEAN NOT NULL DEFAULT TRUE,
    criado_em   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ─── Operadores que podem comandar (allowlist gerar/encerrar) ────────────────
CREATE TABLE IF NOT EXISTS {{SCHEMA}}.operadores (
    id              SERIAL PRIMARY KEY,
    nome            TEXT NOT NULL,             -- ex: "Leonardo"
    whatsapp_numero VARCHAR(20) NOT NULL UNIQUE,
    ativo           BOOLEAN NOT NULL DEFAULT TRUE,
    criado_em       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_op_whatsapp CHECK (whatsapp_numero ~ '^55[0-9]{10,11}$')
);

-- ─── Enquetes ────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS {{SCHEMA}}.enquetes (
    id              SERIAL PRIMARY KEY,
    titulo          TEXT NOT NULL,             -- "Maná Enquete Big Bags"
    pergunta        TEXT NOT NULL,             -- texto que vai na enquete nativa
    grupo_id        INTEGER NOT NULL REFERENCES {{SCHEMA}}.grupos(id) ON DELETE RESTRICT,
    voto_unico      BOOLEAN NOT NULL DEFAULT TRUE,   -- TRUE = pollMaxOptions 1 (1 voto/telefone)
    enviar_imagens  BOOLEAN NOT NULL DEFAULT TRUE,   -- postar imagens numeradas antes da enquete
    status          TEXT NOT NULL DEFAULT 'RASCUNHO', -- RASCUNHO | ABERTA | ENCERRADA
    poll_message_id TEXT,                      -- stanzaId da enquete no WhatsApp (casa votos)
    esperado_total  INTEGER,                   -- nº de participantes esperados (snapshot do grupo)
    avisou_todos    BOOLEAN NOT NULL DEFAULT FALSE,  -- já avisou "todos votaram, pode encerrar"
    criado_em       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    aberta_em       TIMESTAMPTZ,
    encerrada_em    TIMESTAMPTZ,
    CONSTRAINT chk_enq_status CHECK (status IN ('RASCUNHO','ABERTA','ENCERRADA'))
);

CREATE INDEX IF NOT EXISTS idx_enq_status ON {{SCHEMA}}.enquetes (status);
CREATE INDEX IF NOT EXISTS idx_enq_grupo  ON {{SCHEMA}}.enquetes (grupo_id);
-- No máximo 1 enquete ABERTA por grupo (evita votos ambíguos no mesmo grupo).
CREATE UNIQUE INDEX IF NOT EXISTS idx_enq_uma_aberta_por_grupo
    ON {{SCHEMA}}.enquetes (grupo_id) WHERE status = 'ABERTA';

-- ─── Opções de cada enquete (numeração 01..N) ────────────────────────────────
CREATE TABLE IF NOT EXISTS {{SCHEMA}}.opcoes (
    id          SERIAL PRIMARY KEY,
    enquete_id  INTEGER NOT NULL REFERENCES {{SCHEMA}}.enquetes(id) ON DELETE CASCADE,
    ordem       INTEGER NOT NULL,              -- 1..N → vira "01", "02", ...
    rotulo      TEXT NOT NULL,                 -- texto da opção na enquete nativa
    descricao   TEXT,                          -- subtítulo/slogan (só no painel/imagem)
    imagem_b64  TEXT,                          -- imagem isolada da opção (base64 PNG, sem data-uri)
    CONSTRAINT uq_opcao_ordem UNIQUE (enquete_id, ordem)
);

CREATE INDEX IF NOT EXISTS idx_opcoes_enquete ON {{SCHEMA}}.opcoes (enquete_id, ordem);

-- ─── Votos agregados por votante (1 voto por telefone; troca = atualiza) ──────
CREATE TABLE IF NOT EXISTS {{SCHEMA}}.votos (
    id            SERIAL PRIMARY KEY,
    enquete_id    INTEGER NOT NULL REFERENCES {{SCHEMA}}.enquetes(id) ON DELETE CASCADE,
    votante_tel   VARCHAR(25) NOT NULL,        -- telefone do votante
    votante_nome  TEXT,                        -- senderName do WhatsApp (se vier)
    opcao_id      INTEGER REFERENCES {{SCHEMA}}.opcoes(id) ON DELETE SET NULL,
    ordem_opcao   INTEGER,                     -- redundância p/ resultado mesmo se opção sumir
    fora_recorte  BOOLEAN NOT NULL DEFAULT FALSE,  -- votou mas não é participante elegível
    votou_em      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_voto_por_telefone UNIQUE (enquete_id, votante_tel)
);

CREATE INDEX IF NOT EXISTS idx_votos_enquete ON {{SCHEMA}}.votos (enquete_id);
CREATE INDEX IF NOT EXISTS idx_votos_opcao   ON {{SCHEMA}}.votos (opcao_id);

-- ─── Exceções por enquete (tirar alguém / liberar pra votar de novo) ──────────
CREATE TABLE IF NOT EXISTS {{SCHEMA}}.excecoes (
    id          SERIAL PRIMARY KEY,
    enquete_id  INTEGER NOT NULL REFERENCES {{SCHEMA}}.enquetes(id) ON DELETE CASCADE,
    votante_tel VARCHAR(25) NOT NULL,
    tipo        TEXT NOT NULL,                 -- EXCLUIR (não conta) | REVOTAR (permite re-registrar)
    criado_em   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_exc_tipo CHECK (tipo IN ('EXCLUIR','REVOTAR')),
    CONSTRAINT uq_excecao UNIQUE (enquete_id, votante_tel, tipo)
);

CREATE INDEX IF NOT EXISTS idx_excecoes_enquete ON {{SCHEMA}}.excecoes (enquete_id);

-- ─── Resultado da votação por opção (view agregada) ──────────────────────────
CREATE OR REPLACE VIEW {{SCHEMA}}.v_resultado AS
SELECT
    o.enquete_id,
    o.id                 AS opcao_id,
    o.ordem,
    o.rotulo,
    o.descricao,
    COUNT(v.id) FILTER (WHERE v.fora_recorte = FALSE) AS votos
FROM {{SCHEMA}}.opcoes o
LEFT JOIN {{SCHEMA}}.votos v ON v.opcao_id = o.id
GROUP BY o.enquete_id, o.id, o.ordem, o.rotulo, o.descricao
ORDER BY o.ordem;
