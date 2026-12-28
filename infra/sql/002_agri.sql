-- 农情监测扩展：放开文档类别并建立单元格级溯源视图。
-- 仅追加迁移，不修改 001_init.sql 历史脚本。

BEGIN;

ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_category_check;
ALTER TABLE documents
    ADD CONSTRAINT documents_category_check
    CHECK (category IN ('policy','econ','yearbook','global','agri'));

ALTER TABLE source_registry DROP CONSTRAINT IF EXISTS source_registry_category_check;
ALTER TABLE source_registry
    ADD CONSTRAINT source_registry_category_check
    CHECK (category IN ('policy','econ','yearbook','global','agri'));

CREATE INDEX IF NOT EXISTS idx_entities_agri_type
    ON entities (entity_type) WHERE entity_type LIKE 'lyg-agri:%';
CREATE INDEX IF NOT EXISTS idx_observations_agri_caliber
    ON observations (caliber, indicator_code, period);
CREATE INDEX IF NOT EXISTS idx_prov_source_doc ON prov_records (source_doc_id, entity_id);

CREATE OR REPLACE VIEW agri_provenance AS
SELECT
    p.id AS prov_id,
    p.entity_id,
    e.entity_type,
    e.pref_label,
    d.id AS document_id,
    d.file_name,
    d.raw_path,
    d.sha256,
    d.properties ->> 'file_id' AS source_file_id,
    p.output_raw AS source_cell_payload,
    p.rule_version,
    p.confidence,
    p.recorded_at
FROM prov_records p
JOIN entities e ON e.id = p.entity_id
LEFT JOIN documents d ON d.id = p.source_doc_id
WHERE e.entity_type LIKE 'lyg-agri:%'
   OR p.activity_id LIKE 'agri-%';

COMMIT;
