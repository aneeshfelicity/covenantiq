-- Unity Catalog governance for CovenantIQ (synthetic). Replace ${catalog} per bundle target.
CREATE CATALOG IF NOT EXISTS ${catalog};
CREATE SCHEMA IF NOT EXISTS ${catalog}.bronze;
CREATE SCHEMA IF NOT EXISTS ${catalog}.silver;
CREATE SCHEMA IF NOT EXISTS ${catalog}.gold;

-- Row filter: desk-level entitlement via gold_rls_desk_entitlements (role -> desks)
CREATE OR REPLACE FUNCTION ${catalog}.gold.desk_row_filter(desk_code STRING)
RETURN
  is_account_group_member('compliance_2lod')
  OR is_account_group_member('credit_committee')
  OR desk_code = 'GLOBAL_POLICY'
  OR (is_account_group_member('analyst_energy') AND desk_code = 'ENERGY_INFRA')
  OR (is_account_group_member('analyst_healthcare') AND desk_code = 'HEALTHCARE_LIFE_SCI');

-- Column masks
CREATE OR REPLACE FUNCTION ${catalog}.silver.mask_tin(tin STRING)
RETURN CASE WHEN is_account_group_member('kyc_pii_readers') THEN tin
            ELSE CONCAT('***-**-', RIGHT(REGEXP_REPLACE(tin, '[^0-9]', ''), 4)) END;

CREATE OR REPLACE FUNCTION ${catalog}.silver.mask_contact(v STRING)
RETURN CASE WHEN is_account_group_member('kyc_pii_readers') THEN v ELSE '[REDACTED]' END;

ALTER TABLE ${catalog}.silver.silver_borrower_master SET ROW FILTER ${catalog}.gold.desk_row_filter ON (desk_code);
ALTER TABLE ${catalog}.gold.gold_borrower_covenant_status SET ROW FILTER ${catalog}.gold.desk_row_filter ON (desk_code);
ALTER TABLE ${catalog}.silver.silver_document_chunks SET ROW FILTER ${catalog}.gold.desk_row_filter ON (desk_code);

ALTER TABLE ${catalog}.silver.silver_borrower_master ALTER COLUMN guarantor_tin_masked SET MASK ${catalog}.silver.mask_tin;
ALTER TABLE ${catalog}.silver.silver_borrower_master ALTER COLUMN signatory_email_redacted SET MASK ${catalog}.silver.mask_contact;
ALTER TABLE ${catalog}.silver.silver_borrower_master ALTER COLUMN signatory_phone_redacted SET MASK ${catalog}.silver.mask_contact;

-- Grants (least privilege; bronze is restricted to the pipeline service principal)
GRANT USE CATALOG ON CATALOG ${catalog} TO `analyst_energy`, `analyst_healthcare`, `compliance_2lod`, `credit_committee`;
GRANT USE SCHEMA, SELECT ON SCHEMA ${catalog}.gold TO `analyst_energy`, `analyst_healthcare`, `compliance_2lod`, `credit_committee`;
GRANT USE SCHEMA, SELECT ON SCHEMA ${catalog}.silver TO `compliance_2lod`, `credit_committee`;
GRANT USE SCHEMA, SELECT, MODIFY ON SCHEMA ${catalog}.bronze TO `covenantiq-svc-principal`;
REVOKE ALL PRIVILEGES ON SCHEMA ${catalog}.bronze FROM `analyst_energy`, `analyst_healthcare`;
