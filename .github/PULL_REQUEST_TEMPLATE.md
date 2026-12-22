# 📝 Pull Request Template

## 📌 Description / Context
<!-- Provide a clear, concise summary of the changes proposed in this PR. Link to relevant issues, Phase milestones, or roadmap items. -->
- **Issue / Ticket**: #
- **Roadmap Phase**: Phase 
- **Summary**: 

---

## 🔀 Type of Change
<!-- Select all that apply. -->
- [ ] 🐛 **Bug Fix**: Non-breaking fix for an existing issue or component failure
- [ ] ✨ **New Feature**: Non-breaking addition of a new capability or endpoint
- [ ] 🚨 **Breaking Change**: Fix or feature that alters existing contracts or interfaces
- [ ] 🗄️ **Database Migration**: Schema modification via Alembic
- [ ] 🤖 **Agent / Intelligence Upgrade**: Prompt registry update, provider interface change, or new domain agent
- [ ] 📚 **Documentation / CI**: Updates to repository workflow, CI scripts, or architecture docs

---

## 🛡️ Architectural & Contract Impact Checklist
<!-- Verify adherence to key architectural invariants across TravelBrain microservices. -->

### 1. Data Model & Database Persistence
- [ ] **Alembic Migration**: Includes linear revision history, safe lock timeouts, and explicit down-revision rollback logic.
- [ ] **Expand-Contract Strategy**: Schema changes follow expand-contract rules (no immediate destructive column renames/drops).
- [ ] **Multi-Tenant Isolation**: Database tables enforce PostgreSQL Row-Level Security (RLS) policies and tenant context parameters.

### 2. Event Bus & Messaging Standards
- [ ] **CloudEvent Envelopes**: Event streams, topics, and CloudEvent metadata fields follow standardized envelope contracts.
- [ ] **Payload Compatibility**: Maintains backward compatibility for legacy subscribers and preserved Redis event payloads.
- [ ] **Idempotent Workers**: Event handlers incorporate idempotency keys or de-duplication checks.

### 3. API & Agent Interfaces
- [ ] **REST & SSE Routes**: Preserves Phase 4 trip lifecycle REST routes and Server-Sent Events (SSE) streaming contracts.
- [ ] **Agent Normalization & Freshness**: AI Agent outputs adhere to structured Pydantic schemas with explicit data freshness indicators.

---

## 🧪 Verification & Testing

- [ ] **Linting & Code Quality**: Passed locally (`ruff check .`)
- [ ] **Static Type Checking**: Passed locally (`mypy services/`)
- [ ] **Unit Tests**: Passed locally (`pytest tests/unit`)
- [ ] **Integration Suite**: Executed non-HA integration suite using test DBs and fakes/mocks
- [ ] **Security & Secret Redaction**: No hardcoded secrets, raw API keys, or unredacted credentials added

---

## 🔄 Rollback & Deployment Execution Plan

- **Pre-Deployment Steps**: (e.g., execute database expansion migration, set feature flags)
- **Deployment Order**: Additive DB schema -> Service deployment -> Post-deploy cleanup / contraction
- **Rollback Procedure**: (Specific steps to safely revert application and DB state if issues occur)
