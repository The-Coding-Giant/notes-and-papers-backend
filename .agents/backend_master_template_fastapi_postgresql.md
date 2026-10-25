# ⚙️ BACKEND_MASTER_TEMPLATE — Python FastAPI + PostgreSQL

**The Backend & API Buddy Protocol | Production-grade, AI-agent-ready**

> This is the Python/FastAPI/PostgreSQL adaptation of the supplied Node.js/Express/Mongoose template. It preserves the original 23-section structure, verification-first workflow, persistent `.agents/` registries, modular layering, API contract, security, testing, handover, and release gates. This document is a **project instruction template**, not evidence that any particular application already implements these features. System/developer instructions take precedence over project instructions.

**Target stack:** Python 3.12+ (select and pin an approved version), FastAPI, Pydantic v2, pydantic-settings, SQLAlchemy 2.x ORM with async sessions, PostgreSQL, psycopg 3 or asyncpg (choose one), Alembic migrations, pytest, httpx, Ruff, mypy or Pyright, and Docker. Optional integrations require explicit approval and dependency registry entries.

**Target outcomes:** evidence-backed engineering; persistent context; OWASP-aware security; routes → services → repositories → SQLAlchemy models; PostgreSQL constraints, indexes and transactions; stable, versioned, documented contracts; observable, tested operations.

---

## 🚨 0. PRIME DIRECTIVES (Read First. Never Violate.)

1. **Read before write.** Read each existing file before modifying it; inspect neighboring code, tests and registries.
2. **Never invent existing implementation.** Do not claim a route, model, column, env var, dependency, function or error exists without checking source and registries. Clearly label new proposals as **PLANNED**.
3. **Verify before claim.** Cite exact paths (and line numbers for audits). Do not claim tests passed without running them.
4. **Unknown is explicit.** Record `❓ UNKNOWN:` in plans. Ask for decisions when truly blocking; otherwise document a reversible proposal without pretending it is established.
5. **Inspect dependencies.** Check `pyproject.toml` and the resolved lockfile (`uv.lock`, `poetry.lock`, or approved equivalent), and installed versions, before invoking a package API. New packages require approval.
6. **Registries stay synchronized.** Every change affecting APIs, ORM schemas, environment, errors, dependencies, or migrations updates the relevant `.agents/` document in the same change.
7. **No silent breaking changes.** Obtain approval and document API versioning/migration when changing published fields, response shapes, or status codes.
8. **No destructive DB work without authorization.** Never drop tables/databases, remove columns, rewrite/delete broad data, or drop indexes without explicit confirmation and a reviewed recovery plan.
9. **Small verifiable steps.** Implement a logical slice at a time; run Ruff, type checks and relevant tests, and review migration diffs.
10. **Re-read context when uncertain.** Inspect `.agents/` files and live code instead of relying on previous conversation memory.

**Security precedence:** These instructions do not supersede higher-priority safety policies, actual project constraints or approved architecture decisions.

---

## 📁 1. Project Structure (Modular / Feature-Based)

Keep domain modules self-contained. Python directory names are `snake_case`.

```text
project-root/
├── .agents/
│   ├── AGENTS.md                     # Global engineering instructions
│   ├── prd_summary.md                # Verified requirements and business rules
│   ├── architecture_summary.md       # Module map, request lifecycle, data flows
│   ├── api_registry.md               # Every public endpoint and contract
│   ├── schema_registry.md            # Tables, columns, constraints, indexes, relations
│   ├── env_registry.md               # Every environment variable
│   ├── error_registry.md             # Every public application error
│   ├── dependency_registry.md        # Packages, pinned versions, rationale
│   ├── decisions.md                  # Architecture Decision Records (ADRs)
│   ├── known_issues.md
│   ├── tech_debt.md
│   ├── migrations_log.md
│   └── handover.md
├── app/
│   ├── __init__.py
│   ├── main.py                        # FastAPI app factory, lifespan, middleware, routers
│   ├── config/
│   │   ├── settings.py                # pydantic-settings, fail-fast validation
│   │   ├── database.py                # Async engine, session factory, lifespan teardown
│   │   └── logging.py                 # JSON logging and redaction
│   ├── modules/
│   │   └── users/
│   │       ├── __init__.py
│   │       ├── router.py              # APIRouter and dependencies only
│   │       ├── service.py             # Business rules, transaction orchestration
│   │       ├── repository.py          # ORM/SQL queries, no HTTP concepts
│   │       ├── models.py              # SQLAlchemy mapped classes and constraints
│   │       ├── schemas.py             # Pydantic input/output DTOs
│   │       ├── dependencies.py        # Module-local dependency injection
│   │       ├── constants.py
│   │       └── permissions.py         # Domain-level access rules when needed
│   ├── api/
│   │   └── dependencies.py            # Shared request/session/auth dependencies
│   ├── middleware/
│   │   ├── request_id.py
│   │   └── security.py
│   ├── shared/
│   │   ├── errors.py                  # AppError and public codes
│   │   ├── exception_handlers.py      # Uniform errors
│   │   ├── responses.py               # Uniform success envelope
│   │   ├── pagination.py
│   │   └── auth.py                     # Shared token utilities, if approved
│   ├── jobs/                            # Optional worker jobs
│   └── docs/
│       └── openapi_overrides.py        # Only if necessary
├── alembic/
│   ├── env.py
│   └── versions/                       # Reviewed schema migrations
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── e2e/
│   ├── fixtures/
│   └── conftest.py
├── .env.example
├── .gitignore
├── pyproject.toml
├── uv.lock                              # If uv is the chosen dependency manager
├── alembic.ini
├── Dockerfile
├── docker-compose.yml                  # Local PostgreSQL, isolated test DB
├── task.md
└── implementation_plan.md
```

**Layer mapping from the source:** Express controllers become thin FastAPI path-operation handlers in `router.py` (or optional `controller.py` for very large modules); Mongoose models become SQLAlchemy ORM models; Zod schemas become Pydantic v2 DTOs; Express middleware becomes FastAPI/ASGI middleware and dependencies; Mongo migrations become Alembic revisions.

---

## 🧠 2. Anti-Hallucination & Context Retention System

### A. Session Bootstrap Ritual

Before coding, read in order:

1. `.agents/AGENTS.md`
2. `.agents/handover.md`
3. `task.md` and `implementation_plan.md`
4. `.agents/architecture_summary.md`
5. Relevant API, schema, env, error and decision registries
6. `pyproject.toml`, lockfile, installed interpreter and package versions
7. Actual modules and tests that will be changed

Then report:

```text
🧭 CONTEXT ANCHOR
- Project: [verified name]
- Stack: Python [verified], FastAPI [verified], SQLAlchemy [verified], PostgreSQL [verified]
- Dependency source: [pyproject.toml + lockfile]
- Last completed task: [from handover]
- Current task: [from task.md]
- Files to touch: [paths]
- Registries to update: [paths]
- Open questions: [❓ UNKNOWN items]
```

### B. Verify-Before-Claim Matrix

| Before doing/saying | Verify |
|---|---|
| Accessing a column | `.agents/schema_registry.md`, `models.py`, Alembic revisions / actual schema |
| Describing an endpoint | `.agents/api_registry.md`, router, Pydantic schemas and OpenAPI |
| Reading an env variable | `settings.py`, `.env.example`, `env_registry.md` |
| Raising an error | `error_registry.md`, `shared/errors.py` |
| Calling package APIs | `pyproject.toml`, lockfile and docs for installed version |
| Depending on service methods | Actual callable definition and signature |
| Claiming a migration ran | Migration log and database's actual Alembic revision |
| Claiming tests or app work | Execute the command, preserve actual result |

### C. Hallucination Guardrails

Never say "tests pass", "this API exists", "the schema contains X", "migration is safe", or "production-ready" without supporting evidence. Label proposed code as example/proposal. Always distinguish checked application state from suggested implementation.

### D. Context Refresh Triggers

Recheck registries after ~15–20 discussion turns, on module switches, after schema changes, after handover, or whenever a detail is uncertain.

---

## 📚 3. Registry Formats (Sources of Truth)

### A. `.agents/api_registry.md`

```markdown
# API Registry
## POST /api/v1/auth/login
- Module: auth | File: app/modules/auth/router.py
- Auth: Public | Rate limit: 5 requests / 15 minutes / IP (planned policy)
- Body: LoginRequest {email: EmailStr, password: str}
- 200: {success: true, data: {accessToken: str, user: UserDTO}}
- Errors: 400 VALIDATION_ERROR; 401 INVALID_CREDENTIALS; 429 RATE_LIMITED
- Side effects: Rotate/create refresh session if this auth design is approved
- Status: PLANNED | Test: NOT RUN | OpenAPI: NOT VERIFIED
```

This is a **format example**, not an assertion that `POST /auth/login` exists.

### B. `.agents/schema_registry.md`

```markdown
# Schema Registry
## users (example / PLANNED)
- Model: app/modules/users/models.py :: User
| Column | PostgreSQL type | Null | Constraint/default |
|---|---|---|---|
| id | UUID | NOT NULL | PK; generated in app or database (document choice) |
| email | CITEXT or VARCHAR | NOT NULL | UNIQUE; normalize consistently |
| password_hash | VARCHAR | NOT NULL | never exposed in DTOs |
| role | VARCHAR/ENUM | NOT NULL | role check constraint or enum |
| created_at | TIMESTAMPTZ | NOT NULL | timezone-aware UTC default |
| updated_at | TIMESTAMPTZ | NOT NULL | explicit on-update policy |
- Constraints: PK users_pkey; UNIQUE users_email_key (names illustrative)
- Indexes: document precise columns, order, filter and rationale
- Relations: list FKs and delete behavior; never assume cascade
- Migration: [revision] | Status: PLANNED
```

### C. `.agents/env_registry.md`

| Name | Required | Dummy example | Purpose |
|---|---|---|---|
| APP_ENV | Yes | development | Development/test/production mode |
| APP_PORT | Yes | 8000 | HTTP port (launcher config) |
| DATABASE_URL | Yes | `postgresql+psycopg://app:change-me@localhost:5432/app` | SQLAlchemy connection DSN; example only |
| JWT_ACCESS_SECRET | If JWT auth | `replace-with-long-random-secret` | JWT signing secret |
| JWT_REFRESH_SECRET | If refresh JWT | `replace-with-different-long-secret` | Refresh token signing secret |
| CORS_ORIGINS | Yes | `http://localhost:3000` | Explicit allowlist |
| LOG_LEVEL | Yes | INFO | Application log level |

Select exact values, validation rules and driver based on the project's approved dependencies. Do not commit secrets.

### D. `.agents/error_registry.md`

| Code | HTTP | Public message | Origin |
|---|---:|---|---|
| VALIDATION_ERROR | 400 or 422 | Invalid request data | RequestValidationError handler; choose and document contract |
| UNAUTHORIZED | 401 | Authentication required | Authentication dependency |
| INVALID_CREDENTIALS | 401 | Email or password is incorrect | Auth service |
| FORBIDDEN | 403 | You do not have permission | Authorization dependency/service |
| RESOURCE_NOT_FOUND | 404 | Resource not found | Service |
| DUPLICATE_RESOURCE | 409 | Resource already exists | Unique constraint / service |
| CONFLICT | 409 | Resource state conflict | Service |
| RATE_LIMITED | 429 | Too many requests | Rate limiting |
| INTERNAL_ERROR | 500 | Something went wrong | Generic handler |

**Important:** FastAPI defaults request validation failures to HTTP **422**. The source template uses **400**. For compatibility, explicitly install an exception handler mapping validation errors to 400; otherwise choose 422 intentionally, update API registries and client contract, and do not claim the default matches the source.

---

## 🏛️ 4. Layered Architecture Rules

```text
HTTP request
 → ASGI middleware (request ID, CORS, security, rate-limit as approved)
 → FastAPI dependency injection (auth, authorization, DB session)
 → APIRouter / thin endpoint function
 → Service (business rules, permissions, transaction boundary)
 → Repository (SQLAlchemy queries)
 → SQLAlchemy ORM / SQL
 → PostgreSQL
 → Pydantic response DTO + standard envelope
 ← Central exception handlers on failures
```

| Layer | Allowed | Forbidden |
|---|---|---|
| Router/HTTP | Path, dependencies, validated DTOs, status, delegate to service | SQL, complex business logic |
| Service | Business rules, ownership checks, transaction orchestration | Direct `Request`/`Response` manipulation, SQL queries |
| Repository | SQLAlchemy `select`/`insert`/`update`/`delete`, projections, locking | HTTP concepts, authorization decisions independent of service |
| Model | Mapped table/columns, relationships, constraints/indexes | HTTP logic, cross-module services |
| Schemas | Strict Pydantic validation, public DTO serialization | DB session access |

No cross-module repository/model imports for business orchestration: call an explicitly public service interface instead; avoid cycles. A repository may receive `AsyncSession` via dependency injection, but **must not own session creation**. The transaction owner must be explicit and consistent (usually service/unit-of-work). Avoid multiple commits in one business operation.

**Example thin endpoint (illustrative):**

```python
from fastapi import APIRouter, Depends
from uuid import UUID
from .schemas import UserDTO
from .service import UserService
from .dependencies import get_user_service
from app.shared.responses import SuccessResponse

router = APIRouter(prefix="/users", tags=["users"])

@router.get("/{user_id}", response_model=SuccessResponse[UserDTO])
async def get_user(
    user_id: UUID,
    service: UserService = Depends(get_user_service),
) -> SuccessResponse[UserDTO]:
    user = await service.get_visible_user(user_id)
    return SuccessResponse(data=user)
```

This example requires corresponding approved DTOs/dependencies; do not paste into an existing project without checking its actual signatures.

---

## 📜 5. API Design & Response Contract

- Version base `/api/v1/`; plural, kebab-case URL segments.
- `GET` reads, `POST` creates, `PATCH` patches, `PUT` replaces, `DELETE` removes; state transitions can use explicit subresources (`POST /orders/{id}/cancellation`).
- Describe every route's authentication, authorization, request/response DTO and error codes in registry and OpenAPI.

**Success envelope:**

```json
{
  "success": true,
  "data": {},
  "meta": {"page": 1, "limit": 20, "total": 134, "nextCursor": null}
}
```

`meta` is optional and should be present on paginated list responses only (choose exact project contract).

**Error envelope:**

```json
{
  "success": false,
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Invalid request data",
    "details": [{"field": "email", "message": "Invalid email address"}],
    "requestId": "a1b2c3"
  }
}
```

**HTTP guidelines:** 200 GET/PUT/PATCH; 201 POST created; 204 DELETE only if response has no body; 400 (if legacy validation contract) or 422 (explicit FastAPI default/semantic error); 401 unauthenticated; 403 unauthorized; 404 not found or safely concealed; 409 conflicts; 429 rate limited; 500 unexpected failure.

**Pydantic v2 response DTO rule:** Never return an ORM object without an explicitly configured response model and permission-scoped field selection; avoid exposing password hashes, recovery secrets, internal state, foreign-tenant fields, and private audit records. Use `ConfigDict(from_attributes=True)` for approved ORM→DTO mapping. Never serialize an entire ORM graph by accident.

Example reusable success DTO:

```python
from typing import Generic, TypeVar
from pydantic import BaseModel, ConfigDict

T = TypeVar("T")

class SuccessResponse(BaseModel, Generic[T]):
    model_config = ConfigDict(extra="forbid")
    success: bool = True
    data: T
```

Add pagination DTO and generic error models to OpenAPI where appropriate. Explicitly document when response has no body (e.g., health endpoints/204).

---

## ✅ 6. Request Validation Standards (Pydantic v2)

- Every route input must be validated with Pydantic (`BaseModel` for body, typed path and query parameters / Pydantic query DTOs as supported by the pinned FastAPI version).
- Forbid extra body fields: `model_config = ConfigDict(extra="forbid")` to prevent mass assignment.
- Trim/normalize strings at defined boundaries; use `EmailStr` with the required email-validator dependency.
- Cap search length and page size; use allowlisted sort keys; use `UUID` for UUID route params or correct type for actual PKs.
- Validate nested inputs and business constraints; DB `NOT NULL`, `UNIQUE`, `CHECK` and FK constraints remain mandatory.

```python
from enum import Enum
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

class CreateUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    email: EmailStr
    full_name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=8, max_length=128)
    bio: str | None = Field(default=None, max_length=500)

    @field_validator("full_name")
    @classmethod
    def validate_full_name(cls, value: str) -> str:
        if value.isdigit() or ("@" in value and "." in value):
            raise ValueError("Invalid full name")
        return value

class UserSort(str, Enum):
    created_asc = "createdAt"
    created_desc = "-createdAt"
    email = "email"

class ListUsersQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page: int = Field(default=1, ge=1)
    limit: int = Field(default=20, ge=1, le=100)
    sort: UserSort = UserSort.created_desc
    search: str | None = Field(default=None, max_length=100)
```

Password requirements and fields above are sample policy, not an existing business requirement. Password hashing is mandatory regardless of validation. Never trust `extra="forbid"` alone as authorization; explicitly map approved fields to models.

---

## 🐘 7. PostgreSQL & SQLAlchemy Standards

### A. Modeling

- SQLAlchemy 2.x typed declarative mappings (`Mapped`, `mapped_column`, `relationship`), with clear table names and type annotations.
- Prefer `UUID`/`BIGINT` PK depending on approved architecture; use FK references and `ON DELETE` behavior deliberately.
- Use `TIMESTAMP WITH TIME ZONE` (`DateTime(timezone=True)`) consistently, storing UTC; handle clock and timezone semantics explicitly.
- Define `NOT NULL`, `UNIQUE`, `CHECK`, `FOREIGN KEY` and useful indexes in the database, not only the Pydantic layer.
- Use `Numeric(precision, scale)`/Decimal for money, not binary float; document currency and minor units.
- Document enum policy (`Enum` or check constraint), and how new enum values are migrated.
- Use JSONB only for genuinely flexible supplementary data, not to evade a relational design.
- Do not store access secrets or tokens in plaintext; password hashes are never exposed.

```python
# Illustrative model only: apply through an approved Alembic revision.
import uuid
from datetime import datetime
from sqlalchemy import DateTime, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

class Base(DeclarativeBase):
    pass

class User(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("email", name="uq_users_email"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
```

Unique case-insensitive email requires a chosen approach: canonical lowercasing + functional unique index, or PostgreSQL `citext` extension (explicit migration); plain `UNIQUE (email)` is case-sensitive under typical configurations. Avoid presenting the example above as a case-insensitive guarantee.

### B. Relationships vs JSONB

- Normalize related entities when independently queried, modified, permissioned or unbounded (users→orders, bookings→payments).
- Use a junction table for many-to-many with constraints and indexes.
- Keep JSONB for bounded metadata whose structure does not require relational invariants; add expression/GIN indexes only when query patterns justify them.
- Every relationship documents nullable vs mandatory FK, delete behavior and expected loading strategy.

### C. Indexing Rules

- Define PK/unique constraints first; index frequent filters, joins and orderings based on actual query workload.
- Composite B-tree indexes: put frequently constrained equality columns first, then sort/range as appropriate; validate real query plans rather than treating this as a universal rule.
- For partial indexes, document predicates; add tenant IDs to indexes when query scoping needs them.
- Inspect `EXPLAIN (ANALYZE, BUFFERS)` on a safe non-production environment for performance claims; avoid running expensive `ANALYZE` against sensitive production data without approval.
- Consider `pg_stat_statements` if approved. Indexes carry write/storage costs; don't indiscriminately index every column.
- **All index changes go through reviewed Alembic migrations** (and separately managed concurrent index creation where required).

### D. Query Rules

```python
from sqlalchemy import select

stmt = (
    select(User)
    .where(User.id == user_id)
    .limit(1)
)
result = await session.execute(stmt)
user = result.scalar_one_or_none()
```

- Always bind values through SQLAlchemy parameters; never interpolate raw user input into SQL.
- Allowlist dynamic `ORDER BY` column choices; never concatenate user input into SQL identifiers.
- Scope user/tenant-owned data to the authorized actor (`WHERE tenant_id = ...`) and verify ownership in service; PostgreSQL Row Level Security can be defense-in-depth when explicitly designed and tested.
- Use projections (`select(User.id, User.email)`) when only a subset is needed.
- Avoid N+1 loading with `selectinload` or carefully chosen joins; async ORM must not rely on implicit lazy IO.
- Cap all user-facing collections; use indexes appropriate to pagination.
- Use `session.flush()` to obtain generated DB values in the current transaction; avoid unnecessary intermediate commits.
- Return DTOs that don't trigger lazy loading after a session closes.

### E. Pagination

- Offset (`OFFSET / LIMIT`) is acceptable for small admin tables requiring page numbers; index sort keys and limit max page depth if necessary.
- Cursor/keyset pagination is preferred for deep/infinite feeds, using stable ordering (`created_at DESC, id DESC`), encoded/verifiable cursor, and corresponding index.
- Ensure filters and cursor order produce no duplicate/missing results under normal updates to the extent required by the contract.

### F. Transactions & Concurrency

- PostgreSQL transactions are available with standard tables; **no MongoDB replica-set prerequisite**.
- Prefer one transaction per business operation and explicit `commit`/`rollback` policy. Keep transactions short; never call external payment/email APIs while holding locks.
- Async session must be scoped **per request/task**: never share one `AsyncSession` concurrently between requests or background tasks.
- For competing operations, consider `SELECT ... FOR UPDATE`, uniqueness constraints, optimistic versioning or `ON CONFLICT`, depending on actual contention.
- For external side effects, use idempotency keys and a transactional outbox pattern if needed; never claim a DB transaction atomically covers an external API.
- Choose isolation level deliberately; default READ COMMITTED may not prevent every read-modify-write race.
- Always handle `IntegrityError` with rollback, mapping *known* unique/check/FK constraint violations to safe domain errors; unexpected DB errors become generic 500s.

### G. Connection Management

```python
# Example skeleton. Connection driver must match approved installed dependencies.
from collections.abc import AsyncIterator
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

engine = create_async_engine(settings.database_url, pool_pre_ping=True)
SessionFactory = async_sessionmaker(engine, expire_on_commit=False)

async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionFactory() as session:
        yield session
```

`settings` must be imported from the verified config module. Configure engine creation at app startup / process scope, close with `await engine.dispose()` in lifespan shutdown. `pool_size` and worker counts must account for the PostgreSQL connection budget. Do not create a new engine per request. Database readiness requires an actual lightweight SQL check (e.g. `SELECT 1`).

### H. Migrations

- Use Alembic revisions for **every schema/index/constraint change**. `Base.metadata.create_all()` is not a production migration strategy.
- Review `alembic revision --autogenerate` manually; generated scripts are not automatically safe or exhaustive.
- Each revision defines upgrade and a downgrade where safely reversible. For irreversible data work, explicitly explain why.
- Adopt expand→migrate/backfill→contract for breaking changes with deployed clients, jobs and multiple app versions.
- Back up and test restore before risky production migrations; plan lock durations and backfill batch sizes.
- Track revision ID, environment, rollout status and verification in `.agents/migrations_log.md`.
- Don't run `alembic upgrade head` automatically in multiple app worker starts without an explicit deployment ownership decision.

---

## 🚨 8. Error Handling Standards

```python
from dataclasses import dataclass
from typing import Any

@dataclass
class AppError(Exception):
    code: str
    status_code: int
    message: str
    details: list[dict[str, Any]] | None = None
```

Register FastAPI exception handlers for:

| Exception/source | Expected behavior |
|---|---|
| `RequestValidationError` / Pydantic validation | Contract-selected 400 or 422, structured field `details` |
| Auth verification error | 401 UNAUTHORIZED, `WWW-Authenticate` when appropriate |
| Domain `AppError` | Explicit status/code, safe message |
| Known `sqlalchemy.exc.IntegrityError` | 409 for unique collision; map others only with verified constraint semantics |
| `NoResultFound` / missing resource | 404 RESOURCE_NOT_FOUND after scope checks |
| Unhandled exception | 500 INTERNAL_ERROR, internal full traceback only in protected logs |

- Error responses include correlation `requestId`; do not echo user-supplied unsafe IDs without validation.
- Override FastAPI defaults only intentionally, document global handlers and OpenAPI error models.
- Never echo raw SQL, constraint text, DB URLs, tracebacks or PII to clients.
- Never swallow exceptions, except in carefully documented cleanup code where errors are logged.
- Exception-handler logging must not log request bodies, passwords, tokens or connection secrets.

---

## 🔐 9. Authentication & Authorization

- Password hashing: Argon2id preferred using an approved maintained library; configure and periodically review work factor. Never use plaintext, unsalted hashes or reversible encryption for passwords.
- Short-lived access tokens (~15 min is a reference, not mandatory); validate issuer, audience, expiry, token type and algorithm allowlist; prevent algorithm confusion. Use separate signing keys or documented asymmetric key strategy.
- Refresh tokens: store only a strong hash of an opaque random token, or approved equivalent; rotate and revoke; use `HttpOnly`, `Secure`, appropriate `SameSite` cookies where cookies are used.
- Account sessions: logout revokes refresh state; define multi-device revocation and compromised-token reuse detection as needed.
- Authentication via FastAPI `Depends`; RBAC/ABAC via dependencies **and** ownership checks at service/query boundary to prevent IDOR/BOLA.
- In multi-tenant systems, require tenant scoping for all reads, writes and background jobs; never trust tenant IDs from request bodies alone.
- Generic login errors, auth route rate limits, monitoring and optional account/device lockout.
- Password reset: single-use random token stored hashed, short TTL (e.g., 15–60 min), invalidate after use.
- For cross-site cookies, assess CSRF; SameSite is not a universal replacement for CSRF protection.
- For API keys, store hashes, scopes, expiration and rotation; prevent secrets in URL query strings.

---

## 🛡️ 10. Security Checklist (OWASP API Top 10)

- [ ] **SQL injection:** Parameterized SQLAlchemy Core/ORM expressions; no raw interpolated SQL; explicit ORDER BY allowlist.
- [ ] **Mass assignment:** Pydantic `extra="forbid"`, explicit writable DTO→model mapping, protect `role`, `tenant_id`, and ownership fields.
- [ ] **BOLA/IDOR:** Query scope and verify tenant/resource ownership for each route and background task.
- [ ] **Auth & session security:** Token validation, rotation, revocation, secret separation, cookie flags and CSRF as applicable.
- [ ] **CORS:** FastAPI `CORSMiddleware` with explicit origins/methods/headers when using credentials.
- [ ] **Security headers:** Set appropriate HSTS (behind HTTPS), CSP if HTML is served, `X-Content-Type-Options`, and framing/referrer policies through trusted proxy/middleware.
- [ ] **Rate limits:** Global and tighter auth/expensive endpoint limits; prefer centralized store for multi-instance coordination; account for trusted proxy addresses.
- [ ] **Request size/time limits:** Enforce at reverse proxy/app ingress; streaming upload limits; DB statement timeouts as appropriate.
- [ ] **Secrets:** Environment/secret manager only, safe sample `.env.example`, `.env` ignored, rotate compromised secrets; never log sensitive values.
- [ ] **Dependencies:** Audit vulnerabilities using an approved tool (e.g. pip-audit or OSV) and review Docker base image CVEs.
- [ ] **File uploads:** Check size and actual content/MIME, use generated storage keys, malware scanning if applicable, object storage with private ACLs, never trust filenames.
- [ ] **SSRF:** Allowlist outbound destinations and block internal/metadata IP access; validate redirect destinations.
- [ ] **Logging:** Redact credentials, tokens, cookies, full PII, and payment details; protect log access.
- [ ] **Database least privilege:** Dedicated DB role, no superuser in app, TLS where needed, backups, restore drills, private networking.
- [ ] **Abuse controls:** Pagination caps, expensive-query budgets, idempotency for mutation retries.

---

## ⚙️ 11. Configuration & Environment

Use `pydantic-settings` for one validated configuration object; fail fast if required values are absent/invalid. Keep the `.env` loading policy explicit and do not include real secrets in examples.

```python
from functools import lru_cache
from typing import Literal
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    app_env: Literal["development", "test", "production"]
    app_port: int = Field(default=8000, ge=1, le=65535)
    database_url: SecretStr
    jwt_access_secret: SecretStr | None = None  # required if JWT auth enabled
    jwt_refresh_secret: SecretStr | None = None
    cors_origins: str = "http://localhost:3000"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

@lru_cache
def get_settings() -> Settings:
    return Settings()
```

**Implementation note:** Example settings do not by themselves validate JWT secret strength; add project-specific validators if JWT auth is enabled. Use `database_url.get_secret_value()` only at engine initialization, never in logs. Production `.env` file handling should be decided for each deployment environment.

**Rules:** No scattered `os.getenv()` access. Any env change updates `settings.py`, `.env.example` and `env_registry.md` in one PR. Fail startup for required auth/DB secrets.

---

## 📈 12. Logging & Observability

- Structured JSON logging via Python `logging` with approved JSON formatter or `structlog`; no print statements in committed request handlers.
- Generate or validate a request ID on every request, echo a safe `X-Request-ID`, propagate to logs and downstream operations.
- Log method, route template, status, duration, request ID, authenticated actor/tenant ID where policy permits—never credentials, token, full body or raw sensitive identifiers.
- Log levels: CRITICAL, ERROR, WARNING, INFO, DEBUG (development only for verbose tracing).
- Correlate SQL query duration and traces without dumping query parameters.
- `/health` = liveness, no required downstream dependency checks.
- `/ready` = readiness, checks database with `SELECT 1` and returns 503 when unavailable; design other checks based on dependencies.
- Graceful shutdown through FastAPI lifespan and ASGI server termination; dispose engine and finish/stop accepted work according to deployment policy.
- OpenTelemetry/Prometheus/Sentry are optional integrations, approved and documented before adoption.

---

## 🗃️ 13. Background Jobs & Async Work

- For brief noncritical tasks, FastAPI `BackgroundTasks` can execute after response **within the application process**; it is **not** a durable distributed queue.
- For emails, webhooks, reports or processing requiring delivery/retries, adopt an approved durable job queue (Celery + Redis/RabbitMQ, Dramatiq, RQ, etc.) with its own versioned deployment; record the choice in ADR.
- Each job needs idempotency, retry/backoff, maximum attempts, dead-letter/failure handling, job correlation ID, and tenant authorization context.
- Workers create their own DB sessions/transactions; never pass a request-scoped `AsyncSession` to a job.
- Use outbox tables for reliable DB-to-broker handoff where required.
- No external network calls while holding long DB row locks.

---

## 🧪 14. Testing Standards

```text
tests/
├── unit/          # Services and pure utils; repositories mocked
├── integration/   # Real PostgreSQL test DB; API via httpx ASGITransport
├── e2e/           # Full flow against isolated deployed stack
├── fixtures/      # Deterministic data factories
└── conftest.py    # Isolated async fixtures and dependency overrides
```

- Use `pytest` plus approved async test support (e.g. `pytest-asyncio` or anyio). Confirm installed versions.
- Test FastAPI endpoints with `httpx.AsyncClient` and `ASGITransport` (using lifespan management if required by installed httpx/FastAPI versions).
- Integration tests use **real disposable PostgreSQL** (Docker/Testcontainers/separate test database), not SQLite as a substitute: SQLite does not faithfully emulate PG constraints, JSONB, locking or transaction behavior.
- Apply Alembic migrations to the isolated DB before integration tests. Roll back or recreate test data between tests.
- Cover every endpoint: success, input validation, unauthenticated, forbidden, not found, duplicate/conflict, owner/tenant isolation.
- Cover concurrency races, transaction rollback, unique constraint handling, refresh token rotation and migrations when applicable.
- Service unit tests cover rules and error paths, with repository stubs/mocks, no FastAPI request objects.
- Aim for ≥80% service coverage and 100% security-critical auth paths; report actual numbers rather than inventing completion.
- Use freeze-time/clock injection for time-dependent flows; no reliance on production external APIs.

**Commands (example for `uv`-managed project; verify commands match actual toolchain):**

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy app
uv run pytest -q
uv run alembic check            # May require an accessible configured DB
```

`alembic check` assesses autogenerate differences; it is not a substitute for migration up/down integration tests.

---

## 📄 15. API Documentation

- FastAPI generates OpenAPI from route signatures, Pydantic schemas, status codes and documented `responses`.
- Default `/docs`, `/redoc`, `/openapi.json` paths can be remapped/disabled or protected in production based on policy; don't claim Swagger is private by default.
- Align actual OpenAPI with `.agents/api_registry.md`. Validate every custom error/response envelope, authentication scheme, pagination and cookies.
- Add example responses for all major success/error paths; clarify UTC times, ID formats, nullable fields and money handling.
- Prefer generated schemas from code as canonical runtime API representation, checked against registry and client expectations in CI.
- Maintain backward compatibility through explicit versioning/deprecation plans.

---

## 🏎️ 16. Backend Performance Budget

| Metric | Proposed target | Measurement |
|---|---|---|
| p95 simple read latency | <200 ms | Server-side, under defined workload |
| p95 write latency | <500 ms | Excluding durable queued side effects |
| Typical DB query time | <50 ms | Sampled via query instrumentation |
| Typical response payload | <100 KB | Project and paginate |
| Unexplained sequential scans on large hot tables | 0 | Inspect appropriate `EXPLAIN` plans; a sequential scan can be optimal on small tables |
| DB pool saturation | 0 sustained | Monitor waits/connections vs max_connections |

These are **initial targets**, not proven SLAs; validate with load tests and adjust to system goals.

- Avoid sync/blocking I/O inside `async def`; run blocking operations in managed threads or use genuine async clients.
- Uvicorn worker count × connection-pool size must fit PostgreSQL connection limits.
- Cache stable hot reads with a defined TTL, authorization scope and invalidation plan if approved.
- Use `EXPLAIN (ANALYZE, BUFFERS)` for expensive queries on safe data, avoid N+1 ORM patterns, and use bounded page sizes.
- Profile serialization and network costs as well as SQL latency; do not assert a performance improvement without measurement.

---

## 📐 17. Code Quality Rules

- Python 3.12+ syntax according to project-pinned runtime; full type hints at public boundaries, no careless `Any`.
- Ruff lint + formatting with zero errors; mypy or Pyright on the agreed strictness baseline.
- Naming: packages/functions/vars `snake_case`; classes `PascalCase`; constants `UPPER_SNAKE_CASE`; API segments kebab-case.
- Async calls must be awaited; don't create leaked/unobserved tasks with `asyncio.create_task` in request handlers.
- One logical responsibility per function; keep modules around ~300 lines where practical.
- Use dependency injection for DB/session, clock, external client and authorization policies so code is testable.
- No circular imports; no mutable shared session globals; clean exception handling and consistent docstrings where helpful.
- Avoid unused commented-out code and hard-coded credentials.
- Pin exact runtime dependencies in lockfile, run security audits, and test supported upgrade cadence.

---

## 🧾 18. Tech Debt Tracker

**File:** `.agents/tech_debt.md`

```markdown
# Tech Debt
## Debt: Offset pagination in bookings admin view
- Added: [date]
- Location: app/modules/bookings/repository.py
- Current workaround: OFFSET/LIMIT with capped page size
- Reason: admin view needs page numbers
- Risk: deep offsets grow expensive with large datasets
- Fix: keyset pagination over (created_at, id), paired with composite index
- Target: performance phase 2
- Status: PROPOSED (example)
```

Always link debt to a path, verified impact, owner/priority and migration/test strategy.

---

## 📋 19. ADR Format (`.agents/decisions.md`)

```markdown
## ADR-001: Async SQLAlchemy 2.x + PostgreSQL
- Date: [date]
- Status: Proposed / Accepted / Superseded
- Context: Need transactional relational store and async API handlers
- Decision: Use SQLAlchemy 2.x AsyncSession with PostgreSQL and Alembic
- Alternatives: sync SQLAlchemy handlers, SQLModel, raw SQL, other databases
- Consequences: explicit async IO discipline; migrations and concurrency tests
- Driver choice: ❓ UNKNOWN until approved (psycopg 3 vs asyncpg)
```

Record meaningful decisions once, along with downstream changes and accepted tradeoffs.

---

## ⚙️ 20. Step-by-Step Backend Workflow

```mermaid
flowchart TD
  A[Phase 0: Bootstrap and Context Anchor] --> B[Phase 1: PRD and Requirements]
  B --> C[Phase 2: SQL Schema and API Contract]
  C --> D[Phase 3: Plan and Approval]
  D --> E[Phase 4: Small Implementation Steps]
  E --> F[Phase 5: Tests Security and Migration Audit]
  F --> G[Phase 6: Registry Sync and Handover]
```

### Phase 0 — Bootstrap
Read `.agents/` context, relevant actual code and package lockfile; publish Context Anchor.

### Phase 1 — Requirements Review (four personas)
1. **API Consumer:** contracts, field errors, pagination, nullability and compatibility.
2. **Security Engineer:** authentication, tenant scoping, injection, secrets, data exposure and abuse cases.
3. **DB Architect:** table cardinality, constraints, foreign keys, indexes, query shapes, concurrency and transactions.
4. **Product Manager:** all business rules, failure modes, workflows and edge cases.

Write verified and unresolved facts to `.agents/prd_summary.md`.

### Phase 2 — Schema and Contract Before Code
Write **PLANNED** table specs, constraints, indexes and migration strategy in `schema_registry.md`; routes and response DTO contracts in `api_registry.md`; security/compatibility considerations in plan.

### Phase 3 — Implementation Plan
Create/update `implementation_plan.md` and `task.md`: exact files, migrations, tests, registries, rollout/revert plan and `❓ UNKNOWN` issues. For the strict workflow, request approval before implementing new product features or destructive changes. A direct request to create this *template* is not permission to mutate an application database.

### Phase 4 — Implement One Slice
Preferred feature sequence: SQLAlchemy models → Alembic revision → repository → service → Pydantic schemas → router/dependencies → tests and OpenAPI assertions. For changes to existing APIs, adapt order to minimize compatibility risk. Run Ruff, type-check and relevant tests at each meaningful checkpoint.

### Phase 5 — Verify
- Run all tests, record actual results, review coverage.
- Verify migrations against disposable PostgreSQL, inspect expected constraints/indexes and rollback behavior where safe.
- Test invalid IDs, missing auth, cross-user reads/writes, duplicate keys, concurrent writes, empty results, max page limits and DB outage behavior.
- Audit OWASP checklist, leaked secrets, dependency vulnerabilities, logging and operational endpoints.

**Verification checkpoint:**

```text
📦 API VERIFICATION CHECKPOINT
Task: [name]
Endpoints changed: [method + path]
Database changes: [table/column/index/FK + Alembic revision]
Registries updated: [files]
How to test: [curl/Swagger/pytest commands]
Expected statuses/DTOs: [exact contractual result]
Actual test output: [command + summary, or NOT RUN]
Remaining risks: [items]
Manual verification / approval: [status]
```

### Phase 6 — Registry Sync and Handover
Verify code / OpenAPI / registries / Alembic alignment. Log decisions, debt, issues, migrations and a reproducible handover. Never declare completion before actual tests.

---

## 🔁 21. Handover File Format

**File:** `.agents/handover.md`

```markdown
# Handover — [UTC timestamp]

## ✅ Completed
- [task] — [files] — [tests actually run + results]

## 🚧 In Progress
- [task] — done: [steps] — remaining: [steps] — last edited: [path]

## ⏭️ Next Steps
1. [action with exact path or command]

## ❓ Open Questions
- [decision and reason]

## ⚠️ Discovered Issues
- [constraint, driver caveat, migration lock issue, test caveat]

## 📊 Verification Status
- Tests: [passed/failed/not run] | Coverage: [measured/not measured]
- Alembic DB revision: [verified revision or unknown]
- API registry drift: [none verified / unresolved]

## 📖 Next Agent Must Read
1. .agents/AGENTS.md
2. .agents/handover.md
3. task.md
4. implementation_plan.md
5. [affected registries/modules]
```

Never invent percentage completion or test counts.

---

## 🚀 22. Production Readiness Checklist

- [ ] Python/runtime and deps pinned; reproducible lockfile and Docker image.
- [ ] Settings validated at startup; secrets sourced safely; no DEBUG logging in production.
- [ ] Swagger/OpenAPI access follows production policy; documented public auth contract.
- [ ] HTTPS, trusted proxy settings, security headers, CORS allowlist and effective rate limits.
- [ ] Body/upload limits; request and DB query timeouts; graceful shutdown.
- [ ] Auth, refresh token rotation, BOLA, tenant filters, CSRF when needed verified.
- [ ] DB least-privileged role, correct pool sizing, migration owner, tested backups/restores.
- [ ] Alembic revision matches release; all schema/index changes tracked and reviewed.
- [ ] Health/readiness endpoints reflect actual app + DB state.
- [ ] Real PostgreSQL integration tests, e2e tests and coverage gates pass in CI.
- [ ] Ruff/type-check and dependency vulnerability checks pass.
- [ ] Structured, redacted, correlated logs; error alerting and tracing enabled as required.
- [ ] Concurrency, idempotency, retry, queue and payment side effects tested where relevant.
- [ ] Load tests substantiate performance budgets; sensible observability dashboards.
- [ ] Rollback / forward-fix plan covers code+schema compatibility; restore drill documented.
- [ ] Versioned API and registries match actual OpenAPI and deployed implementation.

---

## 💬 23. Backend User Cheat Sheet — Copy-Pasteable Prompts

### 1️⃣ Start of Session / Resume Work

```text
Buddy, workspace scan karo. Session Bootstrap Ritual follow karo:
.agents/AGENTS.md, handover.md, task.md, implementation_plan.md,
architecture_summary.md aur relevant registries read karo. pyproject.toml,
lockfile, installed Python/FastAPI/SQLAlchemy versions aur actual code check
karo. Context Anchor do. Koi assumption mat karo — uncertain values ko
❓ UNKNOWN label karo.
```

### 2️⃣ New Feature / API Design

```text
Buddy, feature implement karne se pehle PRD ko API Consumer,
Security Engineer, PostgreSQL Architect, aur Product Manager ke perspectives
se review karo. PostgreSQL tables/relations/constraints/indexes, Alembic
migration strategy, FastAPI endpoints, Pydantic v2 DTOs and errors design
karo. api_registry.md + schema_registry.md ko PLANNED status mein update
karo. Approval ke baad code likho.
```

### 3️⃣ Hallucination Check

```text
Ruko. Har claimed route, field, env var, Python package, function, error,
migration aur business rule ko actual FastAPI/SQLAlchemy code aur .agents
registries se verify karo. File paths aur line numbers dikhao; unverified
facts ko ❓ UNKNOWN mark karo. Tests tabhi pass bolo jab command run ho.
```

### 4️⃣ Task Handover

```text
Buddy, session close karne se pehle APIs, models, Pydantic schemas,
Alembic revisions, env/errors/dependencies aur registries ko cross-check
karo. .agents/handover.md mein completed work, actual test output,
in-progress work, exact next steps, open questions, aur next agent ke
read-first files likho.
```

### 5️⃣ Ruthless Backend Audit / Pre-Production Review

```text
Tum Principal FastAPI/PostgreSQL Backend & Security Architect ho. Actual
code ka strict audit karo; unsupported claims mat karo. File/line evidence
do. Report sections:
1. Security: SQL injection, auth, BOLA/IDOR, mass assignment, CSRF,
   tenant scoping, rate limiting and sensitive data
2. PostgreSQL: constraints, indexes, EXPLAIN plans, N+1, deadlocks,
   long transactions, pool saturation, migration safety
3. Architecture: thin routers, service boundaries, repository discipline,
   AsyncSession lifetime, cross-module coupling
4. Error handling: validation mapping, IntegrityError, rollback,
   requestId, leaks, unexpected errors
5. Tests/types: pytest integration with real Postgres, concurrency,
   Ruff/type checks, coverage, auth paths
6. Registry drift: code vs OpenAPI, schema, env, error, Alembic log
Block release for unmitigated critical risks and share exact fixes.
```

### 6️⃣ Debugging Prompt

```text
Bug fix se pehle stack trace, request ID, related router/service/repository/
model, actual migration version, SQL statement shape, and known_issues.md
check karo. Evidence-backed root cause batao. Reproducing failing test
likho. Minimal fix + regression test run karo, migration impact check karo,
and known_issues.md / relevant registries update karo.
```

---

## Appendix A — Source → Target Technology Mapping

| Source template | FastAPI/PostgreSQL equivalent |
|---|---|
| Node.js / Express | Python / FastAPI + ASGI Uvicorn |
| TypeScript | Python type hints + strict type checker |
| `package.json` / npm lock | `pyproject.toml` + selected lockfile |
| Zod | Pydantic v2 / pydantic-settings |
| Express router/controller | `APIRouter` thin path operation + `Depends` |
| Mongoose schema | SQLAlchemy 2.x mapped model |
| MongoDB collection | PostgreSQL table |
| Mongo `ObjectId` | Verified actual PK (`UUID`, `BIGINT`, etc.) |
| `populate` / `$lookup` | SQL joins / `selectinload` / `joinedload` |
| Mongo indexes | PostgreSQL B-tree/GIN/partial/functional indexes |
| Mongo `session.withTransaction` | PostgreSQL transactions via `AsyncSession` |
| migrate-mongo | Alembic migration revisions |
| Mongo error `E11000` | PostgreSQL SQLSTATE / `IntegrityError` mapped by known constraint |
| Pino | Python JSON `logging` or structlog |
| Jest/Vitest + supertest | pytest + httpx ASGITransport |
| `mongodb-memory-server` | Isolated real PostgreSQL / Testcontainers |
| BullMQ / Agenda | Approved Celery/Dramatiq/RQ or equivalent |
| `npm audit` | pip-audit/OSV and image scan |
| `.lean()` | Select projected scalar/row data; avoid unnecessary ORM graphs |

## Appendix B — Initial Decisions Requiring Project Approval

- ❓ UNKNOWN: Python version and package manager (`uv`, Poetry, pip-tools, etc.).
- ❓ UNKNOWN: `psycopg` async vs `asyncpg` dialect.
- ❓ UNKNOWN: Primary-key strategy (UUID vs BIGINT), role/tenant scheme and soft-delete policy.
- ❓ UNKNOWN: FastAPI validation HTTP contract (400 legacy vs 422 default).
- ❓ UNKNOWN: JWT vs opaque sessions, cookies vs bearer tokens, refresh token policy.
- ❓ UNKNOWN: Queue and cache requirements, infrastructure, deployment topology.
- ❓ UNKNOWN: Whether this is a new app or an existing repository to adapt.

**Remember:** A master template provides standards and sample contracts. It does not create APIs, tables, migrations, tested infrastructure or production readiness on its own.
