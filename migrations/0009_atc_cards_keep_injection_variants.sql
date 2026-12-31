-- A drug can have two cards under one ATC code: one oral, one injection, with
-- different ingredients, ADRs and toxicity (fosaprepitant IV turns into
-- aprepitant; dicycloverine injection is IM only). The first key let the second
-- card fall into ON CONFLICT DO NOTHING, dropping 9 real cards without a word.
ALTER TABLE atc_safety_cards DROP CONSTRAINT IF EXISTS atc_safety_cards_atc_code_source_document_key;
ALTER TABLE atc_safety_cards ADD CONSTRAINT atc_safety_cards_code_doc_name_key
    UNIQUE (atc_code, source_document, drug_name);
