-- ============================================================================
-- 002 — imagem de capa da enquete
-- Se preenchida, o disparo envia ESSA imagem (arte pronta) no lugar da
-- composição automática montada a partir das imagens das opções.
-- ============================================================================
ALTER TABLE {{SCHEMA}}.enquetes ADD COLUMN IF NOT EXISTS imagem_capa_b64 TEXT;
