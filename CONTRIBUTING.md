# Contributing to TravelBrain AI Platform

Thank you for your interest in contributing to the **TravelBrain AI Platform**! This repository houses an enterprise microservices-based, event-driven multi-agent travel planning system.

To maintain architectural integrity, tenant security, and operational reliability across our services, all contributors must follow the workflow, coding standards, and quality gates outlined in this guide.

---

## 🏗️ Architectural Invariants & Core Principles

Before proposing or implementing changes, ensure your work respects the platform's core architectural constraints:

1. **PostgreSQL is the Ultimate Source of Truth**: Redis is strictly a fast event-coordination and caching layer. State persistence, trip lifecycles, and tenant recovery rely on PostgreSQL.
2. **Expand-Contract Schema Migrations**: All database updates must follow additive, non-breaking schema evolution using linear Alembic migrations. Direct destructive schema modifications are strictly forbidden.
3. **Multi-Tenant Data Isolation**: Database queries must enforce PostgreSQL Row-Level Security (RLS) tenant isolation policies (`app.current_tenant_id`). Redis keys must be scoped with tenant IDs.
4. **CloudEvent & Event Envelope Stability**: Event schemas, payload streams, and worker idempotency keys must remain backward-compatible across domain agents.
5. **Secret & PII Redaction**: Log output and event payloads must use the built-in PII redactor to ensure sensitive tokens, credentials, and customer data are never exposed.

---

## 🌿 Git & Branching Strategy

We enforce a structured Git workflow targeting `main` as the default branch:

### Branch Naming Conventions
Always create a focused feature branch from the latest `main`:
- **New Features**: `feat/<short-description>` (e.g., `feat/destination-agent-provider`)
- **Bug Fixes**: `fix/<issue-number>-<short-description>` (e.g., `fix/104-trip-store-lock-timeout`)
- **Documentation**: `docs/<topic>` (e.g., `docs/pr-template-guide`)
- **Refactoring**: `refactor/<component>` (e.g., `refactor/bff-sse-handler`)
- **Infrastructure / CI**: `infra/<change>` (e.g., `infra/github-actions-ci`)

### Commit Hygiene & Clean Working-Tree
- Keep your working tree clean before committing.
- Use clear, imperative commit messages: `feat(trip_store): add optimistic locking to itinerary update`.
- Rebase your branch onto `main` before submitting a PR to maintain a linear git history:
  ```bash
  git fetch origin
  git rebase origin/main
  ```

---

## 🧪 Local Setup & Verification Rules

Before pushing commits or opening a Pull Request, verify your changes locally:

### 1. Code Formatting & Linting
We use **Ruff** for linting and formatting, and **Mypy** for static type checking.
```bash
# Run Ruff linting and formatting
ruff check .
ruff format --check .

# Run Mypy static type safety checks
mypy services/
```

### 2. Pre-Commit Hooks
Install and enable `pre-commit` to catch working-tree issues, unformatted code, and secret leaks locally before committing:
```bash
pip install pre-commit
pre-commit install
```
Run pre-commit manually over all files:
```bash
pre-commit run --all-files
```

### 3. Running Unit & Integration Tests
Execute the test suite locally using `pytest`:
```bash
pytest tests/unit
```

---

## 🔀 Pull Request Process

1. **Check Linked Issues**: Ensure your PR addresses an existing issue (or create one using our `.github/ISSUE_TEMPLATE/` forms).
2. **Fill Out PR Template**: Complete all sections of `.github/PULL_REQUEST_TEMPLATE.md`, verifying the architectural checklist, database migration rules, and rollback procedures.
3. **Automated CI Checks**: GitHub Actions (`.github/workflows/ci.yaml`) will run linting, type checks, unit tests, and security scans. All checks must pass.
4. **Code Owner Approval**: The `.github/CODEOWNERS` mechanism will automatically assign relevant domain teams (`@travelbrain/data-platform`, `@travelbrain/ai-engine`, etc.). You must receive approval from all designated code owners before merging.
5. **Merge Strategy**: PRs are merged into `main` via **Squash and Merge** (or **Rebase and Merge**) to preserve clean, atomic commit histories on the primary branch.

---

## 🗄️ Database Migration Guidelines

When making changes that touch PostgreSQL models:
- Generate a single linear revision using Alembic:
  ```bash
  alembic revision --autogenerate -m "add_destination_agent_cache_table"
  ```
- Set explicit lock timeouts on DDL statements.
- Test both `upgrade` and `downgrade` pathways locally:
  ```bash
  alembic upgrade head
  alembic downgrade -1
  ```
- Verify that RLS policy functions and down-revision rollbacks leave existing tenant data intact.

---

Thank you for helping build a secure, resilient, and enterprise-ready TravelBrain AI platform!
