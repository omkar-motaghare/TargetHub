# TargetHub Technology Stack

> This document defines the official technology stack used throughout the TargetHub project.
>
> Any proposal to replace or introduce a new technology should be discussed and documented through an ADR (Architecture Decision Record).

---

# Backend

| Category | Technology | Status | Notes |
|----------|------------|--------|------|
| Language | Python 3.12+ | ✅ | Primary backend language |
| Framework | FastAPI | ✅ | REST API framework |
| Package Manager | uv | ✅ | Dependency and environment management |
| ASGI Server | Gunicorn + Uvicorn workers | ✅ | Production; Uvicorn for local development |
| Configuration | Pydantic Settings | ✅ | Environment configuration |
| Logging | Loguru | ✅ | Structured logging |
| Validation | Pydantic v2 | ✅ | Data validation |

---

# Database

| Category | Technology | Status | Notes |
|----------|------------|--------|------|
| ORM | SQLAlchemy 2.x | ✅ | Database ORM |
| Migrations | Alembic | ✅ | Schema migrations |
| Development DB | SQLite | ✅ | Local development |
| Production DB | PostgreSQL 15+ | ✅ | Default Docker Compose database; SQLite is supported for small installs |

---

# Frontend

| Category | Technology | Status |
|----------|------------|--------|
| Language | TypeScript | ✅ |
| Framework | React 18 | ✅ |
| Routing | React Router 7 | ✅ |
| Build Tool | Vite 7 | ✅ |
| Terminal | xterm.js | ✅ |

---

# Desktop Integration

| Category | Technology | Status |
|----------|------------|--------|
| IDE | VS Code | ✅ |
| Extension API | VS Code Extension API | ✅ |

---

# APIs

| Category | Technology | Status |
|----------|------------|--------|
| REST | FastAPI | ✅ |
| OpenAPI | Swagger | ✅ |
| WebSockets | FastAPI/Uvicorn + xterm.js | ✅ | Serial and tunnel relay |
| Python SDK/CLI | httpx + websockets | ✅ |

---

# Authentication

| Category | Technology | Status |
|----------|------------|--------|
| Authentication | JWT access + rotating refresh + personal API tokens | ✅ |
| Password Hashing | PBKDF2-SHA256 | ✅ |
| OAuth/SSO | OIDC/LDAP | Deferred | Not required for the current release |

---

# Testing

| Category | Technology | Status |
|----------|------------|--------|
| Unit Testing | Pytest | ✅ |
| HTTP Testing | HTTPX | ✅ |
| Coverage | Coverage.py | Planned |

---

# Code Quality

| Category | Technology | Status |
|----------|------------|--------|
| Formatter | Black | ✅ |
| Linter | Ruff | ✅ |
| Import Sorting | isort | ✅ |
| Pre-commit | pre-commit | Planned |

---

# Documentation

| Category | Technology | Status |
|----------|------------|--------|
| Documentation | MkDocs Material | ✅ |
| Architecture Decisions | ADR | ✅ |
| Feature Proposals | RFC | ✅ |

---

# DevOps

| Category | Technology | Status |
|----------|------------|--------|
| Containerization | Docker Compose | ✅ |
| CI/CD | GitHub Actions | ✅ | Reusable CI plus gated multi-arch release |

---

# Hardware Integrations

| Category | Technology | Status |
|----------|------------|--------|
| Serial Access | TargetHub Agent / pyserial + Linux termios | ✅ |
| Power Control | DD, HTTP PDU, Agent GPIO | ✅ |
| J-Link Debugging | Session-bound Agent TCP tunnel helper | Implemented; ARM/J-Link field validation pending |
| SSH/Telnet | Session-bound Agent TCP tunnel | ✅ |
| Deployment | Checksummed Agent command / J-Link/OpenOCD wrapper | Implemented; real flash field validation pending |

---

# Guiding Principles

- Keep dependencies minimal.
- Prefer mature and well-supported libraries.
- Avoid introducing multiple libraries that solve the same problem.
- Every new technology must be justified through an ADR.
- TargetHub should remain modular and plugin-oriented.
