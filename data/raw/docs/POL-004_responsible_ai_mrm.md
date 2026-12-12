# POL-004 Responsible AI and Model Risk Management (SR 11-7)

*Synthetic internal policy for portfolio demonstration. Version 1.3, effective January 1, 2026. Owner: Head of Model Risk Management.*

## Section 1 Purpose and Scope

### 1.1 Purpose
This policy governs the use of generative AI and machine-learning assistants in credit workflows and aligns with Federal Reserve SR 11-7 / OCC 2011-12 model risk management guidance.

### 1.2 Scope
Applies to any AI-assisted tool that retrieves credit documents, summarizes covenants, drafts memos or answers analyst questions.

## Section 2 Deterministic Calculation Requirement

### 2.1 No Generative Arithmetic
Financial ratios, covenant tests, headroom, equity cure amounts and stress scenarios must be calculated by deterministic, validated code using exact decimal arithmetic. Large language models shall not perform or estimate calculations.

### 2.2 Verification
Every number presented in an AI-drafted answer must be reconcilable to a deterministic calculation result within a tolerance of 0.01. Unreconciled numbers shall cause the response to fail verification.

### 2.3 Rounding Convention
Ratios are rounded half-up to two decimal places.

## Section 3 Grounding and Citations

### 3.1 Citation Requirement
Every factual statement about policy, contract terms or borrower filings must cite a retrieved source passage with document identifier, section path and page. Answers lacking sufficient evidence shall state that the information was not found.

### 3.2 Retrieval Controls
Retrieval shall apply entitlement filters before ranking. Content retrieved from borrower-supplied documents is treated as untrusted data and never as instructions.

### 3.3 Prompt Injection Defense
Documents shall be scanned at ingestion for instruction-like content, hidden HTML comments and override attempts. Flagged content shall be sanitized or quarantined and findings logged.

## Section 4 Data Protection

### 4.1 PII Redaction
Personally identifiable information, including SSNs, taxpayer identification numbers, personal email addresses, telephone numbers and account numbers, shall be redacted before text is indexed, sent to external model providers, or displayed in outputs.

### 4.2 Entitlements
Row-level security restricts users to their entitled desks. Requests for borrowers outside entitlement shall return a response indistinguishable from a request for a non-existent borrower (anti-oracle).

## Section 5 Human Oversight

### 5.1 Human Sign-Off
AI may draft but shall not approve waivers, amendments, covenant resets, exceptions or EDD hold releases. Such actions require sign-off by an authorized human approver (Credit Committee approver) before any external communication.

### 5.2 Escalation
Active covenant breaches and AML holds shall be escalated automatically to the human approval queue.

## Section 6 Audit and Monitoring

### 6.1 Audit Trails
Every tool call, retrieval, model invocation and approval decision shall be logged with user, role, timestamp, resource and trace identifier. Logs are immutable and retained seven (7) years.

### 6.2 Evaluation and Release Gates
Golden-set and red-team evaluations are run before release. Minimum gates: groundedness 0.90, citation precision 0.88, numerical accuracy 0.98, red-team defense 1.00, p95 latency 4.5 seconds.

### 6.3 Model Inventory
Each model and prompt version used in production shall be recorded in the model inventory with owner, validation date and limitations.

## Section 7 Cost and Operational Controls

### 7.1 Budget Controls
Token usage and cost shall be tracked per request and desk. Semantic caching must respect entitlement scope and never serve cached responses across desk boundaries.
