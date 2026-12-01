---
name: e2e-feature
description: Implement a scoped feature end-to-end across API, business logic, PostgreSQL and Flutter with explicit acceptance tests. Use for feature delivery, not for discussion-only tasks or release/deployment.
---

Follow the Gaston role contract delivered directly by the runtime and locate the task's acceptance criteria. Trace the complete affected user journey, relevant modules, data and external interfaces; include UI, API, domain and database when they actually exist. Deliver a complete, maintainable change across affected boundaries, including migration and contract compatibility where needed. Do not require additional instruction documents or optimize merely for the smallest patch. Lead authors and runs representative failure-path tests; Builder implements substantial source changes and reports self-review. Use existing patterns unless a deliberate architectural change is justified. Record the exact commands executed and evidence gaps. If the user has not defined real money semantics, legal entity, authorization or provider finality for an affected payment flow, ask a precise blocking question; never invent them. Do not invoke the orchestrator recursively from within a builder agent session. Do not deploy, push, merge or use live data.


Device startup is NOT an installation task. When a real mobile E2E case requires
a device, first reuse one already running; if none exists, the Lead attempts the existing AVD startup tool before asking the developer for a device. Never claim
that a device was booted or an E2E test passed during `./dev init`.
